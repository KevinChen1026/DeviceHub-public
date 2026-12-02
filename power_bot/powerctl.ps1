<#
    powerctl.ps1 — 桌機端電源控制 dispatcher

    由 sshd 透過 authorized_keys 的 forced command 呼叫，指令內容從
    $env:SSH_ORIGINAL_COMMAND 讀取。白名單以外的一律拒絕。

    安裝方式見檔案最下方的說明區塊。

    允許的指令：
        ping            - 連通性測試，不動電源（驗證 forced command 有沒有接對）
        sleep           - 進入睡眠
        shutdown        - 關機：倒數 20 秒，倒數中可以用 abort 取消；倒數結束會直接
                          關閉程式，未存檔的資料會遺失（見 $ShutdownGraceSeconds 的說明）
        shutdown-force  - 強制關機，未存檔資料會遺失（倒數結束後主機仍在線時的逃生出口）
        abort           - 取消倒數中的關機
#>

$ErrorActionPreference = 'Stop'

# ------------------------------------------------------------
# 設定
# ------------------------------------------------------------

$LogFile = 'C:\powerctl\powerctl.log'

# 延遲幾秒才真的動電源。目的是讓 ssh 有時間把 exit code 送回 Pi，
# 否則連線會在回應送出前就被切斷，bot 端會誤判成執行失敗。
$ActionDelaySeconds = 3

# 關機的倒數秒數（shutdown.exe /t），也就是 abort 來得及取消的時間。
# 注意：/t 大於 0 時 Windows 會隱含 /f，倒數結束後未存檔的程式會被直接結束，
# 不會被擋住（2026-11-30 在桌機實測確認）。所以倒數期間按取消是唯一的保護；
# 這個行為與 Discord 機器人一直以來相同，決定接受（個人使用，2026-12-01）。
# 必須與 Pi 端 server/app/core/power.py 的 SHUTDOWN_GRACE_S、
# power_bot/bot.py 的 SHUTDOWN_GRACE 一致；有測試比對。
$ShutdownGraceSeconds = 20


# ------------------------------------------------------------
# 稽核記錄
# ------------------------------------------------------------

