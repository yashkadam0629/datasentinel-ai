import { API, Auth } from "../api.js";
import { Live } from "../live.js";
import { html, raw, mount, badge, sourceBadge, empty, errorBox, skeleton, kv, bar, diffView, fmtNum, fmtPct, fmtFrac, fmtDur, fmtTime, fmtClock, title, withBusy, toast, modal, $, $$, esc } from "../ui.js";

const NAMES = { pipeline_monitor: "Monitoring Agent", data_quality: "Data Quality Agent", log_investigation: "Log Investigation Agent", rag_documentation: "RAG Agent", root_cause: "Root Cause Agent", code_debugging: "Debugging Agent", validation: "Validation Agent", human_approval: "Approval Agent", post_execution: "Post-Execution Agent", rollback: "Rollback", fix_application: "Fix Application" };

export default async function investigation(root, ctx) {
  const id = ctx.id;
  let tab = "overview";
  async function load() {
    let d;
    try { d = await API.get(`/api/incidents/${id}`); } catch (e) { mount(root, errorBox(e)); return; }
    draw(d);
  }
  function draw(d) {
    const i = d.incident, fix = d.fixes.find((f) => f.id === d.current_fix_id);
    const canVerify = i.status !== "resolved" && fix?.stage === "applied";
    const canRollback = fix && ["applied", "verified"].includes(fix.stage) && Auth.can("engineer");
    const canInvestigate = ["detected", "investigating", "escalated"].includes(i.status) && Auth.can("engineer");
    mount(root, html`<div class="page-head"><div class="grow"><a href="#/incidents" class="small">← All incidents</a><h1 class="page-title">${i.title}</h1>
      <p class="page-sub">${i.pipeline} · detected ${fmtTime(i.detected_at)}${i.resolved_at ? ` · resolved ${fmtTime(i.resolved_at)}` : ""}</p></div>
      <div class="row">${badge(i.severity)} ${badge(i.status)}
      ${fix && i.status === "awaiting_approval" ? html`<a class="btn primary" href="#/fixes/${fix.id}">Review fix</a>` : ""}
      ${canVerify && Auth.can("engineer") ? html`<button class="btn" id="verify">Verify with a new run</button>` : ""}
      ${canInvestigate ? html`<button class="btn" id="reinvestigate">Re-investigate</button>` : ""}
      ${canRollback ? html`<button class="btn danger" id="rollback">Roll back fix</button>` : ""}
      <button class="btn" data-rep="json">Report JSON</button><button class="btn" data-rep="csv">CSV</button><button class="btn" data-rep="pdf">PDF</button></div></div>
      ${i.status === "escalated" ? html`<div class="notice warn" style="margin-bottom:16px"><strong>Escalated to a human.</strong> ${d.escalation_reason || "No safe automated fix exists."} The platform does not modify source data.</div>` : ""}
      ${i.status === "resolved" ? html`<div class="notice" style="margin-bottom:16px;border-color:var(--success)"><strong>Resolved and verified</strong> by a later real execution.</div>` : ""}
      <div class="tabs" role="tablist">${["overview", "evidence", "timeline", "logs"].map((t) => html`<button role="tab" data-tab="${t}" class="${t === tab ? "active" : ""}">${title(t)}</button>`)}</div>
      <div id="tab"></div>`);
    const show = () => { $$(".tabs button", root).forEach((b) => b.classList.toggle("active", b.dataset.tab === tab)); mount($("#tab", root), tabs[tab](d, fix)); wire(d); };
    $$(".tabs button", root).forEach((b) => (b.onclick = () => { tab = b.dataset.tab; show(); }));
    show();
    const act = (sel, fn, msg) => { const b = $(sel, root); if (b) b.onclick = () => withBusy(b, async () => { await fn(); await load(); }, msg); };
    act("#verify", () => API.post(`/api/incidents/${id}/verify`), "Verification run complete");
    act("#reinvestigate", () => API.post(`/api/incidents/${id}/investigate`), "Investigation re-run");
    const rb = $("#rollback", root);
    if (rb) rb.onclick = async () => { if (await modal({ title: "Roll back this fix?", danger: true, confirm: "Roll back", body: html`The original file is restored from backup. The incident will no longer count as resolved.` })) withBusy(rb, async () => { await API.post(`/api/incidents/${id}/rollback`); await load(); }, "Fix rolled back"); };
    $$("[data-rep]", root).forEach((b) => (b.onclick = () => withBusy(b, () => API.download(`/api/incidents/${id}/report?format=${b.dataset.rep}`, `incident_${id}.${b.dataset.rep}`))));
  }
  const wire = () => {};

  const tabs = {
    overview: (d, fix) => html`<div class="grid g2">
      <section class="card"><h3>Root cause</h3>${rootCause(d.root_cause)}</section>
      <section class="card"><h3>Detection</h3>${d.anomalies.length ? html`<div class="table-wrap"><table><thead><tr><th>Type</th><th>Method</th><th class="right">Expected</th><th class="right">Actual</th><th class="right">Deviation</th></tr></thead><tbody>
        ${d.anomalies.map((a) => html`<tr><td>${title(a.type)} ${badge(a.severity)}</td><td>${a.method}</td><td class="num">${fmtNum(a.expected, 1)}</td><td class="num">${fmtNum(a.actual, 1)}</td><td class="num">${a.deviation_pct == null ? "-" : fmtPct(a.deviation_pct)}</td></tr>`)}</tbody></table></div>
        <p class="muted small" style="margin-top:8px">${d.anomalies[0].recommended_action}</p>` : empty("No statistical anomaly; the incident was raised by a task failure.")}
        ${d.execution ? html`<h3 style="margin:16px 0 8px">Execution</h3>${kv({ source: sourceBadge(d.execution.run_source), status: badge(d.execution.status), scenario: d.execution.scenario, records_in: fmtNum(d.execution.records_in), records_out: fmtNum(d.execution.records_out), duration: fmtDur(d.execution.duration_seconds), failed_task: d.execution.failed_task })}` : ""}</section>
      <section class="card"><h3>Proposed fix</h3>${fix ? html`<div class="row" style="margin-bottom:8px">${badge(fix.stage)} <span class="muted">v${fix.version} · confidence ${fmtFrac(fix.confidence)} (estimate)</span></div>
        <p>${fix.explanation}</p>${diffView(fix.diff)}` : empty("No fix was proposed" + (d.escalation_reason ? `: ${d.escalation_reason}` : ""))}</section>
      <section class="card"><h3>Verification</h3>${verification(fix)}</section></div>`,
    evidence: (d) => html`<div class="grid g2">
      <section class="card"><h3>Log findings</h3>${d.log_findings ? html`${kv({ category: d.log_findings.error_category, failed_task: d.log_findings.failed_task, message: d.log_findings.error_message, explanation: d.log_findings.probable_explanation, confidence: fmtFrac(d.log_findings.confidence), llm_used: d.log_findings.llm_used ? "yes" : "no (deterministic)" })}
        ${d.log_findings.relevant_traceback ? html`<details><summary>Traceback</summary><pre class="logs">${d.log_findings.relevant_traceback}</pre></details>` : ""}` : empty("No log findings")}</section>
      <section class="card"><h3>Data quality</h3>${d.data_quality ? dataQuality(d.data_quality) : empty("Not evaluated")}</section>
      <section class="card" style="grid-column:1/-1"><h3>Documentation &amp; similar incidents (RAG)</h3>${rag(d.rag_evidence)}</section></div>`,
    timeline: (d) => d.timeline.length ? html`<section class="card"><div class="timeline">${d.timeline.map((t) => html`<div class="tl-item ${t.status}"><div class="row"><strong>${NAMES[t.agent] || t.agent}</strong>${badge(t.status)}<span class="muted small">${fmtTime(t.created_at)}</span>
      ${t.duration_ms != null ? html`<span class="muted small">${t.duration_ms} ms</span>` : ""}${t.tool_calls ? html`<span class="muted small">${t.tool_calls} tool call(s)</span>` : ""}</div><div class="muted">${t.message}</div></div>`)}</div></section>` : empty("No timeline recorded"),
    logs: (d) => d.execution ? html`<section class="card"><h3>Execution logs (${d.execution.run_source})</h3><pre class="logs">${d.execution.logs || "(none)"}</pre></section>` : empty("No execution linked"),
  };
  await load();
  let t; const off = Live.on((ev) => { if (ev.incident_id === id && ["post_execution", "human_approval"].includes(ev.agent)) { clearTimeout(t); t = setTimeout(load, 700); } });
  return () => { off(); clearTimeout(t); };
}

