<#
    powerctl.ps1 — 桌機端電源控制 dispatcher

    由 sshd 透過 authorized_keys 的 forced command 呼叫，指令內容從
    $env:SSH_ORIGINAL_COMMAND 讀取。白名單以外的一律拒絕。

    安裝方式見檔案最下方的說明區塊。

    允許的指令：
        ping            - 連通性測試，不動電源（驗證 forced command 有沒有接對）
        sleep           - 進入睡眠
        shutdown        - 優雅關機：腳本自己倒數 20 秒，再 shutdown /s /t 0，
                          有未存檔資料的程式可以擋下來
        shutdown-force  - 強制關機，未存檔資料會遺失（graceful 被擋時的逃生出口）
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

# 優雅關機前的倒數秒數，由本腳本自己倒數（見 Start-ShutdownCountdown）。
# 不能把這個數字交給 shutdown.exe 的 /t：/t 大於 0 時 Windows 會隱含 /f，
# 未存檔的程式會被直接結束（2026-11-30 在桌機實測確認）。
# 必須與 Pi 端 server/app/core/power.py 的 SHUTDOWN_GRACE_S、
# power_bot/bot.py 的 SHUTDOWN_GRACE 一致；有測試比對。
$ShutdownGraceSeconds = 20

# 倒數進行中的標記檔。存在代表倒數還沒結束、也還沒被取消。倒數程序（時間到）與
# abort（使用者取消）都要先把它刪掉才算數；檔案只能被刪一次，所以兩者只有一方
# 會成功，不會出現「說取消了、卻還是關機」。
$PendingFile = 'C:\powerctl\shutdown.pending'

# 標記檔超過這個年紀就視為殘留（例如倒數期間主機當機重開），不再當成可取消的倒數。
$PendingMaxAgeSeconds = $ShutdownGraceSeconds + 40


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
# 關機倒數（本腳本自己做）
# ------------------------------------------------------------

# 把倒數標記檔刪掉。回傳 $true 的只有「真的刪到」的那一個呼叫者。
function Remove-PendingCountdown {
    try {
        Remove-Item -LiteralPath $PendingFile -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

# 是否有一個還在進行的倒數（標記檔存在，而且不是殘留的舊檔）。
function Test-PendingCountdown {
    try {
        $age = ((Get-Date) - (Get-Item -LiteralPath $PendingFile -ErrorAction Stop).LastWriteTime).TotalSeconds
        return ($age -le $PendingMaxAgeSeconds)
    } catch {
        return $false
    }
}

# 開始倒數：寫標記檔，再開一個獨立程序等 $ShutdownGraceSeconds 秒；時間到若標記檔
# 還在（沒被 abort 取消）就執行 shutdown /s /t 0。/t 0 不隱含 /f，有未存檔資料的
# 程式可以擋住關機（2026-12-01 在桌機實測確認）。
# 獨立程序用 Win32_Process.Create 建立，與 Invoke-Detached 一樣不會在 ssh 連線
# 結束時被一起結束；本函式立刻回傳，讓 exit code 來得及送回 Pi。
function Start-ShutdownCountdown {
    Set-Content -LiteralPath $PendingFile -Value (Get-Date -Format 'o') -Encoding ascii
    # -EncodedCommand：程式碼經 Base64 傳遞，不必處理巢狀引號。
    $code = @"
Start-Sleep -Seconds $ShutdownGraceSeconds
try { Remove-Item -LiteralPath '$PendingFile' -ErrorAction Stop } catch { exit 0 }
try { Add-Content -LiteralPath '$LogFile' -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  countdown over: shutdown /s /t 0') -Encoding utf8 } catch { }
cmd.exe /c "shutdown.exe /s /t 0 >nul 2>&1"
"@
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($code))
    $line = "powershell.exe -NoProfile -NonInteractive -EncodedCommand $encoded"
    $result = Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
        -Arguments @{ CommandLine = $line }
    if ($result.ReturnValue -ne 0) {
        # 沒有倒數程序，標記檔就不該留著，否則 abort 會「取消」一個不存在的倒數。
        Remove-PendingCountdown | Out-Null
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
        Write-AuditLog "shutdown (graceful, countdown $ShutdownGraceSeconds s by this script)"
        # 優雅關機：倒數結束才送 shutdown /s /t 0（不隱含 /f），有未存檔資料的
        # 程式可以擋下來，避免遠端誤關造成資料遺失。倒數由腳本自己做，原因見
        # $ShutdownGraceSeconds 的註解。
        # 被擋住時機器會停在「應用程式阻止關機」畫面，Pi 端輪詢會發現主機
        # 仍在線並提供「強制關機」升級選項，對應下面的 shutdown-force。
        try {
            Start-ShutdownCountdown
        } catch {
            Write-AuditLog "shutdown failed: $($_.Exception.Message)"
            [Console]::Error.WriteLine('shutdown failed')
            exit 1
        }
        Write-Output 'ok'
        exit 0
    }

    'shutdown-force' {
        Write-AuditLog 'shutdown (FORCED)'
        # 逃生出口：強制結束所有程式，未存檔的資料會遺失。
        # 只在 graceful 被擋下之後、由使用者在 Discord 明確點擊才會送出。
        # 先取消本腳本還沒結束的倒數，否則倒數結束後會再送一次關機。
        Remove-PendingCountdown | Out-Null
        # 再取消可能還掛著的關機（例如卡在「應用程式阻止關機」畫面），否則這次
        # 會被「已有關機排程」擋掉。沒有待處理關機時 /a 會回 1116，屬正常情況，忽略。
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
        #
        # 倒數期間（本腳本的倒數）：把標記檔刪掉就取消了。倒數程序若搶先一步刪掉
        # 它，刪不到的這邊就不算取消，往下試 shutdown /a。
        # 倒數結束後 shutdown /s /t 0 已經送出，標記檔已不在：改試 shutdown /a
        # （關機卡在「應用程式阻止關機」畫面時有機會取消；沒有待處理的關機回 1116）。
        if (Test-PendingCountdown) {
            if (Remove-PendingCountdown) {
                Write-AuditLog 'abort: countdown cancelled'
                Write-Output 'ok'
                exit 0
            }
        } else {
            # 殘留的舊標記檔，清掉。
            Remove-PendingCountdown | Out-Null
        }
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

6. 關機倒數由本腳本自己做：C:\powerctl 要允許這個帳號寫入（記錄檔 powerctl.log
   已經需要；倒數期間另外會有標記檔 shutdown.pending，倒數結束或取消就刪除）。

7. 若要 /shutdown 之後還能用 WoL 喚醒，記得在桌機處理 S5 喚醒：
   BIOS 開啟 Wake on Magic Packet、網卡內容的電源管理允許喚醒，
   並關閉快速啟動（powercfg /hibernate off 已順帶處理掉快速啟動）。
#>
