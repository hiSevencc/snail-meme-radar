from __future__ import annotations

import argparse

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


FULL_CARD_COOLDOWN_SEC = 86400


def append_jsonl(path: Path, obj: dict) -> None:
    try:
        with path.open("a") as f:
            f.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    except Exception as e:
        log_error(f"append_jsonl failed: {e}")


def unwrap_rank(data: Any) -> list[dict]:
    if isinstance(data, dict):
        d = data.get("data", data)
        if isinstance(d, dict):
            for k in ["rank", "list", "signals", "items", "new_creation", "pump", "completed"]:
                v = d.get(k)
                if isinstance(v, list):
                    return v
        if isinstance(d, list):
            return d
    if isinstance(data, list):
        return data
    return []


def num(v) -> float | None:
    try:
        if v is None or v == "" or isinstance(v, bool):
            return None
        x = float(v)
        return x if math.isfinite(x) else None
    except Exception:
        return None


def fmt_k(v) -> str:
    x = num(v)
    if x is None:
        return "-"
    if abs(x) >= 1000000:
        return f"${x / 1000000:.2f}M".rstrip("0").rstrip(".")
    if abs(x) >= 1000:
        return f"${x / 1000:.1f}K".rstrip("0").rstrip(".")
    return f"${x:.0f}"


def token_addr(item: dict) -> str:
    return str(item.get("token_address") or item.get("address") or item.get("base_address") or "").strip()


def token_info(addr: str, not_before: int = 0) -> tuple[dict, int, int]:
    """Read-only, <=30s in-process cache; timestamps are local request/receipt, not trades."""
    cache = globals().get("READ_CACHE", {})
    cached = cache.get(addr)
    if cached and not_before <= cached[1] <= now_ts() and (now_ts() - cached[1] <= 30):
        return cached
    requested = now_ts()
    raw = gmgn(["token", "info", "--chain", "sol", "--address", addr], timeout=20)
    if (
        not isinstance(raw, dict)
        or raw.get("error")
        or raw.get("success") is False
        or (raw.get("code") not in (None, 0, 200, "0", "200"))
    ):
        raise ValueError("token info error response")
    info = unwrap_dict(raw)
    if info.get("address") and info["address"] != addr:
        raise ValueError("token info address mismatch")
    result = (info, requested, now_ts())
    cache[addr] = result
    return result


def fresh_quote(item: dict, not_before: int = 0) -> bool:
    requested = num(item.get("_quote_requested_ts"))
    fetched = num(item.get("_quote_fetched_ts"))
    return bool(
        item.get("_quote_source") == "gmgn_token_info"
        and item.get("_quote_status") == "fresh"
        and positive_num(item.get("price"))
        and (requested is not None)
        and (fetched is not None)
        and (not_before <= requested <= fetched <= now_ts())
        and (now_ts() - requested <= 60)
    )


