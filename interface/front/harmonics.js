import { bogotaTimestamp } from "./selection.js";
import { ApiClient } from "./api.js";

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

const NON_ZERO_EPS = 1e-6;

const refs = {
    apiBase: document.getElementById("apiBase"),
    presetRange: document.getElementById("presetRange"),
    measurePoint: document.getElementById("measurePoint"),
    snapshotMode: document.getElementById("snapshotMode"),
    refreshMs: document.getElementById("refreshMs"),
    autoRefresh: document.getElementById("autoRefresh"),
    loadNow: document.getElementById("loadNow"),
    statusText: document.getElementById("statusText"),
    chartHost: document.getElementById("harmonicCharts"),
    thdPanel: document.getElementById("thdPanel"),
    rawOutput: document.getElementById("rawOutput"),
};

const api = new ApiClient(() => refs.apiBase.value.trim().replace(/\/$/, ""));
let timer = null;

function setStatus(text, isError = false) {
    refs.statusText.textContent = text;
    refs.statusText.style.color = isError ? "#b91c1c" : "#5d6a79";
}

function fmtEpochUs(epochUs) {
    const us = Number(epochUs);
    if (!Number.isFinite(us) || us <= 0) return "timestamp unavailable";
    return bogotaTimestamp(us) + " (UTC-05:00)";
}

function modeLabel() {
    return refs.snapshotMode.value === "avg" ? "Interval average" : "Latest timestamp";
}

function pickRepresentative(series, mode) {
    const values = Array.isArray(series?.values) ? series.values : [];
    const epochs = Array.isArray(series?.epoch_us) ? series.epoch_us : [];
    if (!values.length) return null;

    if (mode === "avg") {
        const numeric = values
            .map((value) => Number(value))
            .filter((value) => Number.isFinite(value));
        if (!numeric.length) return null;

        const sum = numeric.reduce((acc, value) => acc + value, 0);
        return {
            value: sum / numeric.length,
            epoch: epochs.length ? Number(epochs[epochs.length - 1]) : null,
        };
    }

    for (let i = values.length - 1; i >= 0; i -= 1) {
        const num = Number(values[i]);
        if (!Number.isFinite(num)) continue;
        return {
            value: num,
            epoch: i < epochs.length ? Number(epochs[i]) : null,
        };
    }

    return null;
}

function buildPayload() {
    const filters = {};
    if (refs.measurePoint.value) filters.MeasurePoint = refs.measurePoint.value;

    return {
        measurement: "Harmonics",
        fields: ["amplitude", "THD_percent"],
        filters,
        start: refs.presetRange.value,
        stop: "now()",
        mode: "raw",
        max_points: 50000,
    };
}

function buildSnapshot(result) {
    const mode = refs.snapshotMode.value === "avg" ? "avg" : "last";

    const ampBySignalOrder = new Map();
    const thdBySignal = new Map();
    const rawAmplitudeRows = [];

    let latestEpoch = 0;

    for (const series of result.series || []) {
        const rep = pickRepresentative(series, mode);
        if (!rep) continue;

        const signal = String(series.tags?.signal || "").toLowerCase();
        const order = Number(series.tags?.order);
        const field = String(series.field || "");

        if (Number.isFinite(rep.epoch) && rep.epoch > latestEpoch) {
            latestEpoch = rep.epoch;
        }

        if (field === "amplitude") {
            if (!Number.isFinite(order)) continue;

            const key = `${signal}|${order}`;
            if (!ampBySignalOrder.has(key)) {
                ampBySignalOrder.set(key, {
                    signal,
                    order,
                    values: [],
                    epochs: [],
                });
            }

            const bucket = ampBySignalOrder.get(key);
            bucket.values.push(rep.value);
            if (Number.isFinite(rep.epoch)) {
                bucket.epochs.push(rep.epoch);
            }

            rawAmplitudeRows.push({
                type: "amplitude",
                time_utc: fmtEpochUs(rep.epoch),
                MeasurePoint: String(series.tags?.MeasurePoint || ""),
                signal,
                order,
                amplitude: Number(rep.value.toFixed(9)),
            });
        }

        if (field === "THD_percent") {
            const key = signal || "unknown";
            if (!thdBySignal.has(key)) {
                thdBySignal.set(key, []);
            }
            thdBySignal.get(key).push(rep.value);
        }
    }

    const harmonicsBySignal = new Map();
    for (const bucket of ampBySignalOrder.values()) {
        const signal = bucket.signal || "unknown";
        if (!harmonicsBySignal.has(signal)) {
            harmonicsBySignal.set(signal, []);
        }

        const sum = bucket.values.reduce((acc, value) => acc + value, 0);
        const avg = sum / Math.max(1, bucket.values.length);

        harmonicsBySignal.get(signal).push({
            order: bucket.order,
            amplitude: avg,
            epoch: bucket.epochs.length ? Math.max(...bucket.epochs) : null,
        });
    }

    for (const rows of harmonicsBySignal.values()) {
        rows.sort((a, b) => a.order - b.order);
    }

    const thdSummary = {};
    const rawThdRows = [];

    for (const [signal, values] of thdBySignal.entries()) {
        if (!values.length) continue;
        const avg = values.reduce((acc, value) => acc + value, 0) / values.length;
        thdSummary[signal] = avg;
        rawThdRows.push({
            type: "THD_percent",
            signal,
            value: Number(avg.toFixed(9)),
            mode,
        });
    }

    return {
        mode,
        latestEpoch,
        harmonicsBySignal,
        thdSummary,
        rawRows: rawAmplitudeRows.concat(rawThdRows),
    };
}

