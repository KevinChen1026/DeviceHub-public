# DeviceHub

## 個人跨設備管理平台 --- 專案前期規劃書

> 文件版本：2.3\
> 規劃階段：前期需求與系統設計\
> 主要開發語言：Python\
> 核心部署設備：Raspberry Pi 5\
> 文件目的：作為後續需求確認、架構設計、開發排程與實作的共同依據

### 版本紀錄

| 版本 | 日期       | 說明 |
| ---- | ---------- | ---- |
| 1.0  | ---        | 初版規劃 |
| 1.1  | 2026-11-13 | 修正 WOL 與 Agent 啟動時機、補齊資料模型、將驗證與 WOL 納入 MVP、統一優先級與 Phase、定義 Agent 拉取模式、網路可達性判斷、狀態矩陣、Discord 權限與遷移、備份與中央伺服器自我監控、技術選型；統一專案名稱為 DeviceHub |
| 1.2  | 2026-11-13 | 納入現有 `power_bot`：電源操作改採 SSH forced command 通道、探測埠改為 22、新增睡眠／取消關機／強制關機與 AwaitingConfirmation 狀態、WOL 逾時依實測值、定義 power_bot 遷移步驟 |
| 1.3  | 2026-11-13 | 依 Pi 檢查結果確定 Python 3.13 與 microSD 現況；新增 4.4 儲存寫入策略（心跳只進記憶體、每 60 秒批次寫入）與 Log2RAM／雲端資料庫／NAS 資料庫的評估結論 |
| 1.4  | 2026-11-13 | 10.1 寫入 Windows Agent 開機啟動的實際做法（工作排程器、看門狗觸發、ProgramData 權限）；Phase 0 新增 Tailscale「Run unattended」 |
| 1.5  | 2026-11-14 | 依 0.3.0 的實作勾選第 14 節已完成項目；未全部完成的項目拆成已完成與待辦兩行；更新第 20 節的下一步 |
| 1.6  | 2026-11-14 | 0.4.0：Web 喚醒與 `tasks` 完成；6.1 補充「已在線」的判斷方式與廣播位址預設值 |
| 1.7  | 2026-11-14 | 0.4.1：設定頁可刪除設備、移除 Token；新增 `audit_log`（9.10）；記下「Agent 偵測 Token 被拒絕時提示使用者」待辦 |
| 1.8  | 2026-11-14 | 規劃 0.5.0：Pi 本機監控的做法（10.2，`devices.is_server` 全系統最多一台、CPU 溫度與儲存寫入量）、每日備份與 NAS 複本（11.5、新增 9.11 `backups`）；重要服務狀態延到 Phase 6；6.4 記下日後可能少用或停用 `power_bot` |
| 1.9  | 2026-11-15 | 0.5.0：Pi 本機監控與每日備份完成，Phase 1 只剩在 Pi 上的實機驗證；備份 migration 編號為 0010（排在 0009 `is_server` 之後） |
| 1.10 | 2026-11-16 | 與 0.5.2 的實作同步（只改已完成部分的描述，不動待辦與勾選）：2.4 `power_bot` 多了 `powerlogic.py`；8.2／8.3／8.5 排程改為 asyncio 背景迴圈、前端無 Bootstrap 與 Chart.js、輪詢 5 秒；9.1 補 `network_location`、9.5 改為每個寫入視窗一列並補 `sample_count`、9.7／9.9 補 AUTOINCREMENT 與實際錯誤代碼、9.11 補 `copying`；10.1 Windows Agent 改為 PyInstaller 加 WPF 安裝程式；11.1／11.2／11.5 補上 CSRF、請求大小上限、安全標頭、host 必須是 loopback 與備份複本驗證；第 20 節更新目前進度 |
| 2.0  | 2026-11-17 | 第 14 節改以版本排程（0.6.0 穩定化、0.7.0 電源操作移入後端、0.8.0 通知、0.8.x Bot 薄殼、0.9.0 筆電與 NAS），已完成項目收成摘要，其餘列為不排程，並附舊 Phase 對照表；6.4 記下 Discord Bot 保留但較少使用的決定；3.3 加上預計版本；第 20 節更新下一步 |
| 2.1  | 2026-12-02 | 定案 0.6.0／0.7.0 的分界（2026-12 審查 P2-15）：0.6.0 從 `main` 發版，包含 0.7.0 的電源操作程式但不啟用，0.7.0 在實機驗收後啟用；14.2 加上 2026-12 審查的修復與「確認未啟用」兩項；第 20 節同步 |
| 2.2  | 2026-12-02 | 對齊 14.3 的決定（`shutdown /s /t 20` 隱含 `/f`，程式擋不住關機）：6.2、14.3 完成標準、15.1 不再描述「被程式阻擋」，改為「倒數結束後仍在線」才進入 AwaitingConfirmation（2026-12 審查 P3-60） |
| 2.4  | 2026-12-04 | 不另外發 0.6.0：審查修復、安裝程式與電源操作在一次實機驗收後直接發 0.7.0，一週穩定觀察改為發版後持續觀察（第 14 節開頭、14.2、14.3、第 20 節）；`powerctl.ps1` 移入 `deploy/windows/`，systemd unit 加上沙箱 |
| 2.3  | 2026-12-03 | 第 9 節跟上 0.7.0 的實作（2026-12 審查 P3-62）：9.7 `tasks` 的 action 只有 wol／sleep／shutdown、`parent_task_id` 目前沒用到、成功判斷依據與錯誤代碼（含 `ssh_timeout`）改為實際的值；9.10 補上喚醒與電源操作的操作紀錄種類；14.3 說明桌機實測記載指的是已退回的試作版本 |

------------------------------------------------------------------------

# 1. 專案概述

## 1.1 專案名稱

**DeviceHub（個人設備管理平台）**

專案名稱、Git Repository 與程式目錄統一使用 `DeviceHub`／`devicehub`。

## 1.2 專案願景

建立一套以 Raspberry Pi 5 為中央管理伺服器的跨設備管理平台，整合家中與外出設備的狀態監控、遠端操作、事件紀錄、歷史數據與自動化功能。

使用者可以透過 Web Dashboard 查看所有已加入管理系統的設備，也可以透過 Discord Bot 查詢狀態、執行部分常用操作，以及接收設備異常通知。

系統以 Tailscale 作為跨網路連線基礎，讓設備即使不在同一個區域網路，也能在適當的網路與權限設定下互相通訊。

本專案不以取代 HWiNFO 或 Synology DSM 的原生管理介面為目標，而是提供一個統一入口，負責跨設備狀態整合、遠端操作、任務追蹤與自動化。

## 1.3 核心目標

1.  在同一個介面查看不同設備的在線狀態。
2.  依照設備用途提供不同深度的監控項目。
3.  透過 Tailscale 管理家中與外出設備。
4.  整合目前的 Discord Wake-on-LAN 流程。
5.  建立可追蹤的遠端任務與事件紀錄。
6.  提供歷史數據與趨勢圖表。
7.  保留未來擴充服務管理、Docker 管理及自動化的能力。
8.  讓系統能逐步增加設備，而不必大幅修改整體架構。

## 1.4 設計原則

-   **設備導向：** 每台設備都是獨立的管理對象。
-   **監控分級：** 不同設備不必蒐集相同數量的資料。
-   **集中管理：** 共用同一套後端、資料庫、任務管理與權限系統。
-   **漸進開發：** 先完成穩定的監控與操作，再增加進階功能。
-   **低負擔：** 避免對 NAS、Pi 或桌機造成不必要的持續負載。
-   **安全優先：** 管理介面不直接暴露在公網；遠端操作採用明確授權及白名單；身分驗證從第一版就存在，不事後補上。
-   **單人使用為前提：** 本系統只有一位管理者，不建立多角色權限系統，把心力放在驗證、白名單與操作紀錄。
-   **可維護性：** 模組化設計，避免把所有邏輯集中在單一程式檔案。

------------------------------------------------------------------------

# 2. 現有環境與設備盤點

## 2.1 已知設備

| 設備            | 作業系統／平台  | 目前用途                           | 在本專案中的定位       |
| --------------- | --------------- | ---------------------------------- | ---------------------- |
| Raspberry Pi 5  | Raspberry Pi OS | 家中常駐小型電腦、網路服務         | 中央管理伺服器         |
| 家中桌機        | Windows 11 Pro  | 主要個人電腦                       | 主要監控與遠端操作對象 |
| 外出筆電        | Windows 11 Home | 外出使用，透過 Tailscale 連回家中  | 遠端設備與監控對象     |
| Synology DS220j | DSM             | 家庭網路儲存設備                   | 儲存設備監控對象       |
| 手機／其他設備  | 依實際平台      | 使用 Dashboard 或接收通知          | 可選擇性加入           |

## 2.2 網路環境

-   家中設備與外出筆電已使用 Tailscale 建立虛擬網路。
-   外出筆電可以透過 Tailscale 連回家中網路中的設備。
-   家中桌機目前可透過 Discord Bot（`power_bot`，執行於 Pi 5）進行喚醒、睡眠、關機與取消關機，詳見 2.4。
-   桌機啟動後，外出筆電使用 Windows `mstsc` 連線回桌機。
-   家中桌機為 Windows 11 Pro，可作為 Windows 原生遠端桌面主機。
-   外出筆電為 Windows 11 Home，可使用遠端桌面用戶端。

### 網路設計原則

1.  優先使用 Tailscale 私有網路存取管理平台及設備 Agent。
2.  不將 FastAPI 管理介面直接公開到一般公網。
3.  不假設所有 Tailscale 節點永遠在線。
4.  必須分開判斷網路連線狀態與 Agent 回報狀態。
5.  Wake-on-LAN 封包通常需要由能存取目標設備區域網路的節點發送，因此由家中的 Pi 5 或其他家中常駐節點執行較合適。
6.  遠端桌面連線仍由使用者透過 `mstsc` 執行；第一版不需要自行實作遠端桌面串流。
7.  **網路可達性判斷方式：** Windows 防火牆預設會阻擋 ICMP，因此不以 ping 作為唯一依據。採用以下方式，並分開記錄結果：
    -   **Tailscale 層：** Pi 5 執行 `tailscale status --json`，讀取節點是否在線與最後連線時間。
    -   **服務埠層：** 對指定 TCP 埠做連線檢查，例如桌機 22（SSH）、NAS 5000／5001（DSM）。桌機使用 22 而非 3389：探測埠應與系統實際依賴的能力一致（電源控制走 SSH），日後收緊 RDP 防火牆也不會讓系統誤判主機離線（沿用 `power_bot` 的設計）。
    -   兩者結果由狀態判斷邏輯綜合（見 5.3），檢查方式可依設備個別設定（見 9.3 `device_config`）。
8.  **連線方向：** Agent 一律主動連線至 Pi 5（outbound），Agent 本身不開放任何 inbound 監聽埠（見 8.4）。唯一例外是桌機的 Windows OpenSSH（sshd），作為電源控制通道：只接受 Pi 5 的金鑰，且綁定 forced command（`powerctl.ps1`），無法取得 shell（見 6.2）。

## 2.3 設備角色

### Raspberry Pi 5：中央管理伺服器

負責：

-   執行 FastAPI 後端。
-   提供 Web Dashboard API。
-   執行 Discord Bot。
-   儲存設備、事件、任務與歷史數據。
-   執行排程監控。
-   發送 Wake-on-LAN 封包。
-   接收各設備 Agent 回報。
-   執行後續自動化規則。

Pi 5 是系統核心，也是單一故障點（WOL、監控、通知都依賴它），應盡量保持服務穩定。第一版避免同時加入大量高頻率監控或重量級服務。Pi 5 本身的可用性監控見 5.4。

已確認的環境（Phase 0 檢查，2026-11-13）：Pi 5 Model B 8GB、Debian 13 trixie 64 位元、Python 3.13.5、SQLite 3.46.1、Tailscale 1.104.5、硬體 watchdog 可用；目前以 Wi-Fi 連線（建議日後改接有線網路）。

儲存媒介：目前為 **microSD（116GB）**。Phase 1 依 4.4 的寫入策略直接使用 microSD；若實測寫入量偏高，或進入 Phase 2 開始累積歷史資料前，改用 NVMe SSD（Pi 5 官方支援 NVMe 開機）。

### Windows 11 Pro 桌機：主要監控對象

可能蒐集：

-   CPU 使用率、核心資訊及頻率（依資料來源可用性）。
-   GPU 使用率與 VRAM 使用情況（依資料來源可用性）。
-   CPU／GPU 溫度與其他感測器（可評估串接 HWiNFO）。
-   RAM 使用量。
-   磁碟容量與使用率。
-   網路流量。
-   開機時間、運行時間。
-   Agent 狀態。
-   指定 Windows 服務或應用程式狀態（後續擴充）。

原則：不重新實作 HWiNFO 已經成熟的全部感測功能。先完成系統管理真正需要的指標；若需要更細緻的硬體數據，再研究 HWiNFO 可用的輸出或介面。

技術限制提醒：

-   `psutil` 在 Windows 上**無法取得溫度與 GPU 資料**（`sensors_temperatures()` 只支援 Linux／FreeBSD）。
-   NVIDIA GPU 可用 `pynvml`（NVML）取得使用率、VRAM 與溫度；AMD／Intel GPU 需另行評估。
-   CPU／主機板溫度需透過 LibreHardwareMonitor（可經 WMI 讀取）或 HWiNFO Shared Memory 取得，兩者都需要該程式常駐。
-   **Agent 必須在系統開機時啟動，而不是使用者登入後**（見 10.1）。否則 WOL 喚醒後桌機停在登入畫面時 Agent 不會回報，設備會一直顯示為 Partial、看不到監控資料。（WOL 成功判斷另有 SSH 22 埠探測，不會因此誤判逾時。）

### Windows 11 Home 外出筆電：遠端設備

可能蒐集：

-   在線狀態。
-   Agent 最後回報時間。
-   CPU、RAM 使用率。
-   磁碟容量。
-   網路流量。
-   Windows 版本與設備基本資訊。
-   Tailscale 可達性（需區分網路狀態與 Agent 狀態）。

筆電不一定要持續回報高頻率資料。可以依照是否接電、是否在使用、是否連上 Tailscale 等條件調整監控頻率，後續再決定。

**休眠辨識：** Agent 監聽 Windows 電源事件（以服務執行時為 `SERVICE_CONTROL_POWEREVENT`，以一般程式執行時為 `WM_POWERBROADCAST`）。進入休眠前（`PBT_APMSUSPEND`）送出「即將休眠」通知，恢復後（`PBT_APMRESUMEAUTOMATIC`）立即補送心跳。伺服器收到休眠通知後，心跳逾時改判為 `Sleeping`，不判為 `Offline`。

### Synology DS220j：基本監控對象

