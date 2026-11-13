import {
  TYPE_LABEL,
  ageLabel,
  el,
  formatGb,
  ramPercent,
  startPolling,
  statusPill,
  statusReason,
} from "./core.js";

const grid = document.getElementById("devices");
const empty = document.getElementById("empty");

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

function subtitle(device) {
  const os = [device.os_name, device.os_version].filter(Boolean).join(" ");
  return os || TYPE_LABEL[device.device_type] || device.device_type;
}

function card(device) {
  // Numbers from a device that stopped reporting are stale, so they are not
  // shown as if they were current.
  const live = device.agent_status === "ok";
  const ram = live ? ramPercent(device) : null;

  const title = el("h2", {}, device.name);
  if (device.hostname && device.hostname !== device.name) title.title = device.hostname;

  const version = el("span", {}, "Agent ", el("span", { className: "num" }, device.agent_version ?? "—"));
  if (device.agent_needs_update) version.append(el("span", { className: "tag" }, "需要更新"));

  let seen;
  if (!device.expects_agent) seen = el("span", {}, "不使用 Agent");
  else if (device.seconds_since_seen === null) seen = el("span", {}, "尚未收到回報");
  else seen = el("span", {}, live ? "回報 " : "最後回報 ", ageLabel(device.seconds_since_seen));

  const reason = statusReason(device);

  const meters = el("div", { className: "meters" }, meter("CPU", live ? device.cpu_percent : null), meter("RAM", ram));
  if (ram !== null) {
    meters.append(
      el(
        "div",
        { className: "meter-note num" },
        `${formatGb(device.ram_used_bytes)} / ${formatGb(device.ram_total_bytes)} GB`,
      ),
    );
  }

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
    meters,
    el("div", { className: "card-foot" }, seen, device.expects_agent ? version : null),
  );
}

startPolling((devices) => {
  empty.hidden = devices.length > 0;
  grid.replaceChildren(...devices.map(card));
});
