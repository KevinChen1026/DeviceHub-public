// 設定 page: devices, agent tokens, database backups and the audit trail.
//
// Addresses are stored exactly where the user types them. Which one the
// server probes follows from the network location the user picks, never from
// what an address looks like.

import { TYPE_LABEL, el, formatDateTime, syncChildren, timeoutSignal, watchServerHealth } from "./core.js";
import { AUDIT_EMPTY, actorLabel, applyAuditPage, errorMessages, fileSize, parsePort, powerFields } from "./pure.js";

// This page does not poll the API; keep the sidebar light honest with a light /health check.
watchServerHealth();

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
const nextStepIssue = document.getElementById("next-step-issue");

let devices = [];
// null while adding a new device.
let editingId = null;
// True while a token is being issued (see issueToken).
let issuing = false;

// ---------- list ----------

function probeText(device) {
  if (device.is_server) return el("span", { className: "faint" }, "伺服器本機，不需要");
  if (!device.probe_port) return el("span", { className: "faint" }, "未設定探測埠");
  if (!device.probe_target) return el("span", { className: "faint" }, "缺少位址");
  return el("span", { className: "num" }, `TCP ${device.probe_target}`);
}

function row(device) {
  const edit = el("button", { type: "button", className: "button" }, "編輯");
  edit.addEventListener("click", () => openForm(device));
  const name = el("a", { href: `/devices/${device.id}` }, device.name);
  const server = device.is_server ? el("span", { className: "tag is-neutral" }, "伺服器") : null;
  const remove = el("button", { type: "button", className: "button is-danger" }, "刪除");
  remove.addEventListener("click", () => deleteDevice(device));
  return el(
    "tr",
    { className: device.enabled ? "" : "is-disabled" },
    el("td", {}, name, server),
    el("td", { className: "muted" }, TYPE_LABEL[device.device_type] ?? device.device_type),
    el("td", {}, LOCATION_LABEL[device.network_location] ?? device.network_location),
    el("td", {}, probeText(device)),
    el("td", { className: "muted" }, device.wol_enabled ? "允許" : "—"),
    el("td", { className: device.enabled ? "" : "faint" }, device.enabled ? "是" : "已停用"),
    el("td", { className: "row-actions" }, edit, remove),
  );
}

/** Delete a device with its history and tokens. The user types its name first. */
async function deleteDevice(device) {
  const typed = window.prompt(
    `刪除「${device.name}」會連同它的歷史資料、任務與 Token 一併移除，無法復原。\n` +
      "如果只是暫時不用，按「編輯」取消勾選「納入監控」就好，資料會保留。\n\n" +
      "確定要刪除，請輸入設備名稱：",
  );
  if (typed === null) return;
  try {
    const response = await fetch(`${API}/${device.id}?confirm_name=${encodeURIComponent(typed.trim())}`, {
      method: "DELETE",
      headers: WRITE_HEADERS,
    });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
    }
    if (editingId === device.id) closeForm();
    nextStep.hidden = true;
    notice.hidden = true;
    await Promise.all([loadDevices(), loadTokens(), loadAudit()]);
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent = `刪除失敗（${error.message}）。`;
  }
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
  fillIssuePicker();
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

/** The SSH user is asked for only when power control goes over SSH. */
function applyPowerControl() {
  document.getElementById("ssh-user-field").hidden = field("power_control").value !== "ssh";
}

function updatePreview() {
  const where = chosenLocation();
  const port = field("probe_port").value.trim();
  if (field("is_server").checked) {
    preview.textContent = "伺服器本機：不做可達性檢查，伺服器採集得到數值就算在線。";
    return;
  }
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
  field("wol_broadcast").value = device?.wol_broadcast ?? "";
  field("wol_enabled").checked = device?.wol_enabled ?? false;
  field("enabled").checked = device?.enabled ?? true;
  field("is_server").checked = device?.is_server ?? false;
  field("power_control").value = device?.power_control ?? "none";
  field("ssh_user").value = device?.ssh_user ?? "";

  formCard.hidden = false;
  applyPowerControl();
  applyLocation();
  formCard.scrollIntoView({ behavior: "smooth", block: "start" });
  field("name").focus({ preventScroll: true });
}

function closeForm() {
  formCard.hidden = true;
  editingId = null;
}

/** A port field as a number, null when empty, undefined when not a port (see parsePort). */
function port(name) {
  return parsePort(field(name).value);
}

