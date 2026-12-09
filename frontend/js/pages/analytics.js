import { API } from "../api.js";
import { html, mount, kpi, badge, empty, errorBox, skeleton, lineChart, barChart, donut, fmtDur, fmtFrac, fmtNum, fmtTime, title, COLORS, withBusy, $, $$ } from "../ui.js";

export default async function analytics(root) {
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Analytics &amp; Reports</h1>
    <p class="page-sub">Computed from stored incidents, executions and agent logs. Charts stay sparse until you run scenarios.</p></div></div><div id="body">${skeleton(6)}</div>`);
  const [m, incs] = await Promise.all([API.get("/api/analytics/metrics"), API.get("/api/incidents?limit=100")]);
  const statusColor = { resolved: COLORS.ok, escalated: COLORS.warn, awaiting_approval: COLORS.warn, rejected: COLORS.err, rolled_back: COLORS.err };
  mount($("#body", root), html`
    <div class="grid kpis">
      ${kpi("Fix success rate", m.fix_success_rate == null ? "-" : fmtFrac(m.fix_success_rate), { hint: `${m.fixes_verified} verified of ${m.fixes_applied} applied`, tone: m.fix_success_rate === 1 ? "ok" : "" })}
      ${kpi("Avg time to resolve", fmtDur(m.avg_resolution_seconds), { hint: "detection → verified" })}
      ${kpi("Avg workflow time", fmtDur(m.avg_workflow_seconds), { hint: "agent processing" })}
      ${kpi("Incidents", incs.length)}
    </div>
    <div class="grid g2">
      <section class="card"><h3>Incident frequency</h3>${barChart(m.incident_frequency.map((d) => ({ label: d.date.slice(5), value: d.count })))}</section>
      <section class="card"><h3>Error types</h3>${barChart(m.error_types.map((d) => ({ label: title(d.type), value: d.count })), { color: COLORS.warn })}</section>
      <section class="card"><h3>Incident status</h3>${donut(Object.entries(m.incident_status).map(([k, v]) => ({ label: title(k), value: v, color: statusColor[k] || COLORS.info })))}</section>
      <section class="card"><h3>Pipeline reliability (successful runs)</h3>${Object.keys(m.pipeline_reliability).length ? barChart(Object.entries(m.pipeline_reliability).map(([k, v]) => ({ label: k, sub: `${v.runs} runs`, value: (v.success_rate ?? 0) * 100 })), { color: COLORS.ok, yFmt: (v) => `${Math.round(v)}%` }) : empty("No runs")}</section>
      <section class="card" style="grid-column:1/-1"><h3>Data quality score per run</h3>${lineChart(m.data_quality_trend.map((d) => ({ y: d.quality_score, label: fmtTime(d.at), tick: new Date(d.at).toLocaleDateString() })), { height: 150, yFmt: (v) => `${v.toFixed(0)}%` })}</section>
    </div>
    <section class="card" style="margin-top:16px"><h3>Agent performance</h3><div class="table-wrap"><table><thead><tr><th>Agent</th><th class="right">Runs</th><th class="right">Success</th><th class="right">Errors</th><th class="right">Avg ms</th><th class="right">Tool calls</th><th class="right">Retries</th><th class="right">API errors</th><th class="right">Tokens in/out</th><th>Last run</th></tr></thead><tbody>
      ${m.agents.map((a) => html`<tr><td>${a.name}</td><td class="num">${a.runs}</td><td class="num">${a.success_rate == null ? "-" : fmtFrac(a.success_rate)}</td><td class="num">${a.errors}</td><td class="num">${a.avg_duration_ms == null ? "-" : fmtNum(a.avg_duration_ms, 1)}</td><td class="num">${a.tool_calls}</td><td class="num">${a.retries}</td><td class="num">${a.api_errors}</td><td class="num">${fmtNum(a.tokens_in)} / ${fmtNum(a.tokens_out)}</td><td class="muted nowrap">${a.last_run ? fmtTime(a.last_run) : "-"}</td></tr>`)}</tbody></table></div></section>
    <section class="card" style="margin-top:16px"><div class="card-head"><h3>Incident reports</h3><span class="muted small">Executive summary, evidence, fix, validation, approvals and timeline</span></div>
      ${incs.length ? html`<div class="table-wrap"><table><thead><tr><th>Incident</th><th>Status</th><th>Detected</th><th>Download</th></tr></thead><tbody>
      ${incs.map((i) => html`<tr><td><a href="#/incident/${i.id}">${i.title}</a></td><td>${badge(i.status)}</td><td class="muted nowrap">${fmtTime(i.detected_at)}</td>
      <td class="nowrap">${["json", "csv", "pdf"].map((f) => html`<button class="btn sm" data-id="${i.id}" data-f="${f}">${f.toUpperCase()}</button> `)}</td></tr>`)}</tbody></table></div>` : empty("No incidents to report on")}</section>`);
  $$("[data-f]", root).forEach((b) => (b.onclick = () => withBusy(b, () => API.download(`/api/incidents/${b.dataset.id}/report?format=${b.dataset.f}`, `incident_${b.dataset.id}.${b.dataset.f}`))));
}
