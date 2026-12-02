# DeviceHub 0.5.2 程式碼審查報告

審查日期：2026-11-15～16　對象：`main` @ `b46cda4`（MVP 完成後）

## 審查方式

九個互不重疊的區塊，各由一位審查者唯讀審查；所有審查者都沒有改動 repo。標示「已重現」的項目，審查者用暫存資料庫或 TestClient 實際跑過。彙整時，第一、二優先的項目中標 ✔ 者由彙整者再對照原始碼確認過一次。

| # | 區塊 | 模型 | 結果 |
|---|---|---|---|
| 1 | 並行與狀態核心 | Fable 5.2 | 無嚴重；4 中、7 低 |
| 2 | 資料完整性（備份／還原／彙整／migration） | Fable 5.2 | 1 高、2 中、8 低 |
| 3 | 全系統安全性 | Fable 5.2 | 無嚴重／高；2 中、4 低、6 縱深防禦 |
| 4 | API、schema、model、CLI | Opus 5.5 | 1 高、3 中、6 低 |
| 5 | Windows Agent 與安裝程式 | Opus 5.5 | 5 中、11 低 |
| 6 | 前端 JS 與模板 | Opus 5.5 | 無可利用的注入點；3 中、15 低 |
| 7 | power_bot | Opus 5.5 | 2 高、5 中、6 低 |
| 8 | 測試品質與覆蓋 | Sonnet 5.5 | 275 通過；1 個約 1.4% 機率失敗的測試；覆蓋缺口清單 |
| 9 | 文件／規劃書與實作一致性 | Sonnet 5.5 | 4 高（會誤導操作）、7 中、7 低 |

基準：`uv run pytest` 275 passed；`ruff check` 只有 `deploy/windows/setup/make_fonts.py` 2 個 E501 與 1 個格式未整理。

**總評**：沒有「嚴重」等級。沒有找到 tailnet 上未授權者可接管的路徑，前端沒有可利用的 XSS，git 歷史沒有機密。問題集中在三類：(1) 少見但會**靜默遺失資料**的路徑；(2) 一個元件出錯後**不會自己恢復、也不留線索**的路徑；(3) 文件與實作脫節。

---

## 修復狀態（2026-11-16）

第一、二優先已修復，由 Opus 5.5 與 Sonnet 5.5 分批修改、Fable 5.2 逐批檢查 diff。完整測試通過（由 275 個增加到約 435 個），`ruff` 只剩原本就有的 `make_fonts.py`。第三優先尚未處理（少數順手修掉的見下）。

| 項目 | 狀態 | 驗證方式 |
|---|---|---|
| P1-1、P1-5、P2-10 | 已修 | 新測試；本機重現 499 列 → 修後 499 列 |
| P1-2、P1-4 | 已修（含 migration 0011） | 新測試；在暫存資料庫上實跑：毒心跳回 422、刪掉最大 id 後新設備拿到更大的 id |
| P1-3、P2-16 | 已修 | 新測試 |
| P1-6 | 已修 | 新測試；`test_rollup.py` 的間歇失敗一併修掉 |
| P1-7 | 取消按鈕已修；`/t` 隱含 `/f` 已在桌機證實，倒數結束後直接關閉程式**決定接受**，維持 `/t 20`（個人使用，與 Discord 機器人一致；2026-12-01） | 取消按鈕：純邏輯測試；`/f`、`/t 0`、試作版本：桌機實測 |
| P2-1～P2-9 | 已修 | 新測試 |
| P2-11、P2-18、P2-19 | 已修 | 只有 `dotnet build` 通過，**完全沒有執行過** |
| P2-12～P2-15 | 已修 | 新測試；在瀏覽器實跑：四個頁面在新的 CSP 下無 console 錯誤、`/docs` 回 404、200 KB body 回 413 |
| P2-17 | 已修 | **未執行** |
| P2-20～P2-22 | 已修 | 語法檢查；在瀏覽器實跑探測埠驗證（`abc`、`７００００` 被擋，`２２` 存成 22）。逾時與回到前景的行為未實測 |
| P2-23～P2-27 | 已修 | 逐一對照 `cli.py` 的參數定義 |

順手修掉的第三優先：NaN 讓 422 變 500、lifespan 初始化失敗不釋放鎖、`whoami` 500、`wake_device` 阻塞事件迴圈、`revoke-token ""`、422 原因不進 Agent log、`StartBoundary` 文化格式、「發行 Token」可連點、錯誤橫幅用詞、`powerctl.ps1` 編碼、power_bot 單次探測失敗就判離線與 SSH 逾時、`.env.example` 缺漏。

### 第三優先（2026-11-16 續）

新增 GitHub Actions（`.github/workflows/ci.yml`）：每次 push 在 Ubuntu 與 Windows 上跑測試，Ubuntu 另跑 `ruff`。第一次在 Linux 上跑就全數通過，`dblock` 的 `fcntl` 分支、目錄 `fsync`、時區資料都沒有問題。測試數由 435 增加到 612。

第三優先中「可以直接修」的項目已處理：

