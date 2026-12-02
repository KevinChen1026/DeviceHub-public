# 更新紀錄

整個專案共用一個版本號（`VERSION`），伺服器、Agent 與安裝程式一起跳號。發版步驟見 README 的「發版」。

## 未發版

MVP 後程式碼審查（`docs/code-review-2026-11.md`）的第一、二優先修復。升級步驟與注意事項見該文件的「修復狀態」。

**預計以 0.6.0 發版。** 下面「0.7.0：睡眠、關機與控制通道檢查」一段的程式也包含在 0.6.0 裡，但**不啟用**：Pi 不設 `DEVICEHUB_SSH_KEY_PATH`（沒有金鑰時電源操作一律被拒絕），設備的電源控制維持「無」。0.7.0 在桌機實機驗收後才啟用（規劃書第 14 節開頭的分界說明）。API 的變更不受「不啟用」影響，0.6.0 起就生效，例如 `PUT /api/settings/devices/{id}` 多了必填的 `power_control` 與 `ssh_user`。

### 2026-12 程式碼審查的修復（`docs/code-review-2026-12.md`）

以下都只有單元與整合測試，**還沒有在 Pi 或 Windows 實機上執行過**。

伺服器：

- 停止服務有時間上限：進行中的請求最多等 3 秒、背景執行緒最多等 5 秒，確保在 systemd 的 20 秒強制結束前寫回記憶體中的狀態並釋放資料庫鎖（P2-10）。
- migration 一直失敗時，升級前快照不再每次重啟都整檔重寫；剛寫好的快照不會被清掉；資料庫路徑是符號連結時，快照放在真正的檔案旁邊（P2-11、P3-23）。
- 系統時鐘在執行中大幅往前跳時，保留期清理改用實際經過的時間，不會刪掉每日彙整、狀態歷程、操作紀錄與任務，並在 log 記錄錯誤（P3-22）。
- 備份紀錄寫不進資料庫時，不再每分鐘重做一次備份、擠掉舊的每日備份（P3-24）。
- `restore` 拒絕比目前程式新的版本做出來的備份；同一秒還原兩次時，第二份 `before-restore` 加上 `-2` 而不是覆寫；資料庫損壞時保留的複本權限為 600，並清掉暫存檔的 `-journal`／`-wal`／`-shm`（P3-25）。
- `devicehub-admin`：`revoke-token` 可以直接貼完整 Token（以雜湊比對），任何訊息都不印出 Token；`set-device`、`issue-token` 的設備名稱不分大小寫；`set-device` 的操作紀錄記下實際改了哪些欄位，沒有改變時不記（P3-35）。測試不再讀取開發機上真的 `.env`。
- 刪除設備會先取得任務鎖：與喚醒、睡眠、關機同時發生時不再回 500，也不會在刪除後仍送出喚醒或 SSH（有進行中的任務回 409）（P3-5）。
- 位址驗證：IPv6 zone ID 只接受英數字、`_`、`.`、`-`（最長 15 字元）；`lan_ip`、MAC、廣播位址有長度上限；`::ffff:255.255.255.255` 這類 IPv4 對映位址也會被當成廣播、群播或未指定位址拒絕；WOL 廣播位址不接受 `0.0.0.0` 與群播位址；SSH 使用者、主機名稱與 MAC 的格式檢查改用 `\Z` 並限定 ASCII（P3-6）。
- 超出 64 位元範圍或小於 1 的 id 回 422，不再回 500 或 404；含單獨 surrogate 字元或巢狀數千層的請求內容，422 回應不再變成 500（P3-31～P3-33）。
- 設備名稱比較時忽略看不見的組合字元，外觀相同的名稱不能並存；名稱不能以組合字元開頭；表情符號用的 U+FE0F 仍可使用（P3-34）。

Windows 安裝程式：

