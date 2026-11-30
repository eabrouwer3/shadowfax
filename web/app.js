// Shadowfax web UI: conversations, streaming chat, map, profile and notes.
const $ = (id) => document.getElementById(id);
const messagesEl = $("messages");
const statusEl = $("status");
const input = $("input");
const sendBtn = $("send");

let conversationId = null;
let busy = false;

// ---------------------------------------------------------------- helpers
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}
function renderMarkdown(text) {
  if (window.marked && window.DOMPurify) {
    return DOMPurify.sanitize(marked.parse(text, { breaks: true }));
  }
  return escapeHtml(text).replace(/\n/g, "<br>");
}
async function api(path, opts = {}) {
  const r = await fetch(path, {
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    ...opts,
  });
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch (e) {}
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return r.json();
}
function scrollDown() { messagesEl.scrollTop = messagesEl.scrollHeight; }

// ---------------------------------------------------------------- map
const map = L.map("map", { zoomControl: true }).setView([39.5, -98.35], 4);
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19, attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);
const resultsLayer = L.layerGroup().addTo(map);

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
    mk.bindPopup(`<b>${escapeHtml(m.title)}</b>${m.subtitle ? "<br>" + escapeHtml(m.subtitle) : ""}`);
    bounds.push([m.lat, m.lon]);
  });
  if (bounds.length) map.fitBounds(L.latLngBounds(bounds).pad(0.2), { maxZoom: 14 });
  else if (payload.center) map.setView([payload.center.lat, payload.center.lon], 11);
}

// ---------------------------------------------------------------- tabs
document.querySelectorAll(".tabs button").forEach((btn) => {
  btn.addEventListener("click", () => showTab(btn.dataset.tab));
});
function showTab(name) {
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-body").forEach((el) => el.classList.toggle("hidden", el.id !== "tab-" + name));
  if (name === "map") setTimeout(() => map.invalidateSize(), 0);
  if (name === "profile") loadProfile();
  if (name === "notes") loadNotes();
}

// ---------------------------------------------------------------- conversations
async function loadConversations() {
  const list = await api("/api/conversations");
  const nav = $("conversations");
  nav.innerHTML = "";
  list.forEach((c) => {
    const a = document.createElement("button");
    a.className = "conv" + (c.id === conversationId ? " active" : "");
    a.textContent = c.title;
    a.title = c.title;
    a.addEventListener("click", () => openConversation(c.id));
    nav.appendChild(a);
  });
}

function resetChat() {
  conversationId = null;
  messagesEl.innerHTML = "";
  messagesEl.appendChild(emptyState);
  $("chat-title").textContent = "New conversation";
  resultsLayer.clearLayers();
  loadConversations();
  input.focus();
}

async function openConversation(id) {
  const conv = await api("/api/conversations/" + id);
  conversationId = conv.id;
  $("chat-title").textContent = conv.title;
  messagesEl.innerHTML = "";
  conv.messages.forEach((m) => addMsg(m.role === "user" ? "user" : "bot", m.content));
  resultsLayer.clearLayers();
  document.body.classList.remove("sidebar-open");
  loadConversations();
  scrollDown();
}

// ---------------------------------------------------------------- chat
const emptyState = $("empty");
emptyState.querySelectorAll(".suggestions button").forEach((b) =>
  b.addEventListener("click", () => send(b.textContent))
);

function addMsg(role, text) {
  if (emptyState.parentNode) emptyState.remove();
  const el = document.createElement("div");
  el.className = "msg " + role;
  if (role === "bot") el.innerHTML = renderMarkdown(text);
  else el.textContent = text;
  messagesEl.appendChild(el);
  scrollDown();
  return el;
}

const TOOL_LABELS = {
  profile_update: "updating your profile",
  profile_get: "checking your profile",
  profile_history: "checking profile history",
  note_add: "saving a note",
  note_search: "searching notes",
  web_search: "searching the web",
  parcel_search: "searching parcels",
  parcel_lookup: "looking up a parcel",
  zoning_lookup: "checking zoning",
  livestock_allowed: "checking animal rules",
  flood_risk: "checking flood risk",
  soil_report: "checking soils",
  terrain: "checking terrain",
  demographics: "checking demographics",
  geocode: "finding the location",
};
const pendingTools = {}; // name -> [elements] awaiting a result
function addTool(name) {
  const el = document.createElement("div");
  el.className = "tool";
  el.textContent = "⚙ " + (TOOL_LABELS[name] || "using " + name) + "…";
  messagesEl.appendChild(el);
  (pendingTools[name] = pendingTools[name] || []).push(el);
  scrollDown();
}
function toolDone(name, ok) {
  const el = (pendingTools[name] || []).shift();
  if (!el) return;
  const label = TOOL_LABELS[name] || name;
  el.textContent = (ok ? "✓ " : "⚠ ") + label + (ok ? "" : " (failed)");
  el.classList.add(ok ? "ok" : "failed");
}