def enrich_token(item: dict, not_before: int = 0) -> dict:
    """Enrich a SOL signal/trending item with token info fields. Best effort; never raises."""
    item = dict(item)
    item.setdefault("_signal_price", item.get("price"))
    item.update(
        price=None,
        _quote_source=None,
        _quote_requested_ts=None,
        _quote_fetched_ts=None,
        _quote_status="unknown",
    )
    item["volume_5m"] = volume_5m(item)
    addr = token_addr(item)
    if not ADDR_RE.match(addr):
        return item
    try:
        info, requested, fetched = token_info(addr, not_before)
        out = dict(item)
        out["_raw_info"] = info
        for k in [
            "symbol",
            "name",
            "liquidity",
            "holder_count",
            "creation_timestamp",
            "created_timestamp",
            "open_timestamp",
            "open_ts",
            "migrated_timestamp",
            "pool_creation_timestamp",
            "ath_price",
            "launchpad",
            "launchpad_status",
        ]:
            if out.get(k) in (None, "") and info.get(k) not in (None, ""):
                out[k] = info.get(k)
        price = info.get("price") or {}
        if isinstance(price, dict):
            out["price"] = positive_num(price.get("price"))
            if out["price"] and 0 <= now_ts() - requested <= 60:
                out.update(
                    _quote_source="gmgn_token_info",
                    _quote_requested_ts=requested,
                    _quote_fetched_ts=fetched,
                    _quote_status="fresh",
                )
            else:
                out["price"] = None
            curp = num(price.get("price"))
            for w in ["1m", "5m", "1h", "6h", "24h"]:
                if out.get(f"buys_{w}") in (None, ""):
                    out[f"buys_{w}"] = price.get(f"buys_{w}")
                if out.get(f"sells_{w}") in (None, ""):
                    out[f"sells_{w}"] = price.get(f"sells_{w}")
                if out.get(f"volume_{w}") in (None, ""):
                    out[f"volume_{w}"] = price.get(f"volume_{w}")
                oldp = num(price.get(f"price_{w}"))
                if curp and oldp and (out.get(f"price_change_percent{w}") in (None, "")):
                    out[f"price_change_percent{w}"] = (curp / oldp - 1) * 100
            try:
                p = num(price.get("price"))
                supply = num(info.get("circulating_supply") or info.get("total_supply"))
                if positive_num(p) and positive_num(supply):
                    out["market_cap"] = p * supply
            except Exception:
                pass
        stat = info.get("stat") or {}
        if isinstance(stat, dict):
            out.setdefault("top_10_holder_rate", stat.get("top_10_holder_rate"))
            out.setdefault("rat_trader_amount_rate", stat.get("top_rat_trader_percentage"))
            out.setdefault("bundler_rate", stat.get("top_bundler_trader_percentage"))
            out.setdefault("dev_team_hold_rate", stat.get("dev_team_hold_rate"))
        tags = info.get("wallet_tags_stat") or {}
        if isinstance(tags, dict):
            out["smart_degen_count"] = out.get("smart_degen_count") or tags.get("smart_wallets")
            out["renowned_count"] = out.get("renowned_count") or tags.get("renowned_wallets")
            out["sniper_wallets"] = tags.get("sniper_wallets")
            out["bundler_wallets"] = tags.get("bundler_wallets")
        link = info.get("link") or {}
        if isinstance(link, dict):
            out.setdefault("description", link.get("description"))
            out.setdefault("twitter_username", link.get("twitter_username"))
            out.setdefault("website", link.get("website"))
        return out
    except Exception as e:
        item["_quote_status"] = (
            "rate_limited" if re.search("429|rate.?limit|too many", str(e), re.I) else "unknown"
        )
        log_error(f"enrich_token {addr} failed: {e}")
        return item


def unwrap_dict(x: Any) -> dict:
    if isinstance(x, dict):
        for k in ("data", "token", "info", "security"):
            v = x.get(k)
            if isinstance(v, dict):
                return unwrap_dict(v)
        return x
    return {}


def now_ts() -> int:
    return int(time.time())


def age_min(item: dict) -> float | None:
    ts = num(item.get("age_minutes"))
    if ts is not None:
        return ts
    ts = num(
        item.get("open_ts")
        or item.get("open_timestamp")
        or item.get("creation_timestamp")
        or item.get("created_timestamp")
        or item.get("migrated_timestamp")
        or item.get("pool_creation_timestamp")
    )
    if ts:
        return max(0, (now_ts() - ts) / 60)
    return None


def safety_ok(item: dict) -> bool:
    if str(item.get("renounced_mint")).lower() in ("0", "false", "no"):
        return False
    if str(item.get("renounced_freeze_account")).lower() in ("0", "false", "no"):
        return False
    if item.get("is_wash_trading") is True or str(item.get("is_wash_trading")).lower() == "true":
        return False
    rug = num(item.get("rug_ratio"))
    if rug is not None and rug > 0.3:
        return False
    top10 = num(
        item.get("top_10_holder_rate") or item.get("top10_holder_rate") or item.get("top_10_holder_rate")
    )
    if top10 is not None and top10 > 0.35:
        return False
    bundler = num(
        item.get("bundler_rate")
        or item.get("bundler_trader_amount_rate")
        or item.get("top_bundler_trader_percentage")
    )
    if bundler is not None and bundler > 0.25:
        return False
    rat = num(item.get("rat_trader_amount_rate") or item.get("top_rat_trader_percentage"))
    if rat is not None and rat > 0.2:
        return False
    return True