- 檢查 `C:\ProgramData\DeviceHub` 時不跟隨連結，指向不存在位置的 junction 也會被拒絕；資料夾或 `logs` 允許一般帳號寫入，或 `agent.env` 允許一般帳號讀取時，同樣拒絕使用（P2-19）。
- 更新與解除安裝時先停用排程工作再停止 Agent，看門狗不會在複製檔案時重新啟動 Agent 而鎖住檔案；更新失敗時重新啟用（P3-41）。
- 直接執行 `unins000.exe` 或靜默解除安裝時，也會刪除排程工作並停止 Agent；`agent.env` 與記錄檔比照「保留設定」保留，不撤銷 Token（P3-42）。
- 只有伺服器回 401 `invalid agent token` 才當成 Token 失效；設備停用（403）時保留原本的 Token 並說明原因（P3-43）。
- `schtasks.exe`、`explorer.exe` 以完整路徑啟動，原生 DLL 只從 System32 載入；`agent.env` 改為一次原子取代（P3-44、P3-45）。
- 引擎、排程 XML 與解除安裝用的複本改放在只有系統管理員能修改的 `C:\Windows\Temp\DeviceHubSetup-<隨機>`；重複開啟解除安裝不再留下看不見的程序；引擎記錄改存到 `C:\ProgramData\DeviceHub\logs\setup-engine.log`（P3-46）。
- 「顯示／隱藏」Token 不再清掉已確認的結果；「再試一次」出錯時不會鎖住關閉按鈕；頁面內容過長時可以捲動（P3-47～P3-49）。
- 舊的 PowerShell 安裝腳本（`install-agent.ps1`／`.cmd`、`uninstall-agent.ps1`）標為已停用：在多帳號電腦上不安全，請改用安裝程式（P2-13）。

Dashboard（0.7.0 的電源介面，第 5 輪前端）：

- 按「關機」前的確認視窗改為如實說明：倒數 20 秒內可以取消，倒數結束後會直接關閉所有程式，未存檔的資料會遺失（P1-1）。
- 「等待確認」時改用中性的「倒數結束後設備仍在運作」，取消按鈕改稱「放棄關機」；強制關機或取消失敗時，錯誤接在警告之後顯示，不再被隱藏（P2-1 前端、P2-5）。**伺服器端「放棄即結束任務」尚未完成**，在那之前按「放棄關機」仍可能得到「沒有待處理的關機」。
- 喚醒、睡眠、關機、取消、強制關機沒有收到回應時，顯示「結果不明，正在確認」並立刻向伺服器確認；任務清單的載入有先後順序保護（P2-6、P3-9）。
- 電源按鈕共用同一條忙碌判斷；讀取請求 10 秒逾時、電源請求 30 秒逾時；控制通道檢查時間改用伺服器時鐘；任務頁依操作與階段顯示文字；設定頁關閉 SSH 電源控制後不再送出 SSH 使用者，新欄位的錯誤以中文顯示；圖表縱軸刻度不再重複（P3-11～P3-13）。
- 電源介面的判斷邏輯移入 `pure.js` 並加上測試（P3-10）。

伺服器（第 5 輪，只完成一小部分）：

- 已被結束的任務（例如重新啟動時標為中斷）不會再被執行者的結果覆寫；結果寫入失敗而放棄的任務，下一次對同一設備發出請求時立即結束，不必等到期限（P3-1 的一部分）。

其他：

- CI 的 Windows job 多一步編譯 WPF 安裝程式（只檢查能編譯，不含 Inno Setup）（P3-50）。
- `.gitignore` 改為忽略整個 `server/data/`，包含升級前快照與 `known_hosts`（P2-12）。
- 換行規則統一以 `.gitattributes` 為準：`*.ps1`、`*.cmd` 在工作目錄是 CRLF，其餘一律 LF（P3-52）。
- `docs/deployment.md`：更正 `DEVICEHUB_HOST` 不是 loopback 時的處理方式；補上 `set-device` 的電源旗標、取消關機的第五種結果、`ssh-keyscan` 位址要與設備設定一致、桌機 ACL 指令的順序（P2-14、P3-61）。

### 伺服器

