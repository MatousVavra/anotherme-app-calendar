/* Core session plumbing for the calendar shell: relative URLs and the CSRF token. */
"use strict";

let csrfToken = null;

function coreBase() {
  // Core serves the app at /apps/<id>/; the CSRF token lives on Core's own API.
  const marker = window.location.pathname.indexOf("/apps/");
  return marker > 0 ? window.location.pathname.slice(0, marker + 1) : "/";
}

async function csrfTokenValue() {
  if (csrfToken) return csrfToken;
  const core = new URL(coreBase(), window.location.origin);
  const response = await fetch(new URL("api/v1/auth/session", core), {
    credentials: "same-origin",
  });
  if (!response.ok) throw new Error("The Core session is not available.");
  const body = await response.json();
  csrfToken = body.csrf_token;
  return csrfToken;
}

export function apiUrl(path) {
  return new URL(path, document.baseURI);
}

export async function request(path, options = {}) {
  const method = (options.method || "GET").toUpperCase();
  const headers = { ...(options.headers || {}) };
  if (options.body) headers["Content-Type"] = headers["Content-Type"] || "application/json";
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    headers["X-CSRF-Token"] = await csrfTokenValue();
  }
  const response = await fetch(apiUrl(path), { ...options, headers });
  const text = await response.text();
  const body = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail = body && body.detail;
    const message =
      typeof detail === "string"
        ? detail
        : Array.isArray(detail) && detail.length
          ? detail.map((item) => item.msg).filter(Boolean).join("; ") || `Request failed (${response.status})`
          : detail && detail.message
            ? detail.message
            : `Request failed (${response.status})`;
    const consequences = detail && detail.consequences ? detail.consequences : [];
    throw Object.assign(new Error(message), { consequences, status: response.status });
  }
  return body;
}
