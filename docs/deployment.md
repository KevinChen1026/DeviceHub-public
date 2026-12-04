# 部署到 Raspberry Pi 5

適用環境：Raspberry Pi OS（Debian 13）、Python 3.13、使用者 `kevin`、安裝位置 `/home/kevin/devicehub`。
如果使用者名稱或路徑不同，請同步修改 `deploy/systemd/devicehub-api.service`。

現有的 `discord-power.service`（power_bot）不受影響，兩者各自獨立運作。

## 0. 事前準備（只需做一次）

1. 在 Tailscale 管理後台的 **DNS** 頁面啟用 **HTTPS Certificates**（MagicDNS 也必須是啟用狀態）。
   啟用後，機器名稱會出現在公開的憑證透明度日誌中。
2. 在 Pi 上確認憑證網域已經出現：

   ```bash
   tailscale status --json | grep -A2 CertDomains
   ```

## 1. 安裝 uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

重新登入，或執行 `source ~/.local/bin/env`，讓 `uv` 指令生效。

## 2. 取得程式碼

儲存庫是私人的，Pi 需要一把唯讀的 Deploy Key。

```bash
ssh-keygen -t ed25519 -f ~/.ssh/devicehub_deploy -N "" -C "devicehub-deploy@kevin-pi"
```

```bash
cat ~/.ssh/devicehub_deploy.pub
```

把輸出的公鑰加到 GitHub 儲存庫的 **Settings → Deploy keys**，不要勾選 Allow write access。

讓 git 對這個儲存庫使用這把金鑰，然後 clone：

```bash
GIT_SSH_COMMAND="ssh -i ~/.ssh/devicehub_deploy -o IdentitiesOnly=yes" git clone git@github.com:KevinChen1026/DeviceHub.git ~/devicehub
```

```bash
git -C ~/devicehub config core.sshCommand "ssh -i ~/.ssh/devicehub_deploy -o IdentitiesOnly=yes"
```

## 3. 安裝相依套件

只安裝伺服器需要的套件，並要求與 `uv.lock` 完全一致：

```bash
cd ~/devicehub && uv sync --package devicehub-server --locked
```

## 4. 設定

```bash
cd ~/devicehub && cp .env.example .env && chmod 600 .env
```

編輯 `.env`：

- `DEVICEHUB_ALLOWED_USERS`：填入你的 Tailscale 登入帳號（見下方「找出登入帳號」）。
- `DEVICEHUB_DEV_USER`：**保持空白**。在 Pi 上設定它等於關閉使用者驗證。
- `DEVICEHUB_HOST`：保持 `127.0.0.1`。
- `DEVICEHUB_TIMEZONE`：第一次使用前就設好，之後不要再改。每日彙整以這個時區的日期分桶，事後更改會讓新舊日桶重疊最多 24 小時（那段時間的每日數字會重複計算）。

### 找出登入帳號

```bash
tailscale whois --json $(tailscale ip -4) | grep LoginName
```

如果填錯，Dashboard 會回應 403，而伺服器 log 會印出實際收到的帳號：

```bash
journalctl -u devicehub-api -n 20 | grep ALLOWED_USERS
```

## 5. 安裝 systemd 服務

```bash
sudo cp ~/devicehub/deploy/systemd/devicehub-api.service /etc/systemd/system/
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now devicehub-api
```

確認服務正常（資料庫會在第一次啟動時自動建立）：

```bash
systemctl status devicehub-api --no-pager
```

```bash
curl -s http://127.0.0.1:8000/health
```

### 沙箱

服務檔（0.7.0 起）讓伺服器只能寫自己的資料目錄：`ProtectSystem=strict` 讓整個檔案系統唯讀，`ProtectHome=read-only` 讓家目錄唯讀（程式與 venv 在 `~/devicehub`，所以不能整個藏起來），`ReadWritePaths` 只開放 `~/devicehub/server/data`（資料庫、備份、安裝程式下載、SSH 金鑰）與 `/mnt/nas-devicehub`（NAS 複本，沒有這個目錄也能啟動）。新檔案的權限一律只有擁有者能讀寫（`UMask=0077`）。

- `.env` 把 `DEVICEHUB_DB_PATH`、`DEVICEHUB_BACKUP_DIR`、`DEVICEHUB_BACKUP_COPY_DIR` 指到別的目錄時，要把那個目錄加進服務檔的 `ReadWritePaths`，否則寫入會被拒絕（`Read-only file system`）。
- 改過服務檔後要重新複製並 `sudo systemctl daemon-reload`，再重啟服務。
- 查看實際生效的沙箱：`systemd-analyze security devicehub-api`。

## 6. 透過 Tailscale 提供 HTTPS

```bash
sudo tailscale serve --bg 8000
```

```bash
tailscale serve status
```

`--bg` 的設定在重開機後仍然有效。之後從 tailnet 內的任何設備開啟
`https://kevin-pi.<tailnet>.ts.net/` 即可看到 Dashboard。

不要使用 `tailscale funnel`：那會把服務公開到網際網路。

## 7. 註冊設備與發行 Token

```bash
cd ~/devicehub && .venv/bin/devicehub-admin add-device KEVIN-LAPTOP --type laptop --location remote --tailscale kevin-laptop.<tailnet>.ts.net
```

`--location` 一定要填：`home` 是與 Pi 同區網的設備，要同時給 `--lan-ip`；`remote` 是只經 Tailscale 連線的設備，要同時給 `--tailscale`（Tailscale IP 或 MagicDNS 名稱）。這些規則和 Dashboard「設定」頁相同，缺了會被拒絕並說明原因。設備也可以在「設定」頁新增。

