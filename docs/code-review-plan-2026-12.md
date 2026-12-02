# 全專案程式碼審查計畫（2026-12）

這份是**計畫**，格式比照 `docs/code-review-2026-11.md`。

**可能有多個審查者同時進行**（例如 Claude 與 Gemini）。為了不互相覆蓋：

- 每個審查者只寫自己的結果檔：Claude 寫 `docs/code-review-2026-12-claude.md`，其他審查者用 `docs/code-review-2026-12-<名稱>.md`。不改別人的結果檔，也不改這份計畫以外的任何檔案。
- 不執行 `uv sync`（會改 `.venv`），一律用 `uv run --no-sync`；pytest 加 `-p no:cacheprovider`、ruff 加 `--no-cache`，不寫共用快取。
- 重現用的暫存檔放在各自的暫存目錄，不放在 repo 裡。
- 各自完成後再由使用者決定是否合併成一份。

## 對象與基準

| 項目 | 值 |
|---|---|
| 審查對象 | `main` @ `f774577`（開始時若 HEAD 已前進，以開始當下的 commit 為準並記下） |
| 上次審查 | `b46cda4`（0.5.2，2026-11-15～16） |
| 之後的變動 | 26 個 commit、115 個檔案、+13,715／−1,265 行：審查修復、0.6.0 穩定化、0.7.0 電源操作 |
| 程式量（不含測試） | 伺服器 Python 約 8,300 行、前端 JS／CSS／模板約 6,000 行、Windows（Agent＋shared＋安裝程式）約 4,600 行、power_bot 約 1,000 行 |
| 測試 | `server/tests` 約 8,800 行（約 760 個）、`server/tests_js` 約 390 行 |
| `VERSION` | 仍是 0.5.2；0.6.0、0.7.0 的內容都在 CHANGELOG「未發版」 |

開始前先跑一次並記下結果，作為基準：

```
uv run --no-sync pytest -p no:cacheprovider
uv run --no-sync ruff check --no-cache
uv run --no-sync ruff format --check --no-cache
node --test server/tests_js/*.test.mjs
```

2026-12-01 在 Windows 上的基準：pytest 829 個（6 個 skip）全過，`test_power.py::test_a_whole_sleep_through_the_real_runner` 有一個 `ResourceWarning`（未關閉的 pipe transport）；ruff 兩項都通過；JS 51 個全過。

## 規則

- **唯讀**。審查期間不改任何程式；修復是審查之後、由使用者決定的另一個階段。
- 遵守 `CLAUDE.md` 的「不要碰」：不碰 `server/data/` 與真的 `.env`、不 SSH、不執行關機／睡眠／`powerctl.ps1`／`bot.py`、不跑安裝程式。要重現就用暫存目錄、暫存資料庫與 `TestClient`。
- **每個發現都要有依據**：指出檔案與行號，說明具體的觸發情境與後果。能用測試或 `TestClient` 重現的就重現，並標「已重現」；只靠讀程式推論的標「推論」。
- **不重複回報已定案的取捨**：`code-review-2026-11.md` 的「需要決定的項目」「已知的取捨」裡已決定不做或接受的，除非情況變了（例如 0.7.0 讓某個取捨的風險變高），否則不列。若要重提，寫明為什麼現在不同。
- `CLAUDE.md` 的每條規則都是檢查項；違反規則本身就是一個發現。
- 文件或註解寫的行為與程式不符，也算發現（歸在文件區塊）。

## 嚴重度

沿用上次的分級：

- **第一優先**：會靜默遺失資料、安全邊界被突破、或壞了不會自己好也不留線索。0.7.0 起再加一類：**非預期地關掉／沒關掉設備**。
- **第二優先**：功能錯誤、會誤導使用者或操作者的狀態與文件。
- **第三優先**：低嚴重度、縱深防禦、可讀性與維護性。

## 區塊與順序

依風險排序。每個區塊做完就把結果**立刻寫進**自己的結果檔，避免對話被壓縮時遺失。

