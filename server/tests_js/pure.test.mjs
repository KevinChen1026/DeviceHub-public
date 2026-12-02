// Unit tests for the DOM-free logic in static/js/pure.js. Run: node --test server/tests_js/*.test.mjs
// (needs Node 18+). Dates are built from local-time parts so the tests do not depend on the time zone.

import assert from "node:assert/strict";
import { beforeEach, describe, test } from "node:test";

import {
  AUDIT_EMPTY,
  HttpError,
  PowerRequestError,
  SHUTDOWN_BLOCKED_TEXT,
  SHUTDOWN_HINT,
  TASK_ACTIVE,
  UNSURE_CANCEL_MS,
  abortLabel,
  actorLabel,
  applyAuditPage,
  bucketCentre,
  bucketLabel,
  chartYMax,
  clock,
  dayClock,
  describeFailure,
  errorMessages,
  fileSize,
  formatAge,
  formatBytes,
  formatDateTime,
  formatRate,
  historyChange,
  mergeAudit,
  nearestBucket,
  niceMax,
  noteServerTime,
  parsePort,
  powerBusy,
  powerFailureNote,
  powerFields,
  powerOutcomeUnknown,
  ramPercent,
  resetServerTime,
  secondsSince,
  secondsUntil,
  serverNow,
  shutdownText,
  shutdownUnsure,
  statusSpans,
  taskActive,
  taskResultText,
  taskSeconds,
  timeLabel,
  trendButtonsCurrent,
  waitedSeconds,
  xTickLabels,
} from "../app/static/js/pure.js";

const local = (y, mo, d, h = 0, mi = 0, s = 0) => new Date(y, mo - 1, d, h, mi, s).toISOString();

describe("parsePort", () => {
  test("plain, trimmed and full-width digits", () => {
    assert.equal(parsePort("22"), 22);
    assert.equal(parsePort("  3389 "), 3389);
    assert.equal(parsePort("２２"), 22);
  });
  test("empty means not set", () => {
    assert.equal(parsePort(""), null);
    assert.equal(parsePort("   "), null);
  });
  test("range boundaries", () => {
    assert.equal(parsePort("1"), 1);
    assert.equal(parsePort("65535"), 65535);
    assert.equal(parsePort("0"), undefined);
    assert.equal(parsePort("65536"), undefined);
    assert.equal(parsePort("70000"), undefined);
  });
  test("not a number", () => {
    for (const text of ["abc", "22a", "-1", "2.5", "1e3", "２２x"]) assert.equal(parsePort(text), undefined, text);
  });
});

describe("errorMessages", () => {
  test("a string detail (409 duplicate name) is shown as is", () => {
    const detail = "已經有同名的設備「DESKTOP」（名稱不分大小寫）";
    assert.deepEqual(errorMessages(409, { detail }), [detail]);
  });
  test("a validation item (422 invisible characters) gets no doubled label", () => {
    const body = { detail: [{ loc: ["body", "name"], msg: "Value error, 名稱不能包含換行", type: "value_error" }] };
    assert.deepEqual(errorMessages(422, body), ["名稱不能包含換行"]);
  });
  test("a message without the label gets it prefixed", () => {
    const body = { detail: [{ loc: ["body", "lan_ip"], msg: "Value error, 格式不正確", type: "value_error" }] };
    assert.deepEqual(errorMessages(422, body), ["區網 IP：格式不正確"]);
  });
  test("a bad number in a port field", () => {
    const body = { detail: [{ loc: ["body", "probe_port"], msg: "x", type: "less_than_equal" }] };
    assert.deepEqual(errorMessages(422, body), ["探測埠需為 1–65535 的數字"]);
  });
  test("no usable body", () => {
    assert.deepEqual(errorMessages(500, null), ["儲存失敗（HTTP 500）"]);
  });
});

