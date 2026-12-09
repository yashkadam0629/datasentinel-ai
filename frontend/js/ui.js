// Rendering helpers. `html` escapes every interpolated value unless it is already trusted markup (Raw),
// so data from the backend (log lines, document text, user names) can never inject script.
export class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const raw = (s) => new Raw(s);
const one = (v) => (v instanceof Raw ? v.s : Array.isArray(v) ? v.map(one).join("") : esc(v));
export const html = (strings, ...vals) => new Raw(strings.reduce((out, s, i) => out + s + (i < vals.length ? one(vals[i]) : ""), ""));
export const mount = (el, content) => { el.innerHTML = content instanceof Raw ? content.s : esc(content); return el; };
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ---- formatting
export const fmtNum = (n, d = 0) => (n == null ? "-" : Number(n).toLocaleString(undefined, { maximumFractionDigits: d }));
export const fmtPct = (n, d = 1) => (n == null ? "-" : `${Number(n).toFixed(d)}%`);
export const fmtFrac = (n, d = 0) => (n == null ? "-" : `${(n * 100).toFixed(d)}%`);
export const fmtDur = (s) => (s == null ? "-" : s < 1 ? `${Math.round(s * 1000)} ms` : s < 120 ? `${s.toFixed(1)} s` : s < 7200 ? `${(s / 60).toFixed(1)} min` : `${(s / 3600).toFixed(1)} h`);
export const fmtTime = (t) => (t ? new Date(t).toLocaleString() : "-");
export const fmtClock = (t) => (t ? new Date(t).toLocaleTimeString() : "-");
export function timeAgo(t) {
  if (!t) return "-";
  const s = (Date.now() - new Date(t).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}
export const title = (s) => String(s ?? "").replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

// ---- badges
const TONE = {
  healthy: "ok", success: "ok", resolved: "ok", verified: "ok", indexed: "ok", passed: "ok", low: "ok", approved: "ok", approve: "ok",
  failed: "err", error: "err", critical: "err", high: "err", rejected: "err", reject: "err", rolled_back: "err", timeout: "err",
  degraded: "warn", medium: "warn", escalated: "warn", awaiting_approval: "warn", validated: "warn", validation_failed: "err", pending: "warn",
  investigating: "info", detected: "info", started: "info", applied: "info", generated: "info", info: "info", regenerate: "info", manual_edit: "info",
  never_run: "muted", superseded: "muted", simulator: "info", airflow: "ok",
};
export const tone = (s) => TONE[s] || "muted";
export const badge = (s, label) => html`<span class="badge ${tone(s)}">${label ?? title(s)}</span>`;
export const sourceBadge = (src) => {
  const m = { airflow: ["ok", "AIRFLOW", "Run by Apache Airflow"], uploaded_data: ["warn", "REAL DATA", "Run on data you uploaded (real, not synthetic)"] }[src] || ["info", "SIMULATOR", "Run by the local demo simulator, not Airflow"];
  return html`<span class="badge ${m[0]}" title="${m[2]}">${m[1]}</span>`;
};

export const skeleton = (n = 3) => raw('<div class="skeleton"></div>'.repeat(n));
export const empty = (msg) => html`<div class="empty">${msg}</div>`;
export const errorBox = (e) => html`<div class="error-box" role="alert">${e && e.message ? e.message : String(e)}</div>`;
export const kpi = (label, value, { hint = "", tone: t = "" } = {}) =>
  html`<div class="card kpi ${t}"><div class="label">${label}</div><div class="value">${value}</div>${hint ? html`<div class="hint">${hint}</div>` : ""}</div>`;
export const bar = (frac, t = "") => html`<div class="bar ${t}"><i style="width:${Math.max(0, Math.min(1, frac || 0)) * 100}%"></i></div>`;
export const kv = (obj) => html`<dl class="kv">${Object.entries(obj).map(([k, v]) => html`<dt>${title(k)}</dt><dd>${v && typeof v === "object" && !(v instanceof Raw) ? JSON.stringify(v) : v ?? "-"}</dd>`)}</dl>`;

export function diffView(text) {
  if (!text) return empty("No diff available");
  const lines = text.split("\n").map((l) => {
    const cls = l.startsWith("+++") || l.startsWith("---") || l.startsWith("@@") ? "hunk" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : "";
    return `<span class="l ${cls}">${esc(l) || " "}</span>`;
  });
  return raw(`<pre class="code diff">${lines.join("")}</pre>`);
}

// ---- toasts and modal
export function toast(msg, kind = "") {
  const t = Object.assign(document.createElement("div"), { className: `toast ${kind}`, textContent: msg });
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), kind === "err" ? 7000 : 3800);
}
export function modal({ title: ttl, body, confirm = "Confirm", cancel = "Cancel", danger = false }) {
  return new Promise((resolve) => {
    const root = document.getElementById("modal-root");
    const back = document.createElement("div");
    back.className = "modal-back";
    back.innerHTML = `<div class="modal" role="dialog" aria-modal="true" aria-label="${esc(ttl)}"><h2>${esc(ttl)}</h2><div class="m-body">${body instanceof Raw ? body.s : esc(body)}</div>
      <div class="actions"><button class="btn" data-x="no">${esc(cancel)}</button><button class="btn ${danger ? "danger" : "primary"}" data-x="yes">${esc(confirm)}</button></div></div>`;
    const close = (v) => { back.remove(); document.removeEventListener("keydown", onKey); resolve(v); };
    const onKey = (e) => e.key === "Escape" && close(null);
    back.addEventListener("click", (e) => { if (e.target === back) close(null); const x = e.target.dataset?.x; if (x) close(x === "yes" ? back.querySelector(".m-body") : null); });
    document.addEventListener("keydown", onKey);
    root.append(back);
    back.querySelector("[data-x=yes]").focus();
  });
}
// Run an async action on a button with a busy state and error toast.
export async function withBusy(btn, fn, okMsg) {
  if (btn) { btn.disabled = true; btn.classList.add("busy"); }
  try { const r = await fn(); if (okMsg) toast(okMsg, "ok"); return r; }
  catch (e) { toast(e.message || String(e), "err"); return undefined; }
  finally { if (btn) { btn.disabled = false; btn.classList.remove("busy"); } }
}

