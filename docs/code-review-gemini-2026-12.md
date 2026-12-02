# DeviceHub 完整程式碼審查報告（2026-12）

- **審查日期**：`2026-12-01`
- **審查對象**：`main` @ `f774577`（`f774577cae786f4fa7c9928ac1935191831c9fe7`，含工作目錄未提交的 `README.md` 修改：`36 insertions(+), 10 deletions(-)`；不含未追蹤檔案）
- **審查方法**：8 區塊獨立唯讀審查 + 2 路交叉驗證（後端組、前端／邊界／工具組）與隔離環境重現
- **自動化基線（於 Windows 開發環境唯讀實測）**：
  - **`pytest`（完整套件）**：`823 passed, 6 skipped, 2 warnings`（耗時 `281.81s`，結束碼 `0`）。略過的 6 項為設計上僅限 Linux 執行的路徑（`test_cli.py` 4 個 `time.tzset` 測試、`test_restore_safety.py` 2 個符號連結測試）。2 筆警告為 1 筆 `StarletteDeprecationWarning`（`httpx`／`TestClient`）與 1 筆 `server/tests/test_power.py::test_a_whole_sleep_through_the_real_runner` 的 `PytestUnraisableExceptionWarning`（`_ProactorBasePipeTransport.__del__: ValueError: I/O operation on closed pipe`）。另以 `-W default` 單獨執行 `test_power.py` 測得 `52 passed, 5 warnings`（包含 1 組未關閉子程序管線 `ResourceWarning` 與 `PytestUnraisableExceptionWarning`）；獨立執行 Windows Agent＋`shared`＋`power_bot` 測試為 `88 passed`。
  - **`ruff check`**：`All checks passed!`（結束碼 `0`；註：`pyproject.toml:37` 將 `power_bot` 排除於 `ruff` 檢查外）。
  - **`ruff format --check`**：`120 files already formatted`（結束碼 `0`）。
  - **`node --test server/tests_js/*.test.mjs`**：`11 suites`、`51 tests` 全數通過（`51 passed, 0 failed`，結束碼 `0`）。
  - **編碼與換行（EOL／BOM）檢查**：掃描 `178` 個追蹤檔案，依 `CLAUDE.md` 規範 `power_bot/powerctl.ps1`（UTF-8 含 BOM + CRLF）與 `deploy/windows/install-agent.cmd`（CRLF）皆符合規定；惟於 Windows 工作目錄（`core.autocrlf = true`）檢出 `21` 個應為 LF 的追蹤檔案含有 CRLF（含 `.github/workflows/ci.yml`、6 個 `.py` 檔、`Core.cs`、`MainWindow.xaml.cs`、`chart.js`、`devices.js`、`overview.js`、`tasks.js`、`base.html`、`pure.test.mjs` 等），且 `agents/windows/.env.example` 呈現混合換行（11 個 CRLF 與 14 個 LF）。
  - **版本一致性與 Git 歷史機密掃描**：`VERSION`、4 份 `pyproject.toml`（根目錄、`server`、`agents/windows`、`shared`）及 2 份 `__init__.py` 均一致為 `0.5.2`；`deploy/windows/installer/engine.iss` 與 `deploy/windows/setup/DeviceHubSetup.csproj` 靜態預設為 `0.0.0` 並於建置時由 `build-agent-installer.ps1` 注入版號。掃描自 `b46cda4`（2026-11 審查基準）起的 `26` 個 commit，未發現真實機密或 Token（僅 3 筆測試假字串 `dh_not-a-real-token` ×2 與 `dh_token-without-scheme` ×1）。

### 總評

- **整體結論**：本次審查未發現「嚴重（Critical）」等級漏洞，共確認 **3 項高（High）、31 項中（Medium）、29 項低（Low）**（合計 **63 項**不重複問題，其中 `36` 項於隔離環境實際重現、`27` 項由讀碼推得）。全系統安全邊界維持穩固：無未授權的 Tailnet 接管路徑、所有寫入路由受身分驗證與雙重 CSRF 保護、嚴格 CSP 下前端零 XSS 注入點、Token 雜湊隔離與 64 KB Body 上限皆運作如預期。
- **最關鍵風險摘要**：
  1. **停機資料保存鏈路未閉環（`G-H1`、`G-M6`）**：2026-11 P2-8 雖已調整 `_lifespan` 清理順序並新增 `BACKUP_STOP_WAIT_S=10`，但 `uvicorn.run()` 未設 `timeout_graceful_shutdown` 且 `_lifespan` 呼叫無逾時的 `shutdown_default_executor()`；遇卡住的 NAS 手動備份或長請求時，服務會被阻擋進入清理流程並於 20 秒後遭 systemd `SIGKILL`，靜默遺失最多 60 秒的記憶體指標與狀態。
  2. **0.7.0 電源控制狀態機與前端同步缺陷（`G-H2`、`G-M1`～`G-M5`、`G-M13`～`G-M17`）**：後端主體防線（白名單、無 shell 子程序、`TaskGuard`）設計良好，但存在 `abort()` vs `confirm_force()` 競態（已回報「已取消關機」後仍送強制關機）、`to_thread` 取消脫鉤、`SshRunner.run()` 遭取消時漏殺 `ssh` 子行程與輸出無上限、`forcing` 忽略 `signals.abort`、以及含 `\x00` 的 IPv6 Zone ID 觸發 500。前端方面，`awaiting_confirmation` 狀態下強制／取消關機錯誤與回應被靜默吞掉（`G-H2`），`device.js` 關機確認框仍承諾「未存檔程式會擋下關機」，與 2026-12-01 已定案的 `/t 20` 實機強制行為相違（`G-M15`）。
  3. **2026-11 修復殘留與回歸（`G-M4`、`G-M7`～`G-M11`、`G-M18`～`G-M20`、`G-M22`～`G-M23`、`G-M26`～`G-M28`）**：`delete_device` 漏拿 `TaskGuard.lock` 與任務建立產生 TOCTOU 競態（可回 500 或於 `204` 刪除後仍發送喚醒／電源指令）；`monitor.run_checks()` 與停用切換競態、`shown()` 重啟寬限期屆滿至下個 tick 間閃回 `online`、`_snapshot_before_upgrade()` 漏保護剛建快照、`cli revoke-token` 無法以完整 Token 撤銷並印出秘密、`restore` 同秒覆寫等缺口均待收斂。
- **0.7.0 與 WPF 安裝程式評估**：
  - **0.7.0 電源控制**：伺服器端架構清楚且白名單嚴謹，但目前所有測試僅依賴 `FakeSsh` 與假設備，真實 Raspberry Pi 5 與 Windows 桌機尚未進行端到端實機驗收；且 `README.md`（未提交修改）與 `CHANGELOG.md` 對 `0.6.0`／`0.7.0` 進度與行為描述互相矛盾（`G-M26`、`G-M31`），發版前必須一併對齊並修正上述高、中風險項目。
  - **WPF 安裝程式（`DeviceHubSetup.exe`）**：歷經數輪修補仍**完全未在實機執行過**（CI 亦未編譯 `DeviceHubSetup.csproj`），本次複查確認升級停止未先停用排程工作導致檔案鎖定風險（`G-H3`）、`DataFolder.Problem()` 無法偵測懸空 junction 與部分 ACL 缺口（`G-M21`）、重複 `--uninstall` 鎖死與殭屍背景程序（`G-M20`）、`QuietUninstallString`／`[UninstallRun]` 遺漏（`G-M22`）及 403 誤清空 Token（`G-L18`）等問題，**尚不宜直接發布給其他電腦使用，須修復後於 Windows 實機完成安裝、升級與雙模式解除安裝驗收**。

---

## 快速比對總表

