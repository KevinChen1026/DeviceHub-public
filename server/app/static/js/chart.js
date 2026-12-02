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
import {
  bucketCentre,
  bucketLabel,
  chartYMax,
  nearestBucket,
  niceMax,
  statusSpans,
  timeLabel,
  xTickLabels,
} from "./pure.js";

// Scales and clamping live in pure.js (unit-tested); re-exported for the pages.
export { niceMax, statusSpans, timeLabel };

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

  const yMax = chartYMax({ series, yMax: options.yMax, emptyMax: options.emptyMax, format });

  // Where a point sits: the middle of its bucket, kept inside the plot.
  const centre = (t) => bucketCentre(t, { start, end, bucketS });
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

  const xAxis = el("div", { className: "chart-x num" });
  for (const text of xTickLabels(start, end)) xAxis.append(el("span", {}, text));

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
    if (shown && shown.area === area) shown = null;
  }

  function show(event) {
    const box = area.getBoundingClientRect();
    const ratio = (event.clientX - box.left) / box.width;
    const at = start + ratio * span;
    const index = nearestBucket(times, at, centre);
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

    // Only one readout at a time: a touch leaves it up until the next touch elsewhere.
    if (shown && shown.area !== area) shown.hide();
    shown = { area, hide };
  }

  // A tap on a touch screen sends pointerdown and pointerup but no pointermove,
  // so the readout also opens on pointerdown. A touch ends with pointerleave
  // right after the finger lifts, which must not close the readout it just
  // opened; the mouse still closes it when it leaves. Horizontal drags scrub
  // (touch-action: pan-y in the CSS); when the browser takes a gesture over
  // for scrolling it sends pointercancel instead of pointerleave.
  area.addEventListener("pointerdown", show);
  area.addEventListener("pointermove", show);
  area.addEventListener("pointerleave", (event) => {
    if (event.pointerType !== "touch") hide();
  });
  area.addEventListener("pointercancel", hide);
}

// The chart whose readout is open, so a touch anywhere else can close it. One
// listener for all charts: charts are rebuilt on every refresh, a listener per
// chart would pile up.
let shown = null;
if (typeof document !== "undefined") {
  document.addEventListener("pointerdown", (event) => {
    if (shown && !shown.area.contains(event.target)) shown.hide();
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