DS220j 為入門型 NAS，不預設其適合承擔額外的應用伺服器工作。

第一版可評估：

-   NAS 是否在線。
-   儲存空間使用量。
-   磁碟健康資訊（以 DSM 或支援介面實際可取得資料為準）。
-   基本系統資訊。
-   最後成功查詢時間。

可能資料來源（依優先順序）：

1.  **SNMP v3（優先）：** DSM 原生支援，可設定唯讀並加密驗證；Synology 提供 MIB，可取得磁碟狀態與溫度、儲存空間、系統資訊，且不需要 DSM 帳號。
2.  **DSM Web API：** 部分儲存與系統資訊 API 需要 administrators 群組權限才能呼叫，與「唯讀、最低權限」原則衝突。僅在 SNMP 無法取得所需資料時使用，並需評估帳號 2FA 對自動登入的影響。
3.  其他官方支援的監控介面。

實作前應先確認 DS220j 的 DSM 版本、可用 API、權限與回傳欄位，不應假設所有 Synology 機種都支援相同功能。

### 未來 Raspberry Pi 5 服務管理

若未來在 Pi 5 上使用 Docker 或部署更多服務，可將服務納入 B 類擴充：

-   Docker 容器狀態。
-   systemd 服務狀態。
-   FastAPI、Discord Bot 等應用程式狀態。
-   服務健康檢查。
-   服務日誌查詢。

第一版不必先建立完整 Docker 管理器。

## 2.4 現有程式：power_bot

專案目錄中的 `power_bot/` 是目前實際使用中的 Discord 電源控制 Bot，由三個檔案組成：

| 檔案                     | 執行位置 | 功能 |
| ------------------------ | -------- | ---- |
| `power_bot/bot.py`       | Pi 5     | Discord 斜線指令 `/wake`、`/sleep`、`/shutdown`、`/abort`、`/status`；送出 WOL 封包、以 TCP 22 探測主機、透過 SSH 送出動作代號 |
| `power_bot/powerlogic.py` | Pi 5（與 `bot.py` 放同一個資料夾） | `bot.py` 的純邏輯：abort 結果判讀、連續探測規則、失敗訊息；不依賴 discord 與網路，單元測試在 `power_bot/tests/` |
| `deploy/windows/powerctl.ps1`（0.7.0 前在 `power_bot/`） | 家中桌機 | sshd 的 forced command dispatcher，只接受白名單動作代號：`ping`、`sleep`、`shutdown`、`shutdown-force`、`abort`，並寫入稽核 log |

### 已具備、DeviceHub 直接沿用的設計

-   WOL 封包連送 3 次；主機已在線時不送封包。
-   以 TCP 連線探測取代 ping，不受 ICMP 封鎖影響。
-   電源控制採「雙層白名單」：Bot 只送出動作代號，桌機端 dispatcher 再次比對白名單；即使 Bot 被攻陷，能做的也只有白名單內的動作。
-   SSH 參數：`BatchMode=yes`、`StrictHostKeyChecking=yes`；`authorized_keys` 設定 `no-pty`、`no-port-forwarding` 等限制。
-   關機流程：送出 `shutdown /s /t 20` → 可取消窗口。`/t` 大於 0 時 Windows 隱含 `/f`，倒數結束後程式會被直接關閉、未存檔資料會遺失，程式擋不住（見 14.3 的決定）；倒數中取消是唯一的保護。「仍在線 → 強制關機」只在倒數結束後主機仍在線時才會出現（例如有人在桌機或 Discord 執行 `shutdown /a`，或關機很慢），不是因為程式阻擋。
-   `OWNER_ID` 白名單；按鈕互動另外再驗證一次身分（按鈕不繼承斜線指令的權限檢查）。
-   失敗細節（可能含內網位址、路徑）只寫入 Pi 本機 log，不回傳到 Discord。
-   預設回應不設為 ephemeral，讓 Discord 頻道保留操作紀錄。

### 已知待修正的小問題

-   `bot.py` 的 `PC_LAN_IP` 為 `192.168.0.123`，但 `powerctl.ps1` 安裝說明的驗證指令使用 `192.168.0.124`，需確認實際 IP 並統一。
-   `powerctl.ps1` 安裝說明第 5 點提到的 `SLEEP_CMD`，在 `bot.py` 中已改名為 `CMD_SLEEP`。
-   MAC、IP、Guild ID、Owner ID 等設定寫死在程式中；併入 DeviceHub 時改由 `.env` 與 `devices` 資料表提供。

### 在 DeviceHub 中的定位

-   **Phase 1～2：** `power_bot` 照原樣繼續運作，是 Discord 端唯一的電源控制入口。
-   **Phase 1：** 將 `send_magic_packet()`、`is_online()` 的做法移入後端 `wol_service`／`reachability_service`，讓 Web 端也能喚醒。
-   **Phase 3：** 將 `run_ssh()` 與關機等待邏輯移入後端 `power_adapter`，`power_bot` 改為呼叫 DeviceHub API 的薄殼，**指令名稱與互動流程維持不變**；`powerctl.ps1` 不需修改，移入 `deploy/windows/`（見 6.4）。

------------------------------------------------------------------------

# 3. 功能範圍與優先級

本專案採用 A 為主、B 為擴充的方向。

-   **A：DeviceHub 設備管理**
-   **B：DeviceHub 服務管理**

## 3.1 A：設備管理（主要功能）

### 設備總覽

-   顯示所有已註冊設備。
-   顯示設備名稱、類型、作業系統。
-   顯示在線、離線、部分連線等狀態。
-   顯示最後回報時間。
-   顯示各設備最重要的摘要數據。
-   提供設備詳細頁面的入口。
-   提供常用遠端操作入口。

### 設備詳細資訊

每台設備可以有不同的資訊區塊：

-   基本資訊。
-   網路資訊。
-   硬體資訊。
-   系統資源使用率。
-   儲存空間。
-   歷史趨勢。
-   事件紀錄。
-   支援的遠端操作。
-   監控設定。

### 遠端操作

第一版優先考慮：

-   Wake-on-LAN（含等待上線確認）。
-   查看設備狀態。
-   確認桌機是否已啟動。
-   查看 Agent 是否正常回報。
-   查看遠端桌面連線所需的基本資訊。

後續可依設備與權限加入：

-   睡眠。
-   正常關機、取消關機，以及被阻擋時的強制關機（目前已由 `power_bot` 提供，Phase 3 移入後端）。
-   重新啟動。
-   特定服務啟停。
-   其他經過白名單定義的安全操作。

所有會影響設備運作的操作都應有權限檢查、必要的確認流程及執行紀錄。

## 3.2 B：服務管理（後續擴充）

服務管理以「設備上運行的服務」為管理對象，而非設備本身。

可能納入：

-   Raspberry Pi 的 systemd 服務。
-   Discord Bot。
-   FastAPI Server。
-   Python 背景程式。
-   未來 Docker 容器。
-   Windows 服務。
-   NAS 支援的套件或服務狀態（依 DSM API 能力）。

後續功能：

-   服務運行狀態。
-   服務最後啟動時間。
-   服務運行時間。
-   健康檢查。
-   服務日誌。
-   經授權的啟動、停止與重新啟動。
-   Docker 容器資源使用情況（若未來使用 Docker）。

## 3.3 功能優先級表

「預計版本」對應第 14 節的版本里程碑。

| 功能 | 優先級 | 預計版本 |
| ---- | ------ | -------- |
| 設備註冊與列表 | P0 | 已完成 |
| 使用者驗證（Tailscale 身分） | P0 | 已完成 |
| Agent Token 驗證 | P0 | 已完成 |
| Agent 心跳與最後回報時間 | P0 | 已完成 |
| 設備在線狀態與狀態轉換紀錄 | P0 | 已完成 |
| Windows 桌機基本監控 | P0 | 已完成 |
| Pi 基本監控 | P0 | 已完成 |
| Web Dashboard | P0 | 已完成 |
| Wake-on-LAN（Web 觸發 + 上線確認） | P0 | 已完成 |
| 原始資料保留清理與資料庫備份 | P0 | 已完成 |
| 歷史數據彙整與圖表 | P1 | 已完成 |
| 電源操作移入後端（睡眠、關機、取消、強制關機） | P1 | 0.7.0 |
| 任務中心（完整） | P1 | 0.7.0 |
| 事件中心與通知 | P1 | 0.8.0 |
| 中央伺服器外部存活監控 | P1 | 0.8.0 |
| Discord Bot 整合（改為薄殼） | P1 | 0.8.x |
| 筆電 Agent 與休眠辨識 | P1 | 0.9.0 |
| NAS 基本監控 | P1 | 0.9.0 |
| 簡易自動化規則 | P2 | 不排程 |
| HWiNFO／LibreHardwareMonitor 感測整合 | P2 | 不排程 |
| 網路拓樸 | P2 | 不排程 |
| 效能分析 | P2 | 不排程 |
| 服務管理 | P2 | 不排程 |
| Docker 管理 | P3 | 有需求時 |

P0/P1/P2/P3 是規劃優先級，不代表所有功能都必須在同一個版本完成。

Wake-on-LAN 是目前每天實際使用的流程，因此提前至 Phase 1，讓 MVP 一上線就有實用價值；實作直接沿用 `power_bot` 已驗證的做法。遷移期間 `power_bot` 維持運作（見 2.4、6.4）。

------------------------------------------------------------------------

# 4. 監控設計

## 4.1 依設備設定監控深度

不採用所有設備統一監控項目的方式，而是讓每台設備有自己的監控設定（儲存於 `device_config`，見 9.3）。

| 監控項目     | Windows 桌機 | 外出筆電   | DS220j           | Pi 5         |
| ------------ | ------------ | ---------- | ---------------- | ------------ |
| 在線狀態     | 完整         | 完整       | 完整             | 完整         |
| Agent 心跳   | 是           | 是         | 不需要（輪詢）   | 本機服務狀態 |
| CPU 使用率   | 詳細         | 基本       | 基本或可取得項目 | 基本         |
| RAM 使用率   | 詳細         | 基本       | 基本或可取得項目 | 基本         |
| CPU/GPU 溫度 | 視資料來源   | 可選       | 視支援程度       | CPU 溫度     |
| GPU 使用率   | 可選         | 可選       | 不適用           | 不適用       |
| 磁碟容量     | 詳細         | 基本       | 儲存池／磁碟容量 | 基本         |
| 磁碟健康     | 視系統能力   | 視系統能力 | 優先評估         | 視硬體能力   |
| 網路流量     | 詳細         | 基本       | 基本             | 基本         |
| 歷史圖表     | 完整         | 精簡       | 精簡             | 精簡         |
| 服務監控     | 後續         | 可選       | 視 DSM 能力      | 後續         |

## 4.2 監控頻率

第一版可先採取保守設定，再根據實際負載調整。

建議起始值：

| 資料類型         | 採集頻率             | 寫入資料庫頻率                   |
| ---------------- | -------------------- | -------------------------------- |
| Agent 心跳       | 15～30 秒            | 只更新記憶體；每 60 秒批次寫入 `device_status` |
| CPU/RAM 基本指標 | 15～30 秒            | 每 60 秒寫入一筆（取區間平均）   |
| 狀態轉換         | 發生時               | 立即寫入 `device_status` 與 `status_history` |
| 磁碟容量         | 5～15 分鐘           | 同採集頻率                       |
| NAS 狀態         | 1～5 分鐘            | 同採集頻率                       |
| 網路可達性檢查   | 30～60 秒            | 只在狀態變化時寫入               |
| 硬體感測器       | 依資料來源與負載評估 | ---                              |
| 歷史彙整         | 每 5 分鐘、每日      | ---                              |

以上是初始規劃，不是硬性限制。設備離線、筆電休眠或網路不穩時，系統必須容許資料缺漏，不應將缺漏直接解讀為零。

## 4.3 資料保存策略

若每台設備每幾秒都寫入資料庫，長期可能造成資料量快速增加，也會加速 Pi 儲存媒介的耗損。

分層保存（預設值，可在設定中調整）：

| 資料層               | 資料表                          | 預設保留期限   |
| -------------------- | ------------------------------- | -------------- |
| 原始監控資料         | `metrics`                       | 7 天           |
| 5 分鐘彙整           | `metrics_rollup`（bucket=5m）   | 90 天          |
| 每日統計             | `metrics_rollup`（bucket=1d）   | 2 年           |
| 狀態轉換紀錄         | `status_history`                | 2 年           |
| 任務與事件紀錄       | `tasks`、`events`               | 1 年（可調整） |

實作原則：

-   **保留清理排程從 Phase 1 開始執行**，不等到後期，避免資料先累積再處理。
-   每次寫入時，一列包含該設備的所有指標（寬表），不是每個指標各寫一列（見 9.5）。
-   寫入頻率與方式見 4.4。

初期採用 SQLite。當設備數量、寫入量或多人使用需求增加，再評估 PostgreSQL。

## 4.4 儲存寫入策略（降低 microSD 耗損）

更新一列資料一樣是一次磁碟寫入，因此「每次心跳更新 `device_status`」並不省寫入。採用以下策略：

-   **心跳只進記憶體：** 後端在記憶體中保存每台設備的最新狀態與指標；Dashboard 與 API 直接讀取記憶體。
-   **定時批次寫入：** 每 60 秒把所有設備的 `device_status` 與 `metrics` 合併成**一次交易**寫入。
-   **重要變化立即寫入：** 狀態轉換（例如 Online → Offline）、任務狀態變更立即寫入，不等批次。
-   **重啟時的取捨：** 後端重啟最多遺失最近 60 秒的指標；`last_seen_at` 等狀態在下一次心跳就會恢復，可以接受。
-   **SQLite 設定：** `journal_mode=WAL`、`synchronous=NORMAL`（減少強制同步次數；斷電時最多遺失最後一次交易，不會損壞資料庫）。

估算：Phase 1 約 2 台設備，一天約 1,440 次交易；以每次數個 4KB 頁面再乘上數倍放大估計，一年約 10～20 GB，對 128GB microSD 的壽命影響很小。部署後以 `/proc/diskstats` 實測一週寫入量，再決定是否需要更換 SSD。

系統層級的寫入另外處理（選用）：

-   **Log2RAM** 或把 journald 設為 `Storage=volatile`／限制 `SystemMaxUse`，可減少作業系統日誌對 microSD 的寫入。它只處理 `/var/log`，**不適用於資料庫**：資料庫若放在記憶體中，當機或斷電就會全部遺失。
-   Swap 已使用 zram（在記憶體中），不會寫入 microSD。

### 評估過但不採用的方案