| 編號 | 嚴重度 | 來源歸屬 | 區塊 | 問題摘要 | 位置 | 驗證狀態 |
|---|---|---|---|---|---|---|
| G-H1 | 高 | 2026-11 修復殘留或回歸 | 後端生命週期與備份 | `uvicorn.run()` 未設 `timeout_graceful_shutdown`，阻塞手動備份或長請求會阻斷進入 `_lifespan` 並遭 SIGKILL | `server/app/main.py:55,170-198,238-247`、`api/settings.py:481-491`、`core/backup.py:365-377` | 已重現 |
| G-H2 | 高 | 0.7.0 新增 | 前端 JS | `awaiting_confirmation` 狀態下，強制關機與取消關機的錯誤／回應訊息被靜默吞掉 | `server/app/static/js/device.js:800-805,888-903,905-923` | 讀碼推得 |
| G-H3 | 高 | 2026-11 修復殘留或回歸 | Windows 安裝程式 | 升級停止舊 Agent 時未先停用排程工作，5 分鐘看門狗重啟可能鎖住檔案導致更新失敗 | `deploy/windows/setup/Core.cs:639-652,701-720`、`MainWindow.xaml.cs:880-889`、`engine.iss:46` | 讀碼推得 |
| G-M1 | 中 | 0.7.0 新增 | 電源控制核心 | `PowerService.abort()` 與 `confirm_force()` 並行競態可能於回報「已取消關機」後仍執行強制關機 | `server/app/core/power.py:452-482,517-566,774-791` | 已重現 |
| G-M2 | 中 | 0.7.0 新增 | 電源／喚醒核心 | `confirm_force()`、`_request()` 與 `WakeService.request()` 在 `to_thread` 期間遭取消導致資料庫與執行器脫鉤 | `server/app/core/power.py:381-393,517-527`、`core/wake.py:115-128` | 已重現 |
| G-M3 | 中 | 0.7.0 新增 | SSH 執行器與測試 | `SshRunner.run()` 遇 `CancelledError` 未終止回收子行程、`stdout`/`stderr` 無上限，且測試掩蓋取消與重啟回復 | `server/app/core/power.py:252-296,801-806`、`main.py:175`、`tests/test_power.py:459-469` | 已重現 |
| G-M4 | 中 | 2026-11 修復殘留或回歸 | API／任務並行與測試 | `delete_device` 未取得 `TaskGuard.lock`，與任務建立產生 TOCTOU 競態致 500 或對已刪設備送出喚醒／電源指令 | `server/app/api/settings.py:254-280`、`core/taskguard.py:55-97`、`core/wake.py:134-195`、`core/power.py:407-449` | 已重現 |
| G-M5 | 中 | 0.7.0 新增 | 電源控制核心 | `PowerService._shutdown` 在 `forcing` 階段未監聽 `signals.abort`，3 秒強制倒數內取消後仍誤等 45 秒並記為 `failed` | `server/app/core/power.py:473-480,787-797`、`power_bot/powerctl.ps1:146` | 已重現 |
| G-M6 | 中 | 2026-11 修復殘留或回歸 | 後端生命週期與備份 | `_lifespan` 停機呼叫未設 `timeout` 的 `shutdown_default_executor()`，使 `BACKUP_STOP_WAIT_S=10` 失效 | `server/app/main.py:55,189-197`、`core/backup.py:606-612`、`devicehub-api.service:14` | 已重現 |
| G-M7 | 中 | 2026-11 修復殘留或回歸 | 監控與狀態核心 | `monitor.run_checks()` 探測窗口未防護 `enabled` 切換，與設定 API 競態導致狀態短暫反轉並污染 `status_history` | `server/app/core/monitor.py:82-96`、`core/state.py:305-306,351-390`、`api/settings.py:222-236` | 已重現 |
| G-M8 | 中 | 2026-11 修復殘留或回歸 | 狀態核心 | 重啟寬限期屆滿至下次 `monitor_loop` 執行前最多 15 秒空窗期，`StateStore.shown()` 提前解除遮蔽閃回 `online` | `server/app/core/state.py:324-349,409-433`、`core/monitor.py:103-109` | 已重現 |
| G-M9 | 中 | 2026-11 修復殘留或回歸 | 資料庫與遷移 | `_snapshot_before_upgrade()` 清理舊快照未保護剛寫入的快照，且 `run_migrations()` 未解析符號連結路徑 | `server/app/database.py:156-210`、`main.py:119-131`、`cli.py:520-547` | 已重現 |
| G-M10 | 中 | 2026-11 修復殘留或回歸 | 管理 CLI | `devicehub-admin revoke-token` 傳入完整 Token 或逾 10 字元前綴時永遠失敗且將秘密印到 stderr | `server/app/cli.py:238-252`、`core/auth.py:18-44` | 已重現 |
| G-M11 | 中 | 2026-11 修復殘留或回歸 | 備份與還原 CLI | `restore` 的 `before-restore` 備份同秒執行會覆寫、損毀分支未設 `0600` 且未清理暫存側檔 | `server/app/cli.py:370-398,475-497`、`core/backup.py:175-191` | 已重現 |
| G-M12 | 中 | 既有程式碼 | 備份核心 | `copy_backup()` 於 NAS 複本驗證替換成功後，`prune()` 遇 `OSError` 會誤將複本狀態記為 `failed` | `server/app/core/backup.py:292,402-406` | 已重現 |
| G-M13 | 中 | 0.7.0 新增 | 輸入驗證與 SSH | `lan_ip` 與 `tailscale_address` 允許含 `\x00` 與控制字元的 IPv6 Zone ID 及尾端換行，在 `SshRunner` 觸發 500 | `server/app/schemas/settings.py:18-19,120-166`、`models/device.py:24,54`、`core/power.py:233-276` | 已重現 |
| G-M14 | 中 | 0.7.0 新增 | 前端 JS 與模板 | 任務頁將進行中的「睡眠」與「關機」（含待確認）一律顯示為「等待設備上線…」且空狀態文案過時 | `server/app/static/js/tasks.js:12-19`、`core.js:62-78`、`templates/tasks.html:26-30` | 讀碼推得 |
| G-M15 | 中 | 0.7.0 新增 | 前端 JS | 「關機」確認對話框承諾未存檔程式會先阻擋再詢問，與已定案的 `/t 20` 實機行為矛盾 | `server/app/static/js/device.js:870-872`、`power_bot/powerctl.ps1:31-33,125-128` | 讀碼推得 |
| G-M16 | 中 | 0.7.0 新增 | 前端 JS | `device.js` 任務輪詢缺少逾時、序號防護與前景同步，且電源按鈕跨動作互斥不完整 | `server/app/static/js/device.js:372-376,572-575,606-645,725-748,837-923,994-1002` | 讀碼推得 |
| G-M17 | 中 | 0.7.0 新增 | 前端 JS | 設定頁關閉 SSH 電源控制後仍送出隱藏的 `ssh_user`，且新欄位缺少中文驗證標籤 | `server/app/static/js/settings.js:205-225`、`pure.js:319-328`、`schemas/settings.py:137-142` | 讀碼推得 |
| G-M18 | 中 | 2026-11 修復殘留或回歸 | 前端 CSS | 設定頁 Token 發行控制列（及 `.segmented`）於 375px 窄螢幕撐出水平捲動（2026-11 已知未修） | `server/app/static/css/style.css:620-625,772-783`、`templates/settings.html:172-177` | 讀碼推得 |
| G-M19 | 中 | 2026-11 修復殘留或回歸 | 前端圖表 JS | 圖表 tooltip 在觸控裝置點擊無反應且捲動中斷後可能殘留（2026-11 已知未修） | `server/app/static/js/chart.js:174-223` | 讀碼推得 |
| G-M20 | 中 | 2026-11 修復殘留或回歸 | Windows 安裝程式 | 重複啟動解除安裝時固定暫存檔鎖定衝突，第二個行程會殘留為無可見視窗的提權背景程序 | `deploy/windows/setup/App.xaml.cs:48-59,66-76` | 讀碼推得 |
| G-M21 | 中 | 未實測元件 | Windows 安裝程式 | `DataFolder.Problem()` 無法偵測 `C:\ProgramData\DeviceHub` 懸空 junction，且未檢目錄寫入與 `agent.env` 讀取權限 | `deploy/windows/setup/Core.cs:441-499,512-540` | 讀碼推得 |
| G-M22 | 中 | 2026-11 修復殘留或回歸 | Windows 安裝程式 | Inno Setup `QuietUninstallString` 與缺少 `[UninstallRun]` 導致靜默或 `winget` 解除安裝殘留排程與 Token 檔 | `deploy/windows/setup/Core.cs:679-684`、`deploy/windows/installer/engine.iss:25-74` | 讀碼推得 |
| G-M23 | 中 | 2026-11 修復殘留或回歸 | `power_bot` | `power_bot/bot.py` 註解與 `f7f651e` 後的 `powerctl.ps1` 矛盾，且漏檢迴圈末 `abort` 事件與 `ping` 回應內容 | `power_bot/bot.py:6,56,81,144-150,238-250,414-416,588,612` | 讀碼推得 |
| G-M24 | 中 | 0.7.0 新增 | 管理 CLI 與測試 | CLI 測試未隔離真實 `.env`，且 `set-device` 區分大小寫、稽核仍寫死「位址或探測埠」及缺新旗標測試 | `server/app/cli.py:112-115,152,177-178,629`、`tests/conftest.py:35`、`tests/test_cli.py:59-61` | 已重現 |
| G-M25 | 中 | 未實測元件 | 自動化測試覆蓋 | 全專案測試覆蓋缺口：`power_bot`、前端 DOM JS、WPF 安裝程式與實機／Linux 路徑未覆蓋 | `pyproject.toml:37`、`.github/workflows/ci.yml:17-58`、`power_bot/`、`setup/`、`static/js/` | 讀碼推得 |
| G-M26 | 中 | 0.7.0 新增 | 文件與發版 | `README.md`（含未提交修改）與 `CHANGELOG.md` 對 0.6.0／0.7.0 進度與發版邊界互相矛盾 | `README.md:9-20,61`、`CHANGELOG.md:5-86`、`DeviceHub_Plan.md:1442-1443`、`VERSION:1` | 讀碼推得 |
| G-M27 | 中 | 2026-11 修復殘留或回歸 | 文件與規範 | `CHANGELOG.md` 對 `PUT /api/settings/devices/{id}` 行為前後自相矛盾 | `CHANGELOG.md:25,37`、`docs/deployment.md:528`、`schemas/settings.py:202-222` | 已重現 |
| G-M28 | 中 | 2026-11 修復殘留或回歸 | 維運文件 | `docs/deployment.md` 疑難排解列舊版錯誤訊息且「清空 `DEVICEHUB_DEV_USER`」無法修復啟動失敗 | `docs/deployment.md:510`、`server/app/config.py:181-194` | 已重現 |
| G-M29 | 中 | 0.7.0 新增 | 儲存庫設定與文件 | `.gitignore` 未忽略 `server/data/`、`known_hosts` 與 `before-upgrade-*`，與 `docs/deployment.md` 宣稱不符 | `.gitignore:1-47`、`docs/deployment.md:261,271`、`README.md:215` | 已重現 |
| G-M30 | 中 | 既有程式碼 | 檔案格式與規範 | `.gitattributes`、`CLAUDE.md` 與實際檔案換行格式不一致，且 `agents/windows/.env.example` 呈混合 EOL | `CLAUDE.md:117-121`、`.gitattributes:1-10`、`agents/windows/.env.example:1-25` | 已重現 |
| G-M31 | 中 | 0.7.0 新增 | 更新紀錄 | `CHANGELOG.md` `[未發版]` 存在懸空參照、漏列 0.7.0／`power_bot` 變更及桌機實測描述衝突 | `CHANGELOG.md:33,62,68,72,76,79-82`、`shared/.../collector.py:64-72`、`Core.cs:117-127` | 讀碼推得 |
| G-L1 | 低 | 0.7.0 新增 | 電源控制核心 | `_forced_confirmed` 在任務已外部結束為 `interrupted` 時仍遭 `_write_outcome` 覆寫，且缺少資料庫鎖重試 | `server/app/core/power.py:691-732,776-785`、`core/taskguard.py:156-165` | 已重現 |
| G-L2 | 低 | 0.7.0 新增 | SSH 參數與模型驗證 | `SshRunner.argv` 缺少 `--` 分隔符、`UserKnownHostsFile` 未處理含空白路徑，且 `SSH_USER` 允許尾端換行 | `server/app/core/power.py:230-250`、`models/device.py:24` | 已重現 |
| G-L3 | 低 | 2026-11 修復殘留或回歸 | 任務與電源核心 | 提前結束且寫入失敗的任務仍須等到 `deadline_at` 才關閉；另 `_wait_any` 未 `await` 取消的 waiter 且 deadline 估算偏緊 | `server/app/core/taskguard.py:75-97,117-155`、`power.py:395-401,625-650`、`wake.py:179,247-262` | 已重現 |
| G-L4 | 低 | 2026-11 修復殘留或回歸 | 狀態核心 | `StateStore.flush()` 拆分重試遇暫時性錯誤時正序放回 `parts[n:]`，會反轉跨設備待寫轉換順序 | `server/app/core/state.py:550-562,575-578,615-627` | 已重現 |
| G-L5 | 低 | 2026-11 修復殘留或回歸 | 狀態核心 | 剛註冊且已完成網路探測但尚未首次心跳的設備於重啟後失去寬限期，立即轉為 `partial`（`agent_silent`） | `server/app/core/state.py:196,213-214,298-304` | 已重現 |
| G-L6 | 低 | 既有程式碼 | 狀態核心與自監控 | 改為 `nas` 之無 Agent 設備殘留 `agent_status`，且 `SelfMonitor._tick` 與取消 `is_server` 競態時仍寫入自報狀態 | `server/app/core/state.py:229-246,324-332`、`core/selfmon.py:58-72` | 已重現 |
| G-L7 | 低 | 既有程式碼 | 備份核心 | `copy_backup()` 先以預設 umask 寫完暫存檔後才設定 `0600` 權限 | `server/app/core/backup.py:277-278`、`database.py:85-90` | 讀碼推得 |
| G-L8 | 低 | 既有程式碼 | 歷史統計與圖表 | `history.fixed_edges()` 在對齊邊界多跳過一個區間導致少一個桶，`day_edges()` 於整午夜產生重複尾界 | `server/app/core/history.py:133-157`、`tests/test_metrics.py:237` | 已重現 |
| G-L9 | 低 | 2026-11 修復殘留或回歸 | 管理 CLI | `devicehub-admin migrate` 與 `_schema_problem` 遇損毀資料庫未攔截 `sqlite3.DatabaseError` | `server/app/cli.py:532,564-574`、`database.py:132-154` | 已重現 |
| G-L10 | 低 | 既有程式碼 | 備份排程 | `BackupService.due()` 僅設午夜下限未限制上限，時鐘超前跨日後校回會跳過當日備份 | `server/app/core/backup.py:537-548,581-586` | 已重現 |
| G-L11 | 低 | 2026-11 修復殘留或回歸 | 資料庫遷移 | `alembic --sql` 離線模式不相容於 `0005` 與 `0011` 線上查詢式遷移 | `server/alembic/env.py:39-49`、`0005_lan_addresses.py:39`、`0011_autoincrement_ids.py:85-133` | 已重現 |
| G-L12 | 低 | 2026-11 修復殘留或回歸 | HTTP 中介層與協定 | 已認證請求夾帶 4 KB 深度巢狀 JSON 在 `BodySizeLimit` 內觸發 `json.loads` `RecursionError` 並回傳 HTTP 500 | `server/app/core/http.py:179-188`、`main.py:215-218`、`api/agent.py:21-26`、`api/settings.py:167,192` | 已重現 |
| G-L13 | 低 | 既有程式碼 | Token API | `revoke_token()` 回應遺漏記憶體中 `last_used_at`、未清快取且非條件式更新可能重複寫稽核 | `server/app/api/settings.py:346-394`、`api/agent.py:58-75` | 已重現 |
| G-L14 | 低 | 2026-11 修復殘留或回歸 | HTTP 中介層 | `BodySizeLimit` 串流超限 413 缺少 `Connection: close` 且 ASGI 層未拒絕負數／非純數字 `Content-Length` | `server/app/core/http.py:23-31,51-91,105-108` | 已重現 |
| G-L15 | 低 | 既有程式碼 | 下載端點 | `GET /downloads/agent-installer` 未處理列舉後檔案被移除／替換的 `FileNotFoundError` 競態，可能回傳 500 | `server/app/api/downloads.py:88-98,135-143` | 已重現 |
| G-L16 | 低 | 既有程式碼 | 模型／設定與認證 | `ApiToken.name` 長度最長 70 超出宣告 64、`DEV_USER` 未去空白，及刪除微秒競態 403/401 差異 | `server/app/core/auth.py:41,135-140,182`、`api/agent.py:85-92`、`models/token.py:27`、`config.py:49` | 已重現 |
| G-L17 | 低 | 0.7.0 新增 | 前端 JS／HTML | 電源按鈕換行缺垂直間距、檢查時間混用本地時鐘、極小值圖表刻度重複與部分 `fetch` 缺逾時 | `server/app/templates/device.html:61-68`、`device.js:583,702,746-748`、`pure.js:259`、`overview.js:224-228`、`core.js:268-274` | 讀碼推得 |
| G-L18 | 低 | 既有程式碼 | Windows 安裝程式／認證 | Windows 安裝程式將 `/api/agent/whoami` 的 403（停用／非 Agent 設備）與 401 混淆並清空已存 Token | `deploy/windows/setup/Core.cs:188-200`、`MainWindow.xaml.cs:21,530-535`、`server/app/core/auth.py:128-157` | 讀碼推得 |
| G-L19 | 低 | 未實測元件 | Windows 安裝程式 | 「連線設定」頁驗證 Token 後點擊「顯示／隱藏」按鈕會誤觸發 `refresh()` 清除已驗證狀態 | `deploy/windows/setup/MainWindow.xaml.cs:594-601,642-658` | 讀碼推得 |
| G-L20 | 低 | 未實測元件 | Windows 安裝程式 | `RetryHeartbeatAsync` 在 `WaitForHeartbeatAsync` 階段未包覆 `try/catch`，`Core.cs:780` 例外會永久鎖死關閉按鈕 | `deploy/windows/setup/MainWindow.xaml.cs:975,983-1004`、`Core.cs:772-784` | 讀碼推得 |
| G-L21 | 低 | 未實測元件 | Windows 安裝程式 | 「連線設定」頁固定視窗高度無捲動容器在多重提示時會截斷內容，長設備名稱缺少換行 | `deploy/windows/setup/MainWindow.xaml:4-5,49-51`、`MainWindow.xaml.cs:575-630,748,793` | 讀碼推得 |
| G-L22 | 低 | 既有程式碼 | 舊版 PowerShell 腳本 | 舊版 PowerShell 安裝腳本存在 `agent.env` 寫檔後鎖權限的短暫競態及未停用排程工作問題 | `deploy/windows/install-agent.ps1:308,361-390,434-435`、`install-agent.cmd:9` | 讀碼推得 |
| G-L23 | 低 | 0.7.0 新增 | 自動化測試品質 | `power_fakes` 跳過 `waiting` 階段、`test_shutdown` 缺並行／`forcing` 測試及 `sleep(0.6)`，`test_power` 出現未關管線警告 | `server/tests/power_fakes.py:77-85`、`test_shutdown.py:108-126,206-256,421-436`、`test_power.py:402-404,510-541` | 已重現 |
| G-L24 | 低 | 既有程式碼 | 自動化測試品質 | `test_route_auth.py` 涵蓋所有路由但 CSRF 反例未測 `Sec-Fetch-Site: cross-site` 與無效標頭值 | `server/tests/test_route_auth.py:87-88,112-134,153-176`、`core/auth.py:222-225` | 讀碼推得 |
| G-L25 | 低 | 既有程式碼 | 自動化測試品質 | `test_security` 殘留空轉斷言、Agent `Reporter` 初始化未測、`7d`/`1y` 查詢與過時 docstring 缺口 | `server/tests/test_security.py:155-169`、`test_agent.py:38-43`、`test_metrics.py:216-260`、`schemas/settings.py:208` | 讀碼推得 |
| G-L26 | 低 | 0.7.0 新增 | 維運文件 | `docs/deployment.md` 漏列 CLI 參數與 `abort` 的 `offline` 結果，且桌機 ACL 指令有順序與建檔前提風險 | `docs/deployment.md:144,206-222,251-269,290,297`、`server/app/cli.py:155-167`、`api/tasks.py:121-123` | 讀碼推得 |
| G-L27 | 低 | 0.7.0 新增 | 規劃書 | `DeviceHub_Plan.md` 第 9 節資料庫規格與 0.7.0 實作脫節，且 14.3 節實測狀態敘述衝突 | `DeviceHub_Plan.md:997,1006-1008,1069,1506,1541`、`models/task.py:8-74`、`core/audit.py:13-21` | 讀碼推得 |
| G-L28 | 低 | 2026-11 修復殘留或回歸 | 審查文件 | `docs/code-review-2026-11.md` 仍保留已合併的 `takes_agent`／`_token_refusal` 重複清單 | `docs/code-review-2026-11.md:99`、`server/app/core/auth.py:48-67` | 讀碼推得 |
| G-L29 | 低 | 既有程式碼 | 套件設定與範例 | 根目錄與子套件 `pyproject.toml` 的 `requires-python` 上限不一致，且 `.env.example:64` 註解未提及 0.7.0 任務 | `pyproject.toml:5`、`server/pyproject.toml:5`、`agents/windows/pyproject.toml:5`、`shared/pyproject.toml:5`、`.env.example:64` | 已重現 |

---

## 嚴重（Critical）

無。

---

## 高（High）

### G-H1　`uvicorn.run()` 未設定 `timeout_graceful_shutdown`，阻塞中的手動備份或長 HTTP 請求會阻斷進入 `_lifespan` 清理並遭 SIGKILL

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/main.py:55, 170-198, 238-247`、`server/app/api/settings.py:481-491`、`server/app/core/backup.py:365-377, 461-474`、`deploy/systemd/devicehub-api.service:14`、`uvicorn/server.py:296-311`
- **驗證狀態與證據**：**已重現**。以真實 `uvicorn.Server`（未設定 `timeout_graceful_shutdown` 時 `cfg_default=None`）並使同步端點 `/hold` 保持阻塞，設定 `srv.should_exit = True` 實測輸出：`T2-F1: in_run=False cfg_default= None shutdown_before_release= False shutdown_after_release= True resp= [200]`。
- **觸發情境**：`main.py:238-247` 呼叫 `uvicorn.run()` 未傳入 `timeout_graceful_shutdown`（預設 `None`）。依 `uvicorn/server.py:296-311`，`Server.shutdown()` 在 `wait_tasks_to_complete()` 結束前不會進入 `await self.lifespan.shutdown()`。當使用者觸發 `POST /api/settings/backups` 而目標 NAS 掛載卡死（同步路由最多阻塞 `backup_copy_timeout_s=120` 秒），或有任何超過 20 秒的請求進行時執行 `systemctl stop/restart devicehub-api`，Uvicorn 會停在排空階段不放行。
- **影響**：根本不會執行 `_lifespan` 的 `store.flush()`（`main.py:181, 195`）與 `backups.begin_shutdown()`（`183`），20 秒後直接被 `devicehub-api.service` `TimeoutStopSec=20` 觸發 `SIGKILL`，造成 `StateStore` 記憶體中最多 60 秒的指標與狀態轉換全數遺失。
- **建議修法**：在 `main.py:238-247` 的 `uvicorn.run()` 設定符合 `TimeoutStopSec=20` 預算的 `timeout_graceful_shutdown`（例如 `3` 秒，預留約 17 秒給 `_lifespan` 清理與最終 flush）；另可評估讓 `backup_now` 在等待背景 `_copy` 結果前檢查停止狀態。

### G-H2　`awaiting_confirmation` 狀態下，強制關機與取消關機的錯誤／回應訊息被靜默吞掉

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/static/js/device.js:800-805, 888-903, 905-923`
- **驗證狀態與證據**：**讀碼推得**。核對 `device.js:805` 為 `if (shutdownError && task?.status !== "awaiting_confirmation") return shutdownError;`。點擊 `forceButton`（`:905-923`）或 `abortButton`（`:888-903`）呼叫 `setShutdownNote(...)` 寫入 `shutdownError` 並呼叫 `renderShutdown()` 時，因本地 `shutdownTask.status` 仍維持 `"awaiting_confirmation"`，第 805 行條件不成立而跳進 `:807-813` 覆寫成確認提示文字。
- **觸發情境**：關機任務進入 `status === "awaiting_confirmation"` 時，使用者點擊「強制關機（未存檔資料會遺失）」卻遇網路錯誤、伺服器 500 或確認視窗剛過期（409）；或者在同狀態下點擊「取消關機」取得 `body.message` 或 `無法取消：...` 錯誤，在本地 `shutdownTask` 尚未被輪詢切換前訊息即遭屏蔽。
- **影響**：關鍵決策介面發生失敗或取得取消回應時畫面完全沒有提示；若為 409 過期，還會拖延到下一輪 `loadWake()` 把狀態改為 `failed` 後才突然閃出錯誤文字。
- **建議修法**：將按鈕操作的回饋／錯誤訊息渲染於獨立的 `<p>` 節點，或在 `shutdownText()` 中於 `awaiting_confirmation` 警告文字下方一併顯示 `shutdownError`（移除 `:805` 對 `awaiting_confirmation` 的屏蔽），並在發起新動作或逾時時清除。