describe("server clock and dates", () => {
  beforeEach(() => resetServerTime());

  test("serverNow follows the server, not the local clock", () => {
    const realNow = Date.now;
    let localTime = 1_000_000;
    Date.now = () => localTime;
    try {
      noteServerTime(new Date(5_000_000).toISOString());
      localTime += 2000;
      assert.equal(serverNow(), 5_002_000);
      // A bad header leaves the anchor alone.
      noteServerTime("not a date");
      noteServerTime(null);
      assert.equal(serverNow(), 5_002_000);
    } finally {
      Date.now = realNow;
    }
  });

  test("secondsSince is never negative and null without a timestamp", () => {
    noteServerTime(local(2026, 11, 16, 12, 0, 0));
    assert.equal(secondsSince(null), null);
    assert.equal(Math.round(secondsSince(local(2026, 11, 16, 11, 59, 30))), 30);
    assert.equal(secondsSince(local(2026, 11, 16, 12, 5, 0)), 0);
  });

  test("clock pads and optionally shows seconds", () => {
    assert.equal(clock(local(2026, 1, 2, 8, 5, 9)), "08:05");
    assert.equal(clock(local(2026, 1, 2, 8, 5, 9), true), "08:05:09");
  });

  test("the year is shown only when it differs from the server's year", () => {
    noteServerTime(local(2026, 11, 16, 12, 0, 0));
    assert.equal(formatDateTime(local(2026, 11, 2, 8, 10)), "11/2 08:10");
    assert.equal(formatDateTime(local(2025, 11, 12, 8, 10)), "2025/11/12 08:10");
    assert.equal(formatDateTime(local(2026, 1, 3, 23, 59, 7), true), "1/3 23:59:07");
  });

  test("dayClock: today, yesterday, then dated", () => {
    noteServerTime(local(2026, 11, 16, 0, 30));
    assert.equal(dayClock(local(2026, 11, 16, 0, 5)), "今天 00:05");
    assert.equal(dayClock(local(2026, 11, 15, 23, 55)), "昨天 23:55");
    assert.equal(dayClock(local(2026, 11, 14, 23, 55)), "11/14 23:55");
    assert.equal(dayClock(local(2025, 11, 15, 23, 55)), "2025/11/15 23:55");
  });
});

describe("number formatting", () => {
  test("formatAge steps", () => {
    assert.equal(formatAge(null), "—");
    assert.equal(formatAge(-3), "0 秒前");
    assert.equal(formatAge(59.4), "59 秒前");
    assert.equal(formatAge(60), "1 分鐘前");
    assert.equal(formatAge(3599), "59 分鐘前");
    assert.equal(formatAge(3600), "1 小時前");
    assert.equal(formatAge(86400 * 3), "3 天前");
  });
  test("formatBytes and formatRate use decimal units", () => {
    assert.equal(formatBytes(null), "—");
    assert.equal(formatBytes(999), "999 B");
    assert.equal(formatBytes(1500), "1.5 KB");
    assert.equal(formatBytes(684_000_000), "684 MB");
    assert.equal(formatRate(undefined), "—");
    assert.equal(formatRate(12_400_000), "12 MB/s");
    assert.equal(formatRate(5_400_000), "5.4 MB/s");
  });
  test("fileSize uses binary units for the installer", () => {
    assert.equal(fileSize(null), "—");
    assert.equal(fileSize(512 * 1024), "512 KB");
    assert.equal(fileSize(31_457_280), "30.0 MB");
  });
  test("ramPercent", () => {
    assert.equal(ramPercent({ ram_used_bytes: null, ram_total_bytes: 8 }), null);
    assert.equal(ramPercent({ ram_used_bytes: 4, ram_total_bytes: 0 }), null);
    assert.equal(ramPercent({ ram_used_bytes: 0, ram_total_bytes: 8 }), 0);
    assert.equal(ramPercent({ ram_used_bytes: 6, ram_total_bytes: 8 }), 75);
  });
  test("taskSeconds", () => {
    assert.equal(taskSeconds({ started_at: "2026-01-01T00:00:00Z", completed_at: null }), null);
    assert.equal(taskSeconds({ started_at: "2026-01-01T00:00:00Z", completed_at: "2026-01-01T00:00:12.6Z" }), 13);
    assert.equal(taskSeconds({ started_at: "2026-01-01T00:00:10Z", completed_at: "2026-01-01T00:00:00Z" }), 0);
  });
});

