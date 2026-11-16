# DeviceHub

個人跨設備管理平台：以 Raspberry Pi 5 為中央伺服器，透過 Tailscale 監控與操作家中及外出的設備。

完整規劃見 [DeviceHub_Plan.md](DeviceHub_Plan.md)。

## 目前進度

Phase 1（MVP）的功能都已做完（0.5.0 起），目前版本見 `VERSION`。規劃書第 14 節的 Phase 1 還有 6 項驗證與補充沒有勾：`device_config` 資料模型、網路可達性加入 Tailscale 節點狀態、在 Pi 上實測桌機 Web 喚醒、在 Pi 上確認 CPU 溫度與系統碟寫入速率、實測一週的 microSD 寫入量、在 Pi 上完成一次還原測試。資料流程：

```
Windows Agent ──心跳（HTTPS + Token）──▶ FastAPI ──▶ 記憶體狀態 ──每 60 秒──▶ SQLite
                                           │
                                           └──▶ Dashboard（每 5 秒輪詢）
```

伺服器已部署在 Pi 上（systemd + `tailscale serve`），部署與更新方式見 [docs/deployment.md](docs/deployment.md)。

Windows Agent 可安裝為開機時以 SYSTEM 啟動（不需登入），見 [docs/agent-windows.md](docs/agent-windows.md)。

伺服器每 15 秒對有設定探測埠的設備做一次 TCP 連線檢查，和 Agent 心跳一起判斷綜合狀態（在線／部分異常／離線／未知，規劃書 5.3）。連續 3 次探測失敗才算連不上；每次狀態轉換（以及狀態不變但原因改變時）都寫入 `status_history`，可從 `GET /api/devices/{id}/status-history` 讀取。

Agent 回報的 CPU、RAM、網路速率每 60 秒取平均寫入 `metrics` 一列；這段時間沒有心跳就不寫，查詢時是空白而不是 0。磁碟用量每 5 分鐘回報一次。

每 5 分鐘把原始資料彙整成 5 分鐘一筆，每天再彙整成每日一筆（以 `DEVICEHUB_TIMEZONE` 的日期為準）。每天清理一次過期資料：原始 7 天、5 分鐘彙整 90 天、每日彙整與狀態紀錄 2 年（規劃書 4.3）；還沒彙整的資料不會被刪。

- `GET /api/devices/{id}/metrics?metric=cpu|ram|net_rx|net_tx|cpu_temp|disk_write&range=1h|24h|7d|30d|90d|1y`：分段的平均、最小、最大值，沒有資料的區段為 `null`。1h～7d 讀原始資料，30d 讀 5 分鐘彙整（每 6 小時一段），90d、1y 讀每日彙整（今天要等過完才有值）。
- `GET /api/devices/{id}/disks`：最新的磁碟用量。

Pi 自己也是一台受監控的設備，但不裝 Agent：在設定頁編輯 Pi 那台設備，勾選「這台是 DeviceHub 伺服器」，伺服器程序就會每 15 秒採集一次自己這台的數值，之後的平均、寫入、彙整、清理和其他設備完全相同（規劃書 10.2）。

- 採集項目：CPU、RAM、網路速率、磁碟用量（與 Windows Agent 用同一份程式），加上 CPU 溫度（`/sys/class/thermal`）與系統碟寫入速率（`/proc/diskstats`）。讀不到的項目是空白，不會填 0。
- 全系統只能勾選一台。這台不需要 Agent Token，設定頁不會讓你發行；也不對自己做 TCP 探測，採集得到數值就算在線。
- 設備頁多出「CPU 溫度」與「系統碟寫入」圖表。寫入圖表下方會列出這段時間的總寫入量，這就是規劃書 4.4 要實測的 microSD 寫入量：看 7 天的數字，再決定要不要換成 NVMe。
- 伺服器停止時無法回報自己，重新啟動後狀態紀錄會留下一段離線。Pi 整台當機的通知要靠外部存活監控（規劃書 5.4），不在這裡。

