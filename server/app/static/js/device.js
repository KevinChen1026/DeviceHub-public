// Device detail page (plan 12.3): where the status comes from, current
// readings, history chart, status changes, disks and connection details.

import { legend, lineChart, statusSpans } from "./chart.js";
import {
  PowerRequestError,
  abortLabel,
  historyChange,
  powerBusy,
  powerFailureNote,
  powerOutcomeUnknown,
  shutdownText,
  shutdownUnsure,
  taskActive,
  waitedSeconds,
} from "./pure.js";
import {
  AGENT_LABEL,
  FETCH_TIMEOUT_MS,
  REASON_TEXT,
  STATUS_LABEL,
  TYPE_LABEL,
  ageLabel,
  clock,
  dayClock,
  el,
  formatBytes,
  formatGb,
  formatRate,
  formatTemp,
  ramPercent,
  recall,
  remember,
  secondsSince,
  serverNow,
  noteServerTime,
  setText,
  startPolling,
  statusPill,
  statusReason,
  syncChildren,
  timeoutSignal,
} from "./core.js";

// History, chart and disks change slowly; the live part polls every 5 s.
const SLOW_MS = 60_000;

const root = document.getElementById("detail");
const deviceId = root.dataset.deviceId;
const api = `/api/devices/${deviceId}`;

const RANGE_TITLE = { "1h": "近 1 小時", "24h": "近 24 小時", "7d": "近 7 天", "30d": "近 30 天" };
// Long ranges average many readings per point, so they also show the spread.
const BANDED = new Set(["7d", "30d"]);

const SINCE_LABEL = { online: "上線於", partial: "異常自", offline: "離線於" };

const NETWORK_VALUE = { ok: "成功", fail: "失敗", unknown: "檢查中" };

let range = recall("detail.range", Object.keys(RANGE_TITLE)) ?? "24h";
let device = null;

// ---------- formatting ----------

/** Bytes as "684 GB" or "1.8 TB" (binary units, like Windows Explorer). */
function formatSize(bytes) {
  const gb = bytes / 1024 ** 3;
  if (gb >= 1000) return `${(gb / 1024).toFixed(1)} TB`;
  return `${gb >= 100 ? Math.round(gb) : gb.toFixed(1)} GB`;
}

function percentText(value) {
  return value === null || value === undefined ? "—" : `${Math.round(value)}%`;
}

// ---------- status breakdown ----------

/** One cell: what was checked, its verdict, and the evidence under it. */
function cell(title, verdict, tone, ...details) {
  return el(
    "div",
    { className: "status-cell" },
    el("div", { className: "status-cell-title" }, title),
    el("div", { className: `status-cell-value ${tone}` }, verdict),
    ...details.filter(Boolean).map((detail) => el("div", { className: "status-cell-detail" }, ...[detail].flat())),
  );
}

function networkCell(d) {
  if (d.is_server) return cell("網路可達性", "不需要", "", "伺服器本機，不對自己探測");
  if (!d.probe_target) {
    return cell("網路可達性", "未設定", "", "沒有探測目標，只依 Agent 心跳判斷");
  }
  const tone = d.network_status === "ok" ? "ok" : d.network_status === "fail" ? "bad" : "";
  const probed = d.last_probe_at
    ? ["TCP ", el("span", { className: "num" }, d.probe_target), " · ", ageLabel(secondsSince(d.last_probe_at))]
    : ["TCP ", el("span", { className: "num" }, d.probe_target), " · 尚未探測"];
  const failures =
    d.consecutive_failures > 0
      ? ["連續失敗 ", el("span", { className: "num" }, `${d.consecutive_failures} / ${d.offline_after_failures}`)]
      : null;
  return cell("網路可達性", NETWORK_VALUE[d.network_status] ?? "—", tone, probed, failures);
}

function agentCell(d) {
  if (!d.expects_agent) return cell("Agent 心跳", "不使用", "", "這類設備不安裝 Agent");
  const tone = d.agent_status === "ok" ? "ok" : d.agent_status === "timeout" ? "bad" : "";
  if (d.is_server) {
    // No agent: the DeviceHub server process collects about its own machine.
    const collected = d.seconds_since_seen === null ? "尚未採集" : ["最後 ", ageLabel(d.seconds_since_seen)];
    const by = d.agent_version
      ? ["由 DeviceHub 伺服器採集 ", el("span", { className: "num" }, `v${d.agent_version}`)]
      : "由 DeviceHub 伺服器採集，不需要 Agent";
    return cell("本機採集", AGENT_LABEL[d.agent_status], tone, collected, by);
  }
  const seen =
    d.seconds_since_seen === null
      ? "尚未收到任何心跳"
      : ["最後 ", ageLabel(d.seconds_since_seen)];
  let version = null;
  if (d.agent_version) {
    version = [
      el("span", { className: "num" }, `v${d.agent_version}`),
      " / 協定 ",
      el("span", { className: "num" }, String(d.protocol_version ?? "—")),
    ];
    if (d.agent_needs_update) version.push(el("span", { className: "tag" }, "需要更新"));
  }
  return cell("Agent 心跳", AGENT_LABEL[d.agent_status], tone, seen, version);
}