function signalLabel(signal) {
    if (signal === "voltages") return "Voltage";
    if (signal === "currents") return "Current";
    return signal;
}

function buildNonZeroSummary(rows) {
    const nonZero = rows.filter((row) => Math.abs(Number(row.amplitude || 0)) > NON_ZERO_EPS);
    if (!nonZero.length) {
        return `Nonzero orders (>|${NON_ZERO_EPS}|): none`;
    }

    return `Nonzero orders (>|${NON_ZERO_EPS}|): ${nonZero
        .map((row) => `h${row.order}=${Number(row.amplitude).toFixed(6)}`)
        .join(" | ")}`;
}

function renderSignalChart(signal, rows, mode, latestEpoch) {
    const card = document.createElement("article");
    card.className = "chart-card";

    const head = document.createElement("div");
    head.className = "chart-head";

    const title = document.createElement("h3");
    title.textContent = `Harmonics ${signalLabel(signal)}`;

    const info = document.createElement("div");
    info.className = "chart-tooltip";
    info.textContent = `${mode === "avg" ? "Interval average" : "Latest timestamp"} | t_ref=${fmtEpochUs(latestEpoch)}`;

    head.appendChild(title);
    head.appendChild(info);

    const verify = document.createElement("div");
    verify.className = "chart-meta";
    verify.textContent = buildNonZeroSummary(rows);

    const bars = document.createElement("div");
    bars.className = "harmonic-bars";

    const axis = document.createElement("div");
    axis.className = "harmonic-axis";

    const maxAbs = Math.max(1e-9, ...rows.map((row) => Math.abs(row.amplitude)));

    rows.forEach((row, idx) => {
        const col = document.createElement("div");
        col.className = "harmonic-col";
        col.title = `h${row.order}: ${row.amplitude.toFixed(6)}`;

        const value = document.createElement("span");
        value.className = "harmonic-col-value";
        value.textContent = row.amplitude.toFixed(3);

        const track = document.createElement("div");
        track.className = "harmonic-col-track";

        const fill = document.createElement("div");
        fill.className = "harmonic-col-fill";
        const magnitude = Math.abs(row.amplitude);
        fill.style.height = `${Math.max(2, (magnitude / maxAbs) * 100)}%`;

        if (magnitude > NON_ZERO_EPS) {
            fill.style.backgroundColor = PALETTE[idx % PALETTE.length];
        } else {
            fill.style.backgroundColor = "#cbd5e1";
            fill.style.opacity = "0.45";
        }

        track.appendChild(fill);

        const label = document.createElement("span");
        label.className = "harmonic-col-order";
        label.textContent = `h${row.order}`;

        col.appendChild(value);
        col.appendChild(track);
        col.appendChild(label);
        axis.appendChild(col);
    });

    bars.appendChild(axis);
    card.appendChild(head);
    card.appendChild(verify);
    card.appendChild(bars);

    return card;
}

