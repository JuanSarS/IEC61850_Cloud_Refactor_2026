const bogota = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/Bogota", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

export function bogotaTimestamp(epochUs, extraNs = null, timeOnly = false) {
  if (!Number.isFinite(epochUs)) return "—";
  const micros = Math.round(epochUs) % 1_000_000;
  const parts = Object.fromEntries(bogota.formatToParts(new Date(Math.floor(epochUs / 1000)))
    .filter(part => part.type !== "literal").map(part => [part.type, part.value]));
  const fraction = String(micros).padStart(6, "0") +
    (extraNs === null ? "" : String(extraNs).padStart(3, "0"));
  const clock = `${parts.hour}:${parts.minute}:${parts.second}.${fraction}`;
  return timeOnly ? clock : `${parts.year}-${parts.month}-${parts.day} ${clock}`;
}

export function bogotaInput(value) {
  const text = String(value || "").trim();
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?$/.test(text)
    ? `${text.length === 16 ? text + ":00" : text}-05:00` : null;
}

export function nsString(us, tail = 0) {
  return String(BigInt(Math.round(us)) * 1000n + BigInt(tail));
}

export function medianStep(times) {
  const gaps = [];
  for (let i = 1; i < times.length; i++) if (times[i] > times[i - 1]) gaps.push(times[i] - times[i - 1]);
  gaps.sort((a, b) => a - b);
  return gaps.length ? gaps[Math.floor(gaps.length / 2)] : null;
}

export function intervalQuality(times, selection, knownStep = null) {
  const [start, end] = selection;
  const step = knownStep ?? medianStep(times);
  const selected = times.filter(t => start <= t && t < end);
  const expected = step ? Math.round((end - start) / (1e6 / 4800)) : null;
  const gaps = step ? selected.filter((t, i) => i > 0 && t - selected[i - 1] > step * 1.5).length : null;
  const coverage = expected > 0 ? Math.min(1, selected.length / expected) : null;
  return { selected, expected, gaps, coverage, cycles: (end - start) * 60 / 1_000_000 };
}

export function quickInterval(bounds, end, cycles) {
  if (!bounds) return null;
  if (cycles === "all") return [...bounds];
  const duration = Math.round(cycles * 1_000_000 / 60);
  const stop = Math.min(bounds[1], Math.max(bounds[0] + duration, end ?? bounds[1]));
  return [Math.max(bounds[0], stop - duration), stop];
}
