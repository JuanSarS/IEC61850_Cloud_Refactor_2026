import uPlot from "https://cdn.jsdelivr.net/npm/uplot@1.6.31/dist/uPlot.esm.js";

import { bogotaTimestamp, intervalQuality, medianStep, nsString, quickInterval } from "./selection.js";

const PALETTE = [
  "#0b6aa2",
  "#d97706",
  "#0f766e",
  "#9a3412",
  "#1d4ed8",
  "#b91c1c",
  "#7c3aed",
  "#0e7490",
  "#4d7c0f",
  "#c2410c",
];

function inferGroup(measurement, series) {
  if (series._groupName) {
    return series._groupName;
  }

  const field = series.field;
  const signal = series.tags?.signal;
  const unit = ({"mensajes/s":"messages/s","muestras/s":"samples/s"}[series.unit] || series.unit) || "source units";

  if (measurement === "Measurements") {
    if (field.startsWith("V_")) return `Three-Phase Voltage (${unit})`;
    if (field.startsWith("I_")) return `Three-Phase Current (${unit})`;
    if (field === "latency_ms") return "Signed Latency (ms)";
  }

  if (measurement === "ClarkeMeasurements") {
    if (field.endsWith("_v")) return `Clarke Voltage Components (${unit})`;
    if (field.endsWith("_i")) return `Clarke Current Components (${unit})`;
    if (field === "latency_ms") return "Signed Latency (ms)";
  }

  if (measurement === "HarmonicEstimation") {
    if (signal) return `Harmonics ${signal}`;
    return "Harmonics";
  }

  if (measurement === "Harmonics") {
    if (signal === "voltages") return "Harmonics Voltage";
    if (signal === "currents") return "Harmonics Current";
    if (signal) return `Harmonics ${signal}`;
    return "Harmonics";
  }

  if (measurement === "latency") return "Consumer Latency (ms)";
  if (measurement === "throughput") return `Processing Throughput (${unit})`;

  return "Series";
}

function seriesLabel(series) {
  if (series._label) {
    return series._label;
  }

  const tags = Object.entries(series.tags || {})
    .map(([k, v]) => `${k}=${v}`)
    .join(" ");
  return tags ? `${series.field} (${tags})` : series.field;
}

function alignGroup(seriesList, originEpoch = null, markGaps = false) {
  const allEpoch = new Set();
  for (const s of seriesList) {
    for (const epoch of s.epoch_us) {
      allEpoch.add(epoch);
    }
  }

  const originalEpoch = Array.from(allEpoch).sort((a, b) => a - b);
  const step = markGaps ? medianStep(originalEpoch) : null;
  const sortedEpoch = [];
  for (const epoch of originalEpoch) {
    const prev = sortedEpoch.at(-1);
    if (step && prev != null && epoch - prev > 1.5 * step) {
      sortedEpoch.push(Math.floor((epoch + prev) / 2)); // null separator, not a sample
    }
    sortedEpoch.push(epoch);
  }
  if (sortedEpoch.length === 0) {
    return {
      data: [[], ...seriesList.map(() => [])],
      labels: ["x", ...seriesList.map(seriesLabel)],
      epoch: [],
    };
  }

  const origin = originEpoch ?? sortedEpoch[0];
  const xRel = sortedEpoch.map((epoch) => epoch - origin);

  const indexByEpoch = new Map(sortedEpoch.map((value, idx) => [value, idx]));
  const yData = seriesList.map((series) => {
    const arr = new Array(sortedEpoch.length).fill(null);
    for (let i = 0; i < series.epoch_us.length; i += 1) {
      const idx = indexByEpoch.get(series.epoch_us[i]);
      if (idx !== undefined) {
        arr[idx] = series.values[i];
      }
    }
    return arr;
  });

  return {
    data: [xRel, ...yData],
    labels: ["x", ...seriesList.map(seriesLabel)],
    epoch: sortedEpoch,
    origin,
  };
}

const fmtEpochUs = bogotaTimestamp;

