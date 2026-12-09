import { API } from "../api.js";
import { Live } from "../live.js";
import { html, mount, badge, empty, fmtClock, fmtNum, fmtFrac, fmtDur, errorBox, skeleton, $, esc, raw } from "../ui.js";

const ORDER = ["pipeline_monitor", "data_quality", "log_investigation", "rag_documentation", "root_cause", "code_debugging", "validation", "human_approval", "post_execution"];
const NAMES = { pipeline_monitor: "Monitoring", data_quality: "Data Quality", log_investigation: "Log Investigation", rag_documentation: "RAG Docs", root_cause: "Root Cause", code_debugging: "Debugging", validation: "Validation", human_approval: "Approval", post_execution: "Post-Execution" };

export default async function activity(root) {
  let paused = false, fAgent = "", fStatus = "", fInc = "";
  const state = {}; // agent -> latest status for the flow diagram
  mount(root, html`<div class="page-head"><div class="grow"><h1 class="page-title">Live Agent Activity</h1>
    <p class="page-sub">Real events streamed over WebSocket as the LangGraph workflow runs. Nothing here is simulated.</p></div>
    <div class="row"><button class="btn" id="pause">Pause</button><button class="btn" id="clear">Clear view</button></div></div>
    <section class="card"><h3>Workflow</h3><div class="flow" id="flow"></div></section>
    <div class="grid g2" style="margin-top:16px;grid-template-columns:minmax(0,3fr) minmax(0,2fr)">
      <section class="card"><div class="card-head"><h3>Event stream</h3><div class="row">
        <select id="f-agent" aria-label="Filter by agent"><option value="">All agents</option>${raw(ORDER.map((a) => `<option value="${a}">${esc(NAMES[a])}</option>`).join(""))}</select>
        <select id="f-status" aria-label="Filter by status"><option value="">All statuses</option><option>started</option><option>success</option><option>error</option></select></div></div>
        <div class="feed" id="feed"></div></section>
      <section class="card"><div class="card-head"><h3>Agent statistics</h3></div><div id="stats">${skeleton(5)}</div></section>
    </div>`);
  const feed = $("#feed"), flow = $("#flow");
  let cleared = 0;

  function drawFlow() {
    mount(flow, html`${ORDER.map((a, i) => html`${i ? html`<span class="arrow">→</span>` : ""}<div class="node ${state[a] === "started" ? "active" : state[a] === "error" ? "err" : state[a] === "success" ? "done" : ""}">
      <strong>${NAMES[a]}</strong><div class="muted small">${state[a] || "idle"}</div></div>`)}`);
  }
  const row = (ev) => html`<div class="ev"><span class="muted small">${fmtClock(ev.timestamp)}</span>
    <span>${badge(ev.status)} <strong class="small">${NAMES[ev.agent] || ev.display_name || ev.agent}</strong></span>
    <span>${ev.message}${ev.incident_id ? html` <a class="small" href="#/incident/${ev.incident_id}">incident</a>` : ""}
      <span class="muted small">${ev.duration_ms != null ? ` · ${ev.duration_ms} ms` : ""}${ev.llm_used ? ` · LLM ${ev.tokens_in}/${ev.tokens_out} tok` : ""}${ev.tool_calls ? ` · ${ev.tool_calls} tool call(s)` : ""}</span></span></div>`;
  const pass = (ev) => (!fAgent || ev.agent === fAgent) && (!fStatus || ev.status === fStatus);
  function redraw() {
    const evs = Live.events.slice(cleared).filter(pass).slice(-200).reverse();
    mount(feed, evs.length ? html`${evs.map(row)}` : empty("Waiting for events. Run a scenario from the Pipelines page."));
  }
  Live.events.forEach((e) => (state[e.agent] = e.status)); drawFlow(); redraw();

  const off = Live.on((ev) => {
    state[ev.agent] = ev.status; drawFlow();
    if (paused || !pass(ev)) return;
    const first = feed.querySelector(".empty"); if (first) first.remove();
    feed.insertAdjacentHTML("afterbegin", row(ev).s);
    while (feed.children.length > 200) feed.lastChild.remove();
    loadStats();
  });
  $("#pause").onclick = (e) => { paused = !paused; e.target.textContent = paused ? "Resume" : "Pause"; if (!paused) redraw(); };
  $("#clear").onclick = () => { cleared = Live.events.length; redraw(); };
  $("#f-agent").onchange = (e) => { fAgent = e.target.value; redraw(); };
  $("#f-status").onchange = (e) => { fStatus = e.target.value; redraw(); };

  let statTimer;
  async function loadStats() {
    clearTimeout(statTimer);
    statTimer = setTimeout(async () => {
      try {
        const s = await API.get("/api/agents");
        mount($("#stats"), html`<div class="table-wrap"><table><thead><tr><th>Agent</th><th class="right">Runs</th><th class="right">Success</th><th class="right">Avg ms</th><th class="right">Tokens</th></tr></thead><tbody>
          ${s.map((a) => html`<tr title="${a.description}"><td>${a.name}${a.can_use_llm ? html` <span class="badge muted">LLM optional</span>` : ""}</td><td class="num">${a.runs}</td><td class="num">${a.success_rate == null ? "-" : fmtFrac(a.success_rate)}</td>
          <td class="num">${a.avg_duration_ms == null ? "-" : fmtNum(a.avg_duration_ms, 1)}</td><td class="num">${fmtNum(a.tokens_in + a.tokens_out)}</td></tr>`)}</tbody></table></div>
          <p class="muted small" style="margin-top:8px">Token counts stay at 0 unless an LLM provider is configured; the core agents are deterministic.</p>`);
      } catch (e) { mount($("#stats"), errorBox(e)); }
    }, 400);
  }
  statTimer = setTimeout(() => {}, 0); loadStats();
  return () => { off(); clearTimeout(statTimer); };
}