| 方案 | 不採用的原因 |
| ---- | ------------ |
| 雲端資料庫（例如 Supabase） | 家中網路斷線時監控跟著失效，而網路異常正是最需要監控的時候；資料離開家中網路，違反「不暴露、私有網路」原則；免費方案閒置會被暫停；對幾台設備而言依賴過重 |
| 在 DS220j 上自架 Supabase／PostgreSQL | DS220j 只有 512MB 記憶體且不支援 Docker，Supabase 自架需要約 10 個容器與數 GB 記憶體 |
| SQLite 檔案放在 NAS（SMB／NFS） | 網路檔案系統的檔案鎖不可靠，SQLite 容易損壞；且每分鐘寫入會讓 NAS 硬碟無法休眠，增加耗損與噪音 |

NAS 的角色是**每日備份的存放位置**（一天寫入一次），不是即時資料庫。

------------------------------------------------------------------------

# 5. 在線狀態與健康檢查

## 5.1 不應只依賴單一在線指標

系統應區分：

1.  **Network Reachability：** 是否能透過網路連到設備（Tailscale 狀態與 TCP 埠檢查，見 2.2）。
2.  **Agent Heartbeat：** Agent 是否定期回報。
3.  **Service Health：** 指定服務是否能正常回應。
4.  **Device State：** 是否有足夠資訊判斷設備正在運作、休眠或離線。

Tailscale 節點顯示在線，不等於 Agent 一定正常；Agent 沒有回報，也不一定代表設備已離線。

## 5.2 建議狀態

| 狀態     | 意義                                               |
| -------- | -------------------------------------------------- |
| Online   | 設備確定正在運作，且主要檢查皆正常                 |
| Partial  | 設備可確認在運作，但部分檢查失敗                   |
| Offline  | 在設定的檢查條件與逾時時間下無法確認設備可達       |
| Unknown  | 尚未取得足夠資料                                   |
| Sleeping | 收到 Agent 的休眠通知後，心跳中斷時使用此狀態      |

狀態判斷應保留最後成功時間與失敗原因，避免只顯示一個容易誤解的紅色或綠色標記。

## 5.3 狀態判斷矩陣

**有 Agent 的設備（桌機、筆電）：**

| 網路可達性 | Agent 心跳 | 綜合狀態 | 說明 |
| ---------- | ---------- | -------- | ---- |
| 成功       | 正常       | Online   | --- |
| 成功       | 逾時       | Partial  | 設備可達但 Agent 異常（例如停在登入畫面而 Agent 未以開機啟動、Agent 當掉） |
| 失敗       | 正常       | Partial  | 設備確實在運作，網路檢查方式可能有問題（例如防火牆擋住檢查埠） |
| 失敗       | 逾時       | Sleeping／Offline | 最後收到休眠通知且之後未恢復則為 Sleeping，否則為 Offline |
| 無資料     | 無資料     | Unknown  | 剛註冊或系統剛啟動 |

**無 Agent 的設備（NAS）：**

| 網路可達性 | SNMP／API 查詢 | 綜合狀態 |
| ---------- | -------------- | -------- |
| 成功       | 成功           | Online   |
| 成功       | 失敗           | Partial  |
| 失敗       | 失敗           | Offline  |

**Pi 5（中央伺服器本機）：** 後端能執行即代表設備在運作；本機服務健康檢查失敗時為 Partial。

**誤報抑制：** 必須連續失敗 N 次（預設 3 次，可在 `device_config` 設定）才轉為 Offline／Partial。每次狀態轉換都寫入 `status_history`；狀態不變但原因改變時（例如離線的原因由「Agent 停止回報」變成「連不上設備」）也寫一筆，`from_status` 與 `to_status` 相同。

## 5.4 中央伺服器自我監控

Pi 5 是單一故障點，Pi 本身當機時系統無法自行發出通知，因此需要外部機制：

-   **systemd：** FastAPI 與 Discord Bot 以 systemd 管理，設定 `Restart=always`；可啟用 Pi 的硬體 watchdog。
-   **外部存活監控（dead man's switch）：** Pi 定期向外部服務（例如 healthchecks.io）發送存活 ping；超過時間沒收到，由外部服務以 Email 等方式通知。ping 內容不含任何設備資訊。
-   **Agent 反向偵測：** 桌機 Agent 若連續無法連上 Pi，在本機記錄錯誤並可顯示 Windows 通知。

------------------------------------------------------------------------

# 6. 遠端操作與任務中心

## 6.1 Wake-on-LAN 工作流程

目前使用 Discord Bot 喚醒桌機的功能將整合進新系統。Phase 1 先完成 Web 觸發，Phase 3 再整合 Discord。

流程：

1.  使用者從 Web Dashboard 或 Discord Bot 發出喚醒請求。
2.  後端確認使用者身分及目標設備。
3.  若目標設備已是 Online，直接回報「已在線」並結束任務，不送封包。判斷方式是當下對探測埠再探測一次（監控的結論最多可能是 45 秒前的）；沒有探測埠的設備則看 Agent 心跳。
4.  若同一設備已有進行中的 WOL 任務，回傳該任務，不重複建立（避免連點產生多筆任務）。
5.  後端建立一筆任務紀錄。
6.  Raspberry Pi 5 在家中網路發送 Wake-on-LAN 封包（依 `devices.mac_address` 與 `devices.wol_broadcast`；設備沒有填廣播位址時用 `DEVICEHUB_WOL_BROADCAST`，預設 `255.255.255.255`），間隔 0.3 秒連送 3 次，避免封包遺失。
7.  系統每 3 秒探測一次，等待桌機上線（預設逾時 90 秒，沿用 `power_bot` 的實測值，可依設定調整）。
8.  符合以下任一條件即判定成功：
    -   探測埠（預設 SSH 22）可連線：代表系統已開機，且電源控制通道可用。
    -   桌機 Agent 回報心跳（Agent 須在開機時啟動，不依賴使用者登入）。
9.  後端更新任務結果，並記錄以哪一個條件判定成功（`tasks.success_reason`）。
10. Web Dashboard 顯示結果。
11. Discord Bot 可選擇回覆成功或失敗通知（Phase 3）。

### 任務狀態

-   Pending：等待執行。
-   Running：執行中。
-   AwaitingConfirmation：等待使用者決定（例如倒數結束後主機仍在線，等待是否強制關機）；有時效，逾時視為放棄。
-   Succeeded：成功。
-   Failed：失敗。
-   Timeout：等待逾時。
-   Cancelled：取消。

不能只因為 WOL 封包已送出就宣稱桌機成功開機。應以後續網路檢查或 Agent 回報作為成功判斷依據。

### WOL 前置條件（Phase 0 確認）

-   BIOS／UEFI 已啟用 Wake on LAN（或 Power On by PCI-E）。
-   Windows 網卡內容已啟用「允許此裝置喚醒電腦」與「只允許 Magic Packet 喚醒電腦」。
-   已關閉 Windows「快速啟動」，避免關機後無法被喚醒（`powercfg /hibernate off` 會一併關閉快速啟動，也讓「睡眠」不會變成「休眠」）。
-   已從 Pi 5 實際測試成功喚醒（`power_bot` 的 `/wake` 已在使用，可視為已驗證；仍需確認 S5 關機狀態下也能喚醒）。

## 6.2 電源操作（睡眠、關機、取消）

電源操作沿用 `power_bot` 已驗證的 **SSH forced command 通道**，不透過 Agent 拉取任務執行。理由：

-   sshd 是 Windows 系統服務，**桌機停在登入畫面時也能操作**。
-   不依賴自行撰寫的 Agent 是否正常運作。
-   已有雙層白名單：後端只送出動作代號，桌機端 `powerctl.ps1` 再次比對白名單，白名單外的一律拒絕並記錄。

通道規格：

-   Pi 5 以專用 SSH 金鑰連線至桌機，參數 `BatchMode=yes`、`StrictHostKeyChecking=yes`、`ConnectTimeout=10`。
-   桌機 `authorized_keys` 為該金鑰設定 `command="...powerctl.ps1"`、`no-pty`、`no-port-forwarding`、`no-agent-forwarding`、`no-X11-forwarding`、`no-user-rc`。若帳號為系統管理員，需使用 `C:\ProgramData\ssh\administrators_authorized_keys` 並修正 ACL。
-   允許的動作代號：`ping`、`sleep`、`shutdown`、`shutdown-force`、`abort`。後端以常數定義，**絕不把使用者輸入傳入 SSH 指令**。
-   SSH 錯誤輸出只寫入 Pi 本機 log，不回傳給 Web 或 Discord。

各操作流程：

| 操作 | 流程 | 成功判斷 |
| ---- | ---- | -------- |
| 睡眠 | 已離線則直接回報；送出 `sleep` | 40 秒內探測不到主機 |
| 關機 | 送出 `shutdown`（`/s /t 20`，20 秒倒數；倒數結束後程式會被直接關閉）→ 開放 15 秒取消窗口 → 等待最多 60 秒 | 探測不到主機 |
| 倒數後仍在線 | 仍在線（例如倒數中被 `shutdown /a` 取消、或關機很慢）→ 任務進入 AwaitingConfirmation，提供「強制關機」選項（300 秒內有效） | 使用者確認後送出 `shutdown-force`，45 秒內離線 |
| 取消關機 | 送出 `abort`；回應 `nothing pending` 表示已無可取消的關機 | 依 dispatcher 回應 |
| 控制通道檢查 | 送出 `ping` | 回應 `ok` |

各秒數（`SHUTDOWN_GRACE` 等）須與 `powerctl.ps1` 的設定一致，並集中定義在設定檔中。取消窗口刻意小於實際倒數，保留 SSH 往返的時間。

## 6.3 其他遠端操作

後續可加入：

-   重新啟動（於 `powerctl.ps1` 白名單新增 `restart`）。
-   指定服務啟動或停止（透過 Agent 拉取任務，見 8.4）。
-   取得服務狀態。
-   其他明確定義的管理任務。

安全原則：

-   不提供任意 Shell 指令執行介面。
-   只允許後端白名單內的操作。
-   高影響操作要求再次確認。
-   任務記錄執行者（`requested_by`）、目標設備、操作種類、參數、時間與結果。
-   Agent 僅取得完成工作所需的最低權限。
-   不將管理密碼、API Token 或私鑰寫入程式碼或 Git 儲存庫。

## 6.4 Discord Bot 定位

Discord 與 Web Dashboard 共用同一套後端，不應各自實作一套設備管理邏輯。

### Web Dashboard

主要負責：

-   完整設備總覽。
-   詳細監控資料。
-   歷史圖表。
-   設備設定。
-   遠端操作。
-   任務與事件查詢。
-   自動化規則設定。

### Discord Bot

主要負責：

-   快速查詢設備狀態。
-   喚醒桌機。
-   可選擇執行少數經授權的操作。
-   接收異常通知。
-   回報任務成功、失敗或逾時。

Discord 不需要呈現完整歷史圖表，也不應成為唯一的管理入口。

### Discord Bot 架構與權限

-   Bot 為獨立 process，透過 HTTP 呼叫 FastAPI，不直接存取資料庫。
-   Bot 使用專屬的**服務 Token**呼叫 API，與 Agent Token 分開，可單獨撤銷。
-   呼叫 API 時附上發起指令的 Discord 使用者 ID，後端記錄為任務的 `requested_by`。
-   **白名單：** 只接受指定的 Discord 使用者 ID，且只在指定的伺服器（guild-only 斜線指令）中回應；其他人的指令一律拒絕並記錄。按鈕互動需另外再驗證一次身分。
-   高影響操作（關機、強制關機）使用 Discord 按鈕確認，按鈕有時效，流程沿用 `power_bot`（見 6.2）。
-   Discord 帳號被盜等同於可以操作設備：Discord 帳號須啟用 2FA，且 Discord 端可執行的操作範圍應小於 Web 端。

### power_bot 遷移策略

1.  **0.7.0 完成前（原 Phase 1～2）：** `power_bot` 維持原狀運作，不中斷目前的使用方式。Web 端 WOL 與 `power_bot` 同時存在，兩者都只是送封包與探測，不會互相干擾。
2.  **0.7.0 與 0.8.x（原 Phase 3）：** 第 1 步在 0.7.0，其餘在 0.8.x。
    1.  後端完成 `power_adapter`（移植 `run_ssh()`、`wait_until_offline()` 與關機流程）並提供 API。
    2.  `power_bot` 的指令改為呼叫 DeviceHub API，保留 `/wake`、`/sleep`、`/shutdown`、`/abort`、`/status` 的名稱與按鈕互動；`/status` 改為顯示 DeviceHub 的綜合狀態。
    3.  `power_bot` 不再持有桌機 SSH 金鑰，金鑰只由後端使用。
    4.  保留舊版 `bot.py` 作為備援，並行測試一段時間。
3.  確認穩定後移除舊版直接操作的程式碼；`power_bot/` 併入專案的 `discord_bot/`。
4.  `powerctl.ps1` 不需修改，移至 `deploy/windows/` 統一管理。

### 決定：保留 Discord Bot，但較少使用（2026-11-17）

2026-11-14 曾記下「日後可能少用或停用 `power_bot`」。2026-11-17 決定：**Bot 保留，Web Dashboard 是主要入口，Bot 變成較少使用的入口**。影響如下：

-   **0.7.0** 只做後端電源控制與 Web 按鈕，期間 Bot 不動。舊 Bot 自己持有 SSH 金鑰、直接連線桌機，與後端並存不會互相干擾；差別只在 Bot 發起的操作不會出現在任務中心與操作紀錄。
-   **Bot 的改寫排在通知之後（0.8.x）**，範圍縮到最小：改為呼叫後端 API、加服務 Token、寫死的值移入 `.env`、拿掉 Bot 上的 SSH 金鑰，不加新指令。它沿用 0.8.0 建立的 Discord 設定。
-   **通知管道** 先用 Discord；通知介面做成可替換，日後可改用其他推播服務。
-   **手機操作：** 臨時需要時仍可用 Bot，響應式手機介面維持不排程。
-   **備援：** Bot 也跑在 Pi 上，Pi 故障時兩個入口同樣無法使用。

------------------------------------------------------------------------

# 7. 進階功能規劃

## 7.1 Event Center --- 事件中心

集中記錄系統發生的重要事件。事件中心以 Phase 1 起就存在的 `status_history` 為基礎建立。

例如：

-   設備上線或離線。
-   Agent 停止回報。
-   NAS 儲存空間超過門檻。
-   磁碟健康狀態異常。
-   Pi 服務健康檢查失敗。
-   WOL 任務成功或逾時。
-   使用者執行遠端操作。
-   未授權的 Agent／Discord 請求。

事件應包含：

-   事件種類。
-   發生時間（首次與最後一次）。
-   來源設備。
-   嚴重程度。
-   事件內容。
-   去重鍵（同一個未解決的異常只保留一筆事件，累加發生次數）。
-   是否已通知。
-   是否已確認、是否已處理。

## 7.2 Remote Task Center --- 遠端任務中心

