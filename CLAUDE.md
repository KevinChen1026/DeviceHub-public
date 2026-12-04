# DeviceHub：給協作 agent 的規則

個人用的跨設備管理平台：Raspberry Pi 5 上的 FastAPI + SQLite，Windows Agent 回報狀態，
Dashboard 經 `tailscale serve` 提供。設計與階段見 `DeviceHub_Plan.md`，
2026-11 的審查結果與已定案的取捨見 `docs/code-review-2026-11.md`。

這份檔案記的是**不能弄壞的規則**與它的理由。改到相關程式前先讀對應那一節。

## 指令

```
uv sync --all-packages --locked
uv run pytest
uv run ruff check
uv run ruff format --check
node --test server/tests_js/*.test.mjs
```

CI（`.github/workflows/ci.yml`）在 Ubuntu 與 Windows 都跑測試；ruff 與 JS 測試只在 Ubuntu 跑。
正式環境是 Linux，開發機是 Windows，兩邊都要過。

## 不要碰

- `server/data/`（真的資料庫、備份、下載檔）與真的 `.env`。測試與手動驗證一律用暫存目錄與暫存資料庫。
- 不執行安裝程式、`schtasks`、`icacls`、關機或睡眠指令、`power_bot/bot.py`、SSH 到任何設備。
- 不下載字型或其他二進位檔；`deploy/windows/setup/make_fonts.py` 的 commit 與 SHA-256 已鎖定。
- 不改版本號、不打 tag、不更新 Pi，除非使用者明說。版本號只用 `scripts/bump_version.py` 改。
- commit 與 push 只在使用者要求時做（直接到 `main`，沒有分支與 PR）。

## 安全規則

### 1. 身分只來自 loopback 上的 `tailscale serve`

- 伺服器只綁 loopback；`Settings.check()` 在 `DEVICEHUB_HOST` 不是 loopback 時拒絕啟動。
  `Tailscale-User-Login` 標頭之所以可信，只因為除了 tailscaled 沒有人連得到這個埠。
  **不要**加入綁 `0.0.0.0` 的選項、不要加 CORS、不要信任其他代理標頭。
- 允許清單（`DEVICEHUB_ALLOWED_USERS`）為空時拒絕所有人。
- `DEVICEHUB_DEV_USER` 只給本機開發用；請求帶有任何代理標頭時不生效。不要放寬這個判斷。
- `/docs`、`/redoc`、`/openapi.json` 是關閉的，維持關閉。

### 2. 每條路由都要有驗證

| 路由種類 | 必須有 |
|---|---|
| 頁面與讀取 API | `Depends(require_user)` |
| Dashboard 的變更請求（POST／PUT／PATCH／DELETE） | `require_user` **加** `dependencies=[Depends(require_dashboard_write)]` |
| Agent 的 API | `Depends(require_agent)` |
| 只有 `POST /api/agent/revoke` | `require_agent_token`（設備停用時也要能撤銷自己的 Token） |
| 不需驗證 | 只有 `/health` 與 `/static` |

- `require_dashboard_write` 是 CSRF 防護：要求 `X-DeviceHub-Request: 1`，且 `Sec-Fetch-Site` 只能是
  `same-origin` 或 `none`。前端的變更請求都要帶這個標頭（`settings.js` 的 `WRITE_HEADERS`）。
- 新增路由後，`server/tests/test_route_auth.py` 會走遍所有路由檢查驗證與 CSRF；它失敗時是路由少了依賴，
  **不要**把路由加進例外清單來讓它通過。
- Agent 代表哪台設備，一律取自 Token 那一列，**絕不**取自請求內容。

### 3. Token

- 資料庫只存 SHA-256 雜湊與前 10 個字元（`token_prefix`）；明文只在發行當下回傳一次。
- 不把 Token 寫進 log、操作紀錄、錯誤訊息或 URL。log 裡只能出現前綴。
- 401 的回應文字 `invalid agent token` 不能改：Windows 安裝程式靠它分辨「Token 已失效」
  與「中間的代理回 401」（`deploy/windows/setup/Core.cs` 的 `RevokeAsync`，`tests/test_agent_revoke.py` 固定這段文字）。
- 誰可以有 Agent Token 由 `core/auth.py` 的 `agent_refusal` 決定（伺服器本身與 NAS 這類設備沒有 Agent）。
  發行、驗證、監控三處都用同一條規則，不要各寫一份。

### 4. 輸入

- 請求內容上限 64 KB（`BodySizeLimit`，`DEVICEHUB_MAX_BODY_BYTES`），在讀進記憶體前就拒絕。
  需要更大的上傳時另外設計，不要直接調高上限。