### G-H3　升級停止舊 Agent 時未先停用排程工作，看門狗重啟可能鎖住檔案導致更新失敗

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`deploy/windows/setup/Core.cs:639-652, 701-720`、`deploy/windows/setup/MainWindow.xaml.cs:880-889`、`deploy/windows/installer/engine.iss:46`
- **驗證狀態與證據**：**讀碼推得**。`Core.cs:639-652` 的 `Agent.Stop()` 只執行 `schtasks.exe /End /TN "\DeviceHub\DeviceHub Agent"` 並殺掉 `devicehub-agent`／`python` 程序，未先執行 `/Disable`；而排程工作設有每 5 分鐘一次的 `TimeTrigger` 與 `RestartOnFailure`（`:701-720`），且在 `MainWindow.xaml.cs:880-889` 中 `Agent.Stop()` 與 `Agent.CopyFiles()` 之間還需執行 `DataFolder.Secure()` 及解壓 Inno Setup（`engine.iss:46` 設定 `CloseApplications=no`）。此為 `docs/code-review-2026-11.md:230` 已記錄但尚未修復的項目。
- **觸發情境**：更新既有 Windows Agent 期間，剛執行完 `Agent.Stop()` 終止舊行程、正準備或正在執行 Inno Setup 覆寫 `C:\Program Files\DeviceHub Agent\` 檔案的幾秒內，恰好撞上 5 分鐘排程觸發時間。
- **影響**：工作排程器會重新拉起 `devicehub-agent.exe` 並鎖定執行檔或 DLL，導致 `CloseApplications=no` 的 Inno Setup 覆寫失敗並中斷更新。
- **建議修法**：在 `Agent.Stop()` 呼叫 `/End` 之前先執行 `schtasks.exe /Change /TN "\DeviceHub\DeviceHub Agent" /Disable` 停用排程工作，待後續 `CreateTask()` 以 `<Enabled>true</Enabled>` 重建啟用（若中途失敗則視狀況於恢復路徑處理）。

---

## 中（Medium）

### G-M1　`PowerService.abort()` 與 `confirm_force()` 並行競態可能於回報「已取消關機」後仍執行強制關機

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/core/power.py:452-482, 517-566, 774-791`
- **驗證狀態與證據**：**已重現**。於暫存 SQLite + `FakeSsh` 隔離環境讓 `ssh.run('abort')` 暫停並並發呼叫 `POST /shutdown/force` 與 `POST /shutdown/abort`，實測輸出：`T1-F1: force_status= 202 abort_json= {'outcome': 'aborted', 'message': '已取消關機。'} ssh_actions= ['shutdown', 'shutdown-force', 'abort'] final_task= ('succeeded', 'probe_offline')`。
- **觸發情境**：任務處於 `awaiting_confirmation` 時，`abort()` 在取得設備與設定 `signals.abort.set()` 前先執行 `await self.ssh.run(target.ssh, CMD_ABORT)`（`power.py:465`）。在這段網路往返空窗期內，`confirm_force()` → `_accept_force()` 看到資料庫仍為 `awaiting_confirmation`，遂將任務改為 `running`（`phase="forcing"`）並設定 `signals.force.set()`；`_shutdown()` 醒來後先檢查尚未設定的 `signals.abort` 而誤判為確認強制，緊接著送出 `CMD_SHUTDOWN_FORCE`。
- **影響**：使用者已獲回報「已取消關機。」且稽核記為取消成功，後端卻仍送出強制關機造成桌機資料遺失（另一時序亦可能 force 回 202 卻被取消）。
- **建議修法**：在 `_create_lock` 與 per-device 記憶體狀態記錄 `abort_in_flight`（或序列化 `abort` 與 `_accept_force`），使進行中的取消阻擋 `confirm_force`；並在 `_shutdown()` 送出 `CMD_SHUTDOWN_FORCE` 前再次檢查 `signals.abort.is_set()`。

### G-M2　`confirm_force()`、`_request()` 與 `WakeService.request()` 在 `to_thread` 期間遭取消導致資料庫與執行器脫鉤

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/core/power.py:381-393, 517-527`、`server/app/core/wake.py:115-128`
- **驗證狀態與證據**：**已重現**。模擬於 `_accept_force` 與 `_create` 提交資料庫後立即取消外層 asyncio Task，實測輸出：`T1-F2a: force_set_after_cancel= False ssh_actions= ['shutdown', 'shutdown-force'] final_status= succeeded forced_flag= True`（逾時窗口結束後意外執行強制關機），以及 `T1-F2b: created2= False task2_status= running running_ids= set()`。
- **觸發情境**：`confirm_force()`（`power.py:521-526`）、`PowerService._request()`（`384-392`）與 `WakeService.request()`（`wake.py:122-128`）皆先 `await asyncio.to_thread(...)` 在背景執行緒提交資料庫變更，返回事件迴圈後才觸發 `signals.force.set()` 或登記 `_running_ids` 與建立背景 `create_task(_run(...))`。若等待 `to_thread` 期間呼叫端協程遭 `CancelledError` 中斷，DB 已寫入而記憶體步驟被跳過。
- **影響**：1) `confirm_force` 若於提交後因 HTTP 連線斷開被取消，強制關機訊號不會即時觸發，反而在 `confirm_window_s`（預設 300 秒）結束後因 DB 呈 `running` 才突然執行強制關機；2) `_request` 或 `WakeService.request` 提交後遭取消會留下沒有執行器但狀態為 `running` 的死任務，鎖住該設備直到 `deadline_at` 到期。
- **建議修法**：以 `asyncio.shield()` 包護「資料庫交易與後續記憶體訊號／啟動執行器」整段流程，或於鎖內提交成功後在不受取消影響的回呼中完成 `_running_ids.add()`、`create_task(_run)` 與 `signals.force.set()`。

### G-M3　`SshRunner.run()` 在 `CancelledError` 時未終止與回收 `ssh` 子行程、`stdout`/`stderr` 無上限，且測試掩蓋取消與重啟回復

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/core/power.py:252-296, 336, 342, 468, 471, 612, 801-806`、`server/app/main.py:175`、`server/tests/test_power.py:459-469`、`server/tests/test_shutdown.py:438-446`
- **驗證狀態與證據**：**已重現**。隔離測試取消執行中的 `SshRunner.run()` 並實測大輸出緩衝：`T1-F3a: child_survived_cancel= True still_alive`、`T1-F3b: stdout_len= 3145728`（3 MiB 輸出完全未截斷）；另以真實 `asyncio.create_task(runner.run(...))` 取消測得 `proc.returncode is None` 為 `True`，證實 `_kill(proc)` 完全未被呼叫。
- **觸發情境**：`SshRunner.run()`（`power.py:263-276`）在 `await asyncio.wait_for(proc.communicate(), ...)` 僅捕捉 `TimeoutError` 與 `OSError`；`PowerService.shutdown()` 取消進行中任務送入 `CancelledError` 時會直接跳過 `_kill(proc)`。此外 `proc.communicate()` 對 `stdout`/`stderr` 無位元組上限，且 `log.info/warning/error`（如 `336, 468, 471, 612`）未截斷輸出；而 `test_power.py:459-469` 只測逾時不測取消，`test_shutdown.py:438-446` 僅直接呼叫 `fail_interrupted()` 而未測真實停機／重啟。
- **影響**：伺服器停機或任務取消時殘留執行中的 `ssh` 子行程與未關閉管線；異常遠端端點若回傳大量輸出，會在 Pi 5（`MemoryMax=512M`）耗盡記憶體並寫爆 journald。（註：`power_bot/bot.py:144` `run_ssh` 亦有同樣未在 `CancelledError` 殺子程序問題）。
- **建議修法**：在 `SshRunner.run()`（及 `power_bot/bot.py:144`）捕獲 `asyncio.CancelledError`，呼叫 `await _kill(proc)` 後再 `raise`；對 `stdout`/`stderr` 設固定讀取上限（如 16–64 KiB）並在寫入 log 前截斷；補齊取消子行程與重啟 `TestClient` 回復測試。

### G-M4　`delete_device` 未取得 `TaskGuard.lock`，與任務建立產生 TOCTOU 競態導致 HTTP 500 或對已刪除設備執行電源／喚醒操作

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/api/settings.py:254-280`、`server/app/core/taskguard.py:55-97`、`server/app/core/wake.py:134-195`、`server/app/core/power.py:407-449, 530`、`server/tests/test_shutdown.py:485-495`、`server/tests/test_wake.py:471-480`
- **驗證狀態與證據**：**已重現**。兩路獨立實測均重現交錯後果：先刪除再提交任務回報 `T1-F4_case1: wake_status= 500 delete_status= 204`（外鍵 `IntegrityError`）與 `delete= 204, wake= 500`；`delete_device` 通過 `running==0` 檢查後任務搶先提交並隨 `CASCADE` 刪除時輸出 `T1-F4_orphan_packets_fixed: wake= 202 del= [204] packets_sent= 3`（`tasks_in_db= 0` 仍送出 3 筆 WoL 封包）。（說明：原 Track 7 依假設將此列為 High 並推測會引發 SQLite 快照鎖衝突；經後端隔離驗證已排除快照鎖衝突並統一校準為與其他罕見並發競態一致之中風險，見第 8 節誤報排除）。
- **觸發情境**：`WakeService._create`、`PowerService._create` 與 `_accept_force` 皆持 `taskguard.lock` 序列化「檢查活動任務 → 讀設備 → 建任務」，唯獨 `settings.py:254-280` 的 `delete_device` 未拿 `request.app.state.taskguard.lock` 即執行 `close_abandoned()`、查詢 `ACTIVE_TASK_STATUSES` 與 `session.delete(device)`；且現有 `test_shutdown.py`／`test_wake.py` 僅依序測試。
- **影響**：刪除設備與發起喚醒／睡眠／關機並發時，會拋出未攔截外鍵 `IntegrityError` 回傳 HTTP 500，或在設備與任務已完全刪除並回傳 `204` 後，背景執行器仍對已刪除設備發送 WoL 封包或執行 SSH 電源指令。
- **建議修法**：於 `settings.py` `delete_device` 中將開啟 session 至刪除提交的整個區段納入 `with request.app.state.taskguard.lock:`（或封裝於 `TaskGuard`），並在測試中補上多執行緒 `Barrier` 並行刪除測試。

### G-M5　`PowerService._shutdown` 在 `forcing` 階段未監聽 `signals.abort`，於 3 秒強制倒數內取消後仍誤等 45 秒並記為 `failed`

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/core/power.py:473-480, 500-511, 787-797`、`power_bot/powerctl.ps1:146`
- **驗證狀態與證據**：**已重現**。於隔離環境以 `FakeSsh(stays_up={"shutdown", "shutdown-force"})` 進入 `PHASE_FORCING` 後立即呼叫 `POST /shutdown/abort`，實測輸出：`T1-F5: abort= {'outcome': 'aborted', 'message': '已取消關機。'} final_task= ('failed', 'blocked_by_app')`。
- **觸發情境**：`PowerService.abort()` 針對 `PHASE_FORCING` 進行中任務會送出 `shutdown /a` 並設定 `signals.abort.set()`，但 `_shutdown()` 在 `power.py:788` 送出 `CMD_SHUTDOWN_FORCE` 前未檢查 `signals.abort.is_set()`，第 `791` 行呼叫 `await self._wait_offline(target, timings.force_timeout_s)` 時也漏傳 `signals.abort`。
- **影響**：使用者於 `shutdown /s /f /t 3` 倒數內成功取消並收到「已取消關機。」，該任務卻繼續空等完整的 `force_timeout_s`（預設 45 秒），最終誤標為 `failed`（`blocked_by_app`）並無故鎖定設備長達 45 秒。
- **建議修法**：在 `power.py:788` 送出 `CMD_SHUTDOWN_FORCE` 前檢查 `if signals.abort.is_set(): return self._cancelled()`，並將第 `791` 行改為 `await self._wait_offline(target, timings.force_timeout_s, signals.abort)`，回傳 `ABORTED` 時結束為 `self._cancelled()`。

### G-M6　`_lifespan` 停機呼叫未設 `timeout` 的 `shutdown_default_executor()`，使 `BACKUP_STOP_WAIT_S=10` 對排程備份與阻塞執行緒失效

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/main.py:55, 189-197`、`server/app/core/backup.py:606-612`、`server/app/core/monitor.py:27`、`deploy/systemd/devicehub-api.service:14`
- **驗證狀態與證據**：**已重現**。檢查 Python 3.13 `BaseEventLoop.shutdown_default_executor` 簽名為 `timeout=None`（無時間上限等待）；於 `TestClient(create_app(settings))` 內讓 `backups.run_if_due` 持有鎖 0.7 秒並設 `BACKUP_STOP_WAIT_S=0.1` 後關閉，輸出：`a backup was still running at shutdown` 與 `T2-F2_lock_held: exit_duration=0.70s events= [('flush', ...), ('backups_wait', 0.1, False), ('run_if_due_done', ...), ('flush', ...)]`。
- **觸發情境**：`main.py:190` 等待 `backups.wait(BACKUP_STOP_WAIT_S)`（10 秒）超時印出警告繼續往下走後，緊接著第 `192` 行呼叫未帶 `timeout` 的 `await asyncio.get_running_loop().shutdown_default_executor()`，依舊在原處死等方才放棄的預設執行緒（例如卡在 `backup_loop` 備份或 OS `getaddrinfo` 的 `tcp_probe`）結束。
- **影響**：`BACKUP_STOP_WAIT_S=10` 形同失效；若阻塞超過剩餘停機時間，`main.py:195-197` 的最終 `store.flush()`、`engine.dispose()` 與 `dblock.release()` 皆會被 20 秒的 `SIGKILL` 切斷。
- **建議修法**：為 `main.py:192` 的 `shutdown_default_executor(timeout=...)` 加上符合 20 秒預算的有限逾時（例如 `5` 秒，並處理可能的 `RuntimeWarning`），或將長備份作業改派至專用 executor 以確保最終 flush 與鎖釋放必然完成。

### G-M7　`monitor.run_checks()` 探測窗口期間未防護 `enabled` 切換，與設定 API 競態導致狀態短暫反轉並污染 `status_history`

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/monitor.py:82-96`、`server/app/core/state.py:305-306, 351-390`、`server/app/api/settings.py:222-236`
- **驗證狀態與證據**：**已重現**。雙向交錯實測：1) 停用情境：`T2-F3a: db_enabled= False live_disabled= False status= online hist= [('unknown', 'online', 'all_ok'), ('online', 'unknown', 'disabled'), ('unknown', 'online', 'all_ok')]`；2) 重新啟用情境：`T2-F3b: db_enabled= True live_disabled= True status= unknown metrics_is_none= True hist= [('unknown', 'online', 'all_ok'), ('online', 'unknown', 'disabled'), ('unknown', 'online', 'all_ok')]`。
- **觸發情境**：`monitor.run_checks()` 在多秒 `await asyncio.gather(...)` 非同步 TCP 探測（`monitor.py:91`）前就先讀取啟用與停用設備清單；探測進行期間若設定 API 切換 `device.enabled` 並呼叫 `store.mark_disabled`/`mark_enabled`：1) 剛停用時，`apply_checks()`（`state.py:305-306`）見 `live.disabled` 為真反而呼叫 `_resume(live)` 切回 `online`；2) 剛啟用且心跳已上線時，`monitor.py:93` 呼叫 `mark_disabled(disabled, now)` 將其誤判停用並清空 `live.metrics`。
- **影響**：在 `status_history` 寫入假的狀態翻轉紀錄；停用後設備仍於記憶體短暫顯示 `online`（若同時停機還會寫入 `DeviceStatus`），重新啟用則倒退為 `disabled` 並遺失即時指標最長一個 `probe_interval_s`（15 秒）。
- **建議修法**：在 `StateStore` 為每次 `mark_disabled`／`mark_enabled` 維護單調遞增的 per-device 啟停世代號（或於套用結果前再次檢查最新啟停狀態），略過探測期間已切換啟停狀態之設備的過期探測與 `mark_disabled` 結果。

### G-M8　重啟寬限期屆滿至下次 `monitor_loop` 執行前最多 15 秒空窗期，`StateStore.shown()` 提前解除遮蔽閃回 `online`

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/state.py:324-349, 409-433`、`server/app/core/monitor.py:103-109`
- **驗證狀態與證據**：**已重現**。模擬重啟載入後裝置未送心跳並將單調時鐘推進至第 90 秒（下一輪 `monitor_loop` tick 尚未觸發），實測輸出：`T2-F4_recheck: during_grace= ('unknown', 'unknown') at_90s_before_tick= ('online', 'ok', 600)`。
- **觸發情境**：`StateStore.load()` 設 `awaiting_heartbeat=True` 後，前 90 秒內 `shown()`（`state.py:425`）因 `self._clock() - live.grace_from < agent_timeout_s` 而將副本遮蔽為 `unknown`。一旦單調時鐘跨過 90 秒、下個 15 秒 `monitor_loop` tick 尚未呼喚 `apply_checks()` 結算前，條件 `425` 轉假不再遮蔽，直接曝露載入時殘留的 `overall_status='online'` 與 `agent_status='ok'`。
- **影響**：停機超過 `agent_timeout_s` 重啟時，早已離線的設備會先顯示 90 秒 `unknown`，接著最多閃回 15 秒 `online/ok`（同時 `seconds_since_seen` 顯示數百秒），之後才跳轉 `offline`。
- **建議修法**：在 `StateStore.shown()` 中當 `awaiting_heartbeat` 仍為 `True` 且距離上次心跳已逾時時，即使單調時鐘已達 `agent_timeout_s`，在 `apply_checks()` 結算前仍維持遮蔽為 `unknown`（或依逾時後狀態評估副本）。

### G-M9　`_snapshot_before_upgrade()` 清理舊快照時未保護剛寫入的快照，且 `run_migrations()` 未解析符號連結路徑

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/database.py:156-210`、`server/app/main.py:119-131`、`server/app/cli.py:520-547`
- **驗證狀態與證據**：**已重現**（同函式刪除剛建立之快照已實測重現：`T3-F1: kept_after_upgrade= ['devicehub.db.before-upgrade-0001', 'devicehub.db.before-upgrade-0002'] target_0009_exists= False`；符號連結未 `.resolve()` 係由讀碼對比 `database.py:197` 與 `main.py:119`／`cli.py:520` 推得）。
- **觸發情境**：1) 若磁碟已存在兩份 mtime 較未來（例如過去時鐘超前寫入）的舊升級快照，`_snapshot_before_upgrade()`（`database.py:179-185`）依 `st_mtime` 截斷 `old[BEFORE_UPGRADE_KEEP:]` 時未比照 `backup.py:155` 保護剛建立的 `target`，會把剛建好的升級前備份立刻刪掉卻照常回傳該路徑。2) `run_migrations()`（`database.py:197`）未對 `sqlite_path()` 結果呼叫 `.resolve()`。
- **影響**：時鐘曾超前時升級前備份遭立即刪除造成無還原點；`DEVICEHUB_DB_PATH` 為符號連結時，`before-upgrade` 快照寫於連結目錄且漏檢查真實資料庫旁的 `-wal`。
- **建議修法**：`run_migrations()` 取得路徑後先 `.resolve()`；`_snapshot_before_upgrade()` 清理舊快照時排除本次新建的 `target` 檔名後再計數保留。

