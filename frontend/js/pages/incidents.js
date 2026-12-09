import { API } from "../api.js";
import { Live } from "../live.js";
import { html, raw, mount, badge, empty, errorBox, skeleton, timeAgo, fmtTime, $, $$ } from "../ui.js";

export default async function incidents(root) {
  const f = { status: "", severity: "" };
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Incidents</h1>
    <p class="page-sub">Every detected anomaly or failure, with its investigation and fix status. An incident is resolved only after a later run verifies the fix.</p></div>
    <div class="row"><select id="f-status" aria-label="Status"><option value="">All statuses</option>${raw(["detected", "investigating", "awaiting_approval", "escalated", "resolved", "rejected", "rolled_back"].map((s) => `<option>${s}</option>`).join(""))}</select>
    <select id="f-sev" aria-label="Severity"><option value="">All severities</option><option>critical</option><option>high</option><option>medium</option><option>low</option></select></div></div>
    <section class="card" id="box">${skeleton(5)}</section>`);
  const box = $("#box", root);
  async function load() {
    try {
      const q = new URLSearchParams(Object.entries(f).filter(([, v]) => v));
      const list = await API.get(`/api/incidents?${q}`);
      mount(box, list.length ? html`<div class="table-wrap"><table><thead><tr><th>Incident</th><th>Pipeline</th><th>Severity</th><th>Status</th><th>Root cause</th><th>Detected</th></tr></thead><tbody>
        ${list.map((i) => html`<tr class="clickable" data-id="${i.id}"><td><strong>${i.title}</strong></td><td>${i.pipeline}</td><td>${badge(i.severity)}</td><td>${badge(i.status)}</td>
        <td class="muted" style="max-width:360px">${i.root_cause || "-"}</td><td class="muted nowrap" title="${fmtTime(i.detected_at)}">${timeAgo(i.detected_at)}</td></tr>`)}</tbody></table></div>`
        : empty("No incidents match. Run a scenario from the Pipelines page to generate one."));
      $$("tr[data-id]", box).forEach((tr) => (tr.onclick = () => (location.hash = `#/incident/${tr.dataset.id}`)));
    } catch (e) { mount(box, errorBox(e)); }
  }
  $("#f-status", root).onchange = (e) => { f.status = e.target.value; load(); };
  $("#f-sev", root).onchange = (e) => { f.severity = e.target.value; load(); };
  await load();
  let t; const off = Live.on((ev) => { if (ev.agent === "post_execution" || ev.agent === "human_approval") { clearTimeout(t); t = setTimeout(load, 600); } });
  return () => { off(); clearTimeout(t); };
}
