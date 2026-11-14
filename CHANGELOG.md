# 更新紀錄

整個專案共用一個版本號（`VERSION`），伺服器、Agent 與安裝程式一起跳號。發版步驟見 README 的「發版」。

## 0.4.1 — 2026-11-14

設定頁可以刪除設備、移除 Token，並留下操作紀錄。

### Dashboard

- 設定頁：設備可以刪除。刪除會連同它的歷史資料、任務與 Token 一併移除，必須輸入設備名稱確認；還有進行中任務的設備不能刪。
- 設定頁：已撤銷或從未使用的 Token 可以移除，也可以按「清除已撤銷」一次移除全部；還有效而且用過的 Token 要先撤銷。
- 設定頁新增「操作紀錄」：誰新增、修改、刪除了設備，誰發行、撤銷、移除了 Token。只記名稱與時間，不記欄位值與 Token 內容。

### 伺服器

- 新的 `audit_log` 資料表（規劃書 9.10）。紀錄寫在變更的同一個交易裡，設備或 Token 刪除後仍然保留；`devicehub-admin` 的操作也會記錄（操作者為 `cli`）。
- `DELETE /api/settings/devices/{id}?confirm_name=`、`DELETE /api/settings/tokens/{id}`、`POST /api/settings/tokens/remove-revoked`、`GET /api/settings/audit`。
- 新設定：`DEVICEHUB_AUDIT_RETENTION_DAYS`（預設 730 天）。

Windows Agent 沒有變更，不需要重新安裝。

## 0.4.0 — 2026-11-14

從網頁喚醒設備，並追蹤它是否真的上線。

### Dashboard

- 設備詳細頁新增「電源」卡片：按「喚醒」送出 Wake-on-LAN，畫面顯示等待秒數，結束後顯示結果（已上線與花費時間、已經在線、逾時）。
- 任務頁開放：列出每一次喚醒的時間、設備、狀態、結果與發起者。
- 設定頁：家中設備可填「WOL 廣播位址」（選填）。

### 伺服器

- 新的 `tasks` 資料表（規劃書 9.7）。喚醒是一筆任務：連送 3 次封包，之後每 3 秒探測一次，探測埠可連線或 Agent 回報心跳才算成功，90 秒沒有上線記為逾時。
- 設備已經在線時不送封包，直接回報「已在線」；同一台設備已有進行中的喚醒時，回傳原本那筆，不重複建立。
- 伺服器重新啟動時，上一次沒跑完的任務會記為失敗（結果不明）。
- `POST /api/devices/{id}/wake`、`GET /api/tasks`、`GET /api/tasks/{id}`。
- 新設定：`DEVICEHUB_WOL_TIMEOUT_S`、`DEVICEHUB_WOL_PROBE_INTERVAL_S`、`DEVICEHUB_WOL_BROADCAST`。

Windows Agent 沒有變更，不需要重新安裝。

## 0.3.0 — 2026-11-14

第一個有編號的版本，涵蓋到目前為止的所有工作。

### Dashboard

- 外殼與總覽：側欄、設備卡片（CPU、RAM、系統碟、網速、近 1 小時 CPU 小圖）、資源趨勢圖。
- 設備詳細頁：網路／Agent／電源／綜合判斷四格狀態、CPU+RAM 與網路歷史圖（離線區段留白並標示）、狀態紀錄、磁碟、遠端桌面與設備資訊。
- 設定頁：新增與編輯設備（網路位置選「家中／外地」，區網 IP 與 Tailscale 位址分開填寫，由使用者決定而不是推測）；發行與撤銷 Agent Token；下載 Agent 安裝程式。
- 字型：Inter、JetBrains Mono、Noto Sans TC（分片下載，一年快取）；正式的 404 頁面；圖表選擇會記住。

### 伺服器

- 狀態判斷：TCP 探測、網路 × Agent 狀態矩陣、連續失敗才判離線、狀態轉換紀錄。
- 指標：每分鐘平均寫入、5 分鐘與每日彙整、保留期限清理、歷史 API（沒資料的時段回傳空值，不補 0）。
- 設定 API 有 CSRF 防護；`/api/agent/whoami` 供安裝程式確認 Token 與第一次心跳。

### Windows Agent

- 安裝程式 `DeviceHub-Agent-Setup-<版本>.exe`：雙擊即要求系統管理員權限，目標電腦不需要 Python；
  畫面中確認伺服器與 Token、以 SYSTEM 開機執行、可更新與解除安裝。

## 0.1.0 – 0.2.0

未正式發版：專案骨架、Agent 心跳、Pi 部署、PowerShell 安裝腳本，以及開發中的安裝程式（0.2.0）。