```bash
cd ~/devicehub && .venv/bin/devicehub-admin issue-token KEVIN-LAPTOP
```

### 網路可達性探測

設備要有「位址」和「探測埠」，伺服器才會檢查它連不連得上；沒設定的設備只看 Agent 心跳。桌機用 22（sshd），NAS 用 5000（DSM）。`home` 設備探測 `--lan-ip`，`remote` 設備探測 `--tailscale`（Tailscale IP 或 MagicDNS 名稱）：

```bash
cd ~/devicehub && .venv/bin/devicehub-admin set-device KEVIN-DESKTOP --location home --lan-ip 192.168.1.20 --probe-port 22
```

遠端設備則是：

```bash
cd ~/devicehub && .venv/bin/devicehub-admin set-device KEVIN-LAPTOP --tailscale kevin-laptop.<tailnet>.ts.net --probe-port 22
```

`set-device` 至少要給 `--location`、`--lan-ip`、`--tailscale`、`--probe-port`、`--power-control`、`--ssh-user` 其中一個；`--lan-ip`、`--tailscale` 或 `--ssh-user` 給空字串會清除該欄位（`home` 設備的 `--lan-ip`、`remote` 設備的 `--tailscale`、電源控制是 `ssh` 時的 `--ssh-user` 是必要的，不能清除）。設定在下一次檢查（15 秒內）生效，不需要重啟服務。`--probe-port 0` 會關閉探測。`devicehub-admin list` 會列出每台設備目前的探測目標。設備名稱不分大小寫，和設定頁一樣；操作紀錄只記改了哪些欄位，沒有任何改變時不記。

Token 只顯示一次。在該設備的 `agents/windows/.env` 中設定：

```
DEVICEHUB_AGENT_SERVER_URL=https://kevin-pi.<tailnet>.ts.net
DEVICEHUB_AGENT_TOKEN=<剛才發行的 Token>
DEVICEHUB_AGENT_INTERVAL_S=15
```

然後在該設備上啟動 Agent：

```bash
uv run devicehub-agent
```

本機開發時發行的 Token 存在筆電自己的資料庫裡，在 Pi 上無效，必須在 Pi 上重新發行。

## 8. 監控 Pi 自己

Pi 不需要安裝 Agent，由 DeviceHub 伺服器程序自己採集。只要告訴它「哪一台設備是我自己」：

1. 開啟 Dashboard 的「設定」頁。還沒有 Pi 這台設備就按「新增設備」（類型選 Raspberry Pi，網路位置選「家中」，填 Pi 的區網 IP）；已經有就按它的「編輯」。
2. 勾選「這台是 DeviceHub 伺服器」，儲存。
3. 不到一分鐘，總覽頁的 Pi 卡片就會顯示在線，並有 CPU、RAM、磁碟與 CPU 溫度。

不需要重啟服務，也不需要發行 Token（設定頁不會讓這台出現在發行清單裡）。

- **會監控什麼：** CPU、RAM、網路速率、各磁碟用量，以及 CPU 溫度與系統碟（microSD）的寫入速率。每 15 秒採集一次，每 60 秒取平均寫入資料庫，和其他設備一樣。
- **只能有一台：** 已經有一台勾選時，再勾另一台會被拒絕，並告訴你目前是哪一台。先編輯那台取消勾選，再回來勾新的。
- **狀態怎麼判斷：** 採集得到數值就是在線。伺服器不會對自己做 TCP 探測，所以這台的探測埠填不填都一樣。伺服器停止或重啟的那段時間沒有資料，重啟後狀態紀錄會顯示一段離線。
- **實測 microSD 寫入量：** 開啟 Pi 的設備頁，網路圖表下方那張圖切到「磁碟寫入」，範圍選 7d。圖表下方的「共寫入約 … GB」就是這 7 天整顆系統碟的寫入量（作業系統加上 DeviceHub 資料庫）。規劃書 4.4 估計 DeviceHub 自己一年約 10～20 GB；實測數字遠高於這個量級時，再考慮 Log2RAM 或改用 NVMe。想對照原始數字可以在 Pi 上執行 `cat /proc/diskstats`，`mmcblk0` 那一行的第 10 欄是開機以來寫入的磁區數（乘以 512 即位元組）。
- **採集間隔：** `.env` 的 `DEVICEHUB_SELF_INTERVAL_S`（預設 15 秒），一般不需要改。

溫度或磁碟寫入沒有出現：代表那個檔案讀不到（例如不是在 Linux 上執行，或根目錄不在一般的區塊裝置上）。這時該項目留白，其他項目照常。

## 9. 電源控制（睡眠與關機，經 SSH）

Dashboard 的設備頁可以讓桌機睡眠或關機，做法沿用 `power_bot` 已驗證的 SSH 通道：Pi 以專用金鑰連到桌機，桌機端的 `authorized_keys` 把這把金鑰綁在 `powerctl.ps1` 上，所以這把金鑰只能做白名單裡的幾個動作，拿不到 shell。伺服器只送出固定的動作代號（`ping`、`sleep` 等），**不會**把任何使用者輸入放進 SSH 指令；ssh 印出的錯誤只寫在伺服器的記錄裡，不會回到瀏覽器。

設備頁的「電源」卡片有**睡眠**、**關機**、**取消關機**、**強制關機**與**檢查控制通道**。`power_bot` 照常可用，兩者可以並存，但兩邊的任務狀態互相看不到（0.8.x 才會合併），也不要同時對同一台設備下指令。