describe("describeFailure", () => {
  test("401/403 say not logged in; other HTTP errors say the server answered badly", () => {
    assert.equal(describeFailure(new HttpError(401), false).label, "未登入或無權限");
    assert.equal(describeFailure(new HttpError(403), true).label, "未登入或無權限");
    const bad = describeFailure(new HttpError(502), false);
    assert.equal(bad.label, "伺服器回應異常");
    assert.match(bad.text, /HTTP 502/);
  });
  test("network errors before the body arrived are connection problems", () => {
    const down = describeFailure(new TypeError("Failed to fetch"), false);
    assert.equal(down.label, "無法連線到伺服器");
    assert.match(down.text, /網路連不上/);
    const slow = describeFailure(Object.assign(new Error("t"), { name: "TimeoutError" }), false);
    assert.match(slow.text, /等待逾時/);
    assert.match(describeFailure(Object.assign(new Error("a"), { name: "AbortError" }), false).text, /等待逾時/);
  });
  test("the same errors after the body arrived are rendering failures", () => {
    const failure = describeFailure(new TypeError("x is undefined"), true);
    assert.equal(failure.label, "資料處理失敗");
    assert.match(failure.text, /x is undefined/);
  });
});

describe("historyChange", () => {
  test("a real change", () => {
    assert.deepEqual(historyChange({ from_status: "online", to_status: "offline" }), {
      reasonOnly: false,
      fromLabel: "在線",
      toLabel: "離線",
    });
  });
  test("a reason-only row", () => {
    for (const status of ["offline", "partial", "unknown"]) {
      assert.equal(historyChange({ from_status: status, to_status: status }).reasonOnly, true, status);
    }
  });
  test("an unknown status keeps its raw name", () => {
    assert.equal(historyChange({ from_status: "x", to_status: "y" }).toLabel, "y");
  });
});

describe("statusSpans", () => {
  const at = (h, m = 0) => local(2026, 11, 16, h, m);
  const ms = (iso) => new Date(iso).getTime();
  const change = (from_status, to_status, when, reason = null) => ({ from_status, to_status, reason, changed_at: when });

  test("an offline stretch inside the window (input newest first)", () => {
    const changes = [change("offline", "online", at(10)), change("online", "offline", at(8))];
    assert.deepEqual(statusSpans(changes, at(6), at(12)), [{ from: ms(at(8)), to: ms(at(10)), status: "offline" }]);
  });
  test("still offline at the end runs to the window end", () => {
    const spans = statusSpans([change("online", "offline", at(8))], at(6), at(12));
    assert.deepEqual(spans, [{ from: ms(at(8)), to: ms(at(12)), status: "offline" }]);
  });
  test("offline since before the window starts at its start", () => {
    const spans = statusSpans([change("online", "offline", at(2))], at(6), at(12));
    assert.deepEqual(spans, [{ from: ms(at(6)), to: ms(at(12)), status: "offline" }]);
  });
  test("a reason-only row does not split an offline span", () => {
    const changes = [
      change("offline", "offline", at(9), "no_heartbeat"),
      change("online", "offline", at(8), "unreachable"),
    ];
    assert.deepEqual(statusSpans(changes, at(6), at(12)), [{ from: ms(at(8)), to: ms(at(12)), status: "offline" }]);
  });
  test("no changes at all: no spans", () => {
    assert.deepEqual(statusSpans([], at(6), at(12)), []);
  });
});

describe("chart scale", () => {
  const points = (...avgs) => avgs.map((avg, i) => ({ t: i * 60_000, avg, min: avg, max: avg }));

  test("niceMax rounds up to 1, 2, 5 times a power of ten", () => {
    assert.equal(niceMax(0), 1);
    assert.equal(niceMax(-4), 1);
    assert.equal(niceMax(NaN), 1);
    assert.equal(niceMax(1), 1);
    assert.equal(niceMax(1.1), 2);
    assert.equal(niceMax(3), 5);
    assert.equal(niceMax(5.1), 10);
    assert.equal(niceMax(730), 1000);
  });

  test("a fixed yMax wins", () => {
    assert.equal(chartYMax({ series: [{ points: points(3) }], yMax: 100 }), 100);
  });

  test("an empty series still gets distinct tick labels", () => {
    const format = (v) => String(Math.round(v));
    const max = chartYMax({ series: [{ points: points(null, null) }], format });
    assert.equal(new Set([max, max / 2, 0].map(format)).size, 3, `max=${max}`);
  });

  test("emptyMax is the scale when nothing is above zero", () => {
    assert.equal(chartYMax({ series: [{ points: points(0, 0) }], emptyMax: 100 }), 100);
  });

  test("a band series scales to its max, a plain one to its avg", () => {
    const pts = [{ t: 0, avg: 3, min: 0, max: 40 }];
    assert.equal(chartYMax({ series: [{ points: pts, band: true }] }), 50);
    assert.equal(chartYMax({ series: [{ points: pts }] }), 5);
  });

  test("tiny rates are widened until 0, half and full read differently", () => {
    const format = (v) => (v < 1 ? "<1" : String(Math.round(v)));
    const max = chartYMax({ series: [{ points: points(0.4) }], format });
    assert.equal(new Set([max, max / 2, 0].map(format)).size, 3);
  });
});