def volume_5m(item: dict) -> float | None:
    """USD, explicit 5m only; trending --interval 5m defines its volume."""
    keys = ["volume_5m", "volume5m"]
    if item.get("_source") == "trending_5m":
        keys.append("volume")
    for key in keys:
        if key in item and item[key] not in (None, ""):
            v = num(item[key])
            return (
                v
                if not isinstance(item[key], bool) and v is not None and math.isfinite(v) and (v >= 0)
                else None
            )
    return None


def score_item(item: dict) -> tuple[int, list[str], list[str]]:
    mc = num(item.get("market_cap") or item.get("usd_market_cap") or item.get("trigger_mc"))
    liq = num(item.get("liquidity"))
    holders = num(item.get("holder_count") or item.get("holders"))
    smart = int(num(item.get("smart_degen_count") or item.get("smart") or 0) or 0)
    kol = int(num(item.get("renowned_count") or item.get("kol") or 0) or 0)
    age = age_min(item)
    chg5 = num(item.get("price_change_percent5m"))
    chg1m = num(item.get("price_change_percent1m"))
    chg1h = num(item.get("price_change_percent1h"))
    vol5m = volume_5m(item)
    buys5m = num(item.get("buys_5m"))
    sells5m = num(item.get("sells_5m"))
    score = 0
    reasons = []
    risks = []
    if mc is not None:
        if 100000 <= mc <= 300000:
            score += 20
            reasons.append("市值100K-300K")
        elif 300000 < mc <= 700000:
            score += 16
            reasons.append("市值300K-700K")
        elif 700000 < mc <= 1500000:
            score += 8
            risks.append("市值偏高")
        elif mc < 100000:
            score += 8
            risks.append("市值偏低")
    if age is not None:
        if 5 <= age <= 15:
            score += 20
            reasons.append("开盘5-15分钟")
        elif 15 < age <= 30:
            score += 16
            reasons.append("开盘15-30分钟")
        elif age <= 5:
            score += 5
            risks.append("开盘过早")
        elif age <= 120:
            score += 10
            reasons.append("仍在早期窗口")
    if liq is not None:
        if liq >= 50000:
            score += 15
            reasons.append("流动性充足")
        elif liq >= 20000:
            score += 10
            reasons.append("流动性可观察")
        else:
            risks.append("流动性偏低")
    if holders is not None:
        if 100 <= holders <= 2000:
            score += 10
            reasons.append("持有人结构可观察")
        elif holders > 2000:
            score += 5
            risks.append("持有人偏多")
    if smart >= 8:
        score += 20
        reasons.append("聪明钱>=8")
    elif smart >= 5:
        score += 16
        reasons.append("聪明钱>=5")
    elif smart >= 3:
        score += 12
        reasons.append("聪明钱>=3")
    else:
        risks.append("聪明钱不足")
    if kol > 0:
        score += 5
        reasons.append("KOL参与")
    if chg5 is not None and chg5 > 0:
        score += 5
        reasons.append(f"5m {chg5:+.1f}%")
    elif chg5 is not None and chg5 < -3:
        risks.append(f"5m转弱{chg5:+.1f}%")
    if chg1m is not None and chg1m < -3:
        risks.append(f"1m转弱{chg1m:+.1f}%")
    if vol5m is not None and vol5m >= 20000:
        score += 5
        reasons.append("5m成交活跃")
    if buys5m is not None and sells5m is not None:
        if buys5m > sells5m * 1.08:
            score += 5
            reasons.append("5m买盘占优")
        else:
            risks.append("5m买卖不占优")
    if chg1h is not None and 20 < chg1h <= 500:
        score += 5
        reasons.append(f"1h {chg1h:+.1f}%")
    if chg1h is not None and chg1h > 500:
        risks.append("1h涨幅过热")
    if not safety_ok(item):
        score -= 50
        risks.append("安全项异常")
    return (max(0, min(100, int(round(score)))), reasons, risks)


