import { ApiClient } from "./api.js?v=20261126-waveform-v3";
import { ChartManager } from "./chart_manager.js?v=20261126-waveform-v3";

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
  nominalHz: document.getElementById("nominalHz"),
  clarkeViewWrap: document.getElementById("clarkeViewWrap"),
  nominalHzWrap: document.getElementById("nominalHzWrap"),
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
chartManager.onSelection = (epoch, locked) => {
  refs.selectionText.textContent = epoch == null ? "Mueva el cursor sobre una grafica temporal." :
    `${locked ? "Cursor fijo" : "Cursor"}: ${new Date(Math.floor(epoch / 1000)).toISOString().slice(0,-1)}${String(epoch % 1000).padStart(3,"0")}Z`;
  if (locked && refs.autoRefresh.value !== "off") {
    refs.autoRefresh.value = "off";
    setupAutoRefresh();
    saveState();
  }
};
const api = new ApiClient(() => refs.apiBase.value.trim().replace(/\/$/, ""));

let schemaCache = null;
let refreshTimer = null;
let queryInProgress = false;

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
    nominalHz: refs.nominalHz.value,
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
  refs.nominalHzWrap.hidden = !clarke;
  refs.selectionBar.hidden = !clarke;
  refs.waveformNotice.textContent = ["Measurements", "ClarkeMeasurements"].includes(current) ?
    "Raw conserva las muestras devueltas por InfluxDB. Para inspeccionar 60 Hz use 100–200 ms. Los tiempos de replay COMTRADE son sinteticos; no certifican GNSS/PTP." : "";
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

function toIsoFromLocal(localValue) {
  if (!localValue) return null;
  const dt = new Date(localValue + "Z");
  if (Number.isNaN(dt.getTime())) return null;
  return dt.toISOString();
}

function buildPayload() {
  const filters = getTagFilterValues();
  if (refs.measurePoint.value) {
    filters.MeasurePoint = refs.measurePoint.value;
  }

  let start = refs.presetRange.value;
  let stop = "now()";

  if (refs.presetRange.value === "custom") {
    const isoStart = toIsoFromLocal(refs.startTime.value);
    const isoStop = toIsoFromLocal(refs.stopTime.value);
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
    `measurement: ${result.measurement}`,
    `series: ${result.series_count}`,
    `points: ${result.points}`,
    `modo: ${result.aggregate.waveform_exact ? "RAW sin reduccion" : (result.aggregate.applied ? "RESUMEN agregado" : "series")}`,
    `reduccion: ${result.aggregate.decimated ? "SI" : "no"}`,
    `every: ${result.aggregate.every || "raw"}`,
    `query_ms: ${result.stats.query_ms}`,
    `resp_kb: ${result.stats.response_kb}`,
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
    clarkeView: refs.clarkeView.value, nominalHz: Number(refs.nominalHz.value) || 60 };
}

async function loadAndRender(automatic = false) {
  if (queryInProgress) return;
  queryInProgress = true;
  try {
    const payload = buildPayload();
    setStatus("Consultando Influx...");
    const result = await api.querySeries(payload);
    if (automatic && chartManager.selectionLocked) return;
    chartManager.render(result, viewOptions());
    renderStats(result);
    setStatus(`OK - ${result.series_count} series, ${result.points} puntos${result.aggregate.applied ? " | RESUMEN, no forma de onda original" : ""}`);
    saveState();
  } finally { queryInProgress = false; }
}

function setupAutoRefresh() {
  if (refreshTimer) {
    clearInterval(refreshTimer);
    refreshTimer = null;
  }

  if (refs.autoRefresh.value !== "on") return;

  const refreshMs = Math.max(200, Number(refs.refreshMs.value || 1000));
  refreshTimer = setInterval(() => {
    loadAndRender(true).catch((err) => {
      setStatus(err.message, true);
    });
  }, refreshMs);
}

async function loadSchema(forceRefresh = false) {
  setStatus("Cargando metadata...");
  const schema = await api.getSchema(forceRefresh);
  schemaCache = schema;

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
    refs.clarkeView.value = saved.clarkeView || "cycle";
    refs.nominalHz.value = saved.nominalHz || "60";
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
  refs.unlockCursor.addEventListener("click", () => chartManager.unlockSelection());
  [refs.timeAxis, refs.clarkeView, refs.nominalHz].forEach(el => el.addEventListener("change", () => {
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
  await loadAndRender();
  setupAutoRefresh();
}

boot().catch((err) => {
  setStatus(err.message, true);
});
