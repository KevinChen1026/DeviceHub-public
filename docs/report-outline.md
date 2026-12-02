# 通識專題報告：架構整理與素材

這份文件是寫期末報告用的素材庫，依報告的七個段落排列。內容都來自專案本身（程式、`DeviceHub_Plan.md`、`CHANGELOG.md`、`docs/code-review-2026-11.md`），
還沒寫成最後的報告文字。標「**你要自己補**」的地方是我不能代寫的：個人動機、實際與 AI 溝通的經過、心得。

建議的題目：**DeviceHub：以 Raspberry Pi 為中心的個人跨設備監控與遠端喚醒平台**

---

## 一、專題動機與問題定義

可用的素材（動機請改成你自己的真實經驗）：

- 痛點：家中桌機、外出筆電、NAS、Raspberry Pi 分散各處，想知道「現在有沒有開機、CPU 和硬碟用量如何、要用時能不能遠端叫醒」，原本只能一台一台登入看。
- 既有做法的不足：
  - 一般遠端桌面軟體只能連「已經開著」的電腦，不能看歷史狀態。
  - Zabbix、Grafana 這類監控平台對個人太重，而且沒有喚醒與備份的整合。
  - 把管理介面開到公網有安全風險。
- 目標：
  1. 一個網頁看到所有設備的在線狀態與歷史圖表。
  2. 從網頁遠端喚醒關機的電腦（Wake-on-LAN）。
  3. 只有自己能用：不對外公開，靠 Tailscale 私人網路加身分驗證。
  4. 資料每天自動備份，Pi 的 SD 卡不被頻繁寫壞。
- **你要自己補**：第一次想做這個東西的情境（例如出門在外想叫醒家裡的桌機卻做不到）。

## 二、系統架構與重點功能

### 2.1 整體架構圖

```mermaid
flowchart LR
    subgraph User["使用者（瀏覽器）"]
        B[Dashboard]
    end
    subgraph TS["Tailscale 私人網路"]
        S["tailscale serve<br/>HTTPS + 附加使用者身分標頭"]
    end
    subgraph Pi["Raspberry Pi 5"]
        API["FastAPI 伺服器<br/>只綁 127.0.0.1"]
        MEM["記憶體狀態<br/>core/state.py"]
        DB[("SQLite<br/>WAL 模式")]
        BK["每日備份"]
        API --> MEM
        MEM -- "每 60 秒批次寫入" --> DB
        DB --> BK
    end
    NAS[("NAS 備份複本")]
    subgraph Dev["被監控設備"]
        W["Windows 桌機<br/>Agent"]
        L["外出筆電<br/>Agent"]
    end
    B --> S --> API
    W -- "心跳（HTTPS + Token）" --> S
    L -- "心跳（HTTPS + Token）" --> S
    API -- "Wake-on-LAN 封包" --> W
    API -- "TCP 探測（可達性）" --> W
    BK --> NAS
```

### 2.2 資料流程（心跳到畫面）

```mermaid
sequenceDiagram
    participant A as Windows Agent
    participant S as FastAPI
    participant M as 記憶體狀態
    participant D as SQLite
    participant B as 瀏覽器
    loop 每隔數秒
        A->>S: 心跳（CPU、RAM、網速、磁碟）＋ Token
        S->>S: 驗證 Token，設備身分取自 Token
        S->>M: 更新該設備狀態
    end
    loop 每 60 秒
        M->>D: 批次寫入（減少 SD 卡寫入）
    end
    loop 每 5 秒
        B->>S: 輪詢 /api/devices
        S->>M: 讀取
        S-->>B: JSON，畫面就地更新
    end
```

### 2.3 重點功能（對應要截圖的畫面）

