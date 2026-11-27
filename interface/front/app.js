import { ApiClient } from "./api.js?v=20261127-analysis";
import { ChartManager } from "./chart_manager.js?v=20261127-analysis";

import { bogotaInput, bogotaTimestamp } from "./selection.js";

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
  const quality = selection.coverage == null ? "cadencia sin estimar" :
    `${(selection.coverage * 100).toFixed(1)}% de cobertura estimada · ${selection.gaps} saltos`;
  refs.selectionText.textContent = `A ${bogotaTimestamp(selection.start, selection.startTail)} · ` +
    `B ${bogotaTimestamp(selection.end, selection.endTail)} (Colombia) · ` +
    `Δ ${duration.toFixed(3)} ms · ${selection.selected.length} muestras ${selection.point || ""} · ` +
    `${selection.cycles.toFixed(2)} ciclos a 60 Hz · ${quality}`;
};
const api = new ApiClient(() => refs.apiBase.value.trim().replace(/\/$/, ""));

let schemaCache = null;
let refreshTimer = null;
let queryInProgress = false;
let schemaInProgress = false;
let currentView = "wave";
let nextStoredRefresh = 0;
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
    `Consulta ${result.stats.query_ms} ms`,
    `Respuesta ${result.stats.response_kb} kB`,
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
  if (queryInProgress || schemaInProgress || currentView !== "wave" ||
      (automatic && (chartManager.selectionLocked || document.hidden))) return;
  queryInProgress = true;
  refs.loadNow.disabled = true;
  try {
    const payload = buildPayload();
    const identity = JSON.stringify(payload);
    setStatus("Consultando InfluxDB…");
    const result = await api.querySeries(payload);
    if (currentView !== "wave" || (automatic && chartManager.selectionLocked) ||
        JSON.stringify(buildPayload()) !== identity) return;
    chartManager.render(result, viewOptions());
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

function renderSpectrum() {
  const host = analysis.harmonicResult;
  host.replaceChildren();
  const result = harmonicResults[currentView];
  if (!result || result.measure_point !== analysis.harmonicPoint.value) return;
  const window = result.window;
  const channel = result.channels.find(c => c.signal === analysis.harmonicSignal.value && c.phase === analysis.harmonicPhase.value);
  if (!channel) return;
  const details = document.createElement("div");
  details.className = `chart-meta quality-${window.quality}`;
  const qualityLabel = {valid: "válida", degraded: "degradada", invalid: "inválida"}[window.quality];
  const age = currentView === "stored" ? (Date.now() - Number(BigInt(window.end_ns) / 1000000n)) / 1000 : null;
  const labels = [
    `${result.measure_point} · ${channel.signal === "voltages" ? "Tensión" : "Corriente"} ${channel.phase}`,
    `A ${formatNs(window.start_ns)} · B ${formatNs(window.end_ns)} (Colombia)`,
    `THD ${channel.thd_percent == null ? "—" : channel.thd_percent.toFixed(3) + "%"} · ` +
      `f₀ nominal ${window.f0_hz ?? 60} Hz · observada ${window.observed_f0_hz?.toFixed(3) ?? "—"} Hz`,
    `Muestras ${window.received_samples ?? "—"} recibidas / ${window.expected_samples ?? "—"} esperadas · ` +
      `fₛ ${window.sampling_hz?.toFixed(2) ?? "—"} Hz · cobertura ${window.coverage == null ? "—" : (100 * window.coverage).toFixed(1) + "%"}`,
    `Calidad ${qualityLabel} · ${window.method}${window.quality_reasons?.length ? " · " + window.quality_reasons.join(", ") : ""}`,
  ];
  if (age !== null) labels.push(`Antigüedad del espectro ${age.toFixed(1)} s`);
  details.append(...labels.map(text => Object.assign(document.createElement("div"), {textContent: text})));
  host.append(details);
  const percent = analysis.harmonicScale.value === "percent";
  const unit = percent ? "%" : channel.unit || "unidad de origen";
  const rows = channel.orders.filter(row => (!analysis.hideFundamental.checked || row[0] !== 1) &&
    Number.isFinite(row[percent ? 3 : 1]));
  if (!rows.length) return;
  const frame = document.createElement("div");
  frame.className = "harmonic-bars";
  const bars = document.createElement("div");
  bars.className = "harmonic-axis";
  bars.setAttribute("role", "img");
  bars.setAttribute("aria-label", `Espectro ${percent ? "porcentual" : "RMS"} de ${channel.phase}, ${unit}`);
  const maximum = Math.max(1e-12, ...rows.map(row => row[percent ? 3 : 1]));
  for (const row of rows) {
    const [order, rms, phase, ratio] = row;
    const value = percent ? ratio : rms;
    const col = document.createElement("div");
    col.className = "harmonic-col";
    col.title = `H${order} · RMS ${rms.toPrecision(5)} ${channel.unit || "unidad de origen"} · ` +
      `${ratio?.toFixed(2) ?? "—"}% · fase ${phase?.toFixed(1) ?? "—"}°`;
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
    const result = await api.queryHarmonics(view === "calculated" ? "calculate" : "stored", payload);
    if (currentView !== view || analysis.harmonicPoint.value !== mp ||
        (view === "stored" && scope !== analysis.storedScope.value)) return;
    if (result.status === "ok") {
      harmonicResults[view] = result;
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
  }
}

function changeView(view) {
  currentView = view;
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
