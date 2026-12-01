import { ApiClient } from "./api.js?v=20261127-analysis";
import { ChartManager } from "./chart_manager.js?v=20261127-analysis";

import { bogotaInput, bogotaTimestamp } from "./selection.js";
import { capture, dates, persist, safeName } from "./evidence.js";

// IEC_AB_LIVE_20261201
import { queryLive, cropAB, seriesCSV, storedInside } from "./ab_live.js?v=20261201-ab";
let lastWaveFetch = 0;
const STORAGE_KEY = "cws_ts_viewer_state_v3";

const refs = {
  apiBase: document.getElementById("apiBase"),
  measurement: document.getElementById("measurement"),
  measurePoint: document.getElementById("measurePoint"),
  presetRange: document.getElementById("presetRange"),
  startTime: document.getElementById("startTime"),
  stopTime: document.getElementById("stopTime"),
  queryMode: document.getElementById("queryMode"),
  harmonicModeWrap: document.getElementById("harmonicModeWrap"),
  harmonicMode: document.getElementById("harmonicMode"),
  every: document.getElementById("every"),
  maxPoints: document.getElementById("maxPoints"),
  autoRefresh: document.getElementById("autoRefresh"),
  refreshMs: document.getElementById("refreshMs"),
  fieldList: document.getElementById("fieldList"),
  tagFilters: document.getElementById("tagFilters"),
  loadNow: document.getElementById("loadNow"),
  refreshSchema: document.getElementById("refreshSchema"),
  selectAllFields: document.getElementById("selectAllFields"),
  selectVoltageCurrent: document.getElementById("selectVoltageCurrent"),
  clearFields: document.getElementById("clearFields"),
  statusText: document.getElementById("statusText"),
  queryStats: document.getElementById("queryStats"),
  charts: document.getElementById("charts"),
  timeAxis: document.getElementById("timeAxis"),
  clarkeView: document.getElementById("clarkeView"),
  clarkeViewWrap: document.getElementById("clarkeViewWrap"),
  waveformNotice: document.getElementById("waveformNotice"),
  selectionBar: document.getElementById("selectionBar"),
  selectionText: document.getElementById("selectionText"),
  unlockCursor: document.getElementById("unlockCursor"),
};

const chartManager = new ChartManager(refs.charts);
// Keep the API on the same origin; no embedded EC2 address is necessary.
if (location.protocol === "http:" || location.protocol === "https:") {
  refs.apiBase.value = location.origin;
}
chartManager.onSelection = (selection, locked) => {
  refs.unlockCursor.textContent = locked ? "Liberar intervalo" : "Fijar intervalo";
  refs.unlockCursor.setAttribute("aria-pressed", String(locked));
  refs.unlockCursor.disabled = !selection;
  document.querySelectorAll("[data-cycles]").forEach(button => { button.disabled = !selection; });
  if (!selection) {
    refs.selectionText.textContent = "Consulta una serie Raw para fijar A y B.";
    return;
  }
  const duration = (selection.end - selection.start) / 1000;
  const quality = selection.coverage == null ? "cadence unavailable" :
    `${(selection.coverage * 100).toFixed(1)}% estimated coverage · ${selection.gaps} gaps`;
  refs.selectionText.textContent = `A ${bogotaTimestamp(selection.start, selection.startTail)} · ` +
    `B ${bogotaTimestamp(selection.end, selection.endTail)} (UTC-05:00) · ` +
    `Δ ${duration.toFixed(3)} ms · ${selection.selected.length} samples ${selection.point || ""} · ` +
    `${selection.cycles.toFixed(2)} cycles at 60 Hz · ${quality}`;
};
const api = new ApiClient(() => refs.apiBase.value.trim().replace(/\/$/, ""));

let schemaCache = null;
let refreshTimer = null;
let queryInProgress = false;
let exporting = false;
let pendingHarmonics = null;
let schemaInProgress = false;
let currentView = "wave";
let nextStoredRefresh = 0;
let displayedQuery = null;
const spectrumQueries = {};
const harmonicResults = {calculated: null, stored: null};
const analysis = Object.fromEntries([
  "harmonicPanel", "harmonicPoint", "harmonicSignal", "harmonicPhase", "storedScope", "storedScopeWrap",
  "historyWrap", "harmonicHistory", "harmonicScale", "harmonicRun", "hideFundamental", "harmonicResult",
  "harmonicStatus", "activeCursor", "controls",
].map(id => [id, document.getElementById(id)]));

