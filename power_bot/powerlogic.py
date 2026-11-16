"""bot.py 的純邏輯：結果判讀與連續探測規則。

刻意不 import discord，也不碰 SSH／網路，讓單元測試不需要任何外部依賴。
部署時必須與 bot.py 放在同一個資料夾（Pi 上的 /home/kevin/power）。

與 powerctl.ps1 的結束碼約定（abort）：
    0  已取消關機，stdout 為 "ok"
    2  本來就沒有待處理的關機（shutdown /a 回 1116），stdout 為 "nothing pending"
    1  其他失敗，stderr 帶有原因
    255 / 其他 ssh 本身的錯誤（連線失敗等）
舊版 powerctl.ps1 以 exit 0 加 "ok (nothing pending)" 表示沒有待處理，這裡也能判讀。
"""

from dataclasses import dataclass
from enum import Enum

EXIT_ABORT_NOTHING_PENDING = 2
NOTHING_PENDING_MARK = "nothing pending"

# 連續幾次探測失敗才判定離線。單次失敗（封包遺失、桌機忙碌）不算。
OFFLINE_CONFIRMATIONS = 2


@dataclass(frozen=True)
class SshResult:
    """一次 SSH 動作的結果。returncode 為 None 代表沒有取得結束碼（逾時或無法啟動）。"""

    returncode: int | None
    out: str = ""
    err: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.returncode == 0


class AbortOutcome(Enum):
    ABORTED = "aborted"  # 確實取消了
    NOTHING_PENDING = "nothing_pending"  # 沒有待處理的關機（倒數已跑完或從未開始）
    FAILED = "failed"  # 明確失敗
    UNKNOWN = "unknown"  # 逾時，不知道有沒有取消成功


def interpret_abort(result: SshResult) -> AbortOutcome:
    """把 abort 的 SSH 結果判讀成四種情況之一。"""
    if result.timed_out:
        return AbortOutcome.UNKNOWN
    if result.returncode == 0:
        # 相容舊版 powerctl.ps1：exit 0 但輸出 "ok (nothing pending)"
        if NOTHING_PENDING_MARK in result.out:
            return AbortOutcome.NOTHING_PENDING
        return AbortOutcome.ABORTED
    if result.returncode == EXIT_ABORT_NOTHING_PENDING and NOTHING_PENDING_MARK in result.out:
        return AbortOutcome.NOTHING_PENDING
    return AbortOutcome.FAILED


def abort_message(outcome: AbortOutcome) -> str:
    """/abort 指令與按鈕共用的回覆文字。"""
    if outcome is AbortOutcome.ABORTED:
        return "已取消關機。"
    if outcome is AbortOutcome.NOTHING_PENDING:
        return "沒有待處理的關機：倒數可能已經結束，主機正在關機或已關機。"
    if outcome is AbortOutcome.UNKNOWN:
        return "取消指令逾時，無法確認取消是否成功，請用 /status 確認。"
    return "取消失敗，關機可能仍會執行，詳見 log。"


def failure_message(label: str, result: SshResult) -> str:
    """一般動作失敗時的文字。逾時代表結果不明，不能說成「失敗」。"""
    if result.timed_out:
        return f"{label}指令逾時，無法確認是否已生效，請用 /status 確認。"
    return f"{label}指令執行失敗，詳見 log。"


class OfflineTracker:
    """連續 N 次探測失敗才算離線；任何一次成功就歸零。"""

    def __init__(self, confirmations: int = OFFLINE_CONFIRMATIONS) -> None:
        if confirmations < 1:
            raise ValueError("confirmations 必須 >= 1")
        self.confirmations = confirmations
        self.failures = 0

    def observe(self, online: bool) -> bool:
        """記錄一次探測結果，回傳是否已確認離線。"""
        if online:
            self.failures = 0
            return False
        self.failures += 1
        return self.failures >= self.confirmations
