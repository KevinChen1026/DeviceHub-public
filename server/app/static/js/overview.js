// Overview (plan 12.1): one card per device, then a resource trend for the
// device picked below the cards.

import { legend, lineChart, statusSpans } from "./chart.js";
import {
  FETCH_TIMEOUT_MS,
  TYPE_LABEL,
  ageLabel,
  el,
  formatGb,
  formatRate,
  formatTemp,
  ramPercent,
  recall,
  remember,
  startPolling,
  statusPill,
  statusReason,
  syncChildren,
  timeoutSignal,
} from "./core.js";
import { trendButtonsCurrent } from "./pure.js";

// Charts change slowly; the cards themselves poll every 5 s.
const SLOW_MS = 60_000;

const grid = document.getElementById("devices");
const empty = document.getElementById("empty");

const trend = document.getElementById("trend");
const trendDevices = document.getElementById("trend-devices");

const RANGE_TITLE = { "1h": "近 1 小時", "24h": "近 24 小時", "7d": "近 7 天" };

// Latest device list, CPU series per device for the card sparklines, and
// what the trend panel shows.
let devices = [];
const sparks = new Map();
// The last device and range picked here are kept in this browser.
const savedId = Number(recall("trend.device")) || null;
let trendId = null;
let trendToken = 0;
let trendRange = recall("trend.range", Object.keys(RANGE_TITLE)) ?? "1h";

// ---------- cards ----------

/** A thin bar. `percent === null` means "no current reading", drawn as a dashed track. */
function meter(label, percent) {
  const row = el("div", { className: percent === null ? "meter is-empty" : "meter" });
  const track = el("div", { className: "meter-track" });
  if (percent !== null) {
    const fill = el("div", { className: "meter-fill" });
    fill.style.width = `${Math.min(100, Math.max(0, percent))}%`;
    track.append(fill);
  }
  row.append(
    el("span", { className: "meter-label" }, label),
    track,
    el("span", { className: "meter-value num" }, percent === null ? "—" : `${Math.round(percent)}%`),
  );
  return row;
}

/** "C:" for "C:\", "/" stays "/". */
function mountLabel(mount) {
  return mount.length > 1 ? mount.replace(/[\\/]+$/, "") : mount;
}

function subtitle(device) {
  const os = [device.os_name, device.os_version].filter(Boolean).join(" ");
  return os || TYPE_LABEL[device.device_type] || device.device_type;
}

function sparkline(device) {
  const series = sparks.get(device.id);
  if (!series) return null;
  const hasData = series.points.some((p) => p.avg !== null);
  const chart = hasData
    ? lineChart({
        start: series.start,
        end: series.end,
        bucketS: series.bucket_s,
        yMax: 100,
        compact: true,
        height: 36,
        label: `${device.name} 近 1 小時 CPU`,
        series: [{ label: "CPU", color: "var(--chart-cpu)", points: series.points }],
      })
    : el("div", { className: "spark-empty" }, "近 1 小時沒有資料");
  return el("div", { className: "spark" }, el("div", { className: "spark-label" }, "CPU · 近 1 小時"), chart);
}

