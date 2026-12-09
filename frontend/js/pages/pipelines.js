import { API, Auth } from "../api.js";
import { realDataCard } from "./realdata.js";
import { html, raw, esc, mount, badge, sourceBadge, empty, errorBox, skeleton, fmtNum, fmtDur, fmtTime, fmtPct, lineChart, withBusy, toast, kv, $, $$, tone, COLORS, title } from "../ui.js";

export default async function pipelines(root, ctx) {
  return ctx.id ? detail(root, ctx.id) : list(root);
}

// ------------------------------------------------------------------ list
async function list(root) {
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Pipelines</h1>
    <p class="page-sub">Monitored pipelines and the dependency graph. Demo runs use the local simulator and are labelled as such.</p></div>
    ${Auth.can("engineer") ? html`<button class="btn primary" id="new-pipe">Register pipeline</button>` : ""}</div>
    <div id="body">${skeleton(5)}</div>`);
  const body = $("#body", root);
  const [pipes, graph, scenarios] = await Promise.all([API.get("/api/pipelines"), API.get("/api/pipelines/dependencies"), API.get("/api/demo/scenarios")]);

  const runner = Auth.can("engineer") ? html`<section class="card"><div class="card-head"><h3>Run a demo scenario</h3><span class="muted small">Executes the real sales pipeline code with an injected fault</span></div>
    <div class="inline-form"><label style="min-width:260px">Scenario<select id="scn" style="width:100%">${raw(scenarios.map((s) => `<option value="${esc(s.key)}">${esc(s.title)}</option>`).join(""))}</select></label>
    <button class="btn primary" id="run-scn">Run scenario</button></div>
    <p class="muted small" id="scn-desc" style="margin-top:10px"></p><div id="run-result" style="margin-top:12px"></div></section>`
    : html`<div class="notice">Your role is <strong>${Auth.user.role}</strong>. Running scenarios requires the engineer role; ask an administrator.</div>`;

  mount(body, html`<div class="stack">
    <section class="card" id="ptable"></section>
    ${runner}
    <section class="card"><div class="card-head"><h3>Dependency graph</h3><span class="muted small">Colour = current health; arrows point downstream</span></div>${depGraph(graph)}
      ${graph.nodes.filter((n) => n.at_risk_downstream.length).map((n) => html`<div class="notice warn" style="margin-top:10px"><strong>${n.name}</strong> is ${n.status}; downstream at risk: ${n.at_risk_downstream.join(", ")}</div>`)}</section></div>`);
  function drawTable(list) {
    mount($("#ptable", body), html`<div class="table-wrap"><table><thead><tr><th>Pipeline</th><th>Status</th><th>Source</th><th>Last run</th><th class="right">Records in → out</th><th class="right">Duration</th><th class="right">Open incidents</th><th></th></tr></thead><tbody>
      ${list.map((p) => html`<tr class="clickable" data-id="${p.id}"><td><strong>${p.name}</strong><div class="muted small">${p.description}</div></td><td>${badge(p.status)}</td>
        <td>${sourceBadge(p.last_execution?.run_source || p.run_source)}</td>
        <td class="muted">${p.last_execution ? html`${badge(p.last_execution.status)} ${p.last_execution.scenario || ""}<div class="small">${fmtTime(p.last_execution.started_at)}</div>` : "never run"}</td>
        <td class="num">${p.last_execution ? `${fmtNum(p.last_execution.records_in)} → ${fmtNum(p.last_execution.records_out)}` : "-"}</td>
        <td class="num">${fmtDur(p.last_execution?.duration_seconds)}</td><td class="num">${p.open_incidents || 0}</td>
        <td>${Auth.can("engineer") && p.runnable && p.name !== "sales_pipeline" ? html`<button class="btn sm" data-run="${p.id}">Run</button>` : ""}</td></tr>`)}
    </tbody></table></div>`);
    $$("tr[data-id]", body).forEach((tr) => (tr.onclick = () => (location.hash = `#/pipelines/${tr.dataset.id}`)));
    $$("[data-run]", body).forEach((b) => (b.onclick = (e) => { e.stopPropagation(); withBusy(b, async () => { await API.post(`/api/pipelines/${b.dataset.run}/run`, { scenario: "normal" }); drawTable(await API.get("/api/pipelines")); }, "Pipeline run complete (simulator)"); }));
  }
  drawTable(pipes);

  const sel = $("#scn", body);
  if (sel) {
    const show = () => { const s = scenarios.find((x) => x.key === sel.value); $("#scn-desc", body).textContent = `${s.description} Expected: ${s.expected_outcome.replace("_", " ")}.`; };
    sel.onchange = show; show();
    $("#run-scn", body).onclick = (e) => withBusy(e.target, async () => {
      const r = await API.post(`/api/demo/scenarios/${sel.value}/run`);
      const inc = r.incident_id;
      mount($("#run-result", body), html`<div class="notice">${badge("simulator")} Run finished with outcome <strong>${title(r.outcome)}</strong>: ${fmtNum(r.execution.records_in)} records in, ${fmtNum(r.execution.records_out)} out, status ${r.execution.status}.
        ${inc ? html`<a href="#/incident/${inc}">Open the incident →</a>` : "No incident was created."}</div>`);
      ctx_refresh();
    });
  }
  if (Auth.can("engineer")) { const slot = document.createElement("div"); $("#ptable", body).parentElement.insertBefore(slot, $("#ptable", body).nextSibling); slot.append(realDataCard(ctx_refresh)); }
  const np = $("#new-pipe", root); if (np) np.onclick = () => registerDialog(() => list(root));
  async function ctx_refresh() { drawTable(await API.get("/api/pipelines")); }
}