function addPanZoom(plot) {
  const over = plot.root.querySelector(".u-over");
  if (!over) return;

  let drag = null;
  const controller = new AbortController();
  const originalDestroy = plot.destroy.bind(plot);
  plot.destroy = () => { controller.abort(); originalDestroy(); };

  over.addEventListener("mousedown", (event) => {
    if (!event.shiftKey) return;
    drag = {
      x: event.clientX,
      min: plot.scales.x.min,
      max: plot.scales.x.max,
    };
    event.preventDefault();
  });

  window.addEventListener("mousemove", (event) => {
    if (!drag) return;
    const width = Math.max(1, plot.bbox.width);
    const deltaPx = event.clientX - drag.x;
    const span = drag.max - drag.min;
    const delta = (-deltaPx * span) / width;
    plot.setScale("x", {
      min: drag.min + delta,
      max: drag.max + delta,
    });
  }, {signal: controller.signal});

  window.addEventListener("mouseup", () => {
    drag = null;
  }, {signal: controller.signal});

  over.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      const width = Math.max(1, plot.bbox.width);
      const rect = over.getBoundingClientRect();
      const localX = event.clientX - rect.left;
      const ratio = localX / width;
      const min = plot.scales.x.min;
      const max = plot.scales.x.max;
      const span = max - min;
      const zoomFactor = event.deltaY < 0 ? 0.9 : 1.1;
      const newSpan = Math.max(10, span * zoomFactor);
      const center = min + span * ratio;
      plot.setScale("x", {
        min: center - newSpan * ratio,
        max: center + newSpan * (1 - ratio),
      });
    },
    { passive: false }
  );
}

function resetXScale(plot) {
  const x = Array.isArray(plot.data?.[0]) ? plot.data[0] : [];
  if (!x.length) return;

  plot.setScale("x", {
    min: x[0],
    max: x[x.length - 1],
  });
}

function fitYScaleToVisibleX(plot) {
  const xData = Array.isArray(plot.data?.[0]) ? plot.data[0] : [];
  if (!xData.length) return;

  const xMin = Number(plot.scales?.x?.min);
  const xMax = Number(plot.scales?.x?.max);
  const minX = Number.isFinite(xMin) ? xMin : xData[0];
  const maxX = Number.isFinite(xMax) ? xMax : xData[xData.length - 1];

  let minY = Number.POSITIVE_INFINITY;
  let maxY = Number.NEGATIVE_INFINITY;

  for (let s = 1; s < plot.data.length; s += 1) {
    const yData = plot.data[s];
    if (!Array.isArray(yData)) continue;

    for (let i = 0; i < yData.length; i += 1) {
      const x = xData[i];
      if (x == null || x < minX || x > maxX) continue;

      const value = yData[i];
      if (value == null) continue;

      const num = Number(value);
      if (!Number.isFinite(num)) continue;

      if (num < minY) minY = num;
      if (num > maxY) maxY = num;
    }
  }

  if (!Number.isFinite(minY) || !Number.isFinite(maxY)) return;

  const span = maxY - minY;
  const pad = span > 0 ? span * 0.08 : Math.max(1e-6, Math.abs(maxY) * 0.08 + 1e-6);

  plot.setScale("y", {
    min: minY - pad,
    max: maxY + pad,
  });
}

function setLegendVisible(plot, visible) {
  const legend = plot.root.querySelector(".u-legend");
  if (!legend) return;
  legend.style.display = visible ? "" : "none";
}

function formatCursorSummary(plot, idx, maxItems = 5) {
  const values = [];
  for (let i = 1; i < plot.series.length; i += 1) {
    const value = plot.data[i]?.[idx];
    if (value == null) continue;
    const num = Number(value);
    const pretty = Number.isFinite(num) ? num.toFixed(6) : String(value);
    values.push(`${plot.series[i].label}: ${pretty}`);
  }

  if (values.length <= maxItems) {
    return values.join(" | ");
  }

  const shown = values.slice(0, maxItems).join(" | ");
  return `${shown} | +${values.length - maxItems} series`;
}

function defaultMetaText(epochList) {
  if (!Array.isArray(epochList) || epochList.length === 0) {
    return "Timestamp unavailable | Shift-drag to pan | Scroll to zoom";
  }

  const lastEpoch = epochList[epochList.length - 1];
  return `Latest timestamp: ${fmtEpochUs(lastEpoch)} | Hover over the chart for details`;
}

function normalizeMeasurePoint(series) {
  const mp = series?.tags?.MeasurePoint;
  if (mp == null) return "";
  return String(mp).trim();
}

function pickLongerSeries(current, incoming) {
  if (!current) return incoming;
  const currentLen = Array.isArray(current.epoch_us) ? current.epoch_us.length : 0;
  const incomingLen = Array.isArray(incoming?.epoch_us) ? incoming.epoch_us.length : 0;
  return incomingLen > currentLen ? incoming : current;
}

