// Logic that needs neither the DOM nor the network: formatting, the server
// clock, failure wording, chart scales, form parsing, list merging. Kept free
// of `document` so Node can import it for the unit tests (server/tests_js).
// The page modules import from here (core.js re-exports the shared parts);
// nothing in this file may be duplicated elsewhere.

// ---------- labels ----------

export const STATUS_LABEL = { online: "在線", partial: "部分異常", offline: "離線", unknown: "未知" };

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

// ---------- server clock ----------

// A phone's clock can be minutes off. Ages are therefore computed from what the
// server says "now" is (its server_time, or the Date header of a response) plus
// the time elapsed on this device since that answer arrived. Elapsed time is a
// difference of two readings of the same clock, so a wrong clock cancels out.
let serverAnchor = null;

/** Record the server's current time, as of this moment. Accepts ISO text or a Date header. */
export function noteServerTime(value) {
  const t = value ? new Date(value).getTime() : NaN;
  if (Number.isFinite(t)) serverAnchor = { server: t, local: Date.now() };
}

/** Forget what the server said (tests; a page never needs this). */
export function resetServerTime() {
  serverAnchor = null;
}

/** The server's current time in ms, extrapolated; the local clock until the server was heard. */
export function serverNow() {
  return serverAnchor ? serverAnchor.server + (Date.now() - serverAnchor.local) : Date.now();
}

/** Seconds from an ISO timestamp (server time) to the server's now; null without a timestamp. */
export function secondsSince(iso) {
  return iso ? Math.max(0, (serverNow() - new Date(iso).getTime()) / 1000) : null;
}

// ---------- dates ----------

function pad(n) {
  return String(n).padStart(2, "0");
}

/** "08:10", or "08:10:33" with `seconds`. */
export function clock(iso, seconds = false) {
  const d = new Date(iso);
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return seconds ? `${hm}:${pad(d.getSeconds())}` : hm;
}

/**
 * "11/12 08:10", or "2025/11/12 08:10" when the year is not the current one
 * (the audit log is kept for two years). The one formatter for dated times.
 */
export function formatDateTime(iso, seconds = false) {
  const d = new Date(iso);
  const sameYear = d.getFullYear() === new Date(serverNow()).getFullYear();
  const date = `${sameYear ? "" : `${d.getFullYear()}/`}${d.getMonth() + 1}/${d.getDate()}`;
  return `${date} ${clock(iso, seconds)}`;
}

/** "今天 21:42", "昨天 08:10", or formatDateTime for anything older. */
export function dayClock(iso) {
  const d = new Date(iso);
  const today = new Date(serverNow());
  const days = Math.round(
    (new Date(today.getFullYear(), today.getMonth(), today.getDate()) -
      new Date(d.getFullYear(), d.getMonth(), d.getDate())) /
      86400e3,
  );
  if (days === 0) return `今天 ${clock(iso)}`;
  if (days === 1) return `昨天 ${clock(iso)}`;
  return formatDateTime(iso);
}

// ---------- numbers ----------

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

/** A file size as "512 KB" below 1 MB, else "30.0 MB" (binary units, as Explorer shows them). */
export function fileSize(bytes) {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
}

export function ramPercent(device) {
  if (device.ram_used_bytes === null || !device.ram_total_bytes) return null;
  return (device.ram_used_bytes / device.ram_total_bytes) * 100;
}

/** Whole seconds a task took, or null while it runs. */
export function taskSeconds(task) {
  if (!task.started_at || !task.completed_at) return null;
  return Math.max(0, Math.round((new Date(task.completed_at) - new Date(task.started_at)) / 1000));
}

// ---------- poll failures ----------

export class HttpError extends Error {
  constructor(status) {
    super(`HTTP ${status}`);
    this.status = status;
  }
}

/**
 * Banner and header wording for a failed poll, by what actually went wrong.
 * `received` is true once the response body arrived: later errors come from
 * rendering, not from the network.
 */
