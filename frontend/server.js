// Minimal static server for the BRIXBY dashboard on the Emergent cloud
// preview.  Supervisor expects `yarn start` on port 3000 — this serves the
// dashboard HTML/assets from /app/dashboard.
//
// The dashboard is a single self-contained HTML file that makes all API
// calls to /api/... (same-origin), which the Emergent ingress routes to the
// backend container on port 8001.  No proxy needed here.
const path = require("path");
const express = require("express");

const DASHBOARD_DIR = path.resolve(__dirname, "..", "dashboard");
const PORT = parseInt(process.env.PORT, 10) || 3000;
const HOST = process.env.HOST || "0.0.0.0";

const app = express();

app.get("/healthz", (_req, res) => res.json({ ok: true, service: "brixby-frontend" }));

app.use(
  express.static(DASHBOARD_DIR, {
    index: "index.html",
    extensions: ["html"],
    setHeaders: (res) => {
      res.setHeader("Cache-Control", "no-cache");
    },
  })
);

// SPA-style fallback — any unknown path returns the dashboard HTML so the
// dashboard's JS can take over client-side routing.
app.get("*", (_req, res) => {
  res.sendFile(path.join(DASHBOARD_DIR, "index.html"));
});

app.listen(PORT, HOST, () => {
  console.log(`BRIXBY frontend listening on http://${HOST}:${PORT}`);
  console.log(`Serving static assets from ${DASHBOARD_DIR}`);
});
