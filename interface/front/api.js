export class ApiClient {
  constructor(getBaseUrl) {
    this.getBaseUrl = getBaseUrl;
  }

  async request(path, payload) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 100000);
    try {
      const response = await fetch(`${this.getBaseUrl()}${path}`, {
        ...(payload ? {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)} : {}),
        signal: controller.signal,
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) throw new Error(body?.detail || body?.error || `HTTP ${response.status}`);
      if (!body) throw new Error("La API devolvió una respuesta vacía o inválida.");
      return body;
    } catch (error) {
      if (controller.signal.aborted) throw new Error("La consulta agotó el plazo.");
      if (error instanceof TypeError) throw new Error("No se pudo conectar con la API.");
      throw error;
    } finally {
      clearTimeout(timer);
    }
  }

  getSchema(forceRefresh = false) {
    return this.request(`/api/v1/meta/schema${forceRefresh ? "?refresh=true" : ""}`);
  }

  querySeries(payload) {
    return this.request("/api/v1/series/query", payload);
  }

  queryHarmonics(mode, payload) {
    return this.request(`/api/v1/harmonics/${mode}`, payload);
  }
}
