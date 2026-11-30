// Shared by every live page: polling /api/devices, formatting, and the bits of
// the shell (update time, refresh button, connection state) that follow it.

import {
  HttpError,
  STATUS_LABEL,
  describeFailure,
  formatAge,
  noteServerTime,
} from "./pure.js";

// Pure helpers live in pure.js (no DOM, unit-tested); pages keep importing them from here.
export {
  REASON_TEXT,
  STATUS_LABEL,
  clock,
  dayClock,
  formatAge,
  formatBytes,
  formatDateTime,
  formatGb,
  formatRate,
  formatTemp,
  noteServerTime,
  ramPercent,
  secondsSince,
  serverNow,
  statusReason,
  taskSeconds,
} from "./pure.js";

// Shorter than the agent heartbeat interval (15s). With equal periods the page
// always sampled the same point of the heartbeat cycle, so "N 秒前" swung between
// a fixed offset and offset + 15 instead of 0 and 15.
const POLL_MS = 5000;

// A request that gets no answer (a phone that changed networks mid-request)
// would otherwise hang for minutes and keep the offline banner from showing.
const FETCH_TIMEOUT_MS = 10000;

/** An AbortSignal that fires after `ms`; falls back for browsers without AbortSignal.timeout. */
export function timeoutSignal(ms) {
  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    return AbortSignal.timeout(ms);
  }
  const controller = new AbortController();
  setTimeout(() => controller.abort(), ms);
  return controller.signal;
}

export const AGENT_LABEL = { ok: "正常", timeout: "逾時", unknown: "尚未回報" };

export const NETWORK_LABEL = { ok: "可連線", fail: "連不上", unknown: "檢查中" };

export const TYPE_LABEL = {
  desktop: "桌機",
  laptop: "筆電",
  nas: "NAS",
  raspberry_pi: "Raspberry Pi",
};

export const ACTION_LABEL = { wol: "喚醒", sleep: "睡眠", shutdown: "關機" };

export const TASK_STATUS_LABEL = {
  pending: "等待中",
  running: "進行中",
  awaiting_confirmation: "等待確認",
  succeeded: "成功",
  failed: "失敗",
  timeout: "逾時",
  cancelled: "已取消",
};

// Pill colours reuse the device ones: green for success, amber for what needs a
// look, neutral while it runs.
const TASK_TONE = { succeeded: "online", failed: "partial", timeout: "partial", cancelled: "unknown" };

export const TASK_ACTIVE = new Set(["pending", "running", "awaiting_confirmation"]);

export function taskPill(status) {
  return el("span", { className: `pill ${TASK_TONE[status] ?? ""}` }, TASK_STATUS_LABEL[status] ?? status);
}

// Per-browser view preferences (chosen range, chosen device). Storage can be
// unavailable (private windows, blocked site data); then nothing is kept.
const PREF_PREFIX = "devicehub.";

export function recall(key, allowed) {
  try {
    const value = localStorage.getItem(PREF_PREFIX + key);
    return allowed === undefined || allowed.includes(value) ? value : null;
  } catch {
    return null;
  }
}

export function remember(key, value) {
  try {
    localStorage.setItem(PREF_PREFIX + key, String(value));
  } catch {
    // Not kept; the page works the same.
  }
}

/** Create an element. `props` are assigned as properties; children may be strings. */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

// ---------- in-place updates ----------

function patchAttributes(old, next) {
  for (const { name } of [...old.attributes]) {
    if (!next.hasAttribute(name)) old.removeAttribute(name);
  }
  for (const { name, value } of next.attributes) {
    if (name === "style") {
      // Through the style object: the CSP forbids writing the attribute itself.
      for (const prop of [...old.style]) {
        if (!next.style.getPropertyValue(prop)) old.style.removeProperty(prop);
      }
      for (const prop of next.style) {
        if (old.style.getPropertyValue(prop) !== next.style.getPropertyValue(prop)) {
          old.style.setProperty(prop, next.style.getPropertyValue(prop));
        }
      }
    } else if (old.getAttribute(name) !== value) {
      old.setAttribute(name, value);
    }
  }
}

/** Make `old` look like `next`, touching only what differs. Returns the node to keep. */
function patchNode(old, next) {
  if (old.nodeType === Node.TEXT_NODE && next.nodeType === Node.TEXT_NODE) {
    if (old.data !== next.data) old.data = next.data;
    return old;
  }
  const same =
    old.nodeType === Node.ELEMENT_NODE &&
    next.nodeType === Node.ELEMENT_NODE &&
    old.namespaceURI === next.namespaceURI &&
    old.localName === next.localName;
  if (!same) return next;
  patchAttributes(old, next);
  patchChildren(old, [...next.childNodes]);
  return old;
}

function patchChildren(parent, nextNodes) {
  const current = [...parent.childNodes];
  nextNodes.forEach((next, i) => {
    const old = current[i];
    if (!old) {
      parent.append(next);
      return;
    }
    const kept = patchNode(old, next);
    if (kept !== old) old.replaceWith(kept);
  });
  for (const extra of current.slice(nextNodes.length)) extra.remove();
}