| 功能 | 說明 | 建議截圖／錄影 |
|---|---|---|
| 設備總覽 | 所有設備的狀態燈、CPU／RAM | 總覽頁截圖 |
| 設備詳細頁 | 歷史圖表（1 小時到數天）與狀態變更紀錄 | 詳細頁截圖 |
| 遠端喚醒 | 按下喚醒 → 送封包 → 等待上線 → 記錄結果 | **錄影**（最能展示的功能） |
| 任務中心 | 喚醒任務的歷史與結果 | 截圖 |
| 設定頁 | 新增設備、發行 Token、操作紀錄、備份卡片 | 截圖 |
| Agent 安裝程式 | 貼上位址與 Token 後安裝 | 錄影 |
| 備份與還原 | 備份卡片、`devicehub-admin restore` | 終端機截圖（還原指令與測試已有，但 Pi 上的實機還原演練還沒做，見第六段） |
| 安全防護 | 沒有身分回 401、不在允許清單回 403、缺 CSRF 標頭回 403、`/docs` 回 404 | 終端機或瀏覽器截圖（見下方提醒） |

截圖的提醒：

- 「沒有身分」的畫面要在**沒有**設定 `DEVICEHUB_DEV_USER` 的環境拍（例如直接對本機埠發 `curl`，不帶 `Tailscale-User-Login` 標頭）。設了 `DEV_USER` 的話，沒有任何代理標頭的請求會直接通過，拍不出 401。
- 三種拒絕不要混在一起寫：沒有身分是 401（`Tailscale identity required`），身分不在允許清單是 403（`user is not allowed`），變更請求缺少 `X-DeviceHub-Request` 標頭或跨站是 403。
- 截圖前確認設備名稱、帳號、位址與 Token 都已遮掉。

### 2.4 狀態判斷（可以畫成表格或流程圖）

設備狀態不是只看「有沒有心跳」，而是綜合網路可達性（TCP 探測）與 Agent 心跳兩個來源（`server/app/core/status.py`，規劃書 5.3）。有 Agent 的設備：

| 網路可達性 | Agent 心跳 | 綜合狀態 |
|---|---|---|
| 成功 | 正常 | Online |
| 成功 | 逾時 | Partial（設備可達但 Agent 異常） |
| 失敗 | 正常 | Partial（設備在運作，檢查方式可能有問題） |
| 失敗 | 逾時 | Offline（有休眠通知時為 Sleeping，尚未實作） |
| 無資料 | 無資料 | Unknown |

另有「連續失敗 3 次才轉狀態」的誤報抑制。這樣能分辨「電腦關機」和「只是 Agent 掛掉」。

## 三、關鍵套件與技術

| 套件／技術 | 用途 | 為什麼選它 |
|---|---|---|
| **Python 3.13** | 全部後端與 Agent | 課程語言；Pi OS 內建 |
| **uv** | 套件與虛擬環境，三個子專案共用一份鎖定檔 | 筆電與 Pi 環境一致，安裝快 |
| **FastAPI + Uvicorn** | 網頁伺服器與 REST API | 型別驗證與非同步支援 |
| **Pydantic v2** | 驗證所有輸入（心跳格式、設定欄位） | 拒絕 NaN、超大數值等異常輸入 |
| **SQLAlchemy 2 + SQLite** | 資料儲存 | 單機個人用，不需要資料庫伺服器 |
| **Alembic** | 資料庫結構版本管理（目前 11 版） | 升級時不丟資料 |
| **Jinja2 + 自寫 JS／CSS／SVG 圖表** | Dashboard | 不用前端框架與 CDN，配合嚴格的 CSP |
| **psutil** | 蒐集 CPU、RAM、網速、磁碟 | 跨平台的標準做法 |
| **httpx** | Agent 送心跳 | 有逾時控制 |
| **asyncio** | 連線檢查、批次寫入、彙整、備份等背景迴圈 | 單一程序就能排程，不需要額外的排程套件 |
| **pytest（約 680 個測試）、ruff、GitHub Actions** | 測試與品質檢查 | Ubuntu 與 Windows 都自動跑 |
| **discord.py** | `power_bot`：用 Discord 控制電源 | 既有的 Bot，之後改成呼叫後端 |
| **Tailscale** | 私人網路與身分 | 不開對外埠，也不必自己做登入系統 |
| **C# WPF + Inno Setup、PyInstaller** | Windows Agent 的安裝程式 | 一般使用者雙擊安裝，開機自動執行 |