### G-M10　`devicehub-admin revoke-token` 傳入完整 Token 或超過 10 字元前綴時永遠失敗且將秘密印到 stderr

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/cli.py:238-252`、`server/app/core/auth.py:18-44`
- **驗證狀態與證據**：**已重現**。使用 `cli add-device` + `issue-token` 取得 46 字元明文 Token 後執行 `cli revoke-token <full_token>`，實測輸出：`T3-F2: rc= 1 token_len= 46 full_token_in_stderr= True`。
- **觸發情境**：`ApiToken.token_prefix` 只存前 10 字元（`TOKEN_PREFIX_LENGTH=10`），而 `cli.py:246` 以 `ApiToken.token_prefix.startswith(prefix, autoescape=True)` 比對。傳入完整明文 Token 或超過 10 字元前綴時永遠無法匹配，且失敗訊息直接將傳入字串印到 `stderr`。
- **影響**：管理員貼入完整 Token 緊急撤銷時必定失敗無法撤銷，同時在終端錯誤輸出或日誌暴露明文秘密。
- **建議修法**：若 `len(prefix) > TOKEN_PREFIX_LENGTH` 應先嘗試 `hash_token(prefix)` 精確比對 `token_hash`（或僅取前 10 字元比對前綴並核實雜湊），且錯誤訊息一律只顯示截短後前綴。

### G-M11　`restore` 的 `before-restore` 備份同秒執行會覆寫、損毀分支未設 `0600` 且未清理暫存側檔

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/cli.py:370-398, 475-497`、`server/app/core/backup.py:175-191`
- **驗證狀態與證據**：**已重現**（同一凍結秒兩度執行 `cli.main(['restore', backup])` 實測重現：`T3-F3_same_sec: rc= (0, 0) count= 1 files= ['devicehub.db.before-restore-20261201-100000']`；POSIX `0600` 權限與側檔清理係由 `cli.py:372, 386-398, 475` 讀碼推得）。
- **觸發情境**：`_keep_current()`（`cli.py:370`）檔名僅精確至秒且直接覆寫未避讓同名衝突；資料庫損毀退回 `shutil.copyfile()` 分支（`386-398`）漏呼叫 `chmod 0o600`；且第 `372` 與 `475` 行清理暫存檔僅刪主檔而未清理 `-wal`／`-shm`／`-journal` 側檔。
- **影響**：一秒內連跑兩次還原會靜默蓋掉第一份 `before-restore`；毀損時的複製複本在 POSIX 下可能為 `0644`（洩漏 Token 雜湊與稽核紀錄）；遺留的側檔可能干擾後續操作。
- **建議修法**：為 `_keep_current()` 比照 `_free_name` 加上同秒衝突序號（並更新清理正則）；`DatabaseError` 分支補設 `os.chmod(..., 0o600)`；統一連同三種 SQLite 側檔一併清理。

### G-M12　`copy_backup()` 於 NAS 複本驗證替換成功後，`prune()` 遇 `OSError` 會誤將複本狀態記為 `failed`

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/core/backup.py:292, 402-406`
- **驗證狀態與證據**：**已重現**。於隔離測試中讓 `copy_backup` 完成 `os.replace` 後於 `prune` 階段的 `unlink` 拋出 `PermissionError("SMB read-only")`，實測輸出：`T3-F4: nas_file_exists= True copy_status= failed err= 複本：PermissionError: SMB read-only`。
- **觸發情境**：`BackupService._run()` 呼叫本機 `prune()` 時（`backup.py:403-406`）已包覆 `try...except OSError`，但 `copy_backup()` 第 `292` 行在 `os.replace(tmp, final)` 成功後呼叫 `prune(copy_dir, keep, protect=final)` 未加例外捕捉，遇 NAS 共享資料夾無刪除舊檔權限或斷線即失敗。
- **影響**：已完整寫入且通過 SHA-256 讀回驗證的新複本被標記為 `failed`，在設定頁發出誤導性失敗警示。
- **建議修法**：比照第 `403-406` 行於 `copy_backup()` 第 `292` 行以 `try...except OSError` 包住 `prune()`，失敗僅記 `log.warning` 而維持複本成功狀態。

### G-M13　`lan_ip` 與 `tailscale_address` 允許含 `\x00` 與控制字元的 IPv6 Zone ID 及尾端換行，在 0.7.0 `SshRunner` 觸發 500

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/schemas/settings.py:18-19, 78-79, 120-135, 154-166, 211-212`、`server/app/models/device.py:24, 54`、`server/app/core/power.py:233-236, 256-276`
- **驗證狀態與證據**：**已重現**。經 `POST /api/settings/devices` 送入含 `\x00` 與 60 KB 之 IPv6 Zone ID 及尾端換行主機名，實測輸出：`T4-F1: null_zone_add= 201 power_check= 500 shutdown_abort= 200 monitor_run_checks= ok big_zone_add= (201, 60008) nl_tailscale_add= (201, "'host\\n'")`。
- **觸發情境**：`DeviceSettingsIn.lan_ip` 未設 `max_length`，且 `_lan_ip()`／`_tailscale()` 直接信任 `ipaddress.ip_address()`（Python 3.9+ 允許超長且含 `\x00`／控制字元的 `%scope_id`）；同時 `_LABEL`／`_MAC`／`SSH_USER` 結尾使用 `$` 而非 `\Z`，使 `host\n.` 經 `.strip()` 與 `.rstrip('.')` 後留下 `host\n`。當設備啟用 SSH 電源控制時，`SshRunner.run()` 呼叫 `create_subprocess_exec` 因參數含 `\x00` 拋出未捕捉 `ValueError`。
- **影響**：已登入使用者可寫入遠超 `String(45)` 的字串或含控制字元之位址；若該設備設定 SSH 控制，執行電源操作會引發 HTTP 500 與任務墜毀。
- **建議修法**：限制 `lan_ip` 長度上限（如 64）並限制 Zone ID 字元集；將正則結尾錨點全數改為 `\Z`；在 `SshRunner` 拒絕控制字元並攔截 `ValueError` 轉為受控錯誤結果。

### G-M14　任務頁將進行中的「睡眠」與「關機」（含待確認）一律顯示為「等待設備上線…」且空狀態文案過時

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/static/js/tasks.js:12-19`、`server/app/static/js/core.js:62-78`、`server/app/templates/tasks.html:26-30`、`server/app/core/power.py:657-661`
- **驗證狀態與證據**：**讀碼推得**。`tasks.js:13` 寫死 `if (TASK_ACTIVE.has(task.status)) return "等待設備上線…";`，完全未區分 `task.action` 與 `task.status`/`phase`；第 `16` 行 `came` 僅排除 `"already_online"` 未排除 `power.py:660` 寫入的 `"already_offline"`；`tasks.html:28` 亦仍留有「關機等其餘電源控制接進伺服器後加入。」字樣。
- **觸發情境**：發起睡眠或關機後開啟 `/tasks` 檢視任務進度，或對已離線設備按睡眠／關機成功結束後檢視結果欄。
- **影響**：進行中的睡眠、關機倒數與 `awaiting_confirmation` 在 `/tasks` 全被顯示成語意完全相反的「等待設備上線…」，已離線設備則多印「（0 秒）」，空狀態說明亦與 0.7.0 實作矛盾。
- **建議修法**：依 `task.action`、`task.status` 與 `task.phase` 顯示對應進行中狀態（`awaiting_confirmation` 顯示 `task.result_message`）；`came` 同時排除 `already_offline`；更新 `tasks.html:28`。

### G-M15　「關機」確認對話框承諾未存檔程式會先阻擋再詢問，與已定案的 `/t 20` 實機行為矛盾

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/static/js/device.js:870-872`、`docs/code-review-2026-11.md:146-147`、`power_bot/powerctl.ps1:31-33, 125-128`
- **驗證狀態與證據**：**讀碼推得**。已定案之 `powerctl.ps1` 維持 `shutdown /s /t 20`（Windows 實測倒數結束直接強制關閉未存檔程式），但 `device.js:870-872` 的 `window.confirm` 仍寫「有未存檔資料的程式可能會擋住關機，那時會再問你要不要強制關機。」。
- **觸發情境**：使用者於設備頁點擊「關機」，依據瀏覽器確認對話框承諾按下確定並保留未存檔文件。
- **影響**：實際倒數 20 秒結束後桌機將直接強制關閉所有程式並遺失未存檔工作，與確認視窗承諾完全相反。
- **建議修法**：改寫 `device.js:870-872`（並視需要更新 `:806` 說明），明確告知 20 秒倒數結束後將直接強制結束所有程式、未存檔資料會遺失，倒數期間按「取消關機」是唯一中斷方式。

### G-M16　`device.js` 任務輪詢缺少逾時、序號防護與前景同步，且電源按鈕跨動作互斥不完整

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/static/js/device.js:372-376, 572-575, 606-645, 725-748, 837-843, 860-923, 994-1002`
- **驗證狀態與證據**：**讀碼推得**。`device.js` 的 `getJson`（`:372-376`）與 `postPower`（`:861`）及 `checkPower`（`:725`）未使用 `core.js` 的 `timeoutSignal`；`loadWake()`（`:606-626`）無遞增請求序號且 `:1000-1002` 只檢查 `!wakeActive()` 而不排除 `sleepActive()`/`shutdownActive()`；`#refresh` 與 `visibilitychange` 未同步呼叫 `loadWake()`；`renderWake` 不檢查睡眠／關機，`renderShutdown` 漏檢查 `sleepSending`，且 `abortButton` 與 `forceButton` 未檢查彼此的 `*Sending` 狀態。
- **觸發情境**：慢速網路下舊的 `loadWake()` 回應延遲抵達蓋掉剛按下的關機任務並停掉 2 秒輪詢；或在 `awaiting_confirmation` 時先點「強制關機」後於請求未回前立刻點「取消關機」，從前端直接觸發後端 `G-M1` 競態。
- **影響**：切網時請求長期掛死、UI 任務狀態回溯或停擺，以及前端按鈕連點同時觸發衝突指令。
- **建議修法**：為 `device.js` 所有 `fetch` 補上 `timeoutSignal`；為 `loadWake()` 加序號作廢保護並排除所有活動中任務；於 `#refresh` 與 `visibilitychange` 同步呼叫 `loadWake()`；統一跨動作及 `forceSending`/`abortSending` 互斥鎖並聯動重繪所有電源區塊。

### G-M17　設定頁關閉 SSH 電源控制後仍送出隱藏的 `ssh_user`，且新欄位缺少中文驗證標籤

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/static/js/settings.js:205-225`、`server/app/static/js/pure.js:319-328`、`server/app/schemas/settings.py:137-142`
- **驗證狀態與證據**：**讀碼推得**（註：`settings.js` 行為係讀碼推得；`pure.js` 缺少標籤另經 `node --input-type=module` 實測確認：`errorMessages(422, ...)` 回傳未含中文前綴的英文原文 `['String should have at most 64 characters', 'Input should be none or ssh']`）。
- **觸發情境**：使用者將電源控制選為 SSH 並填入錯誤或超長 `ssh_user`，之後改選「不使用」（隱藏 `#ssh-user-field`）並儲存時，`settings.js:223` 仍無條件送出 `field("ssh_user").value`，遭後端 `DeviceSettingsIn._ssh_user` 驗證攔截；或新欄位發生 422 錯誤時缺少中文欄位名稱前綴。
- **影響**：切換回「不使用」後仍因隱藏欄位報錯無法儲存，或誤把舊 SSH 使用者保留於資料庫。
- **建議修法**：在 `settings.js:223` 改為 `ssh_user: field("power_control").value === "ssh" ? field("ssh_user").value : null`；在 `pure.js:319-328` `FIELD_LABEL` 補上 `power_control`、`ssh_user`（及 `device_type`、`enabled`、`is_server`）並補單元測試。

### G-M18　設定頁 Token 發行控制列於 375px 窄螢幕撐出水平捲動（2026-11 已知未修）

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/static/css/style.css:620-625, 772-783`、`server/app/templates/settings.html:172-177`
- **驗證狀態與證據**：**讀碼推得**。`.issue-controls` 設定 `display: flex; gap: 8px;` 且無 `flex-wrap: wrap`，內部 `.select` 寬度最高 220px，於 375px 手機扣除外層 padding 後卡片內寬僅約 305px，加上按鈕後必然溢出；`.segmented`（`:620-625`）亦無 `flex-wrap: wrap`。對應 `docs/code-review-2026-11.md:252`。
- **觸發情境**：於 375px 寬行動瀏覽器檢視 `/settings`（尤其有已撤銷 Token 顯示「清除已撤銷」按鈕時）或 `/devices` 多設備趨勢列。
- **影響**：版面超出卡片容器並產生整頁水平捲動，影響手機操作體驗。
- **建議修法**：為 `.issue-controls` 與小螢幕下的 `.segmented` 加上 `flex-wrap: wrap;`，並對 `.issue-controls .select` 設定 `min-width: 0; max-width: 100%;`。

### G-M19　圖表 tooltip 在觸控裝置點擊無反應且捲動中斷後可能殘留（2026-11 已知未修）

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/static/js/chart.js:174-223`
- **驗證狀態與證據**：**讀碼推得**。`attachHover()`（`chart.js:186-187`）僅綁定 `pointermove` 與 `pointerleave`，未綁定 `pointerdown` 與 `pointercancel`。對應 `docs/code-review-2026-11.md:242, 309`。
- **觸發情境**：手機或平板上單點折線圖不會觸發 `pointermove`；若手指於圖表滑動期間瀏覽器接管頁面捲動而觸發 `pointercancel`（不觸發 `pointerleave`），tooltip 無法清除。
- **影響**：觸控裝置無法單點查看圖表數值，且捲動中斷後導引線與 tooltip 殘留在畫面上。
- **建議修法**：抽出顯示座標函式同時監聽 `pointerdown` 與 `pointermove`，並於 `pointerleave` 與 `pointercancel` 一併呼叫 `hide()`。

### G-M20　重複啟動解除安裝時固定暫存檔鎖定衝突，第二個行程會殘留為無可見視窗的提權背景程序

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`deploy/windows/setup/App.xaml.cs:48-59, 66-76`
- **驗證狀態與證據**：**讀碼推得**。從安裝目錄以 `--uninstall` 啟動時，`App.xaml.cs:51-52` 一律複製自身至固定檔名 `%TEMP%\DeviceHubSetup-uninstall.exe`（`overwrite: true`）而無全域 `Mutex`；若發生例外進入 `OnUnexpectedError`（`:66-76`）且此時尚未開啟任何視窗，設 `e.Handled = true` 後 WPF 不會自動結束行程。對應 `docs/code-review-2026-11.md:234`。
- **觸發情境**：第一個解除安裝畫面尚未關閉時，再次從安裝目錄啟動 `--uninstall`。
- **影響**：第二個行程因覆寫鎖定中的暫存檔拋出 `IOException`，關閉錯誤視窗後成為無可見介面但持續存在的提權背景程序。
- **建議修法**：暫存複本檔名改含 `Guid.NewGuid()`；在 `App.OnStartup` 開頭加入命名 `Mutex` 阻擋多實例；於 `OnUnexpectedError` 在 `Windows.Count == 0` 時呼叫 `Shutdown(1)`。

### G-M21　`DataFolder.Problem()` 無法偵測 `C:\ProgramData\DeviceHub` 懸空 junction，且未檢查目錄寫入與 `agent.env` 讀取權限