// ---- SVG charts (no dependencies; values are numbers from the API)
const W = 640;
const niceMax = (m) => { if (m <= 0) return 1; const p = 10 ** Math.floor(Math.log10(m)); return Math.ceil(m / p) * p; };
export function lineChart(points, { height = 220, yFmt = fmtNum, markers = null } = {}) {
  const pts = points.filter((p) => p.y != null);
  if (pts.length < 2) return empty("Not enough data points yet");
  const pad = { l: 46, r: 12, t: 12, b: 24 }, h = height;
  const max = niceMax(Math.max(...pts.map((p) => p.y))), min = 0;
  const x = (i) => pad.l + (i / (pts.length - 1)) * (W - pad.l - pad.r);
  const y = (v) => pad.t + (1 - (v - min) / (max - min || 1)) * (h - pad.t - pad.b);
  const grid = [0, 0.25, 0.5, 0.75, 1].map((f) => { const v = min + f * (max - min); return `<line class="grid-line" x1="${pad.l}" x2="${W - pad.r}" y1="${y(v)}" y2="${y(v)}"/><text x="${pad.l - 6}" y="${y(v) + 3}" text-anchor="end">${esc(yFmt(v))}</text>`; }).join("");
  const path = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.y).toFixed(1)}`).join("");
  const dots = pts.map((p, i) => `<circle class="pt ${markers ? markers(p) : ""}" cx="${x(i).toFixed(1)}" cy="${y(p.y).toFixed(1)}" r="3.5"><title>${esc(p.label ?? "")}: ${esc(yFmt(p.y))}</title></circle>`).join("");
  const first = pts[0].tick ?? "", last = pts[pts.length - 1].tick ?? "";
  return raw(`<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="Line chart">${grid}<path class="area" d="${path} L${x(pts.length - 1)},${y(0)} L${x(0)},${y(0)}Z"/><path class="line" d="${path}"/>${dots}
    <text x="${pad.l}" y="${h - 6}">${esc(first)}</text><text x="${W - pad.r}" y="${h - 6}" text-anchor="end">${esc(last)}</text></svg>`);
}
export function barChart(items, { height = 200, color = "var(--primary)", yFmt = fmtNum } = {}) {
  if (!items.length) return empty("No data yet");
  const pad = { l: 40, r: 8, t: 10, b: 38 }, h = height;
  const max = niceMax(Math.max(...items.map((i) => i.value), 0)), bw = (W - pad.l - pad.r) / items.length;
  const y = (v) => pad.t + (1 - v / (max || 1)) * (h - pad.t - pad.b);
  const whole = items.every((i) => Number.isInteger(i.value)) && max <= 4;       // counts: integer ticks only
  const ticks = whole ? Array.from({ length: max + 1 }, (_, i) => i) : [0, 0.5, 1].map((f) => f * max);
  const grid = ticks.map((v) => `<line class="grid-line" x1="${pad.l}" x2="${W - pad.r}" y1="${y(v)}" y2="${y(v)}"/><text x="${pad.l - 6}" y="${y(v) + 3}" text-anchor="end">${esc(yFmt(v))}</text>`).join("");
  const bars = items.map((it, i) => { const w = Math.min(bw * 0.64, 90), cx = pad.l + i * bw + bw / 2;
    return `<rect x="${cx - w / 2}" y="${y(it.value)}" width="${w}" height="${Math.max(0, y(0) - y(it.value))}" rx="3" fill="${it.color || color}"><title>${esc(it.label)}: ${esc(yFmt(it.value))}</title></rect>
    <text x="${cx}" y="${h - 22}" text-anchor="middle">${esc(String(it.label).slice(0, 24))}</text>${it.sub ? `<text x="${cx}" y="${h - 10}" text-anchor="middle">${esc(it.sub)}</text>` : ""}`; }).join("");
  return raw(`<svg class="chart" viewBox="0 0 ${W} ${h}" role="img" aria-label="Bar chart">${grid}${bars}</svg>`);
}
export function donut(items, { size = 170 } = {}) {
  const total = items.reduce((a, i) => a + i.value, 0);
  if (!total) return empty("No data yet");
  const r = 60, c = 2 * Math.PI * r; let off = 0;
  const arcs = items.filter((i) => i.value > 0).map((i) => { const len = (i.value / total) * c; const s = `<circle r="${r}" cx="80" cy="80" fill="none" stroke="${i.color}" stroke-width="22" stroke-dasharray="${len} ${c - len}" stroke-dashoffset="${-off}" transform="rotate(-90 80 80)"><title>${esc(i.label)}: ${i.value}</title></circle>`; off += len; return s; }).join("");
  const legend = items.map((i) => `<span><i style="background:${i.color}"></i>${esc(i.label)} (${i.value})</span>`).join("");
  return raw(`<div class="row" style="justify-content:center;gap:24px"><svg width="${size}" height="${size}" viewBox="0 0 160 160" role="img" aria-label="Donut chart">${arcs}<text x="80" y="86" text-anchor="middle" style="fill:var(--text);font-size:22px;font-weight:700">${total}</text></svg><div class="legend" style="flex-direction:column">${legend}</div></div>`);
}
export const COLORS = { ok: "#22C55E", warn: "#F59E0B", err: "#EF4444", info: "#6366F1", muted: "#64748B" };
