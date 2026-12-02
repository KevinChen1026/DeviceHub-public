# DeviceHub 0.7.0 程式碼審查報告（2026-12，合併版）

審查日期：2026-12-01　對象：`main` @ `f774577`（含 README.md 未 commit 的修改）

這份是兩份獨立審查的合併結果，詳細證據與重現步驟見原始報告：

- **Claude**：`docs/code-review-2026-12-claude.md`。10 個區塊，Opus 5.5 主對話加 7 個子代理。原編號寫作 `C-P2-1`。
- **Gemini**：`docs/code-review-gemini-2026-12.md`。8 個區塊加交叉驗證。原編號寫作 `G-M1`。
- 比對過程：`docs/code-review-2026-12-compare.md`。比對檔的批次是草稿，以本文件為準。

合併原則：

- 兩邊都找到的合為一項。
- 嚴重度依本專案的 P1／P2／P3 分級重新校準，Gemini 的高、中、低不直接對應。
- 只有一邊找到的，標出來源與驗證狀態。比對時主對話另外確認過的，標「比對時已驗證」。
- 編號依本文件順序連號，可直接當修復追蹤表；原始編號寫在每項的來源。

**分級**

- **P1**：會靜默遺失資料、突破安全邊界、壞了不會自己好也不留線索，或非預期地關掉或沒關掉設備。也包括會讓操作者因此遺失資料的錯誤文字。
- **P2**：功能錯誤，或會誤導使用者、操作者的狀態與文件。正式發布的元件上的權限缺口也列在這級。
- **P3**：低嚴重度、縱深防禦、維護性。標「記註即可」的項目不必修，知道就好。

## 基準

兩邊在 Windows 上的結果一致：

- pytest 829 個，823 通過、6 跳過。跳過的是 Linux 專用的 tzset 與 symlink 測試。
- `ruff check`、`ruff format --check` 通過。
- JS 51 個測試全過。
- 有一個 `ResourceWarning`，是 Windows 上假 SSH 用 `.cmd` 包裝造成的測試假象，不是正式環境的洩漏（P3-54）。
- Claude 另外把時間敏感的測試檔重跑 5 次，沒有任何間歇失敗。
- git 歷史（`b46cda4..HEAD`）沒有機密。

## 總評

沒有找到 tailnet 上未授權者能使用的路徑，也沒有可利用的 XSS 或命令注入。SSH 白名單、參數陣列、forced command 雙重把關都正確。上次（2026-11）修過的第一、二優先項目主體都沒有退化，但其中幾項留有邊角（見文末的覆核表）。

合計 **1 個 P1、19 個 P2、63 個 P3**。問題集中在五處：

1. **0.7.0 關機流程的邊角**：
   - 「等待確認」「強制關機中」「設定在任務中被改」「取消與強制同時送出」這幾個狀態下，伺服器、介面與桌機三方的認知會不一致。
   - 根本原因是 2026-12-01 已決定接受 `shutdown /t 20` 隱含 `/f`，「程式擋住關機」在桌機上已不會發生，但流程、訊息與確認視窗仍以它為前提。
   - 實機上主要的成功路徑（過了取消時間才離線）沒有測試走到。
2. **停止服務與升級的可靠性**：
   - 有長請求在跑時停止服務，會跳過清理被 SIGKILL。
   - 升級一直失敗時，每次重啟都整檔重寫 SD 卡。
3. **0.8.0 之前要先處理的狀態判斷**：自己關掉的設備會先顯示「部分異常」約一分鐘。
4. **Windows 安裝程式**：從未執行過，資料夾的安全檢查有缺口，CI 也沒有編譯它。
5. **文件**：
   - 0.6.0 能否從目前的 `main` 發版需要決定。
   - CHANGELOG 自相矛盾。
   - `.gitignore` 沒有涵蓋升級前快照。
   - `report-outline.md` 有幾處與實作不符，交給老師前要改。

## 建議的修復順序

| 批次 | 內容 | 時機 |
|---|---|---|
| A　關機流程 | P1-1、P2-1～P2-8；P3-1～P3-13（伺服器端與 0.7.0 前端） | 實機驗收 0.7.0 之前 |
| B　交件文件 | P2-17、P2-18、P3-59 | 交報告之前 |
| C　部署與升級 | P2-10～P2-12、P2-14～P2-16；P3-22～P3-25、P3-35 | 下一次更新 Pi 之前（P2-15 先決定） |
| D　0.8.0 前置 | P2-9；P3-16～P3-18 | 開始 0.8.0 之前 |
| E　Windows | P2-13、P2-19；P3-41～P3-50。其中 **P2-19、P3-41、P3-50 發布前必修** | 安裝程式實測之前 |
| F　其餘 | 其他 P3；P3-30、P3-40 記註即可 | 有空時 |

---

## P1

### P1-1　按下「關機」前的確認視窗，承諾「程式會擋住關機、會再問你要不要強制」