- **來源歸屬**：`未實測元件`
- **位置**：`deploy/windows/setup/Core.cs:441-499, 512-540`
- **驗證狀態與證據**：**讀碼推得**。`DataFolder.Problem()`（`:445-447`）先呼叫會解析 reparse point 的 `File.Exists` 與 `Directory.Exists(Paths.DataDir)` 才呼喚 `Native.Inspect`；對目標不存在的懸空 junction，`Directory.Exists` 回傳 `false` 而直接回傳 `null`（唯讀沙箱嘗試驗證 `mklink /J` 遭拒，故維持讀碼推得）。另 `Check()`（`:489-497`）僅對 `agent.env` 檢查 `ChangeRights`，未檢 `DataDir`/`LogDir`/`logs\*` 是否允許一般帳號寫入，亦未檢 `agent.env` 是否允許一般帳號讀取（`ReadData`）。
- **觸發情境**：本機非管理員帳號預先建立指向不存在目標的懸空 junction，或遺留對一般使用者開放寫入之目錄／開放讀取之 `agent.env`。
- **影響**：安裝程式跳過安全拒絕機制繼續執行 `CreateDirectory`/`SetAccessControl` 或未攔截可能洩漏 Token 的可讀設定檔。
- **建議修法**：`Problem()` 移除前置 `File.Exists`/`Directory.Exists` 判斷，直接以 `Native.Inspect` 搭配檔案不存在例外檢查 `DataDir`；`Check()` 對 `DataDir`、`LogDir`、`logs\*` 均拒絕非信任 SID 的寫入權限，對 `agent.env` 亦拒絕非信任 SID 的讀取／寫入權限。

### G-M22　Inno Setup 註冊的 `QuietUninstallString` 與缺少 `[UninstallRun]` 導致靜默或 `winget` 解除安裝會殘留排程與 Token 檔案

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`deploy/windows/setup/Core.cs:679-684`、`deploy/windows/installer/engine.iss:25-74`、`docs/code-review-2026-11.md:229`
- **驗證狀態與證據**：**讀碼推得**。`Core.cs:679-684` 只改寫登錄機碼的 `UninstallString` 與 `DisplayIcon`，保留了 Inno Setup 寫入的 `QuietUninstallString`（指向 `unins000.exe /SILENT`）；且 `engine.iss` 無 `[UninstallRun]` 停用並刪除 `\DeviceHub\DeviceHub Agent` 排程工作。
- **觸發情境**：透過 `winget uninstall` 或其他靜默工具移除 DeviceHub Agent 時觸發 `QuietUninstallString`。
- **影響**：繞過 WPF 解除安裝畫面，導致未向伺服器撤銷 Token，並於系統殘留含 Token 的 `agent.env` 與每 5 分鐘嘗試啟動已刪除程式的排程工作。
- **建議修法**：在 `Core.cs:679-684` 同步移除或改寫 `QuietUninstallString`（可配合實作無介面靜默解除安裝參數），並於 `engine.iss` 加入 `[UninstallRun]` 清理排程工作。

### G-M23　`power_bot/bot.py` 註解與 `f7f651e` 後的 `powerctl.ps1` 矛盾，且漏檢迴圈末 `abort` 事件與 `ping` 回應內容

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`power_bot/bot.py:6, 56, 81, 144-150, 238-250, 414-416, 588, 612`、`power_bot/powerctl.ps1:31-35`、`server/tests/test_shutdown.py:83-89`
- **驗證狀態與證據**：**讀碼推得**。逐行核對 `bot.py`：1) 第 `:6` 與 `:414-416` 仍寫「不加 `/f` 的優雅關機：有未存檔資料的程式可以擋下來」；2) `:56` `SHUTDOWN_GRACE = 20` 未納入 `test_shutdown.py:83-89` 測試比對；3) `:238-250` `wait_until_offline` 迴圈結束後直接 `return "timeout"`，未像伺服器 `core/power.py:650` 再次檢查 `abort_event.is_set()`；4) `:588` `/status` 只檢查 `ping.ok` 未檢查 `ping.out.strip() == "ok"`；5) `run_ssh` 未在 `CancelledError` 殺子程序且頂層直接讀取 `os.environ["DISCORD_TOKEN"]` 與 `client.run()` 使模組無法於測試匯入。
- **觸發情境**：維護者參考 `bot.py` 註解誤判關機行為；於最後探測區間按 `/abort` 回傳 `timeout`；或 `authorized_keys` 未正確綁定 forced command 時 `/status` 誤判通道正常。
- **影響**：誤導維運認知與在邊界時序回報錯誤訊息，並失去強制指令綁定異常偵測。
- **建議修法**：在 0.8.x 改寫為薄殼前，先同步更正 `bot.py` 註解、補上迴圈末 `abort_event` 與 `ping.out.strip() == "ok"` 檢查、`run_ssh` 加上 `CancelledError` 殺子程序，並將環境變數與 `client.run()` 移入 `main()`。

### G-M24　CLI 測試未隔離真實 `.env`，且 `set-device` 區分大小寫、稽核詳情仍寫死「位址或探測埠」及缺少新旗標測試

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/cli.py:112-115, 152, 177-178, 629`、`server/app/api/settings.py:62-77, 205-215`、`server/tests/conftest.py:35`、`server/tests/test_cli.py:59-61`
- **驗證狀態與證據**：**已重現**。於暫存資料庫實測 `cli.main(["add-device", "DeskTop", ...])` 後以小寫執行 `set-device desktop --power-control ssh --ssh-user kevin` 得 `rc_case = 1`；以精確名稱執行後查詢 `AuditLog` 得 `('device_updated', 'DeskTop', '位址或探測埠')`；讀碼確認 `cli.py:629` 直接呼叫 `Settings()` 未隔離 `.env`，且 `test_cli.py`／`test_power.py` 均未測試 `--power-control`／`--ssh-user`。
- **觸發情境**：開發機根目錄存有真實 `.env` 時執行 CLI／備份／還原測試；或管理員以不同大小寫名稱呼叫 `set-device`、透過 CLI 修改 `--power-control`/`--ssh-user`。
- **影響**：測試環境可能被本機真實 `.env` 污染；CLI `set-device` 與 `add-device` 名稱大小寫規範不一致且在 `audit_log` 寫出錯誤變更欄位。
- **建議修法**：為 CLI 提供測試隔離機制（如 `conftest.py` 遮斷 `_env_file=None`）；`set_device` 改用不分大小寫比對並共用 `api/settings.py` 變更欄位摘要邏輯；補齊新旗標與大小寫測試。

### G-M25　全專案自動化測試覆蓋缺口：`power_bot`、前端 DOM JS、Windows WPF 安裝程式與實機／Linux 路徑未覆蓋

- **來源歸屬**：`未實測元件`
- **位置**：`pyproject.toml:37`、`.github/workflows/ci.yml:17-58`、`power_bot/`、`server/app/static/js/`、`deploy/windows/setup/`
- **驗證狀態與證據**：**讀碼推得**（搭配實跑基線：`pytest` 823 passed / 6 skipped、`node --test` 51 passed）。盤點結果：`power_bot/bot.py`（612 行）與 `powerctl.ps1`（227 行）執行期邏輯 0 測試且被 `ruff` 排除；前端僅 `pure.js` 有測試，`device.js`（1,002 行）、`settings.js`（811 行）、`overview.js`、`chart.js`、`core.js` 無 DOM 測試；`deploy/windows/setup/` 與 `install-agent.ps1` 無單元測試，CI 亦未編譯 `DeviceHubSetup.csproj`；Linux `flock`/`tzset`/symlink/`/sys`/`/proc` 僅依賴 CI 或尚未於 Pi 5 實測。
- **觸發情境**：每次提交修改上述尚未覆蓋的元件時。
- **影響**：CI 全數通過仍無法攔截 C# 編譯錯誤、前端 DOM 互動回歸（如 `G-H2`、`G-M14`～`G-M17`）與安裝程式邏輯缺陷。
- **建議修法**：在 CI Windows 工作流加入 `DeviceHubSetup.csproj` 唯讀建置檢查；將更多前端邏輯抽入 `pure.js`；評估為 `powerctl.ps1` 加入 Pester 語法與白名單測試並盡速執行實機驗收清單。

### G-M26　`README.md`（含未提交修改）與 `CHANGELOG.md` 對 0.6.0／0.7.0 進度與發版邊界互相矛盾

- **來源歸屬**：`0.7.0 新增`
- **位置**：`README.md:9-20, 61`、`CHANGELOG.md:5-86`、`DeviceHub_Plan.md:1442-1443`、`VERSION:1`、`server/app/api/tasks.py:58-174`
- **驗證狀態與證據**：**讀碼推得**。工作目錄未提交的 `README.md:9-20, 61` 仍稱 0.7.0 尚未納入、要先發版 0.6.0 再做 0.7.0；然而 `main` 分支早已合入 0.7.0 睡眠、關機、強制關機與控制通道檢查程式碼，且 `CHANGELOG.md:70-86` 將 `### 0.7.0` 混置於 `## 未發版` 之下。
- **觸發情境**：進行 `0.6.0` 發版或檢視專案現況與 `main` 分支內容時。
- **影響**：極易誤判 `main` 分支僅含 `0.6.0` 穩定化修復，在部署或發版時將尚未實機驗收的 `0.7.0` 電源操作程式碼一併發布。
- **建議修法**：在 `README.md` 與 `CHANGELOG.md` 清楚標明「0.7.0 程式碼已合入 `main`、尚待桌機與 Pi 實機驗收」，並釐清 `0.6.0` 與 `0.7.0` 發版規劃。

### G-M27　`CHANGELOG.md` 對 `PUT /api/settings/devices/{id}` 行為前後自相矛盾

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`CHANGELOG.md:25, 37`、`docs/deployment.md:528`、`server/app/api/settings.py:191-196`、`server/app/schemas/settings.py:202-222`
- **驗證狀態與證據**：**已重現**。`CHANGELOG.md:25` 寫「維持整筆取代（省略的欄位會被重設為預設值）」，第 `37` 行卻寫「必須送完整欄位，缺了回 422」。以 `TestClient` 對新增設備送出僅含 `{"lan_ip": "192.168.0.123"}` 的 `PUT` 請求，實際回傳 `422 Unprocessable Content` 並列出全部 13 個缺漏必填欄位（包含 0.7.0 新增的 `power_control` 與 `ssh_user`）。
- **觸發情境**：查閱 `CHANGELOG.md` 了解設備設定 API 規格時。
- **影響**：同一段「未發版」紀錄互相否定，誤導 API 使用者或測試撰寫。
- **建議修法**：移除或改寫 `CHANGELOG.md:25` 的舊敘述，統一保留第 `37` 行說明並補提 0.7.0 的兩個必填欄位。

### G-M28　`docs/deployment.md` 疑難排解列舊版錯誤訊息且「清空 `DEVICEHUB_DEV_USER`」無法修復啟動失敗

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`docs/deployment.md:510`、`server/app/config.py:181-194`
- **驗證狀態與證據**：**已重現**。文件第 `510` 行列出的症狀為 `DEVICEHUB_DEV_USER is set while DEVICEHUB_HOST is not a loopback address` 並建議「清空 `DEVICEHUB_DEV_USER`」；實測執行 `Settings(_env_file=None, host='0.0.0.0', dev_user='').check()` 仍直接拋出 `RuntimeError: "DEVICEHUB_HOST='0.0.0.0' is not a loopback address..."`。
- **觸發情境**：於 Pi 誤設非 loopback `DEVICEHUB_HOST` 後依 `docs/deployment.md` 疑難排解操作。
- **影響**：清空 `DEVICEHUB_DEV_USER` 後服務依然無法啟動，並依 systemd 規則每 5 秒重啟循環。
- **建議修法**：將 `docs/deployment.md:510` 症狀更新為 `DEVICEHUB_HOST=... is not a loopback address`，並說明須將 `DEVICEHUB_HOST` 改回 `127.0.0.1`（或 `::1`）。

### G-M29　`.gitignore` 未忽略 `server/data/`、`known_hosts` 與 `before-upgrade-*`，與 `docs/deployment.md` 宣稱不符

- **來源歸屬**：`0.7.0 新增`
- **位置**：`docs/deployment.md:261, 271`、`.gitignore:1-47`、`README.md:215`
- **驗證狀態與證據**：**已重現**。執行 `git check-ignore -v server/data/ssh/known_hosts server/data/ssh/id_ed25519_power server/data/devicehub.db.before-upgrade-0010 server/data/devicehub.db.before-upgrade.tmp server/data/foo`，僅 `id_ed25519_power` 命中 `.gitignore:7:id_*`，其餘四項路徑均未被忽略。
- **觸發情境**：於 Pi 依 `docs/deployment.md:261` 在 `server/data/ssh/` 建立 `known_hosts` 或因升級產生 `before-upgrade-*` 後執行 `git status`／`git add`。
- **影響**：違背「金鑰檔與 `server/data/` 都不會進 git」的文件承諾，可能誤將執行期敏感或大量檔案納入版控。
- **建議修法**：在 `.gitignore` 加入 `server/data/`（並比照 `before-restore-*` 補入 `*.db.before-upgrade-*` 及 `*.db.before-upgrade.tmp`）。

### G-M30　`.gitattributes`、`CLAUDE.md` 與實際檔案換行格式不一致，且 `agents/windows/.env.example` 呈混合 EOL

- **來源歸屬**：`既有程式碼`
- **位置**：`CLAUDE.md:117-121`、`.gitattributes:1-10`、`agents/windows/.env.example:1-25`、`.github/workflows/ci.yml:38-58`
- **驗證狀態與證據**：**已重現**。掃描追蹤檔案與 `git ls-files --eol` 實測：`CLAUDE.md` 僅允許 `power_bot/powerctl.ps1` 與 `install-agent.cmd` 使用 CRLF，但 `.gitattributes:9` 將所有 `*.ps1` 設為 `eol=crlf`；Windows 工作區（`core.autocrlf = true`）有 `21` 個應為 LF 的檔案含 CRLF，且 `agents/windows/.env.example` 混合了 `11` 個 CRLF 與 `14` 個 LF。
- **觸發情境**：於 Windows 開發環境編輯檔案或執行 `git add --renormalize .`。
- **影響**：使檔案混雜 CRLF/LF 且造成 `deploy/windows/*.ps1` 與 `CLAUDE.md` 規範反覆飄移。
- **建議修法**：調整 `.gitattributes` 僅對 `power_bot/powerctl.ps1` 與 `*.cmd` 指定 `eol=crlf`（或與 `CLAUDE.md` 釐清其餘 `.ps1`），明確為所有文字副檔名設定 `eol=lf`，正規化既有混合與 CRLF 檔案。

### G-M31　`CHANGELOG.md` `[未發版]` 存在懸空參照、漏列 0.7.0／`power_bot` 變更及桌機實測描述衝突

- **來源歸屬**：`0.7.0 新增`
- **位置**：`CHANGELOG.md:33, 62, 68, 72, 76, 79-82`、`shared/src/devicehub_shared/collector.py:64-72`、`deploy/windows/setup/Core.cs:117-127`
- **驗證狀態與證據**：**讀碼推得**。逐條對照實作發現 6 處誤差：1) 第 79 行結尾「（見下一條已知問題）」無下文（該條已移至前文第 76 行）；2) 第 80-82 行漏列 `sleep` 任務、`ssh_failed`/`ssh_timeout`、`sleep_requested`/`power_check` 及 `shutdown` 互斥；3) 第 72 行「還沒有在桌機上實測」與第 76 行桌機實測紀錄衝突；4) 第 68 行漏記 `power_bot` 連續失敗防抖與 SSH 逾時殺子程序；5) 第 33 行虛擬介面過濾實作於共用 `shared` 套件而非僅伺服器；6) 第 62 行未說明明確輸入 `http://` 時會保留並警告。
- **觸發情境**：開發者或使用者依據 `CHANGELOG.md` 確認功能範圍與實測狀態時。
- **影響**：造成對 0.7.0 與共用模組異動範圍的認知偏差。
- **建議修法**：修正第 79 行參照、精確區分「單獨實測 `powerctl.ps1`」與「尚待 Pi 端端到端驗收」，並補齊上述 0.7.0、`power_bot`、`shared` 與 URL 處理細節。

---

## 低（Low）

### G-L1　`_forced_confirmed` 在任務已外部結束為 `interrupted` 時仍遭 `_write_outcome` 覆寫，且狀態轉換缺少資料庫鎖重試

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/core/power.py:691-732, 776-785`、`server/app/core/taskguard.py:156-165`、`server/tests/test_shutdown.py:421-436`
- **驗證狀態與證據**：**已重現**。重現任務於 `awaiting_confirmation` 被標為 `interrupted` 後確認窗口逾期，輸出：`T1-F6: error_code= confirmation_expired expected=interrupted`。讀碼確認 `power.py:695, 717` 直接單次交易無重試。
- **觸發情境**：確認期間任務在 DB 已被 `fail_interrupted` 結束後確認逾期；或 `_enter_confirmation`/`_forced_confirmed` 瞬間遇 SQLite 短暫鎖定。
- **影響**：原有 `interrupted` 錯誤碼被覆寫為 `confirmation_expired`；遇短暫鎖定直接退化為 `internal_error`。
- **建議修法**：於 `_write_outcome()` 加入 `WHERE Task.status.in_(ACTIVE_TASK_STATUSES)`（並讓 `_forced_confirmed` 回傳三態告知無須再寫），同時為 `_enter_confirmation` 與 `_forced_confirmed` 加上短暫鎖定重試。

### G-L2　`SshRunner.argv` 缺少 `--` 分隔符、`UserKnownHostsFile` 未處理含空白路徑，且 `SSH_USER` 允許尾端換行

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/core/power.py:230-250`、`server/app/models/device.py:24`
- **驗證狀態與證據**：**已重現**。實測輸出：`T1-F7: ssh_user_match_newline= True has_--= False known_hosts_arg= ['UserKnownHostsFile=...\\my dir\\known_hosts']`。
- **觸發情境**：`DEVICEHUB_SSH_KNOWN_HOSTS_PATH` 設於含空白的路徑，或資料表／輸入含尾端換行之 `ssh_user`。
- **影響**：OpenSSH 將未加引號之 `UserKnownHostsFile` 空白視為多檔案分隔符導致驗證失敗；缺乏 `--` 與 `\Z` 降低邊界防禦深度。
- **建議修法**：在目標參數前加 `"--"`；對 `UserKnownHostsFile` 路徑適當加引號或拒絕空白／引號；`SSH_USER` 結尾改 `\Z`。

