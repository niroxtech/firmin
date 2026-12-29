/* Firmin — interface locale. Vanilla JS, aucune dépendance, aucun appel externe. */
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const TOKEN = window.FIRMIN_TOKEN;
const state = { conv: null, project: null, streaming: null, projects: [], selMission: null, selProject: null, selConv: null };

const STATE_LABELS = { starting: "Démarrage…", idle: "En veille", listening: "À l'écoute", transcribing: "Transcription", thinking: "Réflexion",
  speaking: "Réponse vocale", working: "Au travail", error: "Erreur", stopped: "Arrêt d'urgence" };
const STATUS_LABELS = { pending: "en attente", planning: "planification", running: "en cours", waiting_approval: "attend votre accord",
  paused: "en pause", done: "terminée", failed: "échec", cancelled: "annulée", todo: "à faire", doing: "en cours",
  skipped: "ignorée", temporary: "temporaire", important: "important", confirmed: "confirmé", hypothesis: "hypothèse", obsolete: "obsolète",
  active: "actif", archived: "archivé", achieved: "atteint", abandoned: "abandonné" };
const KIND_LABELS = { profile: "profil", preference: "préférence", fact: "fait", decision: "décision", goal: "objectif",
  hypothesis: "hypothèse", note: "note" };
// Traduction des libellés des listes déroulantes (les valeurs restent celles de l'API)
document.addEventListener("DOMContentLoaded", () => $$("option").forEach(o => { if (!o.hasAttribute("value") && KIND_LABELS[o.textContent]) { o.value = o.textContent; o.textContent = KIND_LABELS[o.value]; } else if (!o.hasAttribute("value") && STATUS_LABELS[o.textContent]) { o.value = o.textContent; o.textContent = STATUS_LABELS[o.value]; } }));

// ------------------------------------------------------------------ utilitaires
async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: { "X-Firmin-Token": TOKEN } };
  if (opts.body !== undefined) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(opts.body); }
  const r = await fetch(path, o);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `Erreur ${r.status}`);
  return data;
}
const post = (p, b = {}) => api(p, { method: "POST", body: b });
const patch = (p, b) => api(p, { method: "PATCH", body: b });
const del = (p) => api(p, { method: "DELETE" });
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function toast(msg, err = false) {
  const t = document.createElement("div"); t.className = "toast" + (err ? " err" : ""); t.textContent = msg;
  $("#toasts").append(t); setTimeout(() => t.remove(), err ? 7000 : 3500);
}
function badge(status) {
  const cls = { done: "ok", confirmed: "ok", achieved: "ok", active: "ok", failed: "err", cancelled: "err", obsolete: "err",
    waiting_approval: "warn", paused: "warn", hypothesis: "warn", temporary: "warn", running: "ok", doing: "ok" }[status] || "";
  return `<span class="badge ${cls}"><span class="dot"></span>${esc(STATUS_LABELS[status] || status)}</span>`;
}
function fmtDate(s) { if (!s) return ""; const d = new Date(s.replace(" ", "T") + (s.includes("Z") || s.includes("+") ? "" : "Z")); return d.toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }); }