function powerCell(d) {
  // Waking, sleeping and shutting down all work from here (plan 14.3).
  const viaSsh = d.power_control === "ssh";
  const how = viaSsh
    ? d.sleep_problem
      ? `睡眠與關機：${d.sleep_problem}`
      : "睡眠與關機：SSH 控制通道已設定"
    : "睡眠與關機：未設定";
  if (d.wol_enabled) return cell("電源通道", "可喚醒", "", "Wake-on-LAN 已啟用", how);
  if (viaSsh && !d.sleep_problem) return cell("電源通道", "可睡眠、關機", "", how);
  return cell("電源通道", "尚未接上", "", how);
}

function overallCell(d) {
  const tone = { online: "ok", partial: "warn", offline: "", unknown: "" }[d.status] ?? "";
  const why = statusReason(d) ?? "所有檢查正常";
  let when = null;
  if (d.status === "online" && d.status_since) when = `自 ${dayClock(d.status_since)}`;
  else if (d.status !== "online" && d.last_success_at)
    when = ["最後正常 ", el("span", { className: "num" }, dayClock(d.last_success_at))];
  return cell("綜合判斷", STATUS_LABEL[d.status] ?? d.status, tone, why, when);
}

// ---------- current readings ----------

function stat(label, value, sub) {
  return el(
    "div",
    { className: "stat" },
    el("div", { className: "stat-label" }, label),
    el("div", { className: Array.isArray(value) ? "stat-value num is-pair" : "stat-value num" }, ...[value].flat()),
    sub ? el("div", { className: "stat-sub" }, ...[sub].flat()) : null,
  );
}

function renderStats(d) {
  const stats = document.getElementById("stats");
  if (!d.expects_agent) {
    stats.hidden = true;
    return;
  }
  stats.hidden = false;
  // Readings from an agent that stopped reporting are stale: not shown as current.
  const live = d.agent_status === "ok";
  const ram = live ? ramPercent(d) : null;
  const stale = live ? null : d.is_server ? "採集中斷，沒有目前數值" : "Agent 沒有回報，沒有目前數值";
  // Shown only for a device that measures them (the server itself).
  const sensors = [];
  if (offered.has("cpu_temp")) sensors.push(stat("CPU 溫度", formatTemp(live ? d.cpu_temp_c : null), stale));
  if (offered.has("disk_write")) {
    sensors.push(stat("磁碟寫入", formatRate(live ? d.disk_write_bps : null), stale ?? "系統碟"));
  }
  syncChildren(
    stats,
    stat("CPU", percentText(live ? d.cpu_percent : null), stale),
    stat(
      "記憶體",
      percentText(ram),
      ram === null ? stale : el("span", { className: "num" }, `${formatGb(d.ram_used_bytes)} / ${formatGb(d.ram_total_bytes)} GB`),
    ),
    stat(
      "網路",
      live
        ? [
            el("span", {}, el("span", { className: "faint" }, "↓"), formatRate(d.net_rx_bps)),
            el("span", {}, el("span", { className: "faint" }, "↑"), formatRate(d.net_tx_bps)),
          ]
        : "—",
      stale,
    ),
    ...sensors,
  );
}

// ---------- side cards ----------

function renderRdp(d) {
  const address = document.getElementById("rdp-address");
  const copy = document.getElementById("rdp-copy");
  const note = document.getElementById("rdp-note");
  setText(address, d.rdp_address ?? "未設定");
  address.classList.toggle("faint", !d.rdp_address);
  copy.hidden = !d.rdp_address;
  if (!d.rdp_address) {
    setText(note, "這台設備沒有設定 RDP 埠。");
  } else {
    const check = d.probe_target ? `可達性以 TCP ${d.probe_target.split(":").pop()} 判斷` : "這裡不檢查 RDP 是否可連";
    syncChildren(note, "以 ", el("span", { className: "num" }, "mstsc"), ` 連線。RDP 埠只用於顯示，${check}。`);
  }
}

function renderInfo(d) {
  const rows = [
    ["主機名稱", d.hostname],
    ["類型", TYPE_LABEL[d.device_type] ?? d.device_type],
    ["網路位置", { home: "家中（與 Pi 同區網）", remote: "外地（經 Tailscale）" }[d.network_location] ?? null],
    ["作業系統", [d.os_name, d.os_version].filter(Boolean).join(" ") || null],
    ["區網 IP", d.lan_ip],
    ["Tailscale", d.tailscale_address],
    ["MAC（WOL）", d.mac_address],
    ["可達性檢查", d.probe_target ? `TCP ${d.probe_target}` : null],
  ];
  syncChildren(
    document.getElementById("info"),
    ...rows.flatMap(([label, value]) => [
      el("dt", {}, label),
      el("dd", { className: value ? "num" : "faint" }, value ?? "未設定"),
    ]),
  );
}

