// Security headers for every page. Used by next.config.ts (Next.js server) and
// by custom-worker.js (pre-built pages served straight from static assets on
// Cloudflare), so both paths send exactly the same headers.

/** @param {boolean} isDev */
export function securityHeaders(isDev) {
  // Content-Security-Policy. Everything is served from this origin (API calls
  // go through the /api rewrite), so scripts, fonts and fetches are 'self'.
  // 'unsafe-inline' scripts are needed by Next.js without per-request nonces;
  // the policy still blocks plugins, foreign scripts and fetches, <base>
  // hijacking, framing and cross-site form posts. Dev adds eval + HMR sockets.
  const csp = [
    "default-src 'self'",
    `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'",
    // No remote images: model-generated image URLs cannot be used to send
    // answer data to another site. Maps and charts are bundled or inline SVG.
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    `connect-src 'self'${isDev ? " ws: wss:" : ""}`,
    "worker-src 'self' blob:",
    "media-src 'self' blob:",
    // A PDF the person picked on their own computer, shown in the file preview.
    "frame-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join("; ");

  return [
    { key: "Content-Security-Policy", value: csp },
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "X-Frame-Options", value: "DENY" },
    { key: "Referrer-Policy", value: "same-origin" },
    { key: "Permissions-Policy", value: "microphone=(self), camera=(), geolocation=()" },
    // Browsers ignore HSTS on plain HTTP, so this is safe on localhost.
    { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
  ];
}
