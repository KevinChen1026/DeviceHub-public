// 設定 page: device list and the add / edit form.
//
// Addresses are stored exactly where the user types them. Which one the
// server probes follows from the network location the user picks, never from
// what an address looks like.

import { TYPE_LABEL, el } from "./core.js";

const API = "/api/settings/devices";
// Change requests carry this header; the server refuses them without it (CSRF).
const WRITE_HEADERS = { "Content-Type": "application/json", "X-DeviceHub-Request": "1" };

const LOCATION_LABEL = { home: "家中", remote: "外地" };

const rows = document.getElementById("device-rows");
const noDevices = document.getElementById("no-devices");
const formCard = document.getElementById("device-form-card");
const form = document.getElementById("device-form");
const formTitle = document.getElementById("form-title");
const formError = document.getElementById("form-error");
const preview = document.getElementById("probe-preview");
const notice = document.getElementById("notice");
const noticeText = document.getElementById("notice-text");
const nextStep = document.getElementById("next-step");
const nextStepText = document.getElementById("next-step-text");

let devices = [];
// null while adding a new device.
let editingId = null;

// ---------- list ----------

function probeText(device) {
  if (!device.probe_port) return el("span", { className: "faint" }, "未設定探測埠");
  if (!device.probe_target) return el("span", { className: "faint" }, "缺少位址");
  return el("span", { className: "num" }, `TCP ${device.probe_target}`);
}

function row(device) {
  const edit = el("button", { type: "button", className: "button" }, "編輯");
  edit.addEventListener("click", () => openForm(device));
  const name = el("a", { href: `/devices/${device.id}` }, device.name);
  return el(
    "tr",
    { className: device.enabled ? "" : "is-disabled" },
    el("td", {}, name),
    el("td", { className: "muted" }, TYPE_LABEL[device.device_type] ?? device.device_type),
    el("td", {}, LOCATION_LABEL[device.network_location] ?? device.network_location),
    el("td", {}, probeText(device)),
    el("td", { className: "muted" }, device.wol_enabled ? "允許" : "—"),
    el("td", { className: device.enabled ? "" : "faint" }, device.enabled ? "是" : "已停用"),
    el("td", { className: "row-actions" }, edit),
  );
}