### 桌機端

腳本在 repo 的 `deploy/windows/powerctl.ps1`（0.7.0 以前在 `power_bot/`，內容相同）。以下在**桌機**上做，第 2 步以後用系統管理員身分開啟 PowerShell。

1. **關掉休眠**，否則睡眠會變成休眠，也順帶關掉快速啟動（S5 關機後才喚醒得了）：

   ```powershell
   powercfg /hibernate off
   ```

2. **放腳本**：把 `deploy/windows/powerctl.ps1` **整個檔案複製**到 `C:\powerctl\powerctl.ps1`（要保持 UTF-8 含 BOM、CRLF，見下面的提醒）。已經有舊版的話直接覆蓋；`powerctl.log` 留著。

3. **`authorized_keys` 加一行**：公鑰用下面「Pi 端」第 1 步為 DeviceHub 另外產生的那把，**不要與 `power_bot` 共用**，之後 Bot 改成呼叫後端時才能單獨撤掉舊的。SSH 使用者是管理員時（`net localgroup Administrators` 看得到他），檔案是 `C:\ProgramData\ssh\administrators_authorized_keys`，不是 `~\.ssh\authorized_keys`（放錯會出現「金鑰明明對卻一直要密碼」）。內容是**單獨一行**，`ssh-ed25519 AAAA...` 換成 Pi 印出的公鑰：

   ```
   command="powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\powerctl\powerctl.ps1",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-user-rc,no-pty ssh-ed25519 AAAA... devicehub@pi5
   ```

   `command=` 讓這把金鑰只能執行 `powerctl.ps1`，拿不到 shell；後面幾個 `no-` 關掉轉送與終端機。用 `administrators_authorized_keys` 時要照下一節第 4 步收緊它的權限，否則 sshd 會拒絕使用。

4. **從 Pi 驗證**（位址與使用者換成實際的；`-i` 指定 DeviceHub 的金鑰）：

   ```bash
   ssh -i ~/devicehub/server/data/ssh/id_ed25519_power -o UserKnownHostsFile=~/devicehub/server/data/ssh/known_hosts kevin@<桌機的位址> ping
   ```

   應回 `ok`。把最後的 `ping` 換成 `whoami` 應回 `denied` 且結束碼 1；不加指令應回 `denied`、不給 shell。三個都對，才代表 `command=` 確實綁上了。

5. **S5 關機後要能喚醒**：BIOS 開啟 Wake on Magic Packet、網卡內容的電源管理允許喚醒（快速啟動已在第 1 步關掉）。

### 桌機端的檔案權限

`powerctl.ps1` 是由 sshd 以 SSH 使用者的身分執行的，而且它能讓電腦關機或睡眠。**誰能修改這個腳本，誰就能用那個使用者的身分執行任意指令**，所以目標是：只有管理員能改 `C:\powerctl`，SSH 使用者只能讀、能寫記錄檔。（審查報告推測 `C:\powerctl` 可能繼承了「Authenticated Users 可修改」，**尚未在桌機確認**，下面第 1 步就是確認它。）以下指令都在**桌機**上執行，第 2 步以後要用系統管理員身分開啟 PowerShell。

1. **先看現況（只讀，不改任何東西）**

   ```powershell
   icacls C:\powerctl
   icacls C:\powerctl\powerctl.ps1
   ```

   正常的結果只有 `NT AUTHORITY\SYSTEM` 和 `BUILTIN\Administrators` 有完全控制（`F`），其他帳號最多唯讀（`R`、`RX`）。如果看到 `BUILTIN\Users`、`Everyone` 或 `NT AUTHORITY\Authenticated Users` 帶有 `W`、`M` 或 `F`，代表一般帳號可以改腳本，要做第 2 步。

2. **收緊權限**

   ```powershell
   icacls C:\powerctl /grant "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F"
   icacls C:\powerctl /inheritance:r
   ```

   第一行明確給 SYSTEM 與 Administrators 完全控制，第二行再移除從上層資料夾繼承來的權限。**順序不要顛倒**：先移除繼承的話，第二行打錯或失敗時資料夾會暫時沒有任何人能存取。**做之前先確認你目前的帳號是管理員**（`net localgroup Administrators` 看得到你的帳號），否則收緊之後你自己也改不了這個資料夾。

3. **看 SSH 使用者是不是管理員，決定要不要多給權限**

   `net localgroup Administrators` 列出的帳號就是管理員。

   - **SSH 使用者是管理員**（`power_bot` 用的 `kevin` 多半是）：第 2 步就夠了，Administrators 已經包含他，可以讀腳本、寫記錄檔。
   - **SSH 使用者不是管理員**：他必須讀得到腳本、寫得進記錄檔，但不能改腳本。把 `kevin` 換成實際的帳號：

     ```powershell
     icacls C:\powerctl /grant "kevin:(OI)(CI)RX"
     if (-not (Test-Path C:\powerctl\powerctl.log)) { New-Item -ItemType File C:\powerctl\powerctl.log }
     icacls C:\powerctl\powerctl.log /grant "kevin:M"
     ```

     第二行在記錄檔還不存在時（腳本還沒跑過）先建一個空檔：收緊後 SSH 使用者不能在資料夾裡新增檔案，而 `icacls` 也不能對不存在的檔案設定權限。不要改用 `New-Item -Force`，它會清空已經存在的記錄檔。記錄檔寫不進去不會讓腳本失敗（記錄失敗會被吞掉），但事後查不到每次操作的紀錄，所以不要省略最後一行。

