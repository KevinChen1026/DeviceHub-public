import {
  AGENT_LABEL,
  NETWORK_LABEL,
  TYPE_LABEL,
  ageLabel,
  el,
  formatGb,
  ramPercent,
  startPolling,
  statusPill,
  statusReason,
  syncChildren,
} from "./core.js";

const tbody = document.getElementById("devices");
const table = document.getElementById("device-table");
const empty = document.getElementById("empty");

function row(device) {
  const link = el("a", { href: `/devices/${device.id}` }, device.name);
  if (device.hostname && device.hostname !== device.name) link.title = device.hostname;
  const name = el("td", {}, link);

  // Numbers from a device that stopped reporting are stale; show "—" like the
  // overview and detail pages do.
  const live = device.agent_status === "ok";
  const ram = live ? ramPercent(device) : null;
  const ramText =
    ram === null
      ? "—"
      : `${formatGb(device.ram_used_bytes)} / ${formatGb(device.ram_total_bytes)} GB (${Math.round(ram)}%)`;

  const version = el("td", { className: "num" }, device.agent_version ?? "—");
  if (device.agent_needs_update) version.append(el("span", { className: "tag" }, "需要更新"));

  const status = el("td", {}, statusPill(device.status));
  const reason = statusReason(device);
  if (reason) status.title = reason;

  return el(
    "tr",
    {},
    name,
    el("td", { className: "muted" }, TYPE_LABEL[device.device_type] ?? device.device_type),
    status,
    el("td", { className: "muted" }, device.network_status ? NETWORK_LABEL[device.network_status] : "未設定"),
    el("td", { className: "muted" }, device.expects_agent ? AGENT_LABEL[device.agent_status] : "不使用"),
    el("td", { className: "num" }, !live || device.cpu_percent === null ? "—" : `${device.cpu_percent.toFixed(0)}%`),
    el("td", { className: "num" }, ramText),
    el("td", {}, ageLabel(device.seconds_since_seen)),
    version,
  );
}

startPolling((devices) => {
  empty.hidden = devices.length > 0;
  table.hidden = devices.length === 0;
  syncChildren(tbody, ...devices.map(row));
});
