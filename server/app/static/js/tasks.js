// Task list (plan 12.6): every remote operation and how it ended, newest first.

import { ACTION_LABEL, TASK_ACTIVE, el, formatDateTime, setText, startPolling, syncChildren, taskPill } from "./core.js";
import { taskResultText } from "./pure.js";

const tbody = document.getElementById("tasks");
const table = document.getElementById("task-table");
const empty = document.getElementById("empty");
const summary = document.getElementById("summary");

const SOURCE_LABEL = { web: "網頁", discord: "Discord", scheduler: "排程" };

function row(task) {
  return el(
    "tr",
    {},
    el("td", { className: "num muted" }, formatDateTime(task.requested_at, true)),
    el("td", {}, el("a", { href: `/devices/${task.device_id}` }, task.device_name ?? `#${task.device_id}`)),
    el("td", {}, ACTION_LABEL[task.action] ?? task.action),
    el("td", {}, taskPill(task.status)),
    el("td", { className: "muted" }, taskResultText(task)),
    el("td", { className: "muted" }, `${SOURCE_LABEL[task.source] ?? task.source} · ${task.requested_by}`),
  );
}

startPolling(
  ({ tasks }) => {
    const running = tasks.filter((task) => TASK_ACTIVE.has(task.status)).length;
    setText(summary, tasks.length === 0 ? "沒有任務" : `最近 ${tasks.length} 筆${running ? ` · ${running} 筆進行中` : ""}`);
    empty.hidden = tasks.length > 0;
    table.hidden = tasks.length === 0;
    syncChildren(tbody, ...tasks.map(row));
  },
  { url: "/api/tasks?limit=100" },
);
