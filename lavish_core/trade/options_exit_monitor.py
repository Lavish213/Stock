# lavish_core/trade/options_exit_monitor.py
# Alpaca doesn't support bracket/OCO orders on options positions, so any
# exit plan - hers or ours - only means something if this actively watches
# for it and submits a closing order when a level is hit.
#
# She doesn't always post a sell/exit alert. Her stated target/stop (when
# given) are followed first, since that's the actual call being copied -
# but this always ALSO runs its own independent guardrails underneath
# hers, so a position is never left completely unmanaged just because she
# went quiet:
#   - a hard stop-loss on the option's own premium (she trades short-dated
#     options; a gap can blow through an underlying-price stop before this
#     loop's next poll, so a premium-based backstop matters)
#   - a trailing stop once meaningfully in profit, so a round-trip back to
#     a loss can't happen silently just because no one said "sell"
#   - a forced close near market close on the contract's expiration day,
#     regardless of P&L - theta/pin risk goes non-linear into the close on
#     0-5 DTE contracts, which is what she trades
#   - a max-hold-time cutoff as a last resort if none of the above fire
#
# Standard retail options risk management (this is not a novel invention -
# see e.g. E*TRADE's and Schwab's own writeups on automating options exits):
# stop around 40-50% of premium, take-profit/trail around 50-100%+, and
# always have a time-based exit near expiration.
#
# Exit confirmation: an earlier version marked a position "exited" the
# instant the closing order was SUBMITTED, with no check that it actually
# FILLED - a resting limit order on a thin contract can sit open (or never
# fill at all) while the rest of the system believed the position was
# closed. It also treated a failed submission as terminal, ending the
# monitor thread entirely on one transient error. Both fixed here: every
# exit attempt polls for a real fill (mirrors trade_handler.py's entry
# fill-confirmation - same config vars, same pattern) before returning
# "exited", and any attempt that doesn't confirm filled is retried on the
# next loop iteration instead of abandoning the position - reconcile.py
# remains the outer backstop for an actual process crash/restart, not for
# a single failed order.
from __future__ import annotations
import os, time, logging, threading
from datetime import date, datetime, timezone
from typing import Optional, Dict, Any, Callable

from lavish_core.trade.broker import latest_quote, get_clock, get_order, cancel_order, latest_option_quote, place_option_order
from lavish_core.utils.alerts import post_discord
from lavish_core.trade.backup_stop import BackupStop, configured_pct
from lavish_core.trade.exit_state import ExitState
from lavish_core.db.hybrid_store import DEFAULT_DB
from lavish_core.trade.broker import get_order_by_client_id
from lavish_core.utils.safety import finite_number

log = logging.getLogger("options_exit_monitor")

POLL_INTERVAL_SEC = float(os.getenv("OPTIONS_EXIT_POLL_INTERVAL_SEC", "5"))
EXIT_PROFILES = {
    "tight": {"hours": "8", "stop": "0.50", "trigger": "0.30", "drawdown": "0.20",
              "fraction": "0.80", "gain": "0.20", "breakeven": "true"},
    "patient": {"hours": "312", "stop": "1.00", "trigger": "9", "drawdown": "9",
                "fraction": "0.50", "gain": "1.00", "breakeven": "false"},
}
EXIT_PROFILE = os.getenv("OPTIONS_EXIT_PROFILE", "tight").strip().lower()
if EXIT_PROFILE not in EXIT_PROFILES:
    raise ValueError("OPTIONS_EXIT_PROFILE must be tight or patient")
_PROFILE = EXIT_PROFILES[EXIT_PROFILE]
MAX_MONITOR_HOURS = float(os.getenv("OPTIONS_EXIT_MAX_MONITOR_HOURS", _PROFILE["hours"]))
MARKET_CHECK_SEC = 60.0

# Our own guardrails - always active, independent of anything she posts.
OUR_STOP_LOSS_PCT = float(os.getenv("OPTIONS_OWN_STOP_LOSS_PCT", _PROFILE["stop"]))       # exit if premium down 50%
OUR_TRAIL_TRIGGER_PCT = float(os.getenv("OPTIONS_OWN_TRAIL_TRIGGER_PCT", _PROFILE["trigger"]))  # start trailing once up 30%
OUR_TRAIL_DRAWDOWN_PCT = float(os.getenv("OPTIONS_OWN_TRAIL_DRAWDOWN_PCT", _PROFILE["drawdown"]))  # give back at most 20% off the high
BACKUP_STOP_PCT = configured_pct()  # 0 = off
if BACKUP_STOP_PCT and OUR_STOP_LOSS_PCT < 1 and BACKUP_STOP_PCT <= OUR_STOP_LOSS_PCT:
    raise ValueError("OPTIONS_BACKUP_STOP_PCT must be a bigger loss than OPTIONS_OWN_STOP_LOSS_PCT")
