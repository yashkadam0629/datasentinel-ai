import { API, Auth } from "../api.js";
import { html, raw, mount, badge, empty, errorBox, skeleton, kv, bar, diffView, fmtFrac, fmtNum, fmtTime, title, withBusy, toast, modal, $, $$, esc } from "../ui.js";

export default async function fixes(root, ctx) {
  return ctx.id ? review(root, ctx) : pending(root, ctx);
}

async function pending(root, ctx) {
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Fix Review</h1>
    <p class="page-sub">Proposed fixes waiting for a human decision. Nothing is applied without approval.</p></div></div><section class="card" id="box">${skeleton(3)}</section>`);
  const list = await API.get("/api/fixes/pending");
  mount($("#box", root), list.length ? html`<div class="table-wrap"><table><thead><tr><th>Incident</th><th>Fix</th><th>Target</th><th class="right">Confidence</th><th>Validation</th><th></th></tr></thead><tbody>
    ${list.map((f) => html`<tr><td><a href="#/incident/${f.incident_id}">${f.incident.title}</a></td><td>v${f.version} ${badge(f.stage)}</td><td class="mono">${f.target_file}</td><td class="num">${fmtFrac(f.confidence)}</td>
    <td>${badge(f.validation?.passed ? "passed" : "failed")} <span class="muted small">${(f.validation?.checks || []).filter((c) => c.passed).length}/${(f.validation?.checks || []).length} checks</span></td><td><a class="btn sm primary" href="#/fixes/${f.id}">Review</a></td></tr>`)}</tbody></table></div>`
    : empty("No fixes are waiting for approval. Run the “Sales records drop by 40%” scenario to generate one."));
}

async function review(root, ctx) {
  const id = ctx.id;
  async function load() {
    let f;
    try { f = await API.get(`/api/fixes/${id}`); } catch (e) { mount(root, errorBox(e)); return; }
    draw(f);
  }
  function draw(f) {
    const v = f.validation, inc = f.incident, canAct = f.can_approve && Auth.can("engineer");
    const w = f.what_if || {};
    mount(root, html`<div class="page-head"><div class="grow"><a href="#/fixes" class="small">← Pending fixes</a><h1 class="page-title">Review fix v${f.version}</h1>
      <p class="page-sub"><a href="#/incident/${f.incident_id}">${inc.title}</a> · target <span class="mono">${f.target_file}</span></p></div><div class="row">${badge(f.stage)} ${f.edited_by_human ? badge("manual_edit", "Human-edited") : ""}</div></div>
      ${!f.can_approve ? html`<div class="notice warn" style="margin-bottom:16px">This fix cannot be approved right now: ${f.stage !== "validated" ? `its stage is “${f.stage}”` : v && !v.passed ? "validation failed" : "the incident is no longer awaiting approval"}.</div>` : ""}
      ${!Auth.can("engineer") ? html`<div class="notice" style="margin-bottom:16px">You are a <strong>${Auth.user.role}</strong>; deciding on fixes requires the engineer role.</div>` : ""}
      <div class="grid g2"><section class="card"><h3>What changes</h3><p>${f.explanation}</p>${diffView(f.diff)}</section>
      <section class="card"><h3>Confidence &amp; what-if</h3>
        <div class="row"><strong style="font-size:28px">${fmtFrac(f.confidence)}</strong><span class="muted">estimate, not a guarantee</span></div>${bar(f.confidence, f.confidence > 0.7 ? "ok" : "warn")}
        ${v?.confidence_breakdown?.components ? html`<ul class="plain" style="margin-top:10px">${Object.entries(v.confidence_breakdown.components).map(([k, x]) => html`<li class="row" style="justify-content:space-between"><span>${title(k)}</span><span class="muted">${fmtFrac(x, 1)} of score</span></li>`)}</ul>` : ""}
        <p class="muted small" style="margin-top:8px">${f.confidence_note}</p>
        <h3 style="margin:16px 0 8px">What-if (real sandbox run on test data)</h3>
        ${w.proposed_output_rows != null ? kv({ current_output_rows: fmtNum(w.current_output_rows), proposed_output_rows: fmtNum(w.proposed_output_rows), expected_output_rows: fmtNum(w.expected_output_rows), source: w.source }) : empty("No what-if data for this fix")}
        ${w.risks?.length ? html`<div class="notice warn" style="margin-top:10px"><strong>Risks:</strong><ul class="bul">${w.risks.map((r) => html`<li>${r}</li>`)}</ul></div>` : ""}</section></div>
      <section class="card" style="margin-top:16px"><div class="card-head"><h3>Validation results</h3>${v ? badge(v.passed ? "passed" : "failed") : ""}
        ${Auth.can("engineer") && f.stage !== "applied" && f.stage !== "verified" ? html`<button class="btn sm" id="revalidate">Re-run validation</button>` : ""}</div>
        ${v ? html`<ul class="plain">${v.checks.map((c) => html`<li><span class="dot ${c.passed ? "ok" : c.critical ? "err" : "warn"}"></span><strong>${title(c.name)}</strong> ${c.critical ? html`<span class="badge muted">critical</span>` : ""} <span class="muted">${c.detail}</span></li>`)}</ul>
        ${v.warnings?.length ? html`<div class="notice warn" style="margin-top:10px">${v.warnings.join(" · ")}</div>` : ""}` : empty("Not validated")}</section>
      <div class="grid g2" style="margin-top:16px"><section class="card"><h3>Original code</h3><pre class="code">${f.original_code}</pre></section><section class="card"><h3>Proposed code</h3><pre class="code">${f.proposed_code}</pre></section></div>
      ${canAct ? html`<section class="card" style="margin-top:16px"><h3>Your decision</h3>
        <label>Reason (recorded in the audit trail)<input id="reason" maxlength="1000" placeholder="e.g. Reviewed diff; LEFT JOIN preserves unmatched sales rows"></label>
        <div class="row"><button class="btn success" id="approve">Approve &amp; apply</button><button class="btn danger" id="reject">Reject</button><button class="btn" id="regen">Regenerate</button><button class="btn" id="edit">Edit manually…</button></div>
        <div id="edit-box" hidden style="margin-top:14px"><label>Edited code (re-validated before it can be approved)<textarea id="edit-code" rows="14" spellcheck="false">${f.proposed_code}</textarea></label><button class="btn primary" id="submit-edit">Submit edit for validation</button></div></section>` : ""}
      <section class="card" style="margin-top:16px"><h3>Approval history</h3>${f.approvals.length ? html`<ul class="plain">${f.approvals.map((a) => html`<li>${badge(a.decision)} <strong>${a.user}</strong> <span class="muted">${fmtTime(a.created_at)}</span> ${a.reason ? html`- ${a.reason}` : ""}</li>`)}</ul>` : empty("No decisions yet")}</section>`);
    wire(f);
  }
  function wire(f) {
    const reason = () => ($("#reason", root)?.value.trim() || null);
    const decide = (sel, path, extra = {}) => { const b = $(sel, root); if (b) b.onclick = () => withBusy(b, async () => post(path, extra)); };
    async function post(path, extra = {}) {
      const r = await API.post(`/api/fixes/${id}/${path}`, { reason: reason(), fix_version: f.version, ...extra });
      ctx.refreshPending(); ctx.refreshBell();
      const st = r.incident.status;
      toast(path === "approve" ? (st === "resolved" ? "Fix applied and verified; incident resolved" : `Fix approved; incident is now ${st}`) : `Decision recorded: ${path}`, "ok");
      if (path === "approve" || path === "reject") location.hash = `#/incident/${f.incident_id}`;
      else { const cur = r.current_fix_id; if (cur && cur !== id) location.hash = `#/fixes/${cur}`; else load(); }
    }
    const ap = $("#approve", root);
    if (ap) ap.onclick = async () => {
      const ok = await modal({ title: "Apply this fix?", confirm: "Approve & apply", body: html`The file <span class="mono">${f.target_file}</span> will be backed up and replaced, then a new execution verifies the result. You can roll back afterwards.` });
      if (ok) withBusy(ap, () => post("approve"));
    };
    decide("#reject", "reject"); decide("#regen", "regenerate");
    const eb = $("#edit", root); if (eb) eb.onclick = () => ($("#edit-box", root).hidden = false);
    const se = $("#submit-edit", root); if (se) se.onclick = () => withBusy(se, () => post("edit", { code: $("#edit-code", root).value }));
    const rv = $("#revalidate", root); if (rv) rv.onclick = () => withBusy(rv, async () => { await API.post(`/api/fixes/${id}/revalidate`); await load(); }, "Validation re-run");
  }
  await load();
}
