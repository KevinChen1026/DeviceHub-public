"""Pure logic of the power actions: how an SSH result is read, and how many failed
probes in a row make a device offline. Ported from power_bot/powerlogic.py
(which stays as it is until 0.8.x); no SSH, network or database in here.

Exit-code contract with powerctl.ps1 (abort):
    0   shutdown cancelled, stdout "ok"
    2   nothing was pending (shutdown /a returned 1116), stdout "nothing pending"
    1   any other failure, stderr says why
    255 / other: ssh itself failed (connection etc.)
An older powerctl.ps1 answered exit 0 and "ok (nothing pending)"; that is read too.
"""

import re
from dataclasses import dataclass
from enum import Enum

EXIT_ABORT_NOTHING_PENDING = 2
NOTHING_PENDING_MARK = "nothing pending"

# How much of what ssh printed goes into one log line.
LOG_TEXT_MAX = 300
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# How many probes in a row must fail before a device counts as offline. One
# failure (a lost packet, a busy machine) does not.
OFFLINE_CONFIRMATIONS = 2


@dataclass(frozen=True)
class SshResult:
    """The outcome of one SSH action. returncode is None when there is no exit
    code (timed out, or ssh could not be started)."""

    returncode: int | None
    out: str = ""
    err: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.returncode == 0


class AbortOutcome(Enum):
    ABORTED = "aborted"  # the shutdown really was cancelled
    NOTHING_PENDING = "nothing_pending"  # the countdown had run out, or never started
    FAILED = "failed"  # clearly failed
    UNKNOWN = "unknown"  # timed out: not known whether it was cancelled


def interpret_abort(result: SshResult) -> AbortOutcome:
    """Read an abort's SSH result as one of the four outcomes."""
    if result.timed_out:
        return AbortOutcome.UNKNOWN
    if result.returncode == 0:
        # Older powerctl.ps1: exit 0 but "ok (nothing pending)".
        if NOTHING_PENDING_MARK in result.out:
            return AbortOutcome.NOTHING_PENDING
        return AbortOutcome.ABORTED
    if result.returncode == EXIT_ABORT_NOTHING_PENDING and NOTHING_PENDING_MARK in result.out:
        return AbortOutcome.NOTHING_PENDING
    return AbortOutcome.FAILED


def abort_message(outcome: AbortOutcome) -> str:
    """What the dashboard says about a cancel request. Only a cancel that really
    happened may be called one."""
    if outcome is AbortOutcome.ABORTED:
        return "已取消關機。"
    if outcome is AbortOutcome.NOTHING_PENDING:
        return "沒有待處理的關機：倒數可能已經結束，設備正在關機或已關機。"
    if outcome is AbortOutcome.UNKNOWN:
        return "取消指令逾時，無法確認取消是否成功，請看設備目前的狀態。"
    return "取消失敗，關機可能仍會執行（原因在伺服器記錄）。"


# What the dashboard says when a cancel gives up a shutdown that was waiting for
# the user (or whose forced shutdown had not gone out yet): the task ends
# whatever the device answers, and the answer says what the device did. Keyed
# by AbortOutcome.value, plus "offline" (the device did not answer, nothing sent).
_ABANDON_MESSAGES = {
    AbortOutcome.ABORTED.value: "已放棄關機，設備上的關機也已取消。",
    AbortOutcome.NOTHING_PENDING.value: "已放棄關機。設備上沒有待處理的關機，會維持開機。",
    AbortOutcome.UNKNOWN.value: (
        "已放棄關機，但取消指令逾時，無法確認設備上是否還有待處理的關機，請看設備目前的狀態。"
    ),
    AbortOutcome.FAILED.value: (
        "已放棄關機，但取消指令沒有成功送出，設備上的關機可能仍會執行（原因在伺服器記錄）。"
    ),
    "offline": "已放棄關機。設備目前沒有回應，沒有送出取消指令。",
}


def abandon_message(outcome: str) -> str:
    """What the dashboard says about a cancel that gave the shutdown up."""
    return _ABANDON_MESSAGES.get(outcome, _ABANDON_MESSAGES[AbortOutcome.FAILED.value])


def failure_message(label: str, result: SshResult) -> str:
    """Why an action failed, for the task record. A timeout means the result is
    not known, which must not be worded as a failure. Nothing from ssh's own
    output goes in: that stays in the server log (plan 11.3)."""
    if result.timed_out:
        return f"{label}指令逾時，無法確認是否已生效，請看設備目前的狀態"
    return f"{label}指令沒有成功送出（SSH 連線或執行失敗，原因在伺服器記錄）"


def for_log(text: str) -> str:
    """What ssh printed, made safe for one log line: control characters (line
    breaks included, so no line can be forged) become spaces, and it is cut."""
    flat = _CONTROL_CHARS.sub(" ", text)
    if len(flat) > LOG_TEXT_MAX:
        return flat[:LOG_TEXT_MAX] + "..."
    return flat


class OfflineTracker:
    """N failed probes in a row make it offline; any success starts over."""

    def __init__(self, confirmations: int = OFFLINE_CONFIRMATIONS) -> None:
        if confirmations < 1:
            raise ValueError("confirmations must be >= 1")
        self.confirmations = confirmations
        self.failures = 0

    def observe(self, online: bool) -> bool:
        """Record one probe; True once offline is confirmed."""
        if online:
            self.failures = 0
            return False
        self.failures += 1
        return self.failures >= self.confirmations