function cloneAsGroupedSeries(source, groupName, label) {
  return {
    ...source,
    _groupName: groupName,
    _label: label,
  };
}

export class ChartManager {
  constructor(container) {
    this.container = container;
    this.charts = new Map();
    this.renderKind = "timeseries";
    this.options = {timeAxis: "utc", clarkeView: "selection"};
    this.selection = null;
    this.selectionBounds = null;
    this.selectionTimes = [];
    this.selectionStep = null;
    this.selectionTails = new Map();
    this.selectionPoint = null;
    this.selectionLocked = false;
    this.activeCursor = 0;
    this.visibleWindow = null;
    this.lastPayload = null;
    this.onSelection = null;
    this.selectionFrame = 0;
  }

  unlockSelection() {
    this.selectionLocked = false;
    this._selectionChanged();
  }

  setSelectionLocked(locked) {
    this.selectionLocked = Boolean(locked && this.selection);
    this._selectionChanged();
  }

  updateView(options) {
    if (this.lastPayload) this.render(this.lastPayload, options);
  }

  selectCycles(cycles) {
    const bounds = this.selectionBounds;
    if (!bounds) return;
    const visible = this.visibleWindow ? [Math.max(bounds[0], this.visibleWindow[0]), Math.min(bounds[1], this.visibleWindow[1])] : bounds;
    this.selection = quickInterval(visible[1] > visible[0] ? visible : bounds, this.selection?.[1], cycles);
    this._selectionChanged();
  }

  selectionInfo() {
    if (!this.selection || !this.selectionBounds) return null;
    const [start, end] = this.selection;
    return {
      start, end, point: this.selectionPoint,
      startTail: this.selectionTails.get(start) ?? null, endTail: this.selectionTails.get(end) ?? null,
      startNs: nsString(start, this.selectionTails.get(start) ?? 0),
      endNs: nsString(end, this.selectionTails.get(end) ?? 0),
      ...intervalQuality(this.selectionTimes, this.selection, this.selectionStep),
    };
  }

  _selectionChanged() {
    this.onSelection?.(this.selectionInfo(), this.selectionLocked);
    if (!this.selectionFrame) {
      this.selectionFrame = requestAnimationFrame(() => {
        this.selectionFrame = 0;
        for (const chart of this.charts.values()) {
          if (chart.plane) chart.refresh();
          else if (chart.plot) chart.plot.redraw(false);
        }
      });
    }
  }

  _setCursor(epoch) {
    if (!this.selection || this.selectionLocked || !Number.isFinite(epoch)) return;
    if (this.activeCursor === 0 && epoch < this.selection[1]) this.selection[0] = epoch;
    if (this.activeCursor === 1 && epoch > this.selection[0]) this.selection[1] = epoch;
    this._selectionChanged();
  }

  _setSelectionData(payload, exact) {
    this.visibleWindow = null;
    const references = exact ? payload.series.filter(s => s.field !== "latency_ms" && s.epoch_us.length) : [];
    const reference = references.reduce((best, item) => pickLongerSeries(best, item), null);
    if (!reference) {
      this.selectionBounds = null;
      this.selectionTimes = [];
      this.selectionTails.clear();
      this._selectionChanged();
      return;
    }
    const point = normalizeMeasurePoint(reference);
    const changingPoint = this.selectionPoint !== point;
    this.selectionPoint = point;
    this.selectionTimes = reference.epoch_us;
    this.selectionStep = medianStep(this.selectionTimes);
    this.selectionTails = new Map(this.selectionTimes.map((ns, i) => [ns, reference.epoch_sub_us_ns?.[i] ?? 0]));
    this.selectionBounds = [this.selectionTimes[0], this.selectionTimes.at(-1) + Math.max(1, this.selectionStep || 1)];
    if (changingPoint) this.selectionLocked = false;
    if (!this.selectionLocked || !this.selection) this.selection = quickInterval(this.selectionBounds, null, 12);
    this._selectionChanged();
  }

  _dispose(chart) {
    chart.plot?.destroy();
    chart.dispose?.();
    chart.card.remove();
  }

  clear() {
    for (const chart of this.charts.values()) {
      this._dispose(chart);
    }
    this.charts.clear();
  }