function card(device) {
  // Numbers from a device that stopped reporting are stale, so they are not
  // shown as if they were current.
  const live = device.agent_status === "ok";
  const ram = live ? ramPercent(device) : null;

  const title = el("h2", {}, el("a", { href: `/devices/${device.id}` }, device.name));
  if (device.hostname && device.hostname !== device.name) title.title = device.hostname;

  // The server collects about itself in-process: there is no agent to name.
  const version = el(
    "span",
    {},
    device.is_server ? "本機採集 " : "Agent ",
    el("span", { className: "num" }, device.agent_version ?? "—"),
  );
  if (device.agent_needs_update) version.append(el("span", { className: "tag" }, "需要更新"));

  let seen;
  if (!device.expects_agent) seen = el("span", {}, "不使用 Agent");
  else if (device.seconds_since_seen === null) seen = el("span", {}, "尚未收到回報");
  else seen = el("span", {}, live ? "回報 " : "最後回報 ", ageLabel(device.seconds_since_seen));

  const reason = statusReason(device);

  const meters = el("div", { className: "meters" });
  if (device.expects_agent) {
    meters.append(meter("CPU", live ? device.cpu_percent : null), meter("RAM", ram));
  }
  const disk = device.system_disk;
  if (disk) {
    // The last disk report: still meaningful while the agent is quiet.
    meters.append(meter(mountLabel(disk.mount), (disk.used_bytes / disk.total_bytes) * 100));
  }
  const notes = [];
  if (ram !== null) notes.push(`RAM ${formatGb(device.ram_used_bytes)} / ${formatGb(device.ram_total_bytes)} GB`);
  if (live && device.net_rx_bps !== null) {
    notes.push(`↓${formatRate(device.net_rx_bps)} ↑${formatRate(device.net_tx_bps)}`);
  }
  if (live && device.cpu_temp_c !== null) notes.push(`CPU ${formatTemp(device.cpu_temp_c)}`);
  if (notes.length) meters.append(el("div", { className: "meter-note num" }, notes.join(" · ")));

  return el(
    "article",
    { className: "card" },
    el(
      "div",
      { className: "card-head" },
      el("div", {}, title, el("div", { className: "card-sub" }, subtitle(device))),
      statusPill(device.status),
    ),
    reason ? el("p", { className: "card-note" }, reason) : null,
    meters.childElementCount ? meters : null,
    device.expects_agent ? sparkline(device) : null,
    el(
      "div",
      { className: "card-foot" },
      seen,
      device.expects_agent ? version : null,
      el("a", { href: `/devices/${device.id}` }, "詳細 →"),
    ),
  );
}

function renderCards() {
  syncChildren(grid, ...devices.map(card));
}

// ---------- resource trend ----------

function charted() {
  return devices.filter((d) => d.expects_agent);
}

/** Keep the selection on a device that exists. Returns true when it changed. */
function renderTrendButtons() {
  const list = charted();
  trend.hidden = list.length === 0;
  const before = trendId;
  if (!list.length) {
    trendId = null;
  } else if (!list.some((d) => d.id === trendId)) {
    const saved = list.find((d) => d.id === savedId);
    trendId = (saved ?? list.find((d) => d.agent_status === "ok") ?? list[0]).id;
  }
  if (trendId !== before) trendToken += 1; // a chart still loading belongs to the old device
  if (!list.length) return trendId !== before;
  const shown = Array.from(trendDevices.children, (b) => ({ id: b.dataset.id, name: b.textContent }));
  if (!trendButtonsCurrent(shown, list)) {
    trendDevices.replaceChildren(
      ...list.map((d) => {
        const button = el("button", { type: "button" }, d.name);
        button.dataset.id = String(d.id);
        return button;
      }),
    );
  }
  for (const button of trendDevices.children) {
    button.setAttribute("aria-pressed", String(button.dataset.id === String(trendId)));
  }
  return trendId !== before;
}

function readout(label, value, sub) {
  return el(
    "div",
    { className: "trend-value" },
    el("span", { className: "stat-label" }, label),
    el("span", { className: "num" }, value),
    sub ? el("span", { className: "num faint" }, sub) : null,
  );
}

function renderTrendNow() {
  const device = devices.find((d) => d.id === trendId);
  const box = document.getElementById("trend-now");
  if (!device) return;
  const live = device.agent_status === "ok";
  const ram = live ? ramPercent(device) : null;
  box.replaceChildren(
    readout("CPU", live && device.cpu_percent !== null ? `${Math.round(device.cpu_percent)}%` : "—"),
    readout(
      "RAM",
      ram === null ? "—" : `${Math.round(ram)}%`,
      ram === null ? null : `${formatGb(device.ram_used_bytes)} / ${formatGb(device.ram_total_bytes)} GB`,
    ),
    readout("網路", live ? `↓${formatRate(device.net_rx_bps)}  ↑${formatRate(device.net_tx_bps)}` : "—"),
    // Only devices that measure it (the server itself).
    live && device.cpu_temp_c !== null ? readout("溫度", formatTemp(device.cpu_temp_c)) : null,
  );
}