- 所有請求內容都用 Pydantic 模型，欄位要有長度與數值範圍；Agent 協定在
  `shared/src/devicehub_shared/protocol.py`，數值拒絕 NaN 與無限大，清單有筆數上限。
- 修改設備的 `PUT` 必須帶齊全部欄位（`DeviceSettingsReplace`），缺欄位回 422；不要改回「省略就沿用舊值」。
- 設備名稱經 `core/names.py`：不分大小寫視為同名、拒絕看不見的字元。
- IP、MAC、埠、廣播位址都有驗證（拒絕廣播與群播位址當作 `lan_ip`）；新增位址欄位時比照辦理。
- 422 的回應經 `core/http.py` 的 `validation_error`，確保任何輸入都不會變成 500。

### 5. 回應與前端

- 每個回應都帶 CSP：`default-src 'none'`，script／style／font／img／connect 只允許同源，
  `frame-ancestors 'none'`。因此：
  - **沒有** inline `<script>`、inline `<style>`、`style=""` 屬性、`on*=""` 事件屬性。
  - **沒有** CDN 或任何外部資源；函式庫與字型都放在 `/static`。
  - JS 改樣式用 `element.style.x = ...` 或切換 class。
- 不用 `innerHTML` 或任何把字串當 HTML 解析的寫法；用 `textContent` 與 `createElement`。
  設備名稱、主機名稱、錯誤訊息都是不可信的輸入。
- 不依賴真實 DOM 的邏輯放 `static/js/pure.js`，並在 `server/tests_js/` 加測試。

### 6. 遠端操作

- 不提供任意命令執行。操作種類是後端的常數白名單，**使用者輸入絕不進入**命令列、SSH 參數或 shell 字串。
- 啟動子程序一律用參數陣列，不用 `shell=True`。
- 每個會改變狀態的操作都用 `core/audit.py` 的 `record()` 寫入操作紀錄（誰、對哪台、做了什麼）。
- SSH 與子程序的錯誤輸出只寫本機 log，不回傳給瀏覽器或 Discord。
- 高影響操作（關機、刪除設備）要在介面上二次確認。

### 7. 檔案與機密

- 機密只放 `.env`（不進 git）；新增設定時同步更新 `.env.example`，預設值必須是安全的那一邊。
- 備份目錄權限 700、檔案 600；備份含 Token 雜湊與操作紀錄。
- NAS 複本目錄不是掛載點時不寫入（避免悄悄寫回 SD 卡）。
- 下載只提供 `DEVICEHUB_DOWNLOADS_DIR` 裡符合完整檔名規則的安裝程式；不要接受使用者給的路徑。
- Windows 的 `C:\ProgramData\DeviceHub` 只有 SYSTEM 與 Administrators 能存取；安裝程式遇到擁有者或權限不對的
  資料夾會拒絕，不要改成「照樣使用」。

## 資料庫

- 所有結構變更都走 Alembic（`server/alembic/versions/`，目前到 0011）。不要在程式裡直接
  `CREATE`／`ALTER`。升級前會另存 `devicehub.db.before-upgrade-<版本>`；新的 migration 要能在既有資料上跑，
  並附上從前一版升級的測試。
- `devices`、`api_tokens`、`tasks` 的主鍵是 `AUTOINCREMENT`（刪掉的 id 不會被重用，操作紀錄才對得上）。
  之後對這三張表做 `batch_alter_table` 時**必須**傳 `table_kwargs={"sqlite_autoincrement": True}`，否則會被悄悄拿掉。
- 伺服器是單一 worker，狀態在記憶體（`core/state.py`），每 60 秒寫一次資料庫，以減少 SD 卡寫入。
  不要改成每次心跳都寫資料庫，也不要假設可以開多個 worker。
- `status_history` 可能有 `from_status == to_status` 的列（只有原因改變）；統計在線時間或產生事件時要處理。
- 會阻塞的工作（雜湊大檔、備份、子程序）不要直接在事件迴圈裡跑。

## 檔案格式

換行規則以 `.gitattributes` 為準：

- Windows 腳本（`*.ps1`、`*.cmd`）在工作目錄是 CRLF；`deploy/windows/powerctl.ps1` 另外要 UTF-8 含 BOM。
- 其餘文字檔一律 LF、UTF-8 不含 BOM。
- git 索引（repo 內）一律存 LF，CRLF 是 checkout 時才轉的；不要為了換行把整個檔案重寫成另一種。

## 文件與語言

- 程式碼、註解、commit 訊息用英文；使用者看得到的介面文字、`docs/`、`CHANGELOG.md`、規劃書用繁體中文（台灣用語）。
- 行為改變時同步更新 `CHANGELOG.md` 的「未發版」與相關文件。
- 沒有實際執行過的東西要明說沒有執行過（尤其是安裝程式與需要實機的項目）。
