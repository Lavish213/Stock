# lavish_core/trade/options_broker.py
# Options order execution against Alpaca. Nothing in the rest of the repo
# could place an options order before this - only plain equity orders existed.
from __future__ import annotations
import os, json, logging, time, uuid
from lavish_core.utils.safety import finite_number, normalize_base_url, check_trading_endpoint, fresh_timestamp
from datetime import date, datetime
from typing import Optional, Dict, Any, List

# Reuses broker_alpaca's SESSION (has GET retry/backoff configured) rather
# than issuing raw requests.get/post here too - see broker_alpaca.py for
# why POST (order submission) isn't blindly retried the same way GET is.
from lavish_core.trade.broker_alpaca import HEADERS, DATA_URL, SESSION, _check_keys

log = logging.getLogger("options_broker")

BASE_URL = normalize_base_url(os.getenv("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"))
ORDERS_URL = f"{BASE_URL}/v2/orders"
CONTRACTS_URL = f"{BASE_URL}/v2/options/contracts"


def build_occ_symbol(ticker: str, expiry: date, side: str, strike: float) -> str:
    """
    Standard OCC symbol: TICKER + YYMMDD + C/P + strike*1000 zero-padded to 8 digits.
    e.g. AAPL, 2024-05-31, "call", 190.0 -> AAPL240531C00190000
    """
    import re
    ticker = ticker.upper().strip()
    if not re.fullmatch(r"[A-Z]{1,6}", ticker) or side.lower() not in ("c", "p", "call", "put", "calls", "puts"):
        raise ValueError("Invalid OCC symbol inputs")
    strike = finite_number(strike, positive=True)
    if strike * 1000 >= 100_000_000:
        raise ValueError("Strike exceeds OCC range")
    cp = "C" if side.lower().startswith("c") else "P"
    strike_int = round(strike * 1000)
    return f"{ticker}{expiry.strftime('%y%m%d')}{cp}{strike_int:08d}"