統一管理從 Web 與 Discord 發出的操作。

應能查看：

-   任務 ID。
-   發起來源與發起者。
-   目標設備。
-   操作種類與參數。
-   發起時間。
-   開始與完成時間、逾時期限。
-   執行狀態。
-   結果、成功判斷依據或錯誤原因。

## 7.3 Performance Analytics --- 效能分析

提供設備歷史趨勢：

-   CPU 使用率。
-   RAM 使用率。
-   GPU 使用率（若可取得）。
-   網路流量。
-   儲存空間使用趨勢。
-   設備在線時間（由 `status_history` 計算）。

第一版以清楚的折線圖與時間範圍選擇為主，不需要一開始就開發複雜的效能評分系統。

## 7.4 Network Topology --- 網路拓樸

以視覺化方式顯示設備關係：

-   家中設備。
-   外出設備。
-   Tailscale 連線狀態。
-   中央管理伺服器。
-   設備最後回報時間。

拓樸圖應呈現系統實際掌握的連線資訊，不可將「同在 Tailscale 網路」誤畫成所有設備之間都有直接連線。

## 7.5 Automation Center --- 自動化中心

以觸發條件、判斷條件與動作組成規則。

例如：

-   NAS 容量超過指定比例時通知。
-   桌機離線超過指定時間時產生事件。
-   Pi 服務健康檢查失敗時通知。
-   每日產生設備狀態摘要。
-   WOL 任務逾時時發送 Discord 通知。

自動化功能應有啟用／停用開關、執行紀錄與通知頻率限制，避免錯誤規則造成大量通知。

## 7.6 Service Manager --- 服務管理

待設備監控穩定後再加入。

第一個適合的目標是 Raspberry Pi 5：

-   systemd 服務列表。
-   服務狀態。
-   服務啟動時間。
-   健康檢查。
-   受控的重啟操作。
-   日誌查詢。

未來若 Pi 5 使用 Docker，再加入：

-   容器列表。
-   容器狀態。
-   CPU／記憶體使用量。
-   容器日誌。
-   經授權的啟動、停止、重新啟動。

DS220j 不預設支援或承擔 Docker 管理工作。

------------------------------------------------------------------------

# 8. 系統架構

## 8.1 高階架構

``` text
  Web Browser (Desktop / Laptop / Phone)              Discord
                  |                                      |
        Tailscale + tailscale serve (HTTPS)      Discord Bot（Pi 5，獨立 process）
        附加使用者身分 header                            |  服務 Token
                  |                                      |
                  v                                      v
  +---------------------------------------------------------------------+
  |              FastAPI Server（Raspberry Pi 5，單一 worker）           |
  |                                                                     |
  |  Auth | Device / Agent API | Task Manager | Event Manager           |
  |  Scheduler（連線檢查、NAS 輪詢、WOL 等待、彙整與清理、備份）        |
  |  Pi Monitor（讀取本機狀態）                                         |
  |                         |                                           |
  |                  Database Layer --> SQLite (WAL)                    |
  +---------------------------------------------------------------------+
        ^                    ^                   |            |               |
        | 心跳 + 拉取任務     | 心跳 + 拉取任務    | SNMP v3    | WOL           | SSH（動作代號）
        | (Agent 主動連線)    | (經 Tailscale)     v            v 區網廣播      v forced command
  Windows Agent        Windows Agent         DS220j       +---------------------------+
  家中桌機             外出筆電                           | 家中桌機                  |
                                                          | sshd -> powerctl.ps1      |
                                                          +---------------------------+
```

Agent 只與 API 溝通，不直接存取資料庫。電源操作經由 SSH forced command 通道，與 Agent 無關（見 6.2）。

## 8.2 後端模組

建議將後端拆成下列模組：

| 模組                 | 職責                                                   |
| -------------------- | ------------------------------------------------------ |
| Auth                 | 使用者（Tailscale 身分）、Agent Token 與服務 Token 驗證 |
| Device Manager       | 設備註冊、資訊、設定與狀態                             |
| Status Evaluator     | 依 5.3 的狀態矩陣計算綜合狀態並記錄狀態轉換            |
| Reachability Checker | Tailscale 節點狀態與 TCP 埠檢查                        |
| Monitoring Service   | 接收與整理監控數據                                     |
| Agent Manager        | Agent 心跳、回報與任務下發                             |
| Task Manager         | 遠端任務建立、執行與追蹤                               |
| WOL Service          | 發送 Magic Packet 並等待上線                           |
| Power Adapter        | 透過 SSH forced command 送出電源動作代號並等待結果     |
| Event Manager        | 事件建立、去重、查詢與通知                             |
| Notification Service | Discord 等通知管道                                     |
| Scheduler            | 定期監控、彙整、清理、備份與自動化排程                 |
| NAS Adapter          | SNMP v3（優先）／DSM API 整合                          |
| Database Layer       | 資料存取與資料模型                                     |

**Scheduler 執行方式：** 第一版 FastAPI 以單一 uvicorn worker 執行，Scheduler 是同一個 process 內的幾個 asyncio 背景迴圈（批次寫入、連線檢查、彙整與清理、Pi 本機採集、每日備份；見 `server/app/main.py`），不使用 APScheduler。若日後改為多個 worker，必須把 Scheduler 拆成獨立 process，否則排程工作會被重複執行。

## 8.3 前端架構

第一版使用 Web 技術：

-   Jinja2 模板（由 FastAPI 輸出）。
-   HTML、CSS、JavaScript，不使用前端建置工具。
-   自行撰寫的 CSS 元件，不使用 Bootstrap；字型由 `/static/fonts` 提供，不載入外部資源。
-   自行撰寫的 SVG 折線圖（`static/js/chart.js`），不使用 Chart.js。
-   即時更新第一版採定時輪詢（每 5 秒）；確有需要時再改用 SSE 或 WebSocket。

選擇 Web Dashboard 的原因：

-   Windows、手機、平板都能使用。
-   不需要為每種裝置開發獨立 GUI。
-   與 FastAPI 整合直接。
-   未來可逐步加入響應式版面。
-   適合跨網路存取。

## 8.4 通訊方式

-   **HTTP API：** 設備註冊、資料查詢、任務建立。
-   **Dashboard 更新：** 第一版以定時輪詢 REST API；需要時再加入 SSE／WebSocket。
-   **Agent 心跳：** Agent 定期以 HTTPS POST 回報，由 Agent 主動連線。
-   **電源控制（SSH）：** Pi 5 以 SSH 連至桌機，只送出白名單動作代號，由 `powerctl.ps1` 執行（見 6.2）。
-   **其他任務下發（拉取模式）：** 電源以外的任務（例如未來的服務啟停），由心跳的回應附帶該 Agent 的待執行任務；Agent 執行後再呼叫 API 回報結果。Agent 不開放任何監聽埠，筆電在任何網路環境下都能運作。若需要更即時，可改為 long-polling，仍維持 Agent 主動連線。
-   **SNMP v3／DSM API：** NAS 資料取得。
-   **Discord API：** Bot 指令與通知。

### Agent 協定版本

-   每次心跳都帶 `agent_version` 與 `protocol_version`。
-   後端對 protocol 至少向下相容一個版本；遇到過舊的 Agent 仍接受基本心跳，但在 Dashboard 標示「需要更新」。
-   心跳與指標的 payload 結構定義在共用套件 `shared/`（見第 13 節），伺服器與 Agent 使用同一份 schema。

## 8.5 技術選型

| 項目               | 選擇                               | 備註 |
| ------------------ | ---------------------------------- | ---- |
| Python             | 3.13（Pi OS 內建 3.13.5）          | 伺服器與 Agent 使用相同版本；官方支援至 2029-10 |
| 套件與環境管理     | uv（workspace）                    | 筆電與 Pi 共用同一份 `uv.lock`，環境一致 |
| 程式品質           | ruff（lint + 格式化）、pytest      | --- |
| Web 框架           | FastAPI + Uvicorn（單一 worker）   | 只綁定 `127.0.0.1`，對外由 `tailscale serve` 提供 HTTPS |
| 資料驗證           | Pydantic v2                        | Agent payload schema 放在 `shared/` |
| ORM                | SQLAlchemy 2.x                     | --- |
| Migration          | Alembic                            | 從第一張資料表開始使用 |
| 資料庫             | SQLite（WAL 模式）                 | --- |
| 排程               | asyncio 背景迴圈                   | 與 FastAPI 同一 process；不使用 APScheduler |
| 前端               | Jinja2 + 自寫 CSS／JavaScript + 自寫 SVG 圖表 | 無建置流程；不使用 Bootstrap 與 Chart.js |
| Discord            | discord.py                         | 沿用 `power_bot` 的斜線指令與按鈕寫法 |
| 電源控制           | OpenSSH（Pi 端 `ssh` 指令，`asyncio.create_subprocess_exec`）+ 桌機 `powerctl.ps1` | 沿用 `power_bot`；不經 shell 組字串 |
| Agent 系統資訊     | psutil、pynvml（NVIDIA）           | 溫度另外評估 |
| NAS                | pysnmp（SNMP v3）                  | --- |
| Pi 部署            | systemd unit（`Restart=always`）   | --- |
| Windows Agent 部署 | PyInstaller 打包成 exe，由 WPF 安裝程式（內含 Inno Setup 引擎）安裝，以工作排程器「系統啟動時」觸發 | 不依賴使用者登入；不使用 Windows 服務（NSSM／pywin32） |

------------------------------------------------------------------------

# 9. 資料庫初步設計

第一版使用 SQLite，schema 變更一律透過 Alembic migration。

## 9.0 通用規範

-   所有時間一律以 **UTC** 儲存，Dashboard 顯示時再轉為本地時區。
-   `last_seen_at` 等判斷狀態的時間，一律使用**伺服器收到資料的時間**，不信任 Agent 端時鐘；Agent 回報的時間只作參考。
-   彈性欄位（設備能力、任務參數、額外指標）以 JSON 文字欄位儲存。

## 9.1 devices

設備基本資料。

| 欄位              | 說明 |
| ----------------- | ---- |
| id                | 內部設備 ID（AUTOINCREMENT：設備刪除後 id 不會再發給新設備） |
| name              | 設備名稱 |
| device_type       | desktop / laptop / nas / raspberry_pi |
| hostname          | 主機名稱 |
| os_name           | 作業系統 |
| os_version        | 系統版本 |
| network_location  | 網路位置：home（與 Pi 同區網，以 `lan_ip` 探測，可用 WOL）/ remote（只經 Tailscale，以 `tailscale_address` 探測）；由使用者選擇，不從位址格式推測，預設 home |
| tailscale_node_id | Tailscale 節點 ID（用來對應 `tailscale status` 的結果） |
| tailscale_address | MagicDNS 名稱或 Tailscale IP，用於網路可達性檢查 |
| lan_ip            | 區網 IP（選填） |
| mac_address       | 網卡 MAC 位址（WOL 用） |
| wol_broadcast     | WOL 廣播位址，例如 `192.168.1.255` |
| wol_enabled       | 是否允許 WOL |
| probe_port        | 可達性探測埠（桌機預設 22），用於網路檢查與 WOL 成功判斷 |
| rdp_port          | RDP 埠（預設 3389），僅供 Dashboard 顯示遠端桌面連線資訊 |
| power_control     | 電源控制方式：none / ssh |
| ssh_user          | SSH 使用者名稱（`power_control = ssh` 時使用；金鑰路徑放在設定檔，不存資料庫） |
| enabled           | 是否納入監控 |
| is_server         | 是否為執行 DeviceHub 的主機本身（0.5.0）。全系統最多一台；這台由伺服器程序內部採集，不需要 Agent 與 Token（見 10.2） |
| created_at        | 建立時間 |
| updated_at        | 更新時間 |

## 9.2 device_status

設備最新狀態（每台設備一列）。執行期間以記憶體中的狀態為準，本表每 60 秒批次寫入一次，狀態轉換時立即寫入（見 4.4）；後端重啟時從本表載入。

| 欄位                 | 說明 |
| -------------------- | ---- |
| device_id            | 設備 ID |
| overall_status       | 綜合狀態：Online / Partial / Offline / Sleeping / Unknown |
| network_status       | 網路可達性結果 |
| agent_status         | Agent 狀態 |
| service_status       | 服務健康狀態（後續） |
| last_seen_at         | 最後收到 Agent 回報的時間（伺服器時間） |
| last_success_at      | 最後一次所有檢查皆成功的時間 |
| last_failure_at      | 最後一次檢查失敗的時間 |
| failure_reason       | 最近一次失敗原因 |
| consecutive_failures | 連續失敗次數（用於誤報抑制） |
| sleep_notified_at    | 最後一次收到休眠通知的時間 |
| agent_version        | Agent 版本 |
| protocol_version     | Agent 協定版本 |
| last_health_check_at | 最後健康檢查時間 |
| status_message       | 狀態補充說明 |

## 9.3 device_config

每台設備的監控設定，對應 4.1 的監控分級。

| 欄位                   | 說明 |
| ---------------------- | ---- |
| device_id              | 設備 ID |
| heartbeat_interval_s   | 心跳間隔 |
| metrics_interval_s     | 指標寫入間隔 |
| agent_timeout_s        | 心跳逾時判定時間 |
| offline_after_failures | 連續失敗幾次才轉為 Offline（預設 3） |
| reachability_method    | tailscale / tcp / both |
| reachability_port      | TCP 檢查使用的埠 |
| capabilities           | JSON：此設備支援的指標（cpu、ram、disk、gpu、temperature 等） |
| history_level          | full / compact |
| updated_at             | 更新時間 |

## 9.4 status_history

狀態轉換紀錄，Phase 1 起就建立。用於在線紀錄、在線時間統計，也是事件中心的基礎。狀態不變、只有原因改變的紀錄 `from_status` 與 `to_status` 相同，統計在線時間與產生事件時要略過或另行處理。

| 欄位        | 說明 |
| ----------- | ---- |
| id          | 紀錄 ID |
| device_id   | 設備 ID |
| from_status | 原狀態 |
| to_status   | 新狀態 |
| reason      | 轉換原因 |
| changed_at  | 轉換時間 |

## 9.5 metrics

原始監控數據。採寬表設計，**每台設備每個寫入視窗（約 60 秒，見 4.4）寫入一列**，列中的數值是視窗內各次心跳的平均；不是每次回報一列，也不是每個指標各寫一列，以減少 SQLite 寫入次數。視窗內沒有心跳就不寫，所以缺列代表沒有資料，不是 0。