- **還原**：`restore` 改用 SQLite 備份 API，`-wal` 裡的資料不再遺失；換檔只剩一次改名，中途被打斷不會留下空資料庫；`before-restore` 檔是單一完整的檔案。
- **Schema 升級**：每個 migration 在自己的交易裡執行，失敗不留半套；升級前自動另存 `devicehub.db.before-upgrade-<版本>`。`devicehub-admin` 不再自動升級，新增 `devicehub-admin migrate`。
- **Migration 0011**：`devices`、`api_tokens`、`tasks` 改用 AUTOINCREMENT，刪除後 id 不再被重用。
- 超出範圍或 NaN／無限大的心跳回 422；一台設備寫不進去的資料不再讓所有設備的 flush 失敗。
- 刪除設備後，進行中的探測或遲到的心跳不會再把它帶回記憶體。
- 時鐘曾經超前時，未來時間的彙整不再擋住彙整，也不再讓未彙整的原始資料被清掉。
- 喚醒任務的結果寫入失敗時會重試，過期的任務會被收尾，不再永遠卡在進行中；沒有探測埠的設備按喚醒一律送出封包。
- 伺服器重啟後給 Agent 一個逾時長度的寬限期，不再多出假的「離線→上線」紀錄；停用的設備顯示為「未知（已停用監控）」。
- 設備改成 DeviceHub 伺服器或 NAS 後，舊的 Agent Token 會被拒絕。
- 備份：剛寫好的備份不會被自己的清理刪掉；NAS 複製有逾時（`DEVICEHUB_BACKUP_COPY_TIMEOUT_S`），掛載卡住不再拖住後續備份與關機。
- 安全性：請求 body 上限 64 KB（`DEVICEHUB_MAX_BODY_BYTES`）；關閉 `/docs`、`/redoc`、`/openapi.json`；加上 CSP 等安全標頭；`DEVICEHUB_HOST` 不是 loopback 一律拒絕啟動；關閉 uvicorn access log。
- `devicehub-admin add-device`／`set-device` 套用與設定頁相同的驗證；`revoke-token` 至少要 6 個字元的前綴，有歧義時不動作。
- systemd unit：等待 `time-sync.target`，加上 `MemoryHigh=384M`、`MemoryMax=512M`。更新後要重新複製 unit 檔並 `daemon-reload`。**注意：Pi 的核心預設關閉記憶體 cgroup，要另外開啟，這兩個上限才會生效**（見 `docs/deployment.md` 的已知限制）。
- **區網 IP**：不再接受 `0.0.0.0`、`::`、群播位址與 `255.255.255.255`（`devicehub-admin` 套用同一組規則）；WOL 廣播位址的規則不變。
- **安裝程式下載**：`build-agent-installer.ps1 -Upload` 先以 `.part` 暫存名稱上傳、傳完再改名，上傳到一半不會被當成最新版；伺服器只認完整的 `DeviceHub-Agent-Setup-<版本>.exe`，版本以數字比較（0.10.0 高於 0.9.0）。
- **`scripts/bump_version.py`**：先檢查所有檔案，確認都存在且找得到版本號才開始寫入，不會再留下改到一半的目錄；寫入中途失敗時會列出已改的檔案。
- 文件：`docs/deployment.md` 補上信任邊界（Pi 本機帳號即 Dashboard 使用者）與 `DEVICEHUB_TIMEZONE` 要在第一次使用前設好。
- 兩個 flush 同時進行時不再可能讓較舊的狀態後寫入；資料庫路徑經符號連結時，伺服器與 `restore` 鎖的是同一個檔案。
- 備份：NAS 複本寫完後讀回比對 SHA-256；複製進行中的紀錄顯示「複製中」而不是失敗；失敗留下的 `.tmp` 會被清掉。
- 剛註冊、還沒收到第一次心跳的設備顯示「未知」而不是「部分異常」。
- 完成的任務紀錄保留 365 天（`DEVICEHUB_TASK_RETENTION_DAYS`）；喚醒會寫進操作紀錄，設備刪除後仍查得到。
- 網路速率不再計入 loopback 與 Tailscale 等虛擬介面（經通道的流量原本被算兩次）。
- IPv6 位址的探測目標顯示成 `[fe80::1]:22`。
- 設備名稱：不分大小寫視為同名（既有的不受影響）；不接受換行、控制字元與看不見的字元。
- 狀態不變但原因改變時也寫一筆歷程（例如離線的原因由「Agent 停止回報」變成「連不上設備」）。
- `PUT /api/settings/devices/{id}` 必須送完整欄位，缺了回 422 並列出缺的欄位（先前會默默重設）。
- `restore` 只保留最近 2 份 `before-restore`。
- 新增 `POST /api/agent/revoke`：Agent 撤銷自己正在使用的 Token。操作紀錄 API 支援分頁；安裝程式資訊多回傳 SHA-256。

