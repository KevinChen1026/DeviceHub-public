# 0.7.0 實機驗收清單（審查修復第 4、6、7 輪合併）

2026-12-04 決定：不另外發 0.6.0、不跑一週，審查修復、安裝程式與電源操作一起在實機驗收後**直接發 0.7.0**
（0.6.0 這個版本號跳過）。長時間運行的項目（記憶體、microSD 寫入量、每日備份與 NAS 複本連續成功）
改在發版後的日常使用中觀察。

照順序做，每一步打勾。任何一步結果不如預期就先停下來，把指令輸出貼給 Claude 再繼續。
指令以使用者 `kevin`、程式在 `~/devicehub` 為準。整理自規劃書 14.2、14.3、`docs/deployment.md`、
`docs/agent-windows.md` 與 `docs/code-review-2026-12.md` 的「需要在實機確認的項目」。

---

## A. Pi：升級前的保險（2026-12-04 已完成）

- [x] **A1. 立即備份**：設定頁「備份」→「立即備份」。
- [x] **A4. 備份的複本試跑 `migrate`**：`the schema is already at 0011`（2026-12-01 的更新已升級過，這次沒有新的 migration）。
  指令留作紀錄：

  ```bash
  cd ~/devicehub && DEVICEHUB_DB_PATH=$HOME/migrate-test/devicehub.db DEVICEHUB_PORT=18000 .venv/bin/devicehub-admin migrate
  ```

  `DEVICEHUB_PORT=18000` 是因為 `migrate` 也會拒絕在 `127.0.0.1:8000` 有服務時執行；複本有自己的資料庫鎖，所以只略過埠的檢查是安全的。
- [x] **A5. `mode=ro` 沒有留下空的 `-wal`**（P2-11）：複本目錄只有 `devicehub.db`（600）與 `devicehub.db.lock`。

## B. Pi：更新、沙箱與確認

- [ ] **B1. 套用新的 systemd unit**（0.7.0 加了沙箱：`ProtectSystem=strict`、`ProtectHome=read-only`、只有 `server/data` 與 NAS 複本目錄可寫，見 `docs/deployment.md`「沙箱」）：

  ```bash
  cd ~/devicehub && git pull --ff-only && sudo cp deploy/systemd/devicehub-api.service /etc/systemd/system/ && sudo systemctl daemon-reload
  ```

- [ ] **B2. 更新並重啟**：

  ```bash
  ~/devicehub/scripts/update-devicehub.sh
  ```

- [ ] **B3. 啟動 log 沒有錯誤**，特別注意 `Read-only file system`、`Permission denied`：

  ```bash
  journalctl -u devicehub-api -n 50 --no-pager
  ```

- [ ] **B4. 沙箱真的生效**：

  ```bash
  systemctl show devicehub-api -p ProtectSystem -p ProtectHome -p ReadWritePaths -p UMask
  ```

  預期 `ProtectSystem=strict`、`ProtectHome=read-only`、`UMask=0077`。
- [ ] **B5. 沙箱裡還能寫的都寫得進去**：設定頁按「立即備份」成功（有設 NAS 的話複本也成功）。
- [ ] **B6. Dashboard**：
  - 設備都在、Agent 繼續回報。
  - Pi 這台讀得到 CPU 溫度與系統碟寫入速率（沙箱改了掛載，這兩個要確認）。
  - 設備頁圖表切到 7 天、30 天，離線區段的陰影正確；總覽的趨勢圖正常。

## C. Pi：整套測試（另一份 clone，不動正式環境的 venv）

- [ ] **C1.**

  ```bash
  rm -rf /tmp/dh-test && git clone ~/devicehub /tmp/dh-test && cd /tmp/dh-test && uv sync --all-packages --locked && uv run pytest -q
  ```

  預期全過；只在 Linux 執行的測試（目錄 `fsync`、`flock`、備份權限）這時才會真的跑。結束後 `rm -rf /tmp/dh-test`。

## D. Pi：還原演練

照 `docs/deployment.md`「還原」：