- 來源：C-P1-1、G-M15（兩邊都有）。
- 位置：`server/app/static/js/device.js:870-872`。
- 實際：`powerctl.ps1` 送的是 `shutdown /s /t 20`，隱含 `/f`，倒數結束就直接關閉程式，未存檔的資料會遺失。這是 2026-12-01 已定案接受的行為。
- 為什麼列 P1：這是不可復原的操作之前唯一會看到的文字，它承諾了不存在的保護。
- 建議：改成「設備會先倒數 20 秒，倒數中可以取消。倒數結束後會直接關閉所有程式，未存檔的資料會遺失，請先存檔。」與 P2-1 的訊息一起改。

---

## P2

### 關機流程

**P2-1　「等待確認」時按取消，桌機回「沒有待處理的關機」，任務不會結束**

- 來源：C-P2-1，已重現。
- 位置：`core/power.py:473-480, 776-779`、`device.js:832-833`。
- 情境：倒數結束後設備仍在回應，例如有人在桌機上或從 Discord 取消了關機，或關機很慢。任務會進入「等待確認」，這時按「取消關機」會得到 `nothing pending`。
- 後果：
  - 任務最多卡 300 秒，期間喚醒、睡眠、關機都回 409。
  - 「強制關機」仍可按。
  - 畫面寫「被程式阻擋（可能有未存檔的檔案）」，會誘導使用者強制關閉一台有人刻意保持開機的電腦。
- 建議：
  - 等待確認時按取消就代表放棄，不論桌機怎麼回應都結束任務，狀態寫 `cancelled`。
  - 訊息改成中性的「倒數結束後設備仍在運作」。
  - 同時處理 P3-3（等待確認期間繼續探測）。

**P2-2　關機倒數或等待確認中修改設備設定，取消會失效或送到別台**

- 來源：C-P2-2，已重現。
- 位置：`api/settings.py:186-223`（PUT 不檢查進行中的任務）、`core/power.py:484-498, 529-536`（每次都重讀設備）。
- 後果：
  - 改成「無電源控制」、停用監控或清掉 SSH 使用者後，取消回 409，桌機照常關機。
  - 改了 `lan_ip` 後，取消送到新位址，任務可能被標成「已取消」，原本那台卻照樣關機。
- 建議：有進行中電源任務時，PUT 拒絕改動電源與位址欄位；abort 和 force 改用任務建立時存下的目標。

**P2-3　同時送出取消與強制關機：回報「已取消」後仍送出強制關機**

- 來源：G-M1，Gemini 已重現；比對時讀碼確認路徑。
- 位置：`core/power.py:452-482, 517-566, 774-791`。
- 情境：等待確認時，`abort()` 的 SSH 往返（1～2 秒）期間，`_accept_force` 仍看到 `awaiting_confirmation` 而接受了強制關機。執行者醒來時取消訊號還沒設，於是送出 `shutdown-force`。
- 後果：使用者被告知「已取消」，操作紀錄也記成取消，桌機卻被強制關閉。需要在約 2 秒內按下兩個相反的按鈕，或開了兩個分頁。
- 建議：取消進行中時拒絕 force；送出 `shutdown-force` 前再檢查一次 abort。

**P2-4　強制關機進行中取消：畫面說已取消，任務記成失敗**

- 來源：C-P2-14、G-M5（兩邊都已重現）。
- 位置：`core/power.py:473-480, 788-797`。
- 後果：`shutdown /s /f /t 3` 的 3 秒內送出取消，在實機上真的會生效，但任務空等 45 秒後記為「強制關機已送出，但設備仍在回應」，設備被鎖 45 秒。
- 建議：forcing 階段的等待也聽取消，記為 `cancelled`；送 force 前先檢查 abort。

**P2-5　等待確認時，強制關機與取消失敗的回覆不會顯示**

- 來源：C-P2-3、G-H2（Claude 已重現）。
- 位置：`device.js:805`。
- 後果：使用者確認了「無法復原」的操作，畫面卻和按之前一樣，無從得知它有沒有送出。
- 建議：等待確認時，把錯誤附加在警告之後，不要用它取代警告。

**P2-6　關機 POST 的回應遺失時，頁面顯示「無法關機」，取消按鈕不出現**

- 來源：C-P2-4，已重現。
- 位置：`device.js:877-885`、`scheduleWake`（`:600-603`）。
- 後果：伺服器已建立任務、桌機開始倒數，但頁面要等 60 秒的定時更新才會發現，那時取消時間已過。睡眠與喚醒有同樣的寫法。
- 建議：三個電源 POST 失敗時都呼叫 `loadWake()`，文字改成「結果不明，正在確認」。

**P2-7　關機第二階段（過了取消時間才離線）是實機主要的成功路徑，沒有測試走到**