  _harmonicRepresentative(series, mode) {
    const values = Array.isArray(series.values) ? series.values : [];
    const epochs = Array.isArray(series.epoch_us) ? series.epoch_us : [];
    if (!values.length) {
      return null;
    }

    if (mode === "avg") {
      const sum = values.reduce((acc, value) => acc + Number(value || 0), 0);
      return {
        value: sum / values.length,
        epoch: epochs.length ? epochs[epochs.length - 1] : null,
      };
    }

    return {
      value: Number(values[values.length - 1] || 0),
      epoch: epochs.length ? epochs[epochs.length - 1] : null,
    };
  }

  _buildHarmonicGroups(payload, mode) {
    const measurementName = String(payload?.measurement || "").trim();
    const isRawHarmonics = measurementName === "Harmonics";

    const grouped = new Map();
    for (const series of payload.series || []) {
      if (series.field !== "amplitude") continue;

      const orderRaw = series.tags?.order;
      const order = Number(orderRaw);
      if (!Number.isFinite(order)) continue;

      const rep = this._harmonicRepresentative(series, mode);
      if (!rep) continue;

      const signal = series.tags?.signal || "signal";
      const extraTags = Object.entries(series.tags || {})
        .filter(([key]) => {
          if (key === "signal" || key === "order") return false;
          if (isRawHarmonics && key === "phase") return false;
          return true;
        })
        .map(([key, value]) => `${key}=${value}`)
        .sort();

      const groupKey = extraTags.length
        ? `${signal} (${extraTags.join(" ")})`
        : signal;

      if (!grouped.has(groupKey)) {
        grouped.set(groupKey, new Map());
      }

      const orderMap = grouped.get(groupKey);
      const current = orderMap.get(order);

      if (!current) {
        orderMap.set(order, {
          value: rep.value,
          epoch: rep.epoch,
          count: 1,
        });
        continue;
      }

      if (mode === "avg" || isRawHarmonics) {
        const nextCount = current.count + 1;
        current.value = (current.value * current.count + rep.value) / nextCount;
        current.count = nextCount;
      } else if ((rep.epoch || 0) >= (current.epoch || 0)) {
        current.value = rep.value;
        current.epoch = rep.epoch;
      }
    }

    return grouped;
  }

  _renderHarmonicBars(payload, mode) {
    const grouped = this._buildHarmonicGroups(payload, mode);
    const activeKeys = new Set(grouped.keys());
    const modeLabel = mode === "avg" ? "Interval average" : "Latest value";
    const nonZeroEpsilon = 1e-6;

    for (const [groupName, orderMap] of grouped.entries()) {
      const orders = Array.from(orderMap.keys()).sort((a, b) => a - b);
      const entries = orders.map((order) => {
        const item = orderMap.get(order);
        return {
          order,
          value: item?.value ?? 0,
          epoch: item?.epoch ?? null,
        };
      });

      const signature = entries
        .map((entry) => `${entry.order}:${entry.value.toFixed(6)}`)
        .join("|");

      const existing = this.charts.get(groupName);
      if (existing && existing.signature === signature) {
        continue;
      }

      if (existing) {
        existing.card.remove();
        this.charts.delete(groupName);
      }

      const card = document.createElement("article");
      card.className = "chart-card";

      const head = document.createElement("div");
      head.className = "chart-head";

      const title = document.createElement("h3");
      title.textContent = `Harmonics ${groupName}`;

      const tooltip = document.createElement("div");
      tooltip.className = "chart-tooltip";
      const latestEpoch = entries.reduce((max, entry) => {
        const epoch = Number(entry.epoch || 0);
        return epoch > max ? epoch : max;
      }, 0);
      const timeLabel = latestEpoch > 0 ? fmtEpochUs(latestEpoch) : "timestamp unavailable";
      tooltip.textContent = `Harmonic order | ${modeLabel} | t_ref=${timeLabel}`;

      const nonZero = entries.filter((entry) => Math.abs(Number(entry.value || 0)) > nonZeroEpsilon);
      const verify = document.createElement("div");
      verify.className = "chart-meta";
      if (nonZero.length) {
        const list = nonZero
          .map((entry) => `h${entry.order}=${Number(entry.value).toFixed(6)}`)
          .join(" | ");
        verify.textContent = `Nonzero orders (>|${nonZeroEpsilon}|): ${list}`;
      } else {
        verify.textContent = `Nonzero orders (>|${nonZeroEpsilon}|): none`;
      }

      head.appendChild(title);
      head.appendChild(tooltip);

      const bars = document.createElement("div");
      bars.className = "harmonic-bars";

      const axis = document.createElement("div");
      axis.className = "harmonic-axis";

      const maxAbs = Math.max(
        1e-9,
        ...entries.map((entry) => Math.abs(entry.value))
      );

      entries.forEach((entry, idx) => {
        const col = document.createElement("div");
        col.className = "harmonic-col";
        col.title = `h${entry.order}: ${entry.value.toFixed(6)}`;

        const value = document.createElement("span");
        value.className = "harmonic-col-value";
        value.textContent = entry.value.toFixed(3);

        const label = document.createElement("span");
        label.className = "harmonic-col-order";
        label.textContent = `h${entry.order}`;

        const track = document.createElement("div");
        track.className = "harmonic-col-track";

        const fill = document.createElement("div");
        fill.className = "harmonic-col-fill";
        const magnitude = Math.abs(Number(entry.value || 0));
        fill.style.height = `${Math.max(2, (magnitude / maxAbs) * 100)}%`;
        if (magnitude > nonZeroEpsilon) {
          fill.style.backgroundColor = PALETTE[idx % PALETTE.length];
        } else {
          fill.style.backgroundColor = "#cbd5e1";
          fill.style.opacity = "0.45";
        }
        track.appendChild(fill);

        col.appendChild(value);
        col.appendChild(track);
        col.appendChild(label);
        axis.appendChild(col);
      });

      bars.appendChild(axis);

      card.appendChild(head);
      card.appendChild(verify);
      card.appendChild(bars);
      this.container.appendChild(card);

      this.charts.set(groupName, {
        card,
        signature,
      });
    }

    for (const [groupName, chart] of this.charts.entries()) {
      if (activeKeys.has(groupName)) continue;
      chart.card.remove();
      this.charts.delete(groupName);
    }
  }