### Dashboard

- 設備清單頁對不在線的設備顯示「—」，不再顯示關機前的 CPU／RAM。
- 探測埠、RDP 埠：全形數字自動轉半形，不是 1–65535 的數字會報錯而不是悄悄存成未設定。
- 輪詢有 10 秒逾時，回到前景立即更新；錯誤橫幅依原因區分連不上、未登入或無權限、伺服器錯誤。
- 「發行 Token」進行中不能重複點擊。
- 詳情與清單頁改為就地更新，選取的 IP／MAC 不會每 5 秒被清掉。
- 圖表：1 小時範圍最新一點不再被裁掉；沒有資料時 Y 軸刻度不再重複。
- 喚醒按鈕在請求完成前保持停用，錯誤訊息會自動清除；「立即備份」會輪詢到完成，不再卡在「備份中…」。
- 日期跨年時顯示年份；「N 秒前」以伺服器時間為準；設定頁側欄的伺服器狀態燈改為實際檢查。
- 操作紀錄可「載入更多」，不再只有最新 100 筆。
- 安裝程式下載卡片顯示 SHA-256 與檢查方式。
- 歷程中只有原因改變的紀錄顯示為「離線（原因改變）」之類，不再是「離線 → 離線」。

### Windows Agent 與安裝程式

- Agent 遇到非預期的伺服器回應或例外不再結束，原因會寫進 `agent.log`；網路類錯誤的重試間隔上限由 300 秒降為 40 秒。
- 安裝程式鎖定 `C:\ProgramData\DeviceHub` 的權限（只有 SYSTEM 與 Administrators）；資料夾若是其他帳號建立的會拒絕使用。
- 更新時伺服器連不到會沿用原本的 Token 並可重試；「保留設定」解除安裝後重裝會用到保留的設定。
- `install-agent.cmd` 的自動提權修正。
- Agent 啟動後約 2 秒就送出第一次心跳，不再等滿一個回報間隔。
- 安裝程式：伺服器網址會整理成 `https://主機[:埠]`（貼上含路徑的網址也可以）；`http://` 會警告 Token 以明文傳送並要求確認；「再試一次」會重新啟動 Agent；沿用的回報間隔限制在 5–60 秒；記錄檔改在視窗內顯示，不再開啟提權的記事本；工作排程設為一般優先序。
- 打包：Noto Sans TC 鎖定在 google/fonts 的特定 commit 並驗證 SHA-256；安裝程式附上三份字型的 OFL 授權文字。
- 解除安裝且不保留設定時，會向伺服器撤銷這台電腦的 Token；連不到伺服器時照常解除安裝並提示手動撤銷。

### power_bot

- 取消關機按太晚時不再謊報「已取消」；`/abort` 與按鈕共用同一套判讀。`powerctl.ps1` 改為帶 BOM 的 UTF-8。Pi 與桌機兩邊要一起更新，Pi 上要多放 `powerlogic.py`。

### 0.7.0：睡眠、關機與控制通道檢查（開發中）

電源操作移入後端（規劃書 14.3）。設備頁可以讓設備睡眠、關機、取消關機、強制關機，並檢查 SSH 控制通道。`power_bot` 沒有改動，兩邊的任務狀態互相看不到（0.8.x 才會合併）。**只有單元與整合測試（假的 `ssh`）與在瀏覽器用假設備走過畫面，還沒有在桌機上實測，systemd 沙箱也還沒套用。**

