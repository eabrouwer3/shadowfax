// Shadowfax chat UI: streams the agent over SSE and plots results on a Leaflet map.
const messagesEl = document.getElementById("messages");
const statusEl = document.getElementById("status");
const form = document.getElementById("composer");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");

const history = []; // {role, content} kept for conversation context

// --- Map ---
const map = L.map("map", { zoomControl: true }).setView([39.5, -98.35], 4); // US
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);
let resultsLayer = L.layerGroup().addTo(map);

function clearMap() {
  resultsLayer.clearLayers();
}

function plotResults(payload) {
  const bounds = [];
  (payload.geometries || []).forEach((g) => {
    try {
      const layer = L.geoJSON(g, { style: { color: "#6fb89a", weight: 1.5, fillOpacity: 0.08 } });
      layer.addTo(resultsLayer);
      const b = layer.getBounds();
      if (b.isValid()) bounds.push(b.getNorthEast(), b.getSouthWest());
    } catch (e) { /* ignore bad geometry */ }
  });
  (payload.markers || []).forEach((m) => {
    if (m.lat == null || m.lon == null) return;
    const mk = L.marker([m.lat, m.lon]).addTo(resultsLayer);
    const html = `<b>${escapeHtml(m.title || "")}</b>${m.subtitle ? "<br>" + escapeHtml(m.subtitle) : ""}`;
    mk.bindPopup(html);
    bounds.push([m.lat, m.lon]);
  });
  if (bounds.length) map.fitBounds(L.latLngBounds(bounds).pad(0.2), { maxZoom: 14 });
  else if (payload.center) map.setView([payload.center.lat, payload.center.lon], 11);
}

// --- Chat rendering ---
function addMsg(role, text) {
  const el = document.createElement("div");
  el.className = "msg " + role;
  el.textContent = text;
  messagesEl.appendChild(el);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return el;
}
function addTool(name) {
  const el = document.createElement("div");
  el.className = "tool";
  el.textContent = "⚙ using " + name + "…";
  messagesEl.appendChild(el);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

async function send(text) {
  history.push({ role: "user", content: text });
  addMsg("user", text);
  clearMap();
  sendBtn.disabled = true;
  statusEl.textContent = "thinking…";

  let botEl = null;
  let botText = "";

  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ messages: history }),
    });
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        const evt = JSON.parse(line.slice(5).trim());
        if (evt.type === "text") {
          if (!botEl) botEl = addMsg("bot", "");
          botText += evt.text;
          botEl.textContent = botText;
          messagesEl.scrollTop = messagesEl.scrollHeight;
        } else if (evt.type === "tool") {
          addTool(evt.name);
        } else if (evt.type === "results") {
          plotResults(evt);
        } else if (evt.type === "usage") {
          const cached = evt.cache_read_input_tokens ? `, ${evt.cache_read_input_tokens} cached` : "";
          statusEl.textContent = `tokens: ${evt.input_tokens} in / ${evt.output_tokens} out${cached}`;
        } else if (evt.type === "error") {
          addMsg("bot", "⚠ " + evt.message);
        }
      }
    }
  } catch (e) {
    addMsg("bot", "⚠ connection error: " + e.message);
  } finally {
    if (botText) history.push({ role: "assistant", content: botText });
    sendBtn.disabled = false;
    input.focus();
  }
}

form.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  send(text);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    form.requestSubmit();
  }
});