function renderDisks(body) {
  const box = document.getElementById("disks");
  if (!body.disks) {
    const none = device?.is_server ? "尚未採集磁碟。" : device?.expects_agent ? "Agent 尚未回報磁碟。" : "沒有磁碟資料。";
    syncChildren(box, el("p", { className: "section-note" }, none));
    return;
  }
  const items = body.disks.map((disk) => {
    const percent = (disk.used_bytes / disk.total_bytes) * 100;
    const fill = el("div", { className: "meter-fill" });
    fill.style.width = `${Math.min(100, percent)}%`;
    return el(
      "div",
      { className: "disk" },
      el(
        "div",
        { className: "disk-head" },
        el("span", { className: "num" }, disk.mount),
        el("span", { className: "num muted" }, `${formatSize(disk.used_bytes)} / ${formatSize(disk.total_bytes)} · ${Math.round(percent)}%`),
      ),
      el("div", { className: "meter-track" }, fill),
    );
  });
  if (body.collected_at) {
    items.push(el("p", { className: "section-note" }, "回報於 ", el("span", { className: "num" }, dayClock(body.collected_at))));
  }
  syncChildren(box, ...items);
}

// ---------- history and chart ----------

function changeLabel(change) {
  const { reasonOnly, fromLabel, toLabel } = historyChange(change);
  const now = (text) => el("span", { className: `status-text ${change.to_status}` }, text);
  // Same status before and after: only the reason changed, so say that instead of "離線 → 離線".
  if (reasonOnly) return el("span", {}, now(toLabel), "（原因改變）");
  return el("span", {}, fromLabel, " → ", now(toLabel));
}

function reasonText(reason) {
  // The server cannot report on itself while it is stopped or restarting.
  if (device?.is_server && reason === "no_heartbeat") return "伺服器沒有採集（停止或重新啟動）";
  return REASON_TEXT[reason] ?? "";
}

function renderHistory(changes) {
  const recent = changes.slice(0, 10);
  document.getElementById("history-empty").hidden = recent.length > 0;
  syncChildren(
    document.getElementById("history"),
    ...recent.map((change) =>
      el(
        "tr",
        {},
        el("td", { className: "num muted" }, dayClock(change.changed_at)),
        el("td", {}, changeLabel(change)),
        el("td", { className: "muted" }, change.to_status === "online" ? "恢復正常" : reasonText(change.reason)),
      ),
    ),
  );
}

function renderChart(cpu, ram, changes) {
  const start = cpu.start;
  const end = cpu.end;
  const shaded = statusSpans(changes, start, end, ["offline"]);
  const span = new Date(end) - new Date(start);

  document.getElementById("chart-title").textContent = RANGE_TITLE[range];
  document.getElementById("legend").replaceChildren(
    legend([
      { label: "CPU", color: "var(--chart-cpu)" },
      { label: "RAM", color: "var(--chart-ram)" },
      { label: "離線", shaded: true },
    ]),
  );

  const hasData = cpu.points.some((p) => p.avg !== null) || ram.points.some((p) => p.avg !== null);
  const slot = document.getElementById("chart");
  slot.replaceChildren(
    lineChart({
      start,
      end,
      bucketS: cpu.bucket_s,
      yMax: 100,
      format: (v) => `${Math.round(v)}%`,
      shaded,
      label: `${RANGE_TITLE[range]} CPU 與 RAM 使用率`,
      series: [
        { label: "CPU", color: "var(--chart-cpu)", points: cpu.points, band: BANDED.has(range) },
        { label: "RAM", color: "var(--chart-ram)", points: ram.points },
      ],
    }),
  );

  const note = document.getElementById("chart-note");
  if (!hasData) {
    note.textContent = "這段時間沒有收到指標。";
    return;
  }
  const parts = ["沒有資料的時段留白，不畫成 0。"];
  if (shaded.length) {
    const at = (t) => {
      const iso = new Date(t).toISOString();
      return span <= 86400e3 ? clock(iso) : dayClock(iso);
    };
    const listed = shaded.slice(-3).map((s) => `${at(s.from)}–${at(s.to)}`);
    parts.push(`離線：${listed.join("、")}${shaded.length > 3 ? " 等" : ""}。`);
  }
  note.textContent = parts.join("");
}

