// Shared by every live page: polling /api/devices, formatting, and the bits of
// the shell (update time, refresh button, connection state) that follow it.

// Shorter than the agent heartbeat interval (15s). With equal periods the page
// always sampled the same point of the heartbeat cycle, so "N 秒前" swung between
// a fixed offset and offset + 15 instead of 0 and 15.
const POLL_MS = 5000;

// A request that gets no answer (a phone that changed networks mid-request)
// would otherwise hang for minutes and keep the offline banner from showing.
const FETCH_TIMEOUT_MS = 10000;

class HttpError extends Error {
  constructor(status) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}

/** An AbortSignal that fires after `ms`; falls back for browsers without AbortSignal.timeout. */
function timeoutSignal(ms) {
  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    return AbortSignal.timeout(ms);
  }
  const controller = new AbortController();
  setTimeout(() => controller.abort(), ms);
  return controller.signal;
}

export const STATUS_LABEL = { online: "在線", partial: "部分異常", offline: "離線", unknown: "未知" };

export const AGENT_LABEL = { ok: "正常", timeout: "逾時", unknown: "尚未回報" };

export const NETWORK_LABEL = { ok: "可連線", fail: "連不上", unknown: "檢查中" };

// Why a device is not simply online. Keys are the reasons in app/core/status.py.
export const REASON_TEXT = {
  agent_silent: "連得到設備，但 Agent 沒有回報",
  probe_failed: "Agent 有回報，但探測埠連不上",
  unreachable: "連不上設備",
  no_heartbeat: "Agent 停止回報",
  no_data: "還沒有足夠的資料",
  disabled: "已停用監控",
};

/** Sentence explaining the status, or null when the device is online. */
export function statusReason(device) {
  if (device.status === "online") return null;
  return REASON_TEXT[device.status_reason] ?? null;
}

export const TYPE_LABEL = {
  desktop: "桌機",
  laptop: "筆電",
  nas: "NAS",
  raspberry_pi: "Raspberry Pi",
};

export const ACTION_LABEL = { wol: "喚醒" };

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

/** Whole seconds a task took, or null while it runs. */
export function taskSeconds(task) {
  if (!task.started_at || !task.completed_at) return null;
  return Math.max(0, Math.round((new Date(task.completed_at) - new Date(task.started_at)) / 1000));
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

export function formatAge(seconds) {
  if (seconds === null) return "—";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} 秒前`;
  if (s < 3600) return `${Math.floor(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.floor(s / 3600)} 小時前`;
  return `${Math.floor(s / 86400)} 天前`;
}

export function formatGb(bytes) {
  return (bytes / 1024 ** 3).toFixed(1);
}

/** Bytes per second as "12.4 MB/s" (decimal units, like most network tools). */
export function formatRate(bps) {
  if (bps === null || bps === undefined) return "—";
  const units = ["B/s", "KB/s", "MB/s", "GB/s"];
  let value = bps;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${value < 10 && unit > 0 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

/** Degrees Celsius as "52°C". */
export function formatTemp(celsius) {
  if (celsius === null || celsius === undefined) return "—";
  return `${Math.round(celsius)}°C`;
}

/** Bytes as "684 MB" (decimal units, to match formatRate). */
export function formatBytes(bytes) {
  if (bytes === null || bytes === undefined) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${value < 10 && unit > 0 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

export function ramPercent(device) {
  if (device.ram_used_bytes === null || !device.ram_total_bytes) return null;
  return (device.ram_used_bytes / device.ram_total_bytes) * 100;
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
  const serverDot = document.getElementById("server-dot");
  const serverText = document.getElementById("server-text");

  let fetchedAt = 0;
  let inFlight = false;
  // True once the response body arrived; later errors come from rendering, not the network.
  let received = false;

  function setConnection(ok, message = "", label = "無法連線到伺服器") {
    notice.hidden = ok;
    noticeText.textContent = message;
    serverDot.className = ok ? "dot ok" : "dot timeout";
    serverText.textContent = ok ? "中央伺服器正常" : label;
  }

  function tick() {
    if (!fetchedAt) return;
    const elapsed = (Date.now() - fetchedAt) / 1000;
    for (const node of document.querySelectorAll("[data-age]")) {
      node.textContent = formatAge(Number(node.dataset.age) + elapsed);
    }
  }

  /** Banner and header wording for a failed poll, by what actually went wrong. */
  function describeFailure(error) {
    if (error instanceof HttpError) {
      if (error.status === 401 || error.status === 403) {
        return {
          label: "未登入或無權限",
          text: `伺服器拒絕了請求（HTTP ${error.status}），可能尚未登入或沒有權限。顯示的是最後取得的資料。`,
        };
      }
      return {
        label: "伺服器回應異常",
        text: `伺服器回應了錯誤（HTTP ${error.status}），顯示的是最後取得的資料。`,
      };
    }
    if (!received && (error instanceof TypeError || error?.name === "TimeoutError" || error?.name === "AbortError")) {
      // fetch rejects with TypeError when the network is down; our own timeout aborts it.
      const why = error?.name === "TypeError" ? "網路連不上" : "等待逾時";
      return {
        label: "無法連線到伺服器",
        text: `無法連線到 DeviceHub 伺服器（${why}），顯示的是最後取得的資料。`,
      };
    }
    return {
      label: "資料處理失敗",
      text: `收到的資料無法顯示（${error?.message ?? error}），顯示的是最後取得的資料。`,
    };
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
      if (isList) {
        summary.replaceChildren(...summarize(body.devices));
        render(body.devices);
      } else {
        render(body);
      }
      updated.textContent = new Date().toLocaleTimeString("zh-TW", { hour12: false });
      setConnection(true);
    } catch (error) {
      const failure = describeFailure(error);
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
