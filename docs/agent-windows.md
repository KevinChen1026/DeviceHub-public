# 安裝 Windows Agent（開機自動啟動）

安裝後，Agent 會在 **Windows 開機時以 SYSTEM 身分啟動**，不需要任何人登入。
這讓桌機被 WOL 喚醒、停在登入畫面時，Dashboard 也能收到心跳。

## 安裝後的檔案位置

| 路徑 | 內容 |
| --- | --- |
| `C:\ProgramData\DeviceHub\python\` | Agent 專用的 Python 3.13（與你帳號底下的 uv 分開） |
| `C:\ProgramData\DeviceHub\agent\.venv\` | Agent 和相依套件，版本依 `uv.lock` |
| `C:\ProgramData\DeviceHub\agent.env` | 伺服器網址與 Token，只有 SYSTEM 和 Administrators 能讀 |
| `C:\ProgramData\DeviceHub\logs\agent.log` | 日誌，超過 1 MB 輪替，保留 5 份 |

工作排程器中的工作：`\DeviceHub\DeviceHub Agent`

- 開機時以 SYSTEM 執行。
- 另外每 5 分鐘觸發一次，作為看門狗：Agent 正在執行時不會重複啟動，Agent 結束了就會重新啟動。
- 使用電池時也會執行，沒有執行時間上限。

整個 `C:\ProgramData\DeviceHub\` 只有 SYSTEM 和 Administrators 能寫入。
（ProgramData 預設允許一般使用者在子資料夾建立檔案，若不鎖住，任何人都能放一個檔案讓 SYSTEM 執行。）

## 前置條件

1. **Tailscale 開啟 Run unattended**（每台只需做一次）

   系統匣的 Tailscale 圖示 → **Preferences** → 勾選 **Run unattended**。

   沒有開啟的話，沒人登入時 Tailscale 不會連線，Agent 就連不到 Pi。

2. **已安裝 uv 與這個 repo**

   ```bash
   git clone https://github.com/KevinChen1026/DeviceHub.git
   ```

3. **在 DeviceHub 的「設定」頁新增設備並發行 Token**（每台設備各一組）

   新增設備時選好網路位置（家中／外地）和位址，存檔後按「發行 Agent Token」。頁面會顯示伺服器網址和 Token，Token 只顯示一次。

   沒有網頁可用時，也可以在 Pi 上用 `devicehub-admin add-device` 和 `devicehub-admin issue-token`。

## 安裝

在 repo 資料夾中**雙擊 `deploy\windows\install-agent.cmd`**，同意以系統管理員執行，會跳出「DeviceHub Agent setup」視窗：

1. **Server URL**：貼上「設定」頁顯示的網址（就是你開 Dashboard 的網址）。
2. **Agent token**：貼上 Token。顯示為圓點，可勾「Show token」確認。
3. 按 **Check and install**。視窗會先確認連得到 DeviceHub、Token 有效，並顯示錯誤原因（例如提醒檢查 Tailscale、Token 已撤銷）；都正確才會關閉視窗開始安裝，完成時跳出結果。

兩個欄位都是一般文字框，Ctrl+V 和右鍵貼上都能用。兩者都確認過才會開始安裝，所以填錯不會留下裝到一半的東西。電腦上沒有 `uv` 時，安裝程式會詢問是否用 winget 安裝。重新安裝時，如果原本存的 Token 還有效，就不會再問。

遠端連線、沒有桌面可用時，加上 `-NoWindow` 改在主控台輸入。

也可以在系統管理員 PowerShell 直接執行，並用參數帶入網址：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\install-agent.ps1 -ServerUrl https://kevin-pi.<tailnet>.ts.net
```

如果這台電腦已經用 `uv run devicehub-agent` 跑過 Agent，可以直接沿用 `agents\windows\.env` 裡的網址和 Token：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\install-agent.ps1 -FromEnvFile
```

安裝完成時，腳本會顯示工作狀態和日誌最後幾行，狀態應為 `Running`。

**裝好之後，請停掉手動執行的 `uv run devicehub-agent`**，避免同一台設備送兩份心跳。

## 更新

`git pull` 之後，再雙擊一次 `install-agent.cmd`（或以系統管理員身分執行安裝腳本，不需要參數）。設定和 Token 會保留，安裝前一樣會先確認 Token 仍然有效。

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\install-agent.ps1
```

要更換 Token：在「設定」頁發行新的，執行安裝腳本並加上 `-ResetToken`（或先撤銷舊的，再雙擊 `install-agent.cmd`，視窗會請你貼新的）。

## 移除

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\windows\uninstall-agent.ps1
```

加上 `-KeepLogs` 可保留日誌。移除後，記得在 Pi 上撤銷該設備的 Token（`devicehub-admin list` 查前綴，再 `devicehub-admin revoke-token <前綴>`）。

## 驗收

| # | 測試 | 預期結果 |
| --- | --- | --- |
| 1 | 安裝完成 | Dashboard 上這台設備持續有心跳 |
| 2 | 工作管理員 → 詳細資料 → 結束 `C:\ProgramData\DeviceHub\...\python.exe` | 5 分鐘內自動恢復回報 |
| 3 | **重新開機，但不登入** | 從手機打開 Dashboard，看得到這台的心跳 |
| 4 | 筆電拔掉電源 | 持續回報 |
| 5 | 睡眠後喚醒 | 喚醒後繼續回報 |
| 6 | 家中桌機：用 power_bot `/shutdown` 關機，再 `/wake` 喚醒，**不登入** | Dashboard 看得到桌機心跳 |

## 疑難排解

| 症狀 | 檢查 |
| --- | --- |
| 狀態不是 `Running` | 看 `C:\ProgramData\DeviceHub\logs\agent.log`；工作排程器 → `DeviceHub` → 歷程記錄 |
| 日誌出現 `server rejected the agent token` | Token 錯誤或已撤銷；在 Pi 重新發行後，執行安裝腳本加 `-ResetToken` |
| 日誌出現 `cannot reach server` | Tailscale 沒連線（未開 Run unattended？）或 Pi 離線 |
| 登入後才有心跳 | Tailscale 沒有開 Run unattended |
| 一般帳號打不開 `agent.env` | 正常：只有 SYSTEM 和 Administrators 能讀 |
| 「上次執行結果」是 `0x800710E0`（十進位 2147946720） | 正常：看門狗觸發時 Agent 仍在執行，依「不要啟動新的執行個體」被略過。Agent 本身沒有重啟 |
| 工作管理員裡有兩個 `python.exe` | 正常：venv 的 `python.exe` 是啟動器，會再啟動真正的 Python，兩個合計約 35 MB |