### 1. 電源操作（0.7.0，最高風險）

檔案：`core/power.py`、`core/powerlogic.py`、`core/wake.py`、`core/taskguard.py`、`api/tasks.py`、`api/devices.py` 中相關部分、`power_bot/powerctl.ps1`、`static/js/device.js` 與 `pure.js` 的電源部分、`test_shutdown.py`、`test_powerlogic.py`。

重點：

- 命令列：SSH 參數是否全部來自常數白名單；設備欄位（主機、使用者、埠、金鑰路徑）是否經驗證、能否讓 `ssh` 把它當成選項（例如以 `-` 開頭）；是否一律用參數陣列。
- `powerctl.ps1` 的 forced command：`SSH_ORIGINAL_COMMAND` 的解析是否只接受白名單、多餘的參數與空白如何處理。
- 狀態機：每個狀態都有出口；SSH 逾時、桌機無回應、程序被殺、伺服器重啟時，任務不會卡在進行中；重啟後中斷的任務如何標記。
- 強制關機的二次確認：300 秒有效期、逾時失效、不能重複使用、不能拿 A 設備的確認去關 B 設備、並行的兩個確認請求。
- 互斥：同一台設備的電源任務與喚醒、兩個電源任務同時送出、取消（`abort`）與關機的競態。
- 錯誤輸出：`ssh` 的 stderr 只寫本機 log，不出現在 API 回應、任務結果、操作紀錄。
- 操作紀錄：每個會改變狀態的動作（含確認、取消、逾時）都有 `record()`。
- 子程序與事件迴圈：`ssh` 是否在執行緒或 `asyncio` 子程序中執行、逾時後子程序是否被收掉。
- 0.7.0 沒有新的 migration：確認新增的任務種類與欄位不需要 schema 變更，且舊資料的任務列不會讓新程式出錯。

### 2. 全系統安全性

檔案：`core/auth.py`、`core/http.py`、`main.py`（中介層、CSP、生命週期）、`config.py`、`api/downloads.py`、`api/agent.py`、所有路由的依賴、`test_route_auth.py`。

重點：

- `CLAUDE.md` 安全規則 1～7 逐條對照。
- 新路由（0.6.0、0.7.0）是否都有正確的依賴，`test_route_auth.py` 的例外清單是否被放寬。
- Token 是否出現在 log、操作紀錄、錯誤訊息、任務結果。
- 個人資訊盤點（為之後公開 repo 準備）：目前檔案中的 MAC、區網 IP、Discord ID、帳號名稱、主機名稱，列出位置即可，不改。

### 3. 並行與狀態核心

檔案：`core/state.py`、`core/monitor.py`、`core/selfmon.py`、`core/status.py`、`core/history.py`、`core/sensors.py`、`core/dblock.py`、`main.py` 的背景迴圈、`database.py`。

重點：記憶體狀態與資料庫的一致性、flush 互斥、刪除設備後的復活、背景迴圈遇例外後的恢復、阻塞工作是否離開事件迴圈、`from_status == to_status` 的處理、0.7.0 加入的電源狀態（睡眠中、關機中）與狀態判斷的互動。

### 4. 資料完整性

檔案：`core/backup.py`、`core/rollup.py`、`server/alembic/versions/`、`database.py`、`cli.py`（backup／restore／migrate）。

重點：備份與還原的原子性、WAL、NAS 複本、清理不刪到未彙整的資料、migration 能在既有資料上跑、`AUTOINCREMENT` 規則、升級前備份檔。

### 5. API、schema、model、CLI、Agent 協定

檔案：`api/*`、`schemas/*`、`models/*`、`cli.py`、`shared/src/devicehub_shared/protocol.py`。

重點：每個欄位的長度與範圍、422 一律經 `validation_error`、任何輸入都不會變 500、`PUT` 全欄位、名稱規則、位址驗證、CLI 與 API 套用同一組規則。