def find_contract(
    ticker: str,
    expiry: date,
    side: str,
    strike: float,
    strike_tolerance: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """
    Look up the actual tradable contract on Alpaca closest to the requested
    strike/expiry. A caller-guessed strike from an OCR'd/parsed alert won't
    always match a listed strike exactly (weeklies vs monthlies, $2.50 vs $5
    increments), so this resolves to what's really tradable instead of
    hoping build_occ_symbol() guessed a real contract.
    """
    _check_keys()
    params = {
        "underlying_symbols": ticker.upper(),
        "expiration_date_gte": expiry.isoformat(),
        "expiration_date_lte": expiry.isoformat(),
        "type": "call" if side.lower().startswith("c") else "put",
        "status": "active",
        "limit": 100,
    }
    strike=finite_number(strike,positive=True)
    tolerance=finite_number(strike_tolerance,nonnegative=True)
    params["strike_price_gte"]=str(max(.001,strike-tolerance))
    params["strike_price_lte"]=str(strike+tolerance)
    r = SESSION.get(CONTRACTS_URL, headers=HEADERS, params=params, timeout=20)
    if r.status_code != 200:
        log.warning("options contract lookup failed %s: %s", r.status_code, r.text[:300])
        return None

    contracts: List[Dict[str, Any]] = r.json().get("option_contracts", [])
    if not isinstance(contracts,list):
        return None
    def matches(c):
        if not isinstance(c,dict):
            return False
        try:
            listed=finite_number(c.get('strike_price'),positive=True)
            if abs(listed-strike)>tolerance:
                return False  # Zero tolerance means exact strike, not unlimited.
            if os.getenv('TRADE_MODE','dry') in ('paper','live'):
                if not (c.get('tradable') is True and str(c.get('size'))=='100'
                        and c.get('expiration_date')==expiry.isoformat() and c.get('type')==params['type']):
                    return False
                if c.get('underlying_symbol',ticker.upper()) != ticker.upper():
                    return False
                if c.get('symbol') != build_occ_symbol(ticker,expiry,side,listed):
                    return False  # OCC ticker, expiry, call/put and strike must agree.
            return True
        except (ValueError,TypeError,OverflowError):
            return False
    contracts=[c for c in contracts if matches(c)]
    if not contracts:
        return None

    best = min(contracts, key=lambda c: abs(float(c.get("strike_price", 0)) - strike))
    deviation = abs(float(best.get("strike_price", 0)) - strike)
    if deviation > tolerance:
        log.warning(
            "closest listed strike %.2f is %.2f away from requested %.2f (tolerance %.2f) for %s",
            float(best["strike_price"]), deviation, strike, strike_tolerance, ticker,
        )
        return None
    return best


def latest_option_quote(contract_symbol: str) -> Optional[Dict[str, float]]:
    """
    Best bid/ask for a contract, so callers can sanity-check spread before
    submitting. Returns None if Alpaca has no bid/ask field at all for
    this contract (missing/unreachable data) - deliberately NOT the same
    as a confirmed 0.0 (a real, deep-OTM/near-expiry option really can
    have a $0.00 bid, which is meaningful market information, not a data
    gap). A caller that needs to tell "worthless" apart from "unknown"
    (see options_exit_monitor.py's _option_limit_price, which used to
    retry forever trying to sell an option that would never have a
    positive price again) relies on this distinction - don't collapse it
    back to a blanket `or 0` default.
    """
    _check_keys()
    try:
        r = SESSION.get(
            f"{DATA_URL}/v1beta1/options/quotes/latest",
            headers=HEADERS, params={"symbols": contract_symbol}, timeout=10,
        )
        if r.status_code != 200:
            return None
        q = r.json().get("quotes", {}).get(contract_symbol)
        if not q:
            return None
        if os.getenv("TRADE_MODE","dry") != "dry" and not fresh_timestamp(q.get("t")):
            return None
        bp,ap=q.get("bp"),q.get("ap")
        if bp is None or ap is None:
            return None
        from lavish_core.utils.safety import finite_number
        bid = finite_number(bp, nonnegative=True)
        ask = finite_number(ap, positive=True)
        if ask < bid:
            return None
        return {"bid": bid, "ask": ask}
    except Exception as e:
        log.warning("latest_option_quote failed for %s: %s", contract_symbol, e)
        return None


def place_option_order(
    contract_symbol: str,
    side: str,
    qty: int,
    order_type: str = "limit",
    limit_price: Optional[float] = None,
    time_in_force: str = "day",
    client_order_id: Optional[str] = None,
    stop_price: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Submit a single-leg options order. Alpaca doesn't support market orders
    reliably on options given typically wide spreads - default to limit,
    with the caller expected to pass a sane limit_price (e.g. from
    latest_option_quote's midpoint). No bracket/OCO support for options on
    Alpaca - exit management has to be a separate poll-and-close loop
    (see options_exit_monitor.py).
    """
    _check_keys()
    if os.getenv("TRADE_MODE","dry") == "live" and side.lower() == "buy":
        from lavish_core.trade.live_readiness import assert_live_ready
        assert_live_ready()
        if order_type != "limit" or limit_price is None:
            raise RuntimeError("Live option entries require bounded limit prices")
        from lavish_core.trade.broker_alpaca import get_account
        account=get_account()
        account_id=account.get("id") or account.get("account_number")
        if not account_id:
            raise RuntimeError("Live account identity unavailable")
        assert_live_ready(notional=finite_number(qty,positive=True)*finite_number(limit_price,positive=True)*100,account_id=account_id)

    check_trading_endpoint(os.getenv("TRADE_MODE", "dry"), ORDERS_URL)
    quantity = finite_number(qty, positive=True)
    if not quantity.is_integer():
        raise ValueError("Option quantities must be whole contracts")
    if limit_price is not None:
        finite_number(limit_price, positive=True)
    side = side.lower()
    if side not in ("buy", "sell"):
        raise ValueError("side must be 'buy' or 'sell'")
    if order_type == "limit" and limit_price is None:
        raise ValueError("limit_price is required for limit orders")
    if (order_type == "stop") != (stop_price is not None):
        raise ValueError("stop_price is required for stop orders only")
    if order_type == "stop":
        finite_number(stop_price, positive=True)
        if side != "sell":
            raise ValueError("Stop orders may only close a position")

    # Stable idempotency key, same reasoning as broker_alpaca.place_order:
    # this POST isn't blindly retried, so if it ever does get submitted
    # twice, Alpaca rejects the duplicate client_order_id instead of
    # opening a second position.
    if not client_order_id:
        minute_bucket = int(time.time() // 60)
        raw = f"{contract_symbol}|{side}|{qty}|{order_type}|{minute_bucket}"
        client_order_id = "lavish_opt_" + uuid.uuid5(uuid.NAMESPACE_OID, raw).hex[:16]

    payload: Dict[str, Any] = {
        "symbol": contract_symbol,
        "qty": str(int(qty)),
        "side": side,
        "type": order_type,
        "time_in_force": time_in_force,
        "client_order_id": client_order_id,
        "position_intent": "buy_to_open" if side == "buy" else "sell_to_close",
    }
    if order_type == "limit":
        payload["limit_price"] = str(limit_price)
    if order_type == "stop":
        payload["stop_price"] = str(stop_price)

    log.info("[Alpaca options] place_order %s", json.dumps(payload))
    r = SESSION.post(ORDERS_URL, headers=HEADERS, data=json.dumps(payload), timeout=20)
    if r.status_code not in (200, 201):
        if 400 <= r.status_code < 500:
            # Alpaca processed and refused the request - no order exists.
            from lavish_core.trade.broker_errors import BrokerOrderRejected
            raise BrokerOrderRejected(r.status_code, f"Alpaca options order rejected {r.status_code}: {r.text}")
        raise RuntimeError(f"Alpaca options order error {r.status_code}: {r.text}")
    return r.json()


def resolve_and_price_contract(
    ticker: str, expiry: date, side: str, strike: float, strike_tolerance: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """Convenience: find the real contract, then attach a current quote/midpoint to it."""
    contract = find_contract(ticker, expiry, side, strike, strike_tolerance=strike_tolerance)
    if not contract:
        return None
    quote = latest_option_quote(contract["symbol"])
    if quote and quote["bid"] and quote["ask"]:
        contract["mid_price"] = round((quote["bid"] + quote["ask"]) / 2, 2)
        contract["bid"] = quote["bid"]
        contract["ask"] = quote["ask"]
    return contract
