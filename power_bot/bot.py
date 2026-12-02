r"""Discord 遠端電源控制 Bot

指令：
    /wake     - 送出 Wake-on-LAN 封包喚醒主機
    /sleep    - 讓主機進入睡眠
    /shutdown - 讓主機關機（可取消；倒數結束後仍在線時可升級為強制關機）
    /abort    - 取消倒數中的關機
    /status   - 查詢主機電源狀態與控制通道是否正常

桌機端由 C:\powerctl\powerctl.ps1 以 SSH forced command 接收。
本檔案只送出白名單內的「動作代號」，不送完整指令列——即使這支 bot
被完全攻陷，能做的也只有 powerctl.ps1 白名單裡的那幾件事。
"""

import asyncio
import logging
import os
import socket

import discord
from discord import app_commands
from powerlogic import (
    AbortOutcome,
    OfflineTracker,
    SshResult,
    abort_message,
    failure_message,
    interpret_abort,
)

# ============================================================
# 設定區：請依你的環境修改以下數值
# ============================================================

GUILD_ID = 123456789012345678        # 伺服器 ID（右鍵伺服器圖示 → 複製伺服器 ID）
OWNER_ID = 234567890123456789        # 你的 Discord 使用者 ID

PC_MAC = "AA:BB:CC:00:11:22"         # PC 有線網卡 MAC
PC_LAN_IP = "192.168.0.123"           # PC 區網 IP
BROADCAST = "192.168.0.255"          # 區網廣播位址
PC_SSH_USER = "kevin"                # PC 的 Windows 使用者名稱

# 探測用埠。用 22 而不是 3389：Pi 本來就必須有桌機的 SSH 存取權，
# 探測埠與實際用到的能力對齊，日後把 RDP 的防火牆收緊也不會讓這支
# bot 靜默壞掉（把主機誤判成永遠離線）。
PROBE_PORT = 22

PROBE_INTERVAL = 3                   # 每隔幾秒探測一次
WAKE_TIMEOUT = 90                    # 喚醒後最多等待幾秒
SLEEP_TIMEOUT = 40                   # 送出睡眠後等主機離線的上限
SHUTDOWN_TIMEOUT = 60                # 取消窗口關閉後，還等多久才判定倒數結束後仍在線
FORCE_TIMEOUT = 45                   # 強制關機後等主機離線的上限
BUTTON_TIMEOUT = 300                 # 按鈕閒置多久後失效

# 須與 powerctl.ps1 的 $ShutdownGraceSeconds 一致
SHUTDOWN_GRACE = 20

# 「取消關機」按鈕實際有效的窗口。必須明顯小於 SHUTDOWN_GRACE：
# 倒數一旦跑完，Windows 就不接受 shutdown /a 了，而 SSH 往返本身也要
# 一兩秒，所以留 3 秒餘裕，避免出現「按了但來不及生效」的情況。
ABORT_WINDOW = SHUTDOWN_GRACE - 3

# 對外顯示的秒數。刻意小於 ABORT_WINDOW：告訴你 15 秒，實際受理到 17 秒，
# 讓「按下去到指令抵達桌機」的那一兩秒往返有地方吸收。
# 這個落差是故意的，不要為了「一致」把它改成 ABORT_WINDOW。
ABORT_WINDOW_DISPLAY = 15

# 回應是否為臨時訊息（ephemeral）。
#   False = 留在頻道裡當操作紀錄：重開 Discord 也還在、跨裝置看得到、可搜尋，
#           而且按鈕不會因為重整 client 就消失。
#   True  = 只有你看得到、重開 Discord 就消失、不留任何歷史。
EPHEMERAL_REPLIES = False

# 動作代號：必須與 powerctl.ps1 的白名單完全一致
CMD_PING = "ping"
CMD_SLEEP = "sleep"
CMD_SHUTDOWN = "shutdown"
CMD_SHUTDOWN_FORCE = "shutdown-force"
CMD_ABORT = "abort"

TOKEN = os.environ["DISCORD_TOKEN"]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("powerbot")


# ============================================================
# 底層功能
# ============================================================

def send_magic_packet(mac: str, broadcast: str) -> None:
    """送出 Wake-on-LAN magic packet。"""
    raw = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(raw) != 6:
        raise ValueError(f"MAC 位址格式錯誤：{mac!r}")
    packet = b"\xff" * 6 + raw * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast, 9))