4. **SSH 使用者是管理員時，`authorized_keys` 的位置與權限**

   管理員帳號的 sshd 不讀 `~\.ssh\authorized_keys`，而是讀 `C:\ProgramData\ssh\administrators_authorized_keys`。**放錯檔案會出現「金鑰明明是對的卻一直要密碼」的症狀。** 這個檔案的權限也要收緊，太寬的話 sshd 會拒絕使用它：

   ```powershell
   icacls C:\ProgramData\ssh\administrators_authorized_keys /inheritance:r
   icacls C:\ProgramData\ssh\administrators_authorized_keys /grant "Administrators:F" /grant "SYSTEM:F"
   ```

5. **驗證**

   - 再跑一次第 1 步的 `icacls C:\powerctl`，確認只剩預期的帳號。
   - 在 Dashboard 的設備頁按「檢查控制通道」，回「控制通道正常」代表 SSH 使用者讀得到腳本、通道沒被權限弄壞。
   - 按一次睡眠（或在倒數中取消的關機），然後看 `C:\powerctl\powerctl.log` 有沒有新增一行；沒有的話就是記錄檔的寫入權限不對。

**兩個提醒**

- **腳本要保持 UTF-8 含 BOM、CRLF。** 把檔案複製過去最安全；用記事本另存、或從網頁複製貼上，可能弄丟 BOM，中文註解與訊息會亂碼。
- **不需要處理執行原則，也不需要 `Unblock-File`。** `authorized_keys` 那一行用的是 `-ExecutionPolicy Bypass`。

### Pi 端

1. 產生專用金鑰（沒有密碼短語，因為是服務自己用；權限要收緊）：

   ```bash
   mkdir -p ~/devicehub/server/data/ssh && chmod 700 ~/devicehub/server/data/ssh
   ssh-keygen -t ed25519 -N "" -C devicehub@pi5 -f ~/devicehub/server/data/ssh/id_ed25519_power
   cat ~/devicehub/server/data/ssh/id_ed25519_power.pub
   ```

   把印出的公鑰貼到桌機的 `authorized_keys` 那一行。

2. 記下桌機的主機金鑰。伺服器對主機金鑰一律嚴格檢查，沒記過的主機會被拒絕。**這一步要確認連到的真的是你的桌機**（在家裡的網路上做；指紋可以在桌機用 `ssh-keygen -lf C:\ProgramData\ssh\ssh_host_ed25519_key.pub` 對照）：

   ```bash
   ssh-keyscan -t ed25519 <桌機的位址> >> ~/devicehub/server/data/ssh/known_hosts
   ```

   `<桌機的位址>` 要和設定頁裡這台設備的位址**一字不差**：家中設備是「區網 IP」，外地設備是「Tailscale 位址」（伺服器就是用這個位址連 ssh）。`known_hosts` 是用位址比對的，換成同一台電腦的另一個位址或名稱也會被當成沒記過而拒絕；之後改了設備的位址，這一步要對新位址再做一次。確認有沒有記到：`ssh-keygen -F <桌機的位址> -f ~/devicehub/server/data/ssh/known_hosts`。

3. 在 `.env` 加上（路徑換成實際位置）：

   ```
   DEVICEHUB_SSH_KEY_PATH=/home/kevin/devicehub/server/data/ssh/id_ed25519_power
   DEVICEHUB_SSH_KNOWN_HOSTS_PATH=/home/kevin/devicehub/server/data/ssh/known_hosts
   ```

   `.env` 沒有設金鑰時，電源操作一律被拒絕（設備頁會說原因）。金鑰檔與 `server/data/` 都不會進 git。

4. 重啟服務：`sudo systemctl restart devicehub-api`。

### 在 Dashboard 啟用

1. 「設定」頁編輯桌機，把「電源控制」選成「SSH」，填入 SSH 使用者（桌機上的 Windows 帳號）。睡眠需要有探測埠（填 22 即可），因為要靠探測確認設備真的離線。
2. 開啟桌機的設備頁，按「**檢查控制通道**」：回「控制通道正常」才算接好。回「SSH 連得上，但回應不是 powerctl 的 ok」代表 `authorized_keys` 的 `command=` 沒有綁上，這把金鑰此時等於有 shell，請先修好。
3. 按「睡眠」。設備離線後任務才算成功；指令送出但設備仍在回應會記成「可能被程式阻擋」；ssh 逾時記成「逾時」（結果不明，不是失敗）。

### 關機的流程

> **已知限制（P1-7，決定接受）：關機倒數結束後，桌機會直接關閉程式，未存檔的資料會遺失。** `powerctl.ps1` 用 `shutdown /s /t 20`，`/t` 大於 0 時 Windows 隱含強制關閉（2026-11-30 實測），Discord 機器人的 `/shutdown` 一直是這個行為。**唯一的保護是倒數期間的「取消關機」；倒數結束就是直接關機，有未存檔資料的話先存檔再按關機。** 下面第 3 點「被程式擋住」在桌機上不會發生；這段流程是為「程式真的擋住」的設備寫的，用假設備驗證過。睡眠不受影響。（2026-12-01 試過讓腳本自己倒數再送 `/t 0`，由腳本送出時仍直接關閉，已退回；經過見規劃書 14.3。）

按「關機」要先確認。流程與 `power_bot` 的 `/shutdown` 相同，整個過程是**同一個任務**：