- **伺服器**：flush 互斥、符號連結鎖檔、NAS 複本讀回比對 SHA-256 與 `.tmp` 清理、備份「複製中」狀態、剛註冊設備顯示未知、`tasks` 保留 365 天、喚醒寫入操作紀錄、網路速率排除 loopback 與通道介面、Agent 規則合併為一份、IPv6 探測目標加方括號、`lan_ip` 拒絕廣播與群播位址、`bump_version.py` 先驗證再寫入、安裝程式上傳改 `.part`。
- **前端**：就地更新（選取不被清掉）、圖表兩項、喚醒與備份按鈕、趨勢圖、日期年份、伺服器狀態燈、以伺服器時間計算「N 秒前」。已在瀏覽器實跑驗證。
- **Windows**：Agent 首次心跳、安裝程式的網址正規化／`http://` 警告／重試會重啟 Agent／間隔限制／視窗內看記錄檔／工作優先序、字型鎖版本與授權文字。安裝程式部分只有 `dotnet build` 通過，**沒有執行過**。
- **測試**：走遍所有路由的驗證與 CSRF 測試、90 秒邊界、真正並行的喚醒、flush 失敗的完整復原、背景迴圈遇例外後繼續、去掉依賴真實時間與搶埠的寫法。沒有發現新的程式錯誤。

查證後不需要改的：安裝程式下載的伺服器端本來就只認完整檔名、版本以數字排序。

### 需要決定的項目（2026-11-16 定案）

| 項目 | 決定 | 狀態 |
|---|---|---|
| 設備名稱正規化 | 不分大小寫視為同名，拒絕看不見的字元；既有資料不動 | 已做 |
| 原因改變時寫歷程 | 寫一筆，`from_status` 與 `to_status` 相同 | 已做 |
| 操作紀錄分頁 | 「載入更多」 | 已做 |
| `before-restore-*` 清理 | 只留最近 2 份 | 已做 |
| `PUT` 省略欄位 | 強制全欄位，缺了回 422 | 已做 |
| 解除安裝時撤銷 Token | 新增 Agent 自我撤銷 API；選「保留設定」不撤銷 | 已做，安裝程式端**未執行過** |
| 安裝程式簽章 | 不買憑證，下載卡片顯示 SHA-256 | 已做 |
| 規劃書與實作不符 | 改規劃書（1.10），勾選項目與未實作的階段不動 | 已做 |
| 前端測試 | 純邏輯抽到 `pure.js`，用 Node 內建測試（51 個），CI 多一步 | 已做 |
| power_bot 其餘問題 | 等 Phase 3 重寫；先加 `requirements.txt` 鎖 `discord.py` | 只做鎖版本 |
| systemd 沙箱 | **等 Phase 3 再做**：屆時 DeviceHub 會能關機與遠端桌面，權限值得收緊。做法是只加不必搬資料的設定（`UMask=0077`、`NoNewPrivileges`、`ProtectSystem=strict` 加 `ReadWritePaths`、`ProtectHome`、`PrivateTmp`），在 Pi 上套用後驗證 | 未做 |
| power_bot 寫死的 MAC／IP／Discord ID | 自用不處理。這些不是機密（Bot Token 與私鑰不在 git 歷史裡）。**若要公開 repo**：開一個只含當下程式碼的新 repo，舊的留作存檔，不必改寫歷史 | 不做 |
| 每日備份整檔寫 SD 卡 | 維持現狀，資料庫超過約 50 MB 再考慮直接寫 NAS | 不做 |
| 服務重啟上限 `StartLimit*` | 不加：無人值守的 Pi 自己恢復比較重要 | 不做 |
| 應用層檢查 Host | 不加：只綁 loopback，效益小而多一個會設錯的設定 | 不做 |

名稱規則的邊角：用 ZWJ 組合的表情符號會被拒絕；全形與半形字母不視為相同；名稱已含看不見字元的既有設備要先改名才能儲存其他修改。

測試數 612 → 682，另有 51 個 JS 測試。

仍未處理：「需要在實機確認的項目」全部；安裝程式三輪改動都只建置過、沒有執行過。

### 部署前要做的事

1. **Pi 第一次升級**：先在設定頁按「立即備份」並確認成功，再跑 `scripts/update-devicehub.sh`（第一次執行的是舊版腳本，可能誤報失敗，自己再查一次 `/health`）。啟動時會先寫 `devicehub.db.before-upgrade-0010` 再套用 0011。0011 依資料表的 `CREATE TABLE` 文字改寫，遇到非預期的寫法會整個復原、服務起不來但資料不動；保險起見可先把最新的備份檔複製一份，在別處對它跑 `devicehub-admin migrate` 試一次。
2. **systemd unit 有改**：重新複製 `deploy/systemd/devicehub-api.service` 並 `sudo systemctl daemon-reload`。跑幾天後看實際記憶體用量，確認 `MemoryMax=512M` 夠用。
3. **安裝程式**：發給其他電腦前，在一台 Windows 上實測——全新安裝後 `icacls C:\ProgramData\DeviceHub` 只有 SYSTEM 與 Administrators；從目前版本更新；伺服器關著時更新（應沿用舊 Token）；「保留設定」解除安裝後重裝；由一般使用者帳號先建好資料夾時應被拒絕。
4. **power_bot**：Pi（`bot.py` 加新的 `powerlogic.py`）與桌機（`powerctl.ps1`）一起更新。
5. 整套測試仍只在 Windows 跑過；目錄 `fsync`、`flock` 只在 Linux 生效，在 Pi 上跑一次 `uv run pytest`，並實際做一次還原演練。