describe("bucketCentre (x-domain clamping)", () => {
  const start = Date.UTC(2026, 10, 16, 0, 0);
  const end = start + 3600e3;
  const options = { start, end, bucketS: 300 };

  test("a normal bucket sits in its middle", () => {
    assert.equal(bucketCentre(start + 1800e3, options), start + 1800e3 + 150e3);
  });
  test("the newest 1h bucket stays inside the domain", () => {
    // Its middle (end - 60 s + 150 s) lies past `end`.
    const c = bucketCentre(end - 60e3, options);
    assert.ok(c < end && c > end - 60e3, String(c - end));
  });
  test("a bucket before the start is pulled in, not left outside", () => {
    const c = bucketCentre(start - 3600e3, options);
    assert.ok(c > start && c < start + 60e3);
  });
  test("accepts Dates and ISO text", () => {
    const iso = new Date(start + 600e3).toISOString();
    const c = bucketCentre(iso, { start: new Date(start), end: new Date(end).toISOString(), bucketS: 300 });
    assert.equal(c, start + 750e3);
  });
});

describe("axis labels", () => {
  test("within two days: clock times, five of them", () => {
    const start = new Date(2026, 10, 16, 8, 0).getTime();
    assert.deepEqual(xTickLabels(start, start + 4 * 3600e3), ["08:00", "09:00", "10:00", "11:00", "12:00"]);
  });
  test("longer spans: month/day", () => {
    const start = new Date(2026, 10, 1).getTime();
    assert.deepEqual(xTickLabels(start, start + 8 * 86400e3, 2), ["11/1", "11/5", "11/9"]);
  });
  test("timeLabel switches at exactly two days", () => {
    const t = new Date(2026, 10, 16, 9, 5).getTime();
    assert.equal(timeLabel(t, 2 * 86400e3), "09:05");
    assert.equal(timeLabel(t, 2 * 86400e3 + 1), "11/16");
  });
  test("bucketLabel", () => {
    const t = new Date(2026, 2, 4, 14, 0).getTime();
    assert.equal(bucketLabel(t, 300, 3600e3), "14:00–14:05");
    assert.equal(bucketLabel(t, 3600, 3 * 86400e3), "3/4 14:00–15:00");
    assert.equal(bucketLabel(t, 86400, 30 * 86400e3), "3/4");
  });
});