EXPIRY_FORCE_CLOSE_MINUTES = float(os.getenv("OPTIONS_EXPIRY_FORCE_CLOSE_MINUTES", "30"))

# Scale-out, modelled on how the creator manages her own trades: at her
# target ("then we sell 85% of contracts and ride the rest") or, with no
# target, at +20% premium ("all I did was aim for 20% ... sold 80% of them
# once they were up 20%"), sell most of the position and keep a runner.
# The runner's stop moves to breakeven, so a winner can't turn into a loss;
# trailing/expiry/her-stop guardrails keep running on it.
SCALE_OUT_ENABLED = os.getenv("OPTIONS_SCALE_OUT_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
SCALE_OUT_FRACTION = float(os.getenv("OPTIONS_SCALE_OUT_FRACTION", _PROFILE["fraction"]))
SCALE_OUT_GAIN_PCT = float(os.getenv("OPTIONS_SCALE_OUT_GAIN_PCT", _PROFILE["gain"]))
RUNNER_BREAKEVEN_STOP = os.getenv("OPTIONS_RUNNER_BREAKEVEN_STOP", _PROFILE["breakeven"]).strip().lower() in ("1", "true", "yes", "on")


def scale_out_qty(qty: int, fraction: float) -> int:
    """Contracts to sell: floor(qty*fraction), at least 1. One lot sells it all."""
    return min(qty, max(1, int(qty * fraction + 1e-9)))  # force out N min before close, on expiry day

# Exit-fill confirmation poll - same names/defaults as trade_handler.py's
# entry-side confirmation, deliberately: same kind of operation (confirm a
# submitted limit order actually filled), same config surface.
EXIT_FILL_POLL_ATTEMPTS = int(os.getenv("OPTIONS_FILL_POLL_ATTEMPTS", "5"))
EXIT_FILL_POLL_INTERVAL_SEC = float(os.getenv("OPTIONS_FILL_POLL_INTERVAL_SEC", "1.0"))

_TERMINAL_STATUSES = ("filled", "canceled", "expired", "rejected")


def _option_limit_price(contract_symbol: str) -> Optional[float]:
    """
    None means "no usable quote data" (missing/unreachable - genuinely
    retryable). A confirmed bid of exactly 0.0 is different information
    entirely - the market saying this contract is worthless, not that
    data is missing - and is returned as 0.0, not None, so callers can
    tell the two apart. Conflating them used to make _exit() retry
    forever trying to "sell" an option that will never have a positive
    price again (a real, deep-OTM/near-expiry scenario, not contrived) -
    looping past the position's actual expiration and alerting every
    10th attempt indefinitely.
    """
    q = latest_option_quote(contract_symbol)
    if not q or q.get("bid") is None or q.get("ask") is None:
        return None
    try:
        bid = finite_number(q["bid"], nonnegative=True)
        ask = finite_number(q["ask"], nonnegative=True)
        if ask < bid:
            return None
    except ValueError:
        return None
    if bid == 0.0:
        return 0.0
    if ask == 0.0:
        return None  # ask=0 with a real bid is bad/stale data, not "worthless"
    return round((bid + ask) / 2, 2)


def _minutes_to_close() -> Optional[float]:
    try:
        clk = get_clock()
        if not clk.get("is_open"):
            return None
        next_close = datetime.fromisoformat(clk["next_close"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        return max(0.0, (next_close - now).total_seconds() / 60.0)
    except Exception as e:
        log.warning("Could not read market clock: %s", e)
        return None


def _held_seconds(contract_symbol: str) -> float:
    from lavish_core.trade.reconcile import _find_latest_entry_time, _age_seconds
    age = _age_seconds(_find_latest_entry_time(contract_symbol))
    return max(0.0, age or 0.0)


def _market_open() -> bool:
    try:
        return bool(get_clock().get("is_open", True))
    except Exception as exc:
        log.warning("Could not read market clock (%s); monitoring as if open", type(exc).__name__)
        return True


def _backup_stop(contract_symbol, entry_price, epoch):
    from lavish_core.trade.broker import BROKER_PROVIDER
    venue = os.getenv("TRADE_MODE", "paper")
    if not BACKUP_STOP_PCT or BROKER_PROVIDER != "alpaca" or venue not in ("paper", "live"):
        return None

    def sync():
        from lavish_core.trade.reconcile import reconcile_pending_orders
        reconcile_pending_orders()
    return BackupStop(contract_symbol, entry_price, epoch, BACKUP_STOP_PCT, db_path=DEFAULT_DB, venue=venue,
                      submit=place_option_order, cancel=cancel_order, sync=sync, market_open=_market_open,
                      quote=latest_option_quote, notify=post_discord)


def watch_and_exit(
    underlying_symbol: str,
    contract_symbol: str,
    qty: int,
    option_side: str,  # "call" | "put" - determines which direction is target vs stop
    entry_price: float,
    expiry: Optional[date] = None,
    target_underlying: Optional[float] = None,
    stop_underlying: Optional[float] = None,
    on_exit: Optional[Callable[[Dict[str, Any]], None]] = None,
    resume_exit_reason: Optional[str] = None,
    resume_underlying_price: Optional[float] = None,
    position_epoch=...,
) -> Dict[str, Any]:
    """
    Blocking poll loop: watches both her stated underlying levels (if any)
    AND our own premium-based guardrails, and submits a closing 'sell'
    order on the option contract the moment anything triggers. Intended to
    run one thread per open options position (see watch_and_exit_async).

    Direction for her levels depends on option_side: a CALL profits as the
    underlying rises (target = price >= target_underlying, stop = price <=
    stop_underlying); a PUT is the reverse.
    """
    is_call = option_side.lower().startswith("c")
    multi_day = MAX_MONITOR_HOURS > 24
    deadline = time.time() + MAX_MONITOR_HOURS * 3600 - (_held_seconds(contract_symbol) if multi_day else 0.0)
    market_open, market_checked = True, None
    high_water_pct = 0.0
    trailing_active = False
    consecutive_failures = 0
    exit_state = ExitState(qty,db_path=DEFAULT_DB,symbol=contract_symbol,venue=os.getenv("TRADE_MODE","paper"),position_epoch=position_epoch)

    log.info(
        "Watching %s (%s x%s, entry=%.2f) via underlying %s: her_target=%s her_stop=%s "
        "| our guardrails: stop=-%.0f%% trail_trigger=+%.0f%% trail_drawdown=%.0f%%",
        contract_symbol, option_side.upper(), qty, entry_price, underlying_symbol,
        target_underlying, stop_underlying,
        OUR_STOP_LOSS_PCT * 100, OUR_TRAIL_TRIGGER_PCT * 100, OUR_TRAIL_DRAWDOWN_PCT * 100,
    )

    def _alert_failure(reason: str, detail: str) -> None:
        # Always alert on the first failure; throttle after that (every
        # 10th) so a sustained outage retrying every POLL_INTERVAL_SEC
        # doesn't spam the channel into being ignored.
        if consecutive_failures == 1 or consecutive_failures % 10 == 0:
            post_discord(
                f"\U0001F6A8 Exit attempt #{consecutive_failures} failed for {contract_symbol} "
                f"(trigger: {reason}): {detail}. Retrying automatically - this position is NOT "
                f"unmanaged, still being watched."
            )

    def _exit(reason: str, underlying_price: Optional[float] = None, state=None) -> Optional[Dict[str, Any]]:
        """
        One exit attempt: submit a closing order, then poll for a real
        fill. Returns the terminal result only once actually filled;
        returns None if this attempt should be retried (submission
        failed, or never confirmed filled) - the caller loops and tries
        again rather than believing the position is closed when it might
        not be.
        """
        nonlocal consecutive_failures
        # Order-status recovery does not require a new executable quote.
        # Never submit a replacement without one, even after cancellation.
        state = state or exit_state
        in_flight = getattr(state, "pending", None) is not None or getattr(state, "unknown", False)
        try:
            limit_price = _option_limit_price(contract_symbol)
        except Exception as exc:
            if not in_flight:
                raise
            # A quote transport/configuration fault must not prevent status
            # lookup of an order that may already have filled. Lookup itself
            # retains its normal failure handling; this grants no submit path.
            limit_price = None
            log.warning("%s: option quote failed (%s); reconciling existing exit only",
                        contract_symbol, type(exc).__name__)

        if limit_price == 0.0 and not in_flight:
            # A zero bid can recover; only an expired contract can settle.
            from lavish_core.trade.reconcile import parse_occ_symbol
            parsed = parse_occ_symbol(contract_symbol)
            expiry_day = expiry or (parsed["expiry"] if parsed else None)
            if expiry_day is None or expiry_day >= date.today():
                return {"status":"no_liquidity", "reason":"manual_review_required"}
            post_discord(f"Expired {contract_symbol} has zero bid; verify broker settlement.")
            return {"status":"settlement_unverified", "reason":f"{reason}_worthless_requires_broker_confirmation", "underlying_price":underlying_price,
                    "option_price":None, "quoted_bid":0.0, "order":None}

        if limit_price is None and not in_flight:
            return None
        outcome = state.attempt(
            lambda remaining, client_id: place_option_order(contract_symbol=contract_symbol, side="sell", qty=remaining, order_type="limit", limit_price=limit_price, client_order_id=client_id),
            get_order_by_client_id, get_order, cancel_order, EXIT_FILL_POLL_ATTEMPTS,
            lambda: time.sleep(EXIT_FILL_POLL_INTERVAL_SEC),
            **({"allow_submit": False} if limit_price is None or limit_price == 0.0 else {}))
        if outcome is None:
            consecutive_failures += 1
            _alert_failure(reason,"Closing order unresolved; retaining its identity")
            return None
        if outcome["status"] != "exited":
            return outcome
        return {"status":"exited", "reason":reason, "underlying_price":underlying_price,
                "option_price":outcome["price"], "filled_qty":outcome["filled_qty"], "order":outcome["order"], "ledger_recorded":outcome.get("ledger_recorded",False)}

    allowed_resume_reasons = {
        "her_target", "her_stop", "our_stop_loss", "our_trailing_stop",
        "expiry_force_close", "max_hold_timeout",
        "our_take_profit", "runner_breakeven_stop", "her_exit_post",
    }
    if resume_exit_reason is not None and resume_exit_reason not in allowed_resume_reasons:
        raise ValueError("Invalid resumed exit reason")

    def _persist_intent(reason, underlying_price):
        from lavish_core.db.hybrid_store import HybridStore
        store = HybridStore(DEFAULT_DB)
        try:
            store.set_exit_intent(contract_symbol, reason, underlying_price, position_epoch=exit_state.position_epoch)
        finally:
            store.con.close()

    def _clear_intent():
        from lavish_core.db.hybrid_store import HybridStore
        store = HybridStore(DEFAULT_DB)
        try:
            store.clear_exit_intent(contract_symbol, position_epoch=exit_state.position_epoch)
        finally:
            store.con.close()

    def _plan(method, *args):
        from lavish_core.db.hybrid_store import HybridStore
        store = HybridStore(DEFAULT_DB)
        try:
            return getattr(store, method)(contract_symbol, exit_state.position_epoch, *args)
        finally:
            store.con.close()

    qty_now = int(qty)
    trims = []            # [{"qty", "price", "reason"}] realized before the final exit
    pending_trim = None   # (ExitState, reason) while a partial sale is in flight
    scale_out_blocked = False
    try:
        runner = bool(_plan("is_scaled_out"))
    except Exception:
        runner = False

    if multi_day:
        try:
            high_water_pct = max(high_water_pct, _plan("get_position_peak") or 0.0)
        except Exception as exc:
            log.warning("%s: could not read saved high (%s)", contract_symbol, type(exc).__name__)

    def _expired():
        return expiry is not None and date.today() > expiry

    def _session_closed():
        nonlocal market_open, market_checked
        if not multi_day or _expired():
            return False
        now = time.time()
        if market_checked is None or now - market_checked >= MARKET_CHECK_SEC:
            market_open, market_checked = _market_open(), now
        return not market_open

    backup = None
    try:
        backup = _backup_stop(contract_symbol, entry_price, exit_state.position_epoch)
    except Exception as exc:
        log.error("%s: backup stop unavailable (%s)", contract_symbol, type(exc).__name__)
        post_discord(f"⚠️ {contract_symbol}: backup stop could not start. The bot's own stop is still running.")

    def _take_backup_fill():
        """Book what the broker's stop sold. Returns the final result if nothing is left."""
        nonlocal qty_now, exit_state, pending_trim
        fill = backup.take_fill() if backup is not None else None
        if fill is None:
            return None
        post_discord(f"🛑 {contract_symbol}: the backup stop sold {fill['qty']} @ {fill['price']:.2f}.")
        if fill["qty"] >= qty_now:
            _clear_intent()
            return _finish({"status": "exited", "reason": "backup_stop", "underlying_price": None,
                            "option_price": fill["price"], "filled_qty": float(qty_now),
                            "order": {"id": f"backup:{contract_symbol}:{exit_state.position_epoch}"}, "ledger_recorded": True})
        qty_now -= fill["qty"]
        trims.append({"qty": fill["qty"], "price": fill["price"], "reason": "backup_stop"})
        pending_trim = None
        exit_state = ExitState(qty_now, db_path=DEFAULT_DB, symbol=contract_symbol,
                               venue=os.getenv("TRADE_MODE", "paper"), position_epoch=exit_state.position_epoch)
        return None

    def _ready_to_sell(state):
        """(ready, final result): the backup stop must be gone before our own sell goes out."""
        if backup is None or state.pending is not None or state.unknown:
            return True, None
        cleared = backup.clear()
        before = qty_now
        final = _take_backup_fill()
        return cleared and final is None and qty_now == before, final

    def _start_trim(sell_qty, reason):
        nonlocal pending_trim
        log.info("%s: %s - selling %d of %d contracts, keeping a runner.", contract_symbol, reason, sell_qty, qty_now)
        pending_trim = (ExitState(sell_qty, db_path=DEFAULT_DB, symbol=contract_symbol,
                                  venue=os.getenv("TRADE_MODE", "paper"), position_epoch=exit_state.position_epoch),
                        reason)

    def _scale_or_exit(reason, fraction):
        """Return a full-exit reason, or start a partial sale and return None."""
        sell = qty_now if fraction >= 1 else scale_out_qty(qty_now, fraction)
        if sell >= qty_now:
            return reason
        _start_trim(sell, reason)
        return None

    def _finish(result):
        if trims and isinstance(result, dict):
            result = dict(result, trims=list(trims))
        return result

    loop_errors = 0
    latched_reason = resume_exit_reason
    latched_underlying_price = resume_underlying_price
    while time.time() < deadline or (latched_reason is None and pending_trim is None and _session_closed()):
        try:
            if pending_trim is None and exit_state.pending is None and not exit_state.unknown and _session_closed():
                time.sleep(POLL_INTERVAL_SEC)
                continue
            if backup is not None and latched_reason is None and pending_trim is None:
                backup.keep(qty_now)
                final = _take_backup_fill()
                if final is not None:
                    if on_exit:
                        on_exit(final)
                    return final
            triggered_reason: Optional[str] = latched_reason
            underlying_price = latched_underlying_price if latched_reason else latest_quote(underlying_symbol)

            # --- her own exit post ("sell 90% and ride the rest", "closed") ---
            if triggered_reason is None and pending_trim is None:
                request = None
                try:
                    request = _plan("get_exit_request")
                except Exception as exc:
                    log.warning("%s: could not read exit requests (%s)", contract_symbol, type(exc).__name__)
                if request is not None:
                    triggered_reason = _scale_or_exit("her_exit_post", request["fraction"])
                    if triggered_reason is None:
                        _plan("clear_exit_request")

            # --- her stated levels (checked first - this is the call being copied) ---
            if triggered_reason is None and pending_trim is None and underlying_price is not None:
                target_hit = target_underlying is not None and (
                    underlying_price >= target_underlying if is_call else underlying_price <= target_underlying)
                stop_hit = stop_underlying is not None and (
                    underlying_price <= stop_underlying if is_call else underlying_price >= stop_underlying)
                if target_hit and not runner:
                    if SCALE_OUT_ENABLED and not scale_out_blocked:
                        triggered_reason = _scale_or_exit("her_target", SCALE_OUT_FRACTION)
                    else:
                        triggered_reason = "her_target"
                elif stop_hit:
                    triggered_reason = "her_stop"

            # --- our own guardrails (always run, regardless of whether she gave levels) ---
            if triggered_reason is None and pending_trim is None:
                premium = _option_limit_price(contract_symbol)
                if premium is not None and entry_price > 0:
                    pnl_pct = (premium - entry_price) / entry_price
                    if multi_day and pnl_pct >= high_water_pct + 0.01:
                        try:
                            _plan("save_position_peak", pnl_pct)
                        except Exception as exc:
                            log.warning("%s: could not save high (%s)", contract_symbol, type(exc).__name__)
                    high_water_pct = max(high_water_pct, pnl_pct)
                    if not trailing_active and high_water_pct >= OUR_TRAIL_TRIGGER_PCT:
                        trailing_active = True
                        log.info("%s: trailing stop armed at high-water +%.1f%%", contract_symbol, high_water_pct * 100)

                    if OUR_STOP_LOSS_PCT < 1 and pnl_pct <= -OUR_STOP_LOSS_PCT:
                        triggered_reason = "our_stop_loss"
                    elif runner and RUNNER_BREAKEVEN_STOP and pnl_pct <= 0:
                        triggered_reason = "runner_breakeven_stop"
                    elif trailing_active and (high_water_pct - pnl_pct) >= OUR_TRAIL_DRAWDOWN_PCT:
                        triggered_reason = "our_trailing_stop"
                    elif (SCALE_OUT_ENABLED and not runner and not scale_out_blocked
                          and target_underlying is None and pnl_pct >= SCALE_OUT_GAIN_PCT):
                        triggered_reason = _scale_or_exit("our_take_profit", SCALE_OUT_FRACTION)

            if triggered_reason is None and pending_trim is None and multi_day and _expired():
                triggered_reason = "expiry_force_close"

            # --- forced close near expiration, regardless of P&L ---
            if triggered_reason is None and pending_trim is None and expiry is not None and datetime.now(timezone.utc).date() >= expiry:
                mins_left = _minutes_to_close()
                if mins_left is not None and mins_left <= EXPIRY_FORCE_CLOSE_MINUTES:
                    triggered_reason = "expiry_force_close"

            if triggered_reason:
                # Once an exit is requested, a recovered price (or an
                # unavailable underlying feed) must not cancel retries of
                # that same ExitState/order identity after a failed attempt.
                if latched_reason is None:
                    # Persist before contacting the broker. A crash after the
                    # trigger but before/while submitting must not let a
                    # recovered price silently cancel the requested close.
                    _persist_intent(triggered_reason, underlying_price)
                    latched_reason = triggered_reason
                    latched_underlying_price = underlying_price
                    if triggered_reason == "her_exit_post":
                        _plan("clear_exit_request")
                ready, result = _ready_to_sell(exit_state)
                if ready:
                    result = _exit(triggered_reason, underlying_price)
                if result is not None:
                    if result.get("status") == "exited":
                        _clear_intent()
                    result = _finish(result)
                    if on_exit:
                        on_exit(result)
                    return result
                # else: this attempt failed/unconfirmed - already logged/alerted
                # inside _exit(); fall through and retry next iteration.
            elif pending_trim is not None:
                trim_state, trim_reason = pending_trim
                ready, final = _ready_to_sell(trim_state)
                if final is not None:
                    if on_exit:
                        on_exit(final)
                    return final
                result = _exit(trim_reason, underlying_price, state=trim_state) if ready else None
                if result is not None and result.get("status") == "exited":
                    sold = int(result["filled_qty"])
                    qty_now -= sold
                    trims.append({"qty": sold, "price": result["option_price"], "reason": trim_reason})
                    pending_trim = None
                    runner = True
                    exit_state = ExitState(qty_now, db_path=DEFAULT_DB, symbol=contract_symbol,
                                           venue=os.getenv("TRADE_MODE", "paper"),
                                           position_epoch=exit_state.position_epoch)
                    _plan("mark_scaled_out")
                    post_discord(f"✂️ {contract_symbol}: sold {sold} @ {result['option_price']:.2f} ({trim_reason}); "
                                 f"riding {qty_now} with the stop at breakeven ({entry_price:.2f}).")
                elif result is not None and result.get("status") == "fill_unverified":
                    result = _finish(result)
                    if on_exit:
                        on_exit(result)
                    return result
                elif result is not None:
                    # No usable bid for the partial sale: stop trying to scale
                    # out; every full-exit guardrail keeps running.
                    pending_trim = None
                    scale_out_blocked = True
                    post_discord(f"⚠️ {contract_symbol}: could not scale out ({result.get('status')}); "
                                 "keeping the whole position under the normal guardrails.")
        except Exception as e:
            # Real gap found and fixed: every call above is supposed to
            # swallow its own errors (latest_quote/_option_limit_price are
            # documented "never raises"), but that chain shares
            # _check_keys(), which DOES raise unguarded if Alpaca
            # credentials ever go missing/invalid mid-run - and nothing
            # upstream of this loop was catching that. An uncaught
            # exception here used to kill this one position's entire exit
            # monitor silently - no stop, no target, no expiry-force-close,
            # nobody told, until the next reconcile_open_positions() sweep
            # (if even that could reach the broker). Must never let this
            # loop die; log, alert, and keep retrying instead.
            loop_errors += 1
            log.error("%s: exit-monitor loop error (attempt %d, still watching): %s",
                      contract_symbol, loop_errors, e)
            if loop_errors == 1 or loop_errors % 10 == 0:
                post_discord(f"🚨 {contract_symbol}: exit monitor hit an unexpected error ({e}) - "
                              f"retrying automatically, this position is NOT unmanaged yet, but "
                              f"needs a look if this keeps happening.")

        time.sleep(POLL_INTERVAL_SEC)

    # Max hold time reached with nothing else triggering - force out rather
    # than abandon the position unmanaged. This one must actually succeed:
    # keep retrying past the deadline (which has already been spent) rather
    # than returning a failure that would falsely read as "handled".
    log.warning("%s: max monitor window (%.1fh) reached; continuing %s exit.",
                contract_symbol, MAX_MONITOR_HOURS, latched_reason or "max_hold_timeout")
    # Never run two closing orders at once: settle an in-flight partial sale
    # (its outcome, not a replacement) before the forced close.
    while pending_trim is not None:
        try:
            trim_state, trim_reason = pending_trim
            if trim_state.pending is None and not trim_state.unknown:
                pending_trim = None   # never submitted - nothing to settle
                break
            result = _exit(trim_reason, latched_underlying_price, state=trim_state)
            if result is not None:
                if result.get("status") == "exited":
                    sold = int(result["filled_qty"])
                    qty_now -= sold
                    trims.append({"qty": sold, "price": result["option_price"], "reason": trim_reason})
                    exit_state = ExitState(qty_now, db_path=DEFAULT_DB, symbol=contract_symbol,
                                           venue=os.getenv("TRADE_MODE", "paper"),
                                           position_epoch=exit_state.position_epoch)
                elif result.get("status") == "fill_unverified":
                    result = _finish(result)
                    if on_exit:
                        on_exit(result)
                    return result
                pending_trim = None
                break
        except Exception as e:
            log.error("%s: settling partial sale before forced close failed: %s", contract_symbol, e)
        time.sleep(POLL_INTERVAL_SEC)
    if latched_reason is None:
        _persist_intent("max_hold_timeout", latched_underlying_price)
        latched_reason = "max_hold_timeout"
    while True:
        try:
            ready, result = _ready_to_sell(exit_state)
            if ready:
                result = _exit(latched_reason or "max_hold_timeout", latched_underlying_price)
            if result is not None:
                if result.get("status") == "exited":
                    _clear_intent()
                result = _finish(result)
                if on_exit:
                    on_exit(result)
                return result
        except Exception as e:
            # Same unguarded-_check_keys() gap as the main loop above -
            # _exit() itself calls _option_limit_price() before its own
            # try block, so this must not let an uncaught exception end
            # this "must actually succeed" retry loop either.
            loop_errors += 1
            log.error("%s: forced-close retry error (attempt %d, still retrying): %s",
                      contract_symbol, loop_errors, e)
            if loop_errors == 1 or loop_errors % 10 == 0:
                post_discord(f"🚨 {contract_symbol}: forced-close exit hit an unexpected error ({e}) - "
                              f"retrying automatically, needs a look if this keeps happening.")
        time.sleep(POLL_INTERVAL_SEC)


def watch_and_exit_async(*args, **kwargs) -> threading.Thread:
    """Fire-and-forget version of watch_and_exit() for callers that can't block."""
    from lavish_core.utils.exit_supervisor import start_exit_worker
    symbol = kwargs.get('contract_symbol', args[1] if len(args)>1 else None)
    return start_exit_worker(watch_and_exit, args, kwargs, symbol=symbol, db_path=DEFAULT_DB, callback_index=8, bind_position_epoch=True)