function saveState() {
  const state = {
    apiBase: refs.apiBase.value,
    measurement: refs.measurement.value,
    measurePoint: refs.measurePoint.value,
    presetRange: refs.presetRange.value,
    startTime: refs.startTime.value,
    stopTime: refs.stopTime.value,
    queryMode: refs.queryMode.value,
    harmonicMode: refs.harmonicMode.value,
    timeAxis: refs.timeAxis.value,
    clarkeView: refs.clarkeView.value,
    every: refs.every.value,
    maxPoints: refs.maxPoints.value,
    autoRefresh: refs.autoRefresh.value,
    refreshMs: refs.refreshMs.value,
    selectedFields: getSelectedFields(),
    tagValues: getTagFilterValues(),
  };
  localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
}

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

function setStatus(text, isError = false) {
  refs.statusText.textContent = text;
  refs.statusText.style.color = isError ? "#b91c1c" : "#5d6a79";
}

function toggleCustomRangeInputs() {
  const custom = refs.presetRange.value === "custom";
  refs.startTime.disabled = !custom;
  refs.stopTime.disabled = !custom;
}

function toggleHarmonicControls() {
  const current = String(refs.measurement.value || "").trim();
  const visible = current === "HarmonicEstimation" || current === "Harmonics";
  refs.harmonicModeWrap.hidden = !visible;
  const clarke = current === "ClarkeMeasurements";
  refs.clarkeViewWrap.hidden = !clarke;
  refs.waveformNotice.textContent = ["Measurements", "ClarkeMeasurements"].includes(current) ?
    "Raw conserva las muestras almacenadas. Selecciona A o B y haz clic sobre una gr\u00e1fica." : "";
}

function populateMeasurementSelect(schema) {
  refs.measurement.innerHTML = "";
  Object.keys(schema.measurements).forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    refs.measurement.appendChild(option);
  });
}

function getMeasurementDef() {
  if (!schemaCache) return null;
  return schemaCache.measurements[refs.measurement.value] || null;
}

function renderMeasurePoints() {
  const def = getMeasurementDef();
  refs.measurePoint.innerHTML = "";

  const anyOption = document.createElement("option");
  anyOption.value = "";
  anyOption.textContent = "(todos)";
  refs.measurePoint.appendChild(anyOption);

  if (!def) return;
  const points = def.discovered_tag_values?.MeasurePoint || [];
  for (const point of points) {
    const option = document.createElement("option");
    option.value = point;
    option.textContent = point;
    refs.measurePoint.appendChild(option);
  }
}

function renderTagFilters(state) {
  const def = getMeasurementDef();
  refs.tagFilters.innerHTML = "";
  if (!def) return;

  for (const tag of def.expected_tags || []) {
    if (tag === "MeasurePoint") continue;

    const wrapper = document.createElement("div");
    wrapper.className = "tag-item";

    const label = document.createElement("label");
    label.textContent = tag;

    const select = document.createElement("select");
    select.dataset.tagName = tag;

    const anyOption = document.createElement("option");
    anyOption.value = "";
    anyOption.textContent = "(todos)";
    select.appendChild(anyOption);

    const values = def.discovered_tag_values?.[tag] || [];
    values.forEach((value) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      select.appendChild(option);
    });

    const fromState = state?.tagValues?.[tag];
    if (fromState != null) {
      select.value = fromState;
    }

    wrapper.appendChild(label);
    wrapper.appendChild(select);
    refs.tagFilters.appendChild(wrapper);
  }
}

function renderFieldList(selected = []) {
  const def = getMeasurementDef();
  refs.fieldList.innerHTML = "";
  if (!def) return;

  const set = new Set(selected);
  const fields = def.expected_fields || [];
  fields.forEach((field) => {
    const row = document.createElement("label");
    row.className = "field-item";

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = field;
    checkbox.checked = set.size ? set.has(field) : true;

    const text = document.createElement("span");
    text.textContent = field;

    row.appendChild(checkbox);
    row.appendChild(text);
    refs.fieldList.appendChild(row);
  });
}

function getSelectedFields() {
  return Array.from(refs.fieldList.querySelectorAll('input[type="checkbox"]:checked')).map(
    (el) => el.value
  );
}

function getTagFilterValues() {
  const values = {};
  refs.tagFilters.querySelectorAll("select[data-tag-name]").forEach((select) => {
    if (select.value) {
      values[select.dataset.tagName] = select.value;
    }
  });
  return values;
}