def hype_copycat_reject_sol(item: dict) -> str | None:
    name = f"{item.get('symbol') or ''} {item.get('name') or ''}".lower()
    hot = any((k in name for k in ("牛来", "牛", "broker", "come", "bull", "来")))
    if not hot:
        return None
    weak = 0
    if not item.get("twitter_username") and (not item.get("website")):
        weak += 1
    if int(num(item.get("renowned_count") or item.get("kol") or 0) or 0) == 0:
        weak += 1
    if int(num(item.get("smart_degen_count") or item.get("smart") or 0) or 0) < 8:
        weak += 1
    buys5, sells5 = (num(item.get("buys_5m")), num(item.get("sells_5m")))
    if buys5 is not None and sells5 is not None and (sells5 <= 0 or buys5 / max(sells5, 1e-09) < 1.2):
        weak += 1
    chg1h = num(item.get("price_change_percent1h") or item.get("price_change_percent"))
    if chg1h is not None and chg1h > 500:
        weak += 1
    price, ath = (num(item.get("price")), num(item.get("ath_price") or item.get("ath")))
    if price and ath and ((price / ath - 1) * 100 < -30):
        weak += 1
    return "蹭热点弱资金/冲顶回落过滤" if weak >= 2 else None


def candidate_ok(item: dict) -> tuple[bool, int, list[str], list[str]]:
    addr = token_addr(item)
    if not ADDR_RE.match(addr):
        return (False, 0, [], ["地址无效"])
    score, reasons, risks = score_item(item)
    copycat = hype_copycat_reject_sol(item)
    if copycat:
        return (False, score, reasons, risks + [copycat])
    mc = num(item.get("market_cap") or item.get("usd_market_cap") or item.get("trigger_mc"))
    smart = int(num(item.get("smart_degen_count") or item.get("smart") or 0) or 0)
    liq = num(item.get("liquidity"))
    holders = num(item.get("holder_count") or item.get("holders"))
    age = age_min(item)
    chg5 = num(item.get("price_change_percent5m"))
    chg1m = num(item.get("price_change_percent1m"))
    vol5m = volume_5m(item)
    buys5m = num(item.get("buys_5m"))
    sells5m = num(item.get("sells_5m"))
    if not safety_ok(item):
        return (False, score, reasons, risks)
    if smart < 8:
        return (False, score, reasons, risks + ["聪明钱未达SOL频道阈值>=8"])
    if mc is None or mc < 100000 or mc > 700000:
        return (False, score, reasons, risks + ["市值不在SOL主推区间100K-700K"])
    if liq is None or liq < 30000:
        return (False, score, reasons, risks + ["流动性未达30K"])
    if holders is not None and holders > 2000:
        return (False, score, reasons, risks + ["持有人过多"])
    if age is not None and (age <= 5 or age > 120):
        return (False, score, reasons, risks + ["开盘窗口不合适"])
    if chg5 is None or chg5 < 0:
        return (False, score, reasons, risks + ["5m动能未转正"])
    if chg1m is not None and chg1m < -3:
        return (False, score, reasons, risks + ["1m回落过快"])
    if vol5m is None or vol5m < 20000:
        return (False, score, reasons, risks + ["5m成交量未知" if vol5m is None else "5m成交不足20K"])
    if (
        buys5m is None
        or sells5m is None
        or buys5m <= 0
        or (sells5m < 0)
        or (not buys5m.is_integer())
        or (not sells5m.is_integer())
    ):
        return (False, score, reasons, risks + ["5m买卖笔数比无效：需非负整数笔数且买入>0"])
    if 5 * int(buys5m) < 6 * int(sells5m):
        return (False, score, reasons, risks + ["5m买卖笔数比未达>=1.20（非金额比）"])
    if score < 80:
        return (False, score, reasons, risks + ["AI评分未达80"])
    return (True, score, reasons, risks)


def public_trending(*, bounded_refresh: bool = False):
    options = {"timeout": 20, "no_retry": True} if bounded_refresh else {"timeout": 60}
    return gmgn(
        [
            "market",
            "trending",
            "--chain",
            "sol",
            "--interval",
            "5m",
            "--limit",
            "80",
            "--min-marketcap",
            "50000",
            "--max-marketcap",
            "1500000",
            "--min-liquidity",
            "20000",
            "--min-smart-degen-count",
            "3",
            "--max-created",
            "120m",
            "--filter",
            "renounced",
            "--filter",
            "frozen",
            "--filter",
            "not_wash_trading",
        ],
        **options,
    )


