/* Firmin — écran plein cadre (écran mural). Vanilla JS, canvas 2D, aucun appel externe.
   Globe de particules qui tourne, cœur lumineux relié aux domaines de Firmin (mémoire, projets, système…), qui
   s’allument quand il s’en sert. Couleur et vitesse selon l’état ; le globe pulse avec sa voix. Sous-titres. */
"use strict";
const TOKEN = window.FIRMIN_TOKEN;
const $ = (s) => document.querySelector(s);
const cv = $("#c"), ctx = cv.getContext("2d");

const LABELS = { idle: "En veille", listening: "À l'écoute", transcribing: "Je vous écoute…", thinking: "Réflexion",
  speaking: "Réponse", working: "Au travail", starting: "Démarrage…", error: "Erreur", stopped: "Arrêt d'urgence" };
// Couleur de la sphère ([ui] sphere_color) : « cyan » (bleu-cyan lumineux, échantillon du 17/12), « bleu » (bleu
// nuit) ou « orange » (braise).
// Chaque palette : teinte par état, reflets clairs (hot), teinte profonde des fragments (deep), blanc du cœur.
const PALETTES = {
  cyan: { colors: { idle: [107, 170, 182], listening: [110, 190, 205], transcribing: [130, 205, 220], thinking: [136, 213, 228],
            working: [136, 213, 228], starting: [27, 74, 87], speaking: [79, 184, 208], error: [255, 50, 50], stopped: [220, 30, 30] },
          hot: (c) => [Math.min(255, c[0] + 30), Math.min(255, c[1] + 43), Math.min(255, c[2] + 46)],
          deep: (c) => [27, Math.max(74, c[1] * 0.45), Math.max(87, c[2] * 0.5)],
          light: [136, 213, 228], white: "222,246,250" },
  bleu: { colors: { idle: [30, 79, 216], listening: [59, 111, 255], transcribing: [90, 140, 255], thinking: [100, 150, 255],
            working: [100, 150, 255], starting: [20, 45, 120], speaking: [70, 120, 255], error: [255, 50, 50], stopped: [220, 30, 30] },
          hot: (c) => [Math.min(255, c[0] + 97), Math.min(255, c[1] + 89), 255], deep: (c) => [11, Math.max(42, c[1] * 0.45), Math.max(122, c[2] * 0.7)],
          light: [127, 168, 255], white: "225,236,255" },
  orange: { colors: { idle: [255, 110, 40], listening: [255, 150, 60], transcribing: [255, 185, 80], thinking: [255, 195, 70],
            working: [255, 195, 70], starting: [150, 90, 50], speaking: [255, 135, 50], error: [255, 50, 50], stopped: [220, 30, 30] },
          hot: (c) => [Math.min(255, c[0] + 40), Math.min(255, c[1] + 90), 120], deep: (c) => [255, Math.max(30, c[1] * 0.4), 30],
          light: [255, 215, 150], white: "255,242,226" },
};
const PAL = PALETTES[String(window.FIRMIN_SPHERE_COLOR || "bleu").toLowerCase()] || PALETTES.bleu;
const COLORS = PAL.colors, WHITE = PAL.white;
// Seule la sphère (et ses écritures) change de couleur : titre, état, heure, cartes et boutons gardent les teintes
// d'origine (17/12).
const UI = PALETTES.orange;
let uiColor = UI.colors.idle.slice();
const SPEED = { starting: 0.05, idle: 0.12, listening: 0.3, transcribing: 0.8, thinking: 1.4, working: 1.0, speaking: 0.4, error: 0.05, stopped: 0 };

let state = "idle", micLevel = 0, voiceLevel = 0, level = 0, rot = 0, speed = SPEED.idle;
let color = COLORS.idle.slice();
let ambiance = null;                    // « ambiance chill » : couleur et rythme du globe au repos
let W = 0, H = 0;

// dessin en 0,65× puis agrandi par l'écran : 2,4× moins de pixels à calculer, même rendu à 2 m
const MOBILE = !!window.FIRMIN_MOBILE;          // appli du téléphone : même sphère, format portrait
const SCALE = MOBILE ? Math.min(devicePixelRatio || 1, 2) * 0.75 : 0.65;
function resize() { W = cv.width = Math.round(innerWidth * SCALE);
  H = cv.height = Math.round((window.FIRMIN_H ? window.FIRMIN_H() : innerHeight) * SCALE); }