describe("audit list", () => {
  const entry = (id, extra = {}) => ({ id, actor: "dev@example.com", action: "device_updated", subject: "X", ...extra });
  const page = (ids, nextBefore = null) => ({
    entries: ids.map((id) => entry(id)),
    has_more: nextBefore !== null,
    next_before: nextBefore,
  });
  const ids = (state) => state.entries.map((e) => e.id);

  test("actorLabel", () => {
    assert.equal(actorLabel("dev@example.com"), "dev@example.com");
    assert.equal(actorLabel("agent:DESKTOP"), "Agent · DESKTOP");
    assert.equal(actorLabel("agent:NAS: 2"), "Agent · NAS: 2");
    assert.equal(actorLabel("agent:"), "agent:");
  });

  test("mergeAudit: one per id, newest first, incoming wins", () => {
    const merged = mergeAudit([entry(5), entry(3)], [entry(6), entry(5, { detail: "new" })]);
    assert.deepEqual(
      merged.map((e) => e.id),
      [6, 5, 3],
    );
    assert.equal(merged[1].detail, "new");
  });

  test("the first page sets the cursor", () => {
    const state = applyAuditPage(AUDIT_EMPTY, page([5, 4, 3], 3), "first");
    assert.deepEqual(ids(state), [5, 4, 3]);
    assert.equal(state.hasMore, true);
    assert.equal(state.nextBefore, 3);
  });

  test("more appends and takes the new cursor; the end clears it", () => {
    let state = applyAuditPage(AUDIT_EMPTY, page([5, 4, 3], 3), "first");
    state = applyAuditPage(state, page([2, 1], null), "more");
    assert.deepEqual(ids(state), [5, 4, 3, 2, 1]);
    assert.equal(state.hasMore, false);
    assert.equal(state.nextBefore, null);
  });

  test("a reload keeps older pages already loaded and their cursor", () => {
    let state = applyAuditPage(AUDIT_EMPTY, page([5, 4, 3], 3), "first");
    state = applyAuditPage(state, page([2, 1], 1), "more");
    // Two new entries arrived; the newest page now holds 7, 6, 5.
    state = applyAuditPage(state, page([7, 6, 5], 5), "first");
    assert.deepEqual(ids(state), [7, 6, 5, 4, 3, 2, 1]);
    assert.equal(state.nextBefore, 1);
    assert.equal(state.hasMore, true);
  });

  test("a reload with nothing older loaded takes the page's own cursor", () => {
    let state = applyAuditPage(AUDIT_EMPTY, page([5, 4], 4), "first");
    state = applyAuditPage(state, page([7, 6, 5, 4, 3], 3), "first");
    assert.deepEqual(ids(state), [7, 6, 5, 4, 3]);
    assert.equal(state.nextBefore, 3);
  });

  test("a reload that returns an empty page keeps what is loaded", () => {
    const state = applyAuditPage(applyAuditPage(AUDIT_EMPTY, page([2, 1], null), "first"), page([], null), "first");
    assert.deepEqual(ids(state), [2, 1]);
  });
});

describe("settings form: power fields and error labels", () => {
  test("the SSH user is sent only while SSH is the control", () => {
    assert.deepEqual(powerFields("ssh", "kevin"), { power_control: "ssh", ssh_user: "kevin" });
    // A hidden field can still hold text typed before the control was switched off.
    assert.deepEqual(powerFields("none", "x".repeat(80)), { power_control: "none", ssh_user: null });
  });

  test("the power fields have Chinese labels", () => {
    const body = { detail: [{ loc: ["body", "ssh_user"], msg: "Value error, 格式不正確", type: "value_error" }] };
    assert.deepEqual(errorMessages(422, body), ["SSH 使用者：格式不正確"]);
  });

  test("pydantic's English length and choice errors are put in Chinese", () => {
    const long = { loc: ["body", "ssh_user"], msg: "String should have at most 64 characters", type: "string_too_long", ctx: { max_length: 64 } };
    const choice = { loc: ["body", "power_control"], msg: "Input should be 'none' or 'ssh'", type: "literal_error" };
    assert.deepEqual(errorMessages(422, { detail: [long, choice] }), [
      "SSH 使用者太長（最多 64 個字元）",
      "電源控制的值不正確",
    ]);
  });
});

describe("chartYMax with very small rates", () => {
  test("a rate far below 1 B/s still gets three different labels", () => {
    const format = (v) => `${Math.round(v)} B/s`;
    const max = chartYMax({ series: [{ points: [{ t: 0, avg: 0.005 }] }], format, emptyMax: 1000 });
    assert.equal(new Set([max, max / 2, 0].map(format)).size, 3, `max=${max}`);
  });
});