| 欄位            | 說明 |
| --------------- | ---- |
| id              | 資料 ID |
| device_id       | 設備 ID |
| collected_at    | 收集時間（伺服器時間；視窗內最後一次心跳的時間） |
| sample_count    | 這一列平均了幾次心跳 |
| cpu_percent     | CPU 使用率 |
| ram_used_bytes  | RAM 使用量 |
| ram_total_bytes | RAM 總量 |
| net_rx_bps      | 網路接收速率 |
| net_tx_bps      | 網路傳送速率 |
| cpu_temp_c      | CPU 溫度（選填，0.5.0；目前只有 Pi 回報） |
| disk_write_bps  | 系統碟寫入速率（選填，0.5.0；目前只有 Pi 回報，用於實測 4.4 的 microSD 寫入量） |
| extra           | JSON：依設備而異的指標（各磁碟容量 `disks`；GPU 等待 Phase 2），只有該視窗收到磁碟回報時才有 |

建立 `(device_id, collected_at)` 索引。

## 9.6 metrics_rollup

彙整資料，對應 4.3 的分層保存。彙整後資料量小，因此採一列一個指標的形式，方便查詢與繪圖。

| 欄位         | 說明 |
| ------------ | ---- |
| device_id    | 設備 ID |
| bucket       | 5m / 1d |
| bucket_start | 區間起始時間 |
| metric_name  | 指標名稱 |
| avg_value    | 平均值 |
| min_value    | 最小值 |
| max_value    | 最大值 |
| sample_count | 樣本數 |

彙整的指標：`cpu`、`ram`、`net_rx`、`net_tx`；0.5.0 加入 `cpu_temp`、`disk_write`。每日區間從 `DEVICEHUB_TIMEZONE` 當地的午夜起算（仍以 UTC 儲存）；`(device_id, bucket, metric_name, bucket_start)` 唯一。

## 9.7 tasks

遠端任務紀錄。

| 欄位           | 說明 |
| -------------- | ---- |
| id             | 任務 ID（AUTOINCREMENT，刪除後不重用） |
| device_id      | 目標設備 |
| action         | 操作種類：wol / sleep / shutdown（後續：restart 等）。取消與強制關機不是獨立的任務：它們作用在進行中的 shutdown 任務上，進度存在 `params` 的 `phase`（countdown / waiting / blocked / forcing）與 `phase_until`，取消與強制關機寫在操作紀錄（9.10） |
| params         | JSON：操作參數 |
| source         | web / discord / scheduler |
| requested_by   | 發起者（Tailscale 登入身分、Discord 使用者 ID 或 scheduler） |
| status         | 任務狀態 |
| requested_at   | 請求時間 |
| started_at     | 開始時間 |
| deadline_at    | 逾時期限 |
| completed_at   | 完成時間 |
| parent_task_id | 上游任務（保留欄位，目前的程式沒有使用；強制關機是同一個 shutdown 任務的一個階段，不另建任務） |
| success_reason | 成功判斷依據：喚醒為 probe_port、agent_heartbeat、already_online；睡眠與關機為 probe_offline、already_offline |
| error_code     | 錯誤代碼：timeout、send_failed、interrupted、internal_error；電源操作另有 ssh_failed、ssh_timeout（ssh 逾時，結果不明，任務狀態為 timeout）、blocked_by_app（命令送出後設備仍在線；名稱沿用舊稱，桌機上其實沒有程式擋得住關機）、confirmation_expired、aborted（任務狀態 cancelled） |
| result_message | 執行結果說明 |

同一設備、同一操作若已有未結束的任務，不重複建立，直接回傳既有任務。

## 9.8 events

事件紀錄。

| 欄位             | 說明 |
| ---------------- | ---- |
| id               | 事件 ID |
| device_id        | 相關設備 |
| event_type       | 事件種類 |
| severity         | 嚴重程度 |
| message          | 事件內容 |
| fingerprint      | 去重鍵（例如 `device_id + event_type`），同一未解決異常只保留一筆 |
| occurrence_count | 發生次數 |
| created_at       | 首次發生時間 |
| last_seen_at     | 最後一次發生時間 |
| notified_at      | 最後通知時間（用於通知冷卻） |
| acknowledged_at  | 使用者確認時間 |
| resolved_at      | 解決時間 |

## 9.9 api_tokens

Agent 與服務（Discord Bot）的身分憑證。

| 欄位         | 說明 |
| ------------ | ---- |
| id           | Token ID（AUTOINCREMENT，刪除後不重用） |
| token_type   | agent / service |
| device_id    | 綁定的設備（agent 類型必填；service 類型為空） |
| name         | 用途說明 |
| token_hash   | Token 的 SHA-256 雜湊值（不儲存明文） |
| token_prefix | Token 前幾碼，供辨識用 |
| created_at   | 建立時間 |
| last_used_at | 最後使用時間 |
| expires_at   | 到期時間（選填） |
| revoked_at   | 撤銷時間 |

設計原則：

-   Token 以高強度隨機值產生（例如 `secrets.token_urlsafe(32)`），只在建立時顯示一次。
-   不保存明文 Token 或密碼。
-   Token 應能個別撤銷與輪替。
-   不把 Token 寫進 Git。
-   Agent Token 只能代表其綁定的設備回報資料；伺服器以 Token 決定設備身分，不信任 payload 中的設備 ID。
-   不允許 Agent 修改其他設備資料。
-   Token 可在設定頁發行、撤銷。已撤銷或從未使用的 Token 可以移除；還有效而且用過的要先撤銷。移除後 Token 的紀錄保留在 `audit_log`（9.10）。
-   刪除設備時，連同它的 Token 一併刪除（資料庫 `ON DELETE CASCADE`）。

## 9.10 audit_log

誰在什麼時候新增、修改、刪除了設備，發行、撤銷、移除了 Token。設定頁的「操作紀錄」讀這張表。

| 欄位        | 說明 |
| ----------- | ---- |
| id          | 紀錄 ID |
| occurred_at | 發生時間 |
| actor       | 操作者：Tailscale 登入名稱，或 `cli`（`devicehub-admin`） |
| action      | device_added / device_updated / device_deleted / token_issued / token_revoked / token_removed / backup_requested（0.5.0）；喚醒與電源操作（0.6.0 程式隨附、0.7.0 啟用）：wake_requested / sleep_requested / power_check / shutdown_requested / shutdown_aborted / shutdown_forced |
| subject     | 對象的名稱（設備名稱；沒有設備的 Token 用 Token 名稱） |
| detail      | 補充：新增的類型與位置、修改了哪些欄位名稱、Token 前綴與移除原因 |

設計原則：

-   名稱與前綴存成文字，不用外鍵：紀錄要比它所描述的設備或 Token 活得更久。
-   只記欄位名稱，不記欄位值；不記 Token 本身，只有前綴。
-   和變更寫在同一個交易裡，變更失敗就不會留下紀錄。
-   保留 2 年（`DEVICEHUB_AUDIT_RETENTION_DAYS`），每天清理一次。
-   睡眠、關機等電源操作沿用這張表的做法（動作代號見上）；「誰按的」記在這裡，不只記在 `tasks`，因為設備刪除時 `tasks` 的紀錄會一併刪除。

## 9.11 backups

每一次資料庫備份的結果（0.5.0，見 11.5）。設定頁的「備份」卡片讀這張表。

不放進 `tasks`：`tasks.device_id` 必填，且設備刪除時紀錄會一併刪除，而備份不屬於任何一台設備。

| 欄位          | 說明 |
| ------------- | ---- |
| id            | 紀錄 ID |
| started_at    | 開始時間 |
| finished_at   | 結束時間 |
| trigger       | scheduled（每日排程，含錯過後補做）/ manual（設定頁「立即備份」） |
| requested_by  | 手動備份的操作者（Tailscale 登入名稱）；排程為 `scheduler` |
| status        | succeeded / failed |
| file_name     | 備份檔名（不含目錄） |
| size_bytes    | 檔案大小 |
| copy_status   | 第二份複本：succeeded / failed / skipped（未設定複本目錄）/ copying（複製進行中；伺服器在這時中斷的紀錄，下次啟動時改記為 failed） |
| error_message | 失敗原因（本機備份或複本） |

保留 1 年，每天清理一次。

------------------------------------------------------------------------

# 10. Agent 設計

## 10.1 Windows Agent

負責：

-   啟動時以 Agent Token 向中央伺服器驗證身分。
-   定期回報心跳（附 `agent_version`、`protocol_version`）。
-   蒐集允許的系統監控資料。
-   回報設備基本資訊。
-   從心跳回應中取得後端授權的預先定義任務並執行（拉取模式，後續階段；電源操作不經 Agent，見 6.2）。
-   回報任務執行結果。
-   筆電：在進入休眠前送出休眠通知，恢復後立即補送心跳（見 2.3）。

執行方式：

-   **開發期間：** 以一般 Python 程式在主控台執行（`uv run devicehub-agent`），方便除錯。
-   **部署：** 以 WPF 安裝程式 `DeviceHub-Agent-Setup-<版本>.exe` 安裝為工作排程器工作 `\DeviceHub\DeviceHub Agent`。安裝程式由 `deploy/windows/build-agent-installer.ps1` 建置：PyInstaller 把 Agent 打包成 exe，Inno Setup 做檔案引擎，WPF 程式（`deploy/windows/setup/`）包住引擎、詢問伺服器網址與 Token 並先向伺服器確認；建好後上傳到 Pi，由設定頁提供下載。安裝、更新與驗收步驟見 `docs/agent-windows.md`。工作內容：
    -   「系統啟動時」觸發，以 SYSTEM 身分執行。**不能採用「使用者登入時」啟動**，否則 WOL 喚醒後停在登入畫面時 Agent 不會回報。
    -   另設每 5 分鐘的重複觸發作為看門狗（`MultipleInstances=IgnoreNew`）：工作排程器的「失敗時重新啟動」在程序以錯誤結束時不會觸發（工作同時也設了每分鐘重新啟動、最多 999 次）。
    -   使用電池時也執行；執行時間上限設為無限制（預設 3 天會強制結束）。
    -   程式安裝在 `C:\Program Files\DeviceHub Agent\`（`devicehub-agent.exe`，已內含 Python 與依 `uv.lock` 安裝的套件；目標電腦不需要 Python、uv 或這個 repo），一般使用者無法寫入。設定與日誌放在 `C:\ProgramData\DeviceHub\`，該目錄移除繼承權限，只有 SYSTEM 與 Administrators 可存取（避免一般使用者放入檔案讓 SYSTEM 執行，或讀到 Token）。
    -   設定檔 `agent.env` 只有 SYSTEM 與 Administrators 可讀；日誌寫入 `logs\agent.log`，超過 1 MB 輪替、保留 5 份。
    -   選擇工作排程器而非 Windows 服務：不需第三方工具（NSSM）或 pywin32；Phase 2 的休眠通知可用 `PowerRegisterSuspendResumeNotification`，不需要服務。
-   **Tailscale 必須開啟「Run unattended」**，否則沒有使用者登入時 Tailscale 不會連線，Agent 連不到 Pi。
-   Agent 不開放任何監聽埠。

連線失敗處理：

-   無法連上伺服器時以指數退避重試，並寫入本機日誌。
-   不在本機長期快取指標，伺服器端容許資料缺漏。
-   連續無法連上伺服器一段時間時，可顯示 Windows 通知（中央伺服器反向偵測，見 5.4）。

更新方式：

-   第一版手動更新：在設定頁下載新版安裝程式再執行一次；它會偵測到已安裝的 Agent，Token 仍有效就直接更新，不用再貼。
-   Dashboard 依回報的版本標示需要更新的 Agent；自動更新機制於有需求時再評估。

## 10.2 Pi Monitor

Pi 5 本身就是中央伺服器，因此不另外建立獨立 Agent，由後端程序內部採集。

0.5.0 的做法：

-   **哪一台是伺服器：** 在設定頁編輯設備時勾選「這台是 DeviceHub 伺服器」（`devices.is_server`）。**全系統最多一台**：已經有一台勾選時，勾選另一台會被拒絕，要先取消原本那台。伺服器設備不需要也不發行 Agent Token。
-   **採集方式：** 伺服器程序每 15 秒採集一次，結果交給記憶體狀態，就像收到一次心跳，之後的平均、批次寫入、彙整、保留清理都和其他設備相同（見 4.4）。Windows Agent 的採集程式（psutil）移到共用位置，兩邊用同一份。
-   **採集項目：**
    -   CPU、RAM、網路速率、磁碟容量（與 Windows Agent 相同）。
    -   CPU 溫度：讀 `/sys/class/thermal/`。
    -   系統碟寫入速率：讀 `/proc/diskstats` 的寫入磁區數換算，用來實測 4.4 估算的 microSD 寫入量，決定是否改用 NVMe。
    -   讀不到的項目（例如在 Windows 開發機上）為空值，不填 0。
-   **協定：** `Metrics` 新增選填的 `cpu_temp_c`、`disk_write_bps`。舊版 Agent 不送也照樣有效，因此不升協定版本。
-   **狀態：** 內部採集正常即視為 Agent 正常；Pi 不必對自己做 TCP 探測。伺服器停止時無法回報自己，這部分交給 5.4 的外部存活監控。
-   **重要服務狀態**（tailscaled、Discord Bot 等）不在 0.5.0，延到 Phase 6 的「Raspberry Pi systemd 服務監控」。

## 10.3 NAS Adapter

NAS 不需要安裝自製 Agent。

優先順序：

1.  SNMP v3（唯讀、加密驗證）。
2.  DSM API（僅在 SNMP 不足時使用，注意權限需求，見 2.3）。
3.  其他官方支援的查詢介面。

採用唯讀設定或最低必要權限，避免為了監控而取得過大的 NAS 管理權限。查詢失敗時只影響 NAS 狀態，不能讓整個後端停止。

------------------------------------------------------------------------

# 11. 安全性與權限設計

本專案具有遠端操作能力，安全設計必須列為核心需求，而不是最後才補上。驗證機制從 Phase 1 就存在。

## 11.1 網路安全

-   FastAPI 只綁定 `127.0.0.1`，對外一律經由 `tailscale serve` 提供 HTTPS，只有 Tailscale 網路能存取。`DEVICEHUB_HOST` 不是 loopback 位址時伺服器拒絕啟動：身分 header 只有在除了 tailscaled 之外沒有人連得到這個埠時才可信（`server/app/config.py`）。
-   不直接將管理 API 暴露至公網（不使用 Tailscale Funnel 或路由器埠轉發）。
-   依照實際需求設定 Tailscale ACL 或 Grants。
-   不假設 Tailscale 本身能取代應用程式層的權限驗證。

## 11.2 API 安全

-   **使用者驗證：** 使用 `tailscale serve` 附加的使用者身分 header（例如 `Tailscale-User-Login`），後端比對允許的帳號清單；清單為空時拒絕所有人。由於 FastAPI 只綁定 localhost，外部無法偽造此 header。第一版不需要自行實作登入系統。本機開發用的 `DEVICEHUB_DEV_USER` 對經過 proxy 的請求不生效。
-   **CSRF 防護：** `tailscale serve` 會替瀏覽器送出的任何請求附上使用者身分，包括由其他網站觸發的請求。因此 Dashboard 的所有變更請求（新增、修改、刪除設備，喚醒，備份，Token 發行、撤銷與移除）都必須帶 `X-DeviceHub-Request: 1` header，且 `Sec-Fetch-Site`（有送的話）只能是 `same-origin` 或 `none`，否則回 403。瀏覽器對跨來源請求加自訂 header 前必須先通過 CORS 預檢，而伺服器不會核准，所以其他網站送不出這個 header；Dashboard 自己的 script 會附上（`server/app/core/auth.py` 的 `require_dashboard_write`）。
-   **請求大小上限：** 請求 body 上限 64 KB（`DEVICEHUB_MAX_BODY_BYTES`），超過回 413，在讀進記憶體之前就拒絕（`server/app/core/http.py`）。
-   **安全標頭與縮小暴露面：** 每個回應都帶 Content-Security-Policy（`default-src 'none'`；script、style、font、img、connect 只允許同源；`frame-ancestors 'none'`；頁面沒有 inline script 或 style）、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`。`/docs`、`/redoc`、`/openapi.json` 關閉，uvicorn 不記 access log。
-   **Agent 驗證：** 每個 Agent 使用獨立的 Agent Token（見 9.9）。
-   **服務驗證：** Discord Bot 使用服務 Token。
-   不允許未授權設備回報資料。
-   對敏感操作進行額外確認。
-   對驗證失敗或異常請求留下紀錄。
-   單人使用，不建立多角色權限系統；請求頻率限制列為後續項目，只在出現需求時加入。