function buildPayload() {
  const filters = getTagFilterValues();
  if (refs.measurePoint.value) {
    filters.MeasurePoint = refs.measurePoint.value;
  }

  let start = refs.presetRange.value;
  let stop = "now()";

  if (refs.presetRange.value === "custom") {
    const isoStart = bogotaInput(refs.startTime.value);
    const isoStop = bogotaInput(refs.stopTime.value);
    if (!isoStart || !isoStop) {
      throw new Error("Debes definir inicio y fin validos para rango custom");
    }
    start = isoStart;
    stop = isoStop;
  }

  if (!getSelectedFields().length) throw new Error("Seleccione al menos un campo");
  const payload = {
    measurement: refs.measurement.value,
    fields: getSelectedFields(),
    filters,
    start,
    stop,
    mode: refs.queryMode.value,
    max_points: Number(refs.maxPoints.value || 5000),
  };

  if (refs.queryMode.value === "aggregate" && refs.every.value.trim()) {
    payload.every = refs.every.value.trim();
  }

  return payload;
}

function renderStats(result) {
  const chips = [
    `Medici\u00f3n ${result.measurement}`,
    `Series ${result.series_count}`,
    `Puntos ${result.points}`,
    `modo: ${result.aggregate.waveform_exact ? "RAW sin reduccion" : (result.aggregate.applied ? "RESUMEN agregado" : "series")}`,
    `reduccion: ${result.aggregate.decimated ? "SI" : "no"}`,
    `every: ${result.aggregate.every || "raw"}`,
    `${result.stats.incremental ? "Consulta incremental" : "Consulta completa"} ${result.stats.query_ms} ms`,
    `Respuesta ${result.stats.response_kb} kB`,
    ...(result.stats.incremental ? [`Puntos recibidos en delta: ${result.stats.delta_points}`] : []),
  ];

  const cadence = result.series.map(s => s.cadence).filter(Boolean);
  const intervals = cadence.map(x => x.median_interval_us).filter(Number.isFinite);
  if (intervals.length) {
    const lo = Math.min(...intervals), hi = Math.max(...intervals);
    chips.push(`Mediana delta t: ${lo.toFixed(1)}–${hi.toFixed(1)} us (por serie)`);
    chips.push(`Series con saltos > 1.5 x intervalo nominal: ${cadence.filter(x => x.gaps_gt_1_5_nominal > 0).length}/${cadence.length}`);
  }
  refs.queryStats.innerHTML = chips
    .map((chip) => `<span class="metric-chip">${chip}</span>`)
    .join("");
}

function viewOptions() {
  return { harmonicMode: refs.harmonicMode.value, timeAxis: refs.timeAxis.value,
    clarkeView: refs.clarkeView.value };
}

async function loadAndRender(automatic = false) {
  if (exporting || queryInProgress || schemaInProgress || currentView !== "wave" ||
      (automatic && (chartManager.selectionLocked || document.hidden))) return;
  queryInProgress = true;
  refs.loadNow.disabled = true;
  try {
    const payload = buildPayload();
    const identity = JSON.stringify(payload);
    setStatus("Consultando InfluxDB…");
    const started = performance.now();
    const result = await queryLive(api, payload, chartManager.lastPayload, automatic, displayedQuery, started - lastWaveFetch);
    if (exporting || currentView !== "wave" || (automatic && chartManager.selectionLocked) ||
        JSON.stringify(buildPayload()) !== identity) return;
    chartManager.render(result, viewOptions());
    displayedQuery = payload;
    lastWaveFetch = started;
    renderStats(result);
    setStatus(result.points === 0 ? "Sin datos en el intervalo." :
      `${result.series_count} series · ${result.points} puntos${result.aggregate.applied ? " · Resumen agregado" : ""}`);
    saveState();
  } finally {
    queryInProgress = false;
    refs.loadNow.disabled = false;
  }
}

function setupAutoRefresh() {
  clearInterval(refreshTimer);
  const interval = Math.min(30000, Math.max(1000, Number(refs.refreshMs.value || 2000)));
  refreshTimer = setInterval(() => {
    if (document.hidden || refs.autoRefresh.value !== "on") return;
    if (currentView === "stored" && analysis.storedScope.value === "latest" && Date.now() >= nextStoredRefresh) {
      runHarmonics().catch(error => harmonicStatus(error.message, true));
    } else if (currentView === "wave") {
      loadAndRender(true).catch(error => setStatus(error.message, true));
    }
  }, interval);
}

function harmonicStatus(message, error = false) {
  analysis.harmonicStatus.textContent = message;
  analysis.harmonicStatus.classList.toggle("quality-invalid", error);
}