- 來源：C-P2-13、G-L23（兩邊都有）。
- 位置：`core/power.py:769-772`、`tests/power_fakes.py:77-85`。
- 驗證：行覆蓋率確認沒有任何測試執行到第 770、772 行；把第 772 行改成失敗，所有測試照樣通過。
- 建議：讓假設備撐過第一階段，測成功，也測在 `waiting` 階段取消。

**P2-8　關鍵防線拿掉之後測試照樣通過**

- 來源：C-P2-15～C-P2-17，突變測試；G-M3 也指出取消與逾時的測試不足。
- 拿掉以下任一項，測試全過：
  - `_kill(proc)`
  - `_accept_force` 與 `_forced_confirmed` 的鎖
  - `powerctl.ps1` 協定與伺服器的對照：`test_the_whitelist_is_exactly_what_powerctl_knows` 實際上沒有讀腳本
- 建議：
  - 假 SSH 把 PID 寫進檔案，逾時後斷言該程序已結束。
  - 用確定性的並行測試驗證強制確認的鎖。
  - 用靜態測試解析腳本的 `switch` 標籤與 `nothing pending`／`exit 2`。

### 狀態判斷

**P2-9　自己下的睡眠或關機成功後，設備先顯示「部分異常」約一分鐘，喚醒時再出現一次**

- 來源：C-P2-5，已重現。
- 位置：`core/status.py:53-55`、`core/state.py:316-322`、`core/power.py:665-666, 761-772`。
- 原因：探測失敗約 45 秒就成立，Agent 逾時要 90 秒，中間這段落在「Agent 正常、探測失敗＝部分異常」。電源任務明明知道是自己關的，卻沒有通知 `StateStore`。
- 後果：
  - 任務寫「已進入睡眠」，同一頁卻顯示「部分異常」。
  - 每一輪睡眠加喚醒多出 2 筆假的歷程。
  - 0.8.0 的事件通知會在每次正常關機時誤報。
- 建議：電源任務以 `probe_offline` 成功時，通知 store「刻意關閉」，在下一筆心跳或探測成功之前直接判為離線。

### 停止服務、升級與儲存庫

**P2-10　停止服務時沒有時限，有長請求在跑就會跳過清理被 SIGKILL**

- 來源：G-H1、G-M6，Gemini 已重現；比對時確認 `main.py:192, 238-247`。
- 原因：
  - `uvicorn.run()` 沒有設 `timeout_graceful_shutdown`，會等進行中的請求結束才進入 lifespan 清理。例如「立即備份」遇到卡住的 NAS，最多 120 秒。
  - `shutdown_default_executor()` 沒有逾時，讓 `BACKUP_STOP_WAIT_S=10` 形同失效。
- 後果：systemd 在 20 秒後 SIGKILL，記憶體中最多 60 秒的指標與狀態變化遺失，鎖也沒有釋放。
- 建議：`timeout_graceful_shutdown` 設約 3 秒，`shutdown_default_executor(timeout=5)`，確保最後的 flush 一定會跑。

**P2-11　migration 一直失敗時，每次重啟都整檔重寫一次到 microSD**

- 來源：C-P2-12，Windows 上已重現。
- 位置：`database.py:132-168`。
- 原因：判斷能不能沿用快照前，唯讀連線已經建出一個空的 `-wal`，它的 mtime 永遠是當下，所以「沿用快照」永遠不成立。
- 後果：systemd 每 5 秒重啟，每次完整複製資料庫並 `fsync`。
- 建議：在開任何連線前先取 mtime，或忽略大小為 0 的 `-wal`。同一個函式的 P3-23 一起改。

**P2-12　`.gitignore` 沒有涵蓋升級前快照與 `known_hosts`**

- 來源：C-P2-8、G-M29（兩邊都已用 `git check-ignore` 確認）。
- 後果：升級前快照是完整的資料庫，含 Token 雜湊與操作紀錄，執行 `git add -A` 就會進 git。這也與之後公開 repo 的計畫衝突。
- 建議：直接忽略 `server/data/`。

### Windows

**P2-13　舊的 PowerShell 安裝腳本沿用他人建立的 `C:\ProgramData\DeviceHub`，不檢查擁有者**

- 來源：C-P2-6，推論；比對時確認 `install-agent.ps1:376-390`。Gemini 的 G-L22 指出同一腳本的其他競態。
- 後果：多帳號電腦上，非管理員可以先建好資料夾，事後以擁有者身分改回權限，在 site-packages 放 `.pth`，以 SYSTEM 身分執行，並讀到 Token。這違反 `CLAUDE.md` 規則 7。
- 建議：既然 WPF 安裝程式是正式路徑，直接移除舊腳本並更新文件；或比照 `Core.cs` 檢查擁有者並拿掉 Users 的權限。

**P2-19　WPF 安裝程式的 `DataFolder.Problem()` 偵測不到懸空 junction，也沒有檢查一般帳號的寫入與讀取權限**