// Markdown minimal et sûr (le HTML est échappé avant transformation)
function md(src) {
  let s = esc(src || "");
  const blocks = [];
  s = s.replace(/```(\w*)\n?([\s\S]*?)```/g, (_, l, c) => { blocks.push(`<pre><code>${c}</code></pre>`); return `\u0000${blocks.length - 1}\u0000`; });
  s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  const lines = s.split("\n"); let out = [], list = null, table = [];
  const flushList = () => { if (list) { out.push(`<${list.t}>${list.items.map(i => `<li>${i}</li>`).join("")}</${list.t}>`); list = null; } };
  const flushTable = () => { if (table.length) { const rows = table.filter(r => !/^\|[\s:|-]+\|$/.test(r)).map(r => `<tr>${r.slice(1, -1).split("|").map(c => `<td>${c.trim()}</td>`).join("")}</tr>`); out.push(`<table>${rows.join("")}</table>`); table = []; } };
  for (const line of lines) {
    let m;
    if (/^\|.*\|$/.test(line.trim())) { flushList(); table.push(line.trim()); continue; } else flushTable();
    if ((m = line.match(/^\s*[-*•]\s+(.*)/))) { if (!list || list.t !== "ul") { flushList(); list = { t: "ul", items: [] }; } list.items.push(m[1]); continue; }
    if ((m = line.match(/^\s*\d+[.)]\s+(.*)/))) { if (!list || list.t !== "ol") { flushList(); list = { t: "ol", items: [] }; } list.items.push(m[1]); continue; }
    flushList();
    if ((m = line.match(/^(#{1,6})\s+(.*)/))) { out.push(`<h3>${m[2]}</h3>`); continue; }
    if (line.trim().startsWith("&gt;")) { out.push(`<p class="muted">${line.replace(/^\s*&gt;\s?/, "")}</p>`); continue; }
    if (line.trim()) out.push(`<p>${line}</p>`);
  }
  flushList(); flushTable();
  return out.join("").replace(/\u0000(\d+)\u0000/g, (_, i) => blocks[+i]);
}

// ------------------------------------------------------------------ navigation
const loaders = {};
$$("nav button").forEach(b => b.addEventListener("click", () => showView(b.dataset.view)));
function showView(v) {
  if (!document.getElementById("view-" + v)) v = "home";
  if (location.hash !== "#" + v) history.replaceState(null, "", "#" + v);
  $$("nav button").forEach(b => b.classList.toggle("active", b.dataset.view === v));
  $$(".view").forEach(s => s.classList.toggle("active", s.id === "view-" + v));
  loaders[v]?.();
}

// ------------------------------------------------------------------ état & websocket
function setState(s, detail = "") {
  const core = $("#core"); core.className = "core " + s + (state.muted ? " muted" : "");
  if (s === "idle" && !detail) detail = state.muted ? "Micro coupé : Firmin n'écoute plus" : "Dites « Firmin »";
  $("#state-text").textContent = STATE_LABELS[s] || s; $("#state-detail").textContent = detail || "";
}
let level = 0;
function connectWS() {
  const ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(TOKEN)}`);
  ws.onmessage = (e) => handleEvent(JSON.parse(e.data));
  ws.onclose = () => {
    setState("error", "Connexion perdue — reconnexion…");
    // Si Firmin a redémarré, l'ancienne clé de session n'est plus valable : on recharge la page dès qu'il répond.
    fetch("/", { cache: "no-store" }).then(r => r.text()).then(html => {
      if (!html.includes(TOKEN)) location.reload(); else setTimeout(connectWS, 2000);
    }).catch(() => setTimeout(connectWS, 2000));
  };
  ws.onopen = () => refreshStatus();
}
function handleEvent(ev) {
  switch (ev.type) {
    case "hello": setState(ev.state, ev.detail); setEmergency(ev.emergency); break;
    case "state": setState(ev.state, ev.detail); if (ev.state === "stopped") setEmergency(true); break;
    case "token": if (state.streaming && (!state.conv || ev.conversation_id === state.conv)) appendStream(ev.text); break;
    case "audio_level": level = ev.level; break;
    case "message":
      if (ev.role === "user" && ev.conversation_id !== state.conv && !state.streaming) { /* tour vocal */
        state.conv = ev.conversation_id; loadConversation(state.conv);
      } else if (ev.role === "user" && !state.streaming && ev.conversation_id === state.conv) {
        addMessage("user", ev.content); startStream();
      } else if (ev.role === "assistant" && ev.conversation_id === state.conv && state.streaming && state.voiceTurn) {
        finishStream(ev.content, ev.meta); state.voiceTurn = false;
      }
      break;
    case "transcript": $("#state-detail").textContent = "« " + ev.text + " »"; break;
    case "approval": renderApprovals(); if (ev.action === "executed" && ev.result) toast(ev.result.ok ? "Action exécutée." : "Échec : " + ev.result.error, !ev.result.ok); break;
    case "mission": if ($("#view-missions").classList.contains("active")) { loadMissions(); if (state.selMission) openMission(state.selMission); }
      if (ev.action === "finished") toast(`Mission « ${ev.mission?.title} » terminée.`);
      if (ev.action === "waiting_approval") { toast("Une mission attend votre autorisation."); renderApprovals(); }
      break;
    case "memory": if (ev.action === "extracted") toast(`${ev.items.length} information(s) mémorisée(s).`); break;
    case "model_pull": onModelPull(ev); break;
    case "voice": if (ev.action === "error") toast(ev.error, true); else if (ev.action === "mute" || ev.action === "unmute") applyMuted(ev.action === "mute"); break;
  }
}
async function refreshStatus() {
  try {
    const s = await api("/api/status"); setEmergency(s.emergency.engaged); setState(s.state, s.detail); renderApprovals(s.pending_approvals);
    if (s.voice) applyMuted(s.voice.muted); else $("#btn-mute").disabled = true;
  } catch (e) { }
}

// Visualisation audio (onde circulaire)
(function animate() {
  const c = $("#wave"), g = c.getContext("2d"); let t = 0, smooth = 0;
  function frame() {
    t += 0.03; smooth += (Math.min(level * 12, 1) - smooth) * 0.2;
    const st = $("#core").className;
    const amp = st.includes("listening") ? 6 + smooth * 40 : st.includes("speaking") ? 10 + Math.abs(Math.sin(t * 3)) * 22 : st.includes("thinking") || st.includes("working") ? 4 : 1.5;
    g.clearRect(0, 0, c.width, c.height); g.strokeStyle = "rgba(255,255,255,.55)"; g.lineWidth = 1.2; g.beginPath();
    for (let i = 0; i <= 180; i++) {
      const a = (i / 180) * Math.PI * 2, r = 150 + Math.sin(a * 6 + t * 2) * amp * 0.5 + Math.sin(a * 11 - t * 3) * amp * 0.3;
      const x = 180 + Math.cos(a) * r, y = 180 + Math.sin(a) * r; i ? g.lineTo(x, y) : g.moveTo(x, y);
    }
    g.closePath(); g.stroke(); requestAnimationFrame(frame);
  }
  frame();
})();

// ------------------------------------------------------------------ chat
function addMessage(role, content, meta) {
  const el = document.createElement("div"); el.className = "msg " + role;
  el.innerHTML = role === "assistant" ? md(content) : esc(content).replace(/\n/g, "<br>");
  if (meta) el.append(renderMeta(meta));
  $("#messages").append(el); $("#messages").scrollTop = 1e9; return el;
}
function renderMeta(meta) {
  const wrap = document.createElement("div");
  const tools = (meta.tool_calls || []).map(t => `<span class="badge ${t.status === "ok" ? "ok" : t.status === "needs_approval" ? "warn" : "err"}">⚙ ${esc(t.name)}</span>`).join("");
  const srcs = (meta.sources || []).slice(0, 8).map(s => `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title || s.url)}</a>`).join(" · ");
  wrap.innerHTML = (tools ? `<div class="meta">${tools}${meta.model ? `<span class="badge">${esc(meta.model)}</span>` : ""}</div>` : "") + (srcs ? `<div class="sources">Sources : ${srcs}</div>` : "");
  return wrap;
}
function startStream() { state.streaming = addMessage("assistant", ""); state.streaming.classList.add("typing"); state.streamText = ""; }
function appendStream(t) { state.streamText += t; state.streaming.innerHTML = md(state.streamText); state.streaming.classList.add("typing"); $("#messages").scrollTop = 1e9; }
function finishStream(text, meta) {
  if (!state.streaming) return addMessage("assistant", text, meta);
  state.streaming.classList.remove("typing"); state.streaming.innerHTML = md(text); state.streaming.append(renderMeta(meta || {}));
  state.streaming = null;
}
async function sendMessage(text) {
  addMessage("user", text); startStream();
  try {
    const r = await post("/api/chat", { message: text, conversation_id: state.conv, project_id: state.project, speak: $("#speak-replies").checked });
    const isNew = state.conv !== r.conversation_id; state.conv = r.conversation_id;
    finishStream(r.reply, { tool_calls: r.tool_calls, sources: r.sources, model: r.model });
    if (isNew) $("#conv-title").textContent = text.slice(0, 60);
    renderApprovals();
  } catch (e) { finishStream("⚠️ " + e.message); }
}
$("#chat-form").addEventListener("submit", (e) => { e.preventDefault(); const t = $("#chat-input").value.trim(); if (!t || state.streaming) return; $("#chat-input").value = ""; autoGrow(); sendMessage(t); });
$("#chat-input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#chat-form").requestSubmit(); } });
const autoGrow = () => { const t = $("#chat-input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 200) + "px"; };
$("#chat-input").addEventListener("input", autoGrow);
$("#btn-new-conv").onclick = () => { state.conv = null; $("#messages").innerHTML = ""; $("#conv-title").textContent = "Nouvelle conversation"; };
$("#btn-listen").onclick = () => { state.voiceTurn = true; post("/api/voice/listen").catch(e => toast(e.message, true)); };
$("#btn-stop-speech").onclick = () => post("/api/chat/interrupt").catch(() => { });

// Tchat masquable (choix mémorisé dans le navigateur)
function applyChatHidden(hidden) {
  document.querySelector(".home").classList.toggle("chat-hidden", hidden);
  $("#btn-toggle-chat").textContent = hidden ? "💬 Afficher le tchat" : "💬 Masquer le tchat";
  localStorage.setItem("firmin.chatHidden", hidden ? "1" : "0");
}
$("#btn-toggle-chat").onclick = () => applyChatHidden(!document.querySelector(".home").classList.contains("chat-hidden"));
applyChatHidden(localStorage.getItem("firmin.chatHidden") === "1");

// Micro coupé / actif
state.muted = false;
function applyMuted(m) {
  state.muted = !!m;
  const b = $("#btn-mute"); b.classList.toggle("muted", state.muted);
  b.textContent = state.muted ? "🔇 Micro coupé" : "🎤 Micro actif";
  $("#core").classList.toggle("muted", state.muted);
  if (state.muted) $("#state-detail").textContent = "Micro coupé : Firmin n'écoute plus";
}
$("#btn-mute").onclick = () => post(`/api/voice/${state.muted ? "unmute" : "mute"}`)
  .then(r => applyMuted(r.muted)).catch(e => toast(e.message, true));
async function loadConversation(id) {
  const c = await api(`/api/conversations/${id}`); state.conv = id; $("#conv-title").textContent = c.title; $("#messages").innerHTML = "";
  c.messages.forEach(m => m.role !== "tool" && addMessage(m.role, m.content, m.role === "assistant" ? m.meta : null));
  if (c.messages.length && c.messages[c.messages.length - 1].role === "user") { state.voiceTurn = true; startStream(); }
}

// ------------------------------------------------------------------ approbations
async function renderApprovals(list) {
  try { list = list || await api("/api/approvals"); } catch { return; }
  $("#approvals").innerHTML = list.map(a => `<div class="approval ${a.level >= 3 ? "l3" : ""}">
      <div class="txt"><strong>${a.level >= 3 ? "Autorisation explicite requise" : "Confirmation requise"}</strong> — ${esc(a.summary)}
      <small>Action n°${a.id} · niveau ${a.level}${a.mission_id ? " · mission #" + a.mission_id : ""} · ${esc(a.tool)}</small></div>
      <button class="primary small" data-ok="${a.id}" data-level="${a.level}">Autoriser</button><button class="danger" data-no="${a.id}">Refuser</button></div>`).join("");
  $$("[data-ok]", $("#approvals")).forEach(b => b.onclick = async () => {
    if (+b.dataset.level >= 3 && !confirm(`Action sensible n°${b.dataset.ok}. Confirmez-vous explicitement cette autorisation ?`)) return;
    try { await post(`/api/approvals/${b.dataset.ok}`, { approve: true }); renderApprovals(); } catch (e) { toast(e.message, true); }
  });
  $$("[data-no]", $("#approvals")).forEach(b => b.onclick = async () => { await post(`/api/approvals/${b.dataset.no}`, { approve: false }); renderApprovals(); });
}

// ------------------------------------------------------------------ arrêt d'urgence
function setEmergency(on) { const b = $("#emergency"); b.classList.toggle("engaged", !!on); b.textContent = on ? "LEVER L'ARRÊT D'URGENCE" : "ARRÊT D'URGENCE"; b.dataset.on = on ? "1" : ""; }
$("#emergency").onclick = async () => {
  if ($("#emergency").dataset.on) { await post("/api/emergency/release"); setEmergency(false); toast("Arrêt d'urgence levé. Les missions restent en pause jusqu'à reprise manuelle."); }
  else { await post("/api/emergency/stop", {}); setEmergency(true); toast("Arrêt d'urgence enclenché."); }
};

// ------------------------------------------------------------------ projets
async function loadProjects() {
  state.projects = await api("/api/projects");
  const opts = `<option value="">— Général —</option>` + state.projects.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
  $("#active-project").innerHTML = opts; $("#active-project").value = state.project || "";
  $("#mission-project").innerHTML = `<option value="">Sans projet</option>` + state.projects.map(p => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
  $("#mission-project").value = state.project || "";
}
$("#active-project").onchange = async (e) => { state.project = e.target.value ? +e.target.value : null; await post("/api/projects/active", { project_id: state.project }); state.conv = null; $("#messages").innerHTML = ""; toast(state.project ? "Projet actif : " + e.target.selectedOptions[0].text : "Contexte général"); };
loaders.projects = async () => {
  await loadProjects();
  $("#project-list").innerHTML = state.projects.map(p => `<div class="item ${p.id === state.selProject ? "sel" : ""}" data-id="${p.id}"><div class="t">${esc(p.name)}</div><div class="s">${badge(p.status)} ${esc(p.description || "")}</div></div>`).join("") || `<div class="empty">Aucun projet</div>`;
  $$("#project-list .item").forEach(i => i.onclick = () => openProject(+i.dataset.id));
  if (!state.selProject && state.projects.length) state.selProject = state.projects[0].id;
  if (state.selProject) openProject(state.selProject);
  else $("#project-view").innerHTML = `<div class="empty">Créez votre premier projet : sa mémoire, ses tâches et son dossier resteront séparés des autres.</div>`;
};
async function openProject(id) {
  state.selProject = id; $$("#project-list .item").forEach(i => i.classList.toggle("sel", +i.dataset.id === id));
  const d = await api(`/api/projects/${id}`); const p = d.project;
  $("#project-view").innerHTML = `<div class="view-head"><h1>${esc(p.name)}</h1><div class="inline">
      <select id="pstatus">${["active", "paused", "archived"].map(s => `<option ${s === p.status ? "selected" : ""} value="${s}">${STATUS_LABELS[s] || s}</option>`).join("")}</select>
      <button class="danger" id="pdel">Supprimer</button></div></div>
    <p class="muted">${esc(p.description || "")}</p><p class="muted">Dossier : <code>${esc(p.folder || "")}</code></p>
    <h2>Tâches</h2><form id="task-form" class="inline"><input name="title" placeholder="Nouvelle tâche" required style="flex:1"><select name="priority"><option value="1">Haute</option><option value="2" selected>Normale</option><option value="3">Basse</option></select><input name="due_at" type="date"><button class="primary">Ajouter</button></form>
    <div class="steps">${d.tasks.map(t => `<div class="step"><div class="h"><span>${t.priority === 1 ? "▲ " : ""}${esc(t.title)} ${t.due_at ? `<span class="muted">· ${esc(t.due_at)}</span>` : ""}</span><span class="inline">${badge(t.status)}
      <button class="ghost small" data-task="${t.id}" data-st="${t.status === "todo" ? "doing" : "done"}">${t.status === "todo" ? "Commencer" : "Terminer"}</button></span></div></div>`).join("") || `<div class="muted">Aucune tâche ouverte.</div>`}</div>
    <h2>Objectifs</h2><form id="goal-form" class="inline"><input name="title" placeholder="Nouvel objectif" required style="flex:1"><input name="target_date" type="date"><button class="primary">Ajouter</button></form>
    <div class="steps">${d.goals.map(g => `<div class="step"><div class="h"><span>${esc(g.title)}</span><span class="inline">${g.progress} % <input type="range" min="0" max="100" value="${g.progress}" data-goal="${g.id}"></span></div><div class="progress"><div style="width:${g.progress}%"></div></div></div>`).join("") || `<div class="muted">Aucun objectif actif.</div>`}</div>
    <h2>Décisions</h2><div class="steps">${d.decisions.map(m => `<div class="step">${esc(m.content)} <span class="muted">· ${fmtDate(m.created_at)}</span></div>`).join("") || `<div class="muted">Aucune décision enregistrée.</div>`}</div>
    <h2>Mémoire du projet</h2><div class="steps">${d.memories.filter(m => m.kind !== "decision").map(m => `<div class="step">${badge(m.status)} <span class="badge">${esc(m.kind)}</span> ${esc(m.content)}</div>`).join("") || `<div class="muted">Vide.</div>`}</div>`;
  $("#pstatus").onchange = async (e) => { await patch(`/api/projects/${id}`, { status: e.target.value }); loaders.projects(); };
  $("#pdel").onclick = async () => { if (confirm(`Supprimer définitivement le projet « ${p.name} » et sa mémoire ?`)) { await del(`/api/projects/${id}`); state.selProject = null; $("#project-view").innerHTML = ""; loaders.projects(); } };
  $("#task-form").onsubmit = async (e) => { e.preventDefault(); const f = new FormData(e.target); await post("/api/tasks", { title: f.get("title"), priority: +f.get("priority"), due_at: f.get("due_at") || null, project_id: id }); openProject(id); };
  $("#goal-form").onsubmit = async (e) => { e.preventDefault(); const f = new FormData(e.target); await post("/api/goals", { title: f.get("title"), target_date: f.get("target_date") || null, project_id: id }); openProject(id); };
  $$("[data-task]").forEach(b => b.onclick = async () => { await patch(`/api/tasks/${b.dataset.task}`, { status: b.dataset.st }); openProject(id); });
  $$("[data-goal]").forEach(r => r.onchange = async () => { await patch(`/api/goals/${r.dataset.goal}`, { progress: +r.value }); openProject(id); });
}
$("#project-form").onsubmit = async (e) => { e.preventDefault(); const f = new FormData(e.target); try { const p = await post("/api/projects", { name: f.get("name"), description: f.get("description") }); e.target.reset(); state.selProject = p.id; loaders.projects(); } catch (err) { toast(err.message, true); } };

// ------------------------------------------------------------------ historique
loaders.history = async () => {
  const q = $("#history-search").value.trim();
  if (q) {
    const res = await api(`/api/search/messages?q=${encodeURIComponent(q)}`);
    $("#conv-list").innerHTML = res.map(m => `<div class="item" data-id="${m.conversation_id}"><div class="t">${esc(m.conversation_title)}</div><div class="s">${esc(m.content.slice(0, 90))}</div></div>`).join("") || `<div class="empty">Aucun résultat</div>`;
  } else {
    const convs = await api("/api/conversations?limit=200");
    $("#conv-list").innerHTML = convs.map(c => `<div class="item ${c.id === state.selConv ? "sel" : ""}" data-id="${c.id}"><div class="t">${esc(c.title)}</div><div class="s">${fmtDate(c.updated_at)} · ${c.message_count} messages</div></div>`).join("") || `<div class="empty">Aucune conversation</div>`;
  }
  $$("#conv-list .item").forEach(i => i.onclick = () => openConv(+i.dataset.id));
};
let hsTimer; $("#history-search").oninput = () => { clearTimeout(hsTimer); hsTimer = setTimeout(loaders.history, 300); };
async function openConv(id) {
  state.selConv = id; const c = await api(`/api/conversations/${id}`);
  $("#conv-view").innerHTML = `<div class="view-head"><h1 style="font-size:20px">${esc(c.title)}</h1><div class="inline"><button class="ghost small" id="cv-open">Reprendre</button><button class="danger" id="cv-del">Supprimer</button></div></div>` +
    c.messages.filter(m => m.role !== "tool").map(m => `<div class="msg ${m.role}" style="max-width:100%;margin-bottom:10px">${m.role === "assistant" ? md(m.content) : esc(m.content)}</div>`).join("");
  $("#cv-open").onclick = async () => { showView("home"); await loadConversation(id); };
  $("#cv-del").onclick = async () => { if (confirm("Supprimer cette conversation ?")) { await del(`/api/conversations/${id}`); $("#conv-view").innerHTML = ""; loaders.history(); } };
}

// ------------------------------------------------------------------ missions
async function loadMissions() {
  const list = await api("/api/missions");
  $("#mission-list").innerHTML = list.map(m => { const p = m.progress; const pct = p.total ? Math.round(100 * p.done / p.total) : 0;
    return `<div class="item ${m.id === state.selMission ? "sel" : ""}" data-id="${m.id}"><div class="t">${esc(m.title)}</div><div class="s">${badge(m.status)} ${p.done}/${p.total} étapes</div><div class="progress"><div style="width:${pct}%"></div></div></div>`; }).join("") || `<div class="empty">Aucune mission</div>`;
  $$("#mission-list .item").forEach(i => i.onclick = () => openMission(+i.dataset.id));
  if (!state.selMission && list.length) state.selMission = list[0].id;
  if (!list.length) $("#mission-view").innerHTML = `<div class="empty">Décrivez une mission ci-dessus : Firmin la planifie, l'exécute pas à pas et vous demande l'autorisation pour toute action sensible.</div>`;
}
loaders.missions = async () => { await loadProjects(); await loadMissions(); if (state.selMission) openMission(state.selMission); };
async function openMission(id) {
  state.selMission = id; $$("#mission-list .item").forEach(i => i.classList.toggle("sel", +i.dataset.id === id));
  const m = await api(`/api/missions/${id}`);
  const actions = [];
  if (["pending", "running", "waiting_approval", "planning"].includes(m.status)) actions.push(`<button class="ghost small" data-act="pause">Pause</button>`);
  if (["paused", "failed"].includes(m.status)) actions.push(`<button class="ghost small" data-act="resume">Reprendre</button>`);
  if (!["done", "cancelled"].includes(m.status)) actions.push(`<button class="danger" data-act="cancel">Annuler</button>`);
  $("#mission-view").innerHTML = `<div class="view-head"><h1 style="font-size:20px">${esc(m.title)}</h1><div class="inline">${badge(m.status)}${actions.join("")}</div></div>
    <p class="muted">${esc(m.objective)}</p>${m.error ? `<p class="badge err">${esc(m.error)}</p>` : ""}
    <h2>Étapes</h2><div class="steps">${(m.steps || []).map(s => `<div class="step"><div class="h"><span>${s.idx}. ${esc(s.description)}</span>${badge(s.status)}</div>${s.output ? `<pre>${esc(s.output)}</pre>` : ""}${s.error && s.status !== "done" ? `<pre style="color:var(--err)">${esc(s.error)}</pre>` : ""}</div>`).join("") || `<div class="muted">Planification en attente…</div>`}</div>
    ${m.result ? `<h2>Compte rendu</h2><div class="msg assistant" style="max-width:100%">${md(m.result)}</div>` : ""}`;
  $$("[data-act]", $("#mission-view")).forEach(b => b.onclick = async () => { await post(`/api/missions/${id}/${b.dataset.act}`); loaders.missions(); });
}
$("#mission-form").onsubmit = async (e) => { e.preventDefault(); const f = new FormData(e.target); try { const m = await post("/api/missions", { objective: f.get("objective"), project_id: f.get("project_id") ? +f.get("project_id") : null }); e.target.reset(); state.selMission = m.id; toast("Mission lancée."); loaders.missions(); } catch (err) { toast(err.message, true); } };

// ------------------------------------------------------------------ mémoire
loaders.memory = async () => {
  const q = $("#mem-search").value.trim(), kind = $("#mem-kind").value, status = $("#mem-status").value;
  const params = new URLSearchParams(); if (q) params.set("q", q); if (kind) params.set("kind", kind); if (status) params.set("status", status);
  const list = await api("/api/memories?" + params);
  const pname = (id) => id ? (state.projects.find(p => p.id === id)?.name || "#" + id) : "Global";
  $("#memory-list").innerHTML = `<table class="grid"><tr><th>Information</th><th>Type</th><th>Statut</th><th>Imp.</th><th>Portée</th><th>Mise à jour</th><th></th></tr>` +
    list.map(m => `<tr><td contenteditable="true" data-edit="${m.id}">${esc(m.content)}</td><td>${esc(KIND_LABELS[m.kind] || m.kind)}</td>
      <td><select data-status="${m.id}">${["temporary", "important", "confirmed", "hypothesis", "obsolete"].map(s => `<option value="${s}" ${s === m.status ? "selected" : ""}>${STATUS_LABELS[s]}</option>`).join("")}</select></td>
      <td>${m.importance}</td><td>${esc(pname(m.project_id))}</td><td class="muted">${fmtDate(m.updated_at)}</td><td><button class="danger" data-del="${m.id}">✕</button></td></tr>`).join("") + `</table>` + (list.length ? "" : `<div class="empty">Mémoire vide</div>`);
  $$("[data-status]").forEach(s => s.onchange = () => patch(`/api/memories/${s.dataset.status}`, { status: s.value }).then(() => toast("Statut mis à jour.")));
  $$("[data-edit]").forEach(td => td.onblur = () => patch(`/api/memories/${td.dataset.edit}`, { content: td.textContent.trim() }).then(() => toast("Souvenir modifié.")).catch(e => toast(e.message, true)));
  $$("[data-del]").forEach(b => b.onclick = async () => { if (confirm("Supprimer ce souvenir ?")) { await del(`/api/memories/${b.dataset.del}`); loaders.memory(); } });
};
let msTimer; $("#mem-search").oninput = () => { clearTimeout(msTimer); msTimer = setTimeout(loaders.memory, 300); };
$("#mem-kind").onchange = () => loaders.memory(); $("#mem-status").onchange = () => loaders.memory();
$("#memory-form").onsubmit = async (e) => { e.preventDefault(); const f = new FormData(e.target);
  try { await post("/api/memories", { content: f.get("content"), kind: f.get("kind"), status: f.get("status"), importance: 3, project_id: f.get("in_project") ? state.project : null }); e.target.reset(); loaders.memory(); } catch (err) { toast(err.message, true); } };

// ------------------------------------------------------------------ journaux
loaders.logs = async () => {
  const a = $("#log-filter").value; const list = await api("/api/audit?limit=300" + (a ? "&action=" + a : ""));
  $("#log-list").innerHTML = `<table class="grid"><tr><th>Horodatage</th><th>Origine</th><th>Action</th><th>Outil</th><th>Niv.</th><th>Décision</th><th>Résultat</th><th>Détails</th></tr>` +
    list.map(l => `<tr><td class="muted">${fmtDate(l.ts)}</td><td>${esc(l.actor)}</td><td>${esc(l.action)}</td><td>${esc(l.tool || "")}</td><td>${l.level ?? ""}</td><td>${esc(l.decision || "")}</td><td>${esc(l.outcome || "")}</td><td class="mono" title="${esc(l.args || "")}">${esc(l.detail || l.args || "")}</td></tr>`).join("") + `</table>`;
};
$("#log-filter").onchange = () => loaders.logs();

// ------------------------------------------------------------------ composants
function card(title, ok, body) { return `<div class="card"><h4>${title}</h4><div style="margin-bottom:8px">${ok === null ? `<span class="badge">n/a</span>` : `<span class="badge ${ok ? "ok" : "err"}"><span class="dot"></span>${ok ? "opérationnel" : "indisponible"}</span>`}</div><div class="muted">${body}</div></div>`; }
loaders.system = async () => {
  $("#system-cards").innerHTML = `<div class="muted">Analyse…</div>`;
  const [h, m, tools] = await Promise.all([api("/api/health"), api("/api/models").catch(e => ({ error: e.message })), api("/api/tools")]);
  const v = h.voice || {};
  $("#system-cards").innerHTML = card("Ollama", h.ollama.ok, h.ollama.ok ? `version ${esc(h.ollama.version)}<br>${esc(h.ollama.url)}` : `Non joignable sur ${esc(h.ollama.url)}. Lancez Ollama.`) +
    card("Modèles actifs", null, Object.entries(h.models).map(([k, v]) => `${k} : <code>${esc(v)}</code>`).join("<br>")) +
    card("Mémoire SQLite", h.database.ok, `<code>${esc(h.database.path)}</code>`) +
    card("Voix", v.enabled ? (v.running && !v.error) : null, v.enabled ? `mode : ${esc(v.mode)}<br>STT : ${esc(v.stt)}<br>TTS : ${esc(v.tts)}<br>mot : « ${esc(v.wake_word)} » (${esc(v.wake_engine)})${v.error ? `<br><span style="color:var(--err)">${esc(v.error)}</span>` : ""}` : "Désactivée (voir Paramètres ou lancer avec la voix)") +
    card("Missions", h.missions_worker, h.missions_worker ? "Exécuteur actif" : "Exécuteur arrêté") +
    card("Sécurité", !h.emergency_stop, h.emergency_stop ? "ARRÊT D'URGENCE ENCLENCHÉ" : "Permissions à 3 niveaux actives");
  if (m.error) { $("#models-view").innerHTML = `<span style="color:var(--err)">${esc(m.error)}</span>`; }
  else {
    const rec = m.recommendation;
    $("#models-view").innerHTML = `<p><strong>Recommandation (${esc(rec.tier)})</strong> — ${esc(rec.rationale)}</p>
      <p class="muted">Installés : ${m.installed.map(x => `<code>${esc(x)}</code>`).join(" ") || "aucun"}</p>
      ${m.missing.length ? `<p>Manquants : ${m.missing.map(x => `<code>${esc(x)}</code>`).join(" ")} (~${m.download_gb} Go au total pour la recommandation)</p><button class="primary" id="install-models">Installer les modèles manquants</button> <span id="pull-status" class="muted"></span>` : `<p class="badge ok">Tous les modèles recommandés sont installés.</p>`}`;
    const b = $("#install-models"); if (b) b.onclick = async () => { if (!confirm(`Télécharger ${m.missing.join(", ")} via Ollama ?`)) return; try { await post("/api/models/install", { models: m.missing }); toast("Téléchargement lancé."); } catch (e) { toast(e.message, true); } };
  }
  $("#tools-view").innerHTML = `<table class="grid"><tr><th>Outil</th><th>Catégorie</th><th>Niveau</th><th>Description</th></tr>` + tools.map(t => `<tr><td><code>${esc(t.name)}</code></td><td>${esc(t.category)}</td><td>${esc(t.level)}</td><td class="muted">${esc(t.description)}</td></tr>`).join("") + `</table>`;
};
$("#refresh-system").onclick = () => loaders.system();
function onModelPull(ev) {
  const el = $("#pull-status"); const pct = ev.total ? Math.round(100 * (ev.completed || 0) / ev.total) + " %" : "";
  if (el) el.textContent = ev.status === "error" ? "Erreur : " + ev.error : `${ev.model || ""} ${ev.status || ""} ${pct}`;
  if (ev.status === "finished") { toast("Modèles installés."); loaders.system(); } if (ev.status === "error") toast(ev.error, true);
}

// ------------------------------------------------------------------ paramètres
loaders.settings = async () => {
  const s = await api("/api/settings");
  $("#settings-info").innerHTML = `Dossier de données : <code>${esc(s.home)}</code> · Dossiers autorisés : ${s.allowed_roots.map(r => `<code>${esc(r)}</code>`).join(" ")}`;
  const get = (k) => k.split(".").reduce((o, p) => (o || {})[p], s.settings);
  $("#settings-form").innerHTML = s.editable.map(k => { const v = get(k);
    const input = typeof v === "boolean" ? `<select data-key="${k}" data-type="bool"><option value="true" ${v ? "selected" : ""}>oui</option><option value="false" ${!v ? "selected" : ""}>non</option></select>`
      : `<input data-key="${k}" data-type="${typeof v}" value="${esc(v ?? "")}">`;
    return `<label><span>${esc(k)}</span>${input}</label>`; }).join("");
  try { const d = await api("/api/voice/devices");
    $("#audio-devices").innerHTML = d.available ? `<table class="grid"><tr><th>#</th><th>Nom</th><th>Entrées</th><th>Sorties</th><th>Fréquence</th></tr>${d.devices.map(x => `<tr><td>${x.index}</td><td>${esc(x.name)}</td><td>${x.inputs}</td><td>${x.outputs}</td><td>${x.default_samplerate}</td></tr>`).join("")}</table>` : `<div class="empty">${esc(d.error)}</div>`;
  } catch { }
};
$("#save-settings").onclick = async () => {
  const body = {}; $$("[data-key]").forEach(i => { let v = i.value; if (i.dataset.type === "bool") v = v === "true"; else if (i.dataset.type === "number") v = Number(v); body[i.dataset.key] = v; });
  try { const r = await patch("/api/settings", body); toast(r.restart_required ? "Enregistré. Redémarrez Firmin pour appliquer les réglages vocaux." : "Paramètres enregistrés."); } catch (e) { toast(e.message, true); }
};

// ------------------------------------------------------------------ démarrage
(async function init() {
  $("#version").textContent = window.FIRMIN_VERSION;
  try { const s = await api("/api/status"); state.project = s.active_project_id; } catch { }
  await loadProjects(); connectWS(); renderApprovals();
  if (location.hash.length > 1) showView(location.hash.slice(1));
  const last = (await api("/api/conversations?limit=1").catch(() => []))[0];
  if (last && (location.hash.length <= 1 || location.hash === "#home")) await loadConversation(last.id).catch(() => { });
  setInterval(renderApprovals, 15000);
})();
