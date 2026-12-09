import { API, Auth } from "../api.js";
import { Live, } from "../live.js";
import { html, mount, kpi, badge, sourceBadge, lineChart, donut, COLORS, fmtNum, fmtDur, fmtPct, fmtTime, timeAgo, empty, errorBox, skeleton, title } from "../ui.js";

export default async function overview(root) {
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Overview</h1>
    <p class="page-sub">Pipeline health, incidents and agent activity. Every figure is computed from stored executions.</p></div></div>
    <div id="body">${skeleton(6)}</div>`);
  const body = root.querySelector("#body");
  async function load() {
    try { draw(await API.get("/api/dashboard/overview")); } catch (e) { mount(body, errorBox(e)); }
  }
  function draw(o) {
    const trend = o.record_volume_trend.map((t) => ({ y: t.records_out, label: `${t.scenario || "run"} (${t.status}) ${fmtTime(t.at)}`, tick: new Date(t.at).toLocaleDateString(), status: t.status }));
    mount(body, html`
      <div class="grid kpis">
        ${kpi("Total pipelines", o.total_pipelines)}
        ${kpi("Healthy", o.healthy_pipelines, { tone: "ok" })}
        ${kpi("Failed", o.failed_pipelines, { tone: o.failed_pipelines ? "err" : "" })}
        ${kpi("Active incidents", o.active_incidents, { tone: o.active_incidents ? "warn" : "" })}
        ${kpi("Resolved incidents", o.resolved_incidents, { tone: "ok" })}
        ${kpi("Avg execution", fmtDur(o.avg_execution_seconds))}
        ${kpi("Data quality", o.overall_quality_score == null ? "-" : fmtPct(o.overall_quality_score), { hint: "latest run per pipeline" })}
      </div>
      <div class="grid g2">
        <section class="card"><div class="card-head"><h3>Sales output records per run</h3></div>
          ${lineChart(trend, { markers: (p) => (p.status === "failed" ? "err" : "") })}
          <p class="muted small" style="margin-top:6px">Drops show records lost between source and output. Hover points for detail.</p></section>
        <section class="card"><div class="card-head"><h3>Pipeline health</h3></div>
          ${donut([["healthy", COLORS.ok], ["degraded", COLORS.warn], ["failed", COLORS.err], ["never_run", COLORS.muted]]
            .map(([k, color]) => ({ label: title(k), value: o.pipeline_health[k] || 0, color })))}</section>
      </div>
      <div class="grid g2" style="margin-top:16px">
        <section class="card"><div class="card-head"><h3>Recent incidents</h3><a href="#/incidents" class="small">View all</a></div>
          ${o.recent_incidents.length ? html`<div class="table-wrap"><table><thead><tr><th>Incident</th><th>Severity</th><th>Status</th><th>Detected</th></tr></thead><tbody>
            ${o.recent_incidents.map((i) => html`<tr class="clickable" data-href="#/incident/${i.id}"><td>${i.title}</td><td>${badge(i.severity)}</td><td>${badge(i.status)}</td><td class="muted nowrap">${timeAgo(i.detected_at)}</td></tr>`)}
          </tbody></table></div>` : empty("No incidents. Run a scenario from the Pipelines page to see the agents work.")}</section>
        <section class="card"><div class="card-head"><h3>Recent executions</h3></div>
          ${o.recent_executions.length ? html`<div class="table-wrap"><table><thead><tr><th>Pipeline</th><th>Scenario</th><th>Status</th><th class="right">Out</th><th>Source</th></tr></thead><tbody>
            ${o.recent_executions.map((e) => html`<tr><td>${e.pipeline}</td><td>${e.scenario || "-"}</td><td>${badge(e.status)}</td><td class="num">${fmtNum(e.records_out)}</td><td>${sourceBadge(e.run_source)}</td></tr>`)}
          </tbody></table></div>` : empty("No executions yet")}</section>
      </div>
      <section class="card" style="margin-top:16px"><div class="card-head"><h3>Latest agent activity</h3><a href="#/activity" class="small">Live view</a></div>
        ${o.agent_activity.length ? html`<ul class="plain">${o.agent_activity.slice(0, 8).map((a) => html`<li><span class="dot ${a.status === "error" ? "err" : "ok"}"></span><strong>${a.agent}</strong> <span class="muted">${a.message}</span> <span class="muted small">${timeAgo(a.at)}</span></li>`)}</ul>` : empty("No agent activity yet")}</section>`);
    body.querySelectorAll("tr[data-href]").forEach((tr) => (tr.onclick = () => (location.hash = tr.dataset.href)));
  }
  await load();
  let t; const off = Live.on((ev) => { if (ev.agent === "post_execution" || ev.agent === "human_approval" || ev.status === "error") { clearTimeout(t); t = setTimeout(load, 700); } });
  return () => { off(); clearTimeout(t); };
}
