"""The replay must trade with the real entry rules on, not only when tests switch them off."""
from lavish_core.validation.production_alert_replay import replay


def test_replay_enters_and_exits_with_real_entry_rules(tmp_path):
    sessions = replay(tmp_path / "run", days=2)["sessions"]
    assert [s["entry_orders"] for s in sessions] == [1, 1]
    assert all(s["exit_results"] and s["cash_error"] == 0 and s["position_match"] for s in sessions)