def public_prepare(item: dict, *, allow_trending_refresh: bool = False) -> dict:
    """Reuse current info cache, explicit fresh security/trending, no signal safety."""
    addr = token_addr(item)
    import public_observation as observation

    observation.evidence("public_prepare", chain="sol", ca=addr, status="started")
    x = enrich_token({"address": addr, "_source": item.get("_source")})
    x["_public_initial"] = observation.sol_fields(item)
    if not safety_ok(item) or str(item.get("is_wash_trading")).lower() in ("true", "yes", "1"):
        x["_public_safety_conflict"] = True
    x["_public_data_status"] = "quote_unavailable_or_expired"
    if not fresh_quote(x):
        return x
    if (x.get("_raw_info") or {}).get("chain") not in (None, "sol"):
        x["_public_safety_conflict"] = True
        return x
    if globals().get("PUBLIC_SECURITY_CALLS", 0) >= 3:
        x["_public_data_status"] = "security_budget_unknown"
        return x
    globals()["PUBLIC_SECURITY_CALLS"] = globals().get("PUBLIC_SECURITY_CALLS", 0) + 1
    import public_observation as observation

    observation.observe("public_security", "sol")
    requested = now_ts()
    try:
        raw = gmgn(["token", "security", "--chain", "sol", "--address", addr], timeout=20)
        if (
            not isinstance(raw, dict)
            or raw.get("error")
            or raw.get("success") is False
            or (raw.get("code") not in (None, 0, 200, "0", "200"))
        ):
            x["_public_data_status"] = "security_response_error"
            return x
        sec = unwrap_dict(raw)
        if sec.get("address") and sec["address"] != addr or sec.get("chain") not in (None, "sol"):
            x["_public_data_status"] = "security_identity_conflict"
            return x
        x["_raw_security"] = sec
        x["_security_requested_ts"] = requested
        x["_security_fetched_ts"] = now_ts()
        for key in (
            "renounced_mint",
            "renounced_freeze_account",
            "rug_ratio",
            "is_wash_trading",
            "top_10_holder_rate",
            "rat_trader_amount_rate",
            "dev_team_hold_rate",
        ):
            if sec.get(key) not in (None, ""):
                x[key] = sec[key]
        if sec.get("bundler_trader_amount_rate") not in (None, ""):
            x["bundler_rate"] = sec["bundler_trader_amount_rate"]
    except Exception as exc:
        x["_public_data_status"] = "security_exception:" + type(exc).__name__
        return x
    x["_public_data_status"] = "security_received"

    def safety_value(key, value):
        if key == "is_wash_trading":
            text = str(value).lower()
            return text in ("true", "yes", "1") if text in ("true", "false", "yes", "no", "1", "0") else None
        value = num(value)
        return value if value is not None and 0 <= value <= 1 else None

    for key in ("rug_ratio", "is_wash_trading"):
        values = [safety_value(key, source.get(key)) for source in (x.get("_raw_info") or {}, sec)]
        explicit = [v for v in values if v is not None]
        if len(set(explicit)) > 1:
            x["_public_safety_conflict"] = True
        if explicit:
            x[key] = explicit[-1]
    trend = globals().get("FRESH_TRENDING", {}).get(addr, {})
    if trend.get("chain") not in (None, "sol") or (token_addr(trend) and token_addr(trend) != addr):
        x["_public_safety_conflict"] = True
        trend = {}
    if not safety_ok(trend) or safety_value("is_wash_trading", trend.get("is_wash_trading")) is True:
        x["_public_safety_conflict"] = True
    if (
        allow_trending_refresh
        and any((safety_value(k, x.get(k)) is None for k in ("rug_ratio", "is_wash_trading")))
        and (not x.get("_public_safety_conflict"))
        and safety_ok(x)
        and safety_ok(item)
    ):
        usable = (
            0 <= now_ts() - trend.get("_requested_ts", 0) <= 60
            and trend.get("_requested_ts", 0) <= trend.get("_fetched_ts", 0) <= now_ts()
        )
        if not usable or (
            safety_ok(trend)
            and any(
                (
                    safety_value(k, x.get(k)) is None and safety_value(k, trend.get(k)) is None
                    for k in ("rug_ratio", "is_wash_trading")
                )
            )
        ):
            if not globals().get("PUBLIC_TREND_REFRESH_USED", False):
                globals()["PUBLIC_TREND_REFRESH_USED"] = True
                requested = now_ts()
                try:
                    data = public_trending(bounded_refresh=True)
                    fetched = now_ts()
                    cache = {}
                    seen = set()
                    for row in unwrap_rank(data):
                        if (
                            not isinstance(row, dict)
                            or row.get("chain") != "sol"
                            or (not ADDR_RE.fullmatch(str(row.get("address") or "")))
                            or (token_addr(row) != row["address"])
                        ):
                            continue
                        ca = row["address"]
                        if ca in seen:
                            cache.pop(ca, None)
                        else:
                            cache[ca] = {
                                k: row.get(k) for k in ("address", "chain", "rug_ratio", "is_wash_trading")
                            }
                            cache[ca].update(_requested_ts=requested, _fetched_ts=fetched)
                        seen.add(ca)
                    globals()["PUBLIC_REFRESH_TRENDING"] = cache
                    status = "received"
                except Exception as exc:
                    status = "failed:" + type(exc).__name__
                append_jsonl(
                    JOURNAL_PATH,
                    {
                        "ts": now_ts(),
                        "event": "public_trending_refresh",
                        "address": addr,
                        "pid": os.getpid(),
                        "requested_ts": requested,
                        "fetched_ts": now_ts() if status == "received" else None,
                        "status": status,
                        "attempts": 1,
                        "weight_cap": 1,
                        "matched": globals().get("PUBLIC_REFRESH_TRENDING", {}).get(addr),
                    },
                )
            trend = globals().get("PUBLIC_REFRESH_TRENDING", {}).get(addr, {})
    x["_public_trend_times"] = {k: trend.get(k) for k in ("_requested_ts", "_fetched_ts")}
    if (
        0 <= now_ts() - trend.get("_requested_ts", 0) <= 60
        and trend.get("_requested_ts", 0) <= trend.get("_fetched_ts", 0) <= now_ts()
    ):
        x["_trending_security_snapshot"] = {
            k: trend.get(k)
            for k in ("address", "chain", "rug_ratio", "is_wash_trading", "_requested_ts", "_fetched_ts")
        }
        for key in ("rug_ratio", "is_wash_trading"):
            current, incoming = (safety_value(key, x.get(key)), safety_value(key, trend.get(key)))
            if current is not None and incoming is not None and (current != incoming):
                x["_public_safety_conflict"] = True
            if current is None and incoming is not None:
                x[key] = incoming
    return x