  _renderClarkePlaneCharts(seriesList, activeKeys, exact) {
    // Never make an alpha-beta trajectory out of time-decimated or aggregated data.
    if (!exact) {
      const key = "clarke-summary-notice";
      activeKeys.add(key);
      if (!this.charts.has(key)) {
        const card = document.createElement("article");
        card.className = "chart-card";
        card.textContent = "The alpha–beta plane requires raw samples. Select Raw and a short time window.";
        this.container.appendChild(card);
        this.charts.set(key, { card });
      }
      return;
    }
    const buckets = new Map();
    for (const series of seriesList) {
      const mp = normalizeMeasurePoint(series) || "(unknown MeasurePoint)";
      if (!buckets.has(mp)) buckets.set(mp, {});
      buckets.get(mp)[series.field] = pickLongerSeries(buckets.get(mp)[series.field], series);
    }
    for (const [mp, bucket] of buckets) {
      for (const [kind, ax, by] of [["Voltage", "alpha_v", "beta_v"], ["Current", "alpha_i", "beta_i"]]) {
        if (!bucket[ax] || !bucket[by]) continue;
        const key = `${kind} αβ Trajectory (MP=${mp})`;
        activeKeys.add(key);
        const y = new Map(bucket[by].epoch_us.map((t, i) => [t, bucket[by].values[i]]));
        const points = [];
        for (let i = 0; i < bucket[ax].epoch_us.length; i++) {
          const t = bucket[ax].epoch_us[i], x = bucket[ax].values[i], v = y.get(t);
          if (Number.isFinite(x) && Number.isFinite(v)) points.push({t, x, y: v});
        }
        points.sort((a,b) => a.t-b.t);
        let chart = this.charts.get(key);
        if (!chart) {
          const card = document.createElement("article");
          card.className = "chart-card plane-card";
          const title = document.createElement("h3"); title.textContent = key;
          const meta = document.createElement("div"); meta.className = "chart-meta plane-meta";
          const canvas = document.createElement("canvas"); canvas.className = "clarke-canvas";
          const legend = document.createElement("p"); legend.className = "plane-legend";
          legend.textContent = "Green: first sample · Orange: last sample.";
          card.append(title, meta, canvas, legend);
          this.container.appendChild(card);
          chart = {card, plane: true, points: [], meta, canvas};
          chart.refresh = () => this._drawPlane(chart, ax, by);
          const observer = new ResizeObserver(() => chart.refresh());
          observer.observe(canvas);
          chart.dispose = () => observer.disconnect();
          this.charts.set(key, chart);
        }
        chart.points = points;
        chart.step = medianStep(points.map(p => p.t));
        chart.unit = bucket[ax].unit || "source units";
        chart.refresh();
      }
    }
  }