## 11.3 遠端操作安全

-   不提供任意命令執行功能。
-   操作種類採白名單。
-   高風險操作要求二次確認（Web 與 Discord 皆是）。
-   Agent 僅執行明確定義的工作。
-   每次操作都記錄來源、發起者、目標、時間與結果。
-   避免將高權限帳號憑證散布到所有設備。
-   Discord 指令只接受白名單使用者，且可執行範圍小於 Web（見 6.4）。
-   電源控制的 SSH 金鑰：
    -   專用金鑰，只用於電源控制，Phase 3 起只存在於後端（Discord Bot 不持有）。
    -   桌機端綁定 forced command 與 `no-pty` 等限制，無法取得 shell 或做埠轉發。
    -   Pi 端以 `StrictHostKeyChecking=yes` 驗證桌機主機金鑰。
    -   桌機 `powerctl.ps1` 的稽核 log（`C:\powerctl\powerctl.log`）保留來源 IP 與動作，可與後端任務紀錄對照。

## 11.4 憑證與設定管理

-   使用環境變數或受保護的設定檔。
-   `.env` 等敏感檔案不得提交至 Git。
-   提供 `.env.example` 作為設定範本。
-   Token 遺失或外洩時應能撤銷及重新發行。
-   `.env` 內容另外保存在密碼管理器中，以便重建。

## 11.5 備份與還原

-   每日以 Python `sqlite3` backup API 產生資料庫快照，不直接複製使用中的檔案（WAL 模式下也安全）。
-   每份備份的產生順序：先寫成暫存檔，執行 `PRAGMA integrity_check` 通過後才改為正式檔名 `devicehub-YYYYMMDD-HHMM.db`；失敗時刪除暫存檔並記錄原因。
-   排程：每天在 `DEVICEHUB_BACKUP_TIME`（預設 03:30，`DEVICEHUB_TIMEZONE` 的當地時間）執行；當時伺服器沒有在跑的話，啟動後發現當天還沒有成功的備份就補做。
-   本機保留最近 `DEVICEHUB_BACKUP_KEEP`（預設 7）份，放在 `DEVICEHUB_BACKUP_DIR`（預設 `server/data/backups/`）。
-   **第二份複本（0.5.0 一起做）：** 設定 `DEVICEHUB_BACKUP_COPY_DIR` 時，每份備份再複製到該目錄，同樣只保留最近幾份。
    -   這個目錄是 NAS 受限共用資料夾在 Pi 上的掛載點；掛載方式寫在 `docs/deployment.md`，由使用者在 Pi 上設定。
    -   目錄不是掛載點時（例如 NAS 沒掛上）視為複本失敗，不寫入，避免備份悄悄寫回 microSD。
    -   複本寫完後讀回比對 SHA-256；複製有逾時（`DEVICEHUB_BACKUP_COPY_TIMEOUT_S`，預設 120 秒），掛載卡住時不會拖住後續備份與關機；失敗留下的 `.tmp` 會被清掉。
    -   複本失敗不影響本機備份，結果記在 `backups.copy_status`（見 9.11）。
-   備份檔包含設備資訊、操作紀錄與 Token 雜湊：目錄權限 700、檔案 600。
-   設定頁新增「備份」卡片：最近一次備份的時間、大小、結果與複本狀態，本機目前保留的備份，以及「立即備份」按鈕（寫入操作紀錄）。超過 26 小時沒有成功的備份，或最近一次失敗時，以警示色標示；Phase 4 事件中心完成後改為發送通知。
-   還原：`devicehub-admin restore <備份檔>`。伺服器執行中時拒絕執行；先檢查備份檔完整性，把目前的資料庫另存成單一完整的 `devicehub.db.before-restore-<時間>`，再以一次改名換上備份（中途被打斷不會留下空資料庫）；下次啟動時 Alembic 會把較舊的備份升級到最新 schema（升級前另存 `devicehub.db.before-upgrade-<版本>`）。步驟寫在 `docs/deployment.md`。
-   每個 Phase 結束時至少做一次還原測試。

------------------------------------------------------------------------

# 12. 使用者介面規劃

## 12.1 Overview --- 總覽首頁

首頁應讓使用者快速掌握：

-   所有設備數量。
-   在線／離線設備數量。
-   重要異常。
-   桌機 CPU／RAM 摘要。
-   NAS 儲存空間摘要。
-   Pi 服務狀態。
-   最近事件。
-   快速操作（例如喚醒桌機）。

首頁不應塞入所有監控細節。

## 12.2 Devices --- 設備列表

顯示：

-   設備名稱。
-   設備類型。
-   在線狀態。
-   最後回報時間。
-   主要資源摘要。
-   Agent 版本（需要更新時標示）。
-   詳細資訊入口。

可依設備類型、狀態或名稱篩選。

## 12.3 Device Detail --- 設備詳細頁

每台設備依其能力（`device_config.capabilities`）顯示不同內容。

桌機可以有較多圖表與硬體資訊；NAS 則以容量、磁碟與基本狀態為主。

狀態區塊同時顯示綜合狀態、網路檢查結果、Agent 狀態、最後成功時間與失敗原因。

## 12.4 History --- 歷史紀錄

-   選擇設備。
-   選擇指標。
-   選擇時間範圍。
-   顯示折線圖。
-   顯示設備在線紀錄（來自 `status_history`）。

## 12.5 Events --- 事件中心

-   依嚴重程度篩選。
-   依設備篩選。
-   查看事件詳情與發生次數。
-   標記已確認、已處理。
-   查看是否已發送通知。

## 12.6 Tasks --- 任務中心

-   查看任務列表。
-   查看執行狀態。
-   查看執行結果與成功判斷依據。
-   查看任務來源與發起者。
-   查看逾時與失敗原因。

## 12.7 Services --- 服務管理（後續）

-   服務列表。
-   服務狀態。
-   健康檢查。
-   日誌。
-   經授權的服務操作。

## 12.8 Settings --- 設定

-   設備監控設定。
-   監控頻率。
-   通知設定。
-   資料保留政策。
-   Token 管理（Agent／服務 Token 的發行與撤銷）。
-   允許的 Tailscale 帳號與 Discord 使用者白名單。
-   自動化規則。

------------------------------------------------------------------------

# 13. 建議專案目錄

以下為初步規劃，實際目錄可依開發進度調整。

``` text
devicehub/
│
├── shared/                      # 伺服器與 Agent 共用
│   └── devicehub_shared/
│       ├── protocol.py          # 心跳、指標、任務 payload schema 與協定版本
│       └── constants.py
│
├── server/
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── cli.py               # devicehub-admin：設備與 Token 管理
│   │   │
│   │   ├── api/
│   │   │   ├── devices.py
│   │   │   ├── agent.py         # 心跳、任務拉取與結果回報
│   │   │   ├── metrics.py
│   │   │   ├── tasks.py
│   │   │   ├── events.py
│   │   │   └── health.py
│   │   │
│   │   ├── core/
│   │   │   ├── auth.py          # Tailscale 身分、Agent／服務 Token
│   │   │   ├── scheduler.py
│   │   │   └── exceptions.py
│   │   │
│   │   ├── models/
│   │   │   ├── device.py
│   │   │   ├── status.py
│   │   │   ├── metric.py
│   │   │   ├── task.py
│   │   │   ├── event.py
│   │   │   └── token.py
│   │   │
│   │   ├── schemas/
│   │   ├── services/
│   │   │   ├── device_service.py
│   │   │   ├── status_service.py
│   │   │   ├── reachability_service.py
│   │   │   ├── monitoring_service.py
│   │   │   ├── task_service.py
│   │   │   ├── wol_service.py
│   │   │   ├── event_service.py
│   │   │   ├── retention_service.py
│   │   │   └── notification_service.py
│   │   │
│   │   ├── adapters/
│   │   │   ├── synology/        # SNMP v3 優先
│   │   │   ├── tailscale/
│   │   │   └── power/           # SSH forced command 電源控制（移植自 power_bot）
│   │   │
│   │   ├── database/
│   │   │   └── database.py
│   │   │
│   │   ├── templates/
│   │   └── static/
│   │       ├── css/
│   │       ├── js/
│   │       └── images/
│   │
│   ├── alembic/
│   ├── alembic.ini
│   ├── tests/
│   └── requirements.txt
│
├── agents/
│   └── windows/
│       ├── devicehub_agent/
│       │   ├── main.py
│       │   ├── collector.py
│       │   ├── reporter.py
│       │   ├── power_events.py  # 休眠／恢復通知
│       │   └── config.py
│       ├── tests/
│       └── requirements.txt
│
├── power_bot/                   # 現有 Bot，Phase 3 前照原樣運作；之後併入 discord_bot/
│   ├── bot.py
│   └── powerctl.ps1
│
├── discord_bot/                 # Phase 3 起：由 power_bot 改寫而成
│   ├── main.py
│   ├── commands/
│   ├── api_client.py            # 透過服務 Token 呼叫後端
│   └── requirements.txt
│
├── deploy/
│   ├── systemd/                 # devicehub-api.service、devicehub-bot.service
│   └── windows/                 # 工作排程器 XML、Agent 安裝腳本、powerctl.ps1
│
├── scripts/
│   ├── pi_check.sh              # Phase 0 環境檢查
│   ├── update-devicehub.sh      # 在 Pi 上更新並重啟服務
│   └── backup_db.sh
│
├── docs/
│   ├── architecture.md
│   ├── api-design.md
│   └── deployment.md
│
├── .env.example
├── .gitignore
├── README.md
└── requirements-dev.txt
```

目錄不需要一次建立完成。每個階段只建立當下需要的模組，避免過早產生大量空檔案。

------------------------------------------------------------------------

# 14. 開發階段與里程碑

2.0 起改以**版本**為單位排程。原本的 Phase 0～6 已不反映實際順序（後面階段的項目提前完成、前面階段只剩實機確認），因此把已完成的部分收成摘要，未完成的項目重新分到各版本。其他章節提到的「Phase N」依 14.8 的對照表解讀。

| 版本  | 主題                     | 狀態   |
| ----- | ------------------------ | ------ |
| 0.6.0 | 穩定化發版 | 跳過，併入 0.7.0（2026-12-04） |
| 0.7.0 | 電源操作移入後端（Web），並包含原 0.6.0 的穩定化 | 進行中（程式完成，待實機驗收，清單見 `docs/acceptance-0.7.0.md`） |
| 0.8.0 | 通知與外部存活監控       | 規劃中 |
| 0.8.x | `power_bot` 改為薄殼     | 規劃中 |
| 0.9.0 | 筆電與 NAS               | 規劃中 |

**0.6.0 與 0.7.0 的分界（2026-12-02 定案）：** 0.7.0 的程式在 0.6.0 發版前就已經進了 `main`，而 repo 只用 `main` 一條線、不開發版分支，所以 0.6.0 直接從 `main` 發版，**包含 0.7.0 的程式但不啟用**：Pi 的 `.env` 不設 `DEVICEHUB_SSH_KEY_PATH`（沒有金鑰時電源操作一律被拒絕），每台設備的電源控制維持「無」。0.6.0 的一週穩定觀察因此只涵蓋監控、喚醒與備份。0.7.0 才在桌機實機驗收與套用 systemd 沙箱之後，於 Pi 放上金鑰、開啟電源控制。曾考慮從 `3757846`（0.7.0 開工前）另切 0.6.0，但那需要發版分支，2026-12 審查的修復也得兩邊各改一次，所以不採用。

**2026-12-04 改為直接發 0.7.0：** 電源操作在審查前已在實機用過，也沒有時間讓 0.6.0 單獨跑一週，所以不另外發 0.6.0（版本號跳過）。14.2 與 14.3 的項目在一次實機驗收中完成（`docs/acceptance-0.7.0.md`），通過後從 `main` 直接發 0.7.0，電源控制同時啟用。原本 0.6.0 的「跑滿一週」改成發版後的持續觀察（每日備份、記憶體、microSD 寫入量），發現問題再修。上面「0.6.0 不啟用電源操作」的分界因此不再適用。

各版本之間除了下列兩點以外互不依賴：0.8.x 沿用 0.8.0 建立的 Discord 設定與服務 Token；0.9.0 的 NAS 警告接在 0.8.0 的事件上。

## 14.1 已完成（0.1.0～0.5.2）