async function send(text) {
  if (busy) return;
  busy = true;
  sendBtn.disabled = true;
  addMsg("user", text);
  statusEl.textContent = "thinking…";

  let botEl = null;
  let botText = "";
  let profileUpdated = false;

  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, conversation_id: conversationId }),
    });
    if (resp.status === 401) { location.href = "/login"; return; }
    if (!resp.ok) throw new Error((await resp.json()).detail || resp.statusText);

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
        if (evt.type === "conversation") {
          conversationId = evt.id;
          $("chat-title").textContent = evt.title;
          loadConversations();
        } else if (evt.type === "text") {
          if (!botEl) botEl = addMsg("bot", "");
          botText += evt.text;
          botEl.innerHTML = renderMarkdown(botText);
          scrollDown();
        } else if (evt.type === "tool") {
          addTool(evt.name);
          botEl = null; botText = ""; // text after tools starts a new bubble
        } else if (evt.type === "tool_done") {
          toolDone(evt.name, evt.ok);
        } else if (evt.type === "results") {
          plotResults(evt);
        } else if (evt.type === "profile_updated") {
          profileUpdated = true;
        } else if (evt.type === "usage") {
          const cached = evt.cache_read_input_tokens ? `, ${evt.cache_read_input_tokens} cached` : "";
          statusEl.textContent = `tokens: ${evt.input_tokens} in / ${evt.output_tokens} out${cached}`;
        } else if (evt.type === "error") {
          addMsg("bot", "⚠ " + evt.message);
        }
      }
    }
  } catch (e) {
    addMsg("bot", "⚠ " + e.message);
  } finally {
    busy = false;
    sendBtn.disabled = false;
    if (profileUpdated && !$("tab-profile").classList.contains("hidden")) loadProfile();
    input.focus();
  }
}

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  send(text);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("composer").requestSubmit(); }
});
$("new-chat").addEventListener("click", resetChat);
$("toggle-sidebar").addEventListener("click", () => document.body.classList.toggle("sidebar-open"));
$("logout").addEventListener("click", async () => {
  await fetch("/api/auth/logout", { method: "POST" });
  location.href = "/login";
});

// ---------------------------------------------------------------- profile
const LABELS = {
  household: "Household", people: "People", finances: "Finances", goals: "Goals",
  criteria: "What you're looking for", locations: "Places", journey: "Where you are",
  open_questions: "Still to figure out",
};
function humanKey(k) { return k.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()); }
function renderValue(v) {
  if (Array.isArray(v)) {
    if (v.every((x) => typeof x !== "object")) return escapeHtml(v.join(", "));
    return "<ul>" + v.map((x) => "<li>" + renderValue(x) + "</li>").join("") + "</ul>";
  }
  if (v && typeof v === "object") {
    return "<dl>" + Object.entries(v).map(([k, x]) =>
      `<dt>${escapeHtml(humanKey(k))}</dt><dd>${renderValue(x)}</dd>`).join("") + "</dl>";
  }
  if (typeof v === "number" && Math.abs(v) >= 1000) return escapeHtml(v.toLocaleString());
  return escapeHtml(v);
}
let profileData = null;
async function loadProfile() {
  const res = await api("/api/profile");
  profileData = res.profile;
  const view = $("profile-view");
  const entries = Object.entries(res.compact);
  view.innerHTML = entries.length
    ? entries.map(([k, v]) => `<section class="card"><h3>${escapeHtml(LABELS[k] || humanKey(k))}</h3>${renderValue(v)}</section>`).join("")
    : '<p class="muted">Nothing yet. Tell Shadowfax about your search and it will fill this in.</p>';
  const hist = await api("/api/profile/history");
  $("profile-history").innerHTML = hist.slice(0, 20).map((h) =>
    `<li><span class="muted">${new Date(h.created_at).toLocaleString()}</span> ` +
    `<code>${escapeHtml(h.op)} ${escapeHtml(h.path)}</code>` +
    (h.reason ? ` · ${escapeHtml(h.reason)}` : "") +
    (h.source === "user" ? " · <em>you</em>" : "") + "</li>").join("") || '<li class="muted">No changes yet.</li>';
}
$("edit-profile").addEventListener("click", () => {
  $("profile-json").value = JSON.stringify(profileData, null, 2);
  $("profile-view").classList.add("hidden");
  $("profile-edit").classList.remove("hidden");
  $("profile-error").textContent = "";
});
$("cancel-profile").addEventListener("click", () => {
  $("profile-edit").classList.add("hidden");
  $("profile-view").classList.remove("hidden");
});
$("save-profile").addEventListener("click", async () => {
  let parsed;
  try { parsed = JSON.parse($("profile-json").value); }
  catch (e) { $("profile-error").textContent = "Invalid JSON: " + e.message; return; }
  try {
    await api("/api/profile", { method: "PUT", body: JSON.stringify({ profile: parsed }) });
    $("profile-edit").classList.add("hidden");
    $("profile-view").classList.remove("hidden");
    loadProfile();
  } catch (e) { $("profile-error").textContent = e.message; }
});

// ---------------------------------------------------------------- notes
async function loadNotes() {
  const notes = await api("/api/notes");
  const ul = $("notes");
  ul.innerHTML = notes.length ? "" : '<li class="muted">No notes yet.</li>';
  notes.forEach((n) => {
    const li = document.createElement("li");
    li.innerHTML = `<div>${escapeHtml(n.content)}</div><div class="muted small">` +
      `${new Date(n.created_at).toLocaleDateString()} ${n.tags.map((t) => "#" + escapeHtml(t)).join(" ")}</div>`;
    const del = document.createElement("button");
    del.className = "link small";
    del.textContent = "Delete";
    del.addEventListener("click", async () => { await api("/api/notes/" + n.id, { method: "DELETE" }); loadNotes(); });
    li.appendChild(del);
    ul.appendChild(li);
  });
}

// ---------------------------------------------------------------- boot
(async () => {
  const me = await api("/api/me");
  $("me-email").textContent = me.email;
  await loadConversations();
  input.focus();
})();