  _drawPlane(chart, ax, by) {
    const {canvas, points, meta} = chart;
    const all = this.options.clarkeView === "all";
    const interval = all ? (this.visibleWindow || this.selectionBounds) : this.selection;
    const visible = interval ? points.filter(p => interval[0] <= p.t && p.t < interval[1]) : [];
    const threshold = chart.step ? chart.step * 1.5 : Infinity;
    const gaps = visible.filter((p, i) => i > 0 && p.t - visible[i-1].t > threshold).length;
    const scope = all ? "Visible interval" : "A–B interval";
    meta.textContent = `${scope} · ${visible.length} pairs · gaps ${gaps} · 1:1 scale (${chart.unit})` +
      (visible.length ? ` · ${fmtEpochUs(visible[0].t)} to ${fmtEpochUs(visible.at(-1).t)}` : " · No simultaneous pairs");
    const rect = canvas.getBoundingClientRect();
    const size = Math.max(140, Math.floor(Math.min(rect.width || 420, 520)));
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(size*dpr) || canvas.height !== Math.round(size*dpr)) {
      canvas.width = Math.round(size*dpr); canvas.height = Math.round(size*dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0,0,size,size);
    const pad=Math.min(54, Math.floor(size / 4)), width=size-2*pad, center=size/2;
    let bound=1e-9;
    for (const p of visible) bound=Math.max(bound, Math.abs(p.x),Math.abs(p.y));
    bound *= 1.1;
    const x = v => center + v/bound * width/2;
    const y = v => center - v/bound * width/2;
    ctx.font="11px system-ui";
    for (let i=-2;i<=2;i++) {
      const v=bound*i/2;
      ctx.strokeStyle=i===0?"#94a3b8":"#e2e8f0";
      ctx.beginPath();ctx.moveTo(x(v),pad);ctx.lineTo(x(v),size-pad);ctx.stroke();
      ctx.beginPath();ctx.moveTo(pad,y(v));ctx.lineTo(size-pad,y(v));ctx.stroke();
      ctx.fillStyle="#475569";ctx.textAlign="center";ctx.fillText(v.toPrecision(3),x(v),size-pad+16);
      ctx.textAlign="right";ctx.fillText(v.toPrecision(3),pad-5,y(v)+4);
    }
    ctx.fillStyle="#17212b";ctx.textAlign="center";ctx.fillText(`α (${chart.unit})`,center,size-8);ctx.fillText(`β (${chart.unit})`,center,18);
    if (visible.length < 2) {ctx.fillText("Insufficient data",center,center-12);return;}
    ctx.strokeStyle="#0b6aa2";ctx.lineWidth=1.3;ctx.beginPath();
    for (let i=0;i<visible.length;i++) {
      const p=visible[i];
      if (i===0 || p.t-visible[i-1].t > threshold) ctx.moveTo(x(p.x),y(p.y));
      else ctx.lineTo(x(p.x),y(p.y));
    }
    ctx.stroke();
    const dot=(p,color,r)=>{ctx.fillStyle=color;ctx.beginPath();ctx.arc(x(p.x),y(p.y),r,0,2*Math.PI);ctx.fill();};
    dot(visible[0],"#0f766e",4);dot(visible.at(-1),"#d97706",4);

  }