function setHarmonicPoints(schema) {
  const picked = analysis.harmonicPoint.value;
  const points = schema.measurements.Measurements?.discovered_tag_values?.MeasurePoint || [];
  analysis.harmonicPoint.replaceChildren(new Option("Selecciona un punto", ""), ...points.map(p => new Option(p, p)));
  if (Array.from(analysis.harmonicPoint.options).some(option => option.value === picked)) analysis.harmonicPoint.value = picked;
}

function formatNs(ns) {
  const exact = BigInt(ns);
  return bogotaTimestamp(Number(exact / 1000n), Number(exact % 1000n));
}

function windowTimes(window) {
  function instant(ns) {
    const n = BigInt(ns);
    const seconds = new Date(Number(n / 1000000000n) * 1000).toISOString().slice(0,19);
    return {utc:seconds+"."+String(n%1000000000n).padStart(9,"0")+"Z",
      colombia:formatNs(ns).replace(" ","T")+"-05:00"};
  }
  return {start:instant(window.start_ns),end:instant(window.end_ns)};
}

function renderSpectrum(event, snapshot) {
  const host = snapshot?.host ?? analysis.harmonicResult;
  host.replaceChildren();
  const result = snapshot?.result ?? harmonicResults[currentView];
  if (!result || (!snapshot && result.measure_point !== analysis.harmonicPoint.value)) return;
  const window = result.window;
  const channel = snapshot?.channel ?? result.channels.find(c => c.signal === analysis.harmonicSignal.value && c.phase === analysis.harmonicPhase.value);
  if (!channel) return;
  const details = document.createElement("div");
  details.className = `chart-meta quality-${window.quality}`;
  const qualityLabel = window.quality;
  const age = (snapshot?.view ?? currentView) === "stored" ? (Date.now() - Number(BigInt(window.end_ns) / 1000000n)) / 1000 : null;
  const labels = [
    `${result.measure_point} · ${channel.signal === "voltages" ? "Voltage" : "Current"} ${channel.phase}`,
    `A ${formatNs(window.start_ns)} · B ${formatNs(window.end_ns)} (UTC-05:00)`,
    `THD ${channel.thd_percent == null ? "—" : channel.thd_percent.toFixed(3) + "%"} · ` +
      `f₀ nominal ${window.f0_hz ?? 60} Hz · observed ${window.observed_f0_hz?.toFixed(3) ?? "—"} Hz`,
    `Samples: ${window.received_samples ?? "—"} received / ${window.expected_samples ?? "—"} expected · ` +
      `fₛ ${window.sampling_hz?.toFixed(2) ?? "—"} Hz · coverage ${window.coverage == null ? "—" : (100 * window.coverage).toFixed(1) + "%"}`,
    `Quality: ${qualityLabel} · ${window.method}${window.quality_reasons?.length ? " · " + window.quality_reasons.join(", ") : ""}`,
  ];
  if (age !== null) labels.push(`Spectrum age ${age.toFixed(1)} s`);
  if (window.absolute_clock) labels.push("Absolute time: "+window.absolute_clock+" · Relative time: "+window.relative_clock);
  details.append(...labels.map(text => Object.assign(document.createElement("div"), {textContent: text})));
  host.append(details);
  const percent = analysis.harmonicScale.value === "percent";
  const unit = percent ? "%" : channel.unit || "source units";
  const rows = channel.orders.filter(row => (!analysis.hideFundamental.checked || row[0] !== 1) &&
    Number.isFinite(row[percent ? 3 : 1]));
  if (!rows.length) return;
  const frame = document.createElement("div");
  frame.className = "harmonic-bars";
  const bars = document.createElement("div");
  bars.className = "harmonic-axis";
  bars.setAttribute("role", "img");
  bars.setAttribute("aria-label", `${percent ? "Percentage" : "RMS"} spectrum, phase ${channel.phase}, ${unit}`);
  const maximum = Math.max(1e-12, ...rows.map(row => row[percent ? 3 : 1]));
  for (const row of rows) {
    const [order, rms, phase, ratio] = row;
    const value = percent ? ratio : rms;
    const col = document.createElement("div");
    col.className = "harmonic-col";
    col.title = `H${order} · RMS ${rms.toPrecision(5)} ${channel.unit || "source units"} · ` +
      `${ratio?.toFixed(2) ?? "—"}% · phase ${phase?.toFixed(1) ?? "—"}°`;
    const track = document.createElement("div");
    track.className = "harmonic-col-track";
    const fill = document.createElement("div");
    fill.className = "harmonic-col-fill";
    fill.style.cssText = `height:${100 * value / maximum}%;background:#0b6aa2`;
    track.append(fill);
    col.append(Object.assign(document.createElement("span"), {className: "harmonic-col-value", textContent: value.toPrecision(3)}),
      track, Object.assign(document.createElement("span"), {className: "harmonic-col-order", textContent: `H${order}`}));
    bars.append(col);
  }
  frame.append(bars);
  host.append(frame);
  const axisLabel = document.createElement("div");
  axisLabel.className = "chart-meta";
  axisLabel.textContent = "Harmonic Order | " +
    (percent ? "Magnitude (% of Fundamental)" :
    "RMS Magnitude (" + unit + ")");
  host.append(axisLabel);

}

