#!/usr/bin/env bash
# DeviceHub — Raspberry Pi 5 環境檢查（Phase 0）
#
# 只讀取資訊，不修改任何設定、不安裝任何東西。
# 用法：
#   bash pi_check.sh | tee pi_check.txt
#
# 可用環境變數覆寫桌機資訊（預設值取自 power_bot/bot.py）：
#   PC_MAC=AA:BB:CC:00:11:22 PC_IPS="192.168.0.124 192.168.0.123" bash pi_check.sh

PC_MAC="${PC_MAC:-AA:BB:CC:00:11:22}"
PC_IPS="${PC_IPS:-192.168.0.124 192.168.0.123}"

section() { printf '\n==================== %s ====================\n' "$1"; }
have()    { command -v "$1" >/dev/null 2>&1; }
run()     { printf '$ %s\n' "$*"; "$@" 2>&1 || printf '(指令失敗，結束碼 %s)\n' "$?"; }

# TCP 探測，不依賴 nc（Pi OS 預設不一定有）
probe() {
    local host="$1" port="$2"
    if timeout 2 bash -c "exec 3<>/dev/tcp/${host}/${port}" 2>/dev/null; then
        echo "open"
    else
        echo "closed/unreachable"
    fi
}

printf 'DeviceHub Pi check — %s\n' "$(date -u '+%Y-%m-%d %H:%M:%S UTC')"

# ------------------------------------------------------------
section "1. 硬體與作業系統"
[ -r /proc/device-tree/model ] && printf 'Model: %s\n' "$(tr -d '\0' < /proc/device-tree/model)"
run uname -srm
if [ -r /etc/os-release ]; then
    grep -E '^(PRETTY_NAME|VERSION_CODENAME)=' /etc/os-release
fi
run getconf LONG_BIT
run uptime
run free -h

# ------------------------------------------------------------
section "2. Python"
for py in python3 python3.11 python3.12 python3.13; do
    have "$py" && printf '%-11s %s\n' "$py" "$("$py" --version 2>&1)"
done
if have python3; then
    python3 - <<'EOF'
import importlib.util, sqlite3, ssl
print("sqlite3 library :", sqlite3.sqlite_version)
print("openssl         :", ssl.OPENSSL_VERSION)
for mod in ("venv", "ensurepip", "pip"):
    print(f"module {mod:<9}:", "available" if importlib.util.find_spec(mod) else "MISSING")
EOF
fi
have pipx && echo "pipx: installed" || echo "pipx: not installed"
have uv && echo "uv: $(uv --version 2>&1)" || echo "uv: not installed"

# ------------------------------------------------------------
section "3. 儲存媒介"
ROOT_SRC="$(findmnt -n -o SOURCE /)"
printf 'Root filesystem source: %s\n' "$ROOT_SRC"
case "$ROOT_SRC" in
    /dev/mmcblk*) echo "=> 判定：microSD 卡" ;;
    /dev/nvme*)   echo "=> 判定：NVMe SSD" ;;
    /dev/sd*)     echo "=> 判定：USB 儲存裝置（SSD 或隨身碟，見下方型號）" ;;
    *)            echo "=> 判定：無法自動判斷" ;;
esac
run lsblk -o NAME,SIZE,TYPE,TRAN,MODEL,MOUNTPOINTS
run df -h /
[ -e /dev/watchdog ] && echo "Hardware watchdog: /dev/watchdog 存在" || echo "Hardware watchdog: 未找到 /dev/watchdog"

# ------------------------------------------------------------
section "4. 溫度與供電"
if have vcgencmd; then
    run vcgencmd measure_temp
    # throttled=0x0 代表從開機至今沒有降頻或電壓不足
    run vcgencmd get_throttled
else
    echo "vcgencmd 不存在"
fi

# ------------------------------------------------------------
section "5. 時間同步"
if have timedatectl; then
    timedatectl 2>&1 | grep -E 'Time zone|synchronized|NTP service'
fi

# ------------------------------------------------------------
section "6. 區域網路"
run hostname
ip -4 -o addr show scope global 2>&1 | awk '{print $2, $4, "brd", $6}'
run ip route show default

# ------------------------------------------------------------
section "7. Tailscale"
if have tailscale; then
    run tailscale version
    printf '\n'
    run tailscale status --self=true --peers=false
    printf '\n'
    tailscale status --json 2>/dev/null | python3 -c '
import json, sys
try:
    s = json.load(sys.stdin)
except Exception as e:
    print("無法解析 tailscale status --json：", e); sys.exit()
me = s.get("Self", {})
print("BackendState :", s.get("BackendState"))
print("DNSName      :", me.get("DNSName"))
print("TailscaleIPs :", ", ".join(me.get("TailscaleIPs") or []))
print("MagicDNS     :", s.get("CurrentTailnet", {}).get("MagicDNSEnabled"))
certs = s.get("CertDomains") or []
print("CertDomains  :", ", ".join(certs) if certs else "(空) -> 需在 Tailscale 管理後台啟用 HTTPS Certificates")
' 2>&1
    printf '\n'
    # 不需要 root 也能看；若出現權限錯誤代表目前使用者不是 tailscale operator
    run tailscale serve status
else
    echo "tailscale 未安裝"
fi

# ------------------------------------------------------------
section "8. 服務與連接埠"
run systemctl is-system-running
printf '\n-- 可能與 power_bot 相關的 systemd 服務 --\n'
systemctl list-units --type=service --all --no-pager 2>/dev/null | grep -iE 'bot|power|discord' || echo "(無)"
printf '\n-- 執行中的 bot.py 程序 --\n'
pgrep -af 'bot\.py' || echo "(無)"
printf '\n-- 目前監聽的 TCP 埠 --\n'
ss -tln 2>/dev/null | awk 'NR==1 || /LISTEN/'
have docker && echo "docker: installed" || echo "docker: not installed"

# ------------------------------------------------------------
section "9. 桌機（WOL / SSH 目標）"
printf 'PC_MAC = %s\n' "$PC_MAC"
mac_lc="$(echo "$PC_MAC" | tr 'A-Z' 'a-z')"
printf '\n-- ARP 表中對應此 MAC 的 IP（桌機需開機中才會出現）--\n'
ip neigh show 2>/dev/null | grep -i "$mac_lc" || echo "(未找到：桌機可能未開機，或 Pi 近期沒和它通訊)"
printf '\n-- 探測候選 IP --\n'
for ip in $PC_IPS; do
    printf '%-16s port 22: %-20s port 3389: %s\n' "$ip" "$(probe "$ip" 22)" "$(probe "$ip" 3389)"
done
printf '\n-- 已知的桌機 SSH 主機金鑰（known_hosts）--\n'
for ip in $PC_IPS; do
    if ssh-keygen -F "$ip" >/dev/null 2>&1; then
        echo "$ip: 已在 known_hosts"
    else
        echo "$ip: 不在 known_hosts"
    fi
done

printf '\n檢查完成。\n'