-   **環境：** Pi 5 的作業系統、Python、儲存媒介已確認；Tailscale HTTPS 與 `tailscale serve` 已啟用；桌機 Agent 可連線至 Pi；已知桌機 MAC 與廣播位址；`power_bot` 的語言、位置與指令已確認並決定保留指令名稱；監控頻率與保留政策已定案。
-   **後端：** FastAPI（只綁 loopback）、SQLite 與 Alembic（到 0011）、`devices`／`device_status`／`status_history`／`metrics`／`metrics_rollup`／`api_tokens`／`tasks`／`audit_log`／`backups` 資料模型、Tailscale 身分驗證與允許清單、Agent Token 發行與撤銷、`shared/` 協定、設備與 Agent 的 API、TCP 可達性檢查、依狀態矩陣判斷的綜合狀態、記憶體狀態與每 60 秒批次寫入、5 分鐘與每日彙整、保留清理、systemd 部署。
-   **設備：** Windows 桌機 Agent（開機啟動，PyInstaller 加 WPF 安裝程式，由 Pi 提供下載）；Pi 本機監控（CPU、RAM、網速、磁碟、溫度、系統碟寫入速率）。
-   **遠端操作：** Web 喚醒（送出、等待上線、記錄依據或逾時）與任務中心頁面。
-   **Dashboard：** 總覽、設備列表、設備詳細頁（歷史圖表與狀態紀錄）、任務中心、設定頁（新增／編輯／刪除設備、發行與撤銷 Token、WOL 廣播位址、操作紀錄、備份卡片、安裝程式下載）。
-   **備份：** 每日線上備份與完整性檢查、本機保留 7 份、NAS 複本、`devicehub-admin restore` 與還原文件。
-   **2026-11 程式碼審查：** 第一、第二優先與可直接修的第三優先項目全部修復；新增 CI（Ubuntu 與 Windows）；決定與取捨記在 `docs/code-review-2026-11.md`，寫程式時不能違反的規則記在 `CLAUDE.md`。

## 14.2 0.6.0 --- 穩定化發版

> **2026-12-04：不另外發版，這一節的項目併入 0.7.0 的實機驗收（`docs/acceptance-0.7.0.md`）。**「跑滿一週」與「確認未啟用」兩項不再適用，一週的觀察改在 0.7.0 發版後進行。

目標：把審查後的修復實際部署，並清掉原 Phase 0、1 留下的實機確認項目。

程式碼審查（2026-12）：

-   [ ] 修復 `docs/code-review-2026-12.md` 中排在 0.6.0 之前的批次（修復順序見該文件），其中標「發布前必修」的項目一定要完成。

安裝程式：

-   [ ] 在一台 Windows 上完成安裝程式的手動測試（全新安裝與資料夾權限、從現行版本更新、伺服器離線時更新、位址輸入、記錄檔檢視、解除安裝與 Token 撤銷）。
-   [ ] 依測試結果修正安裝程式。
-   [ ] 確認各設備改用新安裝程式後，移除舊的 `install-agent.ps1`／`.cmd`／`uninstall-agent.ps1`。

Pi：

-   [ ] 升級：先「立即備份」，拿備份的複本試跑 `devicehub-admin migrate`（migration 0011），再執行更新，並重新套用 systemd unit。
-   [ ] 在 Pi 上跑一次整套測試（目錄 `fsync` 與 `flock` 只在 Linux 生效）。
-   [ ] 在 Pi 上完成一次還原測試。
-   [ ] 確認 CPU 溫度與系統碟寫入速率讀得到（目前只以模擬 Pi 5 的測試檔驗證）。
-   [ ] 設定 NAS 掛載，確認複本成功。
-   [ ] 確認 Pi 5 是否 24 小時常駐，以及電源是否穩定。
-   [ ] **開啟 Pi 的記憶體 cgroup，讓 `MemoryHigh`／`MemoryMax` 真的生效：** 2026-12-01 在 Pi 上實測：`systemctl show devicehub-api -p MemoryCurrent` 回 `[not set]`，`/proc/cmdline` 有韌體預設的 `cgroup_disable=memory`，`/sys/fs/cgroup/cgroup.controllers` 只有 `cpuset cpu io pids`、沒有 `memory`。所以 unit 裡的 `MemoryHigh=384M` 與 `MemoryMax=512M` 目前**沒有作用**（systemd 接受設定，但核心沒有記帳）。伺服器實際用量約 108 MB（RSS 110832 KB），所以沒有立即風險。做法（未驗證）：備份 `/boot/firmware/cmdline.txt` 後，在**同一行的結尾**加上 `cgroup_enable=memory cgroup_memory=1`（檔案只能有一行，換行會讓 Pi 開不了機），重新開機（會短暫中斷 Dashboard、Tailscale 與 Discord 機器人），再用 `cat /sys/fs/cgroup/cgroup.controllers` 確認出現 `memory`、`systemctl show devicehub-api -p MemoryCurrent` 有數字，才算成功。建議在下面「跑滿一週」開始之前做。
-   [ ] 跑滿一週：沒有異常重啟、記憶體用量在 `MemoryMax=512M` 之內、讀出 microSD 一週的寫入量（決定是否改用 SSD，見 4.4）。
-   [ ] 確認 `power_bot` 在 Pi 上的執行方式（systemd 或其他）與 `DISCORD_TOKEN` 的保存位置；`bot.py`、`powerlogic.py` 與桌機的 `powerctl.ps1` 一起更新。

桌機與網路（結果會影響 0.7.0 的設計，要在 0.7.0 開工前完成）：

-   [ ] 在 Pi 上對桌機實測 Web 喚醒（睡眠與 S5 關機各一次），確認預設廣播位址可用，且已執行 `powercfg /hibernate off`（見 6.1）。
-   [ ] 確認桌機實際區網 IP，修正 `power_bot` 中 `.105`／`.106` 不一致的問題（見 2.4）。
-   [ ] 在路由器為桌機設定 DHCP 保留。
-   [ ] 確認 `power_bot` 的 SSH 控制通道正常（`/status` 顯示「控制通道正常」）。
-   [ ] 確認有程式阻擋關機時 `shutdown /s /t 20` 的實際行為（已確認：不會被擋住，會直接關閉程式，見 14.3）、`C:\powerctl` 的權限（`icacls`，步驟見 `docs/deployment.md` 第 9 節「桌機端的檔案權限」，**尚未在桌機確認**）、`rundll32 SetSuspendState` 是否進入睡眠而非休眠。
-   [ ] 確認桌機的 Tailscale 連線、名稱、IP 與 ACL；開啟「Run unattended」（見 10.1）。
-   [ ] 確認桌機已啟用並測試 Windows 遠端桌面。

發版：

-   [ ] 確認 Pi 的 `.env` 沒有設定 `DEVICEHUB_SSH_KEY_PATH`，設定頁每台設備的電源控制都是「無」（電源操作要到 0.7.0 才啟用）。
-   [ ] 以 `scripts/bump_version.py` 跳到 0.6.0、整理 CHANGELOG（「未發版」中 0.7.0 的段落移到 0.6.0 之下，註明已包含但未啟用）、打 tag。

完成標準：

-   Pi 執行 0.6.0 滿一週沒有異常重啟，每日備份與 NAS 複本都成功。
-   至少一台 Windows 以新安裝程式完成全新安裝、更新與解除安裝。
-   能從 Web 喚醒睡眠與完全關機的桌機。

## 14.3 0.7.0 --- 電源操作移入後端（Web）

目標：睡眠、關機、取消關機、強制關機都能從 Web 執行，並留下任務與操作紀錄。期間 `power_bot` 不動，照常可用。設計見 6.2、11.3。

2026-12-04 起不另外發 0.6.0：0.7.0 一次包含 14.2 的穩定化與這一節的電源操作，實機驗收清單見 `docs/acceptance-0.7.0.md`。

分兩步交付：先做睡眠與控制通道檢查（驗證 SSH 通道與沙箱），再做關機、取消與強制關機。兩步的程式與測試都已完成（2026-11-30，假的 `ssh` 驗證，並在瀏覽器用假設備走過整個關機畫面），**尚未在桌機實測；systemd 沙箱已寫進 unit（2026-12-04），尚未在 Pi 上套用**。下面「關機不是優雅關機」一項記的桌機實測，是後來退回的試作版本（選項 A）的結果；現行 `shutdown /s /t 20` 的完整流程（四種操作與 `powerctl.log` 對照）仍要靠最後的「實機驗收」。

資料與設定：

-   [x] 不需要 migration 0012：`devices.power_control`（無／SSH）與 `ssh_user` 從 migration 0001 就存在，這一步只補上設定頁、`devicehub-admin` 與驗證（SSH 使用者格式、伺服器本身不能設定電源控制）。
-   [x] `.env` 新增 SSH 金鑰與 `known_hosts` 的路徑、ssh 逾時、等待睡眠的秒數。
-   [x] 關機相關的秒數集中定義：倒數與取消窗口是 `core/power.py` 的常數（`SHUTDOWN_GRACE_S` 等，有測試比對 `powerctl.ps1` 的 `$ShutdownGraceSeconds`），等待離線、確認有效時間、強制關機等待可在 `.env` 調整。
-   [x] 設定頁的設備表單補上電源控制方式與 SSH 使用者。

後端：

-   [x] 建立 `power_adapter`（`core/power.py`）：以參數陣列啟動 `ssh`，動作代號為常數白名單，錯誤輸出只寫 log。移植 `run_ssh()` 與 `wait_until_offline()`。
-   [x] `power_bot/powerlogic.py` 的純邏輯與測試移入伺服器（`core/powerlogic.py`；是複製，`power_bot` 本身不動，等 0.8.x 改成薄殼時再移除舊的）。
-   [x] 睡眠的任務流程；錯誤代碼 `ssh_failed`、`blocked_by_app`，另加 `ssh_timeout`（ssh 逾時，結果不明，任務狀態為 timeout 而非 failed）。
-   [x] 關機的任務流程：倒數、取消窗口、等待、倒數結束後仍在線時的 AwaitingConfirmation、強制關機；其餘錯誤代碼 `confirmation_expired`、`aborted`（任務狀態 cancelled）。取消關機是對設備下的指令，不論關機是誰發起的都能取消。
-   [x] 同一台設備同時只能有一個遠端任務，睡眠與喚醒互斥（`core/taskguard.py`）；伺服器重啟時進行中的任務標為中斷（沿用）。
-   [x] API：睡眠、控制通道檢查（`POST /api/devices/{id}/sleep`、`/power/check`）；要求登入、CSRF 標頭並寫入操作紀錄。
-   [x] API：關機、取消、強制關機（`POST /api/devices/{id}/shutdown`、`/shutdown/abort`、`/shutdown/force`）；要求登入、CSRF 標頭並寫入操作紀錄。

前端：

-   [x] 設備詳細頁「電源」卡片加入睡眠與「檢查控制通道」按鈕（睡眠有二次確認）。
-   [x] 關機按鈕與二次確認；強制關機另有一次確認。
-   [x] 顯示取消窗口倒數；倒數結束後仍在線時顯示「強制關機」與剩餘的確認時間。
-   [x] 任務中心顯示睡眠任務（種類標籤；結果文字由任務記錄帶出）。
-   [x] 任務中心顯示關機任務（種類標籤、已取消、等待確認）。

部署：

-   [x] `powerctl.ps1` 移入 `deploy/windows/`，文件補上桌機端 `authorized_keys` 的設定步驟（`docs/deployment.md` 第 9 節，2026-12-04）。
-   [ ] systemd 沙箱：unit 已加上 `UMask=0077`、`ProtectSystem=strict`、`ReadWritePaths`（`server/data` 與 NAS 複本目錄）、`ProtectHome=read-only` 與幾項核心保護（2026-12-04）。程式與 venv 都在家目錄，所以 `ProtectHome` 只能是唯讀，不能整個藏起來；SSH 金鑰留在 `server/data/ssh/`，不必搬出家目錄。**還要在 Pi 上套用後驗證**（`docs/acceptance-0.7.0.md` 的 B、E）。

測試：

-   [x] 以假的 `ssh` 測試睡眠、控制通道檢查與關機的所有流程與逾時，不連真機；另以假的 `ssh` 執行檔測試子程序的參數、逾時與錯誤輸出。
-   [x] **關機不是優雅關機（P1-7）：決定接受，維持 `shutdown /s /t 20`（2026-12-01）。** 2026-11-30：`/t 20` 隱含 `/f`，未存檔的記事本倒數後被直接關掉。2026-12-01：手動 `shutdown /s /t 0` 會被擋住，所以試作選項 A（`powerctl.ps1` 自己倒數 20 秒，再送 `/t 0`）；桌機實測倒數與倒數中取消正常，但由腳本送出的 `/t 0` 仍直接關閉記事本（懷疑腳本的程序在非互動的 session 0，沒有查證），且新做法有競爭錯誤（取消後馬上再關機，舊倒數程序誤用新標記）。**決定：這是個人使用，Discord 機器人一直是這個行為，倒數前按取消就是唯一的保護；兩種做法結果相同，所以退回原本的 `/t 20`，只改正腳本裡錯誤的註解。** 若日後想讓程式能擋住關機：需讓 `shutdown /s /t 0` 在使用者的互動工作階段執行（例如「僅在使用者登入時執行」的排程工作，由腳本觸發），並先確認 session 的推測；試作版本在 git 歷史 `5c402b6`（含之後的標記檔修正）。伺服器端「被擋住 → 等確認 → 強制」流程保留，在桌機上不會觸發。
-   [ ] 實機驗收：四種操作各一次，並與桌機 `powerctl.log` 對照。

完成標準：

-   Web 能做到 `power_bot` 目前能做的每一件事，結果一致。
-   Web 發起的關機能在 Web 取消；倒數結束後主機仍在線時，能確認後強制關機（不是因為程式阻擋；程式擋不住關機，見 14.3）。
-   每次操作都有任務紀錄與操作紀錄，記下發起者與結果。

## 14.4 0.8.0 --- 通知與外部存活監控

目標：異常發生時主動通知，不必自己開網頁。設計見 5.4、7.1。

-   [ ] 建立事件資料模型（種類、設備、嚴重度、開始與結束時間、去重鍵、是否已確認）。
-   [ ] 由狀態轉換產生設備離線、Agent 心跳逾時事件；略過 `from_status` 與 `to_status` 相同的列，並排除使用者自己發起的睡眠與關機。
-   [ ] 備份失敗、超過 26 小時沒有成功的備份、NAS 複本失敗的事件。
-   [ ] 磁碟空間低於門檻的事件。
-   [ ] 通知管道介面與第一個實作：Discord（伺服器端的 Discord 設定放 `.env`）。
-   [ ] 通知冷卻；異常恢復時再通知一次。
-   [ ] 任務結果通知（由誰發起、成功或失敗）。
-   [ ] 事件頁：查詢、依設備與種類篩選、確認；總覽頁顯示未處理的數量。
-   [ ] 選定外部存活監控服務，Pi 定時向它報到（見 5.4）。

完成標準：

-   指定的異常會產生事件，同一異常不重複建立。
-   通知有冷卻時間，恢復時有通知。
-   Pi 當機時能經由外部服務收到通知。
-   使用者能查詢與處理事件。

## 14.5 0.8.x --- power_bot 改為薄殼

2026-11-17 決定：Discord Bot **保留，但變成較少使用的入口**；Web Dashboard 是主要入口。因此只做最小的改寫，不加新指令。