### 已知的取捨

- 換另一個管理員帳號來更新 Agent 時，安裝程式可能判定資料夾不安全而拒絕，要刪掉資料夾重貼 Token。
- 時鐘小幅回撥時，彙整會多記一筆 error 並重建最近一格，資料不受影響。
- Agent 在伺服器回應格式長期不符時每 40 秒重試並各記一行 warning。
- 已完成（`23dd61e`）：`takes_agent` 與 `_token_refusal` 原本是同一條規則的兩份，現在合併成 `core/auth.py` 的 `agent_refusal`，發行、驗證、監控共用。

---

## 第一優先：會靜默遺失資料，或壞了不會自己好

### P1-1　`restore` 換回 `before-restore` 檔時遺失 `-wal` 內的資料 ✔
- 位置：`server/app/cli.py:252`（完整性檢查會連同旁邊的 `-wal` 一起讀）、`cli.py:261`（`shutil.copyfile` 只複製主檔）、`docs/deployment.md:318`（文件教這樣做）、`:315`（接著教刪掉 `before-restore-*`）。
- 情境：伺服器非正常結束（斷電、被 SIGKILL）留下未 checkpoint 的 WAL → 還原備份 → 發現還原錯了，照文件對 `before-restore` 檔再跑一次 `restore` → 印出 integrity ok，但 WAL 裡的交易全部沒跟過去。
- 已重現：499 列還原後剩 1 列。
- 修法：`restore` 改用 SQLite backup API 產生 `.restoring`，再對這個檔做 `integrity_check`；換上去前 `fsync`。

### P1-2　一筆超出範圍的心跳讓所有設備的 flush 永久失敗 ✔
- 位置：`shared/src/devicehub_shared/protocol.py:31-32`（`ram_*_bytes` 只有下限）、`server/app/core/state.py:82-96`、`:343-359`（失敗後整批放回，下次必然再失敗）。
- 情境：任一持有有效 Token 的 Agent 送 `ram_used_bytes = 2**70` → 寫入 SQLite 時 `OverflowError` → 整筆交易回滾 → 之後每次 flush 都失敗，包含關機前最後一次。所有設備的指標、狀態歷程都不再落盤，重啟時全部遺失；即時畫面看起來正常。
- 兩位審查者（並行、安全性）獨立發現，都已重現。
- 修法：protocol 的位元組與速率欄位加上限、`allow_inf_nan=False`；flush 以設備為單位用 `begin_nested()`，單一設備失敗就丟棄它的 window 並記 log；window 樣本數與 transitions 設上限。

### P1-3　Agent 遇到 `ReportError` 以外的例外就結束，死因不進 log ✔
- 位置：`agents/windows/devicehub_agent/main.py:38-40`、`reporter.py:52`（`response.json()` 與 `model_validate` 沒包）、`main.py:90`。
- 情境：伺服器回 200 但不是 JSON，或伺服器升級後回應 schema 變了 → Agent 程序結束，traceback 只到 SYSTEM 看不到的 stderr → 看門狗每 5 分鐘重啟、15 秒後又死。永遠不回報，`agent.log` 沒有原因。
- 兩位審查者（Windows、測試）獨立發現，已重現。
- 修法：`send()` 把解析錯誤轉成非致命 `ReportError`；`run()` 迴圈加 `except Exception: log.exception(...)`；`main()` 外層也包。

### P1-4　刪除設備後記憶體狀態被復活，id 又被重用 ✔
- 位置：`server/app/core/state.py:182`、`:213`（`setdefault`）、`server/app/core/monitor.py:65-77`、`server/app/api/settings.py:239-242`、`server/app/models/device.py`（主鍵無 AUTOINCREMENT）。
- 情境：monitor 正在探測（離線設備會等 3 秒，約 20% 時間落在此窗口）時刪除設備 → `apply_checks` 把它建回記憶體 → 下一台新增的設備拿到同一個 id，直接顯示舊設備的狀態。心跳版的競態還會把舊 hostname 寫進新設備的資料列、多寫一筆舊設備的指標。
- 兩位審查者（API、並行）獨立發現，都已重現。
- 修法：`devices`（以及 `api_tokens`、`tasks`）改 `sqlite_autoincrement=True`；flush 發現設備不存在時順手從 store 移除。

### P1-5　Migration 失敗會留下半套 schema，升級前沒有備份
- 位置：`server/alembic/env.py:32-41`、`server/app/database.py:33-39`、`scripts/update-devicehub.sh:6-10`、`server/app/cli.py:323`。
- 情境：多步驟的 migration 中途失敗（斷電、磁碟滿）→ 已執行的 DDL 已提交但版本號沒動 → 重跑得到 `duplicate column name` → `Restart=always` 每 5 秒重試，永遠起不來。手上最新的備份最多是 24 小時前。已重現。
- 相關：`devicehub-admin` 每個指令（`restore` 除外）都會自動 migrate 且不拿資料庫鎖 ✔；`git pull` 後、重啟前跑 `devicehub-admin list` 就會在舊版伺服器底下升級 schema。
- 相關：更新腳本 `sleep 2` 後就檢查 `/health`，可能誤報成功或失敗。
- 修法：版本不等於 head 時先做一份升級前快照再升級；`env.py` 改成交易式 DDL；CLI 不自動升級；更新腳本改成輪詢 `/health` 約 30 秒。