function Write-AuditLog {
    param([string]$Message)

    # 記錄失敗不能影響指令本身，整段包起來吞掉例外
    try {
        # 來源字串可能含控制字元，清掉避免偽造 log 行
        $safe = ($Message -replace '[\x00-\x1f]', ' ')
        if ($safe.Length -gt 200) { $safe = $safe.Substring(0, 200) + '...' }

        $line = '{0}  {1}  {2}' -f `
            (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'),
            ($env:SSH_CLIENT -replace '[\x00-\x1f]', ' '),
            $safe

        Add-Content -Path $LogFile -Value $line -Encoding utf8
    } catch { }
}

function Deny {
    param([string]$Reason)
    Write-AuditLog "DENIED  $Reason"
    [Console]::Error.WriteLine('denied')
    exit 1
}

# 執行原生指令並吞掉 stdout/stderr，只留下 $LASTEXITCODE。
#
# 必要性：shutdown.exe 有些情況會寫 stderr（例如 /a 但沒有待處理的關機），
# PowerShell 5.1 會把原生指令的 stderr 包成 NativeCommandError，在
# $ErrorActionPreference = 'Stop' 之下變成終止性錯誤，腳本會死在那一行、
# 來不及回傳 exit 0，bot 端就誤判成執行失敗。用 cmd 先把輸出導掉，
# PowerShell 就只會看到結束碼。
function Invoke-Quiet {
    param([Parameter(Mandatory)][string]$CommandLine)
    cmd.exe /c "$CommandLine >nul 2>&1"
}

# 把動作丟到獨立行程延遲執行，讓本腳本可以立刻回傳 exit 0
function Invoke-Detached {
    param([string]$Command)
    $line = 'powershell.exe -NoProfile -NonInteractive -Command "Start-Sleep -Seconds {0}; {1}"' -f `
        $ActionDelaySeconds, $Command
    $result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
        -Arguments @{ CommandLine = $line }
    if ($result.ReturnValue -ne 0) {
        throw "Win32_Process.Create failed rc=$($result.ReturnValue)"
    }
}


# ------------------------------------------------------------
# 主流程
# ------------------------------------------------------------

$raw = $env:SSH_ORIGINAL_COMMAND

# 空的代表對方試圖開互動式 shell，而不是執行指令
if ([string]::IsNullOrWhiteSpace($raw)) {
    Deny 'empty command (interactive login attempt)'
}

$cmd = $raw.Trim().ToLowerInvariant()

switch -CaseSensitive ($cmd) {

    'ping' {
        Write-AuditLog 'ping'
        Write-Output 'ok'
        exit 0
    }

    'sleep' {
        Write-AuditLog 'sleep'
        # 注意：若系統啟用了休眠，SetSuspendState 會變成休眠(S4)而不是睡眠(S3)。
        # 要真的睡眠請先在桌機執行： powercfg /hibernate off
        Invoke-Detached 'rundll32.exe powrprof.dll,SetSuspendState 0,1,0'
        Write-Output 'ok'
        exit 0
    }

    'shutdown' {
        Write-AuditLog 'shutdown (graceful)'
        # 這裡沒有寫 /f，但 /t 大於 0 時 Windows 會隱含 /f：倒數結束後有未存檔
        # 資料的程式也會被直接結束，不會跳出「應用程式阻止關機」畫面。所以
        # 「被擋住 → 提供強制關機」這條路在桌機上不會發生（下面的 shutdown-force
        # 仍可用於真的被擋住的情況）。要避免丟資料只能在倒數中 abort。
        Invoke-Quiet "shutdown.exe /s /t $ShutdownGraceSeconds"
        if ($LASTEXITCODE -ne 0) {
            Write-AuditLog "shutdown failed rc=$LASTEXITCODE"
            [Console]::Error.WriteLine("shutdown failed rc=$LASTEXITCODE")
            exit 1
        }
        Write-Output 'ok'
        exit 0
    }

    'shutdown-force' {
        Write-AuditLog 'shutdown (FORCED)'
        # 逃生出口：強制結束所有程式，未存檔的資料會遺失。
        # 只在倒數結束後主機仍在線（例如關機被 abort 或很慢）、由使用者明確確認後才會送出。
        # 先取消可能還掛著的優雅關機倒數，否則這次會被「已有關機排程」擋掉。
        # 沒有待處理關機時 /a 會回 1116，屬正常情況，忽略。
        Invoke-Quiet 'shutdown.exe /a'
        Invoke-Quiet "shutdown.exe /s /f /t $ActionDelaySeconds"
        if ($LASTEXITCODE -ne 0) {
            Write-AuditLog "shutdown-force failed rc=$LASTEXITCODE"
            [Console]::Error.WriteLine("shutdown-force failed rc=$LASTEXITCODE")
            exit 1
        }
        Write-Output 'ok'
        exit 0
    }

    'abort' {
        Write-AuditLog 'abort'
        # 取消倒數中的關機。誤送 /shutdown 時來得及反悔。
        # 結束碼約定（bot 端 powerlogic.interpret_abort 依此判讀）：
        #   0 = 已取消（stdout: ok）
        #   2 = 本來就沒有待處理的關機（shutdown /a 回 1116；stdout: nothing pending）
        #   1 = 其他失敗（stderr 帶原因）
        # 不能把非 0 一律當成「沒有待處理」：倒數在最後一兩秒時取消不了，
        # 呼叫端必須能分辨「取消成功」與「來不及」。
        Invoke-Quiet 'shutdown.exe /a'
        $abortRc = $LASTEXITCODE
        if ($abortRc -eq 0) {
            Write-Output 'ok'
            exit 0
        }
        if ($abortRc -eq 1116) {
            Write-AuditLog 'abort: nothing pending'
            Write-Output 'nothing pending'
            exit 2
        }
        Write-AuditLog "abort failed rc=$abortRc"
        [Console]::Error.WriteLine("abort failed rc=$abortRc")
        exit 1
    }

    default {
        Deny $raw
    }
}


<#
============================================================
安裝說明
============================================================

1. 關掉休眠，否則 sleep 會變成休眠：

       powercfg /hibernate off

2. 把 Pi 的公鑰加到 authorized_keys，前面掛上 forced command。

   ⚠ 重要：如果 kevin 這個帳號是「系統管理員」，Windows 的 sshd
   讀的不是 ~/.ssh/authorized_keys，而是：

       C:\ProgramData\ssh\administrators_authorized_keys

   放錯檔案會出現「金鑰明明對卻一直要密碼」的症狀。

   內容為單獨一行（`ssh-ed25519 AAAA...` 換成 Pi 的實際公鑰）：

       command="powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\powerctl\powerctl.ps1",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-user-rc,no-pty ssh-ed25519 AAAA... powerbot@pi5

3. 若用的是 administrators_authorized_keys，必須修正該檔 ACL，
   否則 sshd 會因權限過寬而拒絕使用它：

       icacls C:\ProgramData\ssh\administrators_authorized_keys /inheritance:r
       icacls C:\ProgramData\ssh\administrators_authorized_keys /grant "Administrators:F" /grant "SYSTEM:F"

4. 從 Pi 上驗證（依序）：

       ssh kevin@192.168.0.124 ping        → 應回 ok
       ssh kevin@192.168.0.124 whoami      → 應回 denied 且 exit code 1
       ssh kevin@192.168.0.124             → 應回 denied，不給 shell
       ssh kevin@192.168.0.124 sleep       → 應回 ok，數秒後桌機睡著

5. bot 端對應把 SLEEP_CMD 改成字串 "sleep"（不再是整串 rundll32 指令）。

6. 若要 /shutdown 之後還能用 WoL 喚醒，記得在桌機處理 S5 喚醒：
   BIOS 開啟 Wake on Magic Packet、網卡內容的電源管理允許喚醒，
   並關閉快速啟動（powercfg /hibernate off 已順帶處理掉快速啟動）。
#>
