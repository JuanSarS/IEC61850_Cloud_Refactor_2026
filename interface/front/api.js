export class ApiClient {
  constructor(getBaseUrlFn) {
    this.getBaseUrl = getBaseUrlFn;
    this.queryAbortController = null;
  }

  async getSchema(forceRefresh = false) {
    const base = this.getBaseUrl();
    const url = new URL(`${base}/api/v1/meta/schema`);
    if (forceRefresh) {
      url.searchParams.set("refresh", "true");
    }
    const response = await fetch(url.toString());
    if (!response.ok) {
      throw new Error(`Schema request failed: ${response.status}`);
    }
    return response.json();
  }

  async querySeries(payload) {
    const base = this.getBaseUrl();
    const url = `${base}/api/v1/series/query`;

    if (this.queryAbortController) {
      this.queryAbortController.abort();
    }

    this.queryAbortController = new AbortController();
    const response = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      signal: this.queryAbortController.signal,
    });

    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      const detail = body.detail || body.error || `HTTP ${response.status}`;
      throw new Error(`Series query failed: ${detail}`);
    }

    return response.json();
  }
}