/** Download and upload rate on the same time axis as the CPU chart. */
function renderNetChart(rx, tx, changes) {
  document.getElementById("net-title").textContent = `網路 · ${RANGE_TITLE[range]}`;
  document.getElementById("net-legend").replaceChildren(
    legend([
      { label: "↓ 下載", color: "var(--chart-net-rx)" },
      { label: "↑ 上傳", color: "var(--chart-net-tx)" },
      { label: "離線", shaded: true },
    ]),
  );
  document.getElementById("net-chart").replaceChildren(
    lineChart({
      start: rx.start,
      end: rx.end,
      bucketS: rx.bucket_s,
      height: 140,
      format: formatRate,
      emptyMax: 1000,
      shaded: statusSpans(changes, rx.start, rx.end, ["offline"]),
      label: `${RANGE_TITLE[range]}網路下載與上傳速率`,
      series: [
        { label: "↓ 下載", color: "var(--chart-net-rx)", points: rx.points },
        { label: "↑ 上傳", color: "var(--chart-net-tx)", points: tx.points },
      ],
    }),
  );
}

async function getJson(url) {
  // A request that never answers (a phone that changed networks) must end.
  const response = await fetch(url, { headers: { Accept: "application/json" }, signal: timeoutSignal(FETCH_TIMEOUT_MS) });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

// ---------- temperature and disk writes ----------

// Charts only some devices have data for (so far the server itself). A chart
// is offered once the device has reported that reading.
const SENSORS = {
  cpu_temp: {
    label: "溫度",
    title: "CPU 溫度",
    color: "var(--chart-temp)",
    format: formatTemp,
    emptyMax: 100,
    has: (d) => d.cpu_temp_c !== null,
  },
  disk_write: {
    label: "磁碟寫入",
    title: "系統碟寫入",
    color: "var(--chart-disk-write)",
    format: formatRate,
    emptyMax: 1000,
    has: (d) => d.disk_write_bps !== null,
  },
};

const sensorButtons = document.getElementById("sensor-metrics");
const offered = new Set();
let sensor = recall("detail.sensor", Object.keys(SENSORS));

/** Offer the charts this device has readings for. Returns true when that changed. */
function offerSensors(d) {
  let changed = false;
  for (const [key, spec] of Object.entries(SENSORS)) {
    // Kept once seen: a single reading without the value does not drop the chart.
    if (!offered.has(key) && spec.has(d)) {
      offered.add(key);
      changed = true;
    }
  }
  document.getElementById("sensor-card").hidden = offered.size === 0;
  if (changed) {
    if (!offered.has(sensor)) sensor = [...offered][0];
    sensorButtons.replaceChildren(
      ...Object.keys(SENSORS)
        .filter((key) => offered.has(key))
        .map((key) => {
          const button = el("button", { type: "button" }, SENSORS[key].label);
          button.dataset.metric = key;
          return button;
        }),
    );
    markSensor();
  }
  return changed;
}

function markSensor() {
  for (const button of sensorButtons.children) {
    button.setAttribute("aria-pressed", String(button.dataset.metric === sensor));
  }
}

/** Bytes the rate adds up to over the buckets that have data. */
function totalWritten(series) {
  const end = new Date(series.end).getTime();
  let bytes = 0;
  series.points.forEach((point, i) => {
    if (point.avg === null) return;
    const from = new Date(point.t).getTime();
    const to = i + 1 < series.points.length ? new Date(series.points[i + 1].t).getTime() : end;
    bytes += (point.avg * Math.max(0, to - from)) / 1000;
  });
  return bytes;
}

let sensorToken = 0;

async function loadSensor() {
  if (!offered.has(sensor)) return;
  const token = ++sensorToken;
  const key = sensor;
  const spec = SENSORS[key];
  try {
    // The shading needs every change in the chart's range, so ask from its start.
    const series = await getJson(`${api}/metrics?metric=${key}&range=${range}`);
    const history = await getJson(`${api}/status-history?since=${encodeURIComponent(series.start)}`);
    if (token !== sensorToken) return;
    document.getElementById("sensor-title").textContent = `${spec.title} · ${RANGE_TITLE[range]}`;
    document.getElementById("sensor-legend").replaceChildren(
      legend([
        { label: spec.title, color: spec.color },
        { label: "離線", shaded: true },
      ]),
    );
    document.getElementById("sensor-chart").replaceChildren(
      lineChart({
        start: series.start,
        end: series.end,
        bucketS: series.bucket_s,
        height: 140,
        format: spec.format,
        emptyMax: spec.emptyMax,
        shaded: statusSpans(history.changes, series.start, series.end, ["offline"]),
        label: `${RANGE_TITLE[range]}${spec.title}`,
        series: [{ label: spec.title, color: spec.color, points: series.points, band: BANDED.has(range) }],
      }),
    );
    const note = document.getElementById("sensor-note");
    if (!series.points.some((p) => p.avg !== null)) {
      note.textContent = "這段時間沒有資料。";
    } else if (key === "disk_write") {
      // The number plan 4.4 asks for: how much is really written to the microSD.
      note.replaceChildren(
        `${RANGE_TITLE[range]}有資料的時段共寫入約 `,
        el("span", { className: "num" }, formatBytes(totalWritten(series))),
        "（整顆系統碟，含作業系統與資料庫）。",
      );
    } else {
      note.textContent = "";
    }
  } catch {
    // The live poll shows the connection banner; keep what is on screen.
  }
}

sensorButtons.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  sensor = button.dataset.metric;
  remember("detail.sensor", sensor);
  markSensor();
  loadSensor();
});

