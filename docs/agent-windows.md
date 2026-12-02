# 安裝 Windows Agent（開機自動啟動）

安裝後，Agent 會在 **Windows 開機時以 SYSTEM 身分啟動**，不需要任何人登入。
這讓桌機被 WOL 喚醒、停在登入畫面時，Dashboard 也能收到心跳。

目標電腦不需要 Python、uv 或這個 repo：安裝程式已經包含所有東西。
需求：Windows 10 / 11，64 位元。

## 前置條件

**Tailscale 開啟 Run unattended**（每台只需做一次）：系統匣的 Tailscale 圖示 → **Preferences** → 勾選 **Run unattended**。
沒有開啟的話，沒人登入時 Tailscale 不會連線，Agent 就連不到 Pi。

## 安裝

1. 在 Dashboard 的 **設定** 頁新增這台設備（選好網路位置：家中／外地），按「發行 Agent Token」。
2. 頁面會顯示 **下載安裝程式**、伺服器網址和 Token。在要安裝的電腦上下載並執行
   `DeviceHub-Agent-Setup-<版本>.exe`，按「是」允許以系統管理員執行。
   第一次執行時 Windows 可能顯示「Windows 已保護您的電腦」（安裝程式沒有程式碼簽章）：
   按「其他資訊 → 仍要執行」。
3. 在安裝程式貼上網址和 Token，按「確認」。安裝程式會先向伺服器確認，並顯示 Token 屬於哪台設備；
   有錯會直接在畫面上說明，不會開始安裝。
4. 「確認」→「安裝」。完成畫面會顯示伺服器收到第一次心跳的時間。

## 安裝後的檔案位置