/**
 * Like parent.replaceChildren(...nodes), but nodes whose content did not change
 * stay in the page. Replacing them every poll cleared the text selection, so an
 * IP or MAC could not be copied on a phone. The new nodes must carry no event
 * listeners: an unchanged old node is kept and the new one is thrown away.
 */
export function syncChildren(parent, ...nodes) {
  patchChildren(
    parent,
    nodes.flat().map((node) => (typeof node === "string" ? document.createTextNode(node) : node)),
  );
}

/** Set text only when it differs, so an unchanged value is not re-created under a selection. */
export function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

export function statusPill(status) {
  return el("span", { className: `pill ${status}` }, STATUS_LABEL[status] ?? status);
}

/**
 * A "N 秒前" label that keeps counting between polls. `seconds` is the age the
 * server reported; the shared ticker adds the time elapsed since the fetch.
 */
export function ageLabel(seconds) {
  const node = el("span", { className: "num" }, formatAge(seconds));
  if (seconds !== null) node.dataset.age = String(seconds);
  return node;
}

/** "1 離線" coloured by status, for the page summary line. */
export function summarize(devices) {
  const count = (status) => devices.filter((d) => d.status === status).length;
  const parts = [`${devices.length} 台設備`];
  for (const status of ["online", "partial", "offline", "unknown"]) {
    const n = count(status);
    if (n === 0 && status !== "online") continue;
    parts.push(" · ", el("span", { className: status }, `${n} ${STATUS_LABEL[status]}`));
  }
  return parts;
}

/** The sidebar's server light and text. */
function showServerState(ok, label = "無法連線到伺服器") {
  const dot = document.getElementById("server-dot");
  const text = document.getElementById("server-text");
  if (!dot || !text) return;
  dot.className = ok ? "dot ok" : "dot timeout";
  text.textContent = ok ? "中央伺服器正常" : label;
}

/**
 * For pages that do not poll the API (設定, placeholders): check /health now and
 * every 15 s so the sidebar light says what is true instead of a fixed "正常".
 */
export function watchServerHealth(intervalMs = 15000) {
  async function check() {
    try {
      const response = await fetch("/health", { cache: "no-store", signal: timeoutSignal(FETCH_TIMEOUT_MS) });
      showServerState(response.ok, "伺服器回應異常");
    } catch {
      showServerState(false);
    }
  }
  check();
  setInterval(check, intervalMs);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") check();
  });
}

/**
 * Poll the API and call `render` after every successful fetch.
 * On failure the last render stays on screen and its ages keep counting, so
 * staleness is visible instead of being replaced by an empty page.
 *
 * By default this polls the device list, fills the page summary from it and
 * calls `render(devices)`. With `url` set to another endpoint, `render` gets
 * the whole response body and owns the summary line itself.
 */
export function startPolling(render, { url = "/api/devices" } = {}) {
  const isList = url === "/api/devices";
  const summary = document.getElementById("summary");
  const updated = document.getElementById("updated");
  const refresh = document.getElementById("refresh");
  const notice = document.getElementById("notice");
  const noticeText = document.getElementById("notice-text");

  let fetchedAt = 0;
  let inFlight = false;
  // True once the response body arrived; later errors come from rendering, not the network.
  let received = false;

  function setConnection(ok, message = "", label = "無法連線到伺服器") {
    notice.hidden = ok;
    noticeText.textContent = message;
    showServerState(ok, label);
  }

  function tick() {
    if (!fetchedAt) return;
    const elapsed = (Date.now() - fetchedAt) / 1000;
    for (const node of document.querySelectorAll("[data-age]")) {
      node.textContent = formatAge(Number(node.dataset.age) + elapsed);
    }
  }

  async function poll() {
    // A poll that is still running (the timeout guarantees it ends) blocks the
    // next one, so slow requests cannot pile up.
    if (inFlight) return;
    inFlight = true;
    received = false;
    refresh.disabled = true;
    try {
      const response = await fetch(url, {
        headers: { Accept: "application/json" },
        signal: timeoutSignal(FETCH_TIMEOUT_MS),
      });
      if (!response.ok) throw new HttpError(response.status);
      const body = await response.json();
      received = true;
      fetchedAt = Date.now();
      // The detail endpoint has no server_time; the Date header says the same.
      noteServerTime(body.server_time ?? response.headers.get("Date"));
      if (isList) {
        syncChildren(summary, ...summarize(body.devices));
        render(body.devices);
      } else {
        render(body);
      }
      updated.textContent = new Date().toLocaleTimeString("zh-TW", { hour12: false });
      setConnection(true);
    } catch (error) {
      const failure = describeFailure(error, received);
      setConnection(false, failure.text, failure.label);
    } finally {
      inFlight = false;
      refresh.disabled = false;
    }
  }

  refresh.addEventListener("click", poll);
  poll();
  setInterval(poll, POLL_MS);
  setInterval(tick, 1000);
  // Timers are throttled or frozen while the tab is hidden (a phone in a pocket,
  // a network change): catch up the moment the page is seen again.
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") poll();
  });
}