### 6. Windows Agent 與安裝程式

檔案：`agents/windows/`、`shared/src/devicehub_shared/collector.py`、`deploy/windows/`（`Core.cs`、`MainWindow.xaml.cs`、`install-agent.ps1`、`uninstall-agent.ps1`、`build-agent-installer.ps1`、`engine.iss`）。

重點：Agent 遇到各種例外是否會自己恢復並留下 log、`C:\ProgramData\DeviceHub` 的權限檢查、Token 處理、撤銷流程、更新與解除安裝。安裝程式只能讀程式碼，**不執行**。

### 7. 前端

檔案：`static/js/*`、`static/css/style.css`、`templates/*`、`server/tests_js/`。

重點：CSP 規則（無 inline、無外部資源）、沒有 `innerHTML`、變更請求都帶 `WRITE_HEADERS`、電源操作的二次確認在介面上不能被繞過、錯誤顯示、輪詢與就地更新、純邏輯是否有測試。

### 8. 測試品質與覆蓋

重點：基準測試結果、間歇失敗（必要時重跑 3 次）、依賴真實時間或搶埠的寫法、0.7.0 的覆蓋缺口（逾時、重啟中斷、並行確認、stderr 不外洩）、測試是否真的會在程式錯時失敗（挑幾個關鍵測試，想一下把程式改壞它會不會紅）。

### 9. 文件與規劃書一致性

檔案：`DeviceHub_Plan.md`、`CHANGELOG.md`、`README.md`、`CLAUDE.md`、`docs/deployment.md`、`docs/agent-windows.md`、`docs/report-outline.md`、`.env.example`、`agents/windows/.env.example`。

重點：文件寫的指令、設定名稱、預設值、行為是否與程式相符；規劃書勾選的項目是否真的做了；未實際執行過的東西有沒有明說；`report-outline.md` 裡要交給老師的描述是否正確。

### 10. power_bot（舊）

檔案：`power_bot/bot.py`、`power_bot/powerlogic.py`、`power_bot/tests/`。

0.8.x 會改成薄殼，所以**只看**：與 `powerctl.ps1` 共用的部分在 0.7.0 改動後是否仍相容、有沒有會讓 Pi 上正在跑的 Bot 壞掉的問題。其餘一律列為「等 0.8.x」，不展開。

## 不在範圍

- 需要實機的驗證（四種電源操作對照 `powerctl.log`、安裝程式實測、Pi 上的 `pytest` 與還原演練）：只整理成清單，放在結果文件的「需要在實機確認的項目」。
- `deploy/windows/setup/make_fonts.py` 鎖定的 commit 與 SHA-256。
- 效能調校與重構建議，除非它會造成錯誤。

## 執行方式

- 在主對話中以 Opus 5.5、high 依序執行區塊 1 → 10。每個區塊開始前先讀 `CLAUDE.md` 對應的規則與 `code-review-2026-11.md` 對應的段落。
- 一個區塊結束就寫入結果文件，並在文件開頭的進度表更新該區塊的狀態，對話被壓縮後可以從表上接續。
- 若使用者同意用子代理平行審查，區塊 3～7 彼此獨立，可以平行；區塊 1、2 留在主對話，區塊 8～10 在最後做（要用到前面的結果）。
- 全部完成後彙整：總評、各優先等級的清單、與上次審查的比較（哪些已修項目又壞了、哪些取捨的風險變了）、建議的修復順序。修復由使用者決定後另外進行。

## 結果文件的骨架

```
# DeviceHub 0.7.0 程式碼審查報告
審查日期／對象 commit／基準測試結果
## 審查方式（區塊、模型、結果摘要表）
## 總評
## 第一優先
## 第二優先（依區塊分小節）
## 第三優先（依區塊分小節）
## 測試
## 需要在實機確認的項目
## 個人資訊盤點（公開 repo 前要處理）
## 檢查過、確認沒問題的部分
```