function depGraph(g) {
  if (!g.nodes.length) return empty("No pipelines");
  const byName = Object.fromEntries(g.nodes.map((n) => [n.name, n]));
  const level = {}; const parents = {};
  g.edges.forEach((e) => (parents[e.downstream] = [...(parents[e.downstream] || []), e.upstream]));
  const lv = (n, seen = new Set()) => (n in level ? level[n] : seen.has(n) ? 0 : (seen.add(n), (level[n] = (parents[n] || []).reduce((m, p) => Math.max(m, lv(p, seen) + 1), 0))));
  g.nodes.forEach((n) => lv(n.name));
  const cols = {}; g.nodes.forEach((n) => (cols[level[n.name]] = [...(cols[level[n.name]] || []), n]));
  const pos = {}; const nW = 170, nH = 44, gx = 90, gy = 26;
  Object.entries(cols).forEach(([c, ns]) => ns.forEach((n, i) => (pos[n.name] = { x: 14 + c * (nW + gx), y: 14 + i * (nH + gy) })));
  const width = 28 + (Object.keys(cols).length) * (nW + gx) - gx, height = 28 + Math.max(...Object.values(cols).map((a) => a.length)) * (nH + gy) - gy;
  const col = (s) => ({ healthy: COLORS.ok, failed: COLORS.err, degraded: COLORS.warn }[s] || COLORS.muted);
  const edges = g.edges.map((e) => { const a = pos[e.upstream], b = pos[e.downstream]; return `<path d="M${a.x + nW},${a.y + nH / 2} C${a.x + nW + 40},${a.y + nH / 2} ${b.x - 40},${b.y + nH / 2} ${b.x},${b.y + nH / 2}" fill="none" stroke="#475569" stroke-width="1.6" marker-end="url(#ar)"/>`; }).join("");
  const nodes = g.nodes.map((n) => `<g><rect x="${pos[n.name].x}" y="${pos[n.name].y}" width="${nW}" height="${nH}" rx="8" fill="#1a243a" stroke="${col(n.status)}" stroke-width="2"/><text x="${pos[n.name].x + 12}" y="${pos[n.name].y + 19}">${esc(n.name)}</text><text x="${pos[n.name].x + 12}" y="${pos[n.name].y + 35}" style="fill:${col(n.status)};font-size:11px">${esc(n.status.replace("_", " "))}</text></g>`).join("");
  return raw(`<div class="table-wrap"><svg class="dep-svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="Pipeline dependency graph"><defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10z" fill="#475569"/></marker></defs>${edges}${nodes}</svg></div>`);
}

async function registerDialog(done) {
  const pipes = await API.get("/api/pipelines");
  const body = await (await import("../ui.js")).modal({ title: "Register a pipeline", confirm: "Register", body: html`
    <label>Name<input id="rp-name" placeholder="inventory_sync" pattern="[A-Za-z][A-Za-z0-9_\\-]{1,59}"></label>
    <label>Description<input id="rp-desc" maxlength="1000"></label>
    <div class="row"><label style="flex:1">Source<input id="rp-src"></label><label style="flex:1">Destination<input id="rp-dst"></label></div>
    <label>Airflow DAG id (optional; makes this an Airflow-monitored pipeline)<input id="rp-dag"></label>
    <label>Depends on<select id="rp-deps" multiple size="3" style="width:100%">${pipes.map((p) => html`<option value="${p.id}">${p.name}</option>`)}</select></label>
    <p class="muted small">Registered pipelines are monitored from their Airflow runs. They cannot be run from here because no runner is attached.</p>` });
  if (!body) return;
  const v = (id) => body.querySelector(id).value.trim();
  try {
    await API.post("/api/pipelines", { name: v("#rp-name"), description: v("#rp-desc"), source: v("#rp-src"), destination: v("#rp-dst"),
      airflow_dag_id: v("#rp-dag") || null, depends_on: [...body.querySelector("#rp-deps").selectedOptions].map((o) => o.value) });
    toast("Pipeline registered", "ok"); done();
  } catch (e) { toast(e.message, "err"); }
}