- **睡眠**：`POST /api/devices/{id}/sleep`，建立任務、經 SSH 送出 `sleep`，等到設備離線（連續兩次探測失敗）才算成功。已離線就不送指令；逾時記為「結果不明」而不是失敗；指令送出但設備仍在回應記為 `blocked_by_app`。
- **檢查控制通道**：`POST /api/devices/{id}/power/check` 送 `ping`，確認回的是 powerctl 的 `ok`。若 ssh 連得上但回的不是 `ok`，代表 `authorized_keys` 沒有綁 forced command，會明確警告。
- **關機倒數結束後會直接關閉程式，決定接受（P1-7）**：桌機端 `powerctl.ps1` 的 `shutdown` 用 `shutdown /s /t 20`，`/t` 大於 0 時 Windows 隱含 `/f`，倒數結束後未存檔的程式會被直接結束，不會被擋住（2026-11-30 在桌機實測確認）；Discord 機器人一直是這個行為。唯一的保護是倒數期間的「取消關機」。**嘗試過的修法與結果（2026-12-01）：** 手動執行 `shutdown /s /t 0` 會被記事本擋住，於是試過讓腳本自己倒數 20 秒再送 `/t 0`；桌機實測倒數與取消都正常，但由腳本送出的 `/t 0` 仍把記事本直接關掉（懷疑腳本的程序不在互動工作階段，沒有查證），而且新做法有一個競爭錯誤（取消後馬上再關機，舊倒數程序會誤用新的標記）。因為兩種做法對使用者的結果相同，**決定退回原本的 `/t 20`**（少一堆會出錯的零件），只把腳本裡錯誤的註解（寫著「不加 /f、可以被擋住」）改正，邏輯沒有變。伺服器端「被擋住 → 等使用者確認 → 強制關機」的流程保留，在桌機上不會觸發（程式沒問題，用假設備驗證過）。
- **關機**：`POST /api/devices/{id}/shutdown`。整個過程是同一個任務，`phase` 欄位標示位置：倒數（`countdown`，取消窗口開著）→ 等待（`waiting`）→ 被擋住（`blocked`，任務狀態 `awaiting_confirmation`）→ 強制（`forcing`）。倒數 20 秒與取消窗口 17 秒（畫面顯示 15 秒）移植自 `power_bot`。
- **取消關機**：`POST /api/devices/{id}/shutdown/abort`，對設備下 `abort` 並判讀為已取消、沒有待處理（太晚）、失敗、逾時、設備無回應。只有真的取消成功才結束執行中的任務；太晚的取消不會讓任務謊稱已取消。不論關機是誰發起的都能取消。
- **強制關機**：`POST /api/devices/{id}/shutdown/force`，只有「等待確認」中的關機才接受（其他狀態與重複點擊回 409）。以資料庫狀態為準：確認與逾時放棄只會發生其中一個，任務若已不在等待狀態絕不會送出 `shutdown-force`。設計意圖是不預設丟資料：伺服器端只有使用者按了確認才會送出強制關機。**但這只在桌機的關機真的可以被程式擋住時才有意義；以目前的 `powerctl.ps1`（`/t 20` 隱含 `/f`）桌機根本不會被擋住，關機本身就已經是強制的（見下一條已知問題）。**
- 新的任務種類 `shutdown`、錯誤代碼 `aborted`（任務狀態 `cancelled`）與 `confirmation_expired`；新的操作紀錄 `shutdown_requested`、`shutdown_aborted`、`shutdown_forced`。`.env` 新增 `DEVICEHUB_SHUTDOWN_TIMEOUT_S`、`DEVICEHUB_CONFIRM_WINDOW_S`、`DEVICEHUB_FORCE_TIMEOUT_S`。
- 伺服器重啟時，等待確認中的關機會被標為中斷。測試會比對伺服器的倒數秒數與 `powerctl.ps1` 的 `$ShutdownGraceSeconds`。
- **一台設備一次一個遠端任務**：睡眠與喚醒互斥（409）；共用的規則放在 `core/taskguard.py`，喚醒也改用它。
- **安全**：動作是常數白名單（與 `powerctl.ps1` 一致）；`ssh` 以參數陣列啟動；SSH 使用者名稱有格式限制（不能以 `-` 開頭）；ssh 的錯誤輸出只寫 log，任務、API 與操作紀錄裡只有固定的句子；不能對 DeviceHub 伺服器本身設定電源控制；主機金鑰一律嚴格檢查。
- **設定**：設定頁與 `devicehub-admin`（`--power-control`、`--ssh-user`）可以設定電源控制與 SSH 使用者。`PUT /api/settings/devices/{id}` 多了兩個必填欄位 `power_control` 與 `ssh_user`。新增 `.env` 設定 `DEVICEHUB_SSH_KEY_PATH` 等（見 `.env.example` 與 `docs/deployment.md` 第 9 節）；沒設金鑰時電源操作一律被拒絕。
- 不需要新的 migration：`devices.power_control` 與 `ssh_user` 從 0001 就存在。
- 純邏輯（`powerlogic`）從 `power_bot` 複製到伺服器，連同測試。

