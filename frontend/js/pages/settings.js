import { API, Auth } from "../api.js";
import { fmtTime, html, mount, badge, empty, errorBox, skeleton, kv, fmtNum, withBusy, toast, modal, title, $, $$ } from "../ui.js";

export default async function settings(root, ctx) {
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Settings</h1>
    <p class="page-sub">Runtime configuration status. Secrets such as API keys are set in <span class="mono">.env</span> and are never displayed or editable here.</p></div></div><div id="body">${skeleton(5)}</div>`);
  const [cfg, health] = await Promise.all([API.get("/api/settings/status"), API.get("/api/health")]);
  const row = (k, v) => html`<div class="row" style="justify-content:space-between;padding:8px 0;border-bottom:1px solid var(--border)"><span>${k}</span><span>${v}</span></div>`;
  const kb = cfg.knowledge_base || {};
  mount($("#body", root), html`<div class="grid g2">
    <section class="card"><h3>System health</h3>
      ${row("API", badge(health.status === "ok" ? "healthy" : "degraded"))}${row("Database", html`${badge(health.database ? "healthy" : "failed")} <span class="muted small">${cfg.database_backend}</span>`)}
      ${row("Vector store (Chroma)", html`${badge(health.vector_store ? "healthy" : "failed")} <span class="muted small">${kb.backend || ""}</span>`)}
      ${row("Workflow checkpoints", html`<span class="muted">${health.workflow_checkpointer || "-"}</span>`)}
      ${row("Pipeline execution", html`<span class="badge ${cfg.airflow_enabled ? "ok" : "info"}">${cfg.pipeline_execution_mode}</span>`)}
      ${row("Airflow", cfg.airflow_enabled ? html`${badge("healthy", "Enabled")} <span class="muted small">${cfg.airflow_base_url}</span>` : html`<span class="badge muted">Disabled (simulator mode)</span>`)}</section>
    <section class="card"><h3>LLM provider</h3>
      ${row("Provider", cfg.llm_provider === "none" ? html`<span class="badge muted">None (deterministic only)</span>` : cfg.llm_provider)}${row("Model", cfg.llm_model || "-")}
      ${row("API key", cfg.llm_provider === "none" ? "-" : badge(cfg.llm_api_key_configured ? "healthy" : "failed", cfg.llm_api_key_configured ? "Configured" : "Missing"))}
      <p class="muted small" style="margin-top:10px">Detection, quality checks and SQL fixes are deterministic. An LLM only adds log interpretation and fallback fix proposals. Choose the provider with <span class="mono">LLM_PROVIDER</span> in <span class="mono">.env</span> and restart.</p></section>
    <section class="card"><h3>Default thresholds</h3>${kv(cfg.thresholds)}<p class="muted small" style="margin-top:8px">Override per pipeline on a pipeline's detail page.</p></section>
    <section class="card"><h3>Knowledge base</h3>${kv({ backend: kb.backend, embedder: cfg.embedding_model, chunks: kb.document_chunks, remembered_incidents: kb.incidents, persist_dir: cfg.chroma_persist_dir })}</section>
    <section class="card"><h3>Data quality engine</h3>${kv({ engine: cfg.quality_engine })}
      <p class="muted small" style="margin-top:8px">Rules run on the built-in pandas engine or on Great Expectations (<span class="mono">QUALITY_ENGINE</span> in <span class="mono">.env</span>). Rules Great Expectations cannot express exactly are run by pandas and labelled "[pandas fallback]".</p></section>
    <section class="card"><h3>Your account</h3>${kv({ email: Auth.user.email, name: Auth.user.full_name || "-", role: Auth.user.role })}
      <p class="muted small" style="margin-top:8px">Viewer: read only · Engineer: run pipelines, decide on fixes, upload documents · Admin: also users and demo reset.</p></section>
    ${Auth.can("admin") ? html`<section class="card"><div class="card-head"><h3>Demo controls</h3></div>
      <p class="muted">Restore the canonical SQL transformation and remove demo incidents and executions. Documents and users are kept.</p><button class="btn danger" id="reset" style="margin-top:10px">Reset demo</button></section>` : ""}
    </div>
    <section class="card" style="margin-top:16px"><div class="card-head"><h3>Notification preferences</h3><span id="chan"></span></div><div id="prefs">${skeleton(2)}</div></section>
    ${Auth.can("admin") ? html`<section class="card" style="margin-top:16px"><div class="card-head"><h3>Delivery log</h3><button class="btn sm" id="test-notif">Send test notification</button></div><div id="deliveries">${skeleton(2)}</div></section>` : ""}
    ${Auth.can("admin") ? html`<section class="card" style="margin-top:16px"><div class="card-head"><h3>Users</h3></div><div id="users">${skeleton(2)}</div></section>` : ""}`);

  await loadPrefs(); if (Auth.can("admin")) await loadDeliveries();
  const reset = $("#reset", root);
  if (reset) reset.onclick = async () => {
    if (!(await modal({ title: "Reset the demo?", danger: true, confirm: "Reset", body: html`Demo incidents, executions and notifications will be deleted and the original SQL restored.` }))) return;
    withBusy(reset, async () => { const r = await API.post("/api/demo/reset"); toast(`Demo reset (${r.removed_incidents} incident(s) removed)`, "ok"); ctx.refreshPending(); ctx.refreshBell(); });
  };
  if (Auth.can("admin")) {
    const users = await API.get("/api/users");
    mount($("#users", root), html`<div class="table-wrap"><table><thead><tr><th>Email</th><th>Name</th><th>Role</th></tr></thead><tbody>
      ${users.map((u) => html`<tr><td>${u.email}</td><td>${u.full_name || "-"}</td><td><select data-uid="${u.id}" ${u.id === Auth.user.id ? "disabled" : ""}>${["viewer", "engineer", "admin"].map((r) => html`<option ${r === u.role ? "selected" : ""}>${r}</option>`)}</select></td></tr>`)}</tbody></table></div>`);
    $$("[data-uid]", root).forEach((s) => (s.onchange = async () => {
      try { await API.patch(`/api/users/${s.dataset.uid}/role`, { role: s.value }); toast("Role updated", "ok"); } catch (e) { toast(e.message, "err"); }
    }));
  }
}

async function loadPrefs() {
  const root = document.getElementById("prefs");
  try {
    const d = await API.get("/api/notifications/preferences");
    mount(document.getElementById("chan"), html`<span class="badge ok">In-app</span> <span class="badge ${d.channels.email ? "ok" : "muted"}" title="Configured with SMTP_* variables in .env">Email ${d.channels.email ? "on" : "not configured"}</span> <span class="badge ${d.channels.webhook ? "ok" : "muted"}">Webhook ${d.channels.webhook ? "on" : "not configured"}</span>`);
    mount(root, html`<div class="table-wrap"><table><thead><tr><th>Notify me when…</th><th class="center">In-app</th><th class="center">Email</th></tr></thead><tbody>
      ${Object.entries(d.kinds).map(([k, label]) => html`<tr><td>${label}</td><td class="center"><input type="checkbox" style="width:auto" data-k="${k}" data-c="in_app" ${d.preferences[k].in_app ? "checked" : ""}></td>
      <td class="center"><input type="checkbox" style="width:auto" data-k="${k}" data-c="email" ${d.preferences[k].email ? "checked" : ""} ${d.channels.email ? "" : "disabled"} title="${d.channels.email ? "" : "Email is not configured on the server"}"></td></tr>`)}</tbody></table></div>
      <p class="muted small" style="margin-top:8px">Email goes to ${d.email_address}. ${d.channels.email ? "" : "Ask an administrator to set the SMTP_* variables in .env to enable email."}</p>
      <button class="btn primary" id="save-prefs" style="margin-top:8px">Save preferences</button>`);
    const b = document.getElementById("save-prefs");
    b.onclick = () => withBusy(b, async () => {
      const prefs = {};
      root.querySelectorAll("[data-k]").forEach((i) => { (prefs[i.dataset.k] ||= {})[i.dataset.c] = i.checked; });
      await API.put("/api/notifications/preferences", { preferences: prefs });
    }, "Preferences saved");
  } catch (e) { mount(root, errorBox(e)); }
}
async function loadDeliveries() {
  const box = document.getElementById("deliveries");
  const draw = async () => {
    try {
      const rows = await API.get("/api/notifications/deliveries");
      mount(box, rows.length ? html`<div class="table-wrap"><table><thead><tr><th>When</th><th>Channel</th><th>Recipient</th><th>Status</th><th>Error</th></tr></thead><tbody>
        ${rows.map((r) => html`<tr><td class="nowrap">${fmtTime(r.created_at)}</td><td>${r.channel}</td><td>${r.recipient || "(operator webhook)"}</td><td>${badge(r.status === "sent" ? "success" : "failed", r.status)}</td><td class="muted small">${r.error || ""}</td></tr>`)}</tbody></table></div>` : empty("No external deliveries yet. In-app notifications are not listed here."));
    } catch (e) { mount(box, errorBox(e)); }
  };
  await draw();
  const t = document.getElementById("test-notif");
  t.onclick = () => withBusy(t, async () => {
    const res = await API.post("/api/notifications/test");
    toast(res.map((r) => `${r.channel}: ${r.status}${r.error ? ` (${r.error})` : ""}`).join(" · "), res.some((r) => r.status === "failed") ? "err" : "ok");
  });
}