### P1-6　時鐘曾超前時，rollup 停擺而清理繼續刪未彙整的原始資料 ✔
- 位置：`server/app/core/rollup.py:99-108`（水位＝表內最新一筆）、`:171-179`。
- 情境：系統時間短暫超前並產生未來時間的 5 分鐘彙整 → 校正後 `start >= end`，`rollup_5m` 永遠回 0 → `raw_cutoff = min(now-7d, 未來)`，原始資料照刪。沒有任何錯誤或 log。已重現。
- 發生機率低（Pi 開機時鐘通常是落後），但違反檔頭「未彙整的資料不會被刪」的保證。
- 修法：水位超過現在時記 error 並停止刪除原始與 5 分鐘資料；systemd unit 加 `After=time-sync.target`、`Wants=time-sync.target`（P2-2 也需要）。

### P1-7　power_bot：取消關機可能回報假成功；「優雅關機」可能不成立
- 取消按鈕：`power_bot/bot.py:419-427`、`powerctl.ps1:150-157`。按鈕在最後一兩秒按下時，`shutdown /a` 回報沒有待處理的關機，但 powerctl 仍 exit 0，bot 顯示「已取消關機」，機器照樣關機。`/abort` 指令有檢查，按鈕路徑沒有。
- `/t 20` 隱含 `/f`：`powerctl.ps1:123`。Microsoft 文件寫明 `/t` 大於 0 時隱含 `/f`。若成立，`/shutdown` 會在 20 秒後強制結束所有程式，「被程式擋下 → 強制關機按鈕」那段流程幾乎不會出現。**審查者未能實測，需在桌機驗證**（開一個未存檔的記事本再送 `shutdown`）。
- 修法：倒數改由 Pi 端做，取消窗口結束才送 `shutdown /s /t 0`；按鈕路徑檢查 `nothing pending`。Phase 3 整合時一併重寫。
- **2026-11-30 實測確認：桌機上開著記事本、打了字沒存檔，從 Dashboard 按「關機」，倒數結束後記事本被直接關掉，沒有任何「被程式擋住」的情況。Microsoft 文件也寫明 `/t` 大於 0 時隱含 `/f`（https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/shutdown）。** 影響：伺服器端的「被擋住 → 等使用者確認 → 強制關機」流程（0.7.0）寫對了、用假設備驗證過，但在桌機現在的腳本下**永遠不會觸發**；Web 與 Discord 的「關機」都會在倒數後強制結束程式，未存檔的資料會遺失。`/t 0` 是否真的不隱含 `/f`（程式可以擋住關機）**尚未實測**，修法與選項見規劃書 14.3 的待辦。在修好之前，有未存檔資料時不要按關機。
- **2026-12-01：手動執行 `shutdown /s /t 0` 會被記事本擋住，所以試作讓腳本自己倒數 20 秒再送 `/t 0`（規劃書 14.3 的選項 A）。桌機實測：倒數與倒數中取消正常，但由腳本送出的 `/t 0` 仍把未存檔的記事本直接關掉。** 原因沒有查（手動與腳本的差別是執行環境，腳本的倒數程序由 sshd 啟動、再由 WMI 另開，可能在 session 0）。試作版本還有一個競爭錯誤：取消後 3 秒再關機，舊倒數程序（00:50:42 的，在 00:51:02 醒來）把新一次倒數（00:50:54）的標記刪掉，第二次在第 8 秒就關了。**決定接受「倒數結束就是直接關機」並退回原本的 `/t 20`：個人使用，Discord 機器人一直是這個行為，倒數前按取消是唯一的保護；兩種做法結果相同，原本的更簡單。** 試作版本留在 git 歷史（`5c402b6`）。

---

## 第二優先：功能錯誤與誤導