async function getJson(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" }, signal: timeoutSignal(FETCH_TIMEOUT_MS) });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function loadTrend() {
  if (trendId === null) return;
  const token = ++trendToken;
  const api = `/api/devices/${trendId}`;
  try {
    const [cpu, ram] = await Promise.all([
      getJson(`${api}/metrics?metric=cpu&range=${trendRange}`),
      getJson(`${api}/metrics?metric=ram&range=${trendRange}`),
    ]);
    // Every change in the chart's range, so long ranges shade correctly.
    const history = await getJson(`${api}/status-history?since=${encodeURIComponent(cpu.start)}`);
    if (token !== trendToken) return;
    const shaded = statusSpans(history.changes, cpu.start, cpu.end, ["offline"]);
    const device = devices.find((d) => d.id === trendId);
    document.getElementById("trend-legend").replaceChildren(
      legend([
        { label: "CPU", color: "var(--chart-cpu)" },
        { label: "RAM", color: "var(--chart-ram)" },
        { label: "離線", shaded: true },
      ]),
    );
    document.getElementById("trend-chart").replaceChildren(
      lineChart({
        start: cpu.start,
        end: cpu.end,
        bucketS: cpu.bucket_s,
        yMax: 100,
        height: 200,
        format: (v) => `${Math.round(v)}%`,
        shaded,
        label: `${device?.name ?? ""} ${RANGE_TITLE[trendRange]} CPU 與 RAM 使用率`,
        series: [
          { label: "CPU", color: "var(--chart-cpu)", points: cpu.points },
          { label: "RAM", color: "var(--chart-ram)", points: ram.points },
        ],
      }),
    );
    const hasData = cpu.points.some((p) => p.avg !== null);
    document.getElementById("trend-note").textContent = hasData
      ? `${RANGE_TITLE[trendRange]}。沒有資料的時段留白，不畫成 0。`
      : `${RANGE_TITLE[trendRange]}沒有收到指標。`;
  } catch {
    // The card poll shows the connection banner; keep the last chart.
  }
}

async function loadSparks() {
  const ids = charted().map((d) => d.id);
  const results = await Promise.allSettled(
    ids.map((id) => getJson(`/api/devices/${id}/metrics?metric=cpu&range=1h`)),
  );
  results.forEach((result, i) => {
    if (result.status === "fulfilled") sparks.set(ids[i], result.value);
  });
  renderCards();
}

function loadSlow() {
  loadSparks();
  loadTrend();
}

// ---------- wiring ----------

trendDevices.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  trendId = Number(button.dataset.id);
  remember("trend.device", trendId);
  renderTrendButtons();
  renderTrendNow();
  loadTrend();
});

function markTrendRange() {
  for (const button of document.querySelectorAll("#trend-ranges button")) {
    button.setAttribute("aria-pressed", String(button.dataset.range === trendRange));
  }
}

for (const button of document.querySelectorAll("#trend-ranges button")) {
  button.addEventListener("click", () => {
    trendRange = button.dataset.range;
    remember("trend.range", trendRange);
    markTrendRange();
    loadTrend();
  });
}
markTrendRange();

document.getElementById("refresh").addEventListener("click", loadSlow);

let started = false;

startPolling((list) => {
  devices = list;
  empty.hidden = list.length > 0;
  renderCards();
  const selectionChanged = renderTrendButtons();
  renderTrendNow();
  // The selected device is gone (or first chosen): the chart must follow it now,
  // not at the next minute tick. The first load is done below.
  if (selectionChanged && started) loadTrend();
  // The first chart load waits for the device list, which says what to chart.
  if (!started) {
    started = true;
    loadSlow();
    setInterval(loadSlow, SLOW_MS);
  }
});