addEventListener("resize", resize); resize();
// Santé du business (0-100) : globe vif quand la courbe monte, plus terne quand elle baisse, presque éteint à 0.
// (Image seulement : Firmin ne décide rien d'après ça.)
let vital = 1, vitalTarget = 1, vitalTempo = 1;
function rgba(a, c = color) { return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a * vital})`; }

// ---------------------------------------------------------------- la sphère
// Nuage de particules : surtout en surface (globe), une partie à l'intérieur, plus dense vers le cœur.
const N = 4200;
const P = new Float32Array(N * 3), SZ = new Float32Array(N), BR = new Float32Array(N), TW = new Float32Array(N);
const TINT = new Uint8Array(N), KEY = new Uint8Array(N);
const SX = new Float32Array(N), SY = new Float32Array(N), SS = new Float32Array(N);            // 0 couleur d'état, 1 rouge, 2 jaune, 3 blanc
// Globe « éclaté » façon interface d'armure : la surface est faite d'amas de fragments, irrégulière (bosses), avec
// des éclats lumineux (traits courts) et quelques débris qui s'en détachent. Un entre-deux entre la sphère et le chaos.
const FRAG = Array.from({ length: 170 }, () => {
  const u = Math.random() * 2 - 1, th = Math.random() * 6.283, s = Math.sqrt(1 - u * u);
  return [s * Math.cos(th), u, s * Math.sin(th), 0.96 + Math.random() * 0.06];
});
const bump = (x, y, z) => 1 + 0.03 * Math.sin(3 * x + 1.3) * Math.cos(2 * y - 0.4) + 0.02 * Math.sin(5 * z + 2 * y);
for (let i = 0; i < N; i++) {
  let x, y, z, r;
  if (i < N * 0.6) {                                   // surface, en fragments
    const f = FRAG[i % FRAG.length], sp = 0.15;
    x = f[0] + (Math.random() - 0.5) * sp; y = f[1] + (Math.random() - 0.5) * sp; z = f[2] + (Math.random() - 0.5) * sp;
    const l = Math.hypot(x, y, z) || 1; x /= l; y /= l; z /= l;
    r = f[3] * bump(x, y, z) + (Math.random() - 0.5) * 0.03;
  } else {
    const u = Math.random() * 2 - 1, th = Math.random() * 6.283, s = Math.sqrt(1 - u * u);
    x = s * Math.cos(th); y = u; z = s * Math.sin(th);
    r = i < N * 0.64 ? 1.02 + Math.pow(Math.random(), 3) * 0.1      // quelques débris, au ras du globe
      : Math.pow(Math.random(), 1.8) * 0.95;                          // intérieur, dense vers le cœur
  }
  P[i * 3] = x * r; P[i * 3 + 1] = y * r; P[i * 3 + 2] = z * r;
  SZ[i] = Math.random() < 0.05 ? 2.6 : Math.random() < 0.25 ? 1.6 : 1.1;
  BR[i] = 0.35 + Math.random() * 0.65; TW[i] = Math.random() * 6.28;
  const k = Math.random(); TINT[i] = k < 0.62 ? 0 : k < 0.82 ? 1 : k < 0.95 ? 2 : 3;
}
// Anneaux cassés qui tournent autour du globe (arcs avec des trous), plus un arc intérieur autour du cœur
const RINGS = [
  { r: 1.07, ax: 1.35, az: 0.25, sp: 0.00012, a: 0.34 }, { r: 1.12, ax: 0.35, az: -0.5, sp: -0.00009, a: 0.22 },
  { r: 1.03, ax: -0.9, az: 1.1, sp: 0.00016, a: 0.2 }, { r: 0.56, ax: 0.2, az: 0.9, sp: -0.00028, a: 0.4 },
  { r: 0.4, ax: 1.2, az: -0.3, sp: 0.0004, a: 0.3 },
].map(g => {
  const segs = []; let a0 = Math.random() * 6.283;
  while (segs.length < 7) { const len = 0.25 + Math.random() * 0.9; segs.push([a0, len]); a0 += len + 0.12 + Math.random() * 0.5; }
  return { ...g, segs, ca: Math.cos(g.ax), sa: Math.sin(g.ax), cz: Math.cos(g.az), sz: Math.sin(g.az) };
});
// filaments du cœur : boucles lumineuses emmêlées
const LOOPS = Array.from({ length: 6 }, (_, i) => ({ a: Math.random() * 3.14, sp: (i % 2 ? -1 : 1) * (0.0004 + Math.random() * 0.0006),
  rx: 1.2 + Math.random() * 1.2, ry: 0.3 + Math.random() * 0.5, len: 3.5 + Math.random() * 2.5 }));
// Nœuds : les domaines de Firmin, reliés au cœur ; ils s'allument quand il s'en sert
const NODES = [
  { name: "MÉMOIRE", sub: "souvenirs & préférences", tools: ["remember", "recall", "forget", "update_memory", "record_decision"] },
  { name: "PROJETS", sub: "Claude Code & tâches", tools: ["work_on_project", "claude_jobs", "create_project", "list_projects", "project_overview", "add_task", "list_tasks", "update_task", "add_goal", "update_goal", "save_report"] },
  { name: "SYSTÈME", sub: "applications & fichiers", tools: ["open_app", "open_path", "list_dir", "read_file", "write_file", "search_files", "create_folder", "move_path", "delete_path", "organize_folder", "run_command", "run_script", "system_info", "open_settings", "list_windows", "window_action", "screenshot", "clipboard", "power", "processes", "kill_app", "set_timer", "list_timers", "open_chat", "current_time", "show_on_screen", "recent_notifications"] },
  { name: "WEB", sub: "recherche & actualités", tools: ["web_search", "fetch_page", "browse_page", "ask_perplexity", "get_news", "wiki_summary", "open_url"] },
  { name: "MÉTÉO", sub: "ici & ailleurs", tools: ["get_weather"] },
  { name: "MUSIQUE", sub: "lecture & volume", tools: ["media_control", "spotify"] },
].map((n, i, a) => {
  const lat = (i % 2 ? -0.35 : 0.3) + (i % 3) * 0.08, lon = (i / a.length) * Math.PI * 2 + 0.4;
  return { ...n, x: Math.cos(lat) * Math.cos(lon), y: -Math.sin(lat), z: Math.cos(lat) * Math.sin(lon), glow: 0,
    rays: Array.from({ length: 14 }, () => [Math.random() - 0.5, Math.random() - 0.5, Math.random() - 0.5]) };
});
// Plongée : à chaque demande, la caméra vole en 3D vers le domaine concerné (MUSIQUE pour « mets de la musique »),
// traverse le globe et découvre une NOUVELLE galaxie (ses sous-systèmes : titres, fichiers…), puis revient.
// Sans outil : simple avancée vers le cœur.
const focus = { node: null, t0: -1e9, from: 0, to: 0, group: -1 };
const DIVE = 1300, HOLD = 12000, BACK = 1200;   // pendant HOLD : galaxie, puis entrée dans l'écosystème
const LIGHT = { dive: 450, hold: 500, back: 600 };
const ease = (x) => x < 0 ? 0 : x > 1 ? 1 : x * x * (3 - 2 * x);
const smooth = (a, b, x) => ease((x - a) / (b - a));
function nodeFor(name, args) {
  if (name === "open_app" && /spotify|musique|deezer|music/i.test(String(args?.name || ""))) name = "media_control";
  if (name === "list_apps" || name === "open_url") name = "open_app";
  return NODES.find(n => n.tools.includes(name)) || null;
}

// Sous-systèmes : ce qu'on découvre dans la galaxie (titres de musique, fichiers des projets, favoris…)
let SUB = {};
function loadSub() {
  fetch("/api/hud/subsystems", { headers: { "X-Firmin-Token": TOKEN } }).then(r => r.ok ? r.json() : {})
    .then(d => { SUB = d || {}; }).catch(() => {});
}
loadSub(); setInterval(loadSub, 60000);

// Écosystème d'un domaine (pas une galaxie) : un noyau au centre, et autour, sur une orbite, une petite sphère
// par sous-partie (une playlist, un projet, un dossier de favoris…). Ses éléments (titres, fichiers…) sont des
// satellites. La caméra entre ensuite dans la sous-partie demandée. Peu de points : fluide même sans carte graphique.
// Chaque sous-partie est une petite sphère « éclatée », comme le globe principal : amas de fragments, surface
// bosselée, quelques débris, points de tailles variées (pas une boule parfaite).
const ON = 120, ORB = new Float32Array(ON * 3), OSZ = new Float32Array(ON);
{
  const fr = Array.from({ length: 16 }, () => {
    const u = Math.random() * 2 - 1, th = Math.random() * 6.283, w = Math.sqrt(1 - u * u);
    return [w * Math.cos(th), u, w * Math.sin(th)];
  });
  for (let i = 0; i < ON; i++) {
    let x, y, z, r;
    if (i < ON * 0.78) {
      const f = fr[i % fr.length];
      x = f[0] + (Math.random() - 0.5) * 0.4; y = f[1] + (Math.random() - 0.5) * 0.4; z = f[2] + (Math.random() - 0.5) * 0.4;
      r = 0.9 + 0.1 * Math.sin(3 * x + 2 * y) + (Math.random() - 0.5) * 0.12;
    } else {
      const u = Math.random() * 2 - 1, th = Math.random() * 6.283, w = Math.sqrt(1 - u * u);
      x = w * Math.cos(th); y = u; z = w * Math.sin(th);
      r = i < ON * 0.88 ? 1.1 + Math.random() * 0.25 : Math.random() * 0.6;   // débris / intérieur
    }
    const l = Math.hypot(x, y, z) || 1;
    ORB[i * 3] = x / l * r; ORB[i * 3 + 1] = y / l * r; ORB[i * 3 + 2] = z / l * r;
    OSZ[i] = Math.random() < 0.12 ? 1.8 : Math.random() < 0.4 ? 1.2 : 0.75;
  }
}
function groupsOf(n) {
  return (SUB[n.name] || []).slice(0, 7).map(g => typeof g === "string" ? { name: g, items: [] }
    : { name: String(g.name || ""), items: (g.items || []).slice(0, 6).map(String) });
}
function groupPos(i, count) {
  const th = (i / Math.max(1, count)) * 6.2832 + 0.6;
  return [Math.cos(th) * 0.62, Math.sin(th) * 0.62];
}
const norm = (x) => String(x || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9 ]/g, " ").trim();
function pickGroup(groups, args) {
  // « ma playlist travail » → « travail » (qui trouve « Travaille ») ; mots de liaison retirés
  const want = norm(args?.playlist || args?.project || args?.group || args?.name || args?.query || args?.path || "")
    .replace(/\b(mets|met|joue|lance|ma|mon|mes|la|le|les|de|du|des|playlist|musique|ambiance|sur|spotify)\b/g, " ")
    .replace(/\s+/g, " ").trim();
  if (want.length >= 2) {
    let i = groups.findIndex(g => { const n = norm(g.name); return n && (n === want || n.includes(want) || want.includes(n)); });
    if (i < 0) i = groups.findIndex(g => g.items.some(it => { const n = norm(it); return n && (n.includes(want) || want.includes(n)); }));
    if (i >= 0) return i;
  }
  return groups.length ? 0 : -1;               // sinon on visite le premier écosystème (« En cours », 1re playlist…)
}

function drawGalaxy(n, g, z2, t, cx, cy, R) {
  if (g <= 0) return;
  const groups = groupsOf(n), gi = focus.group ?? -1;
  const tp = gi >= 0 && gi < groups.length ? groupPos(gi, groups.length) : [0, 0];
  const zoom = 1 + 4.5 * z2, S = R * (0.2 + 1.1 * g) * zoom, gr = t * 0.00012, tilt = 1.05 - 0.4 * z2;
  const cg = Math.cos(gr), sg = Math.sin(gr), ct = Math.cos(tilt), st = Math.sin(tilt);
  const t1 = (tp[0] * cg - tp[1] * sg) * z2, u1 = (tp[0] * sg + tp[1] * cg) * z2;   // centre visé
  const P = (x, y, z, o) => {
    const xx = x * cg - z * sg - t1, zz = x * sg + z * cg - u1;
    const y2 = y * ct - zz * st, z2_ = y * st + zz * ct, k = 3 / (3 + z2_ * zoom * 0.5);
    o[0] = cx + xx * S * k; o[1] = cy + y2 * S * k; o[2] = k; return o;
  };
  const o = [0, 0, 0], on = (x, y) => x > -30 && y > -30 && x < W + 30 && y < H + 30;
  const hot = PAL.light, fade = 1 - z2;
  // noyau du domaine
  P(0, 0, 0, o);
  if (fade > 0.02) {
    const hr = S * 0.09, hg = ctx.createRadialGradient(o[0], o[1], 0, o[0], o[1], hr * 2.5);
    hg.addColorStop(0, `rgba(${WHITE},${0.9 * g * fade})`); hg.addColorStop(0.3, rgba(0.4 * g * fade, hot));
    hg.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = hg; ctx.beginPath(); ctx.arc(o[0], o[1], hr * 2.5, 0, 6.283); ctx.fill();
    // orbite (pointillés) + liens fins vers chaque sous-partie
    ctx.lineWidth = 1; ctx.strokeStyle = rgba(0.18 * g * fade);
    ctx.beginPath();
    for (let j = 0; j <= 72; j += 2) {
      const a = (j / 72) * 6.2832, a2 = ((j + 1) / 72) * 6.2832;
      P(Math.cos(a) * 0.62, 0, Math.sin(a) * 0.62, o); ctx.moveTo(o[0], o[1]);
      P(Math.cos(a2) * 0.62, 0, Math.sin(a2) * 0.62, o); ctx.lineTo(o[0], o[1]);
    }
    ctx.stroke();
  }
  // titre : DOMAINE, puis SOUS-PARTIE quand on y entre (pas d'ombre floue : trop coûteuse sans carte graphique)
  const fsT = Math.max(12, R * 0.1), titleY = cy - R * 0.98, inEco = gi >= 0 && z2 > 0.4 && groups[gi];
  ctx.textAlign = "center";
  ctx.font = `600 ${fsT | 0}px "Segoe UI", system-ui, sans-serif`;
  ctx.fillStyle = `rgba(${WHITE},${g})`;
  ctx.fillText((inEco ? groups[gi].name.toUpperCase() : n.name).split("").join(" "), cx, titleY);
  ctx.font = `${(fsT * 0.42) | 0}px "Segoe UI", system-ui, sans-serif`;
  ctx.fillStyle = rgba(0.8 * g);
  ctx.fillText(inEco ? n.name + "  ›  " + groups[gi].name : n.sub.toUpperCase(), cx, titleY + fsT * 0.7);

  const fs = Math.max(9, R * 0.046);
  groups.forEach((grp, i) => {
    const ia = smooth(0, 0.25, g);
    if (ia <= 0) return;
    const sel = i === gi, dim = sel ? 1 : fade;
    if (dim < 0.02) return;
    const [gx, gz] = groupPos(i, groups.length), sc = 0.085, spin = t * 0.0006 + i;
    const cs = Math.cos(spin), sn = Math.sin(spin);
    P(gx, 0, gz, o);
    // continuité : la sphère part du petit point d'aperçu vu sur le globe et grandit jusqu'à sa place
    const pv = n.prev && n.prev[i], m = pv ? smooth(0, 1, g) : 1;
    const px = pv ? pv[0] + (o[0] - pv[0]) * m : o[0], py = pv ? pv[1] + (o[1] - pv[1]) * m : o[1];
    const pk = o[2], rad = Math.max(2, S * sc * pk * (pv ? m : 1));
    if (!on(px, py)) return;
    // petite sphère de la sous-partie : halo + points
    const ng = ctx.createRadialGradient(px, py, 0, px, py, rad * 1.6);
    ng.addColorStop(0, `rgba(${WHITE},${0.7 * ia * dim})`); ng.addColorStop(0.35, rgba(0.3 * ia * dim, hot));
    ng.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = ng; ctx.beginPath(); ctx.arc(px, py, rad * 1.6, 0, 6.283); ctx.fill();
    ctx.fillStyle = rgba(0.85 * ia * dim, sel ? hot : color);
    const ps = Math.max(1, Math.min(3.2, rad * 0.05));
    for (let j = 0; j < ON; j++) {
      const lx = ORB[j * 3] * cs - ORB[j * 3 + 2] * sn, lz = ORB[j * 3] * sn + ORB[j * 3 + 2] * cs;
      if (lz > 0.5) continue;                                        // face cachée : plus lisible
      const sz = ps * OSZ[j];
      ctx.fillRect(px + lx * rad - sz / 2, py + ORB[j * 3 + 1] * rad - sz / 2, sz, sz);
    }
    // anneaux cassés inclinés, comme sur le globe
    ctx.lineWidth = 1; ctx.strokeStyle = rgba(0.45 * ia * dim);
    ctx.beginPath(); ctx.ellipse(px, py, rad * 1.3, rad * 0.42, 0.35, spin, spin + 2.1); ctx.stroke();
    ctx.beginPath(); ctx.ellipse(px, py, rad * 1.3, rad * 0.42, 0.35, spin + 2.6, spin + 4.4); ctx.stroke();
    ctx.strokeStyle = rgba(0.25 * ia * dim);
    ctx.beginPath(); ctx.ellipse(px, py, rad * 1.15, rad * 0.55, -0.9, -spin * 0.7, -spin * 0.7 + 3.4); ctx.stroke();
    // nom (masqué quand on est dedans : il passe en titre)
    ctx.textAlign = "center";
    ctx.font = `600 ${fs | 0}px "Segoe UI", system-ui, sans-serif`;
    ctx.fillStyle = `rgba(${WHITE},${ia * dim * (sel ? 1 - smooth(0.1, 0.4, z2) : 1)})`;
    ctx.fillText(grp.name, px, py - rad * 1.6);
    // satellites : les éléments, nommés seulement dans la sous-partie visitée
    const la = sel ? smooth(0.35, 0.9, z2) : 0;
    grp.items.forEach((label, j) => {
      const a = spin * 0.5 + (j / Math.max(1, grp.items.length)) * 6.283, rr = rad * (2.1 + 0.5 * (j % 2));
      const sx = px + Math.cos(a) * rr, sy = py + Math.sin(a) * rr * 0.55;
      const ss = Math.min(fs * 0.45, Math.max(1.5, rad * (sel ? 0.1 + 0.05 * z2 : 0.07))) * ia;
      ctx.fillStyle = `rgba(${WHITE},${ia * dim})`;
      ctx.beginPath(); ctx.arc(sx, sy, ss, 0, 6.283); ctx.fill();
      if (la > 0.02 && on(sx, sy)) {
        const right = sx >= px;
        ctx.textAlign = right ? "left" : "right";
        ctx.font = `${(fs * 1.15) | 0}px "Segoe UI", system-ui, sans-serif`;
        ctx.fillStyle = `rgba(${WHITE},${la * 0.95})`;
        ctx.fillText(label.length > 42 ? label.slice(0, 40) + "…" : label, sx + (right ? 1 : -1) * ss * 2.5, sy + fs * 0.4);
      }
    });
  });
}

// Cadre d'interface discret autour de la sphère : coins, jauge de voix, graduations, grand arc
function drawFrame(cx, cy, R, t) {
  ctx.save();
  ctx.globalCompositeOperation = "lighter";
  ctx.lineWidth = 1; ctx.strokeStyle = rgba(0.18); ctx.fillStyle = rgba(0.22);
  const w = R * 1.45, h = R * 1.3, x0 = cx - w, x1 = cx + w, y0 = cy - h, y1 = cy + h;
  // coins
  const c = R * 0.16;
  for (const [x, y, dx, dy] of [[x0, y0, 1, 1], [x1, y0, -1, 1], [x0, y1, 1, -1], [x1, y1, -1, -1]]) {
    ctx.beginPath(); ctx.moveTo(x + dx * c, y); ctx.lineTo(x, y); ctx.lineTo(x, y + dy * c); ctx.stroke();
  }
  // barre haute avec une jauge qui suit l'activité
  const bw = w * 0.9, by = y1 + R * 0.05;
  ctx.fillRect(cx - bw / 2, by, bw, 1);
  ctx.fillStyle = rgba(0.5); ctx.fillRect(cx - bw / 2, by + 3, bw * (0.1 + 0.6 * Math.min(1, level)), 2);
  // graduations latérales
  ctx.fillStyle = rgba(0.25);
  for (let i = 0; i < 24; i++) {
    const y = y0 + (i / 23) * (y1 - y0), l = i % 6 ? 4 : 10;
    ctx.fillRect(x1 + R * 0.05, y, l, 1); ctx.fillRect(x0 - R * 0.05 - l, y, l, 1);
  }
  // grand arc lent derrière le globe
  ctx.strokeStyle = rgba(0.1); ctx.lineWidth = R * 0.05;
  const a = t * 0.00005;
  ctx.beginPath(); ctx.arc(cx, cy, R * 1.32, a + 2.3, a + 4.1); ctx.stroke();
  ctx.lineWidth = 1; ctx.strokeStyle = rgba(0.16);
  ctx.beginPath(); ctx.arc(cx, cy, R * 1.4, -a + 5.2, -a + 7.0); ctx.stroke();
  ctx.restore();
}

function flashTool(name, args) {
  const n = nodeFor(name, args);
  if (!n) return;
  n.glow = 1;
  const now = performance.now();
  const grp = pickGroup(groupsOf(n), args);
  if (focus.node === n && now - focus.t0 < DIVE + HOLD) {             // déjà dans cette galaxie
    if (args && Object.keys(args).length && grp >= 0) focus.group = grp;
    return;
  }
  let target = Math.atan2(n.x, -n.z);                                // angle qui amène le nœud face à nous
  target += Math.round((rot - target) / (2 * Math.PI)) * 2 * Math.PI;
  Object.assign(focus, { node: n, t0: now, from: rot, to: target, group: grp });
}
function focusCore() {
  const now = performance.now();
  if (now - focus.t0 < DIVE + HOLD + BACK) return;
  Object.assign(focus, { node: null, t0: now, from: rot, to: rot });
}

// ---- téléphone : faire tourner la sphère au doigt (glisser), zoomer (pincer), double toucher = retour
let userTilt = 0, userZoom = 1, dragV = 0, touching = false, lastTouch = 0;
if (MOBILE) {
  let pts = null, pinch0 = 0, zoom0 = 1, lastTap = 0;
  const onUi = (e) => e.target.closest && e.target.closest("#panel, .card, a, button, input");
  const dist = (t) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
  document.addEventListener("touchstart", (e) => {
    if (onUi(e)) return;
    touching = true; lastTouch = performance.now(); dragV = 0;
    pts = [...e.touches].map(t => ({ x: t.clientX, y: t.clientY }));
    if (e.touches.length === 2) { pinch0 = dist(e.touches); zoom0 = userZoom; }
  }, { passive: true });
  document.addEventListener("touchmove", (e) => {
    if (!touching || !pts) return;
    e.preventDefault();                                   // pas de défilement ni de zoom de la page
    lastTouch = performance.now();
    if (e.touches.length >= 2 && pinch0) {
      userZoom = Math.max(0.6, Math.min(3.2, zoom0 * dist(e.touches) / pinch0));
    } else if (e.touches.length === 1) {
      const t = e.touches[0], dx = t.clientX - pts[0].x, dy = t.clientY - pts[0].y;
      const k = 2.6 / Math.max(200, innerWidth) / userZoom;
      rot -= dx * k; dragV = -dx * k * 0.5;               // la face avant suit le doigt
      userTilt = Math.max(-1.25, Math.min(1.25, userTilt + dy * k));
    }
    pts = [...e.touches].map(t => ({ x: t.clientX, y: t.clientY }));
  }, { passive: false });
  document.addEventListener("touchend", (e) => {
    if (!touching) return;
    if (e.touches.length === 0) {
      touching = false; pinch0 = 0;
      const now = performance.now();
      if (now - lastTap < 320) { userZoom = 1; userTilt = 0; dragV = 0; }    // double toucher : vue d'origine
      lastTap = now;
    } else { pts = [...e.touches].map(t => ({ x: t.clientX, y: t.clientY })); pinch0 = 0; }
  }, { passive: true });
}

// ---- téléphone : la sphère « éclaire » la fenêtre musique (dégradé de sa couleur, plus grand quand elle grossit,
// qu'on zoome ou qu'elle parle)
const pcardEl = MOBILE ? document.getElementById("pcard") : null;
function glowCard(cx, cy, R) {
  if (!pcardEl || !pcardEl.classList.contains("show")) return;
  const b = pcardEl.getBoundingClientRect(), k = 1 / SCALE;
  const sx = cx * k - b.left, sy = cy * k - b.top, r = R * k;
  const gap = Math.max(0, -sy - r);                                       // distance bord de sphère → carte
  const size = Math.max(90, r * (2.4 + level * 2.8) - gap * 0.5);         // plus la sphère est grosse/proche/parle, plus c'est large
  const a = Math.max(0.35, Math.min(0.95, 0.55 - gap / (r * 5) + level * 0.7));
  pcardEl.style.setProperty("--gl", Math.min(50, Math.max(18, size / b.height * 26)).toFixed(0) + "%");
  const st = pcardEl.style;
  st.setProperty("--gc", color.map(Math.round).join(","));
  st.setProperty("--gx", sx.toFixed(0) + "px"); st.setProperty("--gy", sy.toFixed(0) + "px");
  st.setProperty("--gs", size.toFixed(0) + "px"); st.setProperty("--ga", a.toFixed(3));
}

let lastFrame = 0;
function draw(t) {
  requestAnimationFrame(draw);
  // 25 images/s (15 en veille) : dessin sans carte graphique, processeur ménagé pour la voix
  const busy = performance.now() - focus.t0 < DIVE + HOLD + BACK;
  const handled = MOBILE && (touching || Math.abs(dragV) > 1e-4 || performance.now() - lastTouch < 800);
  if (t - lastFrame < (handled ? 33 : state === "idle" && !busy ? 66 : 40)) return;
  lastFrame = t;
  const calm = state === "idle" || state === "listening";
  const target = (ambiance && calm && ambiance.color) || COLORS[state] || COLORS.idle;
  for (let i = 0; i < 3; i++) color[i] += (target[i] - color[i]) * 0.12;
  const uiTarget = (ambiance && calm && ambiance.color) || UI.colors[state] || UI.colors.idle;
  for (let i = 0; i < 3; i++) uiColor[i] += (uiTarget[i] - uiColor[i]) * 0.12;
  speed += ((SPEED[state] ?? 0.3) * (ambiance && calm ? ambiance.tempo || 1 : 1) * (calm ? vitalTempo : 1) - speed) * 0.08;
  vital += ((calm ? vitalTarget : Math.max(vitalTarget, 0.8)) - vital) * 0.03;
  const raw = state === "speaking" ? voiceLevel * 6 : (state === "listening" || state === "idle") ? micLevel * 10 : 0.2;
  level += (Math.min(raw, 1.2) - level) * 0.35;
  voiceLevel *= 0.85; micLevel *= 0.88;
  rot += speed * 0.02;
  if (!touching && dragV) { rot += dragV; dragV *= 0.93; if (Math.abs(dragV) < 1e-4) dragV = 0; }   // élan après le geste

  // ---- progression de la plongée (e : 0 = globe, 1 = dans la galaxie)
  const ft = performance.now() - focus.t0, L = focus.node ? { dive: DIVE, hold: HOLD, back: BACK } : LIGHT;
  let e = 0;
  if (ft < L.dive) e = ease(ft / L.dive);
  else if (ft < L.dive + L.hold) e = 1;
  else if (ft < L.dive + L.hold + L.back) e = 1 - ease((ft - L.dive - L.hold) / L.back);
  if (focus.node && ft < L.dive + L.hold) {
    rot = focus.from + (focus.to - focus.from) * ease(ft / (L.dive * 0.6));
    focus.node.glow = Math.max(focus.node.glow, 0.9);
  }

  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.globalCompositeOperation = "source-over";
  ctx.fillStyle = "#000"; ctx.fillRect(0, 0, W, H);
  const SP = MOBILE && window.FIRMIN_SPHERE;          // téléphone : place calculée par mobile.js
  const cx = W / 2; let cy = SP ? H * SP.cy : H * (MOBILE ? 0.3 : 0.5),
    R = (SP ? H * SP.r : Math.min(W, H) * (MOBILE ? 0.3 : 0.33)) * (1 + level * 0.05), F = 3.2;
  drawFrame(cx, cy, R, t);
  R *= userZoom;                                   // zoom au doigt (le cadre ne bouge pas)
  if (MOBILE) glowCard(cx, cy, R);
  const cosY = Math.cos(rot), sinY = Math.sin(rot), tilt = 0.32 + userTilt, cosX = Math.cos(tilt), sinX = Math.sin(tilt);
  const rotate = (x, y, z, o) => {
    const x1 = x * cosY + z * sinY, z1 = -x * sinY + z * cosY;
    o[0] = x1; o[1] = y * cosX - z1 * sinX; o[2] = y * sinX + z1 * cosX; return o;
  };
  // caméra : au repos à (0, 0, -F) ; elle vole vers le nœud et le traverse
  let camX = 0, camY = 0, camZ = -F;
  if (e > 0) {
    if (focus.node) {
      const nr = rotate(focus.node.x, focus.node.y, focus.node.z, [0, 0, 0]);
      const ce = ease(Math.min(1, e * 1.05));
      camX = nr[0] * ce; camY = nr[1] * ce; camZ = -F + (nr[2] + 0.05 + F) * ce;
    } else {
      camZ = -F + F * 0.18 * e;
    }
  }
  const globeA = focus.node ? 1 - smooth(0.45, 0.92, e) : 1;     // le globe s'efface quand on entre
  // pendant la plongée : traits, anneaux et libellés disparaissent tout de suite (image propre) ; les particules
  // du globe restent, très faibles, en arrière-plan : on devine qu'on est À L'INTÉRIEUR de la sphère
  const lineA = focus.node ? 1 - smooth(0.02, 0.3, e) : 1;
  const dustA = focus.node ? 1 - 0.86 * smooth(0.25, 0.85, e) : 1;
  const galaxyG = focus.node ? smooth(0.5, 1, e) : 0;
  const proj = (x, y, z, out) => {
    rotate(x, y, z, out);
    const d = out[2] - camZ;
    if (d < 0.06) { out[3] = 0; return out; }                      // derrière la caméra
    const k = F / d;
    out[0] = cx + (out[0] - camX) * R * k; out[1] = cy + (out[1] - camY) * R * k; out[3] = k; return out;
  };
  const q = [0, 0, 0, 0];
  proj(0, 0, 0, q);
  const kx = q[0], ky = q[1], kk = q[3];                           // cœur à l'écran

  if (dustA > 0.01) {
    // halo
    const g = ctx.createRadialGradient(kx, ky, 0, kx, ky, R * 1.5 * Math.max(kk, 0.3));
    g.addColorStop(0, rgba((0.28 + level * 0.12) * globeA)); g.addColorStop(0.45, rgba(0.1 * globeA));
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g; ctx.fillRect(0, 0, W, H);
    ctx.globalCompositeOperation = "lighter";

    // fil de fer : méridiens et parallèles
    ctx.lineWidth = 1; ctx.strokeStyle = rgba(0.05 * lineA);
    const poly = (fn) => {
      ctx.beginPath(); let pen = false;
      for (let j = 0; j <= 48; j++) {
        const a = (j / 48) * Math.PI * 2; fn(a); if (!q[3]) { pen = false; continue; }
        pen ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); pen = true;
      }
      ctx.stroke();
    };
    for (let m = 0; m < 4; m++) {
      const lon = (m / 4) * Math.PI + 0.3;
      poly((a) => proj(Math.cos(a) * Math.cos(lon), Math.sin(a), Math.cos(a) * Math.sin(lon), q));
    }
    for (const lat of [0]) {
      poly((a) => proj(Math.cos(lat) * Math.cos(a), Math.sin(lat), Math.cos(lat) * Math.sin(a), q));
    }

    // anneaux cassés
    for (const g of RINGS) {
      const off = t * g.sp;
      for (const [a0, len] of g.segs) {
        ctx.beginPath(); let pen = false;
        for (let j = 0; j <= 14; j++) {
          const a = off + a0 + (len * j) / 14, x0 = Math.cos(a) * g.r, z0 = Math.sin(a) * g.r;
          const y1 = -z0 * g.sa, z1 = z0 * g.ca;                     // inclinaison autour de X puis de Z
          proj(x0 * g.cz - y1 * g.sz, x0 * g.sz + y1 * g.cz, z1, q);
          if (!q[3]) { pen = false; continue; }
          pen ? ctx.lineTo(q[0], q[1]) : ctx.moveTo(q[0], q[1]); pen = true;
        }
        ctx.lineWidth = len > 0.8 ? 2 : 1;
        ctx.strokeStyle = rgba((g.a + level * 0.1) * lineA); ctx.stroke();
      }
    }

    // faisceaux du cœur vers chaque nœud
    ctx.lineWidth = 1;
    for (const n of NODES) {
      n.glow *= 0.97;
      proj(n.x, n.y, n.z, q); n.sx = q[0]; n.sy = q[1]; n.sk = q[3];
      rotate(n.x, n.y, n.z, q); n.sz = q[2];
      if (!n.sk || !kk) continue;
      const front = n.sz < 0.2 ? 1 : 0.5, a = (0.14 + n.glow * 0.35 + level * 0.08) * front * lineA;
      ctx.strokeStyle = rgba(a);
      for (const r of n.rays) {
        proj(n.x + r[0] * 0.25, n.y + r[1] * 0.25, n.z + r[2] * 0.25, q);
        if (!q[3]) continue;
        ctx.beginPath(); ctx.moveTo(kx, ky); ctx.lineTo(q[0], q[1]); ctx.stroke();
      }
    }

    // particules : celles qui passent près de la caméra filent sur les côtés
    const hot = PAL.hot(color);
    const red = PAL.deep(color);
    const styles = [color, red, hot, WHITE.split(",").map(Number)];
    for (let i = 0; i < N; i++) {
      const jit = 1 + level * 0.06 * Math.sin(t * 0.01 + TW[i] * 3);
      proj(P[i * 3] * jit, P[i * 3 + 1] * jit, P[i * 3 + 2] * jit, q);
      if (!q[3] || (focus.node && q[3] > 2.2)) { KEY[i] = 255; continue; }   // trop près de la caméra : pas de traînées
      const z = q[3] > 1.6 ? 0 : q[3] > 0.9 ? 1 : 2;               // proche, milieu, loin
      const tw = 0.6 + 0.4 * Math.sin(t * 0.003 + TW[i]);
      SX[i] = q[0]; SY[i] = q[1]; SS[i] = Math.min(7, SZ[i] * q[3] * 1.1);
      KEY[i] = z && BR[i] * tw < 0.3 ? 255 : TINT[i] * 3 + z;
    }
    for (let key = 0; key < 12; key++) {
      ctx.fillStyle = rgba([0.85, 0.5, 0.22][key % 3] * dustA, styles[(key / 3) | 0]);
      for (let i = 0; i < N; i++) if (KEY[i] === key) ctx.fillRect(SX[i] - SS[i] / 2, SY[i] - SS[i] / 2, SS[i], SS[i]);
    }
    // aperçu des sous-catégories : autour de chaque domaine, un point par sous-partie (playlist, projet…).
    // Quand on plonge, ce sont CES points qui grandissent et deviennent les sphères de l'écosystème.
    for (const n of NODES) {
      const gs = groupsOf(n), pv = n.prev || (n.prev = []);
      pv.length = gs.length;
      if (!gs.length || !n.sk) continue;
      const isF = n === focus.node, a0 = isF ? 1 - galaxyG : lineA;
      const ux = -n.z, uz = n.x, ul = Math.hypot(ux, uz) || 1;          // base tangente au globe
      const t1 = [ux / ul, 0, uz / ul], t2 = [n.y * t1[2], n.z * t1[0] - n.x * t1[2], -n.y * t1[0]];
      gs.forEach((_, i) => {
        const a = (i / gs.length) * 6.283 + t * 0.0004, rr = 0.15;
        const x = n.x * 1.02 + (Math.cos(a) * t1[0] + Math.sin(a) * t2[0]) * rr;
        const y = n.y * 1.02 + (Math.cos(a) * t1[1] + Math.sin(a) * t2[1]) * rr;
        const z = n.z * 1.02 + (Math.cos(a) * t1[2] + Math.sin(a) * t2[2]) * rr;
        proj(x, y, z, q);
        pv[i] = q[3] ? [q[0], q[1], q[3]] : null;
        if (!q[3] || a0 < 0.02) return;
        const r = Math.min(6, 1.6 * q[3] * (1 + n.glow * 0.5));
        ctx.fillStyle = `rgba(${WHITE},${(n.sz < 0.2 ? 0.95 : 0.4) * a0})`;
        ctx.beginPath(); ctx.arc(q[0], q[1], r, 0, 6.283); ctx.fill();
      });
    }

    // nœuds : anneau + libellé
    ctx.font = `600 ${Math.max(11, R * 0.045) | 0}px "Segoe UI", system-ui, sans-serif`;
    ctx.textAlign = "center";
    for (const n of NODES) {
      if (!n.sk) continue;
      const front = n.sz < 0.2, rr = Math.min(R * 0.4, R * 0.045 * n.sk * (1 + n.glow * 0.6) / (F / (F + 0)) * 1);
      const na = lineA;
      if (na <= 0.01) continue;
      const ng = ctx.createRadialGradient(n.sx, n.sy, 0, n.sx, n.sy, rr * 3.5);
      ng.addColorStop(0, rgba(((front ? 0.5 : 0.2) + n.glow * 0.5) * na)); ng.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = ng; ctx.beginPath(); ctx.arc(n.sx, n.sy, rr * 3.5, 0, 6.283); ctx.fill();
      ctx.lineWidth = 2; ctx.strokeStyle = rgba((front ? 0.9 : 0.35) * na);
      ctx.beginPath(); ctx.arc(n.sx, n.sy, rr, 0, 6.283); ctx.stroke();
      if (front || n.glow > 0.2) {
        ctx.fillStyle = `rgba(${WHITE},${(front ? 0.85 : 0.4) * na})`; ctx.fillText(n.name, n.sx, n.sy + rr + R * 0.06);
        ctx.save(); ctx.font = `${Math.max(9, R * 0.03) | 0}px "Segoe UI", system-ui, sans-serif`;
        ctx.fillStyle = rgba((front ? 0.7 : 0.3) * na); ctx.fillText(n.sub, n.sx, n.sy + rr + R * 0.1); ctx.restore();
      }
    }

    // cœur lumineux : pulse avec la voix, respire en veille
    if (kk) {
      const pulse = (state === "idle" ? 0.75 + 0.25 * Math.sin(t * 0.0015) : 1) * globeA;
      const core = R * (0.14 + level * 0.08) * kk / (F / F);
      const cg = ctx.createRadialGradient(kx, ky, 0, kx, ky, core * 2.4);
      cg.addColorStop(0, `rgba(${WHITE},${0.95 * pulse})`);
      cg.addColorStop(0.18, rgba(0.9 * pulse, hot));
      cg.addColorStop(0.5, rgba(0.35 * pulse));
      cg.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = cg; ctx.beginPath(); ctx.arc(kx, ky, core * 2.4, 0, 6.283); ctx.fill();
      ctx.lineWidth = 1.5; ctx.strokeStyle = rgba(0.7 * globeA, hot);
      ctx.beginPath(); ctx.arc(kx, ky, R * 0.07 * kk, 0, 6.283); ctx.stroke();
      // filaments emmêlés autour du cœur, plus vifs quand il parle ou réfléchit
      ctx.lineWidth = 1.2; ctx.strokeStyle = rgba((0.3 + level * 0.3) * pulse, hot);
      for (const L of LOOPS) {
        const ang = L.a + t * L.sp;
        ctx.beginPath(); ctx.ellipse(kx, ky, core * L.rx, core * L.ry, ang, 0, L.len); ctx.stroke();
      }
    }
  }
  ctx.globalCompositeOperation = "lighter";
  // 2e niveau : après ~1,2 s dans la galaxie, la caméra entre dans l'écosystème (et en ressort avant le retour)
  let z2 = 0;
  if (focus.node && focus.group >= 0) {
    const h = ft - DIVE;
    z2 = h < 1200 ? 0 : h < 2300 ? ease((h - 1200) / 1100) : h < HOLD - 500 ? 1 : h < HOLD + 300 ? 1 - ease((h - HOLD + 500) / 800) : 0;
  }
  if (focus.node && galaxyG > 0) drawGalaxy(focus.node, galaxyG, z2, t, cx, cy, R);
  ctx.globalCompositeOperation = "source-over";
  document.documentElement.style.setProperty("--c", `${uiColor[0] | 0}, ${uiColor[1] | 0}, ${uiColor[2] | 0}`);
}
requestAnimationFrame(draw);

// ----------------------------------------------------------------- horloge
const JOURS = ["dimanche", "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi"];
const MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"];
function tick() {
  const d = new Date();
  $("#time").textContent = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  $("#date").textContent = `${JOURS[d.getDay()]} ${d.getDate()} ${MOIS[d.getMonth()]}`;
}
tick(); setInterval(tick, 5000);

// ----------------------------------------------------------------- sous-titres
const timers = {};
function show(id, text, ms) {
  const el = $(id); el.textContent = text; el.classList.add("show");
  clearTimeout(timers[id]); timers[id] = setTimeout(() => el.classList.remove("show"), ms);
}

function setState(s, detail) {
  state = s in LABELS ? s : "idle";
  $("#state").textContent = LABELS[state];
  $("#detail").textContent = state === "error" || state === "stopped" ? (detail || "") : "";
}

// pictogrammes météo (traits simples, couleur de l'écran)
const SUN = '<circle cx="32" cy="32" r="10"/><path d="M32 8v6M32 50v6M8 32h6M50 32h6M15 15l4 4M45 45l4 4M15 49l4-4M45 19l4-4"/>';
const CLOUD = (y = 0) => `<path d="M20 ${46 + y}h26a10 10 0 0 0 0-20a14 14 0 0 0-27-3a9 9 0 0 0 1 23z"/>`;
const ICON_SVG = {
  shirt: '<path d="M22 10l-12 7 5 9 5-3v29h24V23l5 3 5-9-12-7c-1 4-5 7-10 7s-9-3-10-7z"/>',
  sun: SUN,
  partly: '<circle cx="24" cy="22" r="8"/><path d="M24 6v4M8 22h4M12.7 10.7l2.8 2.8M35.3 10.7l-2.8 2.8"/>' + CLOUD(4),
  cloud: CLOUD(),
  fog: CLOUD(-6) + '<path d="M14 50h36M18 57h28"/>',
  rain: CLOUD(-6) + '<path d="M24 48l-3 8M33 48l-3 8M42 48l-3 8"/>',
  snow: CLOUD(-6) + '<path d="M24 50v6M21 53h6M38 50v6M35 53h6"/>',
  storm: CLOUD(-6) + '<path d="M34 44l-6 8h7l-5 9"/>',
  clock: '<circle cx="32" cy="32" r="22"/><path d="M32 18v14l9 6"/>',
  timer: '<circle cx="32" cy="36" r="20"/><path d="M32 36V24M26 8h12M32 8v8M48 18l3-3"/>',
  calendar: '<rect x="12" y="14" width="40" height="38" rx="3"/><path d="M12 24h40M22 8v10M42 8v10M20 33h6M30 33h6M40 33h4M20 42h6M30 42h6"/>',
  music: '<path d="M26 46V16l24-6v30"/><circle cx="20" cy="46" r="6"/><circle cx="44" cy="40" r="6"/>',
  volume: '<path d="M12 26h9l12-10v32L21 38h-9z"/><path d="M41 24a11 11 0 0 1 0 16M47 18a19 19 0 0 1 0 28"/>',
  app: '<rect x="10" y="12" width="44" height="34" rx="3"/><path d="M24 54h16M32 46v8M10 20h44"/>',
  folder: '<path d="M8 18h18l5 6h25v26H8z"/>',
  news: '<rect x="10" y="12" width="44" height="40" rx="2"/><path d="M18 22h28M18 30h12M18 38h12M18 46h28M36 30h10v8H36z"/>',
  search: '<circle cx="28" cy="28" r="14"/><path d="M38 38l14 14"/>',
  book: '<path d="M32 16c-6-4-14-4-22-2v34c8-2 16-2 22 2c6-4 14-4 22-2V14c-8-2-16-2-22 2zM32 16v34"/>',
  memory: '<path d="M24 12a10 10 0 0 0-10 10a9 9 0 0 0 0 18a10 10 0 0 0 18 6V14a10 10 0 0 0-8-2zM40 12a10 10 0 0 1 10 10a9 9 0 0 1 0 18a10 10 0 0 1-18 6"/>',
  task: '<rect x="12" y="10" width="40" height="44" rx="3"/><path d="M20 24l4 4 8-8M20 40l4 4 8-8M38 25h8M38 41h8"/>',
  ticket: '<path d="M8 20h48v8a5 5 0 0 0 0 10v8H8v-8a5 5 0 0 0 0-10z"/><path d="M40 20v26" stroke-dasharray="3 4"/>',
  code: '<path d="M22 20L10 32l12 12M42 20l12 12-12 12M36 14l-8 36"/>',
  question: '<circle cx="32" cy="32" r="22"/><path d="M25 26a7 7 0 1 1 9 7c-2 1-2 3-2 5"/><circle cx="32" cy="45" r="1"/>',
  info: '<circle cx="32" cy="32" r="22"/><path d="M32 29v14"/><circle cx="32" cy="21" r="1"/>',
  chart: '<path d="M8 54h48M8 54V10"/><path d="M12 46l12-12 9 7 17-20"/><circle cx="50" cy="21" r="2.5"/>',
};

// ----------------------------------------------------------------- fenêtre de la demande
// Entre en fondu, reste tant que Firmin parle puis encore quelques secondes ; une nouvelle demande la remplace.
// Les fenêtres « qui durent » (musique en cours, minuteur) reviennent dès qu'aucune fenêtre de demande n'est affichée.
const card = { until: 0, shown: null, key: "" };
const persisted = {};          // clé → fenêtre (music, timer:3…)
var lastVoice = 0;   // dernière fois qu'on a entendu sa voix (événement voice_level)
function fmtLeft(s) { s = Math.max(0, Math.round(s)); return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0"); }

function fillCard(ev, c = $("#card")) {
  c.querySelector(".ic").innerHTML = ICON_SVG[ev.icon] || "";
  const cv = c.querySelector(".cv");
  if (ev.cover) { cv.src = ev.cover; cv.classList.add("on"); c.querySelector(".ic").innerHTML = ""; }
  else { cv.removeAttribute("src"); cv.classList.remove("on"); }
  c.querySelector(".t > span:not(.eq)").textContent = ev.title || "";
  c.querySelector(".eq").classList.toggle("on", !!ev.playing);
  const v = c.querySelector(".v");
  v.textContent = ev.kind === "timer" && ev.until ? fmtLeft(ev.until - Date.now() / 1000) : (ev.value || "");
  v.classList.toggle("small", (v.textContent || "").length > 9);
  c.querySelector(".d").textContent = ev.detail || "";
  const ul = c.querySelector(".l"); ul.innerHTML = "";
  for (const it of (ev.items || []).filter(Boolean)) { const li = document.createElement("li"); li.textContent = it; ul.appendChild(li); }
  c.classList.toggle("wide", !!ev.wide);
  let sh = c.querySelector(".sh");                  // aperçu d'une app : captures en grand, façon téléphone
  c.classList.toggle("shots", !!(ev.shots || []).length);
  if ((ev.shots || []).length) {
    if (!sh) { sh = document.createElement("div"); sh.className = "sh"; c.insertBefore(sh, c.querySelector(".l")); }
    sh.innerHTML = "";
    for (const s of ev.shots.slice(0, 6)) {
      const f = document.createElement("figure"), im = document.createElement("img"), cap = document.createElement("figcaption");
      im.onerror = () => f.remove(); im.src = s.src; cap.textContent = s.caption || "";
      f.appendChild(im); f.appendChild(cap); sh.appendChild(f);
    }
  } else if (sh) sh.remove();
  let ph = c.querySelector(".ph");
  if ((ev.images || []).length) {
    if (!ph) { ph = document.createElement("div"); ph.className = "ph"; c.insertBefore(ph, ul); }
    ph.innerHTML = ""; for (const u of ev.images.slice(0, 6)) { const im = document.createElement("img"); im.onerror = () => im.remove(); im.src = u; ph.appendChild(im); }
  } else if (ph) ph.remove();
  drawChart(c, ev.chart);
  const bar = c.querySelector(".b"), pct = barValue(ev);
  bar.classList.toggle("on", pct !== null);
  bar.querySelector("i").style.width = pct !== null ? Math.round(pct * 100) + "%" : "0";
  c._ev = ev;
  if (c.id === "card") card.shown = ev;
  c.classList.add("show");
}

// Courbe du business dans la fenêtre : score (trait plein) et encaissé du mois (pointillés), sur 30/90 jours
function drawChart(c, ch) {
  let el = c.querySelector(".ch");
  let lg = c.querySelector(".lg");
  if (lg && !(ch && ch.legend)) lg.remove();
  if (!ch || !(ch.series || []).length) { if (el) el.remove(); return; }
  if (!el) { el = document.createElementNS("http://www.w3.org/2000/svg", "svg"); el.setAttribute("class", "ch");
    el.setAttribute("viewBox", "0 0 300 110"); el.setAttribute("preserveAspectRatio", "none"); c.insertBefore(el, c.querySelector(".b")); }
  const W = 300, H = 100, pad = 4;
  let html = `<line x1="0" y1="${H}" x2="${W}" y2="${H}" class="ax"/>`;
  ch.series.forEach((s, k) => {
    const v = s.values || []; if (!v.length) return;
    const mx = s.max || Math.max(1, ...v), n = Math.max(1, v.length - 1);
    const pts = v.map((y, i) => `${(i / n * (W - 2 * pad) + pad).toFixed(1)},${(H - (y / mx) * (H - 8)).toFixed(1)}`).join(" ");
    if (k === 0) html += `<polygon points="${pad},${H} ${pts} ${W - pad},${H}" class="ar"/>`;
    html += `<polyline points="${pts}" class="${k ? "s2" : "s1"}"/>`;
  });
  const lb = ch.labels || [];
  if (lb.length) html += `<text x="0" y="109">${lb[0]}</text><text x="${W}" y="109" text-anchor="end">${lb[lb.length - 1]}</text>`;
  el.innerHTML = html;
  if (ch.legend) {
    if (!lg) { lg = document.createElement("div"); lg.className = "lg"; el.after(lg); }
    lg.innerHTML = `<i></i>${ch.legend[0] || ""}<i class="s2"></i>${ch.legend[1] || ""}`;
  }
}

function barValue(ev) {
  if (typeof ev.bar === "number") return ev.bar;
  if (ev.kind === "timer" && ev.until && ev.total) return Math.max(0, Math.min(1, (ev.until - Date.now() / 1000) / ev.total));
  if (ev.duration_ms) {   // progression du morceau, avancée localement depuis la dernière lecture
    const ms = ev.progress_ms + (ev.playing && ev.at ? Date.now() - ev.at * 1000 : 0);
    return Math.max(0, Math.min(1, ms / ev.duration_ms));
  }
  return null;
}

function swapCard(ev, c = $("#card")) {
  if (c.classList.contains("show") && c._ev !== ev) { c.classList.remove("show"); setTimeout(() => fillCard(ev, c), 350); }
  else fillCard(ev, c);
}

// ----------------------------------------------------------------- une demande = UNE fenêtre (remplacée par la suivante)
function showCard(ev) {
  if (ev.cards) return showGroup(ev);
  clearGroup();
  card.until = performance.now() + (ev.seconds || 8) * 1000;
  swapCard(ev);
}

// ----------------------------------------------------------------- plusieurs sujets : fenêtres en cascade
// Chaque fenêtre arrive quand Firmin commence la phrase qui en parle (événement « spoken ») ; toutes partent
// ~5 s après sa dernière phrase, ou dès une nouvelle demande. Au plus 7 visibles : la plus ancienne s'efface.
const group = { cards: [], els: [], next: 0, t0: 0, lastSpoken: 0, done: 0 };
const spokenLog = [];          // dernières phrases dites (une fenêtre peut arriver juste après sa phrase)
const MAX_STACK = 7;
const normCue = (t) => (t || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, " ").trim();

function showGroup(ev) {
  clearGroup(true);
  const c = $("#card"); c.classList.remove("show"); card.shown = null; card.until = 0;
  group.cards = ev.cards || []; group.els = []; group.next = 0; group.t0 = performance.now(); group.done = 0;
  group.lastSpoken = performance.now();
  for (const s of spokenLog) if (performance.now() - s.t < 8000) revealFor(s.text);
  if (group.next === 0) revealNext();       // la 1re (« Voici le point ») tout de suite
}

function layoutStack() {
  const live = group.els.filter((e) => !e._gone);
  const n = live.length;
  live.forEach((e, i) => {
    const age = n - 1 - i;                  // 0 = la plus récente
    e.style.top = (6 + i * 11.4) + "vh";
    e.style.right = (2.5 + age * 0.9) + "vw";
    e.style.zIndex = String(10 + i);
    e.style.opacity = age === 0 ? "1" : String(Math.max(0.55, 0.9 - age * 0.08));
  });
}

function revealNext() {
  if (group.next >= group.cards.length) return;
  const ev = group.cards[group.next++];
  const el = $("#card").cloneNode(true);
  el.id = ""; el.classList.add("stack"); el.classList.remove("show");
  document.body.appendChild(el);
  group.els.push(el);
  const live = group.els.filter((e) => !e._gone);
  if (live.length > MAX_STACK) { const old = live[0]; old._gone = true; old.classList.remove("show"); setTimeout(() => old.remove(), 600); }
  requestAnimationFrame(() => { fillCard(ev, el); layoutStack(); });
  // une fenêtre sans phrase à elle suit la précédente
  if (group.next < group.cards.length && !normCue(group.cards[group.next].cue)) setTimeout(revealNext, 700);
}

function revealFor(text) {
  const said = normCue(text);
  if (!said || !group.cards.length) return;
  for (let k = group.next; k < group.cards.length; k++) {
    const cue = normCue(group.cards[k].cue);
    if (cue && (said.includes(cue.slice(0, 28)) || cue.includes(said.slice(0, 28)))) {
      while (group.next <= k) revealNext();
      group.lastSpoken = performance.now();
      return;
    }
  }
}

function clearGroup(now) {
  for (const el of group.els) { el.classList.remove("show"); setTimeout(() => el.remove(), now ? 50 : 600); }
  group.cards = []; group.els = []; group.next = 0;
}

function topPersisted() {               // musique d'abord, sinon le minuteur qui finit le plus tôt
  if (persisted.music) return ["music", persisted.music];
  const ts = Object.entries(persisted).sort((a, b) => (a[1].until || 9e12) - (b[1].until || 9e12));
  return ts[0] || ["", null];
}

// ----------------------------------------------------------------- musique / minuteur : leur propre place (à gauche)
function setPersist(key, c) {
  if (c) persisted[key] = c; else delete persisted[key];
  const [k, p] = topPersisted(), pc = $("#pcard");
  if (!p) { card.key = ""; pc.classList.remove("show"); pc._ev = null; return; }
  if (k !== card.key || pc._ev !== p) { card.key = k; swapCard(p, pc); }
}

setInterval(() => {
  const c = $("#card");
  const now = performance.now();
  const talking = state === "speaking" || state === "thinking" || state === "working" || now - lastVoice < 1000;
  if (c.classList.contains("show")) {
    // tant qu'il parle (ou réfléchit encore), la fenêtre de la demande reste ; elle part ~8 s après sa dernière phrase
    if (talking) card.until = Math.max(card.until, now + 8000);
    if (now > card.until) { c.classList.remove("show"); card.shown = null; }
  }
  if (group.cards.length) {
    if (talking) group.lastSpoken = Math.max(group.lastSpoken, now);
    // sans voix (écran seul, réponse écrite) : une fenêtre toutes les 2,5 s
    if (!talking && group.next < group.cards.length && now - group.lastSpoken > 2500) { revealNext(); group.lastSpoken = now; }
    else if (group.next >= group.cards.length && !talking && now - group.lastSpoken > 5000) clearGroup();
  }
  for (const el of [$("#pcard"), ...group.els]) {      // compte à rebours et barre de progression qui avancent
    const ev = el._ev;
    if (!ev || !el.classList.contains("show")) continue;
    if (ev.kind === "timer" && ev.until) el.querySelector(".v").textContent = fmtLeft(ev.until - Date.now() / 1000);
    const pct = barValue(ev);
    if (pct !== null) el.querySelector(".b i").style.width = Math.round(pct * 100) + "%";
  }
}, 500);

function handle(ev) {
  switch (ev.type) {
    case "hello":
      // 16/12 : l'écran restait ouvert d'un démarrage à l'autre avec l'ancien code (fenêtre courbe absente) :
      // si le code a changé depuis l'ouverture de la page, on la recharge
      if (ev.build && window.HUD_BUILD && ev.build !== window.HUD_BUILD) { location.reload(); return; }
      if (ev.build) window.HUD_BUILD = window.HUD_BUILD || ev.build;
      setState(ev.state, ev.detail);
      for (const k of Object.keys(persisted)) delete persisted[k];
      for (const [k, c] of Object.entries(ev.persist || {})) setPersist(k, c);
      break;
    case "persist": setPersist(ev.key, ev.card); break;
    case "clear_cards": clearGroup(true); $("#card").classList.remove("show"); card.shown = null; card.until = 0; break;
    case "health": {
      const sc = Math.max(0, Math.min(100, Number(ev.score) || 0)), tr = Number(ev.trend) || 0;
      vitalTarget = sc <= 0 ? 0.12 : 0.35 + 0.65 * sc / 100 + (tr > 0 ? 0.08 : tr < 0 ? -0.08 : 0);
      vitalTarget = Math.max(0.12, Math.min(1, vitalTarget));
      vitalTempo = tr > 0 ? 1.15 : tr < 0 ? 0.8 : 1;
      break;
    }
    case "ambiance": ambiance = ev.color ? { color: ev.color, tempo: ev.tempo || 1 } : null; break;
    case "state": setState(ev.state, ev.detail); break;
    case "audio_level": micLevel = Math.max(micLevel, ev.level || 0); break;
    case "voice_level": voiceLevel = Math.max(voiceLevel, ev.level || 0); lastVoice = performance.now(); break;
    case "tool": if (ev.name) flashTool(ev.name, ev.args); break;
    case "message": for (const c of (ev.meta?.tool_calls || [])) flashTool(c.name, c.args); break;
    case "display": showCard(ev); break;
    case "spoken":
      spokenLog.push({ text: ev.text, t: performance.now() }); if (spokenLog.length > 12) spokenLog.shift();
      revealFor(ev.text); break;
    case "transcript": if (group.cards.length) clearGroup(); focusCore(); show("#you", "« " + ev.text + " »", 9000); break;
    case "say": {
      // phrases d'une même réponse : on les enchaîne tant qu'il parle, sinon on repart à zéro
      const el = $("#say"), cont = el.classList.contains("show") && performance.now() - (el._t || 0) < 6000;
      let text = cont ? el.textContent + " " + ev.text : ev.text;
      if (text.length > 220) text = "…" + text.slice(-200);
      el._t = performance.now();
      show("#say", text, 12000);
      break;
    }
  }
}

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?token=${encodeURIComponent(TOKEN)}`);
  ws.onmessage = (e) => { try { handle(JSON.parse(e.data)); } catch (_) {} };
  ws.onclose = () => {
    setState("error", "Connexion perdue, reconnexion…");
    // Firmin redémarré : nouvelle clé de session, on recharge la page dès qu'il répond
    fetch(MOBILE ? location.pathname : "/hud", { cache: "no-store" }).then(r => r.text()).then(html => {
      if (!html.includes(TOKEN)) location.reload(); else setTimeout(connect, 2000);
    }).catch(() => setTimeout(connect, 2000));
  };
}
connect();

// L'écran Firmin ne se met pas en veille tant que la page est affichée (redemandé quand elle redevient visible)
let wakeLock = null;
async function keepScreenOn() {
  try { if (navigator.wakeLock && document.visibilityState === "visible" && !wakeLock) {
    wakeLock = await navigator.wakeLock.request("screen");
    wakeLock.addEventListener("release", () => { wakeLock = null; });
  } } catch (_) { wakeLock = null; }
}
if (!MOBILE) document.addEventListener("visibilitychange", keepScreenOn);
if (!MOBILE) keepScreenOn();
setInterval(keepScreenOn, 60000);

// double-clic : plein écran (si la page n'a pas été ouverte en mode kiosque)
addEventListener("dblclick", () => {
  if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen().catch(() => {});
});