### 伺服器
| 編號 | 問題 | 位置 | 修法 |
|---|---|---|---|
| P2-1 | 喚醒任務的 `_finish` 寫入失敗（例如資料庫被鎖超過 5 秒）時，任務永遠停在 running；該設備無法再喚醒也無法刪除，只有重啟能解。已重現 ✔ | `core/wake.py:192`、`:144-154`；`api/settings.py:225-233` | `_finish` 有限次重試；`_create` 遇到已過 `deadline_at` 且不在追蹤中的任務先收尾 |
| P2-2 | 伺服器停機超過 90 秒後重啟，每台 Agent 設備多一組假的「離線→上線」紀錄；開機時鐘跳動同理。已重現 | `core/state.py:126-152`；`core/monitor.py:84-90` | 啟動後給一個 `agent_timeout_s` 的寬限期 |
| P2-3 | 停用的設備狀態凍結在停用當下，詳情頁永遠顯示「在線」；重新啟用時又多一組假轉換。已重現 | `core/monitor.py:57-59`；`api/devices.py:115-147` | 停用時把狀態轉為 unknown 並寫一筆 transition |
| P2-4 | 設備改成「DeviceHub 伺服器」或 NAS 後，舊 Token 仍有效，兩個來源的數值混進同一台設備的歷史。已重現 | `api/settings.py:101-107`、`:175-201`；`core/auth.py:84-89` | `require_agent` 拒絕這類設備，或改設定時要求先撤銷 |
| P2-5 | CLI 完全繞過 API 的驗證：名稱不去空白、IP 不驗證、家中設備可沒有 `lan_ip`、可對 NAS 發 Token。名稱前後有空白的設備從儀表板刪不掉。已重現 | `cli.py:59-99`、`:129-142` | CLI 組出 `DeviceSettingsIn` 再套用 |
| P2-6 | 沒設探測埠的設備關機後約 100 秒內按喚醒，回報「已經在線」且不送封包 ✔ | `core/wake.py:205-211`、`:232-234` | 用 `last_seen_at` 的年齡判斷，或無探測埠時一律送封包 |
| P2-7 | 時鐘落後或換時區時，剛寫好的備份被自己的 prune 刪掉，紀錄仍是成功。已重現 | `core/backup.py:126-131`、`:273-283` | `prune()` 不可刪剛寫的檔 |
| P2-8 | NAS 掛載卡死時備份執行緒不返回：之後所有備份停擺；停服務時 20 秒後被 SIGKILL，跳過最後一次 flush（也是 P1-1 的前提） | `core/backup.py:191-199`；`main.py:120-125`；`devicehub-api.service:14` | 先 flush 再等備份；複製加逾時；本機快照完成就先寫紀錄 |
| P2-9 | uvicorn access log 沒關，每次心跳與輪詢都寫 journald，和降低 microSD 寫入的目標衝突 | `main.py:155-161` | `access_log=False`；文件補 journald 上限 |
| P2-10 | `restore` 兩次改名之間被中斷，下次啟動無聲建出空資料庫 | `cli.py:269-274` | 啟動時發現 `<db>.restoring` 就拒絕並說明如何收尾 |

### 安全性
| 編號 | 問題 | 位置 | 修法 |
|---|---|---|---|
| P2-11 | 新版 WPF 安裝程式不鎖 `C:\ProgramData\DeviceHub`（舊 PowerShell 安裝有鎖）。其他非管理員帳號若搶先建立該目錄，可讀到 Token 或改掉伺服器位址。只有自己帳號的電腦不受影響 | `deploy/windows/setup/Core.cs:209-233`；`installer/engine.iss:61` | 寫入前設受保護的 DACL 與擁有者；目錄已存在且擁有者不對就拒絕 |
| P2-12 | 請求 body 在驗證前整個讀進記憶體，無大小上限；tailnet 上任何節點可讓 Pi 記憶體吃緊。已實測 30 MB 未驗證 body 被完整接收 | `api/agent.py:19-24`；`main.py:155-161` | ASGI middleware 限制約 64 KB；systemd 加 `MemoryMax=` |
| P2-13 | `/docs`、`/redoc`、`/openapi.json` 不需驗證。已重現 ✔ | `main.py:134` | `docs_url=None, redoc_url=None, openapi_url=None` |
| P2-14 | 沒有任何安全標頭，Dashboard 可被嵌入 iframe 誘騙點擊「喚醒」；Phase 3 加入關機後影響變大 | `main.py:130-146` | 加 CSP（含 `frame-ancestors 'none'`）、`X-Frame-Options`、`nosniff`、`Referrer-Policy` |
| P2-15 | Pi 上誤設 `DEV_USER` 時現有檢查擋不住（正式環境本來就綁 loopback）；`DEVICEHUB_HOST` 設成非 loopback 而沒設 `DEV_USER` 時也不拒絕 ✔ | `config.py:130-137`；`core/auth.py:101-103` | dev 分支遇到 `X-Forwarded-*` 或 `Tailscale-*` header 就拒絕；非 loopback 一律拒絕啟動 |

### Windows Agent 與安裝程式
| 編號 | 問題 | 位置 | 修法 |
|---|---|---|---|
| P2-16 | 退避上限 300 秒遠大於伺服器的 90 秒逾時：Pi 重啟約 100 秒後，所有設備多沉默約 2 分鐘並被記成離線；筆電重新連網最多 5 分鐘才回報 ✔ | `agents/windows/devicehub_agent/config.py:38` | 網路類錯誤上限 30–45 秒，300 秒只留給 401/403/400 |
| P2-17 | `install-agent.cmd` 自動提權永遠不觸發（`>/dev/null` 應為 `>nul`）；`%~f0` 沒加引號。已重現 ✔ | `deploy/windows/install-agent.cmd:6-8` | 改 `>nul`，`-FilePath '%~f0'` |
| P2-18 | 更新時伺服器暫時連不到，安裝程式要求「貼新 Token」而不帶入仍有效的舊 Token | `setup/MainWindow.xaml.cs:486-497`、`:525` | 帶入舊 Token，提供「重試」 |
| P2-19 | 選「保留設定」解除安裝後重裝，保留的設定完全不會用到，和畫面說明相反 | `setup/MainWindow.xaml.cs:480` | 有保留的 Url 與 Token 就走驗證流程 |

### 前端
| 編號 | 問題 | 位置 | 修法 |
|---|---|---|---|
| P2-20 | 設備清單頁對已離線的設備仍顯示關機前的 CPU／RAM；總覽與詳情頁顯示「—」 | `static/js/devices.js:23-27` | 比照 overview 用 `agent_status === "ok"` 過濾 |
| P2-21 | 探測埠輸入全形「２２」或誤打字母，被悄悄存成未設定，可達性檢查因此關掉 | `static/js/settings.js:179-182` | 全形轉半形後以 `/^\d+$/` 驗證，不符就在前端報錯 |
| P2-22 | 輪詢的 `fetch` 沒有逾時；手機換網路時整頁停止更新且不顯示斷線橫幅 | `static/js/core.js:207-230` | `AbortSignal.timeout(10000)`；回到前景時立即 poll |