| 路徑 | 內容 |
| --- | --- |
| `C:\Program Files\DeviceHub Agent\` | 程式：`devicehub-agent.exe`（已包含 Python）、安裝／解除安裝程式 |
| `C:\ProgramData\DeviceHub\agent.env` | 伺服器網址與 Token，只有 SYSTEM 和 Administrators 能讀 |
| `C:\ProgramData\DeviceHub\logs\agent.log` | 日誌，超過 1 MB 輪替，保留 5 份 |

工作排程器中的工作：`\DeviceHub\DeviceHub Agent`

- 開機時以 SYSTEM 執行。
- 另外每 5 分鐘觸發一次，作為看門狗：Agent 正在執行時不會重複啟動，Agent 結束了就會重新啟動。
- 使用電池時也會執行，沒有執行時間上限。

## 更新

在設定頁的「Windows Agent 安裝程式」卡片下載新版（不用發行 Token），執行。它會偵測到已安裝的 Agent，Token 仍有效時直接按「更新」，不用再貼。
原本的 Token 已撤銷的話（伺服器回 401 `invalid agent token`），會請你貼新的。
設備在「設定」頁被停用時（伺服器回 403）Token 仍然有效：安裝程式會保留它並說明原因，重新啟用設備後按「重試」即可，也可以直接沿用原設定更新。

更新時會先停用排程工作再停止 Agent，避免看門狗在複製檔案時把 Agent 重新啟動、鎖住檔案；建立新的排程工作時再啟用。
更新中途失敗時，安裝程式會把排程工作重新啟用，舊版 Agent 照常在開機和看門狗觸發時啟動。
複製檔案的記錄在 `C:\ProgramData\DeviceHub\logs\setup-engine.log`。

舊版（PowerShell 腳本 `install-agent.ps1` 裝的）也會被偵測到並換成新版，
舊的 `C:\ProgramData\DeviceHub\python\` 和 `agent\` 會被刪除，`agent.env` 和日誌保留。

## 移除

Windows **設定 → 應用程式 → DeviceHub Agent → 解除安裝**。可以選擇保留設定與日誌（之後重新安裝不用再貼 Token）。
不保留設定時，解除安裝會在停止 Agent 之後、刪除 `agent.env` 之前，用裡面的網址和 Token 向伺服器撤銷這個 Token（`POST /api/agent/revoke`）。
伺服器連不到或撤銷失敗時，解除安裝照樣完成，最後一頁會說明沒有撤銷，請到 Dashboard「設定」手動撤銷；
設定資料夾權限不安全時不會讀取也不會送出裡面的 Token，同樣要手動撤銷。
勾選保留設定時不會撤銷，Token 仍然有效，重新安裝時沿用；這台電腦不再使用的話，到 Dashboard「設定」撤銷。
只用 `C:\Program Files\DeviceHub Agent\unins000.exe` 移除（或由 winget 這類工具靜默移除）時不會經過安裝程式：
排程工作會被刪除、Agent 會被停止，其餘等同勾選保留設定：`agent.env` 和日誌留著，Token 不會撤銷。

## 建置安裝程式（開發用）

在已 clone repo 的 Windows 電腦上：

```powershell
winget install JRSoftware.InnoSetup
```

```powershell
winget install Microsoft.DotNet.SDK.8
```

```powershell
.\deploy\windows\build-agent-installer.ps1 -Upload <使用者>@<Pi 的 Tailscale 名稱>
```

產出 `build\out\DeviceHub-Agent-Setup-<版本>.exe`，`-Upload` 會用 scp 傳到 Pi 的
`~/devicehub/server/data/downloads/`，設定頁就會提供下載。版本號取自根目錄的
`VERSION`（見 README「發版」）。

組成：PyInstaller 打包 Agent → Inno Setup 做檔案引擎（`deploy/windows/installer/engine.iss`）
→ WPF 安裝程式（`deploy/windows/setup/`，.NET Framework 4.8，Windows 內建）把引擎包進去。

## 驗收

| # | 測試 | 預期結果 |
| --- | --- | --- |
| 1 | 安裝完成 | 完成畫面顯示收到第一次心跳；Dashboard 上持續有心跳 |
| 2 | 工作管理員 → 詳細資料 → 結束 `devicehub-agent.exe` | 5 分鐘內自動恢復回報 |
| 3 | **重新開機，但不登入** | 從手機打開 Dashboard，看得到這台的心跳 |
| 4 | 筆電拔掉電源 | 持續回報 |
| 5 | 睡眠後喚醒 | 喚醒後繼續回報 |
| 6 | 家中桌機：用 power_bot `/shutdown` 關機，再 `/wake` 喚醒，**不登入** | Dashboard 看得到桌機心跳 |
| 7 | 設定 → 應用程式 → 解除安裝 | 排程工作與 `C:\Program Files\DeviceHub Agent` 都被移除 |
| 8 | 直接執行 `unins000.exe /SILENT` | 排程工作被刪除、`devicehub-agent.exe` 已結束；`agent.env` 保留 |

## 疑難排解

| 症狀 | 檢查 |
| --- | --- |
| 安裝程式說連不到伺服器 | 這台電腦的 Tailscale 沒登入或沒連線；網址要是開 Dashboard 用的網址 |
| 安裝程式說不接受 Token | Token 貼錯或已撤銷；到設定頁重新發行 |
| 安裝程式說設備已停用 | 到設定頁重新啟用這台設備；Token 不用重新發行 |
| 安裝程式說回應 HTTP 401，但不是 DeviceHub 的回應 | 網址指到的不是 DeviceHub，或中間有代理要求登入；Token 不一定有問題 |
| 安裝程式說「設定資料夾不安全」 | `C:\ProgramData\DeviceHub` 不是系統管理員建立的、是連結（junction），或允許一般帳號寫入（`agent.env` 是允許讀取）。確認來源後，以系統管理員刪除整個資料夾再重新安裝 |
| 安裝完成但沒有收到回報 | 畫面會顯示日誌最後幾行；完整日誌在 `C:\ProgramData\DeviceHub\logs\agent.log` |
| 日誌出現 `server rejected the agent token` | Token 已撤銷；發行新的，再執行一次安裝程式 |
| 日誌出現 `cannot reach server` | Tailscale 沒連線（未開 Run unattended？）或 Pi 離線 |
| 登入後才有心跳 | Tailscale 沒有開 Run unattended |
| 一般帳號打不開 `agent.env` | 正常：只有 SYSTEM 和 Administrators 能讀 |
| 「上次執行結果」是 `0x800710E0` | 正常：看門狗觸發時 Agent 仍在執行，依「不要啟動新的執行個體」被略過 |

## 舊的 PowerShell 安裝方式（已停用）

`deploy/windows/install-agent.ps1`、`install-agent.cmd`、`uninstall-agent.ps1` **已停用，不要再使用**，一律改用上面的安裝程式。

- **在有多個帳號的電腦上不安全**：腳本沿用已經存在的 `C:\ProgramData\DeviceHub`，不檢查是誰建立的。
  一般帳號若先建好這個資料夾，之後仍能以擁有者身分把權限改回來，讀到 Token，甚至讓 Agent 以 SYSTEM 身分執行它放進去的程式
  （2026-12 審查 P2-13）。安裝程式遇到這種資料夾會拒絕使用。
- 只有一個帳號的電腦不受影響，但腳本不再維護。
- 之前用腳本裝的電腦，執行安裝程式就會被偵測到並換成新版（見「更新」）。
- 安裝程式的實機驗收通過後，這三個檔案就會移除（規劃書 14.2）。