describe("power tasks", () => {
  const now = Date.parse("2026-12-02T10:00:00Z");
  const after = (seconds) => new Date(now + seconds * 1000).toISOString();
  const shutdown = (fields) => ({ id: 1, action: "shutdown", status: "running", phase: "countdown", phase_until: after(12), ...fields });
  const awaiting = (fields) => shutdown({ status: "awaiting_confirmation", phase: "blocked", phase_until: after(240), ...fields });

  test("active statuses", () => {
    assert.deepEqual([...TASK_ACTIVE].sort(), ["awaiting_confirmation", "pending", "running"]);
    assert.equal(taskActive(null), false);
    assert.equal(taskActive({ status: "awaiting_confirmation" }), true);
    assert.equal(taskActive({ status: "cancelled" }), false);
  });

  test("busy while any of the three has a task running or a request is out", () => {
    const done = [{ status: "succeeded" }, null, { status: "failed" }];
    assert.equal(powerBusy(done, false, false), false);
    assert.equal(powerBusy([done[0], { status: "running" }, null]), true);
    assert.equal(powerBusy([null, null, { status: "awaiting_confirmation" }]), true);
    // A request sent and not yet answered: every other button waits as well.
    assert.equal(powerBusy(done, false, true), true);
    assert.equal(powerBusy([], false, false, false, false, true), true);
  });

  test("secondsUntil rounds up and never goes below zero", () => {
    assert.equal(secondsUntil(after(12.2), now), 13);
    assert.equal(secondsUntil(after(-5), now), 0);
    assert.equal(secondsUntil(null, now), null);
  });

  test("a shutdown whose ssh timed out is unsure for 30 s only", () => {
    const timedOut = { status: "timeout", error_code: "ssh_timeout", completed_at: after(0) };
    assert.equal(shutdownUnsure(timedOut, now + UNSURE_CANCEL_MS - 1), true);
    assert.equal(shutdownUnsure(timedOut, now + UNSURE_CANCEL_MS), false);
    assert.equal(shutdownUnsure({ ...timedOut, error_code: "ssh_failed" }, now), false);
    assert.equal(shutdownUnsure({ ...timedOut, completed_at: null }, now), false);
    assert.equal(shutdownUnsure(null, now), false);
  });

  test("shutdown text per phase", () => {
    assert.equal(shutdownText(null, null, now), SHUTDOWN_HINT);
    assert.equal(shutdownText(shutdown(), null, now), "關機倒數中，還有 12 秒可以取消。");
    assert.equal(shutdownText(shutdown({ phase_until: after(-1) }), null, now), "已超過可取消時間，關機執行中…");
    assert.equal(shutdownText(shutdown({ phase: "waiting", phase_until: null }), null, now), "已超過可取消時間，等待設備關機…");
    assert.equal(shutdownText(shutdown({ phase: "forcing" }), null, now), "正在強制關機…");
    assert.equal(shutdownText(shutdown({ phase: null }), null, now), "正在送出關機指令…");
  });

  test("a finished shutdown is a record, not a line of text", () => {
    assert.equal(shutdownText({ status: "succeeded", phase: null }, null, now), null);
  });

  test("a note (the answer to a click) replaces the line while the task runs", () => {
    assert.equal(shutdownText(shutdown(), "已經來不及取消", now), "已經來不及取消");
    assert.equal(shutdownText(null, "無法關機：x", now), "無法關機：x");
  });

  test("awaiting confirmation: neutral wording, no claim that a program blocks it", () => {
    const text = shutdownText(awaiting(), null, now);
    assert.ok(text.startsWith(SHUTDOWN_BLOCKED_TEXT));
    assert.ok(text.endsWith(" 還有 240 秒可以決定。"));
    assert.ok(!text.includes("阻擋"));
    assert.ok(text.includes("倒數結束後設備仍在運作"));
  });

  test("awaiting confirmation keeps the warning and appends the note", () => {
    const text = shutdownText(awaiting(), "無法強制關機：HTTP 409", now);
    assert.ok(text.startsWith(SHUTDOWN_BLOCKED_TEXT));
    assert.ok(text.endsWith("還有 240 秒可以決定。 無法強制關機：HTTP 409"));
    // Without a deadline there is no countdown to show, but the note still follows.
    assert.equal(shutdownText(awaiting({ phase_until: null }), "x", now), `${SHUTDOWN_BLOCKED_TEXT} x`);
  });

  test("cancelling while awaiting reads as giving up", () => {
    assert.equal(abortLabel(shutdown(), false), "取消關機");
    assert.equal(abortLabel(awaiting(), false), "放棄關機");
    assert.equal(abortLabel(shutdown(), true), "取消中…");
    assert.equal(abortLabel(awaiting(), true), "放棄中…");
    assert.equal(abortLabel(null, false), "取消關機");
  });

  test("a refused request says why; a lost one says it is not known", () => {
    assert.equal(powerFailureNote("關機", new PowerRequestError("設備忙碌中", 409)), "無法關機：設備忙碌中");
    assert.equal(powerFailureNote("關機", new PowerRequestError("沒有收到回應")), "關機結果不明，正在確認");
    // A proxy's 5xx may hide a task the server did create.
    assert.equal(powerFailureNote("睡眠", new PowerRequestError("HTTP 502", 502)), "睡眠結果不明，正在確認");
    assert.equal(powerOutcomeUnknown(new PowerRequestError("x", 422)), false);
    assert.equal(powerOutcomeUnknown(new Error("signal timed out")), true);
  });

  test("the wait is shown only when the device had to change state", () => {
    const task = (success_reason) => ({
      status: "succeeded",
      success_reason,
      started_at: after(0),
      completed_at: after(42),
    });
    assert.equal(waitedSeconds(task("probe_port")), 42);
    assert.equal(waitedSeconds(task("probe_offline")), 42);
    assert.equal(waitedSeconds(task("already_online")), null);
    assert.equal(waitedSeconds(task("already_offline")), null);
    assert.equal(waitedSeconds({ ...task("probe_port"), status: "failed" }), null);
    assert.equal(waitedSeconds({ ...task("probe_port"), completed_at: null }), null);
  });

  test("task list: running tasks are described by what they do", () => {
    const run = (action, fields = {}) => ({ action, status: "running", ...fields });
    assert.equal(taskResultText(run("wol")), "等待設備上線…");
    assert.equal(taskResultText(run("sleep")), "睡眠指令處理中，等待設備離線…");
    assert.equal(taskResultText(run("shutdown", { phase: "countdown" })), "關機倒數中，可以到設備頁取消");
    assert.equal(taskResultText(run("shutdown", { phase: "waiting" })), "等待設備關機…");
    assert.equal(taskResultText(run("shutdown", { phase: "forcing" })), "正在強制關機…");
    assert.equal(taskResultText(run("shutdown", { phase: null })), "正在送出關機指令…");
    const asking = taskResultText(run("shutdown", { status: "awaiting_confirmation", phase: "blocked" }));
    assert.equal(asking, "倒數結束後設備仍在運作，請到設備頁決定");
  });

  test("task list: finished tasks show the result, with the wait only when there was one", () => {
    const done = (success_reason, completed) => ({
      action: "sleep",
      status: "succeeded",
      success_reason,
      result_message: "已進入睡眠",
      started_at: after(0),
      completed_at: after(completed),
    });
    assert.equal(taskResultText(done("probe_offline", 30)), "已進入睡眠（30 秒）");
    assert.equal(taskResultText(done("already_offline", 0)), "已進入睡眠");
    assert.equal(taskResultText({ action: "wol", status: "cancelled", result_message: null }), "");
  });
});