- 來源：G-M21，推論。Gemini 想用 `mklink /J` 驗證，被唯讀沙箱擋下。
- 位置：`deploy/windows/setup/Core.cs:441-499, 512-540`。
- 情境：
  - `Problem()` 先用會跟隨 reparse point 的 `Directory.Exists` 判斷。指向不存在目標的 junction 會回 `false`，於是直接回傳「沒問題」，`Native.Inspect` 根本不會執行。
  - `Check()` 只檢查 `agent.env` 的改權限，沒有檢查 `DataDir`、`LogDir` 是否允許一般帳號寫入，也沒有檢查 `agent.env` 是否允許一般帳號讀取。
- 後果：和 P2-13 同類，發生在多帳號電腦上：安裝程式可能寫進非管理員控制的位置，或留下可被一般帳號讀取的 Token。
- 為什麼列 P2：WPF 安裝程式是要正式發布的那一個。舊腳本的同類問題已列 P2-13，這裡比照。
- 建議：`Problem()` 直接用 `Native.Inspect` 檢查，並處理「不存在」的情況；`Check()` 對資料夾拒絕非信任 SID 的寫入權限，對 `agent.env` 拒絕非信任 SID 的讀取與寫入權限。實測時用 `mklink /J` 驗證。

### 文件

**P2-14　疑難排解表的啟動錯誤訊息過時，照做也修不好**

- 來源：C-P2-7、G-M28。
- 位置：`docs/deployment.md:510`。
- 實際：只要 `DEVICEHUB_HOST` 不是 loopback 就拒絕啟動，清空 DEV_USER 沒有用。
- 建議：處理方式改成把 `DEVICEHUB_HOST` 改回 `127.0.0.1`。

**P2-15　README、CHANGELOG、規劃書對 0.6.0／0.7.0 的發版邊界互相矛盾（需要決定）**

- 來源：C-P2-9、G-M26、G-M31。
- 實際：`main` 已經包含 0.7.0 的全部程式，而且 PUT 多了必填欄位。規劃書寫「0.6.0 沒有新功能，從 main 跳號」，這不成立。
- 建議：二選一。
  - 寫明 0.6.0 會包含預設關閉的 0.7.0 程式。
  - 從 `3757846` 切出 0.6.0。

  CHANGELOG 的「未發版」也要能對應拆成兩版。
- **已定案並修正（2026-12-02）**：採第一案。0.6.0 從 `main` 發版，包含 0.7.0 的程式但不啟用（Pi 不設 `DEVICEHUB_SSH_KEY_PATH`，設備的電源控制維持「無」），0.7.0 在實機驗收後啟用。規劃書 2.1（第 14 節開頭、14.2、14.3、第 20 節）、CHANGELOG「未發版」開頭與 README 已同步。不切分支的理由是 repo 只用 `main`，且這次的修復得兩邊各改一次。

**P2-16　CHANGELOG 對 `PUT /api/settings/devices/{id}` 前後矛盾**

- 來源：G-M27；比對時已驗證。
- 一處寫「省略的欄位會被重設為預設值」，實際上缺欄位會回 422（`DeviceSettingsReplace`）。
- 建議：刪掉舊的那句。

**P2-17　`report-outline.md` 寫「沒有身分時回 403」，實際是 401**

- 來源：C-P2-10。Gemini 沒有審未追蹤的檔案。
- 實際：沒有身分回 401，不在允許清單回 403，缺 CSRF 標頭回 403。截圖要在沒設 `DEV_USER` 的環境拍。

**P2-18　`report-outline.md` 的本機執行步驟與功能描述有誤導**

- 來源：C-P2-11。
- 可行的完整指令：`uv run devicehub-admin add-device MY-PC --type desktop --location home --lan-ip 127.0.0.1 --probe-port 8000`。
- 「還原演練」被列為已有的特色，但實機演練還沒做。

---

## P3

來源：C＝Claude，G＝Gemini，兩者都有就寫兩個。詳細內容見原始報告。

### 電源操作（伺服器端，批次 A）

- **P3-1**：任務收尾的邊角。C-P3-1、G-L1、G-L3。
  - `_accept_force` 不檢查任務是否還有執行者、是否已過期限。
  - 任務被外部關閉為 `interrupted` 後，仍會被 `_write_outcome` 覆寫。
  - 提前結束但結果寫入失敗的任務，仍要等到 `deadline_at` 才會被關掉。
  - `_wait_any` 沒有 await 已取消的 waiter；deadline 的估算偏緊。
