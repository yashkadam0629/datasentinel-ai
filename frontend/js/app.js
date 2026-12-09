// App shell: authentication, hash router, navigation, notifications bell.
import { API, Auth } from "./api.js";
import { startLive, stopLive, Live } from "./live.js";
import { $, $$, esc, html, mount, errorBox, skeleton, timeAgo, badge, toast } from "./ui.js";

const ROUTES = [
  { path: "overview", label: "Overview", icon: "◧", page: () => import("./pages/overview.js") },
  { path: "pipelines", label: "Pipelines", icon: "⇄", page: () => import("./pages/pipelines.js") },
  { path: "activity", label: "Live Agent Activity", icon: "◉", page: () => import("./pages/activity.js") },
  { path: "incidents", label: "Incidents", icon: "⚠", page: () => import("./pages/incidents.js"), alsoMatches: ["incident"] },
  { path: "fixes", label: "Fix Review", icon: "✎", page: () => import("./pages/fixes.js"), badge: true },
  { path: "knowledge", label: "Knowledge Base", icon: "▤", page: () => import("./pages/knowledge.js") },
  { path: "analytics", label: "Analytics & Reports", icon: "▥", page: () => import("./pages/analytics.js") },
  { path: "settings", label: "Settings", icon: "⚙", page: () => import("./pages/settings.js") },
];
const DETAIL = { incident: () => import("./pages/investigation.js") };   // #/incident/<id>
let cleanup = null, renderToken = 0, offLive = null;

// ---------------------------------------------------------------- auth
let registering = false;
function showLogin() {
  stopLive(); $("#app-view").hidden = true; $("#login-view").hidden = false; $("#login-password").value = "";
  setMode(false);
}
function setMode(reg) {
  registering = reg;
  $("#login-name-wrap").hidden = !reg;
  $("#login-submit").textContent = reg ? "Create account" : "Sign in";
  $("#login-toggle").textContent = reg ? "I already have an account" : "Create an account";
  $("#login-error").textContent = "";
}
async function submitLogin(e) {
  e.preventDefault();
  const btn = $("#login-submit"); btn.disabled = true; $("#login-error").textContent = "";
  try {
    const body = { email: $("#login-email").value, password: $("#login-password").value };
    if (registering) body.full_name = $("#login-name").value;
    const r = await API.post(registering ? "/api/auth/register" : "/api/auth/login", body);
    Auth.token = r.access_token; Auth.user = r.user;
    enterApp();
  } catch (err) { $("#login-error").textContent = err.message; }
  finally { btn.disabled = false; }
}

function enterApp() {
  $("#login-view").hidden = true; $("#app-view").hidden = false;
  $("#user-chip").textContent = `${Auth.user.email} · ${Auth.user.role}`;
  buildNav();
  startLive((s) => { const el = $("#ws-state"); el.className = `badge ${s === "connected" ? "ok" : "warn"}`; el.textContent = s; });
  offLive = Live.on(onLiveEvent);
  refreshBell(); route();
}
function logout() {
  clearTimeout(bellTimer); if (offLive) { offLive(); offLive = null; }
  Auth.token = null; Auth.user = null; if (cleanup) { cleanup(); cleanup = null; } showLogin(); }