def public_candidate_ok(item: dict) -> tuple[bool, int, list[str], list[str]]:
    """Existing eligibility plus explicit current-data completeness, not a new score."""
    ok, score, reasons, risks = candidate_ok(item)
    import public_observation as observation

    try:
        observation.research(
            "decision",
            "sol",
            token_addr(item),
            "candidate_ok",
            item,
            ok,
            score,
            reasons,
            risks,
            revision="218a51165b6b7324bdde9ce6c880578b7e00cc47cd358ac2501ed4a6496575c3",
        )
    except Exception:
        pass
    missing = []
    for key in ("renounced_mint", "renounced_freeze_account", "is_wash_trading"):
        if str(item.get(key)).lower() not in ("true", "false", "yes", "no", "1", "0"):
            missing.append(key)
    for key in ("rug_ratio", "top_10_holder_rate", "rat_trader_amount_rate", "bundler_rate"):
        v = num(item.get(key))
        if isinstance(item.get(key), bool) or v is None or (not 0 <= v <= 1):
            missing.append(key)
    if not fresh_quote(item):
        missing.append("fresh_quote")
    result = (
        (False, score, reasons, risks + ["data_unknown:" + ",".join(missing)])
        if missing
        else (ok, score, reasons, risks)
    )
    if item.get("_public_safety_conflict"):
        result = (False, score, reasons, result[3] + ["safety_source_conflict"])
    import public_observation as observation

    try:
        observation.research(
            "decision",
            "sol",
            token_addr(item),
            "public_candidate_ok",
            item,
            *result,
            revision="218a51165b6b7324bdde9ce6c880578b7e00cc47cd358ac2501ed4a6496575c3",
        )
    except Exception:
        pass
    try:
        fields = observation.sol_fields(item)
        info = item.get("_raw_info") or {}
        observation.evidence(
            "public_final_gate",
            chain="sol",
            ca=token_addr(item),
            status="accepted" if result[0] else "rejected",
            details={
                "candidate_ok": ok,
                "score": score,
                "reasons": reasons,
                "risks": result[3],
                "missing": missing,
                "dangerous": [k for k, v in fields.items() if not safety_ok({k: v})],
                "fields": fields,
                "initial": item.get("_public_initial"),
                "prepare_status": item.get("_public_data_status", "not_recorded"),
                "sources": {
                    "security": observation.sol_fields(item.get("_raw_security") or {}),
                    "info": observation.sol_fields(info),
                    "info_stat": observation.sol_fields(info.get("stat") or {}),
                    "trending": observation.sol_fields(item.get("_trending_security_snapshot") or {}),
                },
                "trend_times": item.get("_public_trend_times"),
                "claim_publish": "not_attempted" if not result[0] else "not_yet_attempted",
            },
        )
    except Exception:
        pass
    return result