function rootCause(rc) {
  if (!rc) return empty("No root cause established");
  return html`<p style="font-size:15px"><strong>${rc.root_cause}</strong></p>
    <div class="row" style="margin:8px 0">${badge(rc.category || "unknown", title(rc.category || "unknown"))}<span class="muted">confidence ${fmtFrac(rc.confidence)}</span></div>${bar(rc.confidence, rc.confidence > 0.7 ? "ok" : "warn")}
    ${rc.impact ? html`<p class="muted" style="margin-top:10px">${rc.impact}</p>` : ""}
    <h3 class="muted small" style="margin:14px 0 4px">CONFIRMED FACTS (observed)</h3>${rc.confirmed_facts?.length ? html`<ul class="bul">${rc.confirmed_facts.map((x) => html`<li>${x}</li>`)}</ul>` : html`<p class="muted">None</p>`}
    <h3 class="muted small" style="margin:14px 0 4px">HYPOTHESES (not confirmed)</h3>${rc.hypotheses?.length ? html`<ul class="bul">${rc.hypotheses.map((x) => html`<li>${x}</li>`)}</ul>` : html`<p class="muted">None</p>`}
    ${rc.supporting_evidence?.length ? html`<details><summary>Supporting evidence</summary><ul class="bul">${rc.supporting_evidence.map((x) => html`<li>${typeof x === "string" ? x : JSON.stringify(x)}</li>`)}</ul></details>` : ""}
    ${rc.alternatives?.length ? html`<details><summary>Alternative causes considered</summary><ul class="bul">${rc.alternatives.map((a) => html`<li>${a.root_cause || a.cause || JSON.stringify(a)} ${a.confidence != null ? html`<span class="muted">(${fmtFrac(a.confidence)})</span>` : ""}</li>`)}</ul></details>` : ""}`;
}
function dataQuality(q) {
  const rl = q.row_loss || {};
  return html`<div class="row"><strong style="font-size:22px">${fmtPct(q.score)}</strong><span class="muted">quality score</span></div>
    ${rl.lost_rows ? html`<div class="notice warn" style="margin:10px 0">Row loss: ${fmtNum(rl.lost_rows)} of ${fmtNum(rl.source_rows)} source rows (${rl.source_rows ? fmtPct((rl.lost_rows / rl.source_rows) * 100) : "-"}) are missing from the output.</div>` : ""}
    <ul class="plain" style="margin-top:8px">${[...(q.failed_checks || []), ...(q.passed_checks || [])].map((c) => html`<li><span class="dot ${c.passed ? "ok" : "err"}"></span>${title(c.name)} <span class="muted small">${c.detail}</span></li>`)}</ul>
    ${q.recommendations?.length ? html`<h3 class="muted small" style="margin:12px 0 4px">RECOMMENDATIONS</h3><ul class="bul">${q.recommendations.map((r) => html`<li>${r}</li>`)}</ul>` : ""}`;
}
function rag(ev) {
  if (!ev) return empty("No retrieval was performed");
  const chunks = ev.chunks || [], sim = ev.similar_incidents || [];
  return html`<p class="muted small">Query: ${ev.query}${ev.note ? ` · ${ev.note}` : ""}</p>
    ${chunks.length ? chunks.map((c) => html`<div style="margin:10px 0;padding:10px;border:1px solid var(--border);border-radius:8px"><div class="row" style="justify-content:space-between"><strong>${c.source}${c.section ? ` › ${c.section}` : ""}${c.page ? ` (p.${c.page})` : ""}</strong><span class="badge info">relevance ${fmtFrac(c.relevance)}</span></div>
      ${c.flagged ? html`<div class="badge warn">instruction-like text was redacted</div>` : ""}<p class="muted" style="white-space:pre-wrap">${c.text}</p></div>`) : empty("No documentation above the relevance threshold. Upload runbooks on the Knowledge Base page.")}
    ${sim.length ? html`<h3 class="muted small" style="margin:14px 0 4px">SIMILAR PAST INCIDENTS (incident memory, verified fixes only)</h3>${sim.map((s) => html`<div style="margin:8px 0;padding:10px;border:1px solid var(--border);border-radius:8px">
      <div class="row" style="justify-content:space-between"><strong>${title(s.category || "incident")}</strong><span class="row">${badge(s.outcome || "verified")}<span class="badge info">similarity ${fmtFrac(s.similarity)}</span></span></div>
      <p class="muted" style="margin-top:4px">${s.root_cause || ""}</p>${s.fix_summary ? html`<p class="small"><strong>Fix that worked:</strong> ${s.fix_summary}</p>` : ""}
      ${s.incident_id ? html`<a class="small" href="#/incident/${s.incident_id}">Open that incident</a>` : ""}</div>`)}` : html`<p class="muted small" style="margin-top:10px">No similar verified incidents in memory yet. Each verified fix is remembered for next time.</p>`}`;
}
function verification(fix) {
  const p = fix?.post_execution;
  if (!p) return empty(fix ? "Not verified yet. Verification happens after the fix is applied and a new run is observed." : "No fix to verify");
  return html`<div class="row">${badge(p.anomaly_resolved ? "resolved" : "failed", p.anomaly_resolved ? "Anomaly resolved" : "Anomaly persists")}</div><p style="margin-top:8px">${p.summary || ""}</p>
    <ul class="plain">${(p.checks || []).map((c) => html`<li><span class="dot ${c.passed ? "ok" : "err"}"></span>${title(c.name)} <span class="muted small">${c.detail}</span></li>`)}</ul>
    ${p.new_problems?.length ? html`<div class="notice warn">New problems: ${p.new_problems.join("; ")}</div>` : ""}`;
}
