// Single WebSocket connection shared by all pages. Events are real workflow events from the backend.
import { Auth } from "./api.js";
const listeners = new Set();
const seen = new Set();
export const Live = {
  events: [], state: "disconnected",
  on(fn) { listeners.add(fn); return () => listeners.delete(fn); },
};
let ws, retry = 1000, stopped = false, stateCb = () => {};
const keyOf = (e) => `${e.timestamp}|${e.agent}|${e.status}|${e.message}`;

export function startLive(onState) {
  stateCb = onState || stateCb; stopped = false;
  if (ws && ws.readyState <= 1) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/events?token=${encodeURIComponent(Auth.token || "")}`);
  ws.onopen = () => { retry = 1000; Live.state = "connected"; stateCb("connected"); };
  ws.onmessage = (m) => {
    let ev; try { ev = JSON.parse(m.data); } catch { return; }
    const k = keyOf(ev);
    if (seen.has(k)) return;           // the server replays recent history on every (re)connect
    seen.add(k); Live.events.push(ev);
    if (Live.events.length > 500) { const old = Live.events.shift(); seen.delete(keyOf(old)); }
    listeners.forEach((fn) => { try { fn(ev); } catch (e) { console.error(e); } });
  };
  ws.onclose = (e) => {
    Live.state = "disconnected"; stateCb("disconnected");
    if (!stopped && e.code !== 4401) setTimeout(() => startLive(), (retry = Math.min(retry * 2, 15000)));
  };
}
export function stopLive() { stopped = true; if (ws) ws.close(); Live.events.length = 0; seen.clear(); }