  render(payload, options = {}) {
    if (!payload || !Array.isArray(payload.series)) {
      this.clear();
      return;
    }

    const measurementName = String(payload.measurement || "").trim();
    const samePayload = this.lastPayload === payload;
    this.lastPayload = payload;
    this.options = {...this.options, ...options};
    const exact = Boolean(payload.aggregate?.waveform_exact);
    const origin = payload.window?.origin_epoch_us ?? null;
    if (!samePayload) this._setSelectionData(payload, exact);
    const lowerMeasurement = measurementName.toLowerCase();
    const isHarmonic = lowerMeasurement === "harmonicestimation" || lowerMeasurement === "harmonics";

    if (isHarmonic) {
      if (this.renderKind !== "harmonic-bars") {
        this.clear();
      }
      this.renderKind = "harmonic-bars";
      this._renderHarmonicBars(payload, options.harmonicMode === "avg" ? "avg" : "last");
      return;
    }

    if (this.renderKind !== "timeseries") {
      this.clear();
    }
    this.renderKind = "timeseries";

    const grouped = new Map();
    for (const series of payload.series) {
      const key = inferGroup(measurementName, series);
      if (!grouped.has(key)) {
        grouped.set(key, []);
      }
      grouped.get(key).push(series);
    }

    const activeKeys = new Set(grouped.keys());
    for (const [groupName, groupSeries] of grouped.entries()) {
      const aligned = alignGroup(groupSeries, origin, exact);
      const signature = aligned.labels.join("|") + "|" + this.options.timeAxis + "|" + exact + "|" + measurementName;
      const existing = this.charts.get(groupName);

      if (existing && existing.signature === signature) {
        existing.alignedEpoch = aligned.epoch;
        existing.plot.__epoch = aligned.epoch;
        existing.plot.__origin = aligned.origin;
        existing.plot.__updatingData = true;
        existing.plot.setData(aligned.data);
        existing.plot.__updatingData = false;
        continue;
      }

      if (existing) {
        this._dispose(existing);
        this.charts.delete(groupName);
      }

      const card = document.createElement("article");
      card.className = "chart-card";

      const head = document.createElement("div");
      head.className = "chart-head";

      const title = document.createElement("h3");
      title.textContent = groupName;

      const actions = document.createElement("div");
      actions.className = "chart-controls";

      const resetXBtn = document.createElement("button");
      resetXBtn.type = "button";
      resetXBtn.textContent = "Reset X";

      const fitYBtn = document.createElement("button");
      fitYBtn.type = "button";
      fitYBtn.textContent = "Fit Y";

      const legendBtn = document.createElement("button");
      legendBtn.type = "button";
      legendBtn.textContent = "Hide legend";

      const tallerBtn = document.createElement("button");
      tallerBtn.type = "button";
      tallerBtn.textContent = "Taller";

      const shorterBtn = document.createElement("button");
      shorterBtn.type = "button";
      shorterBtn.textContent = "Shorter";

      actions.appendChild(resetXBtn);
      actions.appendChild(fitYBtn);
      actions.appendChild(legendBtn);
      actions.appendChild(tallerBtn);
      actions.appendChild(shorterBtn);

      const tooltip = document.createElement("div");
      tooltip.className = "chart-meta";
      tooltip.textContent = defaultMetaText(aligned.epoch);

      head.appendChild(title);
      head.appendChild(actions);

      const wrap = document.createElement("div");
      wrap.className = "uplot-wrap";

      const plotHost = document.createElement("div");
      wrap.appendChild(plotHost);

      card.appendChild(head);
      card.appendChild(tooltip);
      card.appendChild(wrap);
      this.container.appendChild(card);

      let legendVisible = true;
      let chartHeight = 290;

      const baseSeries = [{ label: "x" }].concat(
        aligned.labels.slice(1).map((label, idx) => ({
          label,
          stroke: PALETTE[idx % PALETTE.length],
          width: 1.6,
          spanGaps: false,
        }))
      );

      const opts = {
        width: Math.max(180, card.clientWidth - 24),
        height: chartHeight,
        series: baseSeries,
        scales: {
          x: {
            time: false,
          },
        },
        axes: [
          {
            space: 125,
            label: this.options.timeAxis === "utc" ? "Time (UTC-05:00)" : `Relative time (${this.options.timeAxis})`,
            values: (u, splits) => splits.map(v => {
              if (this.options.timeAxis === "utc") {
                const ts = fmtEpochUs(Math.round((u.__origin ?? aligned.origin) + v), null, true);
                return ts.slice(0, splits.length > 1 && Math.abs(splits[1]-splits[0]) < 1000 ? 15 : 12);
              }
              return (v / (this.options.timeAxis === "s" ? 1e6 : 1e3)).toFixed(3).replace(/\.?(0+)$/, "");
            }),
          },
          {
            label: groupName,
          },
        ],
        legend: {
          show: true,
        },
        hooks: {
          draw: [(u) => {
            if (!exact || !this.selection || u.__origin == null) return;
            const {left, top, width, height} = u.bbox;
            const pixels = this.selection.map((epoch, index) => {
              let value = epoch - u.__origin;
              const last = u.scales.x.max;
              if (index === 1 && last >= u.data[0].at(-1) && value > last && value - last <= (this.selectionStep || 1)) value = last;
              return u.valToPos(value, "x", true);
            });
            const start = Math.max(left, pixels[0]), end = Math.min(left + width, pixels[1]);
            u.ctx.save();
            if (end > start) {
              u.ctx.fillStyle = "rgba(11,106,162,0.10)";
              u.ctx.fillRect(start, top, end - start, height);
            }
            pixels.forEach((x, index) => {
              if (x < left || x > left + width) return;
              u.ctx.strokeStyle = index === 0 ? "#0b6aa2" : "#b45309";
              u.ctx.lineWidth = 1.5 * (window.devicePixelRatio || 1);
              u.ctx.beginPath(); u.ctx.moveTo(x, top); u.ctx.lineTo(x, top + height); u.ctx.stroke();
              u.ctx.fillStyle = u.ctx.strokeStyle;
              u.ctx.font = `${Math.round(12 * (window.devicePixelRatio || 1))}px sans-serif`;
              u.ctx.fillText(index === 0 ? "A" : "B", Math.min(x + 3, left + width - 12), top + 15);
            });
            u.ctx.restore();
          }],
          setScale: [(u, key) => {
            if (key === "x" && u.__origin != null && !u.__updatingData) {
              this.visibleWindow = [Math.round(u.__origin + u.scales.x.min), Math.round(u.__origin + u.scales.x.max + 1)];
              for (const chart of this.charts.values()) if (chart.plane && this.options.clarkeView === "all") chart.refresh();
            }
          }],
          setCursor: [
            (u) => {
              if (u.cursor.idx == null) {
                tooltip.textContent = defaultMetaText(u.__epoch);
                return;
              }
              const idx = u.cursor.idx;
              const epochUs = u.__epoch?.[idx];
              if (epochUs == null) return;
              const relUs = u.data[0][idx];
              const summary = formatCursorSummary(u, idx);
              tooltip.textContent = `${fmtEpochUs(epochUs, this.selectionTails.get(epochUs) ?? null)} | t_rel=${(relUs/1000).toFixed(3)} ms${summary ? ` | ${summary}` : " | No sample at this time"}`;

            },
          ],
        },
      };

      const plot = new uPlot(opts, aligned.data, plotHost);
      plot.__epoch = aligned.epoch;
      plot.__origin = aligned.origin;
      addPanZoom(plot);
      if (exact) {
        plot.root.querySelector(".u-over")?.addEventListener("click", event => {
          if (event.shiftKey || plot.cursor.idx == null) return;
          const idx = plot.cursor.idx;
          if (plot.data.slice(1).some(arr => arr[idx] != null)) this._setCursor(plot.__epoch[idx]);
        });
      }

      resetXBtn.addEventListener("click", () => {
        resetXScale(plot);
      });

      fitYBtn.addEventListener("click", () => {
        fitYScaleToVisibleX(plot);
      });

      legendBtn.addEventListener("click", () => {
        legendVisible = !legendVisible;
        setLegendVisible(plot, legendVisible);
        legendBtn.textContent = legendVisible ? "Hide legend" : "Show legend";
      });

      tallerBtn.addEventListener("click", () => {
        chartHeight = Math.min(620, chartHeight + 40);
        plot.setSize({
          width: Math.max(180, card.clientWidth - 24),
          height: chartHeight,
        });
      });

      shorterBtn.addEventListener("click", () => {
        chartHeight = Math.max(200, chartHeight - 40);
        plot.setSize({
          width: Math.max(180, card.clientWidth - 24),
          height: chartHeight,
        });
      });

      const resize = new ResizeObserver(() => {
        if (!card.clientWidth) return;
        const width = Math.max(180, card.clientWidth - 24);
        if (width !== plot.width) plot.setSize({ width, height: chartHeight });
      });
      resize.observe(card);
      this.charts.set(groupName, {
        dispose: () => resize.disconnect(),
        plot,
        card,
        alignedEpoch: aligned.epoch,
        signature,
      });
    }

    if (measurementName === "ClarkeMeasurements") {
      this._renderClarkePlaneCharts(payload.series, activeKeys, exact);
    }

    for (const [groupName, chart] of this.charts.entries()) {
      if (activeKeys.has(groupName)) continue;
      this._dispose(chart);
      this.charts.delete(groupName);
    }
  }
}
