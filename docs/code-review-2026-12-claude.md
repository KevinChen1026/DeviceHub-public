# DeviceHub 0.7.0 程式碼審查報告（Claude）

審查日期：2026-12-01　對象：`main` @ `f774577`　計畫：`docs/code-review-plan-2026-12.md`

方式：區塊 1、2、10 由主對話審查，區塊 3～9 由 7 個子代理平行審查。子代理都是唯讀，重現都用暫存資料庫與假 SSH。子代理回報的每個 P1 與 P2，主對話都對照過原始碼。安裝程式只讀程式碼，沒有執行。

基準（Windows）：pytest 829 個（6 個 skip）全過，`test_power.py::test_a_whole_sleep_through_the_real_runner` 有一個 `ResourceWarning`；`ruff check`、`ruff format --check` 通過；JS 51 個全過。

## 總評

共 1 個 P1、17 個 P2、約 35 個 P3（其中 4 個與其他區塊重複，已互相標註）。沒有找到 tailnet 上未授權者能使用的路徑，沒有可利用的 XSS 或命令注入。上次審查修過的項目都沒有退化，測試在高負載下重跑多次也沒有間歇失敗。

問題集中在三處：

1. **0.7.0 關機流程的邊角**：這是本次問題最多的地方。
   - 「等待確認」「強制關機中」「設定在任務中被改」這幾個狀態，伺服器、介面與桌機三方的認知會不一致。結果是取消失效、取消送到別台，或畫面與實際相反。
   - 根本原因是 2026-12-01 決定接受 `/t 20` 隱含 `/f` 之後，「程式擋住關機」這條路在桌機上已經不會發生。但伺服器的流程、訊息與確認視窗仍以它為前提（P1-1、P2-1、P3-19、P3-25）。
   - 實機上主要的成功路徑（第二階段才離線）沒有測試走到（P2-13）。
2. **0.8.0 之前要先處理的狀態判斷**：自己關的設備會先顯示「部分異常」約一分鐘（P2-5）。不處理的話，0.8.0 的事件通知每次正常關機都會誤報。
3. **部署與交件文件**：
   - 升級失敗時會反覆整檔寫 SD（P2-12）。
   - `.gitignore` 沒有涵蓋升級前快照（P2-8）。
   - 0.6.0 能不能從現在的 `main` 發版需要決定（P2-9）。
   - `report-outline.md` 有幾處與實作不符（P2-10、P2-11、P3-26），交給老師前要改。

## 建議的修復順序

| 批次 | 內容 | 時機 |
|---|---|---|
| A　關機流程 | P1-1、P2-1、P3-19、P3-25（關機的前提與文字）；P2-14（強制關機中取消）；P2-2（abort／force 用任務建立時的目標，有進行中任務時拒絕改電源欄位）；P3-1、P3-3；前端 P2-3、P2-4、P3-13、P3-14（狀態邏輯搬進 `pure.js` 並加測試）；測試 P2-13、P2-15～P2-17 | 實機驗收 0.7.0 之前 |
| B　交件文件 | P2-10、P2-11、P3-26 | 交報告之前 |
| C　部署安全 | P2-12、P2-8、P2-7；P2-9 先做決定 | 下一次更新 Pi 之前 |
| D　0.8.0 前置 | P2-5（刻意關閉的狀態）、P3-21（歷程依時間範圍查詢） | 開始 0.8.0 之前 |
| E　Windows | P2-6（建議直接移除舊的 PowerShell 安裝腳本並更新文件）；P3-22～P3-24 | 安裝程式實測時一併處理 |
| F　其餘 P3 | 輸入驗證（P3-7～P3-10）、systemd 沙箱（P3-5）、其他文件與測試 | 有空時 |

## 進度

| # | 區塊 | 審查者 | 狀態 |
|---|---|---|---|
| 1 | 電源操作（0.7.0） | Opus 5.5（主對話） | 完成 |
| 2 | 全系統安全性 | Opus 5.5（主對話） | 完成 |
| 3 | 並行與狀態核心 | Opus 5.5 子代理 | 完成 |
| 4 | 資料完整性 | Opus 5.5 子代理 | 完成 |
| 5 | API、schema、CLI、協定 | Opus 5.5 子代理 | 完成 |
| 6 | Windows Agent 與安裝程式 | Opus 5.5 子代理 | 完成 |
| 7 | 前端 | Opus 5.5 子代理 | 完成 |
| 8 | 測試品質 | Opus 5.5 子代理 | 完成 |
| 9 | 文件一致性 | Opus 5.5 子代理 | 完成 |
| 10 | power_bot | Opus 5.5（主對話） | 完成 |

---

## 區塊 1：電源操作（0.7.0）

結果摘要：0 個 P1、1 個 P2、4 個 P3

### 發現

**P2-1　「等待確認」時按「取消關機」，若桌機回「沒有待處理的關機」，任務不會結束，設備被鎖 5 分鐘，強制關機仍可按**

- 位置：`server/app/core/power.py:473-480`（只有 `AbortOutcome.ABORTED` 才送出 abort 訊號）、`power.py:776-779`、`static/js/device.js:832-833`（等待確認時唯一的「放棄」就是「取消關機」）。
- 情境：桌機的 `powerctl.ps1` 用 `shutdown /s /t 20`，Windows 隱含 `/f`，所以「程式擋住關機」在這台桌機上實際上不會發生（已定案接受）。任務會走到「等待確認」，通常是因為倒數結束後設備還在回應，例如有人在桌機上或透過 Discord 機器人執行了 `shutdown /a`，也可能只是關機很慢。這時桌機上已沒有待處理的關機，在 Dashboard 按「取消關機」會得到 `nothing pending`（exit 2）。
- 後果：
  - 任務維持在 `awaiting_confirmation`，最多 300 秒。期間喚醒、睡眠、關機都回 409。
  - 「強制關機」按鈕仍在，按下會強制關閉一台有人刻意保持開機的電腦。
  - 畫面先顯示「沒有待處理的關機：倒數可能已經結束，設備正在關機或已關機」，但設備其實正在運作。之後又回到「關機被程式阻擋（可能有未存檔的檔案）」，對這台桌機而言不正確，會誘導使用者強制關機。
- 驗證：**已重現**。用測試的假 SSH 讓關機進入等待確認，再讓 abort 回 `SshResult(2, "nothing pending")`。結果任務仍是 `awaiting_confirmation/blocked`，睡眠回 409，強制關機回 202。既有測試 `test_a_cancel_while_a_program_blocks_it_ends_the_shutdown` 只涵蓋 abort 回 `aborted` 的情況。
- 建議修法：
  - 任務在 `awaiting_confirmation` 時，使用者按取消就代表放棄，不論桌機回 `aborted` 或 `nothing_pending` 都結束任務，狀態寫 `cancelled`。
  - `BLOCKED_MESSAGE` 與前端文字改成中性的「倒數結束後設備仍在運作（可能有人取消了關機，或有程式擋住）」。

**P3-1　`_accept_force` 不檢查任務是否還有執行者、是否已過確認期限**

- 位置：`power.py:529-566`、`power.py:522-526`。
- 情境：`_forced_confirmed` 寫入「已逾時」失敗，接著 `_finish` 也寫入失敗。這時任務留在 `awaiting_confirmation`，執行者卻已經結束。之後收到的確認仍會被接受：任務改回 `running`，並延長期限，但已經沒有執行者會送出 `shutdown-force`，伺服器只記一行 warning。
- 後果：Dashboard 顯示「正在強制關機…」直到新的期限過了，設備在這段時間被鎖住。這需要資料庫連續兩次寫入失敗，機率很低。
- 驗證：推論。
- 建議修法：`_accept_force` 只有在 `task.id in self._running_ids` 且 `deadline_at > now` 時才接受，否則回 409。

**P3-2　關機開始後改設定，就無法取消**

升級並併入區塊 5 的 **P2-2**；區塊 5 另外重現了「改了 `lan_ip`，取消送到別台」的情況。

**P3-3　伺服器停止時正在跑的 `ssh` 子程序不會被結束**

- 位置：`power.py:263-276`。`CancelledError` 不會被攔下，所以不會呼叫 `_kill`。
- 後果：伺服器重啟時可能留下最多 `ssh_timeout_s` 秒的孤兒 `ssh`。指令可能仍會送到桌機，而任務在下次啟動時會被標為「結果不明」，這個標記是正確的。正式環境由 systemd 停止服務時會收掉整個 cgroup，所以影響小。基準中的 `ResourceWarning` 不是這個問題，而是 Windows 上的測試假象（見 P3-32）。
- 驗證：已重現（區塊 8：取消 0.5 秒後 `returncode is None`）。
- 建議修法：加 `except asyncio.CancelledError: await _kill(proc); raise`。