- **P3-2**：取消時 `ssh` 子程序不會被收掉；stdout/stderr 沒有上限，寫入 log 也沒截斷。C-P3-3、G-M3。
- **P3-3**：等待確認期間不再探測，設備其實已關機仍顯示「被程式阻擋」最多 300 秒。C-P3-19。
- **P3-4**：`to_thread` 期間協程被取消，資料庫與執行者脫鉤。實際上多半只在停止服務時發生。G-M2。
- **P3-5**：刪除設備沒有拿 `TaskGuard.lock`，與建立任務同時發生時會回 500，或刪除後仍送出 WoL／SSH。G-M4。
- **P3-6**：IPv6 zone ID 可以接任意字元：
  - 可帶 `\x00` 讓 ssh 啟動時回 500。
  - 可帶 `@` 改變 ssh 連線目標。
  - 可帶換行偽造 log。
  - `lan_ip` 沒有長度上限。
  - `SSH_USER`、`_LABEL`、`_MAC` 用 `$` 而不是 `\Z`。
  - `::ffff:255.255.255.255` 可以通過廣播檢查。
  - `wol_broadcast` 接受 `0.0.0.0` 與群播位址。

  C-P3-9、G-M13、G-L2。
- **P3-7**：Bot 與 DeviceHub 是兩個互不知道的控制端，0.8.x 改成薄殼後就會解決。C-P3-6。
- **P3-8**：`powerctl.ps1:14, 142` 的註解、`bot.py` 的註解與 `/t 20` 定案矛盾；Bot 漏檢迴圈末的 abort 與 ping 的內容。C-P3-4、G-M23。

### 0.7.0 前端（批次 A）

- **P3-9**：`loadWake` 沒有先後順序保護，較舊的回應會蓋掉剛按的關機並停掉輪詢，取消按鈕最多消失 60 秒。C-P3-13、G-M16。
- **P3-10**：電源介面邏輯（`shutdownText`、`shutdownUnsure`、忙碌判斷）沒有放進 `pure.js`，也沒有測試，違反 `CLAUDE.md` 規則 5。P2-5、P2-6 都出在這段。C-P3-14。
- **P3-11**：任務頁把進行中的睡眠、關機、等待確認寫成「等待設備上線…」；`already_offline` 的結果也判錯；空狀態的文字過時。C-P3-15、G-M14。
- **P3-12**：電源按鈕互斥不對稱；`getJson`、`postPower` 沒有逾時；檢查時間用本機時鐘；按鈕換行缺間距；圖表刻度重複。C-P3-16、C-P3-17、G-M16、G-L17。
- **P3-13**：關閉 SSH 電源控制後仍送出隱藏的 `ssh_user`；新欄位缺少中文驗證標籤。G-M17。

### 其餘前端

- **P3-14**：上次已知未修：窄螢幕水平捲動、圖表 tooltip 的觸控。G-M18、G-M19。
- **P3-15**：趨勢圖的按鈕改名後不更新；測試檔開頭的執行說明在 Node 24 無效。C-P3-18。

### 狀態與監控

- **P3-16**：監控週期讀到的 `enabled` 可能是舊的，探測期間切換會留下假歷程，並丟掉 15 秒的心跳。C-P3-20、G-M7。
- **P3-17**：寬限期結束到下一個監控週期之間，最多 15 秒閃回 online。G-M8。
- **P3-18**：狀態歷程固定只取最新 N 筆，超過時圖表開頭的離線陰影會畫錯。C-P3-21。
- **P3-19**：剛註冊、還沒有心跳的設備在重啟後失去寬限期。G-L5。
- **P3-20**：改成 NAS 後殘留 `agent_status`；`SelfMonitor` 與取消「這台是伺服器」同時發生時仍寫入自報狀態。G-L6。
- **P3-21**：`fixed_edges` 在剛好對齊時少一個桶，`day_edges` 在整午夜產生零長度的桶。G-L8，比對時已驗證。

### 備份、還原、資料庫

- **P3-22**：時鐘大幅往前跳時，保留期清理會刪掉最終層的資料（每日彙整、歷程、操作紀錄、任務）。C-P3-28。
- **P3-23**：升級前快照的清理沒有保護剛寫的檔案；`run_migrations` 沒有解析符號連結。與 P2-11 同一個函式。G-M9。
- **P3-24**：備份紀錄寫不進資料庫時，每分鐘重做一次備份，擠掉舊的每日備份。C-P3-29。
- **P3-25**：`restore` 有三個問題，C-P3-30、G-M11：
  - 接受 schema 比程式新的備份。
  - 同一秒執行兩次會覆寫 `before-restore`。
  - 損毀分支沒有設 `0600`，也沒有清 `-wal`／`-shm`。
- **P3-26**：NAS 複本換檔成功後 `prune` 出錯，被記成失敗。G-M12。
- **P3-27**：`copy_backup` 先以預設 umask 寫完暫存檔，才設 `0600`。G-L7。
- **P3-28**：`migrate` 與 `_schema_problem` 遇到損毀的資料庫，沒有攔截 `DatabaseError`。G-L9。
- **P3-29**：`BackupService.due()` 沒有上限，時鐘超前跨日後校回會跳過當天的備份。G-L10。
- **P3-30**：`alembic --sql` 離線模式與 0005、0011 不相容。本專案不用離線模式，**記註即可**。G-L11。

### API、輸入、CLI