// ------------------------------------------------------------------ detail
async function detail(root, id) {
  mount(root, skeleton(5));
  const p = await API.get(`/api/pipelines/${id}`);
  const ex = p.executions;
  const series = [...ex].reverse().filter((e) => e.records_out != null).map((e) => ({ y: e.records_out, label: `${e.scenario || "run"} ${fmtTime(e.started_at)}`, tick: new Date(e.started_at).toLocaleDateString(), status: e.status }));
  mount(root, html`<div class="page-head"><div class="grow"><a href="#/pipelines" class="small">← All pipelines</a><h1 class="page-title">${p.name}</h1>
    <p class="page-sub">${p.description}</p></div><div class="row">${badge(p.status)} ${sourceBadge(p.run_source)}</div></div>
    <div class="grid g2"><section class="card"><h3>Details</h3>${kv({ source: p.source || "-", destination: p.destination || "-", airflow_dag: p.airflow_dag_id || "none (simulator)",
      upstream: (p.upstream || []).join(", ") || "none", downstream: (p.downstream || []).join(", ") || "none", open_incidents: p.open_incidents, runnable: p.runnable ? "yes (simulator)" : "no" })}</section>
    <section class="card"><div class="card-head"><h3>Detection thresholds</h3></div><div id="thr"></div></section></div>
    <section class="card" style="margin-top:16px"><div class="card-head"><h3>Output records over time</h3></div>${lineChart(series, { markers: (s) => (s.status === "failed" ? "err" : "") })}</section>
    <section class="card" style="margin-top:16px"><div class="card-head"><h3>Executions</h3></div>${ex.length ? html`<div class="table-wrap"><table><thead><tr><th>Started</th><th>Scenario</th><th>Status</th><th>Source</th><th class="right">In</th><th class="right">Out</th><th class="right">Duration</th><th class="right">Quality</th><th></th></tr></thead><tbody>
      ${ex.map((e) => html`<tr><td class="nowrap">${fmtTime(e.started_at)}</td><td>${e.scenario || "-"}</td><td>${badge(e.status)}</td><td>${sourceBadge(e.run_source)}</td><td class="num">${fmtNum(e.records_in)}</td><td class="num">${fmtNum(e.records_out)}</td>
      <td class="num">${fmtDur(e.duration_seconds)}</td><td class="num">${e.quality_score == null ? "-" : fmtPct(e.quality_score)}</td><td><button class="btn sm" data-log="${e.id}">Logs</button></td></tr>`)}</tbody></table></div>` : empty("No executions yet")}
      <div id="logbox"></div></section>`);
  $$("[data-log]", root).forEach((b) => (b.onclick = () => withBusy(b, async () => {
    const e = await API.get(`/api/pipelines/${id}/executions/${b.dataset.log}`);
    mount($("#logbox", root), html`<h3 style="margin:14px 0 8px" class="muted small">LOGS · ${e.label || ""}</h3><pre class="logs">${e.logs || "(no logs recorded)"}</pre>`);
  })));
  const defaults = ["record_drop_high_pct", "record_drop_medium_pct", "duration_increase_pct", "zscore_threshold", "rolling_window", "seasonal_min_samples"];
  const methods = [["use_rolling", "Percentage change vs rolling average"], ["use_zscore", "Standard deviation (Z-score)"], ["use_seasonal", "Same-weekday pattern (when enough history)"]];
  const th = p.thresholds || {};
  const canEdit = Auth.can("engineer");
  mount($("#thr", root), html`<p class="muted small">Blank = platform default. Overrides apply to the next run of this pipeline.</p>
    <div class="grid" style="grid-template-columns:repeat(2,1fr);gap:8px">${defaults.map((k) => html`<label>${title(k)}<input type="number" step="any" min="0" data-t="${k}" value="${th[k] ?? ""}" ${canEdit ? "" : "disabled"}></label>`)}</div>
    <h3 class="muted small" style="margin:10px 0 6px">DETECTION METHODS</h3>
    ${methods.map(([k, label]) => html`<label style="display:flex;gap:8px;align-items:center;color:var(--text);font-size:13.5px"><input type="checkbox" style="width:auto;margin:0" data-m="${k}" ${th[k] === false ? "" : "checked"} ${canEdit ? "" : "disabled"}>${label}</label>`)}
    ${canEdit ? html`<button class="btn" id="save-thr" style="margin-top:8px">Save</button>` : ""}`);
  const save = $("#save-thr", root);
  if (save) save.onclick = () => withBusy(save, async () => {
    const t = {}; $$("[data-t]", root).forEach((i) => { if (i.value !== "") t[i.dataset.t] = Number(i.value); });
    $$("[data-m]", root).forEach((i) => { if (!i.checked) t[i.dataset.m] = false; });   // only store deviations from the default (on)
    await API.patch(`/api/pipelines/${id}/thresholds`, { thresholds: t });
  }, "Thresholds saved");
}