1. **倒數（約 15 秒可取消）：** 桌機開始 20 秒倒數。畫面顯示還剩幾秒可以按「取消關機」。實際接受取消的窗口是 17 秒，告訴你的是 15 秒，多出的兩秒留給按下到指令抵達桌機的時間，這個落差是刻意的。
2. **等待：** 過了取消窗口，等設備離線（最多 `DEVICEHUB_SHUTDOWN_TIMEOUT_S` 秒）。離線就成功。
3. **被程式擋住：** 還在線代表有程式（例如有未存檔檔案）阻擋了關機。任務進入「等待確認」，畫面出現紅色的「強制關機（未存檔資料會遺失）」。**伺服器端只有你按了確認才會送出強制關機**。但這一步只在桌機的關機可以被程式擋住時才會發生，以目前的 `powerctl.ps1` 不會（見上面的已知問題），所以現在實際上沒有這道保護。確認時限 `DEVICEHUB_CONFIRM_WINDOW_S`（預設 300 秒），逾時就放棄，設備維持運作，可以重新關機。
4. **取消：** 倒數中或被擋住時都可以按「取消關機」（它是對設備下的指令，不論關機是誰發起的）。結果只會是五種：已取消、沒有待處理的關機（太晚了，倒數已結束，關機照常進行，任務不會謊稱已取消）、失敗、逾時（結果不明）、設備沒有回應（探測不到設備，沒有送出取消；只有設了探測埠的設備會這樣判斷，沒設的照樣送出）。

倒數的 20 秒寫在桌機的 `powerctl.ps1`（`$ShutdownGraceSeconds`），伺服器端的常數在 `core/power.py` 的 `SHUTDOWN_GRACE_S`，**兩邊要一致**；有測試會比對這個數字，改了其中一邊測試會失敗。

也可以用指令設定：

```bash
cd ~/devicehub && .venv/bin/devicehub-admin set-device KEVIN-DESKTOP --power-control ssh --ssh-user kevin
```

### 規則

- 同一台設備同時只能有一個遠端任務：睡眠進行中不能喚醒，喚醒進行中也不能睡眠（回 409 並說明）。
- DeviceHub 伺服器本身（Pi）不能設定電源控制。
- 每次睡眠、關機、取消關機、強制關機與「檢查控制通道」都寫進設定頁的操作紀錄。
- 關機與睡眠都靠探測確認設備真的離線，所以設備要設探測埠（取消與檢查控制通道不需要）。
- 逾時與秒數：`DEVICEHUB_SSH_TIMEOUT_S`（20）、`DEVICEHUB_SLEEP_TIMEOUT_S`（40）、`DEVICEHUB_SHUTDOWN_TIMEOUT_S`（60）、`DEVICEHUB_CONFIRM_WINDOW_S`（300）、`DEVICEHUB_FORCE_TIMEOUT_S`（45），見 `.env.example`。

## 更新版本

在筆電上 commit 並 push 之後，在 Pi 上執行：

```bash
~/devicehub/scripts/update-devicehub.sh
```

這個腳本會依序執行 `git pull --ff-only`、`uv sync --package devicehub-server --locked`、重啟 `devicehub-api`，再每秒檢查一次 `/health`，最多等 60 秒。任何一步失敗就會停止；60 秒內沒有回應會印出 `journalctl` 指令讓你查原因。

資料庫 schema 會在服務啟動時自動升級：

- 升級前先把資料庫完整複製一份到 `server/data/devicehub.db.before-upgrade-<原本的版本>`（單一檔案，旁邊不需要 `-wal`），只保留最近兩份。全新的資料庫不需要升級，不會產生這個檔。
- 每個 migration 在自己的交易裡執行：中途失敗（錯誤、斷電）會整個復原，schema 停在上一個版本，修好後重啟就從同一個地方繼續。
- 升級一直失敗、想退回去：先把程式碼退回舊版（`git checkout <舊版 tag>`、`uv sync --package devicehub-server --locked`），再照下面「還原」的步驟對 `devicehub.db.before-upgrade-<版本>` 執行 `restore`。

`devicehub-admin` 的指令不會自己升級 schema。`git pull` 之後、重啟服務之前執行 `devicehub-admin list` 這類指令，會被拒絕並說明 schema 版本不符（那時舊版伺服器還在用這個資料庫）。重啟服務就會升級；要在服務停止的狀態下升級，用：

```bash
cd ~/devicehub && .venv/bin/devicehub-admin migrate
```

它和 `restore` 一樣，伺服器還在執行時會拒絕動作。

## 資料庫備份

伺服器每天自己備份資料庫，不需要另外設 cron（規劃書 11.5）。設定頁的「備份」卡片顯示最近一次的結果，也可以按「立即備份」。

- 備份是 SQLite 線上快照，不是直接複製使用中的檔案；寫成暫存檔、通過 `PRAGMA integrity_check` 後才改名為 `devicehub-YYYYMMDD-HHMM.db`（當地時間）。目錄裡有這個檔名的，都是完整且檢查過的備份。
- 每天在 `DEVICEHUB_BACKUP_TIME` 執行。當時伺服器沒有在跑，啟動後發現當天還沒有成功的備份就會補做；失敗的話每小時重試一次。
- 備份檔包含設備資訊、操作紀錄與 Token 雜湊：目錄權限 700、檔案 600。

`.env` 的設定：