- **P3-31**：超過 int64 的 id 讓帶 id 的路由回 500。C-P3-7。
- **P3-32**：lone surrogate 讓 422 變 500。C-P3-8。
- **P3-33**：深度巢狀 JSON（約 2 KB、深度 1000）觸發 `RecursionError`，回 500。只有已登入者能觸發。G-L12，比對時已驗證。Claude 區塊 5 說「回 400/422」是錯的。
- **P3-34**：名稱的 default-ignorable 組合字元，讓看起來相同的名稱可以並存。C-P3-10。
- **P3-35**：CLI 的問題，C-P3-11、G-M24、G-M10：
  - `revoke-token` 傳完整 Token 一定失敗，並把 Token 印到 stderr（批次 C）。
  - `set-device` 的操作紀錄寫死「位址或探測埠」。
  - 名稱區分大小寫。
  - 缺少新旗標的測試；CLI 測試沒有隔離真的 `.env`。
- **P3-36**：`BodySizeLimit` 串流超限的 413 少了 `Connection: close`；沒有拒絕負數的 `Content-Length`。G-L14。
- **P3-37**：撤銷 Token 的 API 有三個問題，G-L13（Gemini 已重現）：
  - 回應遺漏記憶體中的 `last_used_at`。
  - 撤銷後沒有清掉 store 的快取。
  - 用非條件式的 UPDATE，兩個撤銷請求同時送出會寫出兩筆 `token_revoked` 操作紀錄。
- **P3-38**：安裝程式下載在列舉後檔案被換掉時會回 500。G-L15。
- **P3-39**：`ApiToken.name` 最長 70，超過宣告的 64；`DEV_USER` 沒有去空白。G-L16。
- **P3-40**：`TaskOut` 的註解過時，**記註即可**（順手改）。C-P3-12。

### Windows Agent 與安裝程式（批次 E）

安裝程式從未執行過，這些都要在實測時一起確認。

- **P3-41**：更新時看門狗可能重啟 Agent 鎖住檔案，**發布前必修**。C 區塊 6、G-H3。
  - 有「再試一次」可以恢復，但 Inno 覆寫到一半中斷會留下新舊混雜的檔案。
  - 修法只是在 `Agent.Stop()` 先 `schtasks /Change /Disable`。
- **P3-42**：只用 Inno 靜默解除安裝時，排程與 `agent.env` 會殘留。C 區塊 6、G-M22。
- **P3-43**：安裝程式把 401 和 403 都當成 Token 失效，清掉舊 Token。C-P3-22、G-L18。
- **P3-44**：用不含路徑的 `schtasks.exe`、`explorer.exe`；`dwmapi.dll` 沒有指定搜尋路徑。C-P3-23。
- **P3-45**：`agent.env` 先刪再改名，不是原子操作。C-P3-24。
- **P3-46**：`%TEMP%` 落地的執行檔與固定檔名；重複解除安裝會留下看不見的提權程序。C 區塊 6、G-M20。
- **P3-47**：「顯示／隱藏」按鈕會清掉已驗證的狀態。G-L19。
- **P3-48**：`RetryHeartbeatAsync` 遇到例外會永久鎖住關閉按鈕。G-L20。
- **P3-49**：「連線設定」頁固定高度，提示多時會截斷。G-L21。
- **P3-50**：CI 沒有編譯 WPF 安裝程式，**發布前必修**。G-M25。
  - 在 `.github/workflows/ci.yml` 的 Windows job 加一步 `dotnet build deploy/windows/setup/DeviceHubSetup.csproj`，只做編譯檢查，不包 Inno。
  - 目前 C# 的編譯錯誤 CI 完全攔不到；三輪修改都只在本機 build 過。

### 部署與設定

- **P3-51**：systemd 沙箱是 0.7.0 未勾的項目，規劃書的待辦也沒更新。C-P3-5。
- **P3-52**：換行格式的規則互相矛盾。G-M30，比對時已驗證。
  - `.gitattributes:9` 寫 `*.ps1 text eol=crlf`，但 `CLAUDE.md` 的「檔案格式」規定只有 `power_bot/powerctl.ps1` 是 CRLF，其餘文字檔都是 LF。
  - `deploy/windows/*.ps1` 目前在 index 與工作目錄都是 LF。若照 `.gitattributes` 重新 checkout 或 renormalize，它們會變成 CRLF，違反 `CLAUDE.md`。
  - 這台 Windows 的工作目錄有約 20 個應為 LF 的檔案是 CRLF（`core.autocrlf=true`，加上部分檔案在 `.gitattributes` 之前就已 checkout）。index 都是 LF，CI 與 Pi 不受影響。
  - `agents/windows/.env.example` 有混合的換行。
  - 建議：先決定以哪邊為準（例如 `.gitattributes` 改成只對 `power_bot/powerctl.ps1` 用 CRLF，或 `CLAUDE.md` 改成所有 `.ps1` 都是 CRLF）並對齊，再 renormalize 並修正 `.env.example`。
  - **已決定（2026-12-02），尚未修改**：以 `.gitattributes` 為準，Windows 腳本（`.ps1`、`.cmd`）在工作目錄一律 CRLF，其他文字檔 LF。理由：index 本來就是 LF，repo 內容不變；`.cmd` 必須 CRLF；`test_shutdown.py` 要求 `powerctl.ps1` 是 CRLF，在 Linux CI 上靠的正是 `eol=crlf`。要做的是改寫 `CLAUDE.md` 的「檔案格式」、重新 checkout `deploy/windows/*.ps1`、修正 `.env.example`。