### G-L3　提前結束且寫入失敗的任務仍須等到 `deadline_at` 才關閉；另 `_wait_any` 未 `await` 取消的 waiter 且 deadline 估算偏緊

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/taskguard.py:75-97, 117-155`、`server/app/core/power.py:395-401, 625-650`、`server/app/core/wake.py:179, 247-262`
- **驗證狀態與證據**：**已重現**。模擬提前結束且寫入持續鎖定失敗的任務並後續發起請求：`T1-F8: running_ids= set() again_status= 200 delete_status= 409`；另實測 `_wait_any()` 結束瞬間：`T1-F8_wait_any: pending_waiters_immediately_after= 1`。
- **觸發情境**：任務 `_finish` 超過約 8.5 秒重試窗口仍寫入失敗並退出後，於 `deadline_at` 到期前嘗試刪除設備；調大 `POWER_PROBE_INTERVAL_S` 時 deadline 亦早於末輪探測。
- **影響**：早該結束的任務持續鎖住設備數分鐘至 `deadline_at` 到期；迴圈關閉時可能產生未 await pending task 警告。
- **建議修法**：將 `_running_ids.add(task.id)` 移入持鎖建立路徑（搭配 `G-M4`）使 `close_abandoned` 可立即收尾；`_wait_any` `finally` 補上 `await asyncio.gather(*waiters, return_exceptions=True)`；deadline 計算加入末輪探測餘裕。

### G-L4　`StateStore.flush()` 拆分重試遇暫時性錯誤時正序放回 `parts[n:]`，會反轉跨設備待寫轉換順序

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/state.py:550-562, 575-578, 615-627`
- **驗證狀態與證據**：**已重現**。模擬整批寫入觸發 `IntegrityError` 進入 `split()` 後對 `part[0]` 拋暫時性 `OperationalError`，下次 flush 實測寫入順序：`T2-F5: [(3, ...), (2, ...), (1, ...)]`。
- **觸發情境**：`batch.split()` 逐設備重試期間遇暫時性鎖定錯誤，第 `556` 行正序迴圈呼叫 `_put_back(rest)`（從前端 `[:0]` 插入）。
- **影響**：跨設備待寫轉換順序反轉；若積壓達 `MAX_PENDING_TRANSITIONS=1000` 觸發裁切，會錯殺較高 `device_id` 的較新事件。
- **建議修法**：將 `state.py:556` 改為 `for rest in reversed(parts[n:]): self._put_back(rest)`。

### G-L5　剛註冊且已完成網路探測但尚未首次心跳的設備於重啟後失去寬限期，立即轉為 `partial`（`agent_silent`）

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/state.py:196, 213-214, 298-304`
- **驗證狀態與證據**：**已重現**。新設備完成網路可達首輪探測並 flush 後模擬重啟載入，輸出：`T2-F6_recheck: before= ('unknown', 'no_data') after= ('partial', 'agent_silent')`。
- **觸發情境**：剛註冊但尚未裝好 Agent 的設備完成網路探測（以 `agent='unknown'`、`no_data` 寫入 DB）後遇到服務重啟。
- **影響**：重啟時 `StateStore.load()`（`:213`）僅對 `agent == 'ok'` 給予寬限期，導致該設備立刻被標記為 `partial`（`agent_silent`）。
- **建議修法**：在 `load()` 中對 `agent == AGENT_UNKNOWN and overall_status == UNKNOWN and failure_reason == REASON_NO_DATA and not disabled` 亦給予開機寬限期（若屬預期設計則補充註解）。

### G-L6　改為 `nas` 之無 Agent 設備殘留 `agent_status`，且 `SelfMonitor._tick` 與取消 `is_server` 競態時仍寫入自報狀態

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/core/state.py:229-246, 324-332`、`server/app/core/selfmon.py:58-72`
- **驗證狀態與證據**：**已重現**。實測曾報過心跳後轉為 `nas` 之設備：`T2-F7a_recheck: expects_agent= False status= online agent_status= timeout`；以及 `_tick` 期間取消 `is_server`：`T2-F7b: is_server= False agent_status= ok last_seen= True`。
- **觸發情境**：將已有歷史心跳的設備類型改為 `nas`；或在 `SelfMonitor._tick` 採集當下於設定頁取消勾選「這台是 DeviceHub 伺服器」。
- **影響**：API 回傳過時 `agent_status='timeout'`；取消勾選瞬間多出一筆自報 `ok` 狀態。
- **建議修法**：`apply_checks()` 當 `not device.expects_agent` 時固定設 `agent = st.AGENT_UNKNOWN`；變更類型或取消 `is_server` 時阻擋／丟棄過期自報。

### G-L7　`copy_backup()` 先以預設 umask 寫完暫存檔後才設定 `0600` 權限

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/core/backup.py:277-278`、`server/app/database.py:85-90`
- **驗證狀態與證據**：**讀碼推得**。`backup.py:277` 先以 `shutil.copyfile(source, tmp)` 寫完整個複本，第 `278` 行才呼叫 `_chmod(tmp, 0o600)`（相較於 `database.py:85-90` 先建立受限檔案再寫入）。
- **觸發情境**：在支援 POSIX 權限的共享掛載（如 NFS）執行複本寫入期間。
- **影響**：傳輸完成前 `.tmp` 短暫以預設 umask 存在，理論上可被同機其他帳號讀取。
- **建議修法**：先以 `0o600` 建檔再寫入內容，同時保留對 CIFS `OSError` 的容錯。

### G-L8　`history.fixed_edges()` 在對齊邊界多跳過一個區間導致少一個桶，`day_edges()` 於整午夜產生重複尾界

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/core/history.py:133-145, 152-157`、`server/tests/test_metrics.py:237`
- **驗證狀態與證據**：**已重現**。整除時刻 `12:00:00` 實測輸出：`T3-F7: fixed_first= 2026-11-14T11:02:00+00:00 fixed_points_count= 29 day_edges_last_two_equal= True`。
- **觸發情境**：於剛好整除 `step_s` 的時刻查詢固定區間圖表，或於當地整午夜查詢 `30d`/`90d`/`1y` 圖表。
- **影響**：整點邊界少顯示最舊 1 個時間桶（如 29 點而非 30 點）；整午夜末尾多出 1 個零寬度重複邊界（非台北 DST 時區跨日亦偏移 1 小時）。
- **建議修法**：僅於未整除時向上進位一格，並在 `day_edges()` 判斷 `edges[-1] != now` 才附加尾點。

### G-L9　`devicehub-admin migrate` 與 `_schema_problem` 遇損毀資料庫未攔截 `sqlite3.DatabaseError`

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/cli.py:532, 564-574`、`server/app/database.py:132-154`
- **驗證狀態與證據**：**已重現**。於損毀 DB 執行 `cli list` 與 `cli migrate`，輸出：`T3-F8: list= DatabaseError: file is not a database migrate= DatabaseError: file is not a database`。
- **觸發情境**：資料庫損毀時執行 `devicehub-admin list` 或 `migrate`。
- **影響**：直接噴出未捕獲 traceback，未引導維運人員使用 `devicehub-admin restore`。
- **建議修法**：在 `migrate` 與 `_schema_problem` 攔截 `sqlite3.DatabaseError` 並以友善 `_fail()` 提示執行還原。

### G-L10　`BackupService.due()` 僅設午夜下限未限制上限，時鐘超前跨日後校回會跳過當日備份

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/core/backup.py:537-548, 581-586`
- **驗證狀態與證據**：**已重現**。模擬於未來日期成功備份後校回正確日期查詢，輸出：`T3-F9: due_on_2026_11_14= False stale= False`。
- **觸發情境**：系統時鐘曾超前跨日並產生未來時間戳備份紀錄後校回。
- **影響**：當日排程備份被跳過且頁面不標示 `stale`（實務上無 RTC 之 Pi 主要為時鐘落後）。
- **建議修法**：在 `due()` 查詢條件加上 `< next_local_midnight`（或 `<= now`）上限。

### G-L11　`alembic --sql` 離線模式不相容於 `0005` 與 `0011` 線上查詢式遷移

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/alembic/env.py:39-49`、`server/alembic/versions/0005_lan_addresses.py:39`、`server/alembic/versions/0011_autoincrement_ids.py:85-133`
- **驗證狀態與證據**：**已重現**。執行 `alembic upgrade head --sql` 於 `0004 -> 0005` 即拋出 `AttributeError: 'NoneType' object has no attribute 'all'`；讀碼確認 `0011` 亦會查詢即時 `sqlite_master`。
- **觸發情境**：嘗試透過 Alembic `--sql` 匯出離線 SQL 腳本時（對線上遷移無影響）。
- **影響**：離線 SQL 產生失敗。
- **建議修法**：於 `alembic/env.py` `run_migrations_offline()` 明確拒絕離線模式或加註僅支援線上升級。

### G-L12　已認證請求夾帶 4 KB 深度巢狀 JSON 在 `BodySizeLimit` 內觸發 `json.loads` `RecursionError` 並回傳 HTTP 500

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/http.py:179-188`、`server/app/main.py:215-218`、`server/app/api/agent.py:21-26`、`server/app/api/settings.py:167, 192`
- **驗證狀態與證據**：**已重現**。`TestClient` 實測未認證送 4 KB 巢狀 JSON 皆先於認證／CSRF 被攔截（`unauth_heartbeat=401`、`unauth_csrf=401`）；已認證呼叫則回 500（`auth_dev=500, auth_hb=500`）。
- **觸發情境**：已認證的使用者或持有效 Token 的 Agent 送出低於 64 KB 但深度超過 Python 遞迴限制的 JSON（不具未認證攻擊風險）。
- **影響**：觸發 `RecursionError` 回傳 500 與完整 traceback，違反「任何輸入不應變成 500」原則。
- **建議修法**：於 `main.py` 註冊 `RecursionError` 例外處理器統一轉回 422（仍保持認證依賴優先於 body 解析）。

### G-L13　`revoke_token()` 回應遺漏記憶體中 `last_used_at`、未清快取且非條件式更新可能重複寫稽核

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/api/settings.py:346-394`、`server/app/api/agent.py:58-75`
- **驗證狀態與證據**：**已重現**。在 flush 前撤銷第二把剛使用之 Token 實測：`T4-F4a_no_flush: hb2= 200 list_last_used= True revoke_last_used= None`、`still_in_store_cache= True`；並發撤銷實測：`T4-F4b: concurrent_token_revoked_audit_count= 2`。
- **觸發情境**：60 秒 flush 窗口內撤銷剛送過心跳的 Token，或同一 Token 遭並發雙重撤銷。
- **影響**：撤銷 API 回應顯示 `last_used_at=None`、記憶體快取未即時清除過期項目，並可能寫出兩筆 `token_revoked` 稽核。
- **建議修法**：改用條件式 `UPDATE ... WHERE revoked_at IS NULL` 保障單次寫入稽核，帶入 `store.token_last_used()` 並於撤銷後呼叫 `store.forget_token(token_id)`。

### G-L14　`BodySizeLimit` 串流超限 413 缺少 `Connection: close` 且 ASGI 層未拒絕負數／非純數字 `Content-Length`

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`server/app/core/http.py:23-31, 51-91, 105-108`
- **驗證狀態與證據**：**已重現**。透過 ASGI `TestClient` 實測送出 `Content-Length: -5` 與逾 64 KB chunked 請求：`T4-F5a: neg_cl_reached_app= True status= 200`、`T4-F5b: cl_413_conn= close chunked_413_status= 413 chunked_413_conn= None`。
- **觸發情境**：於 ASGI 層送入負數／含底線 `Content-Length`（正式環境前端與 Uvicorn h11 會先攔截）或 chunked 串流超限觸發 413。
- **影響**：chunked 413 回應漏帶 `Connection: close`（因 `BodyTooLarge` 繼承 `HTTPException` 先被內層攔截）。
- **建議修法**：限定 `Content-Length` 須為純 ASCII 數字；讓 chunked 超限直接走外層 `_plain()` 回傳 413 並補上 `Connection: close`。

### G-L15　`GET /downloads/agent-installer` 未處理列舉後檔案被移除／替換的 `FileNotFoundError` 競態，可能回傳 500

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/api/downloads.py:88-98, 135-143`
- **驗證狀態與證據**：**已重現**。模擬 `latest_installer()` 返回路徑後、`FileResponse` 開啟前刪除檔案，實測輸出：`T4-F6: status= 500`。
- **觸發情境**：部署或置換安裝檔的瞬間剛好有使用者請求下載安裝程式。
- **影響**：短暫空窗回傳 HTTP 500 而非 404 或重試取得最新版本。
- **建議修法**：在 `download_installer()` 驗證檔案存在／捕捉 `FileNotFoundError` 重試一次 `latest_installer()`，仍無則回 404。

### G-L16　一致性缺口：`ApiToken.name` 長度最長 70 超出宣告 64、`DEV_USER` 未去空白，及刪除微秒競態 403/401 差異

- **來源歸屬**：`既有程式碼`
- **位置**：`server/app/core/auth.py:41, 135-140, 182`、`server/app/api/agent.py:85-92`、`server/app/models/token.py:27`、`server/app/models/device.py:44`、`server/app/config.py:49`
- **驗證狀態與證據**：**已重現**。建立 64 字元設備發 Token 得 `token_name_len= 70`；設 `DEV_USER="   "` 得 `whitespace_dev_user_status= 200`；另實測證實 pysqlite 無自動長快照，刪除落於 `_valid_agent_token` 與 `session.get(Device)` 間回 403、之後回 401。
- **觸發情境**：對 64 字元長名稱設備發行 Token、環境變數誤填純空白 `DEV_USER`，或設備刪除與 Agent 呼叫微秒交錯。
- **影響**：模型宣告長度與實際產出不符、空白操作者寫入稽核、相同無效情境偶現不同狀態碼。
- **建議修法**：將 `ApiToken.name` 截斷至 64 字元（或調大宣告）；對 `Settings.dev_user` 做 `.strip()`；`require_agent` 見 `device is None` 可統一回 401 `"invalid agent token"`。

