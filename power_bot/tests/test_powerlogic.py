"""power_bot 純邏輯測試（不需要 discord、SSH 或網路）。

執行：uv run pytest power_bot/tests
"""

import pytest
from powerlogic import (
    AbortOutcome,
    OfflineTracker,
    SshResult,
    abort_message,
    failure_message,
    interpret_abort,
)


def test_abort_success():
    assert interpret_abort(SshResult(0, "ok")) is AbortOutcome.ABORTED


def test_abort_nothing_pending_new_contract():
    result = SshResult(2, "nothing pending")
    assert interpret_abort(result) is AbortOutcome.NOTHING_PENDING


def test_abort_nothing_pending_legacy_script():
    # 舊版 powerctl.ps1：exit 0 加 "ok (nothing pending)"
    result = SshResult(0, "ok (nothing pending)")
    assert interpret_abort(result) is AbortOutcome.NOTHING_PENDING


@pytest.mark.parametrize("code", [1, 255, 3, None])
def test_abort_other_failures(code):
    result = SshResult(code, "", "abort failed rc=5")
    assert interpret_abort(result) is AbortOutcome.FAILED


def test_abort_exit_2_without_marker_is_failure():
    assert interpret_abort(SshResult(2, "")) is AbortOutcome.FAILED


def test_abort_timeout_is_unknown_not_failed():
    result = SshResult(None, "", "SSH 逾時", timed_out=True)
    assert interpret_abort(result) is AbortOutcome.UNKNOWN


def test_abort_messages_are_distinct_and_truthful():
    messages = {o: abort_message(o) for o in AbortOutcome}
    assert len(set(messages.values())) == len(AbortOutcome)
    assert "已取消" in messages[AbortOutcome.ABORTED]
    # 只有真的取消成功才可以說「已取消」
    for outcome in AbortOutcome:
        if outcome is not AbortOutcome.ABORTED:
            assert "已取消" not in messages[outcome]


def test_ssh_result_ok():
    assert SshResult(0).ok
    assert not SshResult(1).ok
    assert not SshResult(None, timed_out=True).ok


def test_failure_message_timeout_does_not_claim_failure():
    timeout = failure_message("關機", SshResult(None, timed_out=True))
    failed = failure_message("關機", SshResult(1))
    assert "失敗" not in timeout
    assert "逾時" in timeout and "/status" in timeout
    assert "失敗" in failed


def test_single_probe_failure_is_not_offline():
    tracker = OfflineTracker()
    assert tracker.observe(False) is False


def test_consecutive_failures_confirm_offline():
    tracker = OfflineTracker()
    assert tracker.observe(False) is False
    assert tracker.observe(False) is True


def test_success_resets_failure_count():
    tracker = OfflineTracker()
    tracker.observe(False)
    assert tracker.observe(True) is False
    assert tracker.observe(False) is False  # 重新計數
    assert tracker.observe(False) is True


def test_custom_threshold_and_validation():
    tracker = OfflineTracker(confirmations=3)
    assert [tracker.observe(False) for _ in range(3)] == [False, False, True]
    with pytest.raises(ValueError):
        OfflineTracker(confirmations=0)