- **P3-53**：根目錄與子套件的 `requires-python` 上限不一致。G-L29。

### 測試

- **P3-54**：Windows 上的 `ResourceWarning` 來自 `.cmd` 包裝的假 SSH，是測試假象。C-P3-32、G-L23。
- **P3-55**：flush 拆分重試時放回順序相反；Token 使用時間的放回沒有測試。C-P3-33、G-L4。
- **P3-56**：restore 前刪除 `-wal` 的那一步沒有測試。C-P3-34。
- **P3-57**：CSRF 的 `Sec-Fetch-Site` 反例不足（`same-site`、無效值）。C-P3-35、G-L24。
- **P3-58**：其他測試細節：
  - `test_cli` 建了 engine 沒有 dispose。
  - `time.sleep(0.6)` 可能空轉通過。
  - 備份權限沒有測試。
  - `test_security` 有空轉的斷言。
  - `Reporter` 初始化沒有測試。

  C-P3-31、C-P3-36、C-P3-37、G-L25。

### 文件

- **P3-59**：`report-outline.md` 的數字已過時：測試數應為 829＋51、心跳逾時是 90 秒、圖表最長 1 年、0.7.0 的實際狀態。C-P3-26。
- **P3-60**：其他還在描述「可被程式擋住的優雅關機」的地方：規劃書 6.2、14.3 的完成標準、15.1、`.env.example`、`BLOCKED_MESSAGE`。C-P3-25。
- **P3-61**：`deployment.md` 的小問題（C-P3-27、G-L26）：
  - 取消的結果有五種，文件只寫四種。
  - 在 Pi 上用 `uv run`。
  - `set-device` 漏了兩個旗標。
  - `ssh-keyscan` 的位址要和設備設定一致。
  - 桌機 ACL 指令的順序。
- **P3-62**：規劃書第 9 節 `tasks` 欄位、版本紀錄；CHANGELOG 未發版的開頭；README 與任務頁仍說電源不在伺服器上；Agent 的 docstring。C-P3-27、G-L27。
- **P3-63**：`code-review-2026-11.md` 仍保留已合併的 `takes_agent` 重複清單。G-L28。

---

## 2026-11 修復覆核

| 上次項目 | 結論 | 殘留 |
|---|---|---|
| P1-1 還原與 WAL | 主體有效 | P3-25 |
| P1-2 flush 隔離、協定上限 | 主體有效 | P3-55 |
| P1-3 Agent 例外處理 | 穩固 | — |
| P1-4 AUTOINCREMENT、刪除不復活 | 主體有效 | P3-5（刪除與建立任務的競態） |
| P1-5 交易式 migration | 主體有效 | P2-11、P3-28、P3-30 |
| P1-6 時鐘超前與彙整 | 穩固 | P3-22、P3-29（往前跳的其他面向） |
| P1-7 取消、`/t 20` 定案 | 邏輯有效 | P1-1、P3-8（文字未同步） |
| P2-1 任務收尾 | 主體有效 | P3-1、P3-4 |
| P2-2、P2-3 寬限期、停用 | 主體有效 | P3-16、P3-17、P3-19 |
| P2-4 Agent 規則統一 | 穩固 | P3-43 |
| P2-5 CLI 驗證 | 主體有效 | P3-35 |
| P2-6、P2-7 喚醒、prune 保護 | 有效 | P3-23、P3-26（同類未保護） |
| P2-8 停止服務順序 | **未閉環** | **P2-10** |
| P2-9、P2-10 access log、`.restoring` | 穩固 | — |
| P2-11、P2-18、P2-19 WPF 安裝程式 | **從未執行** | P2-19、P3-41～P3-50 |
| P2-12～P2-15 上限、CSP、`/docs`、loopback | 穩固 | P3-33、P3-36、P3-39 |
| P2-16、P2-17 Agent 退避、`.cmd` | 穩固 | — |
| P2-20～P2-22 前端 | 舊處已修 | 0.7.0 新增的 `device.js` 沒有比照（P3-9、P3-12） |
| P2-23～P2-27 文件 | 部分被後續修改打破 | P2-14、P2-16、P3-61、P3-62 |

## 已排除或已定案