### 文件
| 編號 | 問題 | 位置 |
|---|---|---|
| P2-23 | `set-device --address` 已不存在，照抄會失敗 ✔ | `docs/deployment.md:132` |
| P2-24 | `add-device` 範例缺 `--location`，照抄會失敗 ✔ | `docs/deployment.md:120` |
| P2-25 | microSD 重建流程：寫「先不要啟動服務」但第 5 節是 `enable --now`；沒列 Tailscale 登入、`tailscale serve`、Deploy Key、NAS 掛載、power_bot | `docs/deployment.md:320`、`:89` |
| P2-26 | README 的 `-Upload kevin-pi` 缺使用者名稱，ssh 會用 Windows 帳號名登入失敗 | `README.md:176` |
| P2-27 | README 說 Phase 1 已完成，但規劃書 Phase 1 仍有 6 項未勾（`device_config`、Tailscale 節點狀態、實機喚醒、Pi 溫度與寫入量、一週寫入實測、Pi 上還原測試） | `README.md:9`；`DeviceHub_Plan.md` 第 14 節 |

---

## 第三優先：低嚴重度

### 伺服器與資料
- `tasks` 表不在清理範圍，與規劃書 4.3「任務紀錄 1 年」不符（`core/rollup.py:167-211`）。
- `net_rx_bps` 等接受無限大；`cpu_percent: NaN` 讓 422 回應變成 500（`protocol.py:35-40`）。隨 P1-2 一起修。
- 兩個並行 flush 可能讓較舊的快照後寫入（`core/state.py:279-342`）；60 秒內自行修正。
- lifespan 取得資料庫鎖後若初始化失敗，鎖與 engine 沒釋放（`main.py:83-93`）。
- `whoami` 在設備剛被刪除時回 500（`api/agent.py:48-56`）。
- `wake_device` 是 async 卻直接做同步資料庫查詢（`api/tasks.py:49`）。
- overall 不變但 reason 改變時不寫歷程，歷程顯示的原因可能過時。
- 有探測埠且剛註冊的 Agent 設備，第一次心跳前顯示「部分異常」而非「未知」（`core/status.py:56-58`；讀碼推得，未實跑）。
- 伺服器自我監控的網路速率把 loopback 與 tailscale0 一起加總（`shared/.../collector.py:82`）。
- `restore` 換上的新檔沒有 `fsync`；`before-restore-*` 沒有自動清理；NAS 複本只比對大小；複本 `.tmp` 失敗後不被清掉；`DEVICEHUB_DB_PATH` 經符號連結時伺服器與 `restore` 鎖的是不同檔案。
- 改 `DEVICEHUB_TIMEZONE` 後新舊日桶重疊最多 24 小時（文件註明不要事後改即可）。
- 每日備份等於每天對 SD 卡整檔重寫一次；兩年後約 100 MB，寫入量會大於批次 flush 省下的。可考慮直接寫到 NAS。

### API 與 CLI
- `revoke-token ""` 會撤銷唯一一個有效的 Token；`list` 印出的前綴帶 `...`，照抄貼回會找不到（`cli.py:145-155`）。
- 設備名稱不正規化：`Desktop` 與 `desktop`、含零寬空白或換行的名稱都能並存。
- `PUT` 是整筆取代，省略的欄位被重設為預設值（JS 每次送完整欄位所以目前沒事）。
- IPv6 `lan_ip` 顯示成 `fe80::1:22`；廣播位址可當 `lan_ip`。
- 安裝程式上傳到一半就被當成最新版提供下載（`api/downloads.py:32-45`；`build-agent-installer.ps1:89`）；先傳 `.part` 再改名。
- 刪除設備會連帶刪掉它的任務紀錄，稽核紀錄不記喚醒，之後查不到誰喚醒過它。

### Windows Agent 與安裝程式
- 「再試一次」不會重設 Agent 的退避；沿用的 Interval 不驗證，但等待第一次回報固定 30 秒。
- 工作 XML 的 `StartBoundary` 依目前文化格式化（`Core.cs:334`）；泰國佛曆下看門狗到 2569 年才觸發。改用 `InvariantCulture`。
- 只用 Inno 解除安裝程式（winget 等）會留下排程工作與含 Token 的 `agent.env`（`engine.iss` 沒有 `[UninstallRun]`）。
- 升級時停止 Agent 與複製檔案之間，舊 Agent 可能被看門狗重啟並鎖住檔案；Stop 前先停用工作。
- 排程工作優先序是預設的 7（低於一般）。
- 422 的原因不寫進 Agent log（`reporter.py:48-51`）。
- 伺服器網址只去尾端斜線，貼上 `https://host/settings` 會被說成不是 DeviceHub 伺服器。
- 同時開兩個解除安裝視窗，第二個可能變成看不見的殘留程序（推測）。
- Agent 啟動後要等滿一個 interval 才送第一次心跳。
- 解除安裝不撤銷伺服器端 Token；已提權的安裝程式直接開 `notepad.exe`；WPF 版接受 `http://` 且無警告。
- 提權後仍在使用者可寫的 `%TEMP%` 落地並執行 engine、工作 XML（同帳號 UAC 不算安全邊界，屬縱深防禦）。
- 安裝程式未簽章、頁面不顯示雜湊；`make_fonts.py:25` 從 GitHub `main` 下載字型，無版本鎖定與雜湊；安裝程式內嵌 OFL 字型但沒附授權文字。