### G-L17　電源按鈕換行缺垂直間距、檢查時間混用本地時鐘、極小值圖表刻度重複與部分 `fetch` 缺逾時

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/app/templates/device.html:61-68`、`server/app/static/js/device.js:583, 702, 746-748`、`server/app/static/js/pure.js:259`、`server/app/static/js/overview.js:224-228`、`server/app/static/js/core.js:268-274`
- **驗證狀態與證據**：**讀碼推得**（其中 `pure.js:259` 經 `node --input-type=module` 實測 `chartYMax` 輸入 `0.005` 回傳 `0.5`，產出重複刻度 `['1 B/s', '0 B/s', '0 B/s']`）。
- **觸發情境**：窄側欄同時出現多個電源按鈕換行；手機本地時鐘偏移顯示通道檢查時間；網路速率長期極微弱（<= 0.01 B/s）；`overview.js`／`settings.js` 少數請求遇切網。
- **影響**：換行按鈕上下邊框緊貼、時間基準微幅錯位、極端情境圖表 Y 軸重複「0 B/s」、少數請求缺逾時保護；另 `device.js:583, 702` 未防衛 `started_at === null`（目前後端不建立 `pending` 任務）。
- **建議修法**：補齊按鈕列 flex/gap 樣式；`checkResult.at` 改用 `serverNow()`；放寬 `chartYMax` 放大迴圈；補齊 `started_at` 防護與 `timeoutSignal`，`core.js:272` 改用 `setText()`。

### G-L18　Windows 安裝程式將 `/api/agent/whoami` 的 403（停用／非 Agent 設備）與 401 混淆並清空已存 Token

- **來源歸屬**：`既有程式碼`
- **位置**：`deploy/windows/setup/Core.cs:188-200`、`deploy/windows/setup/MainWindow.xaml.cs:21, 530-535`、`server/app/core/auth.py:128-157`
- **驗證狀態與證據**：**讀碼推得**。`Core.cs:197-198` 將任何 HTTP 403 設為 `TokenRejected = true` 並顯示「已在設定頁停用」，接著 `MainWindow.xaml.cs:530-535` 收到 `TokenRejected` 即將 `token = ""` 清空並要求「到 Dashboard 發行新的 Token」。
- **觸發情境**：設備暫時於設定頁取消勾選「納入監控」（原 Token 仍有效）或改為伺服器／NAS 後，在桌機執行更新或「保留設定」重裝。
- **影響**：暫時停用即誤刪本地已存的合法 Token 迫使重新發行；若設備改為伺服器或 NAS，Dashboard 本就禁止發 Token 卻仍誤導使用者前去發行。
- **建議修法**：在 `Core.cs` 區分 401（無效／撤銷）與 403（區分暫時停用與非 Agent 類型）；暫時停用應保留 Token 並允許沿用設定更新或提示重新啟用。

### G-L19　「連線設定」頁驗證 Token 後點擊「顯示／隱藏」按鈕會誤觸發 `refresh()` 清除已驗證狀態

- **來源歸屬**：`未實測元件`
- **位置**：`deploy/windows/setup/MainWindow.xaml.cs:594-601, 642-658`
- **驗證狀態與證據**：**讀碼推得**。`eye.Click` 切換顯示狀態並寫入 `shown.Text`／`hidden.Password` 時會觸發 `TextChanged`/`PasswordChanged` 綁定的 `refresh()`，一旦 `device != null` 即清空驗證卡片與將按鈕重設回「確認」。
- **觸發情境**：在「連線到 DeviceHub」頁成功驗證 Token 後，點選「顯示」／「隱藏」核對內容。
- **影響**：已確認的設備卡片消失，須重新發起 API 驗證。
- **建議修法**：於 `eye.Click` 同步字串時加上靜音旗標暫停觸發 `refresh()`，或比對字串無實質變化時保留 `device`。

### G-L20　`RetryHeartbeatAsync` 在 `WaitForHeartbeatAsync` 階段未包覆 `try/catch`，`Core.cs:780` 例外會永久鎖死視窗關閉按鈕

- **來源歸屬**：`未實測元件`
- **位置**：`deploy/windows/setup/MainWindow.xaml.cs:975, 983-1004`、`deploy/windows/setup/Core.cs:772-784`
- **驗證狀態與證據**：**讀碼推得**。`RetryHeartbeatAsync` 第 `987` 行設 `SetBusy(true)` 後，`try/catch` 只包住 `Agent.Restart()`（`:989-998`），第 `1000` 行的 `await Agent.WaitForHeartbeatAsync(...)` 位於 `try/catch` 之外；而 `Core.cs:780` 直接執行 `DateTime.Now.AddSeconds(-device.SecondsSinceSeen.Value)` 未檢查數值範圍（如收到極大值會拋 `ArgumentOutOfRangeException`）。
- **觸發情境**：按「再試一次」等待心跳期間發生非預期例外（因由 `_ = RetryHeartbeatAsync(retry)` 啟動，例外不會進入 `DispatcherUnhandledException`）。
- **影響**：例外遭捨棄且 `SetBusy(false)` 不執行，永久停用視窗右上角關閉按鈕。
- **建議修法**：將整個 `RetryHeartbeatAsync`（含 `WaitForHeartbeatAsync` 與頁面切換）納入 `try/finally` 保護確保 `SetBusy(false)`，並在 `Core.cs:780` 先檢查浮點數有限與合理範圍。

### G-L21　「連線設定」頁固定視窗高度無捲動容器在多重提示時會截斷內容，長設備名稱缺少換行

- **來源歸屬**：`未實測元件`
- **位置**：`deploy/windows/setup/MainWindow.xaml:4-5, 49-51`、`deploy/windows/setup/MainWindow.xaml.cs:575-630, 748, 793`
- **驗證狀態與證據**：**讀碼推得**。主視窗固定 `760×520` 且 `NoResize`，`PageBody` 外無 `<ScrollViewer>`；`ShowConnect(ExpiredNote)` 同時出現過期橫幅、雙行 `urlNote`、驗證錯誤與檢查卡片會超過中間可用高度，且設備名稱 `TextBlock`（`:748, 793`）未設 `TextWrapping`。
- **觸發情境**：更新時 Token 過期且貼上含路徑的 `http://` 網址進行驗證，或設備名稱較長時。
- **影響**：底部文字與錯誤被截斷看不見，長設備名稱向右切掉。
- **建議修法**：為 `PageBody` 包覆 `<ScrollViewer VerticalScrollBarVisibility="Auto">`，並於設備名稱 `TextBlock` 啟用 `TextWrapping.Wrap`。

### G-L22　舊版 PowerShell 安裝腳本存在 `agent.env` 寫檔後鎖權限的短暫競態及未停用排程工作問題

- **來源歸屬**：`既有程式碼`
- **位置**：`deploy/windows/install-agent.ps1:308, 361-390, 434-435`、`deploy/windows/install-agent.cmd:9`
- **驗證狀態與證據**：**讀碼推得**。`install-agent.ps1:434-435` 先寫入 `agent.env` 再執行 `icacls` 鎖權限、更新未先停用排程且未檢既有目錄擁有者；`install-agent.cmd:9` UAC 提權重啟漏傳 `%*` 參數。
- **觸發情境**：手動執行尚待廢除的舊版 `.cmd`/`.ps1` 腳本時（文件已規劃於新版 WPF 安裝程式驗收後移除）。
- **影響**：寫檔瞬間存在極短視窗暴露設定檔，更新亦可能撞上排程鎖定。
- **建議修法**：於 WPF 安裝程式實機驗收後依計畫移除該三支舊腳本；若續留則補齊安全建檔順序與排程停用。

### G-L23　`power_fakes` 跳過 `waiting` 階段、`test_shutdown` 缺並行與 `forcing` 測試及 `time.sleep(0.6)`，且 `test_power` 於 Windows 產生未關閉子程序管線警告

- **來源歸屬**：`0.7.0 新增`
- **位置**：`server/tests/power_fakes.py:77-85`、`server/tests/test_shutdown.py:108-126, 206-256, 421-436`、`server/tests/test_power.py:402-404, 510-541`
- **驗證狀態與證據**：**已重現**。`FakeSsh.run()` 預設立即將 `network.up` 設為 `False`，使 `test_shutdown.py` 測試全於 `countdown` 結束而從未測過 `PHASE_WAITING`；第 `432` 行硬寫 `time.sleep(0.6)`；且執行 `pytest -W default server/tests/test_power.py` 重現 5 筆 `ResourceWarning`／`PytestUnraisableExceptionWarning`（Windows `fake_ssh.cmd` 子程序管線未回收）。
- **觸發情境**：執行現有 0.7.0 測試套件（亦直接掩蓋 `G-M5` 與 `G-L1`）。
- **影響**：`PHASE_WAITING` 與真實 `forcing` 取消流程缺乏測試驗證，Windows 測試持續產生未關閉句柄警告。
- **建議修法**：在 `power_fakes` 與 `test_shutdown.py` 補齊 `waiting`/`forcing`/並行 `Barrier` 測試並以輪詢取代 `time.sleep(0.6)`；調整 Windows `fake_ssh` 執行方式與事件迴圈清理消除警告。

### G-L24　`test_route_auth.py` 涵蓋了所有路由但 CSRF 反例未測試 `Sec-Fetch-Site: cross-site` 與無效標頭值

- **來源歸屬**：`既有程式碼`
- **位置**：`server/tests/test_route_auth.py:87-88, 112-134, 153-176`、`server/app/core/auth.py:222-225`
- **驗證狀態與證據**：**讀碼推得**。全路由掃描測試對 `USER_WRITES` 僅驗證「完全無 `X-DeviceHub-Request` 標頭」，未測試 `X-DeviceHub-Request: 0`、`Sec-Fetch-Site: cross-site` 與 Agent Token 越權存取使用者端點。
- **觸發情境**：日後新增或修改寫入路由依賴時。
- **影響**：若錯誤簡化 CSRF 檢查條件，全路由測試仍會通過。
- **建議修法**：將上述反例納入 `test_route_auth.py` 全路由參數化測試。

### G-L25　`test_security` 殘留空轉斷言、Agent `Reporter` 初始化未測、`7d`/`1y` 查詢與過時 docstring 有缺口

- **來源歸屬**：`既有程式碼`
- **位置**：`server/tests/test_security.py:155-169`、`agents/windows/tests/test_agent.py:38-43`、`agents/windows/devicehub_agent/reporter.py:38-43`、`server/tests/test_metrics.py:216-260`、`server/app/schemas/settings.py:208`
- **驗證狀態與證據**：**讀碼推得**。`test_security.py:155-169` 宣告並填充 `sent = []` 卻未斷言；`test_agent.py` 直接覆寫 `reporter._client` 繞過 `__init__`；`test_metrics`／`test_rollup` 獨漏 `7d` 與 `1y` 查詢；`schemas/settings.py:208` 引用不存在的 `tests/test_settings_put.py`。
- **觸發情境**：修改 `Reporter` 標頭設定、指標時間範圍查詢或查閱 schema 註解時。
- **影響**：測試保護出現局部盲點與文件指引錯誤。
- **建議修法**：補齊斷言與 `Reporter.__init__`、`7d`/`1y`、剩餘 `pure.js` 函式測試並更正 docstring 檔名。

### G-L26　`docs/deployment.md` 漏列 CLI 參數與 `abort` 的 `offline` 結果，且桌機 ACL 指令有順序與建檔前提風險

- **來源歸屬**：`0.7.0 新增`
- **位置**：`docs/deployment.md:144, 206-222, 251-269, 290, 297`、`server/app/cli.py:155-167`、`server/app/api/tasks.py:121-123`
- **驗證狀態與證據**：**讀碼推得**。`:144` 說明 `set-device` 漏了 `--power-control`／`--ssh-user`；`:290` `abort` 結果漏了第 5 種 `offline`；`:206-207` 先移除繼承再 `/grant` 且 `:221` 假設 `powerctl.log` 已存在；`:251-269` 將金鑰放於 `/home` 下（與日後 `ProtectHome` 沙箱不相容）。
- **觸發情境**：照文件進行桌機權限設定、CLI 操作或套用日後 `ProtectHome` 沙箱時。
- **影響**：新桌機尚未跑過腳本時 `icacls C:\powerctl\powerctl.log` 失敗；未來加沙箱時 SSH 金鑰無法讀取。
- **建議修法**：補齊 CLI 與 `abort` 列舉；調整 `icacls` 指令順序與預建空檔提示；標註未來啟用 `ProtectHome` 須將金鑰移往 `/etc/devicehub/ssh/`。

### G-L27　`DeviceHub_Plan.md` 第 9 節資料庫規格與 0.7.0 實作脫節，且 14.3 節實測狀態敘述衝突

- **來源歸屬**：`0.7.0 新增`
- **位置**：`DeviceHub_Plan.md:997, 1006-1008, 1069, 1506, 1541`、`server/app/models/task.py:8-74`、`server/app/core/audit.py:13-21`
- **驗證狀態與證據**：**讀碼推得**。第 9.7 節仍寫 `action` 含 `shutdown_force / abort`、使用 `parent_task_id`、`went_offline` 與漏記 `ssh_timeout`；9.10 節漏列 `wake_requested` 與 0.7.0 電源稽核項目；14.3 節 `:1506`「尚未在桌機實測」與 `:1541` 實測記載衝突。
- **觸發情境**：依規劃書第 9 節設計 0.8.0 事件或 0.8.x Bot 查詢邏輯時。
- **影響**：查詢條件會寫出不存在的列舉值而查無資料。
- **建議修法**：同步更新規劃書 9.7、9.10 與 14.3 實測狀態說明。

### G-L28　`docs/code-review-2026-11.md` 仍保留已合併的 `takes_agent`／`_token_refusal` 重複清單

- **來源歸屬**：`2026-11 修復殘留或回歸`
- **位置**：`docs/code-review-2026-11.md:99`、`server/app/core/auth.py:48-67`
- **驗證狀態與證據**：**讀碼推得**。`23dd61e` 已將兩處規則合併為共用 `agent_refusal()`，但審查文件第 99 行仍列為待合併項目。
- **觸發情境**：檢視 2026-11 審查報告「已知的取捨」時。
- **影響**：可能針對已完成的重構重複建立待辦。
- **建議修法**：於該處標註已於 `23dd61e` 合併或移除。

### G-L29　根目錄與子套件 `pyproject.toml` 的 `requires-python` 上限不一致，且 `.env.example:64` 註解未提及 0.7.0 任務

- **來源歸屬**：`既有程式碼`
- **位置**：`pyproject.toml:5`、`server/pyproject.toml:5`、`agents/windows/pyproject.toml:5`、`shared/pyproject.toml:5`、`.env.example:64`
- **驗證狀態與證據**：**已重現**。以 Python `tomllib` 解析四份設定檔：根目錄為 `>=3.13,<3.14`，其餘三份子套件僅為 `>=3.13`。`.env.example:64` 仍僅寫 `(e.g. wake requests)`。
- **觸發情境**：單獨於 Python 3.14 環境安裝子套件或查閱 `.env.example` 註解時。
- **影響**：子套件 Python 版本約束與根工作區不一致，註解舉例略顯過時。
- **建議修法**：統一四份 `pyproject.toml` 為 `>=3.13,<3.14`；更新 `.env.example:64` 註解為包含 `wake, sleep, and shutdown requests`。

---

## 2026-11 審查修復覆核表

逐項核對 `docs/code-review-2026-11.md`（基準 `b46cda4`）所列 P1／P2／P3 修復與原「確認沒問題」前提於目前 `main` @ `f774577` 之穩固性：