def fetch_candidates() -> list[dict]:
    out = []
    types = (12, 20, 6, 7)
    try:
        groups = json.dumps([{"signal_type": [t]} for t in types])
        data = gmgn(["market", "signal", "--chain", "sol", "--groups", groups], timeout=60)
        rows = unwrap_rank(data)
        for typ in types:
            out.extend(
                (
                    dict(it, _source=f"signal_{typ}")
                    for it in rows
                    if isinstance(it, dict) and str(it.get("signal_type")) == str(typ)
                )
            )
    except Exception as e:
        log_error(f"fetch grouped signals failed: {type(e).__name__}")
    try:
        trend_requested = now_ts()
        data = public_trending()
        trend_fetched = now_ts()
        globals()["FRESH_TRENDING"] = {
            token_addr(it): dict(it, _requested_ts=trend_requested, _fetched_ts=trend_fetched)
            for it in unwrap_rank(data)
        }
        for it in unwrap_rank(data):
            it["_source"] = "trending_5m"
            out.append(it)
    except Exception as e:
        log_error(f"fetch trending failed: {e}")
    now = now_ts()

    def stale(row):
        ts = num(row.get("trigger_at"))
        return row.get("trigger_at") is not None and (ts is None or not 0 <= now - ts <= 600)

    out.sort(key=stale)
    dedup = []
    seen = set()
    for it in out:
        a = token_addr(it)
        if a and a not in seen:
            dedup.append(it)
            seen.add(a)
    import public_observation as observation

    observation.observe("discover", "sol", dedup)

    def priority(row):
        trend = globals().get("FRESH_TRENDING", {}).get(token_addr(row), row)
        age = age_min(trend)
        liq = num(trend.get("liquidity"))
        for key in ("cur_data", "data"):
            if liq is None and isinstance(row.get(key), dict):
                liq = num(row[key].get("liquidity"))
        strong = (
            age is not None
            and 5 < age <= 30
            and ((num(trend.get("smart_degen_count")) or 0) >= 8)
            and ((liq or 0) >= 30000)
        )
        source = {"signal_12": 3, "signal_20": 2, "trending_5m": 1}.get(row["_source"], 0)
        return (not stale(row), strong, 1 if liq is None else 2 * int(liq >= 30000), source)

    return sorted(dedup, key=priority, reverse=True)


def recently_pushed(st: dict, addr: str) -> bool:
    last = int(st.get("pushed_full", {}).get(addr, 0) or 0)
    return now_ts() - last < FULL_CARD_COOLDOWN_SEC


def positive_num(v) -> float | None:
    x = num(v)
    return x if not isinstance(v, bool) and x is not None and math.isfinite(x) and (x > 0) else None


def record_public_track(st: dict, addr: str, x: dict, base_ts: int | None = None) -> None:
    """Only call after a successful public push; keep its baseline for 24h."""
    t = now_ts() if base_ts is None else base_ts
    price = positive_num(x.get("price"))
    mc = positive_num(x.get("market_cap") or x.get("usd_market_cap") or x.get("trigger_mc"))
    if not ADDR_RE.fullmatch(addr) or not price or (not mc):
        return
    track = st.setdefault("surge_track", {})
    rec = track.get(addr)
    if rec and t - rec["base_ts"] < FULL_CARD_COOLDOWN_SEC:
        return
    track[addr] = {
        "symbol": x.get("symbol") or x.get("name") or addr[-6:],
        "base_price": price,
        "base_mc": mc,
        "base_ts": t,
        "milestones": 0,
        "last_push_ts": t,
    }