async function loadDevices() {
  try {
    const response = await fetch(API, { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    devices = (await response.json()).devices;
    notice.hidden = true;
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent = `無法讀取設備清單（${error.message}）。`;
    return;
  }
  rows.replaceChildren(...devices.map(row));
  noDevices.hidden = devices.length > 0;
}

// ---------- form ----------

function field(name) {
  return form.elements.namedItem(name);
}

function chosenLocation() {
  return form.querySelector('input[name="network_location"]:checked')?.value ?? null;
}

/** Show only the fields that apply where the device is. */
function applyLocation() {
  const where = chosenLocation();
  for (const node of form.querySelectorAll("[data-show]")) {
    node.hidden = where === null || node.dataset.show !== where;
  }
  updatePreview();
}

function updatePreview() {
  const where = chosenLocation();
  const port = field("probe_port").value.trim();
  if (where === null) {
    preview.textContent = "先選擇網路位置。";
    return;
  }
  const address = where === "home" ? field("lan_ip").value.trim() : field("tailscale_address").value.trim();
  const via = where === "home" ? "區網 IP" : "Tailscale 位址";
  if (!port) {
    preview.textContent = "沒有探測埠：不檢查網路可達性，只看 Agent 心跳。";
  } else if (!address) {
    preview.textContent = `可達性檢查會連到${via}的 TCP ${port}，請填入${via}。`;
  } else {
    preview.replaceChildren("可達性檢查：", el("span", { className: "num" }, `TCP ${address}:${port}`), `（${via}）`);
  }
}

function openForm(device = null) {
  editingId = device?.id ?? null;
  formTitle.textContent = device ? `編輯 · ${device.name}` : "新增設備";
  form.reset();
  formError.hidden = true;
  nextStep.hidden = true;

  field("name").value = device?.name ?? "";
  field("device_type").value = device?.device_type ?? "desktop";
  for (const radio of form.querySelectorAll('input[name="network_location"]')) {
    // A new device has no location until the user picks one.
    radio.checked = device !== null && radio.value === device.network_location;
  }
  field("lan_ip").value = device?.lan_ip ?? "";
  field("tailscale_address").value = device?.tailscale_address ?? "";
  field("probe_port").value = device?.probe_port ?? "";
  field("rdp_port").value = device?.rdp_port ?? "";
  field("mac_address").value = device?.mac_address ?? "";
  field("wol_enabled").checked = device?.wol_enabled ?? false;
  field("enabled").checked = device?.enabled ?? true;

  formCard.hidden = false;
  applyLocation();
  formCard.scrollIntoView({ behavior: "smooth", block: "start" });
  field("name").focus({ preventScroll: true });
}

function closeForm() {
  formCard.hidden = true;
  editingId = null;
}

function port(name) {
  const value = field(name).value.trim();
  return value === "" ? null : Number(value);
}

function payload() {
  const where = chosenLocation();
  const home = where === "home";
  return {
    name: field("name").value,
    device_type: field("device_type").value,
    network_location: where,
    // Fields that do not apply where the device is are sent empty.
    lan_ip: home ? field("lan_ip").value : null,
    tailscale_address: field("tailscale_address").value,
    mac_address: home ? field("mac_address").value : null,
    probe_port: port("probe_port"),
    rdp_port: port("rdp_port"),
    wol_enabled: home && field("wol_enabled").checked,
    enabled: field("enabled").checked,
  };
}

const FIELD_LABEL = {
  name: "名稱",
  lan_ip: "區網 IP",
  tailscale_address: "Tailscale 位址",
  mac_address: "MAC 位址",
  probe_port: "探測埠",
  rdp_port: "RDP 埠",
  network_location: "網路位置",
};

/** Turn a FastAPI error body into sentences for the form. */
function errorMessages(status, body) {
  if (typeof body?.detail === "string") return [body.detail];
  if (Array.isArray(body?.detail)) {
    return body.detail.map((item) => {
      const message = String(item.msg ?? "").replace(/^Value error, /, "");
      const name = item.loc?.[item.loc.length - 1];
      const label = FIELD_LABEL[name];
      if (item.type === "int_parsing" || item.type?.startsWith("less_than") || item.type?.startsWith("greater_than")) {
        return `${label ?? name}需為 1–65535 的數字`;
      }
      return label && !message.includes(label) ? `${label}：${message}` : message;
    });
  }
  return [`儲存失敗（HTTP ${status}）`];
}

function showErrors(messages) {
  formError.replaceChildren(...messages.flatMap((m, i) => (i ? [el("br"), m] : [m])));
  formError.hidden = false;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (chosenLocation() === null) {
    showErrors(["請選擇網路位置：家中或外地。"]);
    return;
  }
  const adding = editingId === null;
  const save = document.getElementById("save");
  save.disabled = true;
  try {
    const response = await fetch(adding ? API : `${API}/${editingId}`, {
      method: adding ? "POST" : "PUT",
      headers: WRITE_HEADERS,
      body: JSON.stringify(payload()),
    });
    const body = await response.json().catch(() => null);
    if (!response.ok) {
      showErrors(errorMessages(response.status, body));
      return;
    }
    closeForm();
    await loadDevices();
    if (adding) {
      nextStep.hidden = false;
      nextStepText.replaceChildren(
        `「${body.name}」已新增。${body.device_type === "nas" ? "NAS 不需要 Agent。" : "要讓它回報狀態，先在 Pi 上發行 Agent Token："}`,
        ...(body.device_type === "nas"
          ? []
          : [el("br"), el("code", {}, `devicehub-admin issue-token "${body.name}"`), el("br"), "之後會改成直接在這一頁發行。"]),
      );
    }
  } catch (error) {
    showErrors([`無法連線到伺服器（${error.message}）。`]);
  } finally {
    save.disabled = false;
  }
});

for (const radio of form.querySelectorAll('input[name="network_location"]')) {
  radio.addEventListener("change", applyLocation);
}
for (const name of ["lan_ip", "tailscale_address", "probe_port"]) {
  field(name).addEventListener("input", updatePreview);
}
document.getElementById("add-device").addEventListener("click", () => openForm());
document.getElementById("cancel").addEventListener("click", closeForm);

await loadDevices();

// /settings?device=3 opens that device's form (linked from the detail page).
const wanted = Number(new URLSearchParams(window.location.search).get("device"));
if (wanted) {
  const device = devices.find((d) => d.id === wanted);
  if (device) openForm(device);
}