// ---------------------------------------------------------------- nav + router
function buildNav() {
  mount($("#nav"), html`${ROUTES.map((r) => html`<a href="#/${r.path}" data-route="${r.path}"><span class="ico">${r.icon}</span>${r.label}${r.badge ? html`<span class="pill" id="pending-pill" hidden>0</span>` : ""}</a>`)}`);
  refreshPending();
}
async function refreshPending() {
  if (!Auth.user) return;
  try {
    const n = (await API.get("/api/fixes/pending")).length, pill = $("#pending-pill");
    if (pill) { pill.textContent = n; pill.hidden = n === 0; }
  } catch { /* shown on the page itself */ }
}
function parseHash() {
  const [, seg = "overview", id] = location.hash.split("/");
  return { seg: decodeURIComponent(seg), id: id ? decodeURIComponent(id) : null };
}
async function route() {
  if (!Auth.user) return;
  const { seg, id } = parseHash();
  const def = ROUTES.find((r) => r.path === seg);
  const loader = DETAIL[seg] && id ? DETAIL[seg] : def?.page;
  const main = $("#main"), my = ++renderToken;
  if (cleanup) { try { cleanup(); } catch (e) { console.error(e); } cleanup = null; }
  $$("#nav a").forEach((a) => a.classList.toggle("active", a.dataset.route === seg || (seg === "incident" && a.dataset.route === "incidents")));
  $("#topbar-title").textContent = def?.label || (seg === "incident" ? "Incident Investigation" : "Not found");
  $("#sidebar").classList.remove("open");
  if (!loader) { mount(main, html`<div class="empty">Page not found. <a href="#/overview">Go to the overview</a></div>`); return; }
  mount(main, skeleton(5));
  try {
    const mod = await loader();
    if (my !== renderToken) return;                       // user navigated away while loading
    mount(main, "");
    const c = await mod.default(main, { id, refreshPending, refreshBell });
    if (my === renderToken) cleanup = typeof c === "function" ? c : null; else if (typeof c === "function") c();
    main.focus({ preventScroll: true });
  } catch (e) {
    console.error(e);
    if (my === renderToken) mount(main, errorBox(e));
  }
}

// ---------------------------------------------------------------- notifications
let bellTimer;
async function refreshBell() {
  if (!Auth.user) return;
  try {
    const list = await API.get("/api/notifications");
    const unread = list.filter((n) => !n.is_read).length, c = $("#bell-count");
    c.textContent = unread; c.hidden = unread === 0;
    mount($("#bell-panel"), list.length ? html`${list.slice(0, 30).map((n) => html`<div class="n ${n.is_read ? "" : "unread"}">
        <div class="row" style="justify-content:space-between"><strong>${n.title}</strong><span class="muted small">${timeAgo(n.created_at)}</span></div>
        <div class="muted small">${n.body}</div>${n.incident_id ? html`<a class="small" href="#/incident/${n.incident_id}">Open incident</a>` : ""}</div>`)}
      <div class="n center"><button class="btn sm" id="mark-read">Mark all read</button></div>` : html`<div class="empty">No notifications</div>`);
    const mr = $("#mark-read"); if (mr) mr.onclick = async () => { await API.post("/api/notifications/read"); refreshBell(); };
  } catch { /* non-critical */ }
}
function onLiveEvent(ev) {
  clearTimeout(bellTimer);
  bellTimer = setTimeout(() => { refreshBell(); refreshPending(); }, 800);
  if (ev.status === "success" && ev.agent === "human_approval" && /waiting/i.test(ev.message)) toast("A fix is waiting for your approval");
}

// ---------------------------------------------------------------- boot
document.addEventListener("DOMContentLoaded", async () => {
  $("#login-form").addEventListener("submit", submitLogin);
  $("#login-toggle").addEventListener("click", () => setMode(!registering));
  $("#logout").addEventListener("click", logout);
  $("#menu-btn").addEventListener("click", () => $("#sidebar").classList.toggle("open"));
  $("#bell").addEventListener("click", (e) => { e.stopPropagation(); $("#bell-panel").hidden = !$("#bell-panel").hidden; });
  document.addEventListener("click", (e) => { if (!e.target.closest(".bell-wrap")) $("#bell-panel").hidden = true; });
  window.addEventListener("hashchange", route);
  window.addEventListener("auth:expired", () => { if (Auth.user) { toast("Session expired; please sign in again", "err"); logout(); } });
  if (Auth.token) {
    try { Auth.user = await API.get("/api/auth/me"); enterApp(); return; } catch { Auth.token = null; }
  }
  showLogin();
});
export { refreshPending, refreshBell };