function renderBars(snapshot) {
    refs.chartHost.innerHTML = "";

    const voltages = snapshot.harmonicsBySignal.get("voltages") || [];
    const currents = snapshot.harmonicsBySignal.get("currents") || [];

    if (!voltages.length && !currents.length) {
        refs.chartHost.innerHTML = '<article class="chart-card"><div class="chart-meta">No harmonic data for the selected filters.</div></article>';
        return;
    }

    if (voltages.length) {
        refs.chartHost.appendChild(renderSignalChart("voltages", voltages, snapshot.mode, snapshot.latestEpoch));
    }

    if (currents.length) {
        refs.chartHost.appendChild(renderSignalChart("currents", currents, snapshot.mode, snapshot.latestEpoch));
    }
}

function renderThd(snapshot) {
    refs.thdPanel.innerHTML = "";

    const entries = Object.entries(snapshot.thdSummary);
    if (!entries.length) {
        refs.thdPanel.innerHTML = '<article class="chart-card"><div class="chart-meta">THD unavailable for the selected interval and filters.</div></article>';
        return;
    }

    const card = document.createElement("article");
    card.className = "chart-card";

    const head = document.createElement("div");
    head.className = "chart-head";

    const title = document.createElement("h3");
    title.textContent = "THD";

    const info = document.createElement("div");
    info.className = "chart-tooltip";
    info.textContent = `${modeLabel()} | t_ref=${fmtEpochUs(snapshot.latestEpoch)}`;

    head.appendChild(title);
    head.appendChild(info);

    const body = document.createElement("div");
    body.className = "metrics";

    entries
        .sort((a, b) => a[0].localeCompare(b[0]))
        .forEach(([signal, thd]) => {
            const chip = document.createElement("span");
            chip.className = "metric-chip";
            chip.textContent = `${signalLabel(signal)}: ${Number(thd).toFixed(4)} %`;
            body.appendChild(chip);
        });

    card.appendChild(head);
    card.appendChild(body);
    refs.thdPanel.appendChild(card);
}

function renderRaw(snapshot) {
    refs.rawOutput.textContent = snapshot.rawRows.length
        ? JSON.stringify(snapshot.rawRows, null, 2)
        : "[]";
}

function setOptions(selectEl, values) {
    const current = selectEl.value;
    selectEl.innerHTML = "";

    const any = document.createElement("option");
    any.value = "";
    any.textContent = "(todos)";
    selectEl.appendChild(any);

    values.forEach((value) => {
        const op = document.createElement("option");
        op.value = value;
        op.textContent = value;
        selectEl.appendChild(op);
    });

    if (current && values.includes(current)) {
        selectEl.value = current;
    }
}

function extractTagValues(schema, measurement, tag) {
    const values = schema?.measurements?.[measurement]?.discovered_tag_values?.[tag];
    return Array.isArray(values) ? values.slice() : [];
}

async function loadSchema() {
    const schema = await api.getSchema(false);
    setOptions(refs.measurePoint, extractTagValues(schema, "Harmonics", "MeasurePoint"));
}

async function loadHarmonics() {
    const payload = buildPayload();
    setStatus("Consultando Harmonics...");

    try {
        const result = await api.querySeries(payload);
        const snapshot = buildSnapshot(result);

        renderBars(snapshot);
        renderThd(snapshot);
        renderRaw(snapshot);

        setStatus(`Series=${result.series_count} | Puntos=${result.points} | snapshot=${snapshot.mode} | query_ms=${result.stats?.query_ms ?? "?"}`);
    } catch (error) {
        const msg = error?.message || String(error);
        setStatus(msg, true);
    }
}

function startAutoRefresh() {
    if (timer) {
        clearInterval(timer);
        timer = null;
    }

    if (refs.autoRefresh.value !== "on") return;

    const refreshMs = Math.max(300, Number(refs.refreshMs.value || 1000));
    timer = setInterval(() => {
        loadHarmonics().catch(() => {
            // no-op
        });
    }, refreshMs);
}

async function bootstrap() {
    refs.loadNow.addEventListener("click", () => loadHarmonics());
    refs.autoRefresh.addEventListener("change", startAutoRefresh);
    refs.refreshMs.addEventListener("change", startAutoRefresh);
    refs.snapshotMode.addEventListener("change", () => loadHarmonics());
    refs.presetRange.addEventListener("change", () => loadHarmonics());
    refs.measurePoint.addEventListener("change", () => loadHarmonics());

    await loadSchema();
    await loadHarmonics();
    startAutoRefresh();
}

bootstrap().catch((error) => {
    const msg = error?.message || String(error);
    setStatus(msg, true);
});
