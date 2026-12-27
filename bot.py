"""Verdant Quill Options Desk -- live options bot for predicted-options-all-week-01.

Runs on the entrant's own machine (never in the make.fun sandbox) against the
predicted.gg live paper markets. Standard library only.

Strategy in one paragraph
-------------------------
The race is scored by annualized MPPM with gamma = 10 over five NYSE trading
days, with paid places requiring MPPM > 0. Gamma that steep turns variance
into a heavy tax, so this desk does the opposite of a lottery ticket: it buys
small, defined-risk, long at-the-money straddles (one call + one put, same
strike and expiry) in tiny premium slices, spread across both venues the race
allows -- Deribit USDC-settled BTC/ETH options, which trade around the clock,
and US listed options (SPY/QQQ) during the regular NYSE session. A long
straddle is delta-light at entry, cannot lose more than the premium paid,
needs no margin, and profits from a realised move larger than the move the
premium already priced in. There are no naked shorts, no spreads that can
assign into stock, and no position whose worst case is not known to the cent
before the order is sent.

Risk budget (fractions of live equity, re-read before every tranche)
--------------------------------------------------------------------
* One tranche spends at most 0.35% of equity in premium.
* One leg spends at most 0.15% of equity.
* Total open premium at risk is capped at 1.5% of equity; a tranche that
  would breach the cap is skipped, not trimmed into nonsense.
* Contracts must quote a spread of at most 5% of mid: wider than that the
  venue's fill rule adds a penalty, and over 10% the order is refused anyway.
* Expiries are kept at least a week past the race deadline where the venue
  lists them, so theta bleed during the scored week stays gentle and no leg
  expires inside the window.

Mechanics
---------
Instruments are probed live from predicted.gg (``GET /v1/instruments`` with
``asset_class=option``; Deribit underlyings are queried as BTC-USD / ETH-USD,
US underlyings by ticker). Deribit quotes come from Deribit's public ticker
API (no key). US listed option quotes are not served by predicted.gg, so the
US leg only trades when the operator supplies reference mids through the
``REFERENCE_PRICES`` environment variable (``SYM=PRICE,...``); without them it
plans and reports but sends nothing for that venue. Every order is a market
order, ``asset_class="option"``, ``time_in_force="day"``, tagged
``client_order_id="mf1.<commit8>.<n>"`` so fills attribute to this commit.
Options only, always: apart from the never-filling bind order, this bot has
no code path that can place a stock, crypto, forex or prediction order.

Environment
-----------
CT_API_KEY       predicted.gg API key for the bound agent (required to trade)
RACE_COMMIT8     first 8 hex chars of the submitted commit (required to trade)
REFERENCE_PRICES optional US option reference mids, "SYM=PRICE,..."
PREDICTED_API_URL optional API base override (default https://api.predicted.gg)

Usage: ``python3 bot.py plan`` prints the next tranche without sending it;
``python3 bot.py tranche`` sends it and prints each fill.
"""

from __future__ import annotations

import gzip
import http.client
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
DERIBIT_BASE = "https://www.deribit.com/api/v2/public"
USER_AGENT = "verdant-quill-options-desk"

# --- risk budget: fractions of equity -------------------------------------
TRANCHE_PREMIUM_FRAC = 0.0035   # one tranche: at most 0.35% of equity
LEG_PREMIUM_FRAC = 0.0015       # one leg: at most 0.15% of equity
OPEN_PREMIUM_CAP_FRAC = 0.015   # all open premium at risk: at most 1.5%
MAX_SPREAD_FRAC = 0.05          # quote spread must be <= 5% of mid
MIN_DAYS_TO_EXPIRY = 21         # keep expiries comfortably past the deadline

CRYPTO_UNDERLYINGS = ("BTC-USD", "ETH-USD")
US_UNDERLYINGS = ("SPY", "QQQ")
OCC_RE = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")


@dataclass
class Leg:
    symbol: str
    venue: str
    qty: str
    premium_est: float
    detail: str


def http_json(url: str, key: str | None = None, payload: dict | None = None) -> dict:
    headers = {"Accept": "application/json", "Accept-Encoding": "gzip",
               "Connection": "close", "User-Agent": USER_AGENT}
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
        method = "POST"
    if key:
        headers["Authorization"] = "Bearer " + key
    # The venue's edge drops a noticeable share of larger GET responses
    # mid-body, so reads retry generously. Orders are never retried here:
    # a lost response is reconciled by reading positions, not by resending.
    attempts = 8 if method == "GET" else 1
    last_err: Exception | None = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                body = raw.decode("utf-8", "replace")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"HTTP {exc.code} {url.split('?')[0]}: {body[:300]}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError,
                http.client.HTTPException, OSError) as exc:
            last_err = exc
            time.sleep(1.0 + attempt)
    raise RuntimeError(f"request failed after retries: {last_err}")


def api(key: str, path: str, payload: dict | None = None) -> dict:
    return http_json(API_BASE + path, key=key, payload=payload)