| 設定 | 預設 | 說明 |
| --- | --- | --- |
| `DEVICEHUB_BACKUP_DIR` | 資料庫旁的 `backups/`（`server/data/backups`） | 本機備份的位置 |
| `DEVICEHUB_BACKUP_TIME` | `03:30` | 每天備份的時間（`DEVICEHUB_TIMEZONE` 的當地時間，24 小時制 `HH:MM`）。填 `off` 關閉排程，只留「立即備份」 |
| `DEVICEHUB_BACKUP_KEEP` | `7` | 保留最近幾份，本機與複本目錄各自計算 |
| `DEVICEHUB_BACKUP_COPY_DIR` | 空白（不做複本） | 第二份複本的目錄，必須是掛載點，見下一節 |

改完 `.env` 之後 `sudo systemctl restart devicehub-api`。

### 第二份複本：掛載 NAS 共用資料夾

本機備份和資料庫在同一張 microSD 上，卡壞了會一起不見，所以再複製一份到 NAS。`DEVICEHUB_BACKUP_COPY_DIR` 要指到 NAS 共用資料夾在 Pi 上的**掛載點**：目錄不是掛載點時（例如 NAS 沒掛上），伺服器不會寫入，並把複本記為失敗，備份不會悄悄寫回 microSD。複本失敗不影響本機備份。

1. 在 DSM 建立一個專用的共用資料夾（例如 `devicehub-backup`）和一個只對它有讀寫權限的帳號（例如 `devicehub`）。不要用管理員帳號。

2. 在 Pi 上安裝 CIFS 工具並建立掛載點：

   ```bash
   sudo apt install -y cifs-utils
   ```

   ```bash
   sudo mkdir -p /mnt/nas-devicehub
   ```

3. 把 NAS 帳號密碼存成只有 root 能讀的檔案，不要直接寫在 fstab 裡：

   ```bash
   sudo nano /etc/devicehub-nas.cred
   ```

   內容：

   ```
   username=devicehub
   password=<NAS 帳號的密碼>
   ```

   ```bash
   sudo chown root:root /etc/devicehub-nas.cred && sudo chmod 600 /etc/devicehub-nas.cred
   ```

4. 在 `/etc/fstab` 加一行（`sudo nano /etc/fstab`；一整行，換成 NAS 的 IP、共用資料夾名稱，以及執行服務的使用者）：

   ```
   //192.168.0.50/devicehub-backup  /mnt/nas-devicehub  cifs  credentials=/etc/devicehub-nas.cred,uid=kevin,gid=kevin,file_mode=0600,dir_mode=0700,vers=3.0,nofail,_netdev,x-systemd.automount,x-systemd.mount-timeout=30,x-systemd.idle-timeout=600  0  0
   ```

   - `nofail`、`_netdev`：NAS 沒開或網路還沒好時，Pi 照常開機，不會卡在掛載。
   - `x-systemd.automount`：第一次有人讀寫這個目錄時才掛載，NAS 晚一點開機也沒關係；`x-systemd.mount-timeout=30` 讓連不上時 30 秒就放棄。
   - `uid`／`gid`：檔案算在執行 `devicehub-api` 的使用者名下，服務才寫得進去。
   - DSM 的 SMB 版本設定比較舊時，把 `vers=3.0` 改成 `vers=2.1`。

5. 套用並確認：

   ```bash
   sudo systemctl daemon-reload && sudo systemctl restart remote-fs.target
   ```

   ```bash
   ls /mnt/nas-devicehub && findmnt /mnt/nas-devicehub
   ```

   ```bash
   touch /mnt/nas-devicehub/write-test && rm /mnt/nas-devicehub/write-test
   ```

   `findmnt` 要看得到 `cifs` 那一列。

6. 在 `.env` 設定 `DEVICEHUB_BACKUP_COPY_DIR=/mnt/nas-devicehub`，重啟服務，到設定頁按「立即備份」：「第二份複本」應顯示「已複製」，NAS 上會出現同一個檔案。

使用 `x-systemd.automount` 時，掛載點本身一直存在（autofs），NAS 關機時伺服器是在寫入那一刻才失敗（等到逾時），一樣不會寫到 microSD，卡片上會顯示複本失敗的原因。

改用 NFS 的話（DSM 要啟用 NFS 並在共用資料夾的 NFS 權限加入 Pi 的 IP，Squash 選「對應所有使用者為 admin」），fstab 改成：

```
192.168.0.50:/volume1/devicehub-backup  /mnt/nas-devicehub  nfs  nofail,_netdev,soft,timeo=100,x-systemd.automount,x-systemd.mount-timeout=30  0  0
```

### 還原

還原會把整個資料庫換成備份當時的內容：備份之後的指標、紀錄與新發行的 Token 都會消失（那些 Token 的 Agent 要重新發行）。

1. 停止服務。伺服器還在執行時，`restore` 會拒絕動作：

   ```bash
   sudo systemctl stop devicehub-api
   ```