let slowToken = 0;

/** Chart, status history and disks. Older responses lose to newer ones. */
async function loadSlow() {
  loadSensor();
  const token = ++slowToken;
  try {
    const [cpu, ram, rx, tx, history, disks] = await Promise.all([
      getJson(`${api}/metrics?metric=cpu&range=${range}`),
      getJson(`${api}/metrics?metric=ram&range=${range}`),
      getJson(`${api}/metrics?metric=net_rx&range=${range}`),
      getJson(`${api}/metrics?metric=net_tx&range=${range}`),
      getJson(`${api}/status-history?limit=500`),
      getJson(`${api}/disks`),
    ]);
    if (token !== slowToken) return;
    // The table shows the newest changes; the charts need every change in their range.
    const spans = await getJson(`${api}/status-history?since=${encodeURIComponent(cpu.start)}`);
    if (token !== slowToken) return;
    renderChart(cpu, ram, spans.changes);
    renderNetChart(rx, tx, spans.changes);
    renderHistory(history.changes);
    renderDisks(disks);
  } catch {
    // The live poll shows the connection banner; keep what is on screen.
  }
}

// ---------- remote power: wake, sleep, shutdown ----------
// One state for the three actions. They exclude one another (the server runs
// one power task per device), so every button follows the same busy rule
// (powerBusy in pure.js) and every change redraws all of them (renderPower).

// While a task runs it is polled this often; otherwise with the slow load.
const WAKE_POLL_MS = 2000;
// A power request may wait for an SSH round trip on the server (its timeout is 20 s).
const POWER_POST_MS = 30_000;
const WRITE_HEADERS = { "X-DeviceHub-Request": "1" };

const wakeButton = document.getElementById("wake");
const wakeStatus = document.getElementById("wake-status");

let wakeTask = null;
let wakeError = null;
let wakeErrorTimer = null;
let wakeTimer = null;
// True from the click until the POST has answered; polling must not re-enable the button meanwhile.
let wakeSending = false;
// How long a failed wake's message stays up.
const WAKE_ERROR_MS = 10_000;
// Numbers the task lists: an answer to an older request must not overwrite a newer one.
let loadSeq = 0;

function setWakeError(message) {
  clearTimeout(wakeErrorTimer);
  wakeError = message;
  if (message) {
    wakeErrorTimer = setTimeout(() => {
      wakeError = null;
      renderPower();
    }, WAKE_ERROR_MS);
  }
}

function wakeActive() {
  return taskActive(wakeTask);
}

/** A task of any of the three actions has not ended. */
function powerActive() {
  return wakeActive() || sleepActive() || shutdownActive();
}

/** No button offers another action while one runs or is being sent. */
function powerIsBusy() {
  return powerBusy([wakeTask, sleepTask, shutdownTask], wakeSending, sleepSending, shutdownSending, abortSending, forceSending);
}

function renderPower() {
  renderWake();
  renderSleep();
  renderShutdown();
}

/** Whole seconds since `iso` by the server's clock; 0 for a task that has not started. */
function secondsRunning(iso) {
  return iso ? Math.max(0, Math.round((serverNow() - new Date(iso)) / 1000)) : 0;
}

function renderWake() {
  document.getElementById("power-card").hidden = !(device?.wol_enabled || device?.power_control === "ssh");
  wakeButton.hidden = !device?.wol_enabled;
  wakeStatus.hidden = !device?.wol_enabled;
  const active = wakeActive();
  wakeButton.disabled = powerIsBusy();
  wakeButton.textContent = active || wakeSending ? "喚醒中…" : "喚醒";

  if (wakeError) {
    setText(wakeStatus, wakeError);
  } else if (!wakeTask) {
    setText(wakeStatus, "送出 Wake-on-LAN 封包，並等到設備真的上線才算成功。");
  } else if (active) {
    // The server's clock, so a wrong phone clock does not skew the countdown.
    const waited = secondsRunning(wakeTask.started_at);
    const limit =
      wakeTask.started_at && wakeTask.deadline_at
        ? Math.round((new Date(wakeTask.deadline_at) - new Date(wakeTask.started_at)) / 1000)
        : null;
    syncChildren(
      wakeStatus,
      "封包已送出，等待設備上線… ",
      el("span", { className: "num" }, limit === null ? `${waited} 秒` : `${Math.min(waited, limit)} / ${limit} 秒`),
    );
  } else {
    const took = waitedSeconds(wakeTask);
    const parts = [el("span", { className: "num" }, dayClock(wakeTask.completed_at ?? wakeTask.requested_at)), ` · ${wakeTask.result_message ?? ""}`];
    if (took !== null) parts.push("，花了 ", el("span", { className: "num" }, `${took} 秒`));
    syncChildren(wakeStatus, ...parts);
  }
}