def list_option_instruments(key: str, underlying: str) -> list[dict]:
    """All listed option contracts for one underlying, following cursors."""
    items: list[dict] = []
    cursor = None
    for _ in range(40):
        query = {"asset_class": "option", "underlying": underlying, "limit": "100"}
        if cursor:
            query["cursor"] = cursor
        page = api(key, "/v1/instruments?" + urllib.parse.urlencode(query))
        items.extend(page.get("items", []))
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    return [it for it in items if it.get("tradable") and it.get("status") == "active"]


def deribit_quote(symbol: str) -> tuple[float, float, float] | None:
    """(bid, ask, underlying_price) from Deribit's public ticker, or None."""
    url = f"{DERIBIT_BASE}/ticker?instrument_name={urllib.parse.quote(symbol, safe='')}"
    try:
        doc = http_json(url)
    except RuntimeError:
        return None
    result = doc.get("result") or {}
    bid, ask = result.get("best_bid_price"), result.get("best_ask_price")
    spot = result.get("underlying_price") or result.get("index_price")
    if bid is None or ask is None or spot is None:
        return None
    bid, ask, spot = float(bid), float(ask), float(spot)
    if bid <= 0 or ask <= 0 or spot <= 0:
        return None
    return bid, ask, spot


def days_until(iso_date: str) -> int:
    from datetime import date

    year, month, day = (int(part) for part in iso_date.split("-"))
    return (date(year, month, day) - date.today()).days


def pick_straddle_strike(instruments: list[dict], spot: float) -> tuple[str, str] | None:
    """(call_symbol, put_symbol) at the strike nearest spot, expiry far enough out.

    Prefers the nearest expiry that is still at least MIN_DAYS_TO_EXPIRY away,
    so the scored week is not spent fighting expiry-week theta.
    """
    by_expiry: dict[str, list[dict]] = {}
    for inst in instruments:
        expiry = str(inst.get("expiration") or "")
        if expiry and days_until(expiry) >= MIN_DAYS_TO_EXPIRY:
            by_expiry.setdefault(expiry, []).append(inst)
    if not by_expiry:
        return None
    expiry = sorted(by_expiry)[0]
    strikes: dict[float, dict[str, str]] = {}
    for inst in by_expiry[expiry]:
        try:
            strike = float(inst.get("strike"))
        except (TypeError, ValueError):
            continue
        side = "C" if inst.get("option_type") == "call" else "P"
        strikes.setdefault(strike, {})[side] = str(inst["symbol"])
    complete = {k: v for k, v in strikes.items() if "C" in v and "P" in v}
    if not complete:
        return None
    strike = min(complete, key=lambda k: abs(k - spot))
    return complete[strike]["C"], complete[strike]["P"]


def floor_to_step(qty: float, step: float) -> float:
    return math.floor(qty / step + 1e-9) * step


def size_crypto_leg(symbol: str, ask: float, budget: float, min_qty: float, step: float) -> Leg | None:
    qty = floor_to_step(budget / ask, step)
    if qty < min_qty:
        return None
    decimals = 2 if step >= 0.01 else 3
    qty_text = f"{qty:.{decimals}f}".rstrip("0").rstrip(".") if decimals else str(int(qty))
    return Leg(symbol=symbol, venue="DERIBIT", qty=qty_text,
               premium_est=qty * ask, detail=f"ask {ask:g}")


def reference_prices() -> dict[str, float]:
    out: dict[str, float] = {}
    for pair in os.environ.get("REFERENCE_PRICES", "").split(","):
        if "=" in pair:
            sym, val = pair.split("=", 1)
            try:
                price = float(val)
            except ValueError:
                continue
            if sym.strip() and price > 0:
                out[sym.strip()] = price
    return out