2. 選一份備份（本機在 `server/data/backups/`，NAS 上在 `/mnt/nas-devicehub/`）並還原：

   ```bash
   ls -lh ~/devicehub/server/data/backups/
   ```

   ```bash
   cd ~/devicehub && .venv/bin/devicehub-admin restore server/data/backups/devicehub-20261114-0330.db
   ```

   指令會先檢查備份檔的完整性，用 SQLite 的備份 API 把它複製成 `devicehub.db.restoring` 並再檢查一次；接著把目前的資料庫（包含 `-wal` 裡還沒寫回主檔的內容）完整複製到 `devicehub.db.before-restore-<時間>`，刪掉舊的 `-wal`、`-shm`，最後用一次改名把 `.restoring` 換成 `devicehub.db`，並印出它做了什麼。檢查沒過就什麼都不會動。比目前程式新的版本做出來的備份（schema 是這份程式不認得的版本）也會被拒絕，因為服務無法在它上面啟動；先更新程式再還原。同一秒內還原兩次時，第二份 `before-restore` 檔名後面會加 `-2`，不會蓋掉第一份。

   `before-restore` 檔是單一、完整的檔案，可以單獨搬走或還原。只有目前的資料庫已經損壞、SQLite 讀不了的時候，才會原封不動地保留成 `before-restore-<時間>`，連同當時還在的 `…-wal`、`…-shm`（指令會提示）；這幾個要一起留著，權限一樣只有擁有者能讀寫。

   還原中途被打斷（斷電、Ctrl+C）時，`devicehub.db` 不是原本的資料庫就是還原後的資料庫，不會不見；再執行一次同樣的 `restore` 即可，留下的 `devicehub.db.restoring` 會被清掉。

3. 啟動服務。比較舊的備份會在啟動時自動升級到目前的 schema：

   ```bash
   sudo systemctl start devicehub-api
   ```

4. 確認：

   ```bash
   systemctl is-active devicehub-api && curl -fsS http://127.0.0.1:8000/health && echo
   ```

   ```bash
   journalctl -u devicehub-api -n 30 --no-pager
   ```

   打開 Dashboard，確認設備都在、Agent 恢復回報，設定頁的「備份」卡片正常。

5. 還原錯了想換回去：停止服務，對 `devicehub.db.before-restore-<時間>` 再執行一次 `restore`（同一個指令，檔名換成它），再啟動服務。這一步也會把剛才還原的資料庫留成另一個 `before-restore` 檔。

6. `restore` 只保留最近 2 份 `before-restore`，更舊的會自動刪除並印出刪了哪些，平常不必手動清。想提早騰出空間的話，確定沒問題、不會再換回去之後再刪。先看清楚有哪些檔案，只刪 `before-restore` 開頭的，不要動 `devicehub.db`、`devicehub.db-wal`、`devicehub.db-shm`（服務執行中這兩個屬於正在使用的資料庫）：

   ```bash
   ls -l ~/devicehub/server/data/
   ```

   ```bash
   rm ~/devicehub/server/data/devicehub.db.before-restore-<時間>*
   ```

### 換新的 microSD 或新的 Pi

照下面的順序做。重點是服務先設成開機啟動但不要啟動，等備份還原好再啟動：