function scheduleWake() {
  clearTimeout(wakeTimer);
  if (powerActive()) wakeTimer = setTimeout(loadWake, WAKE_POLL_MS);
}

/** The latest wake, sleep and shutdown of this device. True when the server answered. */
async function loadWake() {
  const seq = ++loadSeq;
  const wasActive = powerActive();
  let answered = false;
  try {
    const body = await getJson(`/api/tasks?device_id=${deviceId}&limit=20`);
    answered = true;
    // A newer request, or an answer to a click, has been made since this one was sent.
    if (seq !== loadSeq) return true;
    noteServerTime(body.server_time);
    wakeTask = body.tasks.find((task) => task.action === "wol") ?? null;
    sleepTask = body.tasks.find((task) => task.action === "sleep") ?? null;
    shutdownTask = body.tasks.find((task) => task.action === "shutdown") ?? null;
    // Someone else's wake is under way: an old failure message no longer applies.
    if (wakeActive()) setWakeError(null);
    if (sleepActive()) setSleepError(null);
  } catch {
    // Keep what is shown; the live poll reports a lost connection.
  }
  renderPower();
  scheduleWake();
  // The device just came up, went to sleep or off (or did not): the status record has news.
  if (wasActive && !powerActive()) loadSlow();
  return answered;
}

/**
 * A power request failed. Say why, or that it is not known whether the server
 * did it (a lost answer), and ask the server what became of it right away:
 * a shutdown that is counting down must show its cancel button now, not at the
 * next minute's refresh. `latest` reads the action's newest task and `beforeId`
 * is the id it had before the click; both only for a request that creates a task.
 */
async function failedPower(label, error, setNote, latest = null, beforeId = null) {
  setNote(powerFailureNote(label, error));
  renderPower();
  const answered = await loadWake();
  if (!answered || !powerOutcomeUnknown(error)) return;
  // The page now shows what the server has, which replaces "not known".
  const task = latest?.();
  const started = Boolean(task) && (beforeId === null || task.id > beforeId);
  setNote(latest && !started ? `${label}沒有送出，可以再試一次` : null);
  renderPower();
}

wakeButton.addEventListener("click", async () => {
  if (powerIsBusy()) return;
  const before = wakeTask?.id ?? null;
  wakeSending = true;
  setWakeError(null);
  renderPower();
  let failure = null;
  try {
    const body = await postPower("/wake");
    loadSeq += 1; // newer than any task list still on its way
    wakeTask = body;
  } catch (error) {
    failure = error;
  } finally {
    wakeSending = false;
  }
  renderPower();
  scheduleWake();
  if (failure) await failedPower("喚醒", failure, setWakeError, () => wakeTask, before);
});

// ---------- sleep and control-channel check (SSH power control, plan 6.2) ----------

const sleepButton = document.getElementById("sleep");
const sleepStatus = document.getElementById("sleep-status");
const checkButton = document.getElementById("power-check");
const checkStatus = document.getElementById("check-status");

let sleepTask = null;
let sleepError = null;
let sleepErrorTimer = null;
let sleepSending = false;
// The last control-channel check: null before one, then {ok, message, at}.
let checkResult = null;
let checking = false;

function setSleepError(message) {
  clearTimeout(sleepErrorTimer);
  sleepError = message;
  if (message) {
    sleepErrorTimer = setTimeout(() => {
      sleepError = null;
      renderPower();
    }, WAKE_ERROR_MS);
  }
}

function sleepActive() {
  return taskActive(sleepTask);
}

function renderSleep() {
  const viaSsh = device?.power_control === "ssh";
  sleepButton.hidden = !viaSsh;
  checkButton.hidden = !viaSsh;
  sleepStatus.hidden = !viaSsh;
  checkStatus.hidden = !viaSsh || checkResult === null;
  if (!viaSsh) return;

  const active = sleepActive();
  const problem = device.sleep_problem;
  sleepButton.disabled = powerIsBusy() || Boolean(problem);
  sleepButton.title = problem ?? "";
  sleepButton.textContent = active || sleepSending ? "睡眠中…" : "睡眠";
  checkButton.disabled = checking || Boolean(device.power_problem);
  checkButton.title = device.power_problem ?? "";
  checkButton.textContent = checking ? "檢查中…" : "檢查控制通道";

  if (sleepError) {
    setText(sleepStatus, sleepError);
  } else if (problem) {
    setText(sleepStatus, `無法睡眠：${problem}`);
  } else if (!sleepTask) {
    setText(sleepStatus, "經 SSH 送出睡眠指令，並等到設備真的離線才算成功。");
  } else if (active) {
    syncChildren(sleepStatus, "睡眠指令處理中，等待設備離線… ", el("span", { className: "num" }, `${secondsRunning(sleepTask.started_at)} 秒`));
  } else {
    syncChildren(
      sleepStatus,
      el("span", { className: "num" }, dayClock(sleepTask.completed_at ?? sleepTask.requested_at)),
      ` · ${sleepTask.result_message ?? ""}`,
    );
  }

  if (checkResult !== null) {
    syncChildren(checkStatus, el("span", { className: "num" }, dayClock(checkResult.at)), ` · ${checkResult.message}`);
  }
}