| 2026-11 項目 | 覆核結論 | 詳細查驗與 0.7.0 影響說明 |
|---|---|---|
| **P1-1**（`restore` 與 WAL 資料保留） | **主體有效，存殘留** | `_keep_current` 已用 SQLite backup API、`wal_checkpoint(TRUNCATE)`、`PRAGMA journal_mode=DELETE` 與 `fsync`。殘留缺口為 `G-M11`（同秒執行覆寫、損毀分支未設 `0600`、未清側檔）。 |
| **P1-2**（per-device flush 隔離與 `protocol.py` 上限） | **主體有效，存微瑕** | `StateStore._flush` 採先整批再拆分個別交易隔離毒資料，`MAX_WINDOW_SAMPLES=240`、`MAX_PENDING_TRANSITIONS=1000` 及 `protocol.py` 邊界與 `Finite` 驗證均紮實。僅發現 `G-L4`（`split` 遇暫時性錯誤正序放回反轉跨設備順序）。 |
| **P1-3**（Windows Agent 迴圈異常捕獲） | **確認穩固** | `main.py` 與 `reporter.py` 妥善攔截非預期回應與例外並記入 `agent.log`；僅 `G-L25` 指出 `Reporter.__init__` 尚未受單元測試直接覆蓋。 |
| **P1-4**（`AUTOINCREMENT` 與刪除設備防復活） | **有殘留／破口** | `0011_autoincrement_ids.py`、三表 `sqlite_autoincrement=True`、`_forgotten` 與 `result.gone` 紮實；但 `G-M4`（`delete_device` 漏拿 `TaskGuard.lock` 可對已刪設備送指令或報 500）與 `G-M9`（`_snapshot_before_upgrade` 漏保護剛建快照、未解符號連結）仍待補齊。 |
| **P1-5**（交易式 DDL、CLI 不自動遷移） | **主體有效，存微瑕** | `alembic/env.py` 已採 `BEGIN IMMEDIATE` + `transaction_per_migration=True` 且 CLI 停止自動遷移。殘留 `G-L9`（`migrate`/`list` 未攔 `DatabaseError`）與 `G-L11`（`--sql` 離線模式不相容）。 |
| **P1-6**（時鐘超前與 rollup 保護） | **確認穩固** | `coverage_end()` 忽略未來桶、`drop_premature()` 保護未彙整資料並只記一筆 error，且 systemd 已加入 `time-sync.target`。僅餘 `G-L10`（`BackupService.due()` 缺未來時間上限）。 |
| **P1-7**（`power_bot` 取消與 `/t 20` 定案） | **邏輯有效，跨元件未同步** | `powerctl.ps1` 維持 UTF-8 BOM + CRLF 且正確回傳 exit 0/2，2026-12-01 定案接受 `/t 20` 隱含 `/f`。但 `G-M23`（`power_bot/bot.py` 舊註解未同步且漏檢迴圈末 `abort` 與 `ping.out`）、`G-M15`（`device.js` 關機確認框仍誤承諾可阻擋）與 0.7.0 新增 `G-M1`/`G-M3`/`G-M5`/`G-L1` 須修正。 |
| **P2-1**（任務 `_finish` 卡死與 `close_abandoned`） | **主體有效，存殘留** | `TaskGuard` 已具重試、`_stopping` 與 `close_abandoned`。仍存 `G-L3`（提前結束且寫入失敗任務仍須等到 `deadline_at`）及 0.7.0 `G-M2`（`to_thread` 取消脫鉤）。 |
| **P2-2／P2-3**（重啟寬限期與停用切換） | **有殘留競態** | `StateStore.load()` 與 `mark_disabled`/`mark_enabled` 主體成立；但新測出 `G-M8`（寬限期屆滿至下個 tick 空窗期 `shown()` 閃回 `online`）、`G-M7`（探測期間與啟停競態）與 `G-L5`（新設備未首報前重啟失寬限期）。 |
| **P2-4**（停用或非 Agent 設備拒絕 Token） | **確認穩固** | `agent_refusal()` 已於 `23dd61e` 合併統一，僅剩檔案過時記載（`G-L28`）、改 `nas` 殘留 `agent_status`（`G-L6`）與安裝程式 403 誤判（`G-L18`）。 |
| **P2-5**（CLI 驗證對齊 API） | **有殘留與 0.7.0 脫節** | `add-device`/`set-device` 主體已走 `DeviceSettingsIn`；但新重現 `G-M10`（`revoke-token` 傳完整 Token 必敗且印秘密）、`G-M24`（`set-device` 區分大小寫、稽核未隨 0.7.0 更新、CLI 測試未隔離 `.env`）。 |
| **P2-6／P2-7**（無探測埠喚醒、`prune` 保護） | **P2-6 穩固；P2-7 有類似殘留** | 無探測埠設備照送 WoL 確認有效；本機備份 `prune(protect=)` 正常，但 `copy_backup()` 替換後 `prune()` 遇錯會誤判失敗（`G-M12`），且升級快照漏保護（`G-M9`）。 |
| **P2-8**（備份卡住與停機順序） | **未閉環（關鍵回歸風險）** | `main.py` 雖已先 flush 與呼叫 `begin_shutdown()`/`BACKUP_STOP_WAIT_S=10`，但 `G-H1`（`uvicorn` 無 `timeout_graceful_shutdown`）與 `G-M6`（`shutdown_default_executor` 無 `timeout`）仍使停機清理可遭阻斷至 `SIGKILL`。 |
| **P2-9／P2-10**（關 access log、`.restoring` 防護） | **確認穩固** | `access_log=False`、`restore` 單一原子換檔與啟動偵測 `.restoring` 均運作正常；僅 `G-M11` 存 `before-restore` 細節缺口。 |
| **P2-11、P2-18、P2-19**（WPF 安裝程式 ACL 與流程） | **未實測且發現多項缺陷** | **完全未在實機執行過**。雖有 `Native.Inspect` 與重試機制，仍檢出 `G-H3`（停用排程遺漏）、`G-M21`（懸空 junction 與 ACL 檢查缺口）、`G-M20`／`G-M22`／`G-L18`～`G-L21`。 |
| **P2-12～P2-15**（64 KB 上限、CSP、`/docs`、loopback/`DEV_USER`） | **防線紮實，存極輕微邊界** | 全數通過實測驗證；僅餘 `G-L12`（已認證 4 KB 巢狀 JSON 500）、`G-L14`（chunked 413 少 `Connection: close`）、`G-L16`（空白 `DEV_USER`）與 `G-M28`（疑難排解舊文案）。 |
| **P2-16／P2-17**（Agent 退避、`.cmd` 提權） | **確認有效** | Agent 40s/300s 退避與 `install-agent.cmd` `>nul` 及引號修正確認穩固。 |
| **P2-20～P2-22**（前端顯示、全形埠、輪詢逾時） | **舊處已修，0.7.0 新處未同步** | 清單頁、設定頁與 `core.js` 輪詢已有保護；但 `G-M16`（`device.js` 電源輪詢與 POST 漏 `timeoutSignal` 與前景更新）及 `G-L17`（`overview.js` 漏 `timeoutSignal`）仍缺保護。 |
| **P2-23～P2-27**（文件與規劃書修正） | **部分被 0.7.0 與後續修改打破** | 舊點多已修妥，但發生 `G-M26`（`README.md` 與 `CHANGELOG.md` 進度衝突）、`G-M27`（`CHANGELOG.md` 同一節對 `PUT` 自相矛盾）、`G-M28`、`G-M29`、`G-M31`、`G-L26`、`G-L27`。 |
| **P3 未修項目與「確認沒問題」前提** | **部分被推翻或由 0.7.0 引入新邊界** | 1) **先前已知未修確認仍存在**：`G-H3`、`G-M18`、`G-M19`、`G-M20`、`G-M22`、`G-M23` 與全部實機確認項目；2) **「StateStore 放回順序正確」前提例外**：`G-L4`（`split` 重試正序放回反轉順序）；3) **「無伺服器端 `subprocess`」前提已於 0.7.0 改變**：0.7.0 引入 `SshRunner` 呼叫 `ssh`（採白名單與無 shell 參數陣列設計良好，但須修復 `G-M3` 取消殺子程序／輸出上限、`G-M13` `\x00` 500 與 `G-L2`）。 |

---

## 已排除的誤報或已定案取捨

以下項目經交叉驗證與隔離實測後已排除為誤報（或經校正降級／已定案設計取捨），不再列為高風險缺陷：

1. **排除「任何未經身分驗證的 Tailnet 節點可透過 4 KB 巢狀 JSON 觸發 500」**：原始審查假設 `BodySizeLimit` 內的 4 KB 深度巢狀 JSON 可供未授權節點攻擊。經真實 `TestClient`（含 `trusted_proxy` 模擬）實測，FastAPI 在呼叫 `request.json()` 前即先執行 `Depends(require_agent)` 與 `Depends(require_user)`：未帶 Token 送 `POST /api/agent/heartbeat` 直接回 `401`；無 Tailscale 身分送 `POST /api/settings/devices` 即使帶 CSRF 標頭仍回 `401`。僅已認證呼叫方會觸發 `RecursionError`，故下修為低風險（`G-L12`）。
2. **排除「`delete_device` 與並行任務觸發 SQLite `BUSY_SNAPSHOT`（`OperationalError: database is locked`）」**：實查 `database.py:29-42` 的 SQLAlchemy Engine 使用 `sqlite3` 預設 `isolation_level=""`，純 `SELECT` 不會在 SQLite 發出 `BEGIN` 建立長讀取快照；實測 `s1` SELECT 後由 `s2` 刪除並提交、`s1` 再刪除提交得 `del_err=None`，且 `delete_device` 若關閉遺留任務亦會先 `commit()`。真正成立的競態後果為外鍵 `IntegrityError` 回 500 與 `204` 刪除後仍發送喚醒／電源指令（`G-M4`）。
3. **校正「`shutdown_default_executor()` 預設等待 3600 秒」**：查核實機 Python 3.13 `BaseEventLoop.shutdown_default_executor` 原始碼，函式簽名為 `timeout=None`（代表無時間上限等待所有執行緒 join），並非 3600 秒；其阻斷 `_lifespan` 收尾的核心缺陷仍成立並已重現（`G-M6`）。
4. **校正「`alembic --sql` 離線模式首個失敗點在 `0011_autoincrement_ids.py`」**：實際執行 `alembic upgrade head --sql` 早在 `0004 -> 0005`（`0005_lan_addresses.py:39`）即因對離線 `MockConnection` 呼叫 `.execute(...).all()` 拋出 `AttributeError`；`0011` 亦同樣不相容（`G-L11`）。
5. **排除「`CheckSavedAsync` 與 `UninstallAsync` 的 `ReadForRevoke()` 會鎖死 WPF 關閉按鈕」**：精讀 `MainWindow.xaml.cs` 確認 `CheckSavedAsync` 未呼叫 `SetBusy(true)` 且 `Server.CheckAsync` 內部全包 `try/catch`；`UninstallAsync` 呼叫的 `ReadForRevoke()` 內部亦有完整 `try/catch`；真正缺乏外層例外保護並會鎖死關閉按鈕的路徑為 `RetryHeartbeatAsync`（`G-L20`）。
6. **已定案設計取捨（不再重複列缺）**：`powerctl.ps1` 維持 `shutdown /s /t 20` 並接受倒數結束後強制關閉未存檔程式（2026-12-01 定案，見 `docs/code-review-2026-11.md:146-147`、`CHANGELOG.md:76`，但 UI 文案須同步改寫，見 `G-M15`）；個人使用不購置安裝程式程式碼簽章（改以網頁顯示 SHA-256）；`power_bot` 寫死 LAN IP／MAC／Discord ID 於私人 repo 不改寫歷史；`StartLimit*` 不設定以利無人值守自動重啟恢復；每日備份先寫本機 SD 卡待 DB 達 50 MB 後再行調整。

---

## 需要在實機確認的項目

以下項目因涉及 Raspberry Pi 5 Linux 核心介面、真實硬體電源狀態、Windows 權限與排程器、或真實行動／桌面瀏覽器環境，靜態分析與本地模擬無法涵蓋：

| 項目 | 在哪裡驗證 | 為何靜態／模擬無法涵蓋 |
|---|---|---|
| Linux 限定測試與核心機制（`test_cli.py` 4 個 `tzset`、`test_restore_safety.py` 2 個 symlink、`dblock.py` `fcntl.flock`、`database.py` `fsync_dir`、DB 符號連結遷移／還原、無 RTC 冷開機 `time-sync.target` 順序） | Raspberry Pi 5（執行完整 `uv run pytest` 與開機觀察） | 本次自動化基線跑在 Windows，該 6 項測試依設計被略過，且 Windows 與 Linux 的檔案鎖定語意、目錄 `fsync` 與無 RTC 校時開機時序完全不同。 |
| `systemd` 停機預算（`TimeoutStopSec=20`）與記憶體 cgroup 上限（`MemoryHigh=384M`、`MemoryMax=512M`） | Raspberry Pi 5（模擬大 DB 或斷網 NAS 掛載下執行 `systemctl stop/restart devicehub-api`） | Windows 無法驗證真實 `systemd` SIGTERM→SIGKILL 時序及 Pi 核心需手動開啟之 cgroup 記憶體控制效果。 |
| 真實 CIFS/NFS `/etc/fstab` 掛載備份、`devicehub-admin restore` 演練與硬體感測（`/sys/class/thermal` 與 `/proc/diskstats`） | Raspberry Pi 5 實機搭配真實 NAS 與 SD/NVMe | `os.path.ismount`、`POSIX_FADV_DONTNEED` 讀回驗證、真實斷網 I/O 卡死逾時及核心感測器路徑對應僅能於真實硬體與網路掛載中觸發。 |
| `tailscale serve` 反向代理轉發實況（含真實使用者與 tagged node 的標頭、`DEV_USER` 代理拒用、chunked 413）與 ~30 MB 安裝檔並發下載／輪詢 | Raspberry Pi 5 + Tailscale 實網環境 | `TestClient` 只能模擬單一標頭字串，無法驗證真實 `tailscaled` 在不同節點型態下送出的確切標頭與 HTTP/1.1 framing 行為。 |
| 0.7.0 Pi ↔ Windows 桌機 SSH 電源控制端對端驗收（`power/check`、`sleep` 確認進 S3 非休眠、`shutdown` 20 秒與 `abort` 17 秒內外 exit 0/2）與 `C:\powerctl` ACL／`power_bot` 版本同步 | Raspberry Pi 5 與 Windows 桌機實機（`icacls C:\powerctl`、觀察 `C:\powerctl\powerctl.log`） | 目前後端測試全用 `FakeSsh`，真實 Windows OpenSSH forced command、S3 電源狀態轉換、非管理員寫入 log 權限與 `powerctl.ps1` 執行期解析皆須於桌機實機驗證。 |
| 新版 WPF 安裝程式 `DeviceHubSetup.exe` 完整生命週期（全新安裝 `icacls C:\ProgramData\DeviceHub`、一般帳號預建目錄／檔案／junction／硬連結拒絕、舊 PowerShell 版升級、離線沿用舊 Token 重試、雙模式解除安裝與 `/api/agent/whoami`／`revoke`、語系曆法排程與優先序 5、高 DPI 顯示） | Windows 10／11 實機（125%/150% DPI、非管理員帳號與系統管理員帳號） | WPF 安裝程式歷經多次修改仍**完全未在實機執行過**（CI 亦未建置），NTFS DACL、reparse point 拒絕邏輯、排程器與 Inno Setup 靜默引擎僅能靠實機測試。 |
| 手機與桌面瀏覽器實機介面（375px 窄螢幕、Noto Sans TC 分片字型、觸控圖表點擊／滑動捲動、切網／鎖屏 `timeoutSignal` 回復、HTTPS／HTTP 剪貼簿複製） | iOS Safari / Android Chrome 與桌面瀏覽器（經 `tailscale serve` HTTPS） | 純 Node 單元測試無真實 DOM 與 CSS 排版引擎，無法驗證 375px 溢出、瀏覽器 `pointercancel` 事件時序及安全上下文剪貼簿權限。 |

---

## 已檢查且確認無誤的關鍵防線

以下防線經跨軌道讀碼、自動化測試或隔離實測驗證確認穩固有效：

1. **網路、Loopback 與代理身分邊界**：`Settings.check()` 強制 `DEVICEHUB_HOST` 必須為 loopback 位址（否則拒絕啟動）；全系統無 CORS 中介軟體；`DEVICEHUB_ALLOWED_USERS` 為空時拒絕所有人（403）；無 `Tailscale-User-Login` 但請求帶有任何代理標頭（`x-forwarded-*`、`tailscale-*`、`forwarded`、`x-real-ip`，不分大小寫）時一律拒用 `DEV_USER`（401）。
2. **全路由認證、雙重 CSRF 與最外層安全標頭**：公開端點僅限 `/health` 與 `/static`；Dashboard 讀取端點皆要求 `require_user`，寫入端點皆要求 `require_user` + `require_dashboard_write`（同時驗證 `X-DeviceHub-Request: 1` 與 `Sec-Fetch-Site` 屬於 `same-origin`/`none`）；`/docs`、`/redoc`、`/openapi.json` 維持關閉；`SecurityHeaders` 位於 ASGI 最外層，確保含靜態檔與 413/404 在內的所有回應均套用嚴格 CSP（`default-src 'none'`、`frame-ancestors 'none'`）、`X-Frame-Options: DENY`、`nosniff` 與 `Referrer-Policy: same-origin`；`test_route_auth.py` 已自動掃描 `app.routes` 含全部 0.7.0 新路由。
3. **前端零 XSS 注入點與就地更新體驗**：全面檢視所有 HTML 模板與前端 JS 檔，完全無 `innerHTML`／`outerHTML`／`eval`／inline `<script>`／inline `<style>`／外部 URL 資源；所有動態資料一律透過 `textContent` 與 `createElement` 安全寫入，且 `core.js` 的 `syncChildren`/`setText` 就地更新保留了手機上選取複製 IP/MAC 的狀態。
4. **Token 生命週期與 Agent 協定邊界**：以 `secrets.token_urlsafe(32)` 產生 Token，資料庫僅存 SHA-256 雜湊與 10 字元前綴；所有發行、驗證與監控規則統一收斂於 `core/auth.py` 的 `agent_refusal()`／`takes_agent()`；`require_agent_token`（`POST /api/agent/revoke`）嚴格限撤銷自身 `token_id` 且 401 固定維持 `"invalid agent token"` 字串與 Windows 安裝程式 `NoRedirect` 契約對齊；Agent 協定設 `extra="ignore"`、拒絕 NaN／無限大（轉 422）與磁碟筆數上限（`<=32`）；`BodySizeLimit` 維持 64 KB 上限；Windows Agent 區分 40s 網路退避與 300s 致命退避且日誌不洩漏 Token。
5. **SSH 指令白名單、無 Shell 執行與輸出隔離**：`SshRunner` 僅允許 5 個常數 `ACTIONS`，以 `asyncio.create_subprocess_exec` 參數陣列啟動（無 `shell=True`），強制啟用 `BatchMode=yes`、`StrictHostKeyChecking=yes`、`ConnectTimeout=10`、`IdentitiesOnly=yes`，並禁止對 `is_server=True` 設備啟用電源控制；`powerctl.ps1` 再次嚴格比對 `$env:SSH_ORIGINAL_COMMAND` 白名單且維持 UTF-8 BOM + CRLF 與倒數常數測試對齊；SSH 錯誤輸出不傳回瀏覽器或寫入 `audit_log`。
6. **跨程序鎖、StateStore 雙鎖紀律與備份／彙整不變量**：`dblock.py` 解析符號連結後對 `.lock` 採排他鎖；Alembic `env.py` 啟用 `BEGIN IMMEDIATE` + `transaction_per_migration=True`；`StateStore` 維持單向 `_flush_lock -> _lock` 鎖順序（鎖內無 I/O 與 log），結合 `_forgotten` + `result.gone` + `sqlite_autoincrement` 阻斷多數刪除復活路徑；`BackupService` 以單一 daemon `_CopyJob` 與背景逾時將 `ismount` 與 NAS 複製隔離於事件迴圈之外並執行 SHA-256 讀回驗證；`rollup.py` 嚴格先 `drop_premature` 再依序執行 `5m -> 1d -> retention` 並保護未彙整資料與進行中任務。
7. **版號單一來源、字型供應鏈與安全預設值**：`VERSION` 與各 Python 套件版號同步一致（`scripts/bump_version.py` 寫前全域檢查）；`make_fonts.py` 鎖定 commit SHA 與檔級 SHA-256 並內附 3 份 SIL OFL 1.1 授權文字；`downloads.py` 嚴格檢查安裝檔檔名格式並於背景執行緒計算 SHA-256；`.env.example`（除測試開關 `DEVICEHUB_ROLLUP_ON_START` 外）與 `agents/windows/.env.example` 全數 39＋7 項設定欄位與安全預設值（`127.0.0.1`、空允許清單）皆核對一致。