**P3-4　`powerctl.ps1` 的註解還寫著強制關機「只由使用者在 Discord 明確點擊才會送出」**

- 位置：`power_bot/powerctl.ps1:141-142`。
- 現在 Dashboard 的確認也會送出。只是文件問題，改到這個檔案時要維持 UTF-8 BOM 與 CRLF。

### 檢查過、確認沒問題

- **命令列**：`SshRunner.argv` 是唯一啟動 `ssh` 的地方，只用參數陣列。
  - 動作再次比對 `ACTIONS`，使用者名稱再次比對 `SSH_USER`，主機拒絕以 `-` 開頭。
  - 主機只來自驗證過的 `lan_ip` 或 `tailscale_address`（IP 或 DNS label），使用者名稱在 API 端會先 `strip()`。
  - 選項包含 `BatchMode=yes`、`StrictHostKeyChecking=yes`、`IdentitiesOnly=yes`。
  - 整條路徑沒有任何使用者輸入能成為選項或命令。
- **`powerctl.ps1`**：
  - 輸入經 `Trim` 和 `ToLowerInvariant` 後完全比對，空命令與白名單外的命令都拒絕，並寫入清掉控制字元的 log。
  - `shutdown-force` 會先 `/a` 再 `/s /f`。
  - abort 的結束碼約定與 `powerlogic.interpret_abort` 一致。
- **SSH 錯誤輸出**：只進 `log`。任務結果、`AbortOut`、`PowerCheckOut` 都是固定句子，有測試以 `SECRET` 驗證。
- **操作紀錄**：睡眠、關機、強制關機、取消、控制通道檢查都有 `record()`。睡眠與關機在建立任務的同一個交易裡寫入。
- **互斥**：喚醒與電源任務共用同一個 `TaskGuard`，包括 `threading.Lock` 與 `running_ids`。`awaiting_confirmation` 算進行中，期間不能喚醒、睡眠、刪除設備。
- **強制關機確認**：
  - 二次確認在介面上用 `window.confirm`，按鈕有防連點。
  - 伺服器端由 `_accept_force` 與 `_forced_confirmed` 在同一把鎖下決定「及時確認」或「逾時」，只會發生其中一個。
  - 第二次確認回 409。
  - 確認以 `device_id` 為範圍，不會跨設備。
- **伺服器重啟**：`fail_interrupted()` 會把 `awaiting_confirmation` 一起關掉，有測試。
- **0.7.0 沒有新的 migration**：新的狀態與 `phase` 放在既有的 `status` 與 `params`（JSON）欄位。舊的任務資料不受影響。
- **不能對 DeviceHub 伺服器本身執行電源操作**：`power_problem` 與設定的 schema 兩處都擋。
- `ABORT_WINDOW_S < SHUTDOWN_GRACE_S`，且 `SHUTDOWN_GRACE_S` 與 `powerctl.ps1` 的 `$ShutdownGraceSeconds` 有測試比對。

### 需要實機確認

- 四種電源操作與 `abort`，各跑一次並對照桌機的 `C:\powerctl\powerctl.log`。
- 真的有程式擋住關機時（或 Windows Update 正在安裝），`shutdown /a` 與 `shutdown-force` 的實際行為。
- 在桌機上手動 `shutdown /a` 之後，Dashboard 是否如 P2-1 所述進入「等待確認」。

---

## 區塊 2：全系統安全性

結果摘要：0 個 P1、0 個 P2、1 個 P3（另有個人資訊盤點）

沒有找到 tailnet 上未授權者能使用的路徑，也沒有找到 0.7.0 讓攻擊面變大的地方。

### 發現

**P3-5　systemd 沙箱是 0.7.0 範圍內還沒勾的項目**

- 位置：`deploy/systemd/devicehub-api.service`；規劃書 14.3 第 1536 行未勾，第 1777 行寫「0.7.0 … 同時做 systemd 沙箱」。
- 上次審查定案「等 Phase 3 再做」，理由是「屆時 DeviceHub 會能關機」。這個時間點已經到了：伺服器現在持有一把能讓桌機關機的 SSH 私鑰。
- 現況：已有 `NoNewPrivileges=true`、`PrivateTmp=true`，還缺 `UMask=0077`、`ProtectSystem=strict` 加 `ReadWritePaths`、`ProtectHome`。服務仍以主要登入帳號 `kevin` 執行。
- 後果：如果伺服器程式被利用，可以讀寫整個家目錄。不過 forced command 限制了這把金鑰在桌機上只能執行白名單動作，所以不是 P2。
- 建議：照規劃書做，並在 Pi 上驗證。SSH 金鑰與 `known_hosts` 要放在 `ReadWritePaths` 或沙箱讀得到的路徑。

### 檢查過、確認沒問題

- **規則 1**：
  - `Settings.check()` 在非 loopback 時拒絕啟動。
  - `DEV_USER` 遇到任何 `x-forwarded-*`、`tailscale-*`、`forwarded`、`x-real-ip` 標頭都不生效。
  - 允許清單為空時拒絕所有人。
  - `/docs`、`/redoc`、`/openapi.json` 維持關閉。
  - 沒有 CORS 中介層。
- **規則 2**：`test_route_auth.py` 在 0.7.0 期間沒有改動。新路由由它自動走遍：`/sleep`、`/shutdown`、`/shutdown/abort`、`/shutdown/force`、`/power/check`。`PUBLIC_PATHS` 仍只有 `/health`。新路由都有 `require_user` 與 `require_dashboard_write`。
- **規則 3**：
  - log 中只出現 `token_prefix`，`git grep` 找不到明文 Token 被寫進 log。
  - `invalid agent token` 的文字沒有變。
  - `agent_refusal` 仍是發行、驗證、監控共用的單一規則。
- **規則 4**：`BodySizeLimit` 同時處理有 `Content-Length` 與串流兩種請求。`validation_error` 處理 NaN 與無限大。
- **規則 5**：
  - CSP、`X-Frame-Options`、`nosniff`、`Referrer-Policy` 由最外層中介層加上，413 也有。
  - 前端細節見區塊 7。
- **規則 6**：見區塊 1。
- **規則 7**：
  - 安裝程式下載只認完整檔名，版本以數字比較，雜湊在工作執行緒計算。
  - `.env.example` 的電源設定預設是關閉：`SSH_KEY_PATH` 未設就沒有電源控制。
- **git 歷史**：`b46cda4..HEAD` 沒有新增 `.env`、金鑰、`known_hosts` 等檔案。目前檔案中沒有私鑰或明文 Token。Discord Bot Token 讀自環境變數。

### 個人資訊盤點（公開 repo 前要處理，本次不改）

| 種類 | 位置 |
|---|---|
| 桌機 MAC | `power_bot/bot.py:38`、`scripts/pi_check.sh:9,11` |
| 區網 IP（真實位址） | `power_bot/bot.py`、`power_bot/powerctl.ps1`（4 處，安裝說明）、`scripts/pi_check.sh`（2 處）、`DeviceHub_Plan.md`、`docs/deployment.md`；測試與範例中的 `192.168.x.x` 多半是假資料，公開前再逐一判斷 |
| Discord 伺服器 ID、使用者 ID | `power_bot/bot.py:35-36` |
| 帳號名稱 `kevin`、主機名稱 `kevin-pi`、`KEVIN-LAPTOP` | `.env.example`、`agents/windows/.env.example`、`deploy/systemd/devicehub-api.service`、`docs/deployment.md`（18 處）、`power_bot/*`、`deploy/windows/*.ps1`、`server/app/cli.py`、幾個測試 |
| Email、tailnet 名稱 | 沒有找到（只有 `<tailnet>` 與 `tail1234` 這類佔位） |

處理方式已記在規劃書 14.7「公開 repo」：專題完成後用 `git filter-repo --replace-text` 開新的 repo。

---

## 區塊 3：並行與狀態核心