sleepButton.addEventListener("click", async () => {
  if (powerIsBusy()) return;
  // Sleeping a machine ends what is running on it, and any remote session.
  if (!window.confirm(`讓「${device.name}」進入睡眠？\n正在使用它的遠端桌面會中斷。`)) return;
  const before = sleepTask?.id ?? null;
  sleepSending = true;
  setSleepError(null);
  renderPower();
  let failure = null;
  try {
    const body = await postPower("/sleep");
    loadSeq += 1;
    sleepTask = body;
  } catch (error) {
    failure = error;
  } finally {
    sleepSending = false;
  }
  renderPower();
  scheduleWake();
  if (failure) await failedPower("睡眠", failure, setSleepError, () => sleepTask, before);
});

checkButton.addEventListener("click", async () => {
  if (checking) return;
  checking = true;
  renderSleep();
  // The server's clock, like every other time on this page.
  const result = (ok, message) => ({ ok, message, at: new Date(serverNow()).toISOString() });
  try {
    const body = await postPower("/power/check");
    checkResult = result(body.ok, body.message);
  } catch (error) {
    checkResult = result(false, `無法檢查：${error.message}`);
  } finally {
    checking = false;
  }
  renderSleep();
});

// ---------- shutdown (SSH power control, plan 6.2) ----------

const shutdownButton = document.getElementById("shutdown");
const abortButton = document.getElementById("shutdown-abort");
const forceButton = document.getElementById("shutdown-force");
const shutdownStatus = document.getElementById("shutdown-status");

let shutdownTask = null;
let shutdownError = null;
let shutdownErrorTimer = null;
let shutdownSending = false;
let abortSending = false;
let forceSending = false;

/** A message that stays for a while (an answer to a click), then goes. */
function setShutdownNote(message) {
  clearTimeout(shutdownErrorTimer);
  shutdownError = message;
  if (message) {
    shutdownErrorTimer = setTimeout(() => {
      shutdownError = null;
      renderPower();
    }, WAKE_ERROR_MS);
  }
}

function shutdownActive() {
  return taskActive(shutdownTask);
}

function renderShutdown() {
  const viaSsh = device?.power_control === "ssh";
  shutdownButton.hidden = !viaSsh;
  shutdownStatus.hidden = !viaSsh;
  const active = shutdownActive();
  const awaiting = shutdownTask?.status === "awaiting_confirmation";
  abortButton.hidden = !viaSsh || !(active || shutdownUnsure(shutdownTask));
  forceButton.hidden = !viaSsh || !awaiting;
  if (!viaSsh) return;

  const problem = device.sleep_problem;
  shutdownButton.disabled = powerIsBusy() || Boolean(problem);
  shutdownButton.title = problem ?? "";
  shutdownButton.textContent = active || shutdownSending ? "關機中…" : "關機";
  // Cancelling and forcing exclude each other: both at once is a race on the server.
  abortButton.disabled = abortSending || forceSending || Boolean(device.power_problem);
  abortButton.textContent = abortLabel(shutdownTask, abortSending);
  forceButton.disabled = forceSending || abortSending;

  const text = shutdownText(shutdownTask, shutdownError);
  if (text !== null) {
    setText(shutdownStatus, text);
  } else if (problem) {
    setText(shutdownStatus, `無法關機：${problem}`);
  } else {
    syncChildren(
      shutdownStatus,
      el("span", { className: "num" }, dayClock(shutdownTask.completed_at ?? shutdownTask.requested_at)),
      ` · ${shutdownTask.result_message ?? ""}`,
    );
  }
}