def check_surge_tracking(st: dict) -> None:
    """Public 24h follow-ups only; no wallet/order/DM dependency."""
    t = now_ts()
    track = st.setdefault("surge_track", {})
    for addr, rec in list(track.items()):
        if not 0 <= t - rec["base_ts"] < FULL_CARD_COOLDOWN_SEC:
            track.pop(addr, None)
    if t < st.get("surge_backoff_until", 0):
        return
    requests = 0
    for addr, rec in sorted(track.items(), key=lambda pair: pair[1].get("last_check_ts", 0)):
        if t - max(rec.get("last_check_ts", 0), rec["last_push_ts"]) < 900:
            continue
        if requests >= 3:
            break
        rec["last_check_ts"] = t
        requests += 1
        try:
            info = unwrap_dict(gmgn(["token", "info", "--chain", "sol", "--address", addr], timeout=20))
        except Exception as e:
            log_error(f"surge_tracking info {addr}: {e}")
            if re.search("429|rate.?limit|too many", str(e), re.I):
                st["surge_backoff_until"] = t + 900
                break
            continue
        if now_ts() - rec["base_ts"] >= FULL_CARD_COOLDOWN_SEC:
            track.pop(addr, None)
            continue
        obj = info.get("price") if isinstance(info.get("price"), dict) else {}
        price = positive_num(obj.get("price") if obj else info.get("price"))
        base_price = positive_num(rec.get("base_price"))
        base_mc = positive_num(rec.get("base_mc"))
        if not price or not base_price or (not base_mc):
            continue
        gain = (price / base_price - 1) * 100
        if not math.isfinite(gain):
            continue
        threshold_gain = gain + 1e-09
        milestone = (
            int(threshold_gain // 100) * 100 if threshold_gain >= 100 else 50 if threshold_gain >= 50 else 0
        )
        if milestone <= rec.get("milestones", 0):
            continue
        mc = positive_num(info.get("market_cap") or obj.get("market_cap"))
        if not mc:
            supply = positive_num(info.get("circulating_supply") or info.get("total_supply"))
            mc = positive_num(price * supply) if supply else None
        if not mc or not math.isfinite(mc / base_mc):
            continue
        first_time = dt.datetime.fromtimestamp(rec["base_ts"], dt.timezone(dt.timedelta(hours=8))).strftime(
            "%m-%d %H:%M"
        )
        msg = "\n".join(
            [
                "🐌 蜗牛Meme雷达｜🟣 SOL 强势跟踪",
                f"🚀 名称：{html.escape(str(rec['symbol']))}",
                f"触发: 基于首推价越过 +{milestone}% 阈值",
                f"首推时间: {first_time}（北京时间）",
                f"📌 合约：<code>{html.escape(addr)}</code>",
                f"首推价: {base_price:.10g} → 当前 {price:.10g} ({gain:+.1f}%)",
                f"首推至当前市值: {fmt_k(base_mc)} → {fmt_k(mc)} ({(mc / base_mc - 1) * 100:+.1f}%)",
                "⚠️ 链上信号仅供观察，波动较大，非投资建议",
            ]
        )
        sent = channel_send(msg, CHANNEL_ID, buy_buttons(addr))
        if sent:
            rec.update(milestones=milestone, last_push_ts=now_ts())
            save_state(st)
        append_jsonl(
            JOURNAL_PATH,
            {
                "ts": now_ts(),
                "event": "surge_track_push",
                "address": addr,
                "symbol": rec["symbol"],
                "base_ts": rec["base_ts"],
                "gain": gain,
                "milestone": milestone,
                "mc": mc,
                "sent": sent,
            },
        )
        break


run = gmgn = channel_send = tracking_token_info = save_state = None
CHANNEL_ID = REF = REFERRAL_CODE = ""
READ_STATE, READ_CACHE, FRESH_TRENDING = {}, {}, {}
ADDR_RE = re.compile("^[1-9A-HJ-NP-Za-km-z]{32,44}$")
NOW = int(time.time())


def buy_buttons(*args):
    return None


def log_error(*args):
    print("scanner read error", flush=True)


JOURNAL_PATH = None
