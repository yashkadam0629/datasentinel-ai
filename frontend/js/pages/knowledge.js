import { API, Auth } from "../api.js";
import { html, raw, esc, mount, badge, empty, errorBox, skeleton, fmtFrac, fmtTime, kpi, withBusy, toast, modal, $, $$ } from "../ui.js";

const CATEGORIES = ["documentation", "runbook", "sql", "schema", "incident_history", "policy"];

export default async function knowledge(root) {
  const canEdit = Auth.can("engineer");
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Knowledge Base</h1>
    <p class="page-sub">Documents the RAG agent cites when investigating. Supported: PDF, Markdown, TXT, SQL, Python, CSV (max 10 MB).</p></div></div>
    <div id="status" class="grid kpis"></div>
    ${canEdit ? html`<section class="card"><h3>Upload</h3><div class="dropzone" id="drop"><p>Drag files here or <label style="display:inline;color:#a5b4fc;cursor:pointer;font-size:14px">choose files<input id="file" type="file" multiple hidden accept=".pdf,.md,.markdown,.txt,.sql,.py,.csv"></label></p>
      <div class="row" style="justify-content:center;margin-top:8px"><label style="margin:0">Category <select id="cat"><option value="">auto-detect</option>${raw(CATEGORIES.map((c) => `<option>${c}</option>`).join(""))}</select></label></div></div><div id="up-result" style="margin-top:10px"></div></section>` : ""}
    <section class="card" style="margin-top:16px"><div class="card-head"><h3>Documents</h3></div><div id="docs">${skeleton(3)}</div></section>
    <section class="card" style="margin-top:16px"><div class="card-head"><h3>Retrieval tester</h3><span class="muted small">See exactly what the agents would retrieve for a query</span></div>
      <div class="inline-form"><label style="flex:1;min-width:240px">Query<input id="q" placeholder="Why would an INNER JOIN reduce sales row counts?"></label>
      <label>Category<select id="qcat"><option value="">any</option>${raw(CATEGORIES.map((c) => `<option>${c}</option>`).join(""))}</select></label><button class="btn primary" id="search">Search</button></div><div id="results" style="margin-top:14px"></div></section>`);

  async function loadDocs() {
    try {
      const [docs, st] = await Promise.all([API.get("/api/documents"), API.get("/api/knowledge/status")]);
      mount($("#status", root), html`${kpi("Vector store", st.backend || "-", { tone: st.ok ? "ok" : "err" })}${kpi("Embedder", st.embedder || "-")}${kpi("Document chunks", st.document_chunks ?? "-")}${kpi("Past incidents remembered", st.incidents ?? "-", { hint: "verified fixes only" })}`);
      mount($("#docs", root), docs.length ? html`<div class="table-wrap"><table><thead><tr><th>File</th><th>Type</th><th>Category</th><th>Status</th><th class="right">Chunks</th><th>Uploaded</th><th></th></tr></thead><tbody>
        ${docs.map((d) => html`<tr><td>${d.filename}</td><td>${d.doc_type}</td><td>${d.category}</td><td>${badge(d.status)}${d.error ? html`<div class="small" style="color:#fca5a5">${d.error}</div>` : ""}</td><td class="num">${d.chunk_count}</td><td class="muted nowrap">${fmtTime(d.uploaded_at)}</td>
        <td>${canEdit ? html`<button class="btn sm danger" data-del="${d.id}" data-name="${d.filename}">Delete</button>` : ""}</td></tr>`)}</tbody></table></div>` : empty("No documents yet. Upload runbooks, schema docs or SQL so investigations can cite them."));
      $$("[data-del]", root).forEach((b) => (b.onclick = async () => {
        if (await modal({ title: "Delete document?", danger: true, confirm: "Delete", body: html`“${b.dataset.name}” and its indexed chunks will be removed.` })) withBusy(b, async () => { await API.del(`/api/documents/${b.dataset.del}`); await loadDocs(); }, "Document deleted");
      }));
    } catch (e) { mount($("#docs", root), errorBox(e)); }
  }
  async function upload(files) {
    const out = [];
    for (const file of files) {
      const fd = new FormData(); fd.append("file", file);
      const cat = $("#cat", root).value;
      try { const r = await API.upload(`/api/documents${cat ? `?category=${encodeURIComponent(cat)}` : ""}`, fd); out.push(html`<div>${badge(r.status)} ${file.name}: ${r.status === "indexed" ? `${r.chunk_count} chunk(s)` : r.error}</div>`); }
      catch (e) { out.push(html`<div>${badge("failed")} ${file.name}: ${e.message}</div>`); }
    }
    mount($("#up-result", root), html`${out}`); loadDocs();
  }
  const drop = $("#drop", root);
  if (drop) {
    $("#file", root).onchange = (e) => upload([...e.target.files]);
    ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
    drop.addEventListener("drop", (e) => upload([...e.dataTransfer.files]));
  }
  const run = () => withBusy($("#search", root), async () => {
    const q = $("#q", root).value.trim(); if (q.length < 2) { toast("Enter a query", "err"); return; }
    const r = await API.post("/api/knowledge/search", { query: q, k: 6, category: $("#qcat", root).value || null });
    mount($("#results", root), r.results.length ? html`<p class="muted small">Chunks below ${fmtFrac(r.min_relevance)} relevance are marked and ignored by the agents.</p>${r.results.map((h) => html`<div style="margin:8px 0;padding:10px;border:1px solid var(--border);border-radius:8px;${h.above_threshold ? "" : "opacity:.55"}">
      <div class="row" style="justify-content:space-between"><strong>${h.source}${h.section ? ` › ${h.section}` : ""}</strong><span class="badge ${h.above_threshold ? "ok" : "muted"}">${fmtFrac(h.score)}${h.above_threshold ? "" : " (below threshold)"}</span></div>
      <p class="muted" style="white-space:pre-wrap;margin-top:4px">${h.text.slice(0, 600)}</p></div>`)}` : empty("Nothing retrieved. Upload relevant documents first."));
  });
  $("#search", root).onclick = run; $("#q", root).onkeydown = (e) => e.key === "Enter" && run();
  await loadDocs();
}