1. 裝好作業系統、使用者 `kevin`，安裝 Tailscale 並登入同一個 tailnet，機器名稱沿用 `kevin-pi`（Dashboard 網址與各 Agent 的 `DEVICEHUB_AGENT_SERVER_URL` 都是這個名稱）。這些不在本儲存庫裡。HTTPS Certificates 是 tailnet 層級的設定，第 0 節做過就不用再做，只需要執行第 0 節的 `tailscale status --json` 確認。
2. 第 1 節：安裝 uv。
3. 第 2 節：產生新的 Deploy Key 並加到 GitHub（舊 Pi 的那把可以順便刪除），然後 clone。
4. 第 3 節：`uv sync --package devicehub-server --locked`。
5. 第 4 節：建立 `.env`。`.env` 不在備份也不在儲存庫裡，從密碼管理器取回舊的內容（包含 `DEVICEHUB_ALLOWED_USERS`、`DEVICEHUB_BACKUP_COPY_DIR`）；`chmod 600 .env`。
6. 第 5 節：複製服務檔的指令照做，第二個指令改成不加 `--now`：

   ```bash
   sudo cp ~/devicehub/deploy/systemd/devicehub-api.service /etc/systemd/system/
   ```

   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable devicehub-api
   ```

   不要執行 `status` 與 `curl /health`，那是第 5 節後半、服務啟動後才做的。
7. 第 6 節：`sudo tailscale serve --bg 8000`，再用 `tailscale serve status` 確認。服務還沒啟動時，網址暫時連不到是正常的。
8. 掛上 NAS：做「第二份複本」的第 2～5 步（安裝 `cifs-utils`、建立掛載點、`/etc/devicehub-nas.cred`、fstab、確認 `findmnt`）。NAS 帳號與密碼不在儲存庫裡，從密碼管理器或 DSM 取得。本機備份在舊的 microSD 上，卡壞了就拿不到，所以要靠 NAS 上的複本。
9. 還原：做「還原」的第 2 步，對 `/mnt/nas-devicehub/` 上最新的備份執行 `restore`（第 1 步的停止服務可跳過，服務還沒啟動；不要先啟動服務，否則會先建出一個空的資料庫）。
10. 「還原」的第 3、4 步：`sudo systemctl start devicehub-api`，並確認 `/health`、Dashboard 與備份卡片。備份裡有 Token 雜湊，備份之前發行的 Token 不需要重新發行，Agent 會自己恢復回報。
11. power_bot（`discord-power.service`）：它不是由本文件部署的，服務檔與 `DISCORD_TOKEN` 的保存位置都不在這個儲存庫裡（儲存庫只有程式碼 `power_bot/`），要照它原本在舊 Pi 上的方式另外重建。DeviceHub 不依賴它。

每個 Phase 結束時至少做一次還原測試。

## 疑難排解

| 症狀 | 檢查 |
| --- | --- |
| 服務無法啟動 | `journalctl -u devicehub-api -n 50 --no-pager` |
| 啟動時出現 `DEVICEHUB_HOST='...' is not a loopback address` | `.env` 的 `DEVICEHUB_HOST` 不是 loopback。改回 `DEVICEHUB_HOST=127.0.0.1`（或刪掉這一行用預設值），再 `sudo systemctl restart devicehub-api`。伺服器只綁 loopback，外部一律經 `tailscale serve` 進來，沒有其他選項。訊息後面若還有 `DEVICEHUB_DEV_USER is set too`，也一併清空 `DEVICEHUB_DEV_USER` |
| log 出現 `the system clock (...) is ... ahead of the time that has passed since the server started` | 系統時鐘在服務執行中往前跳了一大段（NTP 或 RTC 給了錯的時間）。保留期清理會改用實際經過的時間，不會因此刪掉資料。`timedatectl` 確認時間正確後重啟服務；在那之前資料只是保留得比較久 |
| 瀏覽器顯示 401 | 請求沒有經過 `tailscale serve`（例如直接連 8000 埠） |
| 瀏覽器顯示 403 | 登入帳號不在 `DEVICEHUB_ALLOWED_USERS`，見「找出登入帳號」 |
| Agent 顯示 `server rejected the agent token` | Token 不是在 Pi 上發行的，或已被撤銷 |
| 憑證錯誤 | Tailscale 後台尚未啟用 HTTPS Certificates |
| 啟動時出現 `is in use by another DeviceHub server or a restore` | 同一個資料庫已經有一個伺服器在跑（或正在還原）。`systemctl status devicehub-api`、`pgrep -af devicehub-server` 找出另一個並停掉 |
| 啟動時出現 `is missing, but ... holds what a restore left behind` | 上一次還原在換檔途中被打斷（舊版才會發生）。服務保持停止，執行 `devicehub-admin restore <同一份備份>` 完成還原，或對訊息裡的 `devicehub.db.before-restore-<時間>` 執行 `restore` 回到還原前 |
| `devicehub-admin` 說 `the database schema is at ...` | 程式碼已更新但服務還沒重啟。`sudo systemctl restart devicehub-api`，或服務停止時執行 `devicehub-admin migrate` |
| 更新後服務起不來，log 裡是 migration 錯誤 | schema 仍停在升級前的版本，沒有半套。修好後重啟；要退回舊版見「更新版本」，升級前的資料庫在 `devicehub.db.before-upgrade-<版本>` |
| 設定頁「備份」顯示複本失敗、不是掛載點 | NAS 沒有掛上：`findmnt /mnt/nas-devicehub`、`sudo mount -a`，再按「立即備份」 |
| 改了 `.env` 之後服務一直重啟（`systemctl status` 顯示 `activating (auto-restart)`） | `.env` 有打錯的值（例如數字欄位填了文字、`DEVICEHUB_BACKUP_TIME` 格式不對），伺服器一啟動就結束。服務檔是 `Restart=always`、`RestartSec=5`，沒有設重啟次數上限，所以每 5 秒重試一次、永遠不會停在 failed。`journalctl -u devicehub-api -n 50 --no-pager` 看最近的錯誤（會指出是哪個設定值）；想先讓它停下來就 `sudo systemctl stop devicehub-api`，改好 `.env` 再 `sudo systemctl start devicehub-api` |
| log 出現 `Read-only file system` 或 `Permission denied`（寫資料庫、備份、複本時） | 寫入的目錄不在服務檔的 `ReadWritePaths` 裡（見「沙箱」）。把那個目錄加進去，`sudo cp` 服務檔、`sudo systemctl daemon-reload`、重啟服務 |
| `restore` 說伺服器還在執行 | `sudo systemctl stop devicehub-api`；確定已停止卻還是被拒絕，表示有別的程式佔用 `DEVICEHUB_PORT` |

## 已知限制

- **Pi 的記憶體上限預設沒有作用**：systemd unit 設了 `MemoryHigh=384M` 與 `MemoryMax=512M`，但 Raspberry Pi 的核心預設關閉記憶體 cgroup（開機參數有 `cgroup_disable=memory`），所以這兩個上限不會執行，`systemctl show devicehub-api -p MemoryCurrent` 也會顯示 `[not set]`。伺服器平常約用 110 MB，沒有立即風險，但發生記憶體洩漏時不會被限制在 512 MB。確認方法：`cat /sys/fs/cgroup/cgroup.controllers` 沒有 `memory`。要開啟，在 `/boot/firmware/cmdline.txt` 的**同一行結尾**加上 `cgroup_enable=memory cgroup_memory=1`（先備份；這個檔案只能有一行）並重新開機，之後 `MemoryCurrent` 會有數字。這個做法尚未在這台 Pi 上驗證。查看實際用量：`ps -o rss,vsz,cmd -p $(systemctl show -p MainPID --value devicehub-api)`（`rss` 單位是 KB）。

- **信任邊界**：Pi 上任何本機程序都能連 `127.0.0.1:8000`，並自行帶上 `Tailscale-User-Login` header 冒用身分；伺服器無法分辨那是 `tailscale serve` 加的還是別人加的。因此 Pi 上的本機帳號與程序都被視為 Dashboard 的使用者，等同 `DEVICEHUB_ALLOWED_USERS` 裡的人。Pi 只有單一使用者時不成問題；不要在 Pi 上放不信任的帳號或服務。
- **設定 API 的 `PUT` 是整筆取代，而且要送完整欄位**：`PUT /api/settings/devices/{id}` 少任何一個欄位都會回 422 並列出缺的欄位，不會默默把它重設。Dashboard 與 `devicehub-admin` 每次都送完整欄位；自己呼叫 API 只改一項時，先 `GET` 再把整筆送回去。
