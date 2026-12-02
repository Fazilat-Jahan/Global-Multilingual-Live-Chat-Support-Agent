/** @type {import('next').NextConfig} */

// Spec 5.1: restrict which sites can embed the widget iframe via CSP
// frame-ancestors (the modern replacement for X-Frame-Options ALLOWFROM,
// which no modern browser implements). Default embedder list matches the
// local dev frontend; production must set WIDGET_ALLOWED_EMBEDDERS to the
// client website domain(s). 'self' is always included so the widget page
// can be loaded from the widget host itself (our own demos).
const embedders = (process.env.WIDGET_ALLOWED_EMBEDDERS || "http://localhost:3000")
  .split(",")
  .map((s) => s.trim())
  .filter(Boolean);
const frameAncestors = ["'self'", ...embedders].join(" ");

// Spec 4.3: the dashboard reaches the API through this same-origin proxy so
// the staff session cookie is first-party. Server-side only (never a
// NEXT_PUBLIC_ variable). The widget does not use it (WebSockets, G8).
const backendUrl = (process.env.BACKEND_URL || "http://localhost:8000").replace(/\/$/, "");

// Spec 18.5: the dashboard can't be framed and isn't indexed.
const dashboardHeaders = [
  { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Robots-Tag", value: "noindex, nofollow" },
  { key: "Referrer-Policy", value: "same-origin" },
];

const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    return [{ source: "/api/backend/:path*", destination: `${backendUrl}/:path*` }];
  },
  async headers() {
    return [
      { source: "/dashboard", headers: dashboardHeaders },
      { source: "/dashboard/:path*", headers: dashboardHeaders },
      {
        source: "/widget",
        headers: [{ key: "Content-Security-Policy", value: `frame-ancestors ${frameAncestors}` }],
      },
      {
        source: "/widget/:path*",
        headers: [{ key: "Content-Security-Policy", value: `frame-ancestors ${frameAncestors}` }],
      },
    ];
  },
};

export default nextConfig;
