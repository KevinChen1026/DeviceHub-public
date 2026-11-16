// Small SVG line charts for metric history (plan 7.3, 12.3).
//
// Input is the bucketed series from /api/devices/{id}/metrics. A bucket whose
// value is null is a gap: the line stops there and starts again after it, it
// is never drawn down to zero (plan 4.2). Spans the device was offline can be
// shaded behind the lines.
//
// The SVG is stretched to its box (preserveAspectRatio="none") with
// non-scaling strokes, so it fills any width; text stays in HTML so it is not
// stretched with it.

import { el } from "./core.js";

const SVG_NS = "http://www.w3.org/2000/svg";
// Internal coordinate width. Height is the chart's pixel height.
const VIEW_W = 1000;

function svg(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

const ms = (t) => (t instanceof Date ? t.getTime() : new Date(t).getTime());

/** Runs of consecutive points that have a value. */
function segments(points, key) {
  const runs = [];
  let run = [];
  for (const point of points) {
    if (point[key] === null || point[key] === undefined) {
      if (run.length) runs.push(run);
      run = [];
    } else {
      run.push(point);
    }
  }
  if (run.length) runs.push(run);
  return runs;
}

/** A rounded-up axis maximum: 1, 2 or 5 times a power of ten. */
export function niceMax(value) {
  if (!(value > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 5, 10]) {
    if (value <= step * power) return step * power;
  }
  return 10 * power;
}

function pad(n) {
  return String(n).padStart(2, "0");
}

/** Time label suited to the span shown: clock time within two days, else month/day. */
export function timeLabel(t, spanMs) {
  const d = new Date(t);
  if (spanMs <= 2 * 86400e3) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

/** Which bucket the hover readout is about: "14:05–14:10", "3/4 14:00–15:00" or "3/4". */
function bucketLabel(t, bucketS, spanMs) {
  const d = new Date(t);
  const day = `${d.getMonth() + 1}/${d.getDate()}`;
  if (bucketS >= 86400) return day;
  const clock = (at) => `${pad(at.getHours())}:${pad(at.getMinutes())}`;
  const range = `${clock(d)}–${clock(new Date(t + bucketS * 1000))}`;
  return spanMs > 86400e3 ? `${day} ${range}` : range;
}

/**
 * Spans where the device had one of `statuses`, from status-history changes
 * (newest first, as the API returns them), clipped to [start, end].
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
    if (statuses.includes(current)) spans.push({ from: since, to: at, status: current });
    current = change.to_status;
    since = at;
  }
  if (statuses.includes(current)) spans.push({ from: since, to, status: current });
  return spans;
}

/**
 * A line chart.
 *
 * options:
 *   start, end     time domain (Date, ISO string or ms)
 *   bucketS        bucket width in seconds; points sit in the middle of their bucket
 *   series         [{ label, color, points: [{t, avg, min, max}], band }]
 *                  band: also shade between min and max
 *   yMax           fixed axis maximum (100 for percentages); default: rounded data max
 *   emptyMax       axis maximum when there is nothing above zero to scale to (default 1)
 *   format         value -> text, for the axis and the hover readout
 *   shaded         [{ from, to }] spans drawn behind the lines (offline)
 *   height         pixel height of the plot (default 220)
 *   compact        no axes, no hover: a sparkline
 *   label          accessible description of the whole chart
 */
export function lineChart(options) {
  const {
    series,
    bucketS,
    format = (v) => String(Math.round(v)),
    shaded = [],
    height = 220,
    compact = false,
    label = "",
  } = options;
  const start = ms(options.start);
  const end = ms(options.end);
  const span = Math.max(1, end - start);
  const half = (bucketS * 1000) / 2;

  let yMax = options.yMax;
  if (yMax === undefined) {
    let top = 0;
    for (const s of series) {
      for (const p of s.points) top = Math.max(top, (s.band ? p.max : p.avg) ?? 0);
    }
    // Nothing above zero (no data, or all zero): a made-up range that reads
    // sensibly in the chart's own unit, not a 1 that formats like its half.
    yMax = niceMax(top > 0 ? top : (options.emptyMax ?? 1));
    // A tiny maximum can format identically at 0, half and full ("1 / 1 / 0");
    // widen the scale until the three labels differ.
    for (let i = 0; i < 6 && new Set([yMax, yMax / 2, 0].map((v) => format(v))).size < 3; i += 1) {
      yMax = niceMax(yMax * 1.5);
    }
  }

  // Where a point sits: the middle of its bucket, kept inside the plot. The
  // newest bucket is still filling, so its middle can lie past `end`; unclamped
  // that point was drawn outside the plot and clipped away. The inset keeps the
  // line's own width from being cut at the edge.
  const inset = span * 0.003;
  const centre = (t) => Math.min(Math.max(ms(t) + half, start + inset), end - inset);
  const x = (t) => ((centre(t) - start) / span) * VIEW_W;
  // Keep a pixel of room at both edges so 0 and the maximum are not clipped.
  const y = (v) => 1 + (1 - Math.min(Math.max(v / yMax, 0), 1)) * (height - 2);
  // A lone point between two gaps still needs a visible mark.
  const lone = (VIEW_W * Math.max(half, span / 400)) / span;

  const plot = svg("svg", {
    viewBox: `0 0 ${VIEW_W} ${height}`,
    preserveAspectRatio: "none",
    width: "100%",
    height,
    "aria-hidden": "true",
  });

  for (const s of shaded) {
    const left = ((Math.max(ms(s.from), start) - start) / span) * VIEW_W;
    const right = ((Math.min(ms(s.to), end) - start) / span) * VIEW_W;
    if (right > left) {
      plot.append(svg("rect", { x: left, y: 0, width: right - left, height, class: "chart-shade" }));
    }
  }

  if (!compact) {
    for (const v of [yMax, yMax / 2]) {
      plot.append(svg("line", { x1: 0, x2: VIEW_W, y1: y(v), y2: y(v), class: "chart-grid" }));
    }
    plot.append(svg("line", { x1: 0, x2: VIEW_W, y1: y(0), y2: y(0), class: "chart-base" }));
  }

  for (const s of series) {
    if (s.band) {
      for (const run of segments(s.points, "max")) {
        const top = run.map((p) => `${x(p.t)},${y(p.max)}`);
        const bottom = run.map((p) => `${x(p.t)},${y(p.min)}`).reverse();
        plot.append(
          svg("polygon", { points: [...top, ...bottom].join(" "), fill: s.color, class: "chart-band" }),
        );
      }
    }
    for (const run of segments(s.points, "avg")) {
      let coords = run.map((p) => [x(p.t), y(p.avg)]);
      if (coords.length === 1) {
        const [cx, cy] = coords[0];
        coords = [
          [cx - lone, cy],
          [cx + lone, cy],
        ];
      }
      plot.append(
        svg("polyline", {
          points: coords.map((c) => c.join(",")).join(" "),
          stroke: s.color,
          class: "chart-line",
        }),
      );
    }
  }

  const area = el("div", { className: "chart-area" }, plot);
  area.style.height = `${height}px`;

  if (compact) {
    const node = el("div", { className: "chart is-compact" }, area);
    if (label) {
      node.setAttribute("role", "img");
      node.setAttribute("aria-label", label);
    }
    return node;
  }

  const yAxis = el(
    "div",
    { className: "chart-y num" },
    el("span", {}, format(yMax)),
    el("span", {}, format(yMax / 2)),
    el("span", {}, format(0)),
  );
  yAxis.style.height = `${height}px`;

  const ticks = 4;
  const xAxis = el("div", { className: "chart-x num" });
  for (let i = 0; i <= ticks; i += 1) {
    xAxis.append(el("span", {}, timeLabel(start + (span * i) / ticks, span)));
  }

  attachHover(area, { series, start, span, centre, format, bucketS });

  const node = el("div", { className: "chart" }, yAxis, el("div", { className: "chart-main" }, area, xAxis));
  if (label) {
    node.setAttribute("role", "img");
    node.setAttribute("aria-label", label);
  }
  return node;
}

/** Vertical guide and a readout of every series at the bucket under the pointer. */
function attachHover(area, { series, start, span, centre, format, bucketS }) {
  const guide = el("div", { className: "chart-guide", hidden: true });
  const tip = el("div", { className: "chart-tip", hidden: true });
  area.append(guide, tip);
  const times = (series[0]?.points ?? []).map((p) => ms(p.t));
  if (!times.length) return;

  function hide() {
    guide.hidden = true;
    tip.hidden = true;
  }

  area.addEventListener("pointerleave", hide);
  area.addEventListener("pointermove", (event) => {
    const box = area.getBoundingClientRect();
    const ratio = (event.clientX - box.left) / box.width;
    const at = start + ratio * span;
    let index = 0;
    for (let i = 1; i < times.length; i += 1) {
      if (Math.abs(centre(times[i]) - at) < Math.abs(centre(times[index]) - at)) index = i;
    }
    const t = times[index];
    const left = ((centre(t) - start) / span) * box.width;

    const rows = series.map((s) => {
      const value = s.points[index]?.avg;
      return el(
        "div",
        { className: "chart-tip-row" },
        el("span", { className: "chart-key" }),
        el("span", {}, s.label),
        el("span", { className: "num" }, value === null || value === undefined ? "無資料" : format(value)),
      );
    });
    rows.forEach((row, i) => {
      row.firstChild.style.background = series[i].color;
    });
    tip.replaceChildren(
      el("div", { className: "chart-tip-time num" }, bucketLabel(t, bucketS, span)),
      ...rows,
    );

    guide.hidden = false;
    tip.hidden = false;
    guide.style.left = `${left}px`;
    // Keep the readout inside the chart: flip it to the left past the middle.
    tip.style.left = left > box.width / 2 ? "" : `${left + 10}px`;
    tip.style.right = left > box.width / 2 ? `${box.width - left + 10}px` : "";
  });
}

/** Colour swatch and name, for a legend above a chart. */
export function legend(items) {
  return el(
    "div",
    { className: "chart-legend" },
    ...items.map(({ label, color, shaded }) => {
      const key = el("span", { className: shaded ? "chart-key is-shade" : "chart-key" });
      if (color) key.style.background = color;
      return el("span", {}, key, label);
    }),
  );
}