async function runHarmonics() {
  const view = currentView;
  const mp = analysis.harmonicPoint.value;
  const scope = analysis.storedScope.value;
  const selection = chartManager.selectionInfo();
  if (view === "wave" || queryInProgress || schemaInProgress) return;
  if (!mp) { harmonicStatus("Selecciona un MeasurePoint."); return; }
  const payload = {measure_point: mp};
  if (view === "stored") payload.scope = scope;
  if (view === "calculated" || scope === "selection") {
    if (!selection || selection.point !== mp) {
      harmonicStatus("Selecciona A–B en una serie Raw del mismo MeasurePoint.", true);
      return;
    }
    Object.assign(payload, {start_ns: selection.startNs, end_ns: selection.endNs});
  } else if (scope === "historical") {
    payload.timestamp_ns = bogotaInput(analysis.harmonicHistory.value);
    if (!payload.timestamp_ns) { harmonicStatus("Ingresa una fecha y hora de Colombia.", true); return; }
  }
  queryInProgress = true;
  analysis.harmonicRun.disabled = true;
  nextStoredRefresh = Date.now() + 5000;
  harmonicStatus("Consultando…");
  try {
    pendingHarmonics = api.queryHarmonics(view === "calculated" ? "calculate" : "stored", payload);
    const result = await pendingHarmonics;
    if (currentView !== view || analysis.harmonicPoint.value !== mp ||
        (view === "stored" && scope !== analysis.storedScope.value)) return;
    if (result.status === "ok") {
      harmonicResults[view] = result;
      spectrumQueries[view] = JSON.stringify(payload);
      harmonicStatus(view === "stored" ? "Espectro recuperado." : "Cálculo completado.");
    } else {
      const previous = harmonicResults[view];
      const keep = view === "stored" && scope === "latest" && previous?.measure_point === mp;
      if (!keep) harmonicResults[view] = null;
      harmonicStatus(keep ? "Sin espectro completo nuevo. Se conserva el último." : "Sin muestras o espectros en el intervalo.");
    }
    renderSpectrum();
  } catch (error) {
    if (currentView === view && analysis.harmonicPoint.value === mp) renderSpectrum();
    throw error;
  } finally {
    queryInProgress = false;
    analysis.harmonicRun.disabled = false;
    pendingHarmonics = null;
  }
}