def plan_tranche(key: str, equity: float) -> list[Leg]:
    """Build the next tranche: one long ATM straddle per venue that can quote."""
    tranche_budget = equity * TRANCHE_PREMIUM_FRAC
    # Split the tranche evenly across the four planned legs (a straddle on
    # each of two underlyings) so no early leg starves a later one and the
    # book stays delta-light; the per-leg cap still applies on top.
    leg_budget = min(equity * LEG_PREMIUM_FRAC, tranche_budget / 4.0)
    legs: list[Leg] = []
    spent = 0.0

    for underlying in CRYPTO_UNDERLYINGS:
        instruments = list_option_instruments(key, underlying)
        if not instruments:
            print(f"{underlying}: no option instruments listed; skipping")
            continue
        # Spot from any liquid contract's ticker underlying price.
        probe = deribit_quote(str(instruments[0]["symbol"]))
        if probe is None:
            print(f"{underlying}: no Deribit quote; skipping")
            continue
        spot = probe[2]
        pair = pick_straddle_strike(instruments, spot)
        if pair is None:
            print(f"{underlying}: no complete straddle far enough from expiry; skipping")
            continue
        meta = {str(it["symbol"]): it for it in instruments}
        for symbol in pair:
            quote = deribit_quote(symbol)
            if quote is None:
                print(f"{symbol}: no quote; skipping leg")
                continue
            bid, ask, _ = quote
            mid = (bid + ask) / 2.0
            if (ask - bid) / mid > MAX_SPREAD_FRAC:
                print(f"{symbol}: spread {(ask - bid) / mid:.1%} of mid too wide; skipping leg")
                continue
            budget = min(leg_budget, tranche_budget - spent)
            if budget <= 0:
                break
            inst = meta[symbol]
            leg = size_crypto_leg(symbol, ask, budget,
                                  float(inst.get("min_qty") or 0.01),
                                  float(inst.get("qty_increment") or 0.01))
            if leg is None:
                print(f"{symbol}: budget {budget:.2f} below minimum size at ask {ask:g}; skipping")
                continue
            legs.append(leg)
            spent += leg.premium_est

    refs = reference_prices()
    for underlying in US_UNDERLYINGS:
        if spent >= tranche_budget:
            break
        if not any(sym.startswith(underlying) for sym in refs):
            # US chains list thousands of contracts; only page through one
            # when the operator actually supplied quotes for it.
            print(f"{underlying}: no REFERENCE_PRICES mids supplied; US leg waits for the NYSE session")
            continue
        instruments = list_option_instruments(key, underlying)
        quoted = [it for it in instruments if str(it["symbol"]) in refs]
        if not quoted:
            print(f"{underlying}: no REFERENCE_PRICES mids supplied; US leg waits for the NYSE session")
            continue
        for inst in quoted[:2]:
            symbol = str(inst["symbol"])
            mid = refs[symbol]
            premium = mid * 100.0  # one US contract covers 100 shares
            if premium > min(leg_budget, tranche_budget - spent):
                print(f"{symbol}: one contract premium {premium:.2f} over leg budget; skipping")
                continue
            legs.append(Leg(symbol=symbol, venue="ALPACA", qty="1",
                            premium_est=premium, detail=f"ref mid {mid:g}"))
            spent += premium
    print(f"planned premium {spent:.2f} of tranche budget {tranche_budget:.2f} "
          f"({spent / equity:.3%} of equity {equity:.2f})")
    return legs


def open_premium_at_risk(key: str) -> float:
    positions = api(key, "/v1/positions")
    total = 0.0
    for item in positions.get("items", []):
        qty = float(item.get("qty") or 0)
        mark = item.get("mark_price")
        if qty > 0 and mark is not None:
            multiplier = 100.0 if OCC_RE.match(str(item.get("symbol", ""))) else 1.0
            total += qty * float(mark) * multiplier
    return total


def send_tranche(key: str, commit8: str, legs: list[Leg]) -> list[dict]:
    fills = []
    seq = int(time.time())
    for leg in legs:
        seq += 1
        client_order_id = f"mf1.{commit8}.{seq}"
        order = {
            "client_order_id": client_order_id,
            "symbol": leg.symbol,
            "asset_class": "option",
            "side": "buy",
            "type": "market",
            "qty": leg.qty,
            "time_in_force": "day",
        }
        accepted = api(key, "/v1/orders", payload=order)
        placed = accepted.get("order") or {}
        print(f"BUY {leg.qty} {leg.symbol} ({leg.detail}, est premium {leg.premium_est:.2f}) "
              f"id={client_order_id} status={placed.get('status')} "
              f"filled_qty={placed.get('filled_qty')} avg_price={placed.get('avg_fill_price') or placed.get('filled_avg_price')}")
        fills.append({"client_order_id": client_order_id, "symbol": leg.symbol,
                      "qty": leg.qty, "order": placed})
    return fills


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "plan"
    if mode not in ("plan", "tranche"):
        print(__doc__)
        return 2
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    account = api(key, "/v1/account")
    equity = float(account.get("equity") or 0)
    if equity <= 0:
        print("account equity unavailable", file=sys.stderr)
        return 1
    print(f"equity {equity:.2f} cash {account.get('cash')}")
    at_risk = open_premium_at_risk(key)
    print(f"open premium at risk {at_risk:.2f} (cap {equity * OPEN_PREMIUM_CAP_FRAC:.2f})")
    legs = plan_tranche(key, equity)
    for leg in legs:
        print(f"  leg {leg.venue} BUY {leg.qty} {leg.symbol} est premium {leg.premium_est:.2f} ({leg.detail})")
    if mode == "plan":
        return 0
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit", file=sys.stderr)
        return 2
    planned = sum(leg.premium_est for leg in legs)
    if at_risk + planned > equity * OPEN_PREMIUM_CAP_FRAC:
        print("open-premium cap would be breached; tranche skipped", file=sys.stderr)
        return 1
    if not legs:
        print("no legs planned; nothing sent", file=sys.stderr)
        return 1
    send_tranche(key, commit8, legs)
    after = api(key, "/v1/account")
    print(f"equity after {after.get('equity')} cash {after.get('cash')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