## 四、開發瓶頸與除錯經驗

最好的素材是 `docs/code-review-2026-11.md`。做法是把專案切成九個區塊，各派一個 AI 唯讀審查，彙整後再由人決定取捨。幾個可以展開寫的故事，每個都有「怎麼發現、怎麼重現、怎麼修」：

1. **一筆壞心跳讓整個系統停止存檔**（P1-2）：Agent 送出極大的數值，SQLite 寫入失敗，整批資料放回去重試，永遠失敗。修法是在協定層限制範圍、每台設備各自寫入、單一設備失敗不影響其他。
2. **刪除設備後它又「復活」**（P1-4）：背景探測剛好在刪除時完成，把設備寫回記憶體，新設備還拿到同一個 id。修法是 AUTOINCREMENT 加上寫入時檢查設備是否還存在。這是典型的競態條件。
3. **還原備份時悄悄遺失資料**（P1-1）：只複製主檔而漏了 WAL 檔，499 筆資料還原後剩 1 筆。審查者實際重現過。
4. **Agent 遇到意外回應就默默死掉**（P1-3）：錯誤只寫在使用者看不到的地方，要改成寫進 log 並繼續重試。
5. **AI 審查的限制**：審查報告把「已重現」與「僅推論」分開標示；安裝程式只有編譯通過、沒有實際執行，報告裡如實標「未執行」。這點可以寫成對 AI 輔助開發的反省：AI 說「已修好」不等於驗證過，所以專案規則（`CLAUDE.md`）要求沒執行過的東西必須明說。
6. **用 AI 協作時訂規則**：`CLAUDE.md` 是寫給協作 AI 的規則檔（不碰真實資料、不執行安裝程式、不下載二進位檔），避免它做出越界的事。

**你要自己補**：你實際遇到的、AI 給錯東西的經過與你怎麼發現的。老師要看的是「發現問題並與 AI 溝通修正」的過程，上面是專案裡有紀錄的事，你自己印象深刻的對話更有說服力。

## 五、程式碼檔案結構

```
DeviceHub/
├── server/                  伺服器（FastAPI）
│   ├── app/
│   │   ├── main.py            進入點：建立 app、啟動背景迴圈
│   │   ├── api/               路由：agent、devices、settings、tasks、downloads、health
│   │   ├── core/              商業邏輯：state（記憶體狀態）、status（狀態判斷）、monitor（探測）、
│   │   │                      wake（喚醒）、rollup（彙整）、backup、auth、audit
│   │   ├── models/            資料表定義
│   │   ├── schemas/           輸入輸出格式
│   │   ├── templates/         Jinja2 頁面
│   │   ├── static/            JS、CSS、字型
│   │   └── cli.py             devicehub-admin 管理指令
│   ├── alembic/versions/      資料庫結構版本
│   ├── tests/、tests_js/      測試
├── agents/windows/          Windows Agent（蒐集並回報）
├── shared/                  伺服器與 Agent 共用的協定與蒐集程式
├── deploy/                  systemd 設定、Windows 安裝程式（C# WPF）
├── power_bot/               Discord 電源控制 Bot（保留）
├── scripts/                 更新、檢查、改版本號腳本
├── docs/                    部署文件、Agent 安裝、程式碼審查報告
├── DeviceHub_Plan.md        規劃書
├── CHANGELOG.md             更新紀錄
└── CLAUDE.md                給協作 AI 的規則
```

### 老師能不能重現？

專案正常需要 Pi、Tailscale 與被監控的設備，老師很可能沒有。理論上**一台 Windows 電腦就能跑完整流程**（伺服器與 Agent 都能跑在同一台上），做法見 README 的「在本機執行」：

