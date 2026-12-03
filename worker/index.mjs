/**
 * Cloudflare Worker entrypoint for GhostAgency.
 *
 * Serves the pre-rendered landing page (/) and static assets (/static/*) from
 * Cloudflare Workers Static Assets (env.ASSETS), and reverse-proxies dynamic
 * dashboard & API routes (/dashboard, /agents, /clients, /stats, /settings,
 * /api/*, /openapi.json) to env.BACKEND_URL (e.g. Render free-tier FastAPI).
 */

const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "X-XSS-Protection": "0",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
  "Content-Security-Policy":
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none';",
};

const BACKEND_PREFIXES = [
  "/dashboard",
  "/agents",
  "/clients",
  "/stats",
  "/settings",
  "/api/",
  "/openapi.json",
];

function isBackendPath(pathname) {
  return BACKEND_PREFIXES.some((prefix) =>
    prefix.endsWith("/") ? pathname.startsWith(prefix) : pathname === prefix || pathname.startsWith(prefix + "/")
  );
}

function withSecurityHeaders(response) {
  const headers = new Headers(response.headers);
  for (const [k, v] of Object.entries(SECURITY_HEADERS)) {
    if (!headers.has(k)) headers.set(k, v);
  }
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function proxyToBackend(request, env, url) {
  const backendBase = (env.BACKEND_URL || "").replace(/\/+$/, "");
  if (!backendBase) {
    return withSecurityHeaders(
      Response.json(
        { error: "backend_unconfigured", message: "BACKEND_URL is not configured." },
        { status: 503 }
      )
    );
  }

  const target = `${backendBase}${url.pathname}${url.search}`;
  const headers = new Headers(request.headers);
  headers.delete("host");
  headers.delete("cf-connecting-ip");
  headers.delete("cf-ipcountry");
  headers.delete("cf-ray");
  headers.delete("cf-visitor");

  try {
    const upstream = await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" || request.method === "HEAD" ? undefined : request.body,
      redirect: "manual",
    });
    return withSecurityHeaders(upstream);
  } catch (_err) {
    return withSecurityHeaders(
      Response.json(
        {
          error: "backend_unavailable",
          message:
            "Could not reach GhostAgency backend. If on Render free tier, it may be waking up (~30s); retry shortly.",
        },
        { status: 502 }
      )
    );
  }
}

const worker = {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (isBackendPath(url.pathname)) {
      return proxyToBackend(request, env, url);
    }

    const assetResponse = await env.ASSETS.fetch(request);
    return withSecurityHeaders(assetResponse);
  },
};

export default worker;