async def is_online(ip: str, port: int = PROBE_PORT, timeout: float = 1.5) -> bool:
    """以 TCP 連線探測主機是否在線（比 ping 可靠，不受 ICMP 封鎖影響）。"""
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, port), timeout=timeout
        )
        writer.close()
        await writer.wait_closed()
        return True
    except (TimeoutError, OSError):
        return False


async def run_ssh(action: str, timeout: float = 20.0) -> SshResult:
    """在 PC 上執行一個動作代號，回傳 SshResult。

    action 只能是本檔案頂端定義的 CMD_* 常數。絕對不要把使用者輸入傳
    進來——本地雖然用 create_subprocess_exec 不經 shell，但 ssh 會把
    字串交給「遠端」處理。遠端的 forced command dispatcher 是第二道
    防線，不是唯一一道。
    """
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ssh",
            "-o", "BatchMode=yes",              # 不互動詢問密碼，失敗就直接返回
            "-o", "StrictHostKeyChecking=yes",  # 只信任 known_hosts 裡既有的金鑰
            "-o", "ConnectTimeout=10",
            f"{PC_SSH_USER}@{PC_LAN_IP}",
            action,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        out = stdout.decode(errors="replace").strip()
        err = stderr.decode(errors="replace").strip()
        if proc.returncode == 0:
            return SshResult(0, out, err)
        return SshResult(proc.returncode, out, err or f"ssh 結束碼 {proc.returncode}")
    except TimeoutError:
        # wait_for 只取消等待，不會結束子行程；不殺掉的話 ssh 會一直掛著。
        await _kill(proc)
        # 逾時不代表動作沒生效（命令可能已經送到桌機），所以標記為「結果不明」
        return SshResult(None, "", "SSH 逾時", timed_out=True)
    except OSError as exc:
        return SshResult(None, "", str(exc))


async def _kill(proc: "asyncio.subprocess.Process | None") -> None:
    """結束子行程並回收，避免留下殭屍行程。"""
    if proc is None or proc.returncode is not None:
        return
    try:
        proc.kill()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=5)
    except (TimeoutError, OSError):
        log.warning("無法回收逾時的 ssh 子行程")


async def send_action(action: str) -> SshResult:
    """送出動作並記錄結果。失敗細節只寫進 log，不回傳給 Discord。"""
    result = await run_ssh(action)
    if result.ok:
        log.info("動作 %s 成功（回應：%s）", action, result.out or "(空)")
    elif result.timed_out:
        log.error("動作 %s 逾時，結果不明", action)
    else:
        # stderr 可能含內網位址、路徑、金鑰指紋，只留在 Pi 的 log 裡
        log.error("動作 %s 失敗：%s", action, result.err)
    return result


async def do_abort() -> AbortOutcome:
    """送出 abort 並判讀結果。/abort 指令與取消按鈕共用，兩邊的說法才會一致。"""
    result = await send_action(CMD_ABORT)
    outcome = interpret_abort(result)
    log.info("取消關機結果：%s（回應：%s）", outcome.value, result.out or "(空)")
    return outcome


# ============================================================
# 等待輔助
# ============================================================

async def wait_until_online(timeout: float) -> bool:
    """等到主機上線，回傳是否成功。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        await asyncio.sleep(PROBE_INTERVAL)
        if await is_online(PC_LAN_IP):
            return True
    return False


async def wait_any(events: "list[asyncio.Event]", timeout: float) -> None:
    """等到任一 event 被設定或逾時。純粹用來縮短等待，是哪一個由呼叫端自己檢查。"""
    tasks = [asyncio.create_task(event.wait()) for event in events]
    try:
        await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        # 等被取消的 task 真的收尾，避免留下 pending task 的警告
        await asyncio.gather(*tasks, return_exceptions=True)


async def wait_until_offline(
    timeout: float,
    view: "ActionView | None" = None,
    abort_event: "asyncio.Event | None" = None,
) -> str:
    """等到主機離線、使用者按下按鈕、關機被外部取消、或逾時。

    回傳 "offline" / "pressed" / "aborted" / "timeout"。
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout

    # 先查 aborted 再查 pressed：兩者同時發生時（例如按了按鈕又打了 /abort），
    # 回報「由 /abort 取消」比較貼近實際發生的事。
    watched: list[tuple[str, asyncio.Event]] = []
    if abort_event is not None:
        watched.append(("aborted", abort_event))
    if view is not None:
        watched.append(("pressed", view.pressed))

    # 單次探測失敗不算離線（封包遺失、桌機瞬間忙碌），要連續失敗才算
    tracker = OfflineTracker()

    while loop.time() < deadline:
        for name, event in watched:
            if event.is_set():
                return name
        if tracker.observe(await is_online(PC_LAN_IP)):
            return "offline"
        if not watched:
            await asyncio.sleep(PROBE_INTERVAL)
        else:
            # 分段等待，讓事件在下一次探測之前就能被察覺
            await wait_any([event for _, event in watched], PROBE_INTERVAL)

    return "timeout"


