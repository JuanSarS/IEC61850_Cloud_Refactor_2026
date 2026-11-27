import uPlot from "https://cdn.jsdelivr.net/npm/uplot@1.6.31/dist/uPlot.esm.js";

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

  if (measurement === "Measurements") {
    if (field.startsWith("V_")) return "Voltajes";
    if (field.startsWith("I_")) return "Corrientes";
    if (field === "latency_ms") return "Latencia";
  }

  if (measurement === "ClarkeMeasurements") {
    if (field.endsWith("_v")) return "Clarke Voltajes";
    if (field.endsWith("_i")) return "Clarke Corrientes";
    if (field === "latency_ms") return "Latencia";
  }

  if (measurement === "HarmonicEstimation") {
    if (signal) return `Harmoncs ${signal}`;
    return "Harmonics";
  }

  if (measurement === "Harmonics") {
    if (signal === "voltages") return "Harmonics Voltajes";
    if (signal === "currents") return "Harmonics Corrientes";
    if (signal) return `Harmonics ${signal}`;
    return "Harmonics";
  }

  if (measurement === "latency") return "Latencia de consumidores";
  if (measurement === "throughput") return "Throughput de consumidores";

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
  const sortedEpoch = [];
  for (const epoch of originalEpoch) {
    const prev = sortedEpoch.at(-1);
    if (markGaps && prev != null && epoch - prev > 1.5 * 1e6 / 4800) {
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

function fmtEpochUs(epochUs) {
  const us = Number(epochUs);
  const ms = Math.floor(us / 1000);
  const micros = us % 1000000;
  const d = new Date(ms);

  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const dd = String(d.getUTCDate()).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const min = String(d.getUTCMinutes()).padStart(2, "0");
  const sec = String(d.getUTCSeconds()).padStart(2, "0");
  const frac = String(micros).padStart(6, "0");

  return `${yyyy}-${mm}-${dd}T${hh}:${min}:${sec}.${frac}Z`;
}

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
    return "Sin datos de timestamp | Shift+arrastrar: paneo | Rueda: zoom";
  }

  const lastEpoch = epochList[epochList.length - 1];
  return `Ultimo timestamp: ${fmtEpochUs(lastEpoch)} | Mueve el cursor sobre la grafica para ver detalle`;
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
    this.options = {timeAxis: "utc", clarkeView: "cycle", nominalHz: 60};
    this.selectedEpoch = null;
    this.selectionLocked = false;
    this.lastPayload = null;
    this.onSelection = null;
    this.selectionFrame = 0;
  }

  unlockSelection() {
    this.selectionLocked = false;
    this.onSelection?.(this.selectedEpoch, false);
  }

  updateView(options) {
    if (this.lastPayload) this.render(this.lastPayload, options);
  }

  _setSelection(epoch, lock = false) {
    if (!Number.isFinite(epoch) || (this.selectionLocked && !lock)) return;
    this.selectedEpoch = epoch;
    if (lock) this.selectionLocked = true;
    this.onSelection?.(epoch, this.selectionLocked);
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
    const modeLabel = mode === "avg" ? "Promedio en intervalo" : "Valor en ultimo instante";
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
      const timeLabel = latestEpoch > 0 ? fmtEpochUs(latestEpoch) : "sin timestamp";
      tooltip.textContent = `Barras verticales por orden | ${modeLabel} | t_ref=${timeLabel}`;

      const nonZero = entries.filter((entry) => Math.abs(Number(entry.value || 0)) > nonZeroEpsilon);
      const verify = document.createElement("div");
      verify.className = "chart-meta";
      if (nonZero.length) {
        const list = nonZero
          .map((entry) => `h${entry.order}=${Number(entry.value).toFixed(6)}`)
          .join(" | ");
        verify.textContent = `No-cero (>|${nonZeroEpsilon}|): ${list}`;
      } else {
        verify.textContent = `No-cero (>|${nonZeroEpsilon}|): ninguno`;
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
        card.textContent = "Plano alpha-beta deshabilitado en resumen agregado. Seleccione Raw y una ventana corta para reconstruir la trayectoria.";
        this.container.appendChild(card);
        this.charts.set(key, { card });
      }
      return;
    }
    const buckets = new Map();
    for (const series of seriesList) {
      const mp = normalizeMeasurePoint(series) || "(sin MeasurePoint)";
      if (!buckets.has(mp)) buckets.set(mp, {});
      buckets.get(mp)[series.field] = pickLongerSeries(buckets.get(mp)[series.field], series);
    }
    for (const [mp, bucket] of buckets) {
      for (const [kind, ax, by] of [["Voltajes", "alpha_v", "beta_v"], ["Corrientes", "alpha_i", "beta_i"]]) {
        if (!bucket[ax] || !bucket[by]) continue;
        const key = `Plano AB ${kind} (MP=${mp})`;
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
          legend.textContent = "Verde: inicio · Naranja: final · Rojo: muestra mas cercana al cursor. Sin cierre artificial de la trayectoria.";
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
        chart.refresh();
      }
    }
  }

  _drawPlane(chart, ax, by) {
    const {canvas, points, meta} = chart;
    const hz = Math.max(1, Math.min(1000, Number(this.options.nominalHz) || 60));
    const period = 1e6 / hz;
    const all = this.options.clarkeView === "all";
    const cursor = this.selectedEpoch ?? points.at(-1)?.t;
    // Center a nominal period on the cursor. At the edges shift the window
    // inside the available interval instead of silently showing half a cycle.
    const origin = points[0]?.t ?? 0;
    let start = cursor - origin - period/2;
    if (points.length && Number.isFinite(cursor)) {
      start = Math.max(0, Math.min(start, Math.round(points.at(-1).t - origin + 1e6/4800) - period));
    }
    const end = Math.round(start + period);
    start = Math.round(start);
    const visible = all ? points : points.filter(p => p.t-origin >= start && p.t-origin < end);
    const expected = Math.round(4800 / hz);
    let gaps = 0;
    for (let i=1; i<visible.length; i++) if (visible[i].t-visible[i-1].t > 1.5e6/4800) gaps++;
    const span = visible.length > 1 ? (visible.at(-1).t-visible[0].t)/1000 : 0;
    const scope = all ? "Intervalo completo" : `Periodo nominal ${hz} Hz (${(period/1000).toFixed(3)} ms)`;
    meta.textContent = `${scope} | ${visible.length} pares${all ? "" : ` / ~${expected} esperados a 4800 Hz`} | span ${span.toFixed(3)} ms | saltos: ${gaps}` +
      (visible.length ? ` | ${fmtEpochUs(visible[0].t)} a ${fmtEpochUs(visible.at(-1).t)}` : " | Sin pares simultaneos");
    const rect = canvas.getBoundingClientRect();
    const size = Math.max(240, Math.floor(Math.min(rect.width || 420, 520)));
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(size*dpr) || canvas.height !== Math.round(size*dpr)) {
      canvas.width = Math.round(size*dpr); canvas.height = Math.round(size*dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0,0,size,size);
    const pad=54, width=size-2*pad, center=size/2;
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
    ctx.fillStyle="#17212b";ctx.textAlign="center";ctx.fillText(ax,center,size-8);ctx.fillText(by,center,18);
    if (visible.length < 2) {ctx.fillText("Datos insuficientes",center,center-12);return;}
    ctx.strokeStyle="#0b6aa2";ctx.lineWidth=1.3;ctx.beginPath();
    for (let i=0;i<visible.length;i++) {
      const p=visible[i];
      if (i===0 || p.t-visible[i-1].t > 1.5e6/4800) ctx.moveTo(x(p.x),y(p.y));
      else ctx.lineTo(x(p.x),y(p.y));
    }
    ctx.stroke();
    const dot=(p,color,r)=>{ctx.fillStyle=color;ctx.beginPath();ctx.arc(x(p.x),y(p.y),r,0,2*Math.PI);ctx.fill();};
    dot(visible[0],"#0f766e",4);dot(visible.at(-1),"#d97706",4);
    if (Number.isFinite(cursor) && cursor >= visible[0].t - 1e6/4800 && cursor <= visible.at(-1).t + 1e6/4800) {
      let nearest=visible[0];
      for (const p of visible) if (Math.abs(p.t-cursor)<Math.abs(nearest.t-cursor)) nearest=p;
      if (Math.abs(nearest.t-cursor) <= 1.5e6/4800) dot(nearest,"#b91c1c",4);
    }
  }

  render(payload, options = {}) {
    if (!payload || !Array.isArray(payload.series)) {
      this.clear();
      return;
    }

    const measurementName = String(payload.measurement || "").trim();
    if (this.lastPayload?.measurement !== measurementName) {
      this.selectedEpoch = null;
      this.selectionLocked = false;
    }
    const samePayload = this.lastPayload === payload;
    this.lastPayload = payload;
    this.options = {...this.options, ...options};
    const exact = Boolean(payload.aggregate?.waveform_exact);
    const origin = payload.window?.origin_epoch_us ?? null;
    if (measurementName === "ClarkeMeasurements" && !this.selectionLocked && !samePayload) {
      let latest = -Infinity;
      for (const series of payload.series) if (series.epoch_us.length) latest = Math.max(latest, series.epoch_us.at(-1));
      this.selectedEpoch = Number.isFinite(latest) ? latest : null;
      this.onSelection?.(this.selectedEpoch, false);
    }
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
        existing.plot.setData(aligned.data);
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
      fitYBtn.textContent = "Ajustar Y";

      const legendBtn = document.createElement("button");
      legendBtn.type = "button";
      legendBtn.textContent = "Ocultar leyenda";

      const tallerBtn = document.createElement("button");
      tallerBtn.type = "button";
      tallerBtn.textContent = "+ Alto";

      const shorterBtn = document.createElement("button");
      shorterBtn.type = "button";
      shorterBtn.textContent = "- Alto";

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
        width: Math.max(580, card.clientWidth - 24),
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
            label: this.options.timeAxis === "utc" ? "Timestamp UTC" : `Tiempo relativo (${this.options.timeAxis})`,
            values: (u, splits) => splits.map(v => {
              if (this.options.timeAxis === "utc") {
                const ts = fmtEpochUs(Math.round((u.__origin ?? aligned.origin) + v));
                return ts.slice(11, splits.length > 1 && Math.abs(splits[1]-splits[0]) < 1000 ? 26 : 23);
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
            if (measurementName !== "ClarkeMeasurements" || !exact || this.selectedEpoch == null || u.__origin == null) return;
            const rel = this.selectedEpoch - u.__origin;
            if (rel < u.scales.x.min || rel > u.scales.x.max) return;
            const x = u.valToPos(rel, "x", true), b = u.bbox;
            u.ctx.save();
            if (this.options.clarkeView === "cycle") {
              const half = 5e5 / Math.max(1, Math.min(1000, Number(this.options.nominalHz) || 60));
              const first = u.data[0][0], last = u.data[0].at(-1);
              const left = Math.max(first, Math.min(rel-half, last-2*half+1e6/4800));
              const a = Math.max(b.left, u.valToPos(left, "x", true));
              const z = Math.min(b.left+b.width, u.valToPos(left+2*half, "x", true));
              if (z > a) {u.ctx.fillStyle="rgba(11,106,162,0.10)";u.ctx.fillRect(a,b.top,z-a,b.height);}
            }
            u.ctx.strokeStyle="#b91c1c";u.ctx.lineWidth=1.4*(window.devicePixelRatio||1);
            u.ctx.beginPath();u.ctx.moveTo(x,b.top);u.ctx.lineTo(x,b.top+b.height);u.ctx.stroke();u.ctx.restore();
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
              tooltip.textContent = `${fmtEpochUs(epochUs)} | t_rel=${(relUs/1000).toFixed(3)} ms${summary ? ` | ${summary}` : " | Sin muestra en este instante"}`;
              if (measurementName === "ClarkeMeasurements" && exact && summary) this._setSelection(epochUs);
            },
          ],
        },
      };

      const plot = new uPlot(opts, aligned.data, plotHost);
      plot.__epoch = aligned.epoch;
      plot.__origin = aligned.origin;
      addPanZoom(plot);
      if (measurementName === "ClarkeMeasurements" && exact) {
        plot.root.querySelector(".u-over")?.addEventListener("click", event => {
          if (event.shiftKey || plot.cursor.idx == null) return;
          const idx = plot.cursor.idx;
          if (plot.data.slice(1).some(arr => arr[idx] != null)) this._setSelection(plot.__epoch[idx], true);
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
        legendBtn.textContent = legendVisible ? "Ocultar leyenda" : "Mostrar leyenda";
      });

      tallerBtn.addEventListener("click", () => {
        chartHeight = Math.min(620, chartHeight + 40);
        plot.setSize({
          width: Math.max(580, card.clientWidth - 24),
          height: chartHeight,
        });
      });

      shorterBtn.addEventListener("click", () => {
        chartHeight = Math.max(200, chartHeight - 40);
        plot.setSize({
          width: Math.max(580, card.clientWidth - 24),
          height: chartHeight,
        });
      });

      this.charts.set(groupName, {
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