設定了 MAC 位址並允許 Wake-on-LAN 的家中設備，可以在設備頁按「喚醒」。伺服器連送 3 次 magic packet，之後每 3 秒探測一次；探測埠可連線或 Agent 回報心跳才算成功，90 秒內沒有上線則記為逾時（規劃書 6.1）。已經在線的設備不會送封包；同一台設備同時只會有一筆進行中的喚醒。每一次的結果都在「任務」頁。

- `POST /api/devices/{id}/wake`：開始喚醒，回傳任務（已有進行中的任務時回傳那一筆）。
- `GET /api/tasks?device_id=`、`GET /api/tasks/{id}`：任務紀錄與單筆結果。

設定頁可以新增、編輯、刪除設備，發行、撤銷、移除 Agent Token；刪除設備要輸入名稱確認，會連同它的歷史資料一併移除。這些變更都記在設定頁的「操作紀錄」，設備或 Token 刪除後紀錄仍保留 2 年。

伺服器每天 03:30 備份資料庫（線上快照，通過完整性檢查才保留），本機留最近 7 份；設定 `DEVICEHUB_BACKUP_COPY_DIR` 後再複製一份到掛載的 NAS 共用資料夾。當時沒開機的話啟動後補做。設定頁的「備份」卡片顯示最近一次的結果與「立即備份」，超過 26 小時沒有成功的備份會以警示色標示。還原用 `devicehub-admin restore <備份檔>`（伺服器要先停止），NAS 掛載與還原步驟見 [docs/deployment.md](docs/deployment.md#資料庫備份)（規劃書 11.5）。

- `GET /api/settings/backups`：最近一次備份、本機保留的備份檔、是否該注意（`stale`）。
- `POST /api/settings/backups`：立即備份，完成後回傳結果；寫入操作紀錄。

到 0.5.0 為止，Phase 1（MVP）的功能都已做完，剩下的是上述 6 項（見規劃書第 14 節）。尚未包含：休眠判斷（需要 Agent 的休眠通知）、睡眠與關機等電源操作（Phase 3）、事件通知（Phase 4）。各階段的進度見規劃書第 14 節。

## 專案結構

| 路徑 | 內容 |
| --- | --- |
| `shared/` | 伺服器與 Agent 共用的協定（心跳格式、協定版本）與採集程式（psutil） |
| `server/` | FastAPI 後端、Alembic migration、Dashboard、管理指令 |
| `agents/windows/` | Windows Agent：蒐集 CPU／RAM 並定期回報 |
| `power_bot/` | 目前使用中的 Discord 電源控制 Bot（Phase 3 才整合） |
| `deploy/` | 部署用檔案（systemd 服務檔、Windows Agent 安裝／移除腳本） |
| `scripts/` | 在 Pi 上執行的腳本：環境檢查、更新版本 |
| `docs/` | 文件：[部署到 Raspberry Pi](docs/deployment.md)、[安裝 Windows Agent](docs/agent-windows.md) |

三個 Python 套件由 [uv](https://docs.astral.sh/uv/) workspace 管理，共用一份 `uv.lock`。

## 開發環境

需求：[uv](https://docs.astral.sh/uv/)。Python 3.13 由 uv 自動安裝。

```bash
uv sync
```

### 在本機執行

1. 建立設定檔。`DEVICEHUB_DEV_USER` 只用於本機開發，會略過使用者驗證：

   ```bash
   cp .env.example .env
   ```

   在 `.env` 中設定 `DEVICEHUB_DEV_USER=dev@localhost`。

2. 註冊設備並發行 Agent Token（Token 只顯示一次）。兩者都可以在 Dashboard 的「設定」頁完成，或用指令：

   ```bash
   uv run devicehub-admin add-device MY-LAPTOP --type laptop --location remote --tailscale my-laptop.tail1234.ts.net
   ```

   `--location home` 是與 Pi 同區網的設備，以 `--lan-ip` 檢查可達性；`--location remote` 只經 Tailscale，以 `--tailscale` 檢查。位址會照你填的欄位存，不會自動判斷。

   ```bash
   uv run devicehub-admin issue-token MY-LAPTOP
   ```

3. 設定 Agent：

   ```bash
   cp agents/windows/.env.example agents/windows/.env
   ```

   把上一步的 Token 填入 `agents/windows/.env` 的 `DEVICEHUB_AGENT_TOKEN`。

4. 啟動伺服器，然後在另一個終端機啟動 Agent：

   ```bash
   uv run devicehub-server
   ```

   ```bash
   uv run devicehub-agent
   ```

5. 開啟 <http://127.0.0.1:8000/>。

### 管理指令

```bash
uv run devicehub-admin list
```

```bash
uv run devicehub-admin revoke-token dh_AbCdEfG
```

還原備份（伺服器要先停止；目前的資料庫會另存一份 `devicehub.db.before-restore-<時間>`）：

```bash
uv run devicehub-admin restore server/data/backups/devicehub-20261114-0330.db
```

資料庫 schema 由 Alembic 管理，伺服器啟動時自動升級到最新版本（升級前先另存 `devicehub.db.before-upgrade-<版本>`）。管理指令不會升級既有的資料庫，版本不符時會拒絕並說明；資料庫還不存在時會建立新的。伺服器停止時也可以手動升級：

```bash
uv run devicehub-admin migrate
```

### 測試與程式碼檢查

```bash
uv run pytest
```

```bash
uv run ruff check .
```

```bash
uv run ruff format .
```

## 發版

整個專案只有一個版本號，寫在根目錄的 `VERSION`；網站側欄、Agent 和安裝程式都顯示它，`CHANGELOG.md` 記錄每一版改了什麼。

- **什麼時候發版**：要更新 Pi，或要發新的 Agent 安裝程式時。平常的 commit 不跳號。
- **怎麼跳號**：有新功能時加第二位（0.3.0 → 0.4.0），只修錯時加第三位（0.3.0 → 0.3.1）。

步驟：

1. 改版本號（會一併更新各個 `pyproject.toml`、程式內的版本與 `uv.lock`）：

   ```bash
   uv run python scripts/bump_version.py 0.4.0
   ```

2. 在 `CHANGELOG.md` 最上面寫這一版的內容，跑 `uv run pytest`（版本不一致時會失敗）。
3. commit，打標籤並推送：

   ```bash
   git tag v0.4.0
   ```

   ```bash
   git push origin main --tags
   ```

4. 在 Pi 上執行 `scripts/update-devicehub.sh`；Agent 有改的話，在 Windows 建置並上傳安裝程式：

   ```powershell
   .\deploy\windows\build-agent-installer.ps1 -Upload kevin@kevin-pi
   ```

   `-Upload` 的值直接交給 `ssh` 與 `scp`，所以要寫成 `<使用者>@<Pi 的 Tailscale 名稱>`；只寫主機名稱時會用 Windows 帳號名登入而失敗。安裝程式會複製到 Pi 的 `~/devicehub/server/data/downloads/`（即 `DEVICEHUB_DOWNLOADS_DIR`）：先以 `.part` 結尾的暫存名稱上傳，傳完再改成正式名稱，伺服器只認完整的 `DeviceHub-Agent-Setup-<版本>.exe`，所以上傳到一半不會被當成最新版。

## 安全設計

- **使用者驗證**：正式環境中 FastAPI 只綁定 `127.0.0.1`，對外由 `tailscale serve` 提供 HTTPS，並以它附加的 `Tailscale-User-Login` header 比對 `DEVICEHUB_ALLOWED_USERS`。允許清單為空時拒絕所有人。
- **`DEVICEHUB_DEV_USER` 絕對不可在 Pi 上設定**：設定後，沒有 Tailscale 身分的請求會被視為該使用者。綁定位址不是 loopback 時，伺服器會拒絕啟動。
- **Agent 驗證**：每個 Agent 一組 Token，資料庫只存 SHA-256 雜湊。伺服器以 Token 決定設備身分，不採信 payload 內容，Agent 無法冒用其他設備。
- **Agent 不開放任何監聽埠**，只主動連線到伺服器。
- `.env`、資料庫檔案與 `scripts/pi_check.txt` 不進版本控制。

## 儲存寫入策略

心跳只更新記憶體中的狀態，每 60 秒把所有設備合併成一次交易寫入 SQLite（WAL、`synchronous=NORMAL`），以降低 microSD 的寫入量。伺服器重啟最多遺失最近 60 秒的狀態，CPU／RAM 數值會在下一次心跳恢復。詳見規劃書 4.4。