# ============================================================
# 按鈕
# ============================================================

class ActionView(discord.ui.View):
    """按鈕只負責記錄「被按了」，所有訊息編輯統一由指令本體處理，
    避免兩邊同時改同一則訊息互相蓋掉。"""

    def __init__(self, timeout: float = BUTTON_TIMEOUT) -> None:
        super().__init__(timeout=timeout)
        self.pressed = asyncio.Event()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # 按鈕不會繼承斜線指令的權限檢查，任何看得到訊息的人都能點，
        # 所以這裡必須自己再驗一次。
        if interaction.user.id != OWNER_ID:
            log.warning(
                "未授權的按鈕操作：%r (%s)", str(interaction.user), interaction.user.id
            )
            # 這則固定 ephemeral：拒絕訊息沒有留存價值，紀錄在 Pi 的 log 裡
            # 已經足夠（含使用者名稱與 ID），沒必要在頻道留下噪音。
            await interaction.response.send_message("未授權。", ephemeral=True)
            return False
        return True

    async def _press(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        self.pressed.set()
        self.stop()


class AbortView(ActionView):
    @discord.ui.button(label="取消關機", style=discord.ButtonStyle.secondary)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._press(interaction)


class ForceView(ActionView):
    @discord.ui.button(
        label="強制關機（未存檔資料會遺失）", style=discord.ButtonStyle.danger
    )
    async def force(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._press(interaction)


# ============================================================
# Bot 本體
# ============================================================

class PowerBot(discord.Client):
    def __init__(self) -> None:
        # 只使用斜線指令，不需要任何 Intent
        super().__init__(intents=discord.Intents.none())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self) -> None:
        guild = discord.Object(id=GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)      # 指定 guild 可即時生效
        log.info("斜線指令已同步至 guild %s", GUILD_ID)

    async def on_ready(self) -> None:
        log.info("已登入：%s", self.user)


client = PowerBot()


def owner_only():
    """權限白名單：只有 OWNER_ID 本人能執行。"""
    async def predicate(interaction: discord.Interaction) -> bool:
        if interaction.user.id != OWNER_ID:
            log.warning(
                "未授權存取：%r (%s)", str(interaction.user), interaction.user.id
            )
            await interaction.response.send_message("未授權。", ephemeral=True)
            return False
        return True
    return app_commands.check(predicate)


@client.tree.command(name="wake", description="遠端喚醒主機")
@app_commands.guild_only()
@owner_only()
async def wake(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=EPHEMERAL_REPLIES)

    if await is_online(PC_LAN_IP):
        await interaction.edit_original_response(content="主機已在運作中。")
        return

    await interaction.edit_original_response(content="已送出喚醒封包，等待主機就緒...")

    try:
        for _ in range(3):                     # 重送三次，避免封包遺失
            send_magic_packet(PC_MAC, BROADCAST)
            await asyncio.sleep(0.3)
    except (OSError, ValueError):
        log.exception("送出 magic packet 失敗")
        await interaction.edit_original_response(content="喚醒封包送出失敗，詳見 log。")
        return

    if await wait_until_online(WAKE_TIMEOUT):
        await interaction.edit_original_response(content="開機完成，已可連線。")
    else:
        await interaction.edit_original_response(
            content=f"逾時：{WAKE_TIMEOUT} 秒內未偵測到主機，請檢查狀態。"
        )


@client.tree.command(name="sleep", description="讓主機進入睡眠")
@app_commands.guild_only()
@owner_only()
async def sleep(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=EPHEMERAL_REPLIES)

    if not await is_online(PC_LAN_IP):
        await interaction.edit_original_response(content="主機目前未運作。")
        return

    await interaction.edit_original_response(content="正在送出睡眠指令...")

    sleep_result = await send_action(CMD_SLEEP)
    if not sleep_result.ok:
        await interaction.edit_original_response(content=failure_message("睡眠", sleep_result))
        return

    if await wait_until_offline(SLEEP_TIMEOUT) == "offline":
        await interaction.edit_original_response(content="主機已進入睡眠。")
    else:
        await interaction.edit_original_response(
            content="指令已送出，但主機仍在回應，可能被程式阻擋。"
        )


# 進行中的 /shutdown 用來接收「關機已被 /abort 取消」的通知。
#
# 沒有這條連線的話，/shutdown 只看得到「主機還在線」：你用 /abort 取消之後，
# 它會照樣走完流程，先說「已超過可取消時間，關機執行中」，再判定成「關機被
# 仍在線」，然後遞出一顆強制關機按鈕——而你剛剛才明確表示不要關機。
#
# 只有一台主機、一個使用者，所以單一槽位就夠了。
active_shutdown: "asyncio.Event | None" = None


@client.tree.command(name="shutdown", description="讓主機關機")
@app_commands.guild_only()
@owner_only()
async def shutdown(interaction: discord.Interaction) -> None:
    global active_shutdown

    await interaction.response.defer(ephemeral=EPHEMERAL_REPLIES)

    if not await is_online(PC_LAN_IP):
        await interaction.edit_original_response(content="主機目前未運作。")
        return

    # 送出的是 shutdown /s /t 20：/t 大於 0 時 Windows 隱含 /f，倒數結束後程式
    # 會被直接關閉，擋不住（見規劃書 14.3），倒數中取消是唯一的保護。
    # 倒數結束後主機若仍在線（例如被 shutdown /a 取消或關機很慢），下面會偵測到
    # 並提供強制關機。
    shutdown_result = await send_action(CMD_SHUTDOWN)
    if not shutdown_result.ok:
        await interaction.edit_original_response(
            content=failure_message("關機", shutdown_result)
        )
        return

    abort_signal = asyncio.Event()
    active_shutdown = abort_signal
    try:
        await run_shutdown(interaction, abort_signal)
    finally:
        # 不論從哪條路徑離開都要把槽位清掉，否則下一次 /abort 會去設定一個
        # 早就沒人在等的 event。只清自己放進去的那個，避免蓋掉之後另一次
        # /shutdown 註冊的訊號。
        if active_shutdown is abort_signal:
            active_shutdown = None


async def run_shutdown(
    interaction: discord.Interaction, abort_signal: asyncio.Event
) -> None:
    """/shutdown 的主體。抽出來是為了讓上面的 finally 一定跑得到。"""
    # 第一階段：倒數還沒跑完，取消才有意義
    abort_view = AbortView(timeout=ABORT_WINDOW + 5)
    await interaction.edit_original_response(
        content=(
            f"已送出關機指令，{SHUTDOWN_GRACE} 秒後生效。\n"
            f"請在 {ABORT_WINDOW_DISPLAY} 秒內決定是否取消。"
        ),
        view=abort_view,
    )

    result = await wait_until_offline(ABORT_WINDOW, abort_view, abort_signal)

    # 過了這行按鈕就不該再有作用，立刻釋放它的逾時計時器。
    # 對已停止的 view 再呼叫一次是安全的（按下按鈕的路徑已經停過）。
    abort_view.stop()

    if result == "aborted":
        await interaction.edit_original_response(
            content="已取消關機（由 /abort 取消）。", view=None
        )
        return

    countdown_over = False
    if result == "pressed":
        outcome = await do_abort()
        if outcome is AbortOutcome.NOTHING_PENDING:
            # 按鈕按得太晚：倒數已跑完，關機正在進行。不能說「已取消」，
            # 也不能就此結束，接下來照常等主機關機（或倒數後仍在線）。
            countdown_over = True
            await interaction.edit_original_response(
                content=f"來不及取消：{abort_message(outcome)}\n等待關機結果...",
                view=None,
            )
        else:
            await interaction.edit_original_response(
                content=abort_message(outcome), view=None
            )
            return

    if result == "offline":
        await interaction.edit_original_response(content="主機已關機。", view=None)
        return

    # 取消窗口關閉。這裡一定要把按鈕收掉：倒數跑完之後 Windows 就不接受
    # shutdown /a 了，留著按鈕等於提供一個必然失敗的選項，而且按下去會讓
    # 主流程提早 return，再也不會回報關機到底成功沒有。
    if not countdown_over:
        await interaction.edit_original_response(
            content=f"已超過可取消時間，關機執行中（最多再等 {SHUTDOWN_TIMEOUT} 秒）...",
            view=None,
        )

    # 第二階段：單純等關機完成。仍然要聽 abort_signal——關機很慢、尚未真的
    # 開始時，shutdown /a 有機會還吃得下去。
    result = await wait_until_offline(SHUTDOWN_TIMEOUT, abort_event=abort_signal)

    if result == "aborted":
        await interaction.edit_original_response(content="已取消關機（由 /abort 取消）。")
        return

    if result == "offline":
        await interaction.edit_original_response(content="主機已關機。")
        return

    # 倒數結束後仍在線（不是程式阻擋；例如被 shutdown /a 取消或關機很慢），提供升級選項
    log.warning("優雅關機在 %s 秒後仍未生效，等待使用者決定是否強制", SHUTDOWN_TIMEOUT)
    force_view = ForceView()
    await interaction.edit_original_response(
        content=(
            "關機被程式阻擋（可能有未存檔的檔案）。\n"
            "強制關機會直接結束所有程式，未存檔的內容會遺失。"
        ),
        view=force_view,
    )

    # 按鈕與 /abort 都可能先到；等哪一個先發生，再回頭看是誰。
    await wait_any([abort_signal, force_view.pressed], BUTTON_TIMEOUT)
    force_view.stop()

    if abort_signal.is_set():
        await interaction.edit_original_response(
            content="已取消關機（由 /abort 取消）。", view=None
        )
        return

    if not force_view.pressed.is_set():
        await interaction.edit_original_response(
            content=(
                f"關機被程式阻擋，且 {BUTTON_TIMEOUT} 秒內未收到指示，已放棄。\n"
                "主機仍在運作，可重新執行 /shutdown。"
            ),
            view=None,
        )
        return

    await interaction.edit_original_response(content="正在強制關機...", view=None)

    force_result = await send_action(CMD_SHUTDOWN_FORCE)
    if not force_result.ok:
        await interaction.edit_original_response(
            content=failure_message("強制關機", force_result)
        )
        return

    if await wait_until_offline(FORCE_TIMEOUT) == "offline":
        await interaction.edit_original_response(content="主機已強制關機。")
    else:
        await interaction.edit_original_response(
            content="強制關機已送出，但主機仍在回應，請檢查狀態。"
        )


@client.tree.command(name="abort", description="取消倒數中的關機")
@app_commands.guild_only()
@owner_only()
async def abort(interaction: discord.Interaction) -> None:
    """按鈕依附的訊息若已失效（例如 bot 中途重啟過），用這個指令救。"""
    await interaction.response.defer(ephemeral=EPHEMERAL_REPLIES)

    if not await is_online(PC_LAN_IP):
        await interaction.edit_original_response(content="主機目前未運作。")
        return

    outcome = await do_abort()

    if outcome is AbortOutcome.ABORTED and active_shutdown is not None:
        # 真的取消掉了才通知進行中的 /shutdown，讓那則訊息也一起收尾。
        # NOTHING_PENDING 代表倒數早就跑完、Windows 不再接受 shutdown /a，
        # 這時候把 /shutdown 的訊息改成「已取消」會是謊話——它該繼續等
        # 關機到底有沒有成功。
        active_shutdown.set()
        log.info("已通知進行中的 /shutdown：關機由 /abort 取消")

    await interaction.edit_original_response(content=abort_message(outcome))


@client.tree.command(name="status", description="查詢主機電源狀態")
@app_commands.guild_only()
@owner_only()
async def status(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=EPHEMERAL_REPLIES)

    if not await is_online(PC_LAN_IP):
        await interaction.edit_original_response(content="主機：睡眠或關機")
        return

    # 順便驗證控制通道，避免「看起來在線但其實 /sleep 送不進去」
    ping = await run_ssh(CMD_PING, timeout=15.0)
    if ping.ok:
        await interaction.edit_original_response(content="主機：運作中（控制通道正常）")
    else:
        log.error("控制通道異常：%s", ping.err)
        await interaction.edit_original_response(
            content="主機：運作中（⚠ SSH 控制通道異常，詳見 log）"
        )


@client.tree.error
async def on_app_command_error(
    interaction: discord.Interaction, error: Exception
) -> None:
    if isinstance(error, app_commands.CheckFailure):
        return                                  # 白名單已回應過，不重複處理
    log.exception("指令執行錯誤", exc_info=error)
    if interaction.response.is_done():
        await interaction.edit_original_response(content="執行時發生非預期錯誤。")
    else:
        await interaction.response.send_message(
            "執行時發生非預期錯誤。", ephemeral=EPHEMERAL_REPLIES
        )


client.run(TOKEN, log_handler=None)