- [ ] **D1.** `sudo systemctl stop devicehub-api`
- [ ] **D2.** 對 A1 的備份執行 `cd ~/devicehub && .venv/bin/devicehub-admin restore server/data/backups/<檔名>.db`，記下它印出的步驟。
- [ ] **D3.** `sudo systemctl start devicehub-api`，再 `curl -fsS http://127.0.0.1:8000/health`。
- [ ] **D4.** Dashboard 上設備都在、Agent 恢復回報。（A1 之後才產生的指標會消失，這是正常的。）
- [ ] **D5. 備份權限**：

  ```bash
  stat -c '%a %n' ~/devicehub/server/data/backups ~/devicehub/server/data/backups/*.db | head
  ```

  預期目錄 `700`、檔案 `600`。

## E. 電源控制：Pi 端

之前測試時已經做過的步驟（金鑰、`known_hosts`、`.env`），確認還在就好，不用重做。

- [ ] **E1. 金鑰與 `known_hosts` 在 `server/data/ssh/`**（沙箱只讓伺服器讀得到這裡與家目錄的唯讀內容）：

  ```bash
  ls -la ~/devicehub/server/data/ssh/ && grep '^DEVICEHUB_SSH' ~/devicehub/server/.env
  ```

  沒有的話照 `docs/deployment.md` 第 9 節「Pi 端」做。`known_hosts` 記的位址要和設定頁裡桌機的位址**一字不差**。
- [ ] **E2. OpenSSH 對 `user@host` 的切法**（審查項目）：

  ```bash
  ssh -G 'kevin@<桌機的位址>' | grep -E '^(user|hostname) '
  ```

  預期 `user kevin`、`hostname <桌機的位址>`。

## F. 電源控制：桌機端

- [ ] **F1. 換上新位置的腳本**：把 repo 的 `deploy/windows/powerctl.ps1` 整個檔案複製到 `C:\powerctl\powerctl.ps1`（內容與舊的 `power_bot/powerctl.ps1` 相同，搬家而已；直接覆蓋，`powerctl.log` 留著）。
- [ ] **F2. `C:\powerctl` 的權限**（審查報告推測可能太寬，**一直沒確認過**）：照 `docs/deployment.md` 第 9 節「桌機端的檔案權限」第 1 步，先只看：

  ```powershell
  icacls C:\powerctl
  ```

  有 `Users`、`Everyone`、`Authenticated Users` 帶 `W`、`M`、`F` 的話做第 2、3 步。
- [ ] **F3. `authorized_keys` 那一行綁的是 DeviceHub 的金鑰**，而且從 Pi 驗證：`ping` 回 `ok`、`whoami` 回 `denied`、不加指令回 `denied`（第 9 節「桌機端」第 4 步）。
- [ ] **F4.** `powercfg /hibernate off` 已執行；睡眠是 S3 而不是休眠（睡眠後按電源鍵立刻回到桌面，不是重新開機的畫面）。

## G. 電源控制：端到端

先在設定頁把桌機的「電源控制」設為 SSH、填 SSH 使用者，探測埠 22。每一項做完都看一眼 `C:\powerctl\powerctl.log` 有沒有多一行，以及 Dashboard 的操作紀錄。

- [ ] **G1. 檢查控制通道**：回「控制通道正常」。
- [ ] **G2. 睡眠**：任務成功；桌機離線後立刻顯示「離線（已由 DeviceHub 睡眠或關機）」，沒有先出現約一分鐘的「部分異常」。
- [ ] **G3. 從睡眠喚醒**（Web 的喚醒）：任務成功，回到在線。
- [ ] **G4. 關機後在倒數中取消**：按關機 → 倒數中按「取消關機」→ 顯示已取消，桌機沒關。
- [ ] **G5. 在 Dashboard 按關機、桌機上手動 `shutdown /a`**（P2-1）：倒數結束後設備仍在線，Dashboard 進入「等待確認」；這時按「取消關機」應該把任務結束，不會卡 300 秒。
- [ ] **G6. 關機到底**：倒數結束後桌機關機，任務成功，顯示「離線（已由 DeviceHub 睡眠或關機）」。（倒數結束會直接關閉程式，先存檔。）
- [ ] **G7. 從完全關機（S5）喚醒**：任務成功。
- [ ] **G8. 強制關機**：在 G5 的「等待確認」狀態下改按「強制關機」，桌機關機、任務成功。
- [ ] **G9.**（有機會再做）Windows Update 安裝更新時，port 22 是否在約 77 秒後仍連得上。