1. `uv sync --all-packages`
2. `.env` 設 `DEVICEHUB_DEV_USER=dev@localhost`
3. 註冊本機這台並發行 Token（README 的範例是遠端筆電，加的是 Tailscale 名稱，探測目標在本機解析不到，狀態會變成「部分異常」，所以本機試跑請照下面這行）：
   `uv run devicehub-admin add-device MY-PC --type desktop --location home --lan-ip 127.0.0.1 --probe-port 8000`，再 `uv run devicehub-admin issue-token MY-PC`
4. `uv run devicehub-server` 與 `uv run devicehub-agent`

**這條路徑已在乾淨環境驗證過（2026-11-30）**：用 `git clone` 到暫存目錄，照上面四步做，不到 15 秒裝完套件，伺服器與 Agent 啟動後設備在 20 秒內顯示為在線，Dashboard 顯示這台電腦真實的 CPU／RAM，`/health` 回 ok、`/docs` 回 404。要注意兩點：`add-device` 要用 `--location home --lan-ip 127.0.0.1` 並指定 `--probe-port`（伺服器自己的 8000），否則設備缺少網路探測；`issue-token` 印出的 Token 要手動貼進 `agents/windows/.env`，每個步驟都不能漏。喚醒與電源操作需要實機，只能靠截圖與錄影說明。交件前也要確認：不要把 `.env`、`server/data/`、真實 Token 放進上傳的檔案。

## 六、創新特色與未來展望

與既有工具比：

- **安全設計**：只綁 loopback、身分來自 Tailscale、所有變更請求有 CSRF 防護、嚴格的 CSP、Token 只存雜湊。個人專案少見。
- **保護 SD 卡**：心跳只進記憶體，每 60 秒批次寫入，並說明了評估過但不採用的方案（規劃書 4.4）。
- **資料不遺失的設計**：備份有完整性檢查與 NAS 讀回比對、升級前自動快照，還原有指令與自動測試。注意：在 Pi 上用真的備份做一次完整還原演練**還沒做**（規劃書 Phase 的待辦還沒勾），交件前若沒做完，這裡只能寫「有還原指令與測試」，不能寫成已經演練過。
- **不依賴外部服務**：前端沒有 CDN，圖表自己用 SVG 畫。
- **有系統地用 AI 開發**：規劃書、審查報告、規則檔、約 680 個測試與 CI。

未來展望（來自規劃書第 14 節）：

| 版本 | 內容 |
|---|---|
| 0.6.0 | 部署審查修復、實機驗證（0.7.0 的電源操作程式隨附但不啟用） |
| 0.7.0 | 睡眠、關機、取消、強制關機從網頁執行。**狀態**：程式已寫好，預計隨 0.6.0 一起發版，但**停用**（Pi 不設 SSH 金鑰，設備的電源控制維持「無」），也還沒在真的桌機上測過；實機驗收通過後才啟用。報告不能寫成「已完成」，也不是單純的未來工作 |
| 0.8.0 | 事件、Discord 通知、Pi 當機的外部監控 |
| 0.9.0 | 筆電休眠辨識、NAS（SNMP）監控 |
| 之後 | GPU 溫度、手機版介面、簡易自動化規則 |

## 七、課程學習心得

**你要自己補。** 可以從這幾個角度想：

- 用 AI 協作做一個真的會長期使用的工具，和做一次性作業有什麼不同（要測試、要備份、要安全）。
- 「AI 說完成了」和「真的能用」的差距（安裝程式只編譯過沒執行過的例子）。
- 設計規則、拆分審查、驗證結果這些「人該做的事」。

---

## 交件前的待辦清單

- [ ] 準備截圖與錄影（見 2.3 表格）。截圖前把設備名稱、Tailscale 帳號、IP、MAC、Token 遮掉或換成示範資料。
- [ ] 在乾淨的環境照 5 的步驟完整跑一次，確認老師下載後能執行。
- [ ] 流程圖轉成圖片（Mermaid 可貼到 mermaid.live 匯出 PNG）。
- [ ] 確認上傳的壓縮檔不含 `.env`、`server/data/`、`.git/`、`.venv/`。
- [ ] 第一、四、七段寫入你自己的經驗與對話。