/** POST to a power route; the parsed body, or a PowerRequestError (with `status` when the server answered). */
async function postPower(path) {
  let response;
  try {
    response = await fetch(`${api}${path}`, {
      method: "POST",
      headers: WRITE_HEADERS,
      signal: timeoutSignal(POWER_POST_MS),
    });
  } catch {
    throw new PowerRequestError("沒有收到回應");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new PowerRequestError(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`, response.status);
  }
  if (body === null) throw new PowerRequestError("回應內容無法讀取");
  return body;
}

shutdownButton.addEventListener("click", async () => {
  if (powerIsBusy()) return;
  // The most serious button here: confirmed first, and what is at stake is said.
  // The desktop's shutdown closes every program when the countdown ends; only
  // cancelling during the countdown saves the unsaved work.
  const ok = window.confirm(
    `關閉「${device.name}」？\n\n設備會先倒數 20 秒，倒數中可以取消。倒數結束後會直接關閉所有程式，未存檔的資料會遺失，請先存檔。`,
  );
  if (!ok) return;
  const before = shutdownTask?.id ?? null;
  shutdownSending = true;
  setShutdownNote(null);
  renderPower();
  let failure = null;
  try {
    const body = await postPower("/shutdown");
    loadSeq += 1;
    shutdownTask = body;
  } catch (error) {
    failure = error;
  } finally {
    shutdownSending = false;
  }
  renderPower();
  scheduleWake();
  if (failure) await failedPower("關機", failure, setShutdownNote, () => shutdownTask, before);
});

abortButton.addEventListener("click", async () => {
  if (abortSending || forceSending) return;
  abortSending = true;
  renderPower();
  let failure = null;
  try {
    const body = await postPower("/shutdown/abort");
    // Not "cancelled" unless it really was: the server words the answer.
    setShutdownNote(body.message);
  } catch (error) {
    failure = error;
  } finally {
    abortSending = false;
  }
  renderPower();
  if (failure) await failedPower("取消", failure, setShutdownNote);
  else loadWake();
});

forceButton.addEventListener("click", async () => {
  if (forceSending || abortSending) return;
  const ok = window.confirm(
    `強制關閉「${device.name}」？\n\n會直接結束設備上所有的程式，沒有存檔的內容會遺失，無法復原。`,
  );
  if (!ok) return;
  forceSending = true;
  renderPower();
  let failure = null;
  try {
    const body = await postPower("/shutdown/force");
    loadSeq += 1;
    shutdownTask = body;
    setShutdownNote(null);
  } catch (error) {
    failure = error;
  } finally {
    forceSending = false;
  }
  renderPower();
  scheduleWake();
  if (failure) await failedPower("強制關機", failure, setShutdownNote);
});

// Counts the wait up between polls.
setInterval(() => {
  if (powerActive() || shutdownUnsure(shutdownTask)) renderPower();
}, 1000);

// ---------- wiring ----------

function render(d) {
  device = d;
  root.hidden = false;

  const os = [d.os_name, d.os_version].filter(Boolean).join(" ");
  const summary = document.getElementById("summary");
  const parts = [statusPill(d.status), el("span", {}, [os, TYPE_LABEL[d.device_type] ?? d.device_type].filter(Boolean).join(" · "))];
  if (d.status_since && SINCE_LABEL[d.status]) {
    parts.push(el("span", {}, `· ${SINCE_LABEL[d.status]} `, el("span", { className: "num" }, dayClock(d.status_since))));
  }
  summary.className = "detail-summary";
  syncChildren(summary, ...parts);

  // Devices without an agent (NAS) have no CPU, RAM or network history.
  document.getElementById("cpu-card").hidden = !d.expects_agent;
  document.getElementById("net-card").hidden = !d.expects_agent;

  // Before the readings: they show what is offered.
  if (offerSensors(d)) loadSensor();

  syncChildren(document.getElementById("status-grid"), networkCell(d), agentCell(d), powerCell(d), overallCell(d));
  renderStats(d);
  renderRdp(d);
  renderInfo(d);
  renderPower();
}

function markRange() {
  for (const button of document.querySelectorAll("#ranges button")) {
    button.setAttribute("aria-pressed", String(button.dataset.range === range));
  }
}

for (const button of document.querySelectorAll("#ranges button")) {
  button.addEventListener("click", () => {
    range = button.dataset.range;
    remember("detail.range", range);
    markRange();
    loadSlow();
  });
}
markRange();

document.getElementById("rdp-copy").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  try {
    await navigator.clipboard.writeText(device.rdp_address);
    button.textContent = "已複製";
  } catch {
    // No clipboard access (plain http): select the text so it can be copied by hand.
    window.getSelection().selectAllChildren(document.getElementById("rdp-address"));
    button.textContent = "請手動複製";
  }
  setTimeout(() => {
    button.textContent = "複製";
  }, 2000);
});

document.getElementById("refresh").addEventListener("click", () => {
  loadSlow();
  loadWake();
});
// A tab that was hidden has missed its timers: ask again the moment it is seen.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") loadWake();
});

startPolling(render, { url: api });
loadSlow();
loadWake();
setInterval(loadSlow, SLOW_MS);
setInterval(() => {
  if (!powerActive()) loadWake();
}, SLOW_MS);
