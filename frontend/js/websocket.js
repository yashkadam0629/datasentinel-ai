// Live event stream from /ws/events (real backend workflow events only).
function connectEvents(onEvent, onState) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  let ws, retry = 1000;
  const open = () => {
    ws = new WebSocket(`${proto}://${location.host}/ws/events`);
    ws.onopen = () => { retry = 1000; onState && onState("connected"); };
    ws.onmessage = (m) => onEvent(JSON.parse(m.data));
    ws.onclose = () => { onState && onState("disconnected"); setTimeout(open, retry = Math.min(retry * 2, 15000)); };
  };
  open();
}