/** Sentences for port fields that hold something other than a port; empty when fine. */
function portErrors() {
  return ["probe_port", "rdp_port"]
    .filter((name) => port(name) === undefined)
    .map((name) => `${FIELD_LABEL_FOR_PORTS[name]}需為 1–65535 的數字，或留空代表不設定`);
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
    wol_broadcast: home ? field("wol_broadcast").value : null,
    probe_port: port("probe_port"),
    rdp_port: port("rdp_port"),
    wol_enabled: home && field("wol_enabled").checked,
    enabled: field("enabled").checked,
    is_server: field("is_server").checked,
    // The SSH user is sent only while SSH is the control (the field is hidden otherwise).
    ...powerFields(field("power_control").value, field("ssh_user").value),
  };
}

const FIELD_LABEL_FOR_PORTS = { probe_port: "探測埠", rdp_port: "RDP 埠" };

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
  const badPorts = portErrors();
  if (badPorts.length > 0) {
    showErrors(badPorts);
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
    await Promise.all([loadDevices(), loadAudit()]);
    if (adding) {
      nextStep.hidden = false;
      nextStepIssue.hidden = !body.takes_agent_token;
      nextStepIssue.dataset.deviceId = String(body.id);
      if (body.is_server) {
        nextStepText.textContent = `「${body.name}」已新增。它是 DeviceHub 伺服器，由伺服器自己採集，不需要 Agent 與 Token，不到一分鐘就會有數值。`;
      } else if (!body.takes_agent_token) {
        nextStepText.textContent = `「${body.name}」已新增。這類設備不需要 Agent，伺服器會直接檢查它。`;
      } else {
        nextStepText.textContent = `「${body.name}」已新增。要讓它回報狀態，先發行一個 Agent Token，再到那台電腦安裝 Agent。`;
      }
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
field("is_server").addEventListener("change", updatePreview);
field("power_control").addEventListener("change", applyPowerControl);
document.getElementById("add-device").addEventListener("click", () => openForm());
document.getElementById("cancel").addEventListener("click", closeForm);

// ---------- agent tokens ----------

const TOKEN_API = "/api/settings/tokens";
const tokenRows = document.getElementById("token-rows");
const noTokens = document.getElementById("no-tokens");
const issueDevice = document.getElementById("issue-device");
const reveal = document.getElementById("token-reveal");
const removeRevoked = document.getElementById("remove-revoked");
let revokedCount = 0;

function when(iso) {
  return iso ? formatDateTime(iso) : "—";
}

function tokenRow(token) {
  const revoked = token.revoked_at !== null;
  const state = revoked
    ? el("span", { className: "faint" }, `已撤銷 ${when(token.revoked_at)}`)
    : el("span", { className: "status-text online" }, "有效");
  const actions = [];
  if (!revoked) {
    const revoke = el("button", { type: "button", className: "button" }, "撤銷");
    revoke.addEventListener("click", () => revokeToken(token));
    actions.push(revoke);
  }
  // A valid token an agent has used must be revoked first; the server enforces it too.
  if (revoked || !token.last_used_at) {
    const remove = el("button", { type: "button", className: "button is-danger" }, "移除");
    remove.addEventListener("click", () => removeToken(token));
    actions.push(remove);
  }
  return el(
    "tr",
    { className: revoked ? "is-disabled" : "" },
    el("td", {}, token.device_name ?? token.name),
    el("td", { className: "num" }, `${token.token_prefix}…`),
    el("td", { className: "num muted" }, when(token.created_at)),
    el("td", { className: "num muted" }, token.last_used_at ? when(token.last_used_at) : "尚未使用"),
    el("td", {}, state),
    el("td", { className: "row-actions" }, ...actions),
  );
}

async function loadTokens() {
  try {
    const response = await fetch(TOKEN_API, { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const { tokens } = await response.json();
    tokenRows.replaceChildren(...tokens.map(tokenRow));
    noTokens.hidden = tokens.length > 0;
    revokedCount = tokens.filter((t) => t.revoked_at !== null).length;
    removeRevoked.hidden = revokedCount === 0;
    removeRevoked.textContent = `清除已撤銷（${revokedCount}）`;
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent = `無法讀取 Token 清單（${error.message}）。`;
  }
}

/** Devices that can get an agent token, for the 發行 picker. */
function fillIssuePicker() {
  // Not devices without an agent, and not the server itself: the server says which.
  const eligible = devices.filter((d) => d.enabled && d.takes_agent_token);
  const keep = issueDevice.value;
  issueDevice.replaceChildren(
    ...eligible.map((d) => el("option", { value: String(d.id) }, d.name)),
  );
  if (eligible.some((d) => String(d.id) === keep)) issueDevice.value = keep;
  document.getElementById("issue-token").disabled = eligible.length === 0 || issuing;
  const server = devices.find((d) => d.is_server);
  const note = document.getElementById("server-token-note");
  note.hidden = !server;
  if (server) {
    note.textContent = `「${server.name}」是 DeviceHub 伺服器，由伺服器自己採集，不需要 Token，所以不在發行清單裡。`;
  }
}

function showToken(token, deviceName) {
  document.getElementById("reveal-title").textContent = `${deviceName} 的 Agent Token`;
  document.getElementById("reveal-token").textContent = token;
  // The address this page was opened with is the one the agent should use.
  document.getElementById("reveal-url").textContent = window.location.origin;
  showInstallerLink("installer-download");
  reveal.hidden = false;
  reveal.scrollIntoView({ behavior: "smooth", block: "start" });
}

/** The installer's SHA-256 in a form that wraps, selects with one click, and says how to check it. */
function hashBlock(info) {
  return el(
    "div",
    { className: "hash-block" },
    el("span", { className: "hash-label" }, "SHA-256"),
    el("code", { className: "hash num" }, info.sha256),
    el(
      "p",
      { className: "section-note" },
      "下載後可以核對：在檔案所在的資料夾執行 ",
      el("code", {}, `certutil -hashfile ${info.file_name} SHA256`),
      "，或在 PowerShell 執行 ",
      el("code", {}, `Get-FileHash ${info.file_name}`),
      "，結果要和上面一致。",
    ),
  );
}

/** Download link for the agent installer the Pi has, or how to put one there. */
async function showInstallerLink(boxId) {
  const box = document.getElementById(boxId);
  try {
    const response = await fetch("/api/settings/agent-installer", { headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const info = await response.json();
    if (!info.available) {
      box.replaceChildren(
        el("span", { className: "faint" }, "伺服器上還沒有安裝程式。在已 clone repo 的 Windows 電腦執行 "),
        el("code", {}, String.raw`.\deploy\windows\build-agent-installer.ps1 -Upload <使用者>@<Pi>`),
        el("span", { className: "faint" }, " 建置並上傳。"),
      );
      return;
    }
    box.replaceChildren(
      el("a", { className: "button is-primary", href: info.url, download: info.file_name }, "下載安裝程式"),
      el("span", { className: "num muted" }, `${info.file_name} · ${fileSize(info.size_bytes)}`),
      info.sha256 ? hashBlock(info) : null,
    );
  } catch (error) {
    box.replaceChildren(el("span", { className: "faint" }, `無法確認安裝程式（${error.message}）。`));
  }
}

async function issueToken(deviceId) {
  // A second click while the request runs would issue a second token whose
  // value nobody sees; both entry points stay disabled until it answers.
  if (issuing) return;
  issuing = true;
  const issueButton = document.getElementById("issue-token");
  issueButton.disabled = true;
  nextStepIssue.disabled = true;
  try {
    const response = await fetch(`${API}/${deviceId}/tokens`, { method: "POST", headers: WRITE_HEADERS });
    const body = await response.json().catch(() => null);
    if (!response.ok) throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
    nextStep.hidden = true;
    showToken(body.token, body.info.device_name);
    await Promise.all([loadTokens(), loadAudit()]);
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent = `發行失敗（${error.message}）。`;
  } finally {
    issuing = false;
    nextStepIssue.disabled = false;
    fillIssuePicker();
  }
}

async function revokeToken(token) {
  const label = `${token.device_name ?? token.name}（${token.token_prefix}…）`;
  if (!window.confirm(`撤銷 ${label}？\n使用這個 Token 的 Agent 會立刻無法回報。`)) return;
  try {
    const response = await fetch(`${TOKEN_API}/${token.id}/revoke`, { method: "POST", headers: WRITE_HEADERS });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    await Promise.all([loadTokens(), loadAudit()]);
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent = `撤銷失敗（${error.message}）。`;
  }
}

/** Run a token removal request, then refresh the lists. */
async function sendRemoval(url, method, failure) {
  try {
    const response = await fetch(url, { method, headers: WRITE_HEADERS });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
    }
    notice.hidden = true;
    await Promise.all([loadTokens(), loadAudit()]);
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent = `${failure}（${error.message}）。`;
  }
}

function removeToken(token) {
  const label = `${token.device_name ?? token.name}（${token.token_prefix}…）`;
  if (!window.confirm(`從清單移除 ${label}？\n操作紀錄會保留這筆。`)) return;
  return sendRemoval(`${TOKEN_API}/${token.id}`, "DELETE", "移除失敗");
}

removeRevoked.addEventListener("click", () => {
  if (!window.confirm(`移除全部 ${revokedCount} 個已撤銷的 Token？\n操作紀錄會保留。`)) return;
  return sendRemoval(`${TOKEN_API}/remove-revoked`, "POST", "清除失敗");
});

// ---------- audit trail ----------

const AUDIT_LABEL = {
  device_added: "新增設備",
  device_updated: "修改設備",
  device_deleted: "刪除設備",
  token_issued: "發行 Token",
  token_revoked: "撤銷 Token",
  token_removed: "移除 Token",
  backup_requested: "立即備份",
  wake_requested: "喚醒",
  sleep_requested: "睡眠",
  power_check: "檢查控制通道",
  shutdown_requested: "關機",
  shutdown_aborted: "取消關機",
  shutdown_forced: "強制關機",
};

const auditRows = document.getElementById("audit-rows");
const noAudit = document.getElementById("no-audit");

function auditRow(entry) {
  const destructive = entry.action === "device_deleted" || entry.action === "token_removed";
  const actor = el("td", { className: "muted" }, actorLabel(entry.actor));
  actor.title = entry.actor;
  return el(
    "tr",
    {},
    el("td", { className: "num muted" }, when(entry.occurred_at)),
    actor,
    el("td", { className: destructive ? "" : "muted" }, AUDIT_LABEL[entry.action] ?? entry.action),
    el("td", {}, entry.subject),
    el("td", { className: "muted" }, entry.detail ?? ""),
  );
}

const AUDIT_PAGE = 100;
const auditMore = document.getElementById("audit-more");
const auditMoreButton = document.getElementById("audit-more-button");
let audit = AUDIT_EMPTY;
// Loading more and reloading must not overlap: both write `audit`.
let auditBusy = false;
let auditReloadWanted = false;

function renderAudit() {
  syncChildren(auditRows, ...audit.entries.map(auditRow));
  noAudit.hidden = audit.entries.length > 0;
  auditMore.hidden = !audit.hasMore;
  auditMoreButton.disabled = auditBusy;
}

/** Fetch one page: the newest ("first", merged into what is loaded) or the next older one ("more"). */
async function fetchAudit(mode) {
  if (mode === "more" && !audit.hasMore) return;
  if (auditBusy) {
    // A reload asked for while a page is loading runs right after it.
    if (mode === "first") auditReloadWanted = true;
    return;
  }
  auditBusy = true;
  auditMoreButton.disabled = true;
  try {
    const query = new URLSearchParams({ limit: String(AUDIT_PAGE) });
    if (mode === "more") query.set("before", String(audit.nextBefore));
    const response = await fetch(`/api/settings/audit?${query}`, { headers: { Accept: "application/json" } });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      if (mode === "more" && response.status === 400) {
        // The entry the cursor points at was removed by retention: start over from the newest page.
        audit = AUDIT_EMPTY;
        auditBusy = false;
        await fetchAudit("first");
        throw new Error(typeof body?.detail === "string" ? body.detail : "找不到這筆操作紀錄，請重新載入頁面");
      }
      throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
    }
    audit = applyAuditPage(audit, await response.json(), mode);
  } catch (error) {
    notice.hidden = false;
    noticeText.textContent =
      mode === "more" ? `無法載入更多操作紀錄（${error.message}）。` : `無法讀取操作紀錄（${error.message}）。`;
  } finally {
    auditBusy = false;
    renderAudit();
    if (auditReloadWanted) {
      auditReloadWanted = false;
      await fetchAudit("first");
    }
  }
}

/** Reload after an action: the newest page again, merged so older pages already loaded stay. */
function loadAudit() {
  return fetchAudit("first");
}

auditMoreButton.addEventListener("click", () => fetchAudit("more"));

// ---------- backups ----------

const BACKUP_API = "/api/settings/backups";
const backupNow = document.getElementById("backup-now");
const backupNote = document.getElementById("backup-note");
const backupWarning = document.getElementById("backup-warning");
const backupSummary = document.getElementById("backup-summary");
const backupRows = document.getElementById("backup-rows");
const noBackups = document.getElementById("no-backups");
const BACKUP_NOW_LABEL = backupNow.textContent;

// copy_status of a backup record. "copying" is the NAS copy still in progress.
const COPY_COPYING = "copying";
const COPY_LABEL = { succeeded: "已複製", failed: "失敗", skipped: "沒有複製", [COPY_COPYING]: "複製中" };

// After a backup is started the card is re-read this often until it has finished.
const BACKUP_POLL_MS = 2000;
const BACKUP_WATCH_LIMIT_MS = 5 * 60_000;
const BACKUP_REQUEST_LIMIT_MS = 60_000;
let backupWatchTimer = null;

/** One box of the summary row; `tone` is ok, warn or empty. */
function backupCell(title, value, tone, detail) {
  return el(
    "div",
    { className: "status-cell" },
    el("span", { className: "status-cell-title" }, title),
    el("span", { className: `status-cell-value ${tone}`.trim() }, value),
    el("span", { className: "status-cell-detail" }, detail ?? ""),
  );
}

function resultCell(latest) {
  if (!latest) return backupCell("結果", "尚未備份", "warn");
  if (latest.status === "succeeded") return backupCell("結果", "成功", "ok", "已通過完整性檢查");
  return backupCell("結果", "失敗", "warn", "沒有留下備份檔");
}

function copyCell(info) {
  const latest = info.latest;
  if (!info.copy_configured) return backupCell("第二份複本", "未設定", "", "設定 DEVICEHUB_BACKUP_COPY_DIR 後啟用");
  if (!latest) return backupCell("第二份複本", "—", "", "已設定，等第一次備份");
  if (latest.copy_status === "succeeded") return backupCell("第二份複本", "已複製", "ok", "NAS 上保留同樣的份數");
  if (latest.copy_status === COPY_COPYING) return backupCell("第二份複本", COPY_LABEL[COPY_COPYING], "", "正在複製到 NAS，完成後這裡會更新");
  if (latest.copy_status === "failed") return backupCell("第二份複本", "失敗", "warn", "本機備份不受影響");
  if (latest.copy_status === "skipped") return backupCell("第二份複本", COPY_LABEL.skipped, "warn", "本機備份失敗，沒有檔案可複製");
  // A status this page does not know (a newer server): show it as is rather than guess.
  return backupCell("第二份複本", String(latest.copy_status ?? "—"), "", "");
}

/** Why the card is in the warning colour, or null when all is well. */
function backupProblem(info) {
  const latest = info.latest;
  if (!latest) return "還沒有任何備份。";
  if (latest.status === "failed") return `最近一次備份失敗：${latest.error_message ?? "原因不明"}`;
  if (info.stale) {
    const last = info.last_success_at ? `上一次成功是 ${when(info.last_success_at)}` : "從來沒有成功過";
    return `超過 26 小時沒有成功的備份（${last}）。`;
  }
  if (latest.copy_status === "failed") {
    // The server stores a copy failure as "複本：…".
    return `第二份複本失敗：${(latest.error_message ?? "原因不明").replace(/^複本：/, "")}`;
  }
  return null;
}

function renderBackups(info) {
  const latest = info.latest;
  const schedule = info.schedule_time
    ? `每天 ${info.schedule_time} 備份一次；當時伺服器沒有在跑的話，啟動後補做。`
    : "排程備份已關閉（DEVICEHUB_BACKUP_TIME=off），只能手動備份。";
  backupNote.textContent = `${schedule}本機保留最近 ${info.keep} 份。備份檔包含設備資訊、操作紀錄與 Token 雜湊。`;

  const problem = backupProblem(info);
  backupWarning.hidden = problem === null;
  backupWarning.textContent = problem ?? "";

  const who = latest ? (latest.trigger === "manual" ? `手動 · ${latest.requested_by}` : "每日排程") : "";
  backupSummary.replaceChildren(
    backupCell("最近一次備份", latest ? when(latest.finished_at) : "—", info.stale ? "warn" : "", who),
    backupCell("大小", latest ? fileSize(latest.size_bytes) : "—", "", latest?.file_name ?? ""),
    resultCell(latest),
    copyCell(info),
  );

  backupRows.replaceChildren(
    ...info.files.map((file) =>
      el(
        "tr",
        {},
        el("td", { className: "num" }, file.name),
        el("td", { className: "num muted" }, when(file.modified_at)),
        el("td", { className: "num muted" }, fileSize(file.size_bytes)),
      ),
    ),
  );
  noBackups.hidden = info.files.length > 0;
  setBackupBusy(info.running);
  return info;
}

/** Whether the server is still working on a backup, including the copy to the NAS. */
function backupInProgress(info) {
  return Boolean(info?.running) || info?.latest?.copy_status === COPY_COPYING;
}

function setBackupBusy(busy) {
  backupNow.disabled = busy;
  backupNow.textContent = busy ? "備份中…" : BACKUP_NOW_LABEL;
}

/** Read the card. Returns the status, or null when it could not be read. */
async function loadBackups() {
  try {
    const response = await fetch(BACKUP_API, {
      headers: { Accept: "application/json" },
      signal: timeoutSignal(15000),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return renderBackups(await response.json());
  } catch (error) {
    backupWarning.hidden = false;
    backupWarning.textContent = `無法讀取備份狀態（${error.message}）。`;
    return null;
  }
}

/**
 * Re-read the backup card until the backup (and its copy) has finished. This
 * page does not poll, so without it a button left on 「備份中…」 never came back.
 * Gives up after a few minutes and frees the button.
 */
function watchBackup() {
  if (backupWatchTimer !== null) return;
  const startedAt = Date.now();
  async function tick() {
    const info = await loadBackups();
    if (backupInProgress(info) && Date.now() - startedAt < BACKUP_WATCH_LIMIT_MS) {
      backupWatchTimer = setTimeout(tick, BACKUP_POLL_MS);
      return;
    }
    backupWatchTimer = null;
    if (backupInProgress(info) || info === null) {
      // Out of patience (or the server cannot be read): do not leave the button stuck.
      setBackupBusy(false);
      backupWarning.hidden = false;
      backupWarning.textContent = "備份還沒有回報完成。可稍後重新整理頁面確認結果。";
    }
    loadAudit();
  }
  backupWatchTimer = setTimeout(tick, BACKUP_POLL_MS);
}

backupNow.addEventListener("click", async () => {
  // Busy until the backup is seen to be finished: the request may answer only
  // when it started, or not at all, so the status is polled afterwards.
  setBackupBusy(true);
  let failure = null;
  try {
    const response = await fetch(BACKUP_API, {
      method: "POST",
      headers: WRITE_HEADERS,
      signal: timeoutSignal(BACKUP_REQUEST_LIMIT_MS),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(typeof body?.detail === "string" ? body.detail : `HTTP ${response.status}`);
    }
  } catch (error) {
    // A timeout is not a failure: the backup may be running. The status says.
    if (error?.name !== "TimeoutError" && error?.name !== "AbortError") {
      failure = `立即備份沒有完成（${error.message}）。`;
    }
  }
  // A backup that ran and failed is shown by the card itself.
  const [info] = await Promise.all([loadBackups(), loadAudit()]);
  if (failure) {
    backupWarning.hidden = false;
    backupWarning.textContent = failure;
    setBackupBusy(false);
  } else if (backupInProgress(info) || info === null) {
    setBackupBusy(true);
    watchBackup();
  }
});

document.getElementById("issue-token").addEventListener("click", () => {
  if (issueDevice.value) issueToken(issueDevice.value);
});
nextStepIssue.addEventListener("click", () => issueToken(nextStepIssue.dataset.deviceId));

for (const button of reveal.querySelectorAll("[data-copy]")) {
  const label = button.textContent;
  button.addEventListener("click", async () => {
    const source = document.getElementById(button.dataset.copy);
    try {
      await navigator.clipboard.writeText(source.textContent);
      button.textContent = "已複製";
    } catch {
      // No clipboard access (plain http): select the text so it can be copied by hand.
      window.getSelection().selectAllChildren(source);
      button.textContent = "請手動複製";
    }
    setTimeout(() => {
      button.textContent = label;
    }, 2000);
  });
}

document.getElementById("reveal-close").addEventListener("click", () => {
  // The token is gone from the page once closed; only its hash is on the server.
  document.getElementById("reveal-token").textContent = "";
  reveal.hidden = true;
});

await loadDevices();
await loadTokens();
showInstallerLink("installer-card-download");
if (backupInProgress(await loadBackups())) watchBackup();
await loadAudit();

// /settings?device=3 opens that device's form (linked from the detail page).
const wanted = Number(new URLSearchParams(window.location.search).get("device"));
if (wanted) {
  const device = devices.find((d) => d.id === wanted);
  if (device) openForm(device);
}
