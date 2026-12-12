// Fetch wrappers. Non-2xx responses become Errors carrying the server's text (e.g. "Bad request: ...").
export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export async function getJSON(path, params = {}) {
  const query = new URLSearchParams(params).toString();
  let resp;
  try {
    resp = await fetch(query ? `${path}?${query}` : path, { headers: { Accept: "application/json" } });
  } catch (err) {
    throw new ApiError(`Network error: ${err.message}`, 0);
  }
  if (!resp.ok) {
    const text = (await resp.text().catch(() => "")).trim();
    throw new ApiError(text || `HTTP ${resp.status}`, resp.status);
  }
  return resp.json();
}

export const fetchConfig = () => getJSON("/api/config");
export const fetchStatus = () => getJSON("/api/status");
export const fetchDays = (from, to, group) => getJSON("/api/days", { from, to, group });
export const fetchBlocks = (day) => getJSON("/api/blocks", { day });