## H. Windows：安裝程式

先在桌機建置（`docs/agent-windows.md`「建置安裝程式」），用 `-Upload` 傳到 Pi，設定頁就能下載。
版本號在 I 才改，這時建出來的仍是 0.5.2。

驗收表（`docs/agent-windows.md`「驗收」）：

- [ ] **H1.** 全新安裝：完成畫面顯示收到第一次心跳。
- [ ] **H2.** 結束 `devicehub-agent.exe`：5 分鐘內自動恢復。
- [ ] **H3.** 重新開機但不登入：手機上看得到這台的心跳。
- [ ] **H4.** 筆電拔電源：持續回報。
- [ ] **H5.** 睡眠後喚醒：繼續回報。
- [ ] **H6.** 從「設定 → 應用程式」解除安裝：排程工作與 `C:\Program Files\DeviceHub Agent` 都被移除。
- [ ] **H7.** `unins000.exe /SILENT`：排程工作刪除、Agent 結束、`agent.env` 保留。

審查追加的項目：

- [ ] **H8.** 全新安裝後只有 SYSTEM 與 Administrators：`icacls C:\ProgramData\DeviceHub`
- [ ] **H9.** 不安全的資料夾要被拒絕（每種測完以系統管理員刪掉 `C:\ProgramData\DeviceHub` 再測下一種）：
  - 一般帳號先建好 `C:\ProgramData\DeviceHub`。
  - `C:\ProgramData\DeviceHub` 是指向不存在位置的 junction（`mklink /J`，P2-19）。
  - 資料夾裡有指向別處的硬連結。

  預期：安裝程式顯示「設定資料夾不安全」，不繼續安裝。
- [ ] **H10.** 從舊版（舊腳本或前一次安裝）更新：看門狗沒有鎖住檔案導致更新失敗（P3-41）。
- [ ] **H11.** Pi 的服務停著時更新：安裝程式說明連不到伺服器，不會弄壞現有安裝。
- [ ] **H12.** 勾「保留設定」解除安裝後重裝：不用重新輸入 Token。
- [ ] **H13.** 不保留設定解除安裝：設定頁看到這台的 Token 已撤銷。Pi 服務停著時再解除安裝一次：照樣完成，最後一頁說明沒有撤銷。
- [ ] **H14.** 所有設備都換成新安裝程式後告訴 Claude，發版時一起移除舊的 `install-agent.ps1`／`.cmd`／`uninstall-agent.ps1`。

## I. 發版（Claude 做，等上面通過）

- [ ] `scripts/bump_version.py` 改成 0.7.0，CHANGELOG「未發版」整理成 0.7.0，打 tag、push。
- [ ] Pi 再跑一次 `~/devicehub/scripts/update-devicehub.sh`，安裝程式以 0.7.0 重新建置上傳。

## 選做：系統層

- [ ] **記憶體 cgroup**：照規劃書 14.2，在 `/boot/firmware/cmdline.txt` **同一行結尾**加上 `cgroup_enable=memory cgroup_memory=1`（先備份；這個檔案只能有一行），重開機後：

  ```bash
  cat /sys/fs/cgroup/cgroup.controllers && systemctl show devicehub-api -p MemoryCurrent
  ```

  預期出現 `memory`，`MemoryCurrent` 有數字。重開機後也順便確認：服務自己起來、時間正確、當天的備份有補做。
- [ ] **NAS 複本**：照 `docs/deployment.md`「第二份複本」設定掛載，「立即備份」後確認檔案在 NAS 上。

## 發版後持續觀察

- 每日備份（與 NAS 複本）連續成功。
- 一週後記錄：`systemctl show devicehub-api -p NRestarts -p ActiveEnterTimestamp -p MemoryCurrent`，以及設備頁「系統碟寫入」一週的量（決定要不要換 SSD，規劃書 4.4）。

## 結果紀錄

| 項目 | 日期 | 結果 | 備註 |
| --- | --- | --- | --- |
| A1、A4、A5 | 2026-12-04 | 通過 | 0011 已在 2026-12-01 套用 |
|  |  |  |  |