describe("trendButtonsCurrent", () => {
  const shown = [
    { id: "1", name: "DESKTOP" },
    { id: "2", name: "LAPTOP" },
  ];
  const devices = [
    { id: 1, name: "DESKTOP" },
    { id: 2, name: "LAPTOP" },
  ];

  test("same devices in the same order and with the same names", () => {
    assert.equal(trendButtonsCurrent(shown, devices), true);
    assert.equal(trendButtonsCurrent([], []), true);
  });

  test("a rename is not current: the button text must be rebuilt", () => {
    assert.equal(trendButtonsCurrent(shown, [devices[0], { id: 2, name: "LAPTOP-2" }]), false);
  });

  test("an added, removed or reordered device is not current", () => {
    assert.equal(trendButtonsCurrent(shown, [...devices, { id: 3, name: "NAS" }]), false);
    assert.equal(trendButtonsCurrent(shown, [devices[0]]), false);
    assert.equal(trendButtonsCurrent(shown, [devices[1], devices[0]]), false);
  });
});

describe("nearestBucket", () => {
  const times = [0, 100, 200, 300];
  const centre = (t) => t + 50;

  test("picks the bucket whose centre is closest", () => {
    assert.equal(nearestBucket(times, 40, centre), 0);
    assert.equal(nearestBucket(times, 130, centre), 1);
    assert.equal(nearestBucket(times, 249, centre), 2);
  });

  test("before the first and after the last bucket clamps to the ends", () => {
    assert.equal(nearestBucket(times, -500, centre), 0);
    assert.equal(nearestBucket(times, 9999, centre), 3);
  });

  test("a single bucket is always the answer", () => {
    assert.equal(nearestBucket([0], 123, centre), 0);
  });
});