-   [ ] 建立服務 Token；Discord 白名單與原本寫死的 MAC、IP、使用者 ID 移入 `.env`。
-   [ ] `power_bot` 的指令改為呼叫後端 API，保留 `/wake`、`/sleep`、`/shutdown`、`/abort`、`/status` 的名稱與按鈕互動。
-   [ ] SSH 金鑰改為只由後端持有，Bot 不再直接連線桌機。
-   [ ] 新舊版並行測試，確認後移除舊版直接操作的程式碼，併入 `discord_bot/`。

完成標準：

-   Web 與 Discord 都能執行喚醒、睡眠、關機、取消，結果一致。
-   在 Discord 發起的關機可由 Web 取消，反之亦然（任務狀態共用）。
-   Bot 發起的操作出現在任務中心與操作紀錄。
-   非白名單的 Discord 使用者無法操作。

改寫完成前，Bot 發起的操作不會出現在任務中心與操作紀錄，這是已知的過渡狀態。

## 14.6 0.9.0 --- 筆電與 NAS

目標：四台設備都在同一個平台上，各自呈現適合的監控項目。

-   [ ] Agent 回報開機時間（`boot_time`，升級協定版本，伺服器同時接受新舊版 Agent），詳細頁與總覽顯示已運行時間。
-   [ ] 決定筆電在什麼情況下回報；確認筆電的 Tailscale 連線並開啟「Run unattended」。
-   [ ] 加入筆電 Agent 與基本監控。
-   [ ] 筆電休眠通知：休眠前告知伺服器，狀態顯示為 Sleeping 而非 Offline。
-   [ ] 確認 DS220j 的 DSM 版本，測試 SNMP v3 可取得的資料；不足時再評估 DSM API 與所需權限。
-   [ ] 以 SNMP v3 加入 NAS 基本狀態（容量、磁碟健康、溫度）。
-   [ ] NAS 儲存空間與磁碟異常接上 0.8.0 的事件與通知。
-   [ ] 建立 `device_config` 資料模型，依設備呈現個別監控項目。
-   [ ] 檢視桌機監控是否還有缺口（CPU、RAM、磁碟、網路已有）。

完成標準：

-   桌機、筆電、NAS、Pi 可在同一平台管理，各自呈現不同的監控項目。
-   筆電休眠時顯示為 Sleeping，不判為 Offline。

## 14.7 不排程（有需要再做）

-   [ ] GPU（pynvml）與 HWiNFO／LibreHardwareMonitor 感測整合。
-   [ ] 響應式手機介面。
-   [ ] 白名單管理介面（`DEVICEHUB_ALLOWED_USERS` 目前在 `.env`）。
-   [ ] Agent 偵測到 Token 被拒絕（401／403）時提示使用者：更新 Token 或解除安裝。待設計：Agent 以 SYSTEM 在背景啟動，自己無法顯示視窗；可能的做法是 Agent 改為持續重試並寫狀態檔，再由登入時啟動的小程式讀取並提示，按鈕開啟安裝程式的更新頁或解除安裝。設備被刪除與 Token 被撤銷對 Agent 都是 401，提示文字要涵蓋兩者。
-   [ ] 網路可達性檢查加入 Tailscale 節點狀態（目前只有 TCP 探測）。
-   [ ] Pi 的 systemd 服務監控（含 tailscaled、Discord Bot）、服務健康檢查事件、服務日誌查詢、經授權的服務重啟。
-   [ ] 簡易自動化規則。
-   [ ] 多設備歷史圖表與效能分析。
-   [ ] 網路拓樸視覺化。
-   [ ] 未來有 Docker 需求時加入容器管理。
-   [ ] **公開 repo（專題完成後）：** 目前的 repo 是私有的，歷史裡有桌機 MAC、區網 IP、Discord 伺服器與使用者 ID 等個人資訊，所以不直接改成公開，而是開新的 repo。做法：在複本上用 `git filter-repo --replace-text` 把這些字串在每個 commit 裡取代成示範值，保留完整歷史；檢查 commit 作者 email（必要時換成 GitHub 的 noreply 位址）；用 gitleaks 之類的工具掃過整段歷史；確認沒問題才推到新的公開 repo，舊的私有 repo 留作備份。在那之前，新寫的程式不要放真實的 MAC、IP、Discord ID，改放 `.env`（0.8.x 會把 Bot 寫死的資料搬進 `.env`），舊 repo 保持私有。

每個版本結束時至少做一次還原測試（見 11.5）。

## 14.8 舊階段對照

其他章節仍以「Phase N」稱呼，對應如下：

| 舊階段  | 原本的主題                 | 現在的位置 |
| ------- | -------------------------- | ---------- |
| Phase 0 | 需求與環境確認             | 已完成的在 14.1；實機確認在 0.6.0；筆電與 NAS 的確認在 0.9.0 |
| Phase 1 | 基礎後端、設備監控與 WOL   | 14.1；實機驗證在 0.6.0 |
| Phase 2 | 設備詳細資訊、筆電與 NAS   | 已完成的在 14.1；其餘在 0.9.0 |
| Phase 3 | power_bot 整合與電源操作   | 0.7.0（後端與 Web）、0.8.x（Bot） |
| Phase 4 | 事件中心與自動化           | 0.8.0；自動化規則不排程 |
| Phase 5 | 進階介面與分析             | 已完成的在 14.1；其餘不排程 |
| Phase 6 | 服務管理擴充               | 不排程 |

------------------------------------------------------------------------

# 15. 測試與驗收規劃

## 15.1 功能測試

-   [ ] 新設備能成功註冊。
-   [ ] Agent 能定期回報。
-   [ ] Dashboard 能顯示最新資料。
-   [ ] Agent 停止後狀態會更新，並記錄狀態轉換。
-   [ ] 設備恢復後狀態會恢復。
-   [ ] 網路檢查失敗但 Agent 正常時，顯示為 Partial 而非 Offline。
-   [ ] 筆電休眠後顯示為 Sleeping。
-   [ ] NAS SNMP 或 API 查詢失敗時不會使整個後端停止。
-   [ ] WOL 喚醒後、尚未登入 Windows 前，任務即判定成功（SSH 22 埠可連線）。
-   [ ] 睡眠、關機後探測不到主機時，任務判定成功。
-   [ ] 關機在取消窗口內被取消時，任務狀態為 Cancelled。
-   [ ] 倒數結束後主機仍在線時（例如倒數被 `shutdown /a` 取消，或關機很慢），任務進入 AwaitingConfirmation；逾時未確認則結束並記錄。
-   [ ] 已無待處理關機時送出取消，回報「沒有待處理的關機」，不誤報為成功取消。
-   [ ] 桌機已在線時發出 WOL，任務回報「已在線」。
-   [ ] 連續發出兩次 WOL 不會建立兩筆進行中的任務。
-   [ ] WOL 任務能正確記錄成功依據或逾時。
-   [ ] Discord 與 Web 的任務結果一致。
-   [ ] 事件通知不會因同一異常重複發送。
-   [ ] 舊版 Agent 回報時，Dashboard 顯示需要更新。

## 15.2 穩定性測試

-   [ ] Pi 5 長時間執行後服務仍正常。
-   [ ] Agent 斷線後能重新連線。
-   [ ] 網路短暫中斷不會造成資料錯亂，也不會立即誤判為 Offline。
-   [ ] 資料庫寫入失敗時有錯誤紀錄。
-   [ ] 大量歷史資料不會讓首頁查詢明顯變慢。
-   [ ] 保留清理排程能正確刪除過期資料。
-   [ ] 系統重啟後能恢復必要服務。
-   [ ] 能從備份檔成功還原資料庫。

## 15.3 安全性測試

-   [ ] 非允許清單的 Tailscale 帳號無法查看管理資料。
-   [ ] 從 Pi 本機以外無法直接連到 FastAPI 埠（無法偽造身分 header）。
-   [ ] 未註冊或已撤銷 Token 的 Agent 無法回報資料。
-   [ ] Agent 無法修改其他設備資訊，也無法冒用其他設備 ID。
-   [ ] 非白名單的 Discord 使用者指令會被拒絕並記錄。
-   [ ] 不允許任意 Shell 指令執行。
-   [ ] 以電源控制金鑰 SSH 到桌機時，非白名單指令（例如 `whoami`）回應 denied，且無法開啟互動式 shell。
-   [ ] 高影響操作有確認流程。
-   [ ] 憑證不會出現在 Git 儲存庫。
-   [ ] 管理介面不會意外暴露在公網。

------------------------------------------------------------------------

# 16. 風險與注意事項

| 風險                       | 可能影響                       | 預防方式 |
| -------------------------- | ------------------------------ | -------- |
| Tailscale 節點離線         | 無法取得遠端設備資料           | 分離網路狀態與 Agent 狀態 |
| 筆電休眠                   | 心跳中斷                       | 休眠通知，將休眠與離線判斷分開 |
| Agent 未在開機時啟動       | WOL 任務誤判逾時               | Agent 以開機觸發或服務方式執行；RDP 埠作為第二成功依據 |
| ICMP 被防火牆阻擋          | 網路可達性誤判                 | 使用 Tailscale 狀態與 TCP 埠檢查 |
| NAS API 權限不足           | 取得不到部分資訊               | 優先使用 SNMP v3；先確認 DSM 版本與 API |
| NAS 負載限制               | 額外監控造成負擔               | 以低頻率唯讀查詢為主 |
| Pi 5 資源不足              | 後端與監控服務不穩             | 控制採集頻率與資料量 |
| Pi 5 單一故障點            | 監控、WOL、通知全部失效        | systemd 自動重啟、外部存活監控、Agent 反向偵測 |
| microSD 寫入耗損或斷電損壞 | 儲存媒介損壞、資料遺失         | 心跳只進記憶體、每 60 秒批次寫入、每日備份到 NAS、實測寫入量後評估改用 NVMe SSD |
| Agent 憑證外洩             | 未授權設備回報或操作           | 個別 Token、撤銷與輪替 |
| 電源控制 SSH 金鑰外洩      | 他人讓桌機睡眠或關機           | forced command 白名單、`no-pty` 等限制、金鑰只存於後端、可從 `authorized_keys` 移除撤銷 |
| 桌機區網 IP 變動           | 探測與 SSH 失敗，誤判離線      | 路由器 DHCP 保留；IP 存於 `devices` 便於修改 |
| power_bot 遷移中斷使用     | 暫時無法遠端喚醒或關機         | 新舊版並行，舊版 `bot.py` 保留為備援 |
| Discord 帳號被盜           | 他人觸發 WOL 或關機            | 使用者 ID 白名單、帳號 2FA、Discord 可執行範圍小於 Web |
| Agent 與伺服器版本不一致   | 回報失敗或資料錯誤             | 協定版本欄位與向下相容 |
| 遠端操作失敗               | 設備狀態與任務結果不一致       | 任務逾時、重試與結果驗證 |
| 歷史資料過多               | SQLite 膨脹、查詢變慢          | 寬表、彙整、Phase 1 起執行保留清理 |
| 監控誤報                   | 通知過多                       | 連續失敗判斷、事件去重與通知冷卻時間 |

------------------------------------------------------------------------

# 17. 第一版（MVP）範圍

MVP 即 Phase 1 的成果。為避免專案一開始就過度龐大，第一個可用版本只完成以下功能：

1.  Raspberry Pi 5 執行 FastAPI，經 `tailscale serve` 只在 Tailscale 網路內提供 HTTPS。
2.  以 Tailscale 身分驗證使用者，以個別 Token 驗證 Agent。
3.  SQLite 儲存設備資訊、狀態與狀態轉換紀錄，並透過 Alembic 管理 schema。
4.  Windows 桌機 Agent 開機時啟動並定期回報。
5.  Pi 5 蒐集自身基本監控資訊。
6.  Web Dashboard 顯示桌機與 Pi 狀態。
7.  顯示 CPU、RAM、磁碟、最後回報時間與失敗原因。
8.  能依網路檢查與 Agent 心跳判斷綜合狀態，並辨識 Agent 逾時。
9.  能從 Web 喚醒桌機並追蹤是否真正上線。
10. 原始資料保留清理與每日資料庫備份。

**MVP 暫不包含：**

-   筆電 Agent 與 NAS 監控。
-   Discord Bot 整合（`power_bot` 照常運作，Discord 端的喚醒、睡眠、關機仍由它提供）。
-   Web 端的睡眠、關機等其他電源操作（Phase 3）。
-   Docker 管理。
-   任意遠端命令執行。
-   複雜自動化。
-   完整網路拓樸。
-   多角色權限系統。
-   大量硬體感測器整合。

MVP 的目的不是功能多，而是驗證核心架構可行、穩定、安全且容易擴充。

------------------------------------------------------------------------

# 18. 開發前仍需確認的項目

已併入第 14 節（實機確認在 14.2，筆電與 NAS 在 14.6），統一在該處追蹤，避免兩份清單不同步。

------------------------------------------------------------------------

# 19. 專案成功標準

本專案第一個完整版本應達成：

-   能從單一 Dashboard 查看多台設備。
-   能管理家中與外出設備。
-   能清楚區分設備網路狀態、Agent 狀態與服務狀態。
-   能依設備用途調整監控深度。
-   能透過 Web 與 Discord 操作指定的安全任務。
-   能追蹤任務是否成功，而非只顯示已送出請求。
-   能記錄設備事件並發送通知。
-   能查詢基本歷史數據。
-   能在中央伺服器故障時收到通知。
-   能在不大幅修改核心架構的情況下新增設備。
-   能在安全、穩定與可維護的前提下持續擴充。

------------------------------------------------------------------------

# 20. 結語與下一步

0.5.0 起 MVP 的功能都已完成；0.5.2 之後做過一次完整的程式碼審查並修復（見 `docs/code-review-2026-11.md`），這些修復尚未部署到 Pi。

接下來的順序（細節見第 14 節）：

1.  **0.7.0（包含原 0.6.0）：** 2026-12 審查已修完；一次實機驗收（Pi 升級與沙箱、還原測試、安裝程式手動測試、電源操作端到端，`docs/acceptance-0.7.0.md`）通過後直接發版，睡眠、關機、取消、強制關機可從 Web 執行。0.6.0 不另外發，一週觀察改在發版後。
3.  **0.8.0 通知與外部存活監控：** 事件、Discord 通知與冷卻、Pi 當機時由外部服務通知。
4.  **0.8.x `power_bot` 改為薄殼：** Bot 保留但較少使用（見 6.4）。
5.  **0.9.0 筆電與 NAS：** 開機時間、筆電休眠辨識、NAS SNMP、`device_config`。

寫程式時不能違反的安全與資料庫規則記在 repo 根目錄的 `CLAUDE.md`。

**核心原則：先建立可靠且安全的設備管理核心，再逐步增加遠端操作、事件通知、自動化與服務管理。**

這份文件是前期規劃基準。實作時可依設備實際支援能力、測試結果與使用需求調整，不必為了完全符合文件而保留不必要的功能。
