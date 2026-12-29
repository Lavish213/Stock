import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import lavish_core.trading.trade_handler as th
from tests.test_armed_setups import SIGNAL, _arm, _backdate, _bars, store  # noqa: F401
import lavish_core.trading.armed_setups as arm


def test_watch_only_setup_is_tracked_never_bought(store):
    sid, notes = _arm(store, signal=dict(SIGNAL, track_only=True))
    assert "watch only" in notes[0]
    _backdate(store)
    fired, tracked = [], []
    out = arm.check_armed_setups(store, get_bars=lambda *a, **k: _bars([601.0] * 6), fire=fired.append,
                                 notify=lambda *_: None, track=tracked.append)
    assert out == [{"id": sid, "status": "tracked"}] and not fired
    assert tracked[0]["ticker"] == "SPY"


def test_watch_only_copy_does_not_replace_a_real_setup(store):
    real, _ = _arm(store)
    watch, _ = _arm(store, signal=dict(SIGNAL, track_only=True))
    assert real != watch and store.fetchall("SELECT count(*) FROM armed_setups WHERE status='armed'")[0][0] == 2


def test_trade_step_refuses_a_watch_only_signal():
    with patch.object(th, "_execute_option_trade") as buy:
        th.execute_trade_from_post(dict(SIGNAL, track_only=True), conditional_confirmed=True)
    buy.assert_not_called()
