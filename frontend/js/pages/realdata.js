// "Run on your own data": upload a CSV, check the suggested column mapping, run the real pipeline on it.
import { API } from "../api.js";
import { html, raw, esc, mount, badge, fmtNum, fmtDur, withBusy, title, $, $$ } from "../ui.js";

const opts = (cols, selected, none = "- not in my file -") =>
  raw(`<option value="">${esc(none)}</option>` + cols.map((c) => `<option value="${esc(c)}"${c === selected ? " selected" : ""}>${esc(c)}</option>`).join(""));

export function realDataCard(onDone) {
  const el = document.createElement("section");
  el.className = "card";
  let fields = null;
  mount(el, html`<div class="card-head"><h3>Run on your own data</h3><span class="muted small">Real CSV, not synthetic. Nothing is cleaned or invented.</span></div>
    <p class="muted small">Upload a sales export (for example the UCI "Online Retail II" file). The real pipeline code runs on it and the agents monitor the result.
      Blank ids, negative quantities and duplicates are kept so they can be found. The first upload has no history, so only quality and row-loss checks apply; later uploads are also compared with earlier ones.</p>
    <div class="inline-form"><label>CSV file<input type="file" id="rd-file" accept=".csv,text/csv"></label></div>
    <div id="rd-body" style="margin-top:12px"></div>`);

  const body = $("#rd-body", el);
  $("#rd-file", el).onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    mount(body, html`<p class="muted">Reading ${file.name}…</p>`);
    try {
      fields = fields || await API.get("/api/data/fields");
      const fd = new FormData(); fd.append("file", file);
      const pv = await API.upload("/api/data/preview", fd);
      drawMapping(file, pv);
    } catch (err) {
      mount(body, html`<div class="error-box" role="alert">${err.message}</div>`);
    }
  };

  function drawMapping(file, pv) {
    const sm = pv.suggested_mapping, cols = pv.columns;
    const all = [...fields.required, ...fields.optional];
    const tid = Array.isArray(sm.transaction_id) ? sm.transaction_id : [sm.transaction_id].filter(Boolean);
    const row = (f) => f === "transaction_id"
      ? html`<label>${f} <span class="muted small">(required)</span><span style="display:flex;gap:6px"><select data-f="transaction_id" data-i="0">${opts(cols, tid[0])}</select>
          <select data-f="transaction_id" data-i="1">${opts(cols, tid[1], "- combine with (optional) -")}</select></span><span class="muted small">${fields.help[f]}</span></label>`
      : html`<label>${f} ${fields.required.includes(f) ? html`<span class="muted small">(required)</span>` : ""}<select data-f="${f}">${opts(cols, sm[f])}</select><span class="muted small">${fields.help[f]}</span></label>`;
    mount(body, html`<div class="notice">${pv.rows.toLocaleString()} rows, ${cols.length} columns in <strong>${pv.filename}</strong>.
        ${pv.preset === "online_retail" ? html`Recognised the <strong>Online Retail</strong> layout and filled the mapping for you.` : "Please check the mapping below."}</div>
      <div class="table-wrap" style="margin:10px 0"><table><thead><tr>${cols.map((c) => html`<th>${c}</th>`)}</tr></thead>
        <tbody>${pv.sample.map((r) => html`<tr>${cols.map((c) => html`<td class="muted small">${r[c]}</td>`)}</tr>`)}</tbody></table></div>
      <h4 style="margin:8px 0">Which column is which?</h4>
      <div class="grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px">${all.map(row)}</div>
      <div style="margin-top:14px"><button class="btn primary" id="rd-run">Run pipeline on this file</button></div>
      <div id="rd-result" style="margin-top:12px"></div>`);

    $("#rd-run", body).onclick = (e) => withBusy(e.currentTarget, async () => {
      const mapping = {};
      for (const f of all) {
        if (f === "transaction_id") {
          const parts = $$('select[data-f="transaction_id"]', body).map((s) => s.value).filter(Boolean);
          if (parts.length) mapping.transaction_id = parts;
        } else {
          const v = $(`select[data-f="${f}"]`, body).value;
          if (v) mapping[f] = v;
        }
      }
      const fd = new FormData(); fd.append("file", file); fd.append("mapping", JSON.stringify(mapping));
      try {
        const r = await API.upload("/api/data/runs", fd);
        mount($("#rd-result", body), html`<div class="notice">${badge("uploaded_data", "REAL DATA")} Finished with outcome <strong>${title(r.outcome)}</strong>:
            ${fmtNum(r.execution.records_in)} rows in, ${fmtNum(r.execution.records_out)} out, quality score ${r.execution.quality_score ?? "n/a"}, ${fmtDur(r.execution.duration_seconds)}.
            ${r.history_runs ? html`Compared with ${r.history_runs} earlier upload(s).` : html`First upload: no history yet, so only quality and row-loss checks applied.`}
            ${r.incident_id ? html`<a href="#/incident/${r.incident_id}">Open the incident →</a>` : html`No problems found.`}
            <ul class="small muted">${r.import_notes.map((n) => html`<li>${n}</li>`)}</ul></div>`);
        if (onDone) onDone();
      } catch (err) {
        mount($("#rd-result", body), html`<div class="error-box" role="alert">${err.message}</div>`);
      }
    });
  }
  return el;
}