子代理（Opus 5.5）審查。本區塊相關的 135 個測試全部通過，重現腳本在 scratchpad 的 `block3\`。主對話已對照 `status.py:53-55`、`state.py:316-322` 確認 P2-5 的判斷路徑。

結果摘要：0 個 P1、1 個 P2、2 個 P3

### 發現

**P2-5　自己下的睡眠或關機成功後，設備會先顯示「部分異常」約一分鐘；喚醒時也會再出現一次**

- 位置：
  - `core/status.py:53-55`：Agent 正常、探測失敗時判為 `partial/probe_failed`。
  - `core/state.py:316-322`：探測連續失敗 3 次（約 30～45 秒）才判斷網路不通，但 Agent 要 90 秒才算逾時。
  - `core/power.py:665-666, 761-772`：電源任務探測 2 次就回報「已進入睡眠」或「已關機」，但沒有通知 `StateStore`。
- 情境：在 Dashboard 按「睡眠」或「關機」，並且成功。
- 後果：
  - 任務寫「設備已進入睡眠」，同一頁的狀態卻是「部分異常：設備確實在運作，探測埠沒有回應」，兩者直接矛盾。
  - 每一輪睡眠加喚醒會在 `status_history` 留下 4 筆，其中 2 筆是假的「部分異常」。
  - 0.8.0 要依狀態變化產生事件與通知，屆時每次正常關機都會誤報。
- 說明：這是規劃書 5.3 狀態表本來的結果。0.7.0 之前從桌機自己睡眠也會這樣。但 0.7.0 讓伺服器自己關機變成日常操作，而且伺服器明明知道是自己關的。規劃書的 Sleeping 狀態（5.2）仍未勾選，這裡不重複報。
- 驗證：**已重現**。直接驅動 `StateStore`：最後一筆心跳後 +45～+90 秒是 `partial/probe_failed`，+105 秒起才是 `offline`。
- 建議修法：電源任務以 `probe_offline` 成功時，通知 store「刻意關閉」，在下一筆心跳或探測成功之前直接判為離線。這要在 0.8.0 事件功能之前完成。

**P3-20　監控週期讀到的 `enabled` 可能是舊的，探測期間切換停用或啟用會留下假的狀態歷程**

- 位置：`core/monitor.py:82, 91-95`、`core/state.py:305-306, 359-366`。
- 情境：週期開始時讀了設備清單，探測期間（沒回應的設備最多要等 3 秒）使用者剛好切換這台的「納入監控」。
- 後果：
  - 停用時，歷程會多一組假的 `unknown→online→unknown(disabled)`。
  - 啟用時，設備會被再停用一個週期（15 秒），這段時間的心跳回 200，但內容被丟掉。
  - 一個週期內會自己恢復。刪除設備的同類競態上次已經用 `_forgotten` 修好，停用與啟用這條路徑沒有比照。
- 驗證：已重現。
- 建議修法：store 為每台設備記錄切換序號，`apply_checks` 與 `mark_disabled` 遇到讀取之後又被切換過的設備就略過。

**P3-21（前端）　狀態歷程固定只取最新 N 筆，超過時離線陰影會畫錯整段**

- 位置：`device.js:461, 523`（`limit=500`）、`overview.js:238`（`limit=200`）、`pure.js:301`。
- 情境：筆電每天睡眠喚醒好幾次，30 天內就會超過 500 筆。P2-5 讓筆數翻倍。
- 後果：圖表開頭那段會用最舊一筆的 `from_status` 補滿。合成資料測試：30 天的離線時間從 12.4 天變成 10.3 天，極端情況下會塗出整段 240 天的離線。
- 驗證：已重現，用 Node 直接執行 `statusSpans`。
- 建議修法：status-history API 加 `since=` 參數，並一併回傳 `since` 之前的最後一筆。

### 檢查過、確認沒問題

- **flush 互斥**：鎖的順序固定，不會死結。`_lock` 內沒有 I/O。
- **flush 失敗**：暫時性與非暫時性失敗都會正確放回或丟棄，並有上限。
- **刪除設備**：每個寫入路徑都檢查 `_forgotten`，刪除後不會被復活。
- **背景迴圈**：五個背景迴圈遇到例外都會繼續執行。資料庫工作一律離開事件迴圈。
- **重啟寬限期**：用 monotonic 時鐘，有測試。
- **上次修過的項目沒有退化**：P1-2、P1-4、P2-2、P2-3、並行 flush、lifespan 初始化失敗時釋放鎖。
- **0.7.0 啟動的 `ssh` 子程序**：不會繼承資料庫鎖的 fd，伺服器結束後鎖不會被它占住。
- **心跳時間**：一律用伺服器收到的時間，遲到的心跳不會把已關機的設備翻回在線。

### 需要實機確認

- Pi 開機後，如果 NTP 校時晚於伺服器啟動 90 秒以上，時鐘往前跳會讓每台設備多一組離線→上線。要確認 timesyncd 與 devicehub-api 的啟動先後，以及 Pi 5 是否有 RTC 電池。
- Windows 關機時，Agent 是否在 sshd 停止之後還送心跳。
  - 會的話，「已關機」之後狀態會停在部分異常。
  - 剛關機就按喚醒時，`wake.py:255-257` 可能被一筆關機途中的心跳誤判為喚醒成功。
- P2-5 在桌機上實際持續多久（睡眠、關機、喚醒）。

---

## 區塊 4：資料完整性

子代理（Opus 5.5）審查。本區塊相關的約 100 個測試全部通過；6 個 skip 是 tzset 與 symlink。重現腳本在 scratchpad 的 `block4\`。主對話已對照 `database.py:132-168` 確認 P2-12 的判斷路徑。

結果摘要：0 個 P1、1 個 P2、4 個 P3

### 發現

**P2-12　migration 一直失敗時，每次重啟都把整個資料庫重寫一次到 microSD**

- 位置：
  - `server/app/database.py:164-168`：用 `db` 與 `-wal` 的 mtime 判斷能不能沿用舊快照。
  - `database.py:132-153`：`has_tables`、`current_revision` 用 `?mode=ro` 開資料庫。
- 情境：正式資料庫是 WAL 模式。新版的某個 migration 每次都失敗，systemd 每 5 秒重啟一次。每次啟動時：
  1. 唯讀連線會在旁邊建出一個空的 `-wal`，它的 mtime 就是當下。
  2. 因此 `newest_change` 一定比快照新，「沿用快照」的判斷永遠不成立。
  3. 快照每次都重寫，docstring 說的「不會每次重寫」實際上沒有作用。
- 後果：每次重啟都完整複製資料庫並 `fsync`。資料庫 100 MB 時，大約每 5 秒寫 100 MB，和整個專案「降低 SD 寫入」的目標相反。不會遺失資料。
- 其他觸發方式：還原了 schema 比程式新的備份（見 P3-30），或把程式退回舊版。
- 驗證：**已重現**（Windows）。用暫存 alembic 目錄加一個必定失敗的 revision，連續呼叫 `run_migrations` 4 次：資料庫 mtime 不變，`before-upgrade-0011` 每次都變新。Linux 的行為是推論：SQLite 開 `-wal` 的方式相同。既有測試用的是 DELETE 模式的資料庫，所以沒有抓到。
- 建議修法：在開任何連線之前先取 mtime，或計算時忽略大小為 0 的 `-wal`。測試改用 WAL 資料庫，並加上一次失敗的 migration。

**P3-28　系統時間大幅往前跳，保留期清理會照比例刪掉最終層的資料**

- 位置：`core/rollup.py:258-286, 316-317`。
- 情境：時鐘往前跳 D 天，維護迴圈在這段時間跑過一次。
- 後果：
  - 原始資料與 5 分鐘彙整受 `coverage_end` 保護，P1-6 的保證仍然成立。
  - 每日彙整、狀態歷程、操作紀錄、任務、備份紀錄沒有上一層可退，會少保留 D 天。時鐘改回來之後無法復原。
  - 上次接受的取捨只有「小幅回撥」，沒有往前跳的情況。
- 驗證：已重現。時鐘往前 400 天：`tasks` 400 → 0 筆，其他三類 400 → 331 筆。
- 建議修法：記下上次執行時的 monotonic 與牆上時鐘。牆上時鐘前進的量遠大於 monotonic 時，跳過這次清理並記 error。

**P3-29　備份檔寫好了但紀錄寫不進資料庫時，每分鐘重做一次備份，把舊的每日備份擠掉**

- 位置：`core/backup.py:404`（寫紀錄前已經 prune）、`:414-420`（寫紀錄沒有 try）、`:535-561`。
- 後果：7 分鐘內，本機 7 份每日備份全部換成「今天每分鐘一份」。NAS 不受影響。條件很窄：SD 變唯讀或滿時，快照本身也會失敗，不會走到這裡。
- 驗證：已重現。
- 建議修法：紀錄寫入失敗時沿用「失敗後 1 小時再試」的規則，或在紀錄寫入成功之後才 prune。

**P3-30　`restore` 接受 schema 比程式新的備份，提示文字也誤導**

- 位置：`cli.py:482-484, 513-514`。
- 後果：回報還原成功，但服務起不來，並進入 P2-12 的重啟迴圈。其他 `devicehub-admin` 指令的 `_schema_problem` 已經有清楚的說明，`restore` 沒有。
- 驗證：推論。
- 建議修法：讀出備份的 revision，不是這份程式認得的版本就拒絕。

**P3-31　備份目錄 700、檔案 600 沒有任何測試**

- `CLAUDE.md` 規則 7 要求這兩個權限。拿掉 `os.chmod` 也不會有測試失敗。
- 建議修法：加一個在 Linux 上執行（`skipif win32`）的權限斷言。

### 檢查過、確認沒問題

- **備份**：
  - 用 SQLite backup API，會包含 `-wal` 的內容。先寫到暫存名，`fsync` 並通過 `integrity_check` 才改名。
  - `prune` 不會刪掉剛寫好的檔案（P2-7 沒有退化）。
- **NAS 複本**：
  - 不是掛載點就不寫。
  - 讀回比對 SHA-256，並清理留下的 `.tmp`。
  - 有逾時，逾時後才完成的會更正紀錄。
  - 啟動時收尾「複製中」的紀錄；關機時不等 NAS（P2-8 沒有退化）。
- **還原**：
  - 兩次完整性檢查。`before-restore` 是完整複本。
  - 只用一次改名換上，再 `fsync_dir`。
  - 中斷後啟動會拒絕並說明（P1-1、P2-10 沒有退化）。
- **migration**：
  - 每個 revision 在自己的交易裡執行，失敗的會整個復原（有測試）。
  - 0011 依原文改寫，遇到非預期的寫法就整個復原。
  - CLI 不會自動升級。
- **AUTOINCREMENT**：0011 之後沒有任何 `batch_alter_table`。有測試比對 head schema 與 model，三張表都有 `sqlite_autoincrement`。
- **0.7.0 沒有 migration，與舊資料相容**：
  - `power_control`、`ssh_user` 從 0001 就存在。
  - `phase` 放在 `params` 的 JSON 裡，讀取時對缺少的 key 或格式錯誤都安全。
  - 舊的 `wol` 任務列能正常顯示。
- **彙整與清理**：P1-6 沒有退化。`collected_at` 用伺服器收到的時間。
- **dblock**：Linux 用 `flock`，Windows 用 `msvcrt.locking`。鎖檔路徑會解析符號連結。

### 需要實機確認

- Pi 上 `mode=ro` 連線是否同樣留下空的 `-wal`（P2-12 在 Pi 上的實際情形）。
- 0011 能否在 Pi 的真實資料庫上通過。照上次的部署步驟，先對備份檔跑一次 `devicehub-admin migrate`。
- CIFS 掛載下，讀回 SHA-256 是否真的從 NAS 讀，而不是讀本機快取。
- NAS 關機時 autofs 的行為，以及 120 秒的逾時是否足夠。
- Pi 上的備份權限，以及資料庫變大後備份是否超過停止服務的時限（`TimeoutStopSec=20`）。

---

## 區塊 5：API、schema、model、CLI、Agent 協定

子代理（Opus 5.5）審查。重現腳本在 scratchpad 的 `block5\`，都用暫存資料庫與 `TestClient` 執行，CLI 直接呼叫 `cli.add_device`／`set_device`，沒有讀真的 `.env`。主對話已對照 `power.py:484-498` 確認 P2-2 的程式路徑。

結果摘要：0 個 P1、1 個 P2、6 個 P3

### 發現

**P2-2　關機倒數或等待確認中修改設備設定，「取消關機」會失效或送到別台**

- 位置：
  - `api/settings.py:186-223`：`update_device` 不檢查進行中的任務。刪除設備有檢查，在 `:263-271`。
  - `core/power.py:484-498`：`_abort_target` 每次都重讀設備並套用 `power_problem`。
  - `core/power.py:529-536`：`_accept_force` 同樣如此。
- 情境：關機任務正在執行或等待確認時，另一個分頁 PUT 這台設備，把電源控制改成「無」、取消「納入監控」、清掉 SSH 使用者，或改了 `lan_ip`。
- 後果：
  - 前三種情況，`POST .../shutdown/abort` 回 409，桌機照原計畫關機。
  - 改了 `lan_ip`，abort 會送到新位址。新位址如果回 `aborted`，任務被標成「已取消關機」，原本那台卻照樣關機，任務狀態和實際相反。
  - `shutdown/force` 也一樣。
  - 需要使用者在約 17 秒內自己改設定，所以列 P2。
- 驗證：**已重現**。三種 PUT 都回 200，前兩種之後 abort 回 409。改 `lan_ip` 的 ssh 呼叫紀錄是先 `('kevin','192.168.0.123','shutdown')`，再 `('kevin','192.168.0.199','abort')`。
- 建議修法：
  - 有進行中電源任務時，PUT 拒絕改動 `enabled`、`power_control`、`ssh_user` 與位址，回 409，比照刪除。
  - 或者 abort／force 改用任務建立時存下的 `PowerTarget`。
  - 兩者可以並用。

**P3-7　超過 int64 的 id 讓所有帶 id 的路由回 500**

- 位置：所有 `device_id`、`task_id`、`token_id: int` 路徑參數，包括 `api/tasks.py` 的 `?device_id=`、`web.py:75-83`，以及 `api/settings.py:430-432` 的 `before`（只有 `ge=1`）。
- 情境：`GET /api/devices/9223372036854775808`。
- 後果：SQLite 綁定參數時拋出 `OverflowError`，回 500，違反「任何輸入都不會變成 500」。鎖都用 `with`，不會留下卡住的狀態。
- 驗證：已重現。
- 建議修法：共用 `Annotated[int, Path(ge=1, le=2**63-1)]`，`before` 補 `le`。

**P3-8　`validation_error` 遇到 lone surrogate 仍會變 500**

- 位置：`core/http.py:168-187`、`schemas/settings.py:120-135`。
- 情境：任何字串欄位放 `"\ud800"`，例如 heartbeat 的 `hostname` 或設定的 `name`。422 會回顯輸入，用 UTF-8 編碼時失敗，變成 500。`lan_ip: "fe80::1%\ud800"` 會通過驗證，到 commit 時才變成 500。
- 後果：只回 500，不殘留狀態，記憶體 store 與之後的 flush 都正常。這是上次修的 NaN 回顯問題的同類漏網。
- 驗證：已重現。
- 建議修法：`_printable` 把字串中的 surrogate 轉成跳脫字元。

**P3-9　IPv6 zone ID 可以接任意字元，送進 ssh 後會改變連線目標**

- 位置：
  - `schemas/settings.py:120-135, 154-162`：`ipaddress.ip_address` 接受 `%` 之後的任何字元。
  - `core/power.py:235-236, 250`。
- 情境：`lan_ip` 填 `fe80::1%x@other.host`。
- 後果：
  - ssh 參數變成 `kevin@fe80::1%x@other.host`，ssh 以最後一個 `@` 切開，實際連到 `other.host`。
  - 不構成選項注入：它是單一參數，`@-o…` 會被 ssh 拒絕。加上 `StrictHostKeyChecking=yes`，又只有已登入的管理者能填，所以列 P3。
  - zone ID 也能帶換行，寫進 log 時可以偽造一行。
- 同類小缺口：
  - `::ffff:255.255.255.255` 可以通過廣播檢查。
  - `wol_broadcast` 接受 `0.0.0.0` 與群播位址。
  - `SSH_USER` 用 `$`，所以 `"kevin\n"` 會通過 `power.py:233` 這道最後檢查。API 與 CLI 會先 `strip`，目前走不到。
- 驗證：已重現。API 會存下這個值；`ssh -G` 只解析設定、不連線，確認 user 與 host 如上。
- 建議修法：拒絕帶 `scope_id` 的位址；廣播檢查加上 `ipv4_mapped`；`SSH_USER` 改用 `fullmatch`；`wol_broadcast` 拒絕 unspecified 與群播位址。

**P3-10　名稱規則漏了 default-ignorable 的組合字元，看起來相同的名稱可以並存**

- 位置：`schemas/settings.py:22-51`、`core/names.py:17-26`。
- 情境：依序新增 `ab`、`a͏b`（CGJ）、`a️b`（VS16），三筆都回 201。只有一個組合字元的名稱也能存。
- 上次的已知取捨只涵蓋 ZWJ 表情與全形／半形，這次是新的。
- 建議修法：`name_key` 比較前先去掉 Default_Ignorable 字元。VS16 是表情符號需要的字元，不宜直接拒絕。另外拒絕以組合字元開頭的名稱。

**P3-11　CLI `set-device` 的操作紀錄一律寫「位址或探測埠」**

- 位置：`server/app/cli.py:178`。
- 後果：用 CLI 開啟 SSH 電源控制，這是安全相關的變更，紀錄卻寫「位址或探測埠」。沒有任何改變也照樣記一筆。
- 驗證：已重現。
- 建議修法：與 API 共用計算「改了哪些欄位」的邏輯（`api/settings.py:205-215`），沒有變更就不記。

**P3-12　`TaskOut` 的欄位註解過時**

- 位置：`schemas/task.py:10-11, 25-26`。
- `action` 的註解還寫「shutdown 之後才有」。`error_code` 的清單漏了 `aborted`、`confirmation_expired`。

### 檢查過、確認沒問題

- **Agent 身分**：一律取自 Token 那一列，請求內容裡夾帶 `device_id` 會被忽略。停用的設備、伺服器本身、NAS 類型的 Token 回 403。設備停用時仍可撤銷 Token。`invalid agent token` 的文字沒有變。
- **`protocol.py`**：
  - NaN、±Infinity、`1e400`、`2**70`、5000 位數的整數都回 422 或 400。
  - `disks` 33 筆會被拒絕。
  - 上次修的「一筆壞心跳讓整個 flush 失敗」沒有退化。
- **設定 model**：
  - PUT 一律要求全部欄位。
  - 埠的範圍、MAC 正規化、Tailscale 標籤、`ssh_user` 規則都正確。
  - 伺服器本身不能設定 SSH 電源控制。外地設備會清掉區網欄位。
  - 名稱經 NFC 正規化，拒絕換行、ZWSP、Tag 字元等。不分大小寫的同名檢查有效。
- **錯誤處理**：錯的 content-type、無效的 UTF-8、過深的巢狀 JSON 回 400 或 422，不會變成 500。
- **CLI**：與 API 套用同一個 model，上次修的 P2-5 沒有退化。
- **回應不外洩**：`TaskOut` 不含 `params`，Token 只回前綴。

### 需要實機確認

- 在 Pi 的 OpenSSH 上，用 `ssh -G`（只解析、不連線）確認 `user@host` 同樣以最後一個 `@` 切開。

---

## 區塊 6：Windows Agent 與安裝程式

子代理（Opus 5.5）審查。`agents/windows/tests` 共 35 個，全部通過。安裝程式（C#、Inno、PowerShell）只讀了程式碼，**沒有執行，也沒有建置**。主對話已對照 `install-agent.ps1:376-390` 確認 P2-6。

結果摘要：0 個 P1、1 個 P2、3 個 P3；另有 3 項上次列的 P3 到現在還沒修。

### 發現

**P2-6　舊的 PowerShell 安裝腳本沿用既有的 `C:\ProgramData\DeviceHub`，不檢查擁有者**

- 位置：`deploy/windows/install-agent.ps1:376-390`。
  - `New-Item -Force` 之後直接 `icacls /inheritance:r /grant:r`，沒有檢查擁有者，也沒有改擁有者。
  - 根目錄給了 `Users:(OI)(CI)RX`。
  - 文件 `docs/agent-windows.md:104-107` 仍說這條安裝路徑可用。
- 情境：電腦上另一個非管理員帳號在安裝前先建好這個資料夾，ProgramData 預設允許這麼做。之後管理員執行 `install-agent.cmd`。
- 後果：
  - `icacls` 只替換存取清單，擁有者仍是那個帳號。擁有者天生能改權限，事後可以把寫入權限加回給自己，再到 `agent\.venv` 的 site-packages 放一個 `.pth`。Agent 下次以 SYSTEM 啟動時就會執行它。
  - 這違反 `CLAUDE.md` 規則 7 的「擁有者或權限不對的資料夾會拒絕，不要改成照樣使用」。WPF 安裝程式的 `DataFolder.Problem()` 有擋這種情況，舊腳本沒有。
  - 只有一個帳號的電腦不受影響。
- 驗證：推論（規則禁止執行安裝腳本）。腳本 `:372-373` 的註解自己也提到 `.pth` 的風險。
- 建議修法：
  - 舊腳本比照 `Core.cs`：擁有者不是 SYSTEM 或 Administrators 就拒絕，並拿掉 Users 的權限。
  - 或者既然 WPF 版是正式的安裝方式，直接移除舊腳本並更新文件。

**P3-22　安裝程式與 Agent 把所有 401 和 403 都當成「Token 失效」**

- 位置：
  - `setup/Core.cs:195-198`：`WhoAmIAsync` 不看回應內容。
  - `MainWindow.xaml.cs:530-535, 637-639`：判定失效後，更新流程會清掉舊 Token。
  - `agents/windows/devicehub_agent/reporter.py:54-55`。
  - `docs/agent-windows.md:98`。
- 情境：
  - 伺服器對「停用監控」的設備回 403。使用者照文件發行新 Token，結果一樣是 403，舊 Token 也沒被撤銷，伺服器上變成兩個有效 Token。
  - 中間的代理回 401 時，更新流程會要求貼新的 Token。
- 建議修法：
  - `WhoAmIAsync` 比照 `RevokeAsync`，只有回應含 `invalid agent token` 才算 Token 失效。
  - 403 改成提示「到設定頁重新啟用監控」。

**P3-23　提權的安裝程式用不含路徑的名稱啟動 `schtasks.exe`、`explorer.exe`**

- 位置：
  - `Core.cs:615, 642, 734, 745, 805`。
  - `MainWindow.xaml.cs:1065`。
  - `MainWindow.xaml.cs:193`：`DllImport("dwmapi.dll")` 沒有指定搜尋路徑。
- 後果：Windows 會先在程式自己所在的資料夾找這些執行檔，安裝時是「下載」資料夾，解除安裝時是 `%TEMP%`。那裡若被放了一個 `schtasks.exe`，它會以系統管理員權限執行。
- 驗證：推論。子代理想在暫存目錄實測，被權限擋下，沒有執行。
- 建議修法：用 `Environment.SystemDirectory` 組出完整路徑；組件加上 `[DefaultDllImportSearchPaths(DllImportSearchPath.System32)]`。

**P3-24　寫入 `agent.env` 時先刪舊檔再改名，不是原子操作**

- 位置：`Core.cs:368-370`。
- 情境：在刪除與改名兩步之間斷電。
- 後果：`agent.env` 不見，Agent 停止回報。重新執行安裝程式會被當成全新安裝，舊 Token 留在伺服器上仍然有效。時間窗極小。
- 建議修法：改用 `MoveFileEx(..., MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)`。

**上次（2026-11）列的第三優先，到現在還沒修**

- 更新時，看門狗可能在「停止 Agent」與「複製檔案」之間把 Agent 重新啟動。Inno 在 `/SUPPRESSMSGBOXES` 下會中止安裝。
- 只用 Inno 解除安裝（`unins000.exe` 或 winget）時，排程工作與含 Token 的 `agent.env` 都會留下（`engine.iss` 沒有 `[UninstallRun]`）。
- 提權後仍在 `%TEMP%` 落地執行檔與固定檔名的 XML。0.7.0 期間又多了一處：`DeviceHubSetup-uninstall.exe`（`App.xaml.cs:51`），執行完也沒刪。

文件問題轉給區塊 9：`agents/windows/devicehub_agent/main.py:3-5` 的 docstring 還寫「由 `install-agent.ps1` 以 `python -m` 啟動」。

### 檢查過、確認沒問題

- **上次修過的項目沒有退化**：
  - P1-3：Agent 遇到任何例外都會記下並重試。
  - P2-16：退避上限正確。
  - P2-17：`.cmd` 的跳脫正確。
  - P2-18：伺服器關著時更新，會沿用舊 Token。
  - P2-19：「保留設定」後重裝，會沿用保留的設定。
  - 其他：`StartBoundary` 的文化格式、第一次心跳約 2 秒、422 的原因寫進 log。
- **Token**：
  - log 中不含 Token 與標頭。
  - `agent.env` 建立時就只開放給 SYSTEM 與 Administrators。
  - 畫面上只顯示前 10 個字元。
  - 撤銷只認 `invalid agent token`。
- **`DataFolder`**：
  - 檢查擁有者，拒絕 reparse point 與硬連結。
  - 上鎖前後共檢查三次。
  - 資料夾不安全時拒絕，不會照樣使用。
- **排程工作**：以 SYSTEM 執行，有每 5 分鐘的看門狗，**沒有 `WakeToRun`**，所以不會把剛被 Dashboard 設成睡眠的桌機叫醒。
- **子程序**：參數都是常數或固定路徑，網址與 Token 從不出現在命令列。
- **檔案格式**：`install-agent.cmd` checkout 後是 CRLF；`powerctl.ps1` 是 BOM 加 CRLF。
- **與 0.7.0 的關係**：0.7.0 電源功能沒有碰到 Agent 或安裝程式。

### 需要實機確認

- **WPF 安裝程式從來沒有執行過**。實測時要涵蓋：
  - 全新安裝後的 `icacls`
  - 從舊的 PowerShell 版更新
  - 伺服器關著時更新
  - 「保留設定」後重裝
  - 解除安裝時撤銷 Token，涵蓋 204、401、連不到三種情況
  - 由非管理員先建立資料夾時應被拒絕
- 以 WOL 冷開機、沒有探測埠的設備：若 Agent 啟動時 Tailscale 還沒連上，退避加開機時間可能超過伺服器的 90 秒喚醒逾時，被誤記為失敗。
- Agent「卡住但沒死」時，看門狗不會發現，也不留 log。
- 0.7.0 關機時，Agent 不會送最後一次心跳，所以 Dashboard 會繼續顯示在線最多 90 秒（與 P2-5 相關）。

---

## 區塊 7：前端

子代理（Opus 5.5）審查。方法是在 scratchpad 做一個測試頁：取 `device.html` 的 DOM，載入原封不動的 `static/js/*.js`，用 stub 取代 `fetch` 與 `window.confirm`，在內建瀏覽器實際執行。沒有連到真的伺服器。主對話已對照 `device.js:805`、`:877-886` 確認兩個 P2 的程式路徑。

結果摘要：0 個 P1、2 個 P2、6 個 P3，另有 1 個轉給伺服器端的 P3

### 發現

**P2-3　等待確認時，「強制關機」或「取消關機」失敗的回覆不會顯示**

- 位置：`static/js/device.js:805`。等待確認時，`shutdownText()` 刻意略過 `shutdownError`。
- 情境：使用者在等待確認時按「強制關機」並確認。伺服器回 409，或網路斷掉。或者按「取消關機」後回 `failed`、`unknown`、`offline`。
- 後果：畫面和按之前一模一樣，10 秒後錯誤訊息被清掉。使用者確認了「無法復原」的動作，卻無從得知它有沒有送出。
- 驗證：已重現。兩次 POST 都送出，`#shutdown-status` 都沒有出現錯誤文字。
- 建議修法：等待確認時，把錯誤附加在警告之後，不要用它取代警告。

**P2-4　關機 POST 的回應遺失時，頁面顯示「無法關機」，取消按鈕不會出現**

- 位置：`device.js:877-885`，搭配 `scheduleWake`（`:600-603`）。
- 情境：伺服器已建立任務、桌機開始倒數，但回應沒回到瀏覽器。例如手機切換網路，或 Tailscale 短暫中斷。
- 後果：
  - `shutdownTask` 沒有更新，所以不會開始 2 秒的輪詢。
  - 畫面先顯示「無法關機：Failed to fetch」，10 秒後變回待命說明，「取消關機」一直隱藏。
  - 要等 60 秒的定時更新才會發現任務，那時取消時間早就過了。
  - 結果是使用者以為沒關，設備卻關了。睡眠與喚醒的 POST 也有同樣的寫法。
- 驗證：已重現。
- 建議修法：三個電源 POST 失敗時都呼叫 `loadWake()`（abort 已經這樣做），錯誤文字改成「結果不明，正在確認」。

**P3-13　`loadWake` 沒有先後順序保護，較舊的回應會蓋掉新任務並停掉輪詢**

- 位置：`device.js:606-626`。
- 情境：頁面剛載入時 Pi 很慢，在第一個 `/api/tasks` 回來之前按了「關機」。
- 後果：舊回應晚到，把 `shutdownTask` 蓋回 `null`，並取消 2 秒輪詢。取消按鈕最多消失 60 秒。
- 驗證：已重現。
- 建議修法：比照 `loadSlow` 用 token，只採用最後送出的那次回應。

**P3-14　電源介面的狀態邏輯沒有放進 `pure.js`，也沒有測試**

- 違反 `CLAUDE.md` 規則 5。
- 位置：`device.js:789-824` 的 `shutdownUnsure`、`secondsUntil`、`shutdownText`，`:687`、`:837` 的忙碌判斷，`tasks.js:12-19`。
- 上面兩個 P2 都出在這段沒有測試的邏輯。
- 其他沒有測試的純函式：`statusReason`、`formatGb`、`formatTemp`、`totalWritten`、`formatSize`、`mountLabel`。
- 建議修法：把這些函式搬到 `pure.js`，並補上各階段的測試，包括「等待確認＋錯誤」。

**P3-15　任務頁把進行中的睡眠、關機、等待確認都寫成「等待設備上線…」**

- 位置：`static/js/tasks.js:13`。
- 建議修法：依 `action` 與 `status` 給出不同文字。等待確認時提示「請到設備頁決定」。

**P3-16　電源按鈕的互斥不對稱**

- 位置：`device.js:573`、`:837`。
- 情境：睡眠或關機進行中時，「喚醒」仍可按。睡眠的 POST 還沒回來時，「關機」仍可按。
- 後果：伺服器的 `TaskGuard` 會回 409，不會出事，只是介面和伺服器規則不一致。
- 建議修法：三個按鈕共用同一條忙碌判斷，放在 `pure.js`。

**P3-17　設備頁的 `getJson`、`postPower` 與 `overview.js` 的請求沒有逾時；控制通道檢查的時間用本機時鐘**

- 位置：`device.js:372-376, 860-865, 746-748`、`overview.js:224-228`。
- 上次的 P2-22 只修了 `core.js` 的主輪詢。
- 建議修法：一律加上 `timeoutSignal(...)`，時間改用 `serverNow()`。

**P3-18　趨勢圖的設備按鈕在改名後不更新；測試檔開頭的執行說明在 Node 24 無效**

- 位置：`overview.js:177-188`、`server/tests_js/pure.test.mjs:1`。
- 測試檔註解寫 `node --test server/tests_js`，應改成 `*.test.mjs`。CI 與 `CLAUDE.md` 寫的是正確的。

**P3-19（伺服器端）　等待確認期間不再探測設備**

- 位置：`core/power.py:776-785`。這段只等 abort 或 force 訊號。
- 情境：使用者在桌機上自己關掉擋住的程式，讓桌機完成關機。
- 後果：Dashboard 仍顯示「被程式阻擋」，最多 300 秒，最後以「沒有在時限內收到確認，已放棄。設備仍在運作」結束。實際上設備已經關機。
- 驗證：推論。
- 建議修法：等待確認期間也照常探測，離線時就以「設備已關機」結束。可以和 P2-1 一起改。

### 檢查過、確認沒問題

- **CSP**：
  - 模板、JS、CSS 都沒有 inline `<script>`、`<style>`、`style=""`、`on*=`、外部資源或 `@import`。
  - 樣式一律透過 `element.style.x` 設定。
  - `[hidden]` 有 `!important`，帶 class 的按鈕也能真正隱藏。
- **沒有把字串當 HTML 解析的寫法**：
  - 程式中沒有 `innerHTML`、`outerHTML`、`insertAdjacentHTML`、`document.write`、`DOMParser`、`eval`。
  - 實測：設備名稱 `PC<img src=x onerror=...>`、hostname `host<b>x</b>` 都只以文字顯示。
  - Jinja 唯一的 `|safe` 是常數 SVG。
- **CSRF 標頭**：所有變更請求都帶 `X-DeviceHub-Request: 1`，已實測請求標頭。
- **強制關機的二次確認**：
  - 唯一的送出路徑在 `window.confirm` 之後，有 `forceSending` 防連點，伺服器對第二次請求回 409。
  - 按鈕只在等待確認時顯示。
- **倒數顯示**：
  - 300 秒倒數用 `phase_until` 和伺服器時間計算，實測正確遞減。
  - 各階段的文字與取消按鈕顯示邏輯正確。
  - SSH 逾時後，取消按鈕保留 30 秒。
- **上次修過的項目都沒有退化**：就地更新、主輪詢逾時、喚醒按鈕、錯誤訊息消失、Token 防連點、備份輪詢、伺服器時間。

### 需要實機確認

- 桌機的 `shutdown /t 20` 隱含 `/f`，所以等待確認與強制關機的介面在實機上可能永遠到不了。P2-3 只在測試頁驗證過。
- 手機上的 `window.confirm`、`prompt`（iOS 主畫面模式），以及圖表的觸控行為。

---

## 區塊 8：測試品質與覆蓋

子代理（Opus 5.5）審查。沒有安裝 pytest-cov，改用 scratchpad 裡自己寫的 `sys.monitoring` 外掛量行覆蓋率。突變測試都在 repo 的複本上做。

- 重跑：整套 2 次，每次 823 通過、6 跳過。時間敏感的 12 個測試檔各跑 5 次，每次 284 通過。當時其他審查者也在跑測試，機器負載偏高，仍然**沒有任何間歇失敗**。
- 行覆蓋率：`core/power.py` 95.3%、`taskguard.py` 95.7%、`api/tasks.py` 99.2%、`powerlogic.py` 98.2%。

結果摘要：0 個 P1、5 個 P2、6 個新的 P3（其餘與區塊 1、5 重複）

### 發現

**P2-13　關機第二階段（過了取消時間才離線）在實機上是主要的成功路徑，卻沒有任何測試走到**

- 位置：`core/power.py:769-772`。
- 實機上可取消時間是 17 秒，但 `/t 20`，所以桌機通常在第二階段才離線。假 SSH 一送出 `shutdown` 就讓設備斷線，所以 829 個測試都在第一階段就結束了。
- 驗證：已重現（行覆蓋率）。把第 772 行改成失敗，所有測試照樣通過。
- 建議：用 `network.script` 讓設備撐過第一階段，再測成功，以及在 `waiting` 階段取消。

**P2-14　強制關機進行中按「取消關機」，畫面說已取消，任務卻記成失敗**

- 位置：`power.py:473-480, 788-797`、`device.js:832`。
- 情境：
  - forcing 階段時取消按鈕仍然顯示，`abort()` 也會送出訊號。
  - 但強制關機那段的 `_wait_offline` 沒有在聽取消。
  - `shutdown-force` 是 `/s /f /t 3`，所以 3 秒內送出的取消在實機上真的會生效。
- 後果：使用者看到「已取消關機」，任務卻等滿 45 秒後記成「強制關機已送出，但設備仍在回應」。
- 驗證：已重現（假 SSH）。
- 建議：二選一，並補測試。
  - forcing 階段的等待也聽取消，記為 `cancelled`。
  - forcing 期間拒絕取消，前端隱藏按鈕。

**P2-15　SSH 逾時後有沒有真的結束子程序，沒有測試看得出來**

- 位置：`power.py:270-274`、`test_power.py:458-468`。
- 驗證：已重現。拿掉 `await _kill(proc)`，測試照樣通過。在 Windows 上，這個測試殺到的是 `.cmd` 包裝的 cmd.exe，不是真正的子程序。
- 建議：假 SSH 把 PID 寫進檔案，逾時後斷言那個程序已經結束。

**P2-16　強制關機確認的競態只靠 `_create_lock` 防，拿掉鎖測試照樣通過**

- 位置：`power.py:530, 717`、`test_shutdown.py:377-391`。
- 驗證：已重現。分別拿掉兩處的鎖，測試全過。
- 推論：沒有這把鎖就可能遺失更新。使用者拿到 202 與「強制關機」的操作紀錄，任務卻被記成逾時。這個後果沒有實際跑出來。
- 建議：用 monkeypatch 讓 `_forced_confirmed` 讀完後暫停，另一個執行緒同時呼叫 `_accept_force`，斷言兩者只有一個成立。

**P2-17　`powerctl.ps1` 與伺服器之間的協定只有一半有測試**

- 位置：`test_power.py:506`。這個測試是拿 `ACTIONS` 跟寫死的集合比，**沒有讀** `powerctl.ps1`，名稱說的比它實際檢查的多。
- 取消的協定（`exit 2` 加 `nothing pending`、`ping` 回 `ok`）也沒有測試把腳本和 `interpret_abort` 綁在一起。只要改了腳本的文字，伺服器就會把「沒有待處理」讀成失敗。
- 驗證：推論。
- 建議：用靜態測試解析腳本的 `switch` 標籤與這兩段輸出。

**P3-32　`ResourceWarning` 的真正來源（更正區塊 1 的 P3-3 說明）**

- 這個警告是 `test_the_runner_gives_up_on_a_hanging_ssh` 產生的，被 GC 延後算到下一個測試。
- Windows 上的假 SSH 是 `.cmd`，`kill` 只殺到 cmd.exe，python 孫程序還握著 pipe。
- 這是 Windows 上的測試假象，不代表正式環境有洩漏。區塊 1 的 P3-3（`CancelledError` 時不結束 ssh）仍然成立，但影響小：正式環境由 systemd 停止服務時會收掉整個 cgroup。

**P3-33　flush 失敗後放回記憶體的兩個細節沒有測試**

- 位置：`core/state.py:573-578`。
- 拿掉 Token 使用時間的放回、把狀態變化的先後順序顛倒，這兩種突變測試都照樣通過。

**P3-34　restore 前刪除舊 `-wal`／`-shm` 的那一步沒有測試保護**

- 位置：`cli.py:438-439`。
- 只在「損壞的資料庫旁邊有 `-wal`」時才有作用，但現有測試沒有放 `-wal`。

**P3-35　`Sec-Fetch-Site: same-site` 沒有反例測試**

- 位置：`core/auth.py:224`。
- 測試只送過 `cross-site`。同一個 tailnet 的其他 `*.ts.net` 主機可能被瀏覽器視為 same-site。目前的程式會正確回 403。

**P3-36　`test_cli.py` 的 helper 建了 engine 卻沒有 dispose**

- 開啟 `ResourceWarning` 時出現 16 個「unclosed database」。只是測試端的問題。

**P3-37　「已關閉的任務絕不強制關機」的測試靠固定的 `time.sleep(0.6)`**

- 位置：`test_shutdown.py:432`。
- 機器負載高時，可能還沒走到判斷點就斷言，測試會空轉通過。
- 建議：改成等 runner 結束後再斷言。

### 覆蓋缺口（依重要性）

1. `power.py:770, 772`：第二階段（P2-13）。
2. `power.py:581-589`、`wake.py:205-213`：runner 發生例外時記為 `internal_error`。
3. 鎖與競態（P2-16）；強制關機中取消（P2-14）；沒有執行者的確認（P3-1）；任務進行中修改設定（P2-2）。
4. `_kill` 的分支，以及 `CancelledError`（P3-3）。
5. 睡眠與關機之前由 `close_abandoned` 關掉逾期任務（只有喚醒測過）。
6. `_set_phase` 寫入失敗、任務途中被刪除、`taskguard` 停止時放棄重試。
7. remote 設備的 `control_host`、沒有位址、沒有金鑰。
8. CLI 的 `--power-control`、`--ssh-user`；資料庫忙碌時拒絕 restore。
9. 無效的 `Content-Length` 回 400。
10. `taskguard.ACTION_LABEL` 的 `"shutdown_force"` 沒有任何任務用到。

### 檢查過、確認沒問題

- **沒有間歇失敗的測試**：
  - 輪詢都有上限。
  - 搶埠的寫法安全。
  - 固定時鐘的寫法正確。
  - 沒有依賴執行順序的測試。
- **多數關鍵測試夠強**，以下突變都會被抓到：
  - argv 拿掉 `BatchMode`、主機以 `-` 開頭、白名單外的動作
  - stderr 外洩
  - 控制通道檢查回顯非 ok 的輸出
  - 已關閉的任務被強制關機
  - 「沒有待處理」也送出取消訊號
  - force 接受執行中的任務
  - 路由拿掉 CSRF
  - flush 部分重試時遺失資料
  - restore 遺失 `-wal`、備份不含 `-wal` 內容

---

## 區塊 9：文件與規劃書一致性

子代理（Opus 5.5）審查。README.md 以磁碟上未 commit 的版本為準。主對話已確認 P1-1 的文字在 `device.js:871`，並用 `git check-ignore` 確認 P2-8。

結果摘要：1 個 P1、5 個 P2、10 個 P3

### 發現

**P1-1　按下「關機」前的確認視窗，仍承諾「程式會擋住關機、會再問你要不要強制」**

- 位置：`static/js/device.js:870-872`。
- 寫的：「有未存檔資料的程式可能會擋住關機，那時會再問你要不要強制關機。」
- 實際：`powerctl.ps1` 送的是 `shutdown /s /t 20`，隱含 `/f`，倒數結束就直接關閉程式。這個行為已在 2026-12-01 決定接受。
- 後果：這是使用者按下關機前唯一會看到的文字。它讓人以為未存檔的資料有保護，實際上 20 秒後資料就沒了。照本次的分級，誤導操作者造成資料遺失的文字屬於 P1。
- 建議：改成「設備會先倒數 20 秒，倒數中可以取消。倒數結束後會直接關閉所有程式，未存檔的資料會遺失，請先存檔。」可以和 P2-1 的 `BLOCKED_MESSAGE` 一起改。

**P2-7　疑難排解表的啟動錯誤訊息已過時**

- 位置：`docs/deployment.md:510`。
- 文件寫的是 `DEVICEHUB_DEV_USER is set while DEVICEHUB_HOST is not a loopback address`，處理方式是清空 DEV_USER。
- 實際：只要 `DEVICEHUB_HOST` 不是 loopback 就拒絕啟動，訊息是 `... is not a loopback address`（`config.py:178-194`）。照表清空 DEV_USER，服務仍然起不來。
- 建議：處理方式改成把 `DEVICEHUB_HOST` 改回 `127.0.0.1`。另外補一列：DEV_USER 誤設在 Pi 上時，經過 `tailscale serve` 的請求會回 401。

**P2-8　`.gitignore` 沒有涵蓋升級前快照與 `known_hosts`**

- 位置：`docs/deployment.md:271`、`README.md:215` 都說 `server/data/` 不會進 git；`.gitignore:20-27`。
- 實際：`server/data/devicehub.db.before-upgrade-0010`、`.before-upgrade.tmp`、`server/data/ssh/known_hosts` 都沒有被忽略。快照是完整的資料庫，含 Token 雜湊與操作紀錄，執行 `git add -A` 就會被 commit 進去。
- 驗證：已重現（`git check-ignore`）。目前工作目錄裡沒有這些檔案。
- 建議：`.gitignore` 直接忽略 `server/data/`，或加上 `*.db.before-upgrade*`。

**P2-9　「0.6.0 穩定化、沒有新功能」無法從目前的 `main` 發版**

- 位置：`DeviceHub_Plan.md:1462, 1482, 1494`、`README.md:9`、`CHANGELOG.md:70`。
- 實際：`main` 已經包含 0.7.0 的全部程式，`PUT` 也多了兩個必填欄位。照規劃書在 main 跳 0.6.0 並更新 Pi，0.7.0 會一起部署。電源功能沒設金鑰時預設關閉，但「沒有新功能」這句不成立。
- 建議：二選一。
  - 寫明 0.6.0 包含預設關閉的 0.7.0 程式。
  - 從 `3757846` 切出 0.6.0。

**P2-10　`report-outline.md` 寫「沒有身分時回 403」，實際是 401**

- 位置：`docs/report-outline.md:95`。
- 實際：沒有身分回 401，不在允許清單回 403，缺 CSRF 標頭回 403。設了 `DEV_USER` 時，沒有身分的請求會直接通過，所以截圖要在沒設 `DEV_USER` 的環境拍。

**P2-11　`report-outline.md` 的本機執行步驟與功能描述有誤導**

- 位置：`docs/report-outline.md:173-180, 188`。
- 執行步驟：照 README 的範例（remote 加 Tailscale 名稱）再加 `--probe-port`，探測目標解析不到，狀態會變成「部分異常」。這是推論。可行的完整指令是 `uv run devicehub-admin add-device MY-PC --type desktop --location home --lan-ip 127.0.0.1 --probe-port 8000`。
- 功能描述：「還原演練」被列為已有的特色，但 Pi 上的還原演練還沒勾。

**P3-25　其他還在描述「可被程式擋住的優雅關機」的地方**

- `DeviceHub_Plan.md:558-563`（6.2 表格、秒數「在設定檔中」）、`:1547`（完成標準）、`:1655`。
- `powerctl.ps1:14, 142`。
- `.env.example:98-100`。
- `BLOCKED_MESSAGE` 與 `device.js:810`（見 P2-1）。

**P3-26　`report-outline.md` 的數字已過時**

- 測試數「約 680 個」應為 829 個，另有 JS 51 個。
- 「連續失敗 3 次」只適用於 TCP 探測，心跳是 90 秒逾時。
- 「歷史圖表 1 小時到數天」實際上最長 1 年。
- 0.7.0 被寫成未來工作，其實程式已完成，等待實機驗收。

**P3-27　其他文件小問題**

- `deployment.md:290`：取消關機的結果寫成四種，實際有五種（另有「設備無回應」）。
- `deployment.md:297`：在 Pi 上用 `uv run devicehub-admin`，同一份文件其他地方都用 `.venv/bin/devicehub-admin`。前者可能把 dev 群組裝進 `.venv`，這點是推論。
- `deployment.md:144`：`set-device` 的必填說明漏了 `--power-control`、`--ssh-user`。
- `deployment.md:261`：`ssh-keyscan` 寫死 `192.168.0.123`。實際上要和設備設定的位址完全相同，否則主機金鑰檢查會失敗。`.105`／`.106` 哪一個才對仍未釐清。
- `README.md:61`、`templates/tasks.html:28`：仍說電源操作不在伺服器上。
- `DeviceHub_Plan.md:997-1008`（9.7 `tasks` 欄位）沒有跟上實作：action 的種類、`probe_offline`、`ssh_timeout`、`parent_task_id` 沒用到。
- `DeviceHub_Plan.md:1536` 的沙箱待辦列了已經做好的 `NoNewPrivileges`、`PrivateTmp`。unit 檔的 `MemoryMax` 註解沒提到 Pi 要先開啟 memory cgroup。
- 規劃書的版本紀錄停在 2.0（2026-11-17）。CHANGELOG「未發版」的開頭沒提到第三優先修復與 0.7.0。
- `agents/windows/devicehub_agent/main.py:3-5` 的 docstring 已過時（區塊 6 轉來）。

### 檢查過、確認沒問題

- **`CLAUDE.md`**：
  - 「Alembic 目前到 0011」是正確的。
  - `invalid agent token` 的位置與測試都正確。
  - CI 的描述與 `ci.yml` 一致。
  - 檔案編碼都正確。
- **`.env.example`**：涵蓋 `Settings` 的每個欄位（只少了測試用的 `rollup_on_start`），預設值都是安全的那一邊。`agents/windows/.env.example` 與 `AgentSettings` 一致。
- **CLI**：`devicehub-admin` 的實際旗標與 README、`deployment.md` 相符。
- **預設值**：保留期限、備份、喚醒、電源各項秒數都與程式相符。
- **`report-outline.md`**：狀態矩陣、四段除錯故事、「九個區塊」都正確。
- **2026-12-01 的關機決定**：`deployment.md` 第 9 節、CHANGELOG 0.7.0、規劃書 14.2、14.3 都已經與它一致。
- **規劃書 14.3**：打勾的項目抽查都有實作。

### 需要實機確認

- `report-outline.md` 說「已在乾淨環境驗證過（2026-11-30）」。交件前照修正後的指令再跑一次。
- 桌機關機過程中（例如正在安裝 Windows Update），port 22 是否可能在約 77 秒後仍連得上。若會，伺服器會誤判為「被程式阻擋」並提供強制關機（見 P2-1）。

---

## 區塊 10：power_bot（舊）

結果摘要：0 個 P1、0 個 P2、1 個 P3（其餘等 0.8.x）

- **相容性**：0.7.0 對 `powerctl.ps1` 只改了註解：
  - 白名單、`$ShutdownGraceSeconds = 20`、abort 的結束碼（0／2／1）都沒變。
  - `bot.py` 的 `SHUTDOWN_GRACE`、`ABORT_WINDOW` 與伺服器端一致。
  - Pi 上正在跑的 Bot 不受 0.7.0 影響。

**P3-6　Bot 與 DeviceHub 是兩個互不知道的控制端**

- 情境：`TaskGuard` 只管 DeviceHub 自己的任務。從 Discord 執行 `/shutdown` 或 `/abort`，DeviceHub 不知道。
- 後果：
  - 兩邊同時下關機時，第二個 `shutdown /s` 會因為「已有關機排程」失敗，回報「SSH 執行失敗」。
  - 用 Discord 取消 DeviceHub 發起的關機，會讓 DeviceHub 的任務走進 P2-1 的「等待確認」。
- 驗證：推論。
- 建議：0.8.x 讓 Bot 改成呼叫 DeviceHub API 的薄殼，就會自然解決。在那之前，避免兩邊同時操作同一台。

其餘 power_bot 的問題，依上次審查的定案，等 0.8.x 重寫時一併處理，這次不展開。