### 前端
- 每 5 秒重繪清掉文字選取，手機上幾乎無法複製 IP／MAC（`device.js:654-657`）。
- 圖表 tooltip 在觸控裝置上幾乎不能用（推測，未實機）。
- 1h 範圍最新一點可能畫在圖外被裁掉（`chart.js:142`）。
- 「發行 Token」可連點，第一個 Token 有效但沒人知道內容。
- 喚醒錯誤訊息一直留著；輪詢會在 POST 進行中重新啟用按鈕（伺服器會回同一筆任務，無害）。
- 備份按鈕可能永遠卡在「備份中…」（設定頁不輪詢）。
- 錯誤橫幅把 404、401、403 都說成「無法連線到伺服器」。
- 總覽趨勢圖選的設備被移除後最多 60 秒仍畫舊設備。
- 全無資料時 Y 軸標籤重複（「1 B/s / 1 B/s / 0 B/s」）。已重現。
- 寫入總量把部分覆蓋的 bucket 算成整段（文字有寫「約」）。
- 日期不含年份，而操作紀錄保留 2 年；操作紀錄只取最新 100 筆、無分頁。
- Token 發行控制列在 375px 寬可能撐出水平捲動（推測）。
- 「N 秒前」混用瀏覽器與伺服器時鐘；設定頁側欄的伺服器狀態燈是寫死的。

### 安全性（縱深防禦）
- Pi 本機任何程序可自帶 `Tailscale-User-Login` 連 `127.0.0.1:8000`；文件應記下這個信任邊界。
- systemd unit 以主要登入帳號 `kevin` 執行，幾乎沒有沙箱；活的 `devicehub.db` 以預設 umask 建立。建議專用帳號、`ProtectSystem=strict`、`UMask=0077` 等。
- 應用層不檢查 Host（今天被 `tailscale serve` 的 TLS 擋住）；可加 `TrustedHostMiddleware`。
- `power_bot/bot.py:27-33` 與 `scripts/pi_check.sh:11-12` 寫死 Discord Guild／Owner ID、桌機 MAC、LAN IP；repo 目前是 private，公開前要清掉。

### power_bot（其餘）
- repo 裡的 `powerctl.ps1` 是無 BOM 的 UTF-8 加 LF，在 Windows PowerShell 5.1（zh-TW）下解析失敗：中文註解會吞掉下一行程式碼。審查者以 Parser 實測 2 個錯誤；換成 CRLF 後 0 錯誤。規劃書寫的「不需修改」不成立。
- 單次探測失敗就判定離線，會誤報並提早收掉取消按鈕（`bot.py:199-204`）。
- SSH 逾時不終止子行程；動作可能已生效卻回報失敗（`bot.py:129-136`）。
- `C:\powerctl` 可能繼承「Authenticated Users 可修改」（推測，需在桌機 `icacls C:\powerctl` 確認）。
- Bot 與後端同一個 OS 帳號，規劃書「Bot 不再持有金鑰」做不到。
- `abort` 把所有非 0 結束碼都當成沒有待處理的關機；`rundll32 SetSuspendState` 的參數實際上不被解析；單一記憶體槽位、重啟後按鈕失效；`discord.py` 沒有鎖版本。
- 規劃書 2.4 的三項「已知待修正」都還在：IP 不一致（`.106` 與 `.105`）、`SLEEP_CMD` 名稱、MAC／IP／Guild／Owner 寫死。

### 文件與發版
- `.env.example` 缺 `DEVICEHUB_DOWNLOADS_DIR`；`agents/windows/.env.example` 缺 `DISK_INTERVAL_S`、`MAX_BACKOFF_S`、`REQUEST_TIMEOUT_S`。
- 規劃書 10.1 的 Agent 部署描述已過時（現為 PyInstaller 加安裝程式）；8.3 的輪詢間隔、Bootstrap、Chart.js、APScheduler 與實作不符；標頭版本 1.4 但紀錄已到 1.9；9.1 缺 `network_location`；9.5 的「每次回報一列」與實作不符。
- `core/auth.py:114` 引用 plan 11.2，但該節沒有 CSRF 的描述（抽查約 45 個引用，只有這一個有問題）。
- `v0.4.1` tag 比 Release commit 晚兩個 commit，其中兩個使用者可見的變更沒進 CHANGELOG。
- `bump_version.py` 先寫 `VERSION` 再驗證其他檔案，失敗時留下半更新狀態。
- `.env` 打錯時服務每 5 秒重啟一次且永不停止（沒有 `StartLimit*`），疑難排解沒有這一條。

---

## 測試

