"use strict";

// Shorter than the agent heartbeat interval (15s). With equal periods the page
// always sampled the same point of the heartbeat cycle, so "N 秒前" swung between
// a fixed offset and offset + 15 instead of 0 and 15.
const POLL_MS = 5000;
const STATUS_LABEL = { ok: "正常", timeout: "回報逾時", unknown: "尚未回報" };

const tbody = document.getElementById("devices");
const notice = document.getElementById("notice");
const updated = document.getElementById("updated");

// Device list plus the local time it was fetched, so "N 秒前" keeps counting
// between polls without asking the server again.
let snapshot = { devices: [], fetchedAt: 0 };

function formatAge(seconds) {
  if (seconds === null) return "—";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小時前`;
  return `${Math.floor(s / 86400)} 天前`;
}

function formatRam(used, total) {
  if (used === null || total === null) return "—";
  const gb = (n) => (n / 1024 ** 3).toFixed(1);
  return `${gb(used)} / ${gb(total)} GB (${Math.round((used / total) * 100)}%)`;
}

function cell(text, className) {
  const td = document.createElement("td");
  td.textContent = text;
  if (className) td.className = className;
  return td;
}

function render() {
  const elapsed = (Date.now() - snapshot.fetchedAt) / 1000;
  tbody.replaceChildren();

  if (snapshot.devices.length === 0) {
    const tr = document.createElement("tr");
    const td = cell("尚未註冊任何設備。請用 devicehub-admin add-device 新增。", "muted");
    td.colSpan = 7;
    tr.append(td);
    tbody.append(tr);
    return;
  }

  for (const d of snapshot.devices) {
    const tr = document.createElement("tr");

    const name = cell(d.name);
    if (d.hostname && d.hostname !== d.name) name.title = d.hostname;

    const status = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = `status ${d.agent_status}`;
    badge.textContent = STATUS_LABEL[d.agent_status] ?? d.agent_status;
    status.append(badge);

    const age = d.seconds_since_seen === null ? null : d.seconds_since_seen + elapsed;

    const version = cell(d.agent_version ?? "—");
    if (d.agent_needs_update) {
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = "需要更新";
      version.append(tag);
    }

    tr.append(
      name,
      cell(d.device_type, "muted"),
      status,
      cell(d.cpu_percent === null ? "—" : `${d.cpu_percent.toFixed(0)}%`, "num"),
      cell(formatRam(d.ram_used_bytes, d.ram_total_bytes), "num"),
      cell(formatAge(age), "num"),
      version,
    );
    tbody.append(tr);
  }
}

async function poll() {
  try {
    const response = await fetch("/api/devices", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    snapshot = { devices: data.devices, fetchedAt: Date.now() };
    notice.hidden = true;
    updated.textContent = `上次更新 ${new Date().toLocaleTimeString()}`;
  } catch (error) {
    // Keep showing the last known data; ages keep counting so staleness is visible.
    notice.textContent = `無法連線到 DeviceHub 伺服器（${error.message}），顯示的是最後取得的資料。`;
    notice.hidden = false;
  }
  render();
}

poll();
setInterval(poll, POLL_MS);
setInterval(render, 1000);
