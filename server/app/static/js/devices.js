import { TYPE_LABEL, ageLabel, el, formatGb, ramPercent, startPolling, statusPill } from "./core.js";

const tbody = document.getElementById("devices");
const table = document.getElementById("device-table");
const empty = document.getElementById("empty");

function row(device) {
  const name = el("td", {}, device.name);
  if (device.hostname && device.hostname !== device.name) name.title = device.hostname;

  const ram = ramPercent(device);
  const ramText =
    ram === null
      ? "—"
      : `${formatGb(device.ram_used_bytes)} / ${formatGb(device.ram_total_bytes)} GB (${Math.round(ram)}%)`;

  const version = el("td", { className: "num" }, device.agent_version ?? "—");
  if (device.agent_needs_update) version.append(el("span", { className: "tag" }, "需要更新"));

  return el(
    "tr",
    {},
    name,
    el("td", { className: "muted" }, TYPE_LABEL[device.device_type] ?? device.device_type),
    el("td", {}, statusPill(device.agent_status)),
    el("td", { className: "num" }, device.cpu_percent === null ? "—" : `${device.cpu_percent.toFixed(0)}%`),
    el("td", { className: "num" }, ramText),
    el("td", {}, ageLabel(device.seconds_since_seen)),
    version,
  );
}

startPolling((devices) => {
  empty.hidden = devices.length > 0;
  table.hidden = devices.length === 0;
  tbody.replaceChildren(...devices.map(row));
});