- **會間歇失敗**：`server/tests/test_rollup.py:193-206`。現在時間落在 Taipei 每 6 小時邊界前 5 分鐘內必敗（約 1.4%），和 `3f47367` 修掉的是同一類。
- **負載下脆弱**：`test_wake.py:51-58` 的 `wol_timeout_s=0.3` 是真實時間；`test_backup.py` 與 `test_status.py` 用「先 bind 再釋放」取得空閒埠。
- **證明得比看起來少**：
  - `test_cli.py:11-22` 把 `astimezone` 換成假的，沒驗證真實時區轉換。
  - `test_metrics.py:85-100` 只驗證樣本數，沒驗證 transitions、dirty、Token 時間的復原；`merge_older` 完全沒跑到。
  - `test_wake.py:179-203` 的「同時兩次喚醒」其實是依序送出。
  - `test_status.py:80-110` 沒測 90 秒邊界，`<=` 改成 `<` 也會過。
- **覆蓋缺口（高風險）**：
  - flush 失敗的完整復原，以及 flush 時設備已被刪除。
  - `_flush_loop` 本體與背景迴圈遇到例外後是否繼續（測試把所有間隔設成 3600，迴圈只跑第一輪）。
  - Agent 的 `run()` 迴圈與 reporter 的 400／500／非 JSON。
  - `PUT /api/settings/devices/{id}` 沒有 CSRF 反例；多數變更端點沒有「非允許使用者」反例。建議一個參數化測試走遍 `app.routes`。
  - `dblock` 的 `fcntl` 分支從未被執行：整套測試只在 Windows 跑過，Pi 上的實際鎖行為沒有驗證。
- **完全沒有測試**：前端 JS、`deploy/windows`（C#、PowerShell）、`power_bot`。
- 行覆蓋率（審查者自製量測，無分支覆蓋）：伺服器各模組 88–100%，Agent `main.py` 68%、`reporter.py` 82%。

---

## 需要在實機確認的項目

| 項目 | 在哪裡驗證 |
|---|---|
| `shutdown /s /t 20` 是否強制結束有未存檔內容的程式（P1-7） | 桌機。**已確認：會強制結束**（2026-11-30）。手動 `/t 0` 可被擋住，但由腳本送出的 `/t 0` 實測也直接關閉（2026-12-01）；**決定接受，維持 `/t 20`，不再追查** |
| `C:\powerctl` 的實際 ACL | 桌機：`icacls C:\powerctl`。確認與收緊的步驟已寫在 `docs/deployment.md` 第 9 節「桌機端的檔案權限」，**尚未在桌機確認** |
| repo 的 `power_bot/` 與 Pi 上 `/home/kevin/power` 實際執行的版本是否一致 | Pi |
| 服務是否可能先於 NTP 校時啟動 | Pi 開機順序 |
| tagged 節點經 `tailscale serve` 是否不帶身分 header（影響 P2-15） | tailnet |
| 圖表 tooltip 與窄螢幕版面 | 手機 |
| 整套測試在 Linux 上的結果（尤其 `dblock`、`restore`） | Pi 或 Linux |

---

## 檢查過、確認沒問題的部分

- **驗證與授權**：所有變更路由都有 `require_user` 加 `require_dashboard_write`；沒有會改狀態的 GET，沒有 CORS；Agent 身分只取自 Token，無法寫到別台設備；Token 每次請求都查資料庫，撤銷、過期、停用、刪除立即生效；Token 不出現在 URL、log、稽核或命令列。
- **注入**：前端沒有 `innerHTML`／`eval`，Agent 可控字串全部以文字節點輸出；Jinja 唯一的 `|safe` 是常數 SVG；SQL 全部參數化；伺服器端沒有 `subprocess`；備份、還原、下載的路徑都不取自 HTTP 輸入。
- **StateStore**：所有讀寫都在鎖內，鎖內沒有 I/O；flush 失敗的放回順序正確；背景迴圈都在 `while` 內攔截例外，單次例外不會讓迴圈永久結束。
- **狀態判斷**：狀態矩陣與連續失敗去抖動逐一對過，正常時序下沒有會來回閃爍的組合。
- **喚醒**：「每台設備一個進行中任務」由 `_create_lock` 保證；magic packet 格式、MAC 與廣播位址驗證正確。
- **備份**：用 SQLite backup API 取得一致快照，通過完整性檢查才改名；NAS 未掛載時不會寫到 SD；補做邏輯正確。
- **彙整**：rollup 列本身就是水位，寫入與水位同一交易，crash 或重跑不會重複或漏；加權平均、min/max、NULL 的處理正確。
- **schema**：0001–0010 跑完後與 model 逐欄比對，只有 server default 與 Float/Double 的外觀差異；每條應用程式連線都開 `foreign_keys=ON`；刪設備的 cascade 完整。
- **Windows Agent**：速率首樣本與計數器倒退的處理、磁碟列舉的例外處理、工作排程的電池／閒置／執行時間設定（不會 72 小時被殺）、安裝程式按鈕重入保護，都正確。
- **power_bot 授權**：5 個指令與兩種按鈕都驗 `OWNER_ID`；沒有使用者輸入進入 SSH 或 PowerShell 指令列。
- **git 歷史**：57 個 commit 沒有 Token、私鑰或 `.env`。
- **版本一致**：`VERSION`、四個 `pyproject.toml`、兩個 `__version__`、`uv.lock` 都是 0.5.2；`.sh` 為 LF、`.ps1`／`.cmd` 為 CRLF（`power_bot/powerctl.ps1` 的工作目錄複本例外）。