- **未登入的節點用深度巢狀 JSON 讓伺服器回 500**：驗證依賴先執行，未登入的請求先回 401，所以只有已登入者能觸發（P3-33）。G。
- **`delete_device` 造成 SQLite 快照鎖衝突**：不成立；真正的後果是 P3-5。G。
- **已定案的取捨，不再重列**：
  - `/t 20` 隱含 `/f`，但介面文字要改（P1-1）。
  - 不買安裝程式簽章。
  - power_bot 寫死的 MAC、IP、Discord ID 留到公開 repo 時處理。
  - 不設 `StartLimit*`。
  - 每日備份寫 SD 卡，資料庫超過 50 MB 再調整。

## 個人資訊盤點（公開 repo 前要處理，本次不改）

| 種類 | 位置 |
|---|---|
| 桌機 MAC | `power_bot/bot.py:38`、`scripts/pi_check.sh:9,11` |
| 真實區網 IP | `power_bot/bot.py`、`powerctl.ps1`（安裝說明）、`scripts/pi_check.sh`、規劃書、`docs/deployment.md` |
| Discord 伺服器 ID、使用者 ID | `power_bot/bot.py:35-36` |
| 帳號與主機名稱 `kevin`、`kevin-pi`、`KEVIN-LAPTOP` | `.env.example`、`agents/windows/.env.example`、systemd unit、`docs/deployment.md`、`power_bot/*`、`deploy/windows/*.ps1`、`cli.py`、幾個測試 |

處理方式見規劃書 14.7「公開 repo」。

## 需要在實機確認的項目

- **0.7.0 端到端**：
  - 四種電源操作與取消各跑一次，對照 `C:\powerctl\powerctl.log`。
  - 確認睡眠真的進 S3。
  - 在桌機上手動 `shutdown /a` 後，Dashboard 是否進入「等待確認」（P2-1）。
  - Windows Update 安裝中時，port 22 是否在約 77 秒後仍連得上。
  - P2-9 的「部分異常」實際持續多久。
  - `ssh-keyscan` 記下的位址是否與設定一致（`.105`／`.106`）。
  - Pi 的 OpenSSH 用 `ssh -G` 確認 `user@host` 以最後一個 `@` 切開。
- **Pi**：
  - 完整 `uv run pytest`，包含 Linux 專用的 6 個測試。
  - 還原演練。
  - 0011 能否在真實資料庫上通過（先對備份檔跑 `migrate`）。
  - `mode=ro` 是否留下空的 `-wal`（P2-11）。
  - `systemctl stop` 在長請求下的時序（P2-10）。
  - memory cgroup。
  - NTP 與服務的啟動先後、RTC。
  - 備份權限。
  - CIFS 讀回是否真的從 NAS 讀。
  - autofs 的行為。
- **Windows 安裝程式**：
  - 全新安裝後的 `icacls`。
  - 由非管理員先建資料夾、懸空 junction（P2-19）、硬連結時應被拒絕。
  - 從舊版更新，並觀察看門狗是否鎖檔（P3-41）。
  - 伺服器關著時更新。
  - 「保留設定」後重裝。
  - 兩種解除安裝方式與撤銷 Token。
  - 高 DPI。
  - WOL 冷開機時的退避，是否超過 90 秒的喚醒逾時。
- **瀏覽器**：
  - 375px 窄螢幕。
  - iOS 主畫面模式的 `confirm`／`prompt`。
  - 圖表的觸控。
  - 切換網路或鎖屏後的恢復。

## 檢查過、確認沒問題的防線

1. 只綁 loopback、沒有 CORS、允許清單為空時拒絕所有人；有代理標頭時 `DEV_USER` 不生效。
2. 每條路由都有驗證與 CSRF，`test_route_auth.py` 自動涵蓋 0.7.0 的新路由；`/docs` 關閉；CSP 等安全標頭在最外層。
3. 前端沒有 `innerHTML` 一類的寫法，實測惡意的設備名稱只以文字顯示；所有變更請求都帶 CSRF 標頭。
4. Token 只存雜湊與前綴，log 不含明文；`invalid agent token` 的文字固定；`agent_refusal` 是單一規則。
5. SSH 白名單、參數陣列、`BatchMode`／`StrictHostKeyChecking`／`IdentitiesOnly`、forced command 雙重把關；錯誤輸出只進本機 log；每個電源動作都有操作紀錄；不能對伺服器本身執行電源操作。
6. 0.7.0 沒有 migration，與舊資料相容；`fail_interrupted` 會收掉 `awaiting_confirmation`。
7. `StateStore` 的鎖順序固定，`_forgotten` 擋住復活；備份用 backup API 並做完整性檢查；NAS 讀回比對 SHA-256；彙整保護未彙整的資料。
8. 版本號一致；字型的 commit 與 SHA-256 鎖定；`.env.example` 的預設值是安全的那一邊。
9. 測試在高負載下重跑多次，沒有間歇失敗；多數關鍵測試能抓到對應的突變。