## 0.5.2 — 2026-11-15

### Dashboard

- 設定頁「網路位置」（家中／外地）的單選鈕被套上輸入框的高度與邊框，變成長橢圓；改回正常的圓形。

Windows Agent 沒有變更，不需要重新安裝。

## 0.5.1 — 2026-11-15

### Dashboard

- 設定頁新增「Windows Agent 安裝程式」卡片，隨時可以下載伺服器上最新的安裝程式。之前只有發行 Token 時才看得到下載連結，更新已安裝的 Agent 不必再為了下載而發行新 Token。

### 伺服器

- 測試用設定 `rollup_on_start`：測試時不在啟動當下跑彙整與清理，避免它以真實時間刪掉測試剛加的資料（偶發的測試失敗）；另一個 Pi 監控測試改用固定時間，原本在每小時前幾分鐘必定失敗。正式環境行為不變。

Windows Agent 沒有變更，安裝程式仍是 0.5.0，不需要重新安裝。

## 0.5.0 — 2026-11-15

每日資料庫備份與 Pi 本機監控，Phase 1（MVP）完成。

### Dashboard

- 設定頁新增「備份」卡片：最近一次備份的時間、大小、結果與 NAS 複本狀態，本機保留的備份檔，以及「立即備份」。超過 26 小時沒有成功的備份，或最近一次失敗時，以警示色標示。
- 設定頁編輯設備時可以勾選「這台是 DeviceHub 伺服器」，全系統只能勾一台。這台不需要也不能發行 Agent Token。
- Pi 出現在總覽與設備頁，數值由伺服器自己採集；設備頁新增「CPU 溫度」與「系統碟寫入」圖表，寫入圖表下方列出這段時間的總寫入量（用來實測 microSD 寫入量，規劃書 4.4）。

### 伺服器

- 每天 `DEVICEHUB_BACKUP_TIME`（預設 03:30）以 SQLite 線上備份產生快照，通過完整性檢查才保留，本機留最近 `DEVICEHUB_BACKUP_KEEP`（預設 7）份；當時伺服器沒在跑的話，啟動後補做。
- 設定 `DEVICEHUB_BACKUP_COPY_DIR` 後，每份備份再複製一份到掛載的 NAS 共用資料夾；目錄不是掛載點時不寫入，避免備份寫回 microSD。掛載方式見 docs/deployment.md。
- `devicehub-admin restore <備份檔>`：伺服器執行中時拒絕（伺服器執行時持有資料庫鎖），目前的資料庫改名保留後換上備份。
- 新資料表 `backups`（9.11）；`devices.is_server`；`metrics` 新增 `cpu_temp_c`、`disk_write_bps`，納入 5 分鐘與每日彙整。
- 伺服器每 `DEVICEHUB_SELF_INTERVAL_S`（預設 15）秒採集自己這台的 CPU、RAM、網速、磁碟、CPU 溫度與系統碟寫入速率。
- 新設定：`DEVICEHUB_BACKUP_DIR`、`DEVICEHUB_BACKUP_TIME`、`DEVICEHUB_BACKUP_KEEP`、`DEVICEHUB_BACKUP_COPY_DIR`、`DEVICEHUB_BACKUP_HISTORY_RETENTION_DAYS`、`DEVICEHUB_SELF_INTERVAL_S`。

### Windows Agent

- 採集程式移到共用套件，伺服器也用同一份；Agent 的行為沒有變，協定版本不變，舊版 Agent 不需要重新安裝。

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

### 補記

`v0.4.1` 標籤實際落在發版提交之後的兩個提交（`4b97d53`），所以標籤的內容比上面多了兩項 Dashboard 變更，當時沒有寫進這份紀錄：

- 設定頁的「操作紀錄」卡片預設收合。
- 刪除設備的確認視窗多了一句提示，說明想暫停監控時可以改用「停用」開關。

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