function changeView(view) {
  currentView = view;
  document.getElementById("compareStored").hidden = view !== "stored";
  document.querySelectorAll("[data-view]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.view === view)));
  analysis.controls.hidden = view !== "wave";
  refs.queryStats.hidden = view !== "wave";
  refs.charts.hidden = view !== "wave";
  analysis.harmonicPanel.hidden = view === "wave";
  analysis.storedScopeWrap.hidden = view !== "stored";
  analysis.historyWrap.hidden = view !== "stored" || analysis.storedScope.value !== "historical";
  analysis.harmonicRun.textContent = view === "stored" ? "Consultar espectro" : "Calcular A–B";
  if (view === "wave") {
    chartManager.updateView(viewOptions());
    return;
  }
  const point = chartManager.selectionInfo()?.point;
  if (!analysis.harmonicPoint.value && point) analysis.harmonicPoint.value = point;
  harmonicStatus(view === "calculated" ? "El cálculo usa la selección A–B." : "");
  renderSpectrum();
  if (view === "stored" && analysis.storedScope.value === "latest") runHarmonics().catch(error => harmonicStatus(error.message, true));
}

async function loadSchema(forceRefresh = false) {
  if (schemaInProgress || queryInProgress) return;
  schemaInProgress = true;
  refs.refreshSchema.disabled = true;
  setStatus("Cargando metadata…");
  let schema;
  try {
    schema = await api.getSchema(forceRefresh);
  } finally {
    refs.refreshSchema.disabled = false;
    schemaInProgress = false;
  }
  schemaCache = schema;
  setHarmonicPoints(schema);

  const saved = loadState();
  populateMeasurementSelect(schema);

  if (saved?.measurement && schema.measurements[saved.measurement]) {
    refs.measurement.value = saved.measurement;
  }

  renderMeasurePoints();
  renderTagFilters(saved);
  renderFieldList(saved?.selectedFields || []);

  if (saved) {
    // Do not restore stale EC2 addresses from previous browser sessions.
    refs.timeAxis.value = saved.timeAxis || "utc";
    refs.clarkeView.value = saved.clarkeView === "all" ? "all" : "selection";
    refs.presetRange.value = saved.presetRange || refs.presetRange.value;
    refs.startTime.value = saved.startTime || refs.startTime.value;
    refs.stopTime.value = saved.stopTime || refs.stopTime.value;
    refs.queryMode.value = saved.queryMode || refs.queryMode.value;
    refs.harmonicMode.value = saved.harmonicMode || refs.harmonicMode.value;
    refs.every.value = saved.every || refs.every.value;
    refs.maxPoints.value = saved.maxPoints || refs.maxPoints.value;
    refs.autoRefresh.value = saved.autoRefresh || refs.autoRefresh.value;
    refs.refreshMs.value = saved.refreshMs || refs.refreshMs.value;
    if (saved.measurePoint) {
      refs.measurePoint.value = saved.measurePoint;
    }
  }

  toggleCustomRangeInputs();
  toggleHarmonicControls();
  setStatus("Metadata cargada");
}

function selectFieldsByPredicate(predicate) {
  refs.fieldList.querySelectorAll('input[type="checkbox"]').forEach((input) => {
    input.checked = predicate(input.value);
  });
}

function bindEvents() {
  document.getElementById("compareStored").onclick = async () => {
    const saved = harmonicResults.stored;
    if (queryInProgress || !saved || saved.measure_point !== analysis.harmonicPoint.value) return;
    const query = {measure_point:saved.measure_point,start_ns:saved.window.start_ns,end_ns:saved.window.end_ns};
    changeView("calculated");
    queryInProgress = true;
    try {
      const result = await api.queryHarmonics("calculate",query);
      harmonicResults.calculated = result.status==="ok" ? result : null;
      spectrumQueries.calculated = JSON.stringify(query);
      renderSpectrum();
      harmonicStatus(result.status==="ok" ? "Ventana almacenada recalculada." : "Sin muestras en la ventana almacenada.");
    } catch(error) { harmonicStatus(error.message,true); }
    finally { queryInProgress=false; }
  };
  refs.unlockCursor.addEventListener("click", () => chartManager.setSelectionLocked(!chartManager.selectionLocked));
  analysis.activeCursor.addEventListener("change", () => { chartManager.activeCursor = Number(analysis.activeCursor.value); });
  document.querySelectorAll("[data-cycles]").forEach(button => button.addEventListener("click", () =>
    chartManager.selectCycles(button.dataset.cycles === "all" ? "all" : Number(button.dataset.cycles))));
  document.querySelectorAll("[data-view]").forEach(button => button.addEventListener("click", () => changeView(button.dataset.view)));
  analysis.harmonicRun.addEventListener("click", () => runHarmonics().catch(error => harmonicStatus(error.message, true)));
  [analysis.harmonicSignal, analysis.harmonicPhase, analysis.harmonicScale, analysis.hideFundamental]
    .forEach(el => el.addEventListener("change", renderSpectrum));
  [analysis.harmonicPoint, analysis.storedScope].forEach(el => el.addEventListener("change", () => changeView(currentView)));
  [refs.timeAxis, refs.clarkeView].forEach(el => el.addEventListener("change", () => {
    saveState();
    chartManager.updateView(viewOptions());
  }));
  refs.measurement.addEventListener("change", () => {
    chartManager.unlockSelection();
    renderMeasurePoints();
    renderTagFilters(loadState());
    renderFieldList();

    if (refs.measurement.value === "HarmonicEstimation" || refs.measurement.value === "Harmonics") {
      selectFieldsByPredicate((field) => field === "amplitude");
    }

    if (refs.measurement.value === "Harmonics") {
      selectFieldsByPredicate((field) => field === "amplitude" || field === "THD_percent");
    }

    toggleHarmonicControls();
    saveState();
  });

  refs.presetRange.addEventListener("change", () => {
    toggleCustomRangeInputs();
    saveState();
  });

  refs.selectAllFields.addEventListener("click", () => {
    selectFieldsByPredicate(() => true);
    saveState();
  });

  refs.clearFields.addEventListener("click", () => {
    selectFieldsByPredicate(() => false);
    saveState();
  });

  refs.selectVoltageCurrent.addEventListener("click", () => {
    selectFieldsByPredicate((field) => {
      return (
        field.startsWith("V_") ||
        field.startsWith("I_") ||
        field.endsWith("_v") ||
        field.endsWith("_i")
      );
    });
    saveState();
  });

  refs.loadNow.addEventListener("click", () => {
    loadAndRender().catch((err) => {
      setStatus(err.message, true);
    });
  });

  refs.refreshSchema.addEventListener("click", () => {
    loadSchema(true)
      .then(() => loadAndRender())
      .catch((err) => setStatus(err.message, true));
  });

  [
    refs.apiBase,
    refs.measurePoint,
    refs.queryMode,
    refs.harmonicMode,
    refs.every,
    refs.maxPoints,
    refs.autoRefresh,
    refs.refreshMs,
    refs.startTime,
    refs.stopTime,
  ].forEach((el) => {
    el.addEventListener("change", () => {
      saveState();
      setupAutoRefresh();
    });
  });

  refs.fieldList.addEventListener("change", saveState);
  refs.tagFilters.addEventListener("change", saveState);
}

async function boot() {
  bindEvents();
  await loadSchema(false);
  setupAutoRefresh();
  await loadAndRender();
}

boot().catch((err) => {
  setStatus(err.message, true);
});

const evidenceButton = document.querySelector("#saveEvidence");
const evidenceStatus = document.querySelector("#evidenceStatus");
evidenceButton.onclick = async () => {
  if (exporting || schemaInProgress || queryInProgress) {
    evidenceStatus.textContent = "Espera a que termine la consulta actual."; return;
  }
  const selection=chartManager.selectionInfo();
  const mp=selection?.point;
  const wave=chartManager.lastPayload;
  if(!mp || !wave?.aggregate?.waveform_exact || !displayedQuery || !selection?.startNs || !selection?.endNs) {
    evidenceStatus.textContent="Selecciona un MeasurePoint, carga una serie Raw y define A y B.";return;
  }
  const ab={start_ns:selection.startNs,end_ns:selection.endNs};
  if(BigInt(ab.end_ns)<=BigInt(ab.start_ns)){evidenceStatus.textContent="B debe ser posterior a A.";return;}
  clearInterval(refreshTimer); exporting=true;
  chartManager.setSelectionLocked(true);
  const main=document.querySelector("main");main.inert=true;
  const host=document.createElement("div");
  host.style.cssText="position:absolute;left:-20000px;top:0;width:1100px;background:white";
  document.body.append(host);
  try {
    const interval=[selection.start,selection.end];
    const meta={...dates(),MeasurePoint:mp,export_scope:"cursor_AB_half_open",visible_start_us:interval[0],visible_end_us:interval[1],
      duration_us:interval[1]-interval[0],cursors:ab,mode:"raw",nominal_hz:60,nominal_sampling_hz:4800,
      view:{...viewOptions(),clarkeView:"selection"},series:{},spectra:{},images:[],data_files:[],omitted:[],chart_settings:{}};
    const labels=[mp+" · Raw · 60 Hz", "A "+formatNs(ab.start_ns)+" · B "+formatNs(ab.end_ns)+" (UTC-05:00)",
      "Selected interval [A, B) · "+((selection.end-selection.start)/1000).toFixed(3)+" ms"];
    const images={},dataFiles={};
    const omit=(chart,reason)=>meta.omitted.push({chart,status:"NO DATA",reason});
    const add=(title,element,filename)=>{const name=filename||String(meta.images.length+1).padStart(2,"0")+"_"+safeName(title)+".png";
      images[name]=capture(element,[title,...labels]);meta.images.push(name);};
    const saveData=(name,content)=>{dataFiles[name]=content;meta.data_files.push(name);};
    const required={Measurements:["V_PhaseA","V_PhaseB","V_PhaseC","I_PhaseA","I_PhaseB","I_PhaseC"],
      ClarkeMeasurements:["alpha_v","beta_v","zero_v","alpha_i","beta_i","zero_i"]};
    for(const measurement of ["Measurements","ClarkeMeasurements","latency","throughput"]) {
      const manager=new ChartManager(host);
      try {
        evidenceStatus.textContent="Consultando A-B: "+measurement;
        const def=schemaCache.measurements[measurement];if(!def)throw Error("Medicion ausente del catalogo");
        const scoped=def.expected_tags?.includes("MeasurePoint");
        const fields=(required[measurement]||def.expected_fields||[]).filter(f=>def.expected_fields.includes(f));
        if(!fields.length)throw Error("Sin campos disponibles");
        const query={measurement,fields,filters:scoped?{MeasurePoint:mp}:{},start:ab.start_ns,stop:ab.end_ns,mode:"raw",max_points:Math.max(2000,displayedQuery.max_points)};
        // Fresh A-B queries; never reuse the full visible buffer or original zoom.
        const result=cropAB(await api.querySeries(query),ab);
        if(!result.series.length)throw Error("Sin series en A-B");
        meta.series[measurement]={aggregate:result.aggregate,scope:scoped?mp:"consumidores",points:result.points,
          channels:result.series.map(({id,field,unit,tags,cadence,values},series_index)=>({series_index,id,field,unit,tags,cadence,sample_count:values.length}))};
        saveData(measurement+"_AB.csv",seriesCSV(result));
        for(const f of fields)if(!result.series.some(s=>s.field===f))omit(measurement+" · "+f,"Campo sin datos");
        manager.render(result,meta.view);manager.selection=interval;manager.visibleWindow=interval;
        await new Promise(requestAnimationFrame);
        for(const [title,chart] of manager.charts) {
          if(chart.plot){const origin=chart.plot.__origin;if(Number.isFinite(origin))chart.plot.setScale("x",{min:interval[0]-origin,max:interval[1]-origin});chart.plot.redraw();}
          manager.visibleWindow=interval;chart.refresh?.();
          await new Promise(requestAnimationFrame);
          if(chart.plot)meta.chart_settings[measurement+"/"+title]={axes:Object.fromEntries(Object.entries(chart.plot.scales).map(([k,s])=>[k,[s.min,s.max]])),relative_origin_us:chart.plot.__origin};
          if(!chart.card.querySelector("canvas,.harmonic-bars")||(chart.plane&&!chart.points?.length)){omit(title,"Sin datos representables");continue;}
          add(title,chart.card);
        }
      }catch(error){omit(measurement,error.message);}finally{manager.clear();host.replaceChildren();}
    }
    host.className="export-spectrum";
    for(const view of ["calculated","stored"]) {
      try {
        evidenceStatus.textContent="Consultando armonicos A-B: "+view;
        const query={measure_point:mp,...ab,...(view==="stored"?{scope:"selection"}:{})};
        const result=view==="stored"?await storedInside(api,mp,ab):await api.queryHarmonics("calculate",query);
        if(result.status!=="ok")throw Error("Sin espectro completo");
        const lo=BigInt(result.window.start_ns),hi=BigInt(result.window.end_ns);
        if(lo<BigInt(ab.start_ns)||hi>BigInt(ab.end_ns)||hi<=lo)throw Error("Espectro fuera de A-B");
        meta.spectra[view]={query,window:result.window,interval:windowTimes(result.window),scale:analysis.harmonicScale.value,hide_fundamental:analysis.hideFundamental.checked,channels:[]};
        if(result.window.quality==="invalid")throw Error(result.window.quality_reasons?.join(", ")||"Invalid spectrum");
        saveData((view==="stored"?"Stored":"Calculated")+"_Harmonics_AB.json",JSON.stringify(result,null,2));
        for(const channel of result.channels){
          const title=`${view==="stored"?"Stored":"Calculated"} Harmonics ${channel.signal==="voltages"?"Voltage":"Current"} Phase ${channel.phase}`;
          renderSpectrum(null,{host,result,view,channel});
          if(!host.querySelector(".harmonic-col")){omit(title,"Sin ordenes visibles");continue;}
          add(title,host,title.replaceAll(" ","_")+".png");
          meta.spectra[view].channels.push({signal:channel.signal,phase:channel.phase,unit:channel.unit,thd_percent:channel.thd_percent});
        }
      }catch(error){omit(view,error.message);}
    }
    evidenceStatus.textContent="Guardando archivos A-B";
    const path=await persist(meta,images,false,dataFiles);
    evidenceStatus.textContent=(meta.omitted.length?"Exportacion parcial":"Exportacion completada")+" A-B · "+meta.images.length+" imagenes · "+meta.data_files.length+" archivos de datos · "+path;
  }catch(error){evidenceStatus.textContent=error.message;}
  finally{host.remove();main.inert=false;exporting=false;setupAutoRefresh();}
};
