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
cd ~/devicehub && .venv/bin/devicehub-admin add-device KEVIN-LAPTOP --type laptop
```

```bash
cd ~/devicehub && .venv/bin/devicehub-admin issue-token KEVIN-LAPTOP
```

### 網路可達性探測

設備要有「位址」和「探測埠」，伺服器才會檢查它連不連得上；沒設定的設備只看 Agent 心跳。桌機用 22（sshd），NAS 用 5000（DSM）：

```bash
cd ~/devicehub && .venv/bin/devicehub-admin set-device KEVIN-DESKTOP --address 192.168.1.20 --probe-port 22
```

位址可以是區網 IP 或 Tailscale 的 MagicDNS 名稱。設定在下一次檢查（15 秒內）生效，不需要重啟服務。`--probe-port 0` 會關閉探測。`devicehub-admin list` 會列出每台設備目前的探測目標。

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

## 更新版本

在筆電上 commit 並 push 之後，在 Pi 上執行：

```bash
~/devicehub/scripts/update-devicehub.sh
```

這個腳本會依序執行 `git pull --ff-only`、`uv sync --package devicehub-server --locked`、重啟 `devicehub-api`，最後確認服務狀態與 `/health`。任何一步失敗就會停止。

資料庫 schema 會在服務啟動時自動升級。

## 疑難排解

| 症狀 | 檢查 |
| --- | --- |
| 服務無法啟動 | `journalctl -u devicehub-api -n 50 --no-pager` |
| 啟動時出現 `DEVICEHUB_DEV_USER is set while DEVICEHUB_HOST is not a loopback address` | 清空 `.env` 的 `DEVICEHUB_DEV_USER` |
| 瀏覽器顯示 401 | 請求沒有經過 `tailscale serve`（例如直接連 8000 埠） |
| 瀏覽器顯示 403 | 登入帳號不在 `DEVICEHUB_ALLOWED_USERS`，見「找出登入帳號」 |
| Agent 顯示 `server rejected the agent token` | Token 不是在 Pi 上發行的，或已被撤銷 |
| 憑證錯誤 | Tailscale 後台尚未啟用 HTTPS Certificates |

## 已知限制

- 能登入 Pi 的本機使用者可以直接連 `127.0.0.1:8000` 並自行加上身分 header。Pi 只有單一使用者時不成問題。
- 尚未設定資料庫備份與資料保留清理（Phase 1 後續項目）。