export function describeFailure(error, received) {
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

// ---------- status history ----------

/**
 * How a status-history row reads. A row whose status did not change (offline →
 * offline) is a change of reason only; it is shown as the status once.
 */
export function historyChange(change) {
  const label = (status) => STATUS_LABEL[status] ?? status;
  return {
    reasonOnly: change.from_status === change.to_status,
    fromLabel: label(change.from_status),
    toLabel: label(change.to_status),
  };
}

// ---------- chart ----------

const ms = (t) => (t instanceof Date ? t.getTime() : new Date(t).getTime());

/** A rounded-up axis maximum: 1, 2 or 5 times a power of ten. */
export function niceMax(value) {
  if (!(value > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 5, 10]) {
    if (value <= step * power) return step * power;
  }
  return 10 * power;
}

/** Time label suited to the span shown: clock time within two days, else month/day. */
export function timeLabel(t, spanMs) {
  const d = new Date(t);
  if (spanMs <= 2 * 86400e3) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

/** Which bucket the hover readout is about: "14:05–14:10", "3/4 14:00–15:00" or "3/4". */
export function bucketLabel(t, bucketS, spanMs) {
  const d = new Date(t);
  const day = `${d.getMonth() + 1}/${d.getDate()}`;
  if (bucketS >= 86400) return day;
  const at = (date) => `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const range = `${at(d)}–${at(new Date(t + bucketS * 1000))}`;
  return spanMs > 86400e3 ? `${day} ${range}` : range;
}

/**
 * The y-axis maximum. `yMax` fixed (100 for percentages) wins; otherwise the
 * rounded data maximum, or `emptyMax` when nothing is above zero. A tiny
 * maximum can format identically at 0, half and full ("1 / 1 / 0"); the scale
 * is widened until the three labels differ.
 */
export function chartYMax({ series, yMax, emptyMax = 1, format = (v) => String(Math.round(v)) }) {
  if (yMax !== undefined) return yMax;
  let top = 0;
  for (const s of series) {
    for (const p of s.points) top = Math.max(top, (s.band ? p.max : p.avg) ?? 0);
  }
  let max = niceMax(top > 0 ? top : emptyMax);
  for (let i = 0; i < 6 && new Set([max, max / 2, 0].map((v) => format(v))).size < 3; i += 1) {
    max = niceMax(max * 1.5);
  }
  return max;
}

/**
 * Where a point sits on the time axis (ms): the middle of its bucket, kept
 * inside [start, end]. The newest bucket is still filling, so its middle can
 * lie past `end`; unclamped that point was drawn outside the plot and clipped
 * away. The inset keeps the line's own width from being cut at the edge.
 */
export function bucketCentre(t, { start, end, bucketS }) {
  const from = ms(start);
  const to = ms(end);
  const inset = Math.max(1, to - from) * 0.003;
  return Math.min(Math.max(ms(t) + (bucketS * 1000) / 2, from + inset), to - inset);
}

/** Labels under the time axis: `ticks + 1` evenly spaced times. */
export function xTickLabels(start, end, ticks = 4) {
  const from = ms(start);
  const span = Math.max(1, ms(end) - from);
  return Array.from({ length: ticks + 1 }, (_, i) => timeLabel(from + (span * i) / ticks, span));
}

/**
 * Spans where the device had one of `statuses`, from status-history changes
 * (newest first, as the API returns them), clipped to [start, end]. Rows that
 * only changed the reason (same status before and after) do not split a span.
 */
export function statusSpans(changes, start, end, statuses = ["offline"]) {
  const from = ms(start);
  const to = ms(end);
  const ordered = [...changes].sort((a, b) => ms(a.changed_at) - ms(b.changed_at));
  const spans = [];
  // Status at `from`: the target of the last change before it, else the
  // source of the first change after it.
  let current = null;
  for (const change of ordered) {
    if (ms(change.changed_at) <= from) current = change.to_status;
  }
  if (current === null && ordered.length) current = ordered[0].from_status;

  let since = from;
  for (const change of ordered) {
    const at = ms(change.changed_at);
    if (at <= from) continue;
    if (at >= to) break;
    if (change.from_status === change.to_status) continue;
    if (statuses.includes(current)) spans.push({ from: since, to: at, status: current });
    current = change.to_status;
    since = at;
  }
  if (statuses.includes(current)) spans.push({ from: since, to, status: current });
  return spans;
}

// ---------- settings form ----------

export const FIELD_LABEL = {
  name: "名稱",
  lan_ip: "區網 IP",
  tailscale_address: "Tailscale 位址",
  mac_address: "MAC 位址",
  wol_broadcast: "WOL 廣播位址",
  probe_port: "探測埠",
  rdp_port: "RDP 埠",
  network_location: "網路位置",
};

/**
 * A port field's text as a number, null when left empty ("not set"), or
 * undefined when what was typed is not a port. Full-width digits ("２２")
 * count as digits.
 */
export function parsePort(text) {
  const value = String(text)
    .trim()
    .replace(/[０-９]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0xfee0));
  if (value === "") return null;
  if (!/^\d+$/.test(value)) return undefined;
  const number = Number(value);
  return number >= 1 && number <= 65535 ? number : undefined;
}

/** Turn an error body (FastAPI: a string, or a list of validation items) into sentences for the form. */
export function errorMessages(status, body) {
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

// ---------- audit trail ----------

/** "agent:DESKTOP" → "Agent · DESKTOP"; people (e-mail addresses) stay as they are. */
export function actorLabel(actor) {
  const prefix = "agent:";
  if (typeof actor === "string" && actor.startsWith(prefix) && actor.length > prefix.length) {
    return `Agent · ${actor.slice(prefix.length)}`;
  }
  return actor;
}

/** Entries from both lists, one per id, newest (highest id) first. `incoming` wins on a clash. */
export function mergeAudit(existing, incoming) {
  const byId = new Map();
  for (const entry of [...existing, ...incoming]) byId.set(entry.id, entry);
  return [...byId.values()].sort((a, b) => b.id - a.id);
}

export const AUDIT_EMPTY = { entries: [], hasMore: false, nextBefore: null };

/**
 * The audit list after a page arrived. `page` is the API body.
 * - "more": the next older page, appended; its cursor replaces ours.
 * - "first": a reload of the newest page, merged by id so older pages already
 *   loaded stay. If entries older than that page are loaded, our cursor is
 *   still the right one; otherwise the page's own cursor applies.
 */
export function applyAuditPage(state, page, mode) {
  const entries = mergeAudit(state.entries, page.entries);
  const incoming = { hasMore: Boolean(page.has_more), nextBefore: page.next_before ?? null };
  if (mode === "first" && state.entries.length > 0) {
    const pageOldest = page.entries.length ? page.entries[page.entries.length - 1].id : Infinity;
    const loadedOldest = state.entries[state.entries.length - 1].id;
    if (loadedOldest < pageOldest) return { entries, hasMore: state.hasMore, nextBefore: state.nextBefore };
  }
  return { entries, ...incoming };
}
