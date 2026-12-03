/* Operator Development HUD - live shell.
 *
 * Visual design ported from the approved sci-fi HUD mockup (see project
 * docs: "Operator Workspace HUD Mockup: Handoff"). Unlike that mockup, this
 * reads real data every load from GET /operator/hud/data (one fetch,
 * assembled server-side by modules/operator_hud.py out of each hub's own
 * real getter - never a second, hand-maintained copy of the data), and the
 * actions that save (Execution, Flights, Challenges logging) really save,
 * via the same POST endpoints each hub's own existing page already used.
 *
 * Every hub's primary actions now live inside this shell - nothing routes
 * out to a separately-styled standalone page. Journal's "new entry" is a
 * real <form> POST to /operator/journal/create (same as Tasks/Fitness
 * below); Learning's "Continue" opens a real in-hub notebook editor
 * (notes/reflection/evidence, save, mark-complete) against the same
 * /operator/learning/tracks/<id>/* endpoints the old notebook drawer used,
 * plus the Import Course/Reconcile Boot.dev/Progress Import admin forms.
 * Tasks and Fitness logging use real <form> submits (their backends expect
 * form-encoded POSTs + a redirect, not JSON); Journal and Learning's admin
 * forms now redirect the same way (see each module's _back() helper), which
 * is why they all land back in this shell afterward with a status in the URL.
 */
(function () {
"use strict";

var $ = function (id) { return document.getElementById(id); };
var fmt = function (n) { return Number(n || 0).toLocaleString("en-GB"); };
var esc = function (s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
    return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
  });
};
var root = $("root"), page = $("page"), mv = $("mv");
var DATA = null;
var DAY = null;

var ORDER = ["CON", "INT", "STR", "DEX", "DISC", "WILL", "SPIRIT"];

var toastT;
function toast(m) {
  var t = $("toast"); t.textContent = m; t.classList.add("on");
  clearTimeout(toastT); toastT = setTimeout(function () { t.classList.remove("on"); }, Math.max(2600, String(m).length * 70));
}

function titleFor(level) {
  return level >= 20 ? "Systems Architect" : level >= 10 ? "R&D Operator" : level >= 5 ? "Developing Operator" : "Initiate";
}

/* ---------- shared markup helpers (match operator_hud.css class names) ---------- */
function pn(title, right, body, cls) {
  return '<section class="pn ' + (cls || "") + '"><div class="bar-head"><span>' + esc(title) + '</span><span>' + (right || "") + '</span></div><div class="frame">' + body + '</div></section>';
}
function mini(p, l) {
  return '<div class="mini" style="--p:' + (p || 0) + '"><b' + (String(l).length > 3 ? ' style="font-size:10px"' : "") + '>' + esc(l) + '</b></div>';
}
function pb(p, warm) {
  return '<div class="pb' + (warm ? " warm" : "") + '"><i style="width:' + Math.max(0, Math.min(100, p || 0)) + '%"></i></div>';
}
function rowLeaf(l) {
  return '<div class="row dim">' + mini(l.progress_percentage, l.level) + "<b>" + esc(l.name) + "</b><small>" + fmt(l.xp) + " XP</small><span class=\"r\">" + (l.xp ? Math.round(l.progress_percentage || 0) + "%" : "-") + "</span></div>";
}
function setPage(cls, html) { page.className = "page " + (cls || ""); page.innerHTML = html; }
function empty(msg) { return '<div class="empty">' + esc(msg) + "</div>"; }

/* ---------- core rating ring (SVG) - ported near-verbatim from the approved mockup ---------- */
function polar(r, deg) { var a = deg * Math.PI / 180; return [60 + r * Math.cos(a), 60 + r * Math.sin(a)]; }
function arc(r, a0, a1) {
  var p0 = polar(r, a0), p1 = polar(r, a1);
  return "M" + p0[0].toFixed(2) + " " + p0[1].toFixed(2) + "A" + r + " " + r + " 0 " + ((a1 - a0) > 180 ? 1 : 0) + " 1 " + p1[0].toFixed(2) + " " + p1[1].toFixed(2);
}
function statMap() {
  var ov = (DATA && DATA.overview) || {};
  var byName = {};
  // overview.main_stats carries levels but no XP; analytics has XP per stat.
  var an = ((DATA && DATA.analytics) || {}).stats || {};
  (ov.main_stats || []).forEach(function (s) {
    var copy = {}; Object.keys(s).forEach(function (k) { copy[k] = s[k]; });
    if (copy.xp == null && an[s.name]) copy.xp = an[s.name].xp || 0;
    byName[s.name] = copy;
  });
  return byName;
}
function bestStat() {
  var m = statMap(), best = ORDER[0], bv = -1;
  ORDER.forEach(function (k) { var v = (m[k] && m[k].average_level) || 0; if (v > bv) { bv = v; best = k; } });
  return best;
}
function coreSvg(size) {
  var ov = (DATA && DATA.overview) || {};
  var m = statMap(), best = bestStat();
  var seg = 360 / 7, s = "";
  ORDER.forEach(function (k, i) {
    var avg = (m[k] && m[k].average_level) || 0;
    var a0 = -90 + i * seg + 3, a1 = a0 + seg - 6;
    var f = avg - Math.floor(avg), near = f >= 0.85;
    s += '<path d="' + arc(46, a0, a1) + '" fill="none" stroke="rgba(255,255,255,.12)" stroke-width="7"/>';
    if (f > 0) s += '<path class="' + (near ? "near" : "") + '" d="' + arc(46, a0, a0 + (a1 - a0) * Math.max(f, 0.06)) + '" fill="none" stroke="' + (k === best ? "#ffcf5c" : "#70ffb4") + '" stroke-width="7"/>';
  });
  var hex = [0, 1, 2, 3, 4, 5].map(function (i) { var p = polar(31, -90 + i * 60); return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ");
  var small = size < 80;
  var overall = (ov.overall || 0).toFixed(2);
  return '<svg class="core" viewBox="-6 -6 132 132" width="' + size + '" height="' + size + '" role="img" aria-label="Overall rating ' + overall + '. Open analytics." data-go="progress/stats">'
    + '<g class="spin"><circle cx="60" cy="60" r="57" fill="none" stroke="rgba(112,255,180,.5)" stroke-width="1.5" stroke-dasharray="1 5.5"/></g>'
    + '<circle cx="60" cy="60" r="38" fill="rgba(8,16,13,.85)"/>' + s
    + '<polygon class="hex" points="' + hex + '" fill="rgba(112,255,180,.06)" stroke="rgba(112,255,180,.55)" stroke-width="1.5"/>'
    + '<text class="num" x="60" y="' + (small ? 69 : 65) + '" text-anchor="middle" style="font-size:' + (small ? "30px" : "25px") + '">' + overall + "</text>"
    + (small ? "" : '<text class="lab" x="60" y="79" text-anchor="middle">OVERALL</text>') + "</svg>";
}

document.addEventListener("click", function (e) {
  if (!e.target.closest) return;
  // links that open the Library on one course (home TODAY, LEARN hub)
  var st = e.target.closest("[data-seltrack]");
  if (st) { learningState.selTrack = st.getAttribute("data-seltrack"); learningState.flashTrack = learningState.selTrack; }
  var c = e.target.closest("[data-go]");
  if (c) location.hash = c.getAttribute("data-go");
});

/* ---------- structure: one home and three wings, each a hub with rooms.
 * Route shape: #overview | #<wing> | #<wing>/<room>[/<extra>]
 * e.g. #learn, #learn/library, #learn/concepts/python, #progress/tree/INT.
 * The old flat hub names (#learning, #tasks, #tree/INT, #skill/python...)
 * still work: LEGACY_ROUTES rewrites them, so old links, server redirects
 * and bookmarks land in the right room. ---------- */
var WINGS = [
  { key: "learn", label: "LEARN", rooms: [["library", "LIBRARY"], ["concepts", "CONCEPT MAP"], ["notebook", "NOTEBOOK"], ["import", "IMPORT & SYNC"]] },
  { key: "train", label: "TRAIN", rooms: [["ops", "DAILY OPS"], ["projects", "PROJECTS"], ["flights", "FLIGHT DECK"], ["gym", "GYM"], ["journal", "JOURNAL"]] },
  { key: "progress", label: "PROGRESS", rooms: [["tree", "SKILL TREE"], ["stats", "STATS"], ["achievements", "ACHIEVEMENTS"], ["challenges", "CHALLENGES"]] }
];
var WING_BY_KEY = {};
WINGS.forEach(function (w) { WING_BY_KEY[w.key] = w; });
var LEGACY_ROUTES = {
  learning: "learn/library", execution: "train/projects", flights: "train/flights", tasks: "train/ops",
  fitness: "train/gym", journal: "train/journal", analytics: "progress/stats",
  achievements: "progress/achievements", challenges: "progress/challenges", tree: "progress/tree", skill: "learn/concepts"
};
// Rooms reuse the styling of the hub view they grew out of (CSS keys off data-view).
var ROOM_VIEW = {
  "learn/library": "learning", "learn/concepts": "learning", "learn/notebook": "learning", "learn/import": "learning",
  "train/ops": "tasks", "train/projects": "execution", "train/flights": "flights", "train/gym": "fitness", "train/journal": "journal",
  "progress/tree": "tree", "progress/stats": "analytics", "progress/achievements": "achievements", "progress/challenges": "challenges"
};
// Analytics reports XP per hub; each hub's XP is logged in one room.
var HUB_ROUTE = { learning: "learn/library", tasks: "train/ops", execution: "train/projects", flights: "train/flights", fitness: "train/gym", journal: "train/journal" };
function hubHref(key) { return "#" + (HUB_ROUTE[key] || "overview"); }
function roomLabel(wing, room) {
  var w = WING_BY_KEY[wing];
  var r = w ? w.rooms.filter(function (x) { return x[0] === room; })[0] : null;
  return r ? r[1] : String(room || "").toUpperCase();
}
var RT = { wing: null, room: null, extra: [], crumbExtra: null };  // the route being shown

/* ---------- chrome: wing nav, breadcrumb, room strip, level badge ---------- */
function renderCrumb() {
  // Each part carries a class so narrow screens can drop the front of the
  // trail (the wing tabs already show where you are) and keep the room name.
  var segs = [["c-root", '<a href="/">ZERO COMMAND</a>'], ["c-root", '<a href="#overview">OPERATOR</a>']];
  if (RT.wing) segs.push(["c-wing", '<a href="#' + RT.wing + '">' + WING_BY_KEY[RT.wing].label + '</a>']);
  if (RT.room) segs.push(["c-room", '<a href="#' + RT.wing + '/' + RT.room + '">' + esc(roomLabel(RT.wing, RT.room)) + '</a>']);
  if (RT.crumbExtra) segs.push(["c-extra", '<span>' + esc(RT.crumbExtra) + '</span>']);
  var last = segs.length - 1;
  $("crumb").innerHTML = segs.map(function (sg, i) {
    return i === last ? '<b class="' + sg[0] + '">' + sg[1] + '</b>' : '<span class="' + sg[0] + '">' + sg[1] + ' / </span>';
  }).join("");
}
function setCrumbExtra(label) { RT.crumbExtra = label; renderCrumb(); }
function renderChrome() {
  var ov = (DATA && DATA.overview) || {};
  $("ring").innerHTML = '<a class="wtab' + (!RT.wing ? " on" : "") + '" href="#overview">HOME</a>'
    + WINGS.map(function (w) {
      return '<a class="wtab w-' + w.key + (RT.wing === w.key ? " on" : "") + '" href="#' + w.key + '"><i aria-hidden="true"></i>' + w.label + '</a>';
    }).join("");
  var w = RT.wing ? WING_BY_KEY[RT.wing] : null;
  $("rooms").innerHTML = w
    ? '<a href="#' + w.key + '"' + (!RT.room ? ' class="on"' : "") + '>HUB</a>' + w.rooms.map(function (r, i) {
      return '<a href="#' + w.key + '/' + r[0] + '"' + (RT.room === r[0] ? ' class="on"' : "") + '>' + (i < 9 ? "0" : "") + (i + 1) + " " + esc(r[1]) + '</a>';
    }).join("")
    : "";
  $("minicore").innerHTML = coreSvg(48);
  $("minisub").textContent = titleFor(ov.operator_level || 0);
  $("badgelv").textContent = ov.operator_level || 0;
  $("badgetitle").textContent = titleFor(ov.operator_level || 0).toUpperCase();
  renderCrumb();
}

/* ---------- overview ---------- */
var detOpen = null;
function closeDet() {
  $("detail").classList.remove("open"); detOpen = null;
  [].forEach.call(document.querySelectorAll(".skill,.a"), function (b) { b.classList.remove("sel"); });
}
function treeLeafTops(stat, limit) {
  var node = ((DATA.overview || {}).tree || {})[stat];
  var out = [];
  (function walk(n, path) {
    if (!n || typeof n !== "object") return;
    var kids = n.children || {};
    var hasKids = Object.keys(kids).length > 0;
    if (!hasKids && (n.xp || n.level)) {
      out.push({ name: path[path.length - 1] || stat, xp: n.xp || 0, level: n.level || 0, progress: n.level_progress || 0 });
    }
    Object.keys(kids).forEach(function (name) { walk(kids[name], path.concat(name)); });
  })(node, [stat]);
  out.sort(function (a, b) { return b.xp - a.xp; });
  return out.slice(0, limit || 5);
}
function treeCategories(stat) {
  var node = ((DATA.overview || {}).tree || {})[stat] || {};
  var kids = node.children || {};
  return Object.keys(kids).map(function (name) {
    var c = kids[name] || {};
    return { name: name, avg: c.average_level || 0, xp: sumXp(c) };
  }).sort(function (a, b) { return b.xp - a.xp; });
}
function sumXp(node) {
  if (!node || typeof node !== "object") return 0;
  var kids = node.children;
  if (!kids || !Object.keys(kids).length) return node.xp || 0;
  var total = 0;
  Object.keys(kids).forEach(function (k) { total += sumXp(kids[k]); });
  return total;
}
function openStat(k) {
  detOpen = { type: "stat", k: k };
  [].forEach.call(document.querySelectorAll(".skill"), function (b) { b.classList.remove("sel"); });
  [].forEach.call(document.querySelectorAll(".a"), function (b) { b.classList.toggle("sel", b.dataset.stat === k); });
  var m = statMap()[k] || { average_level: 0, child_count: 0, xp: 0 };
  var avg = m.average_level || 0, fr = avg - Math.floor(avg);
  var cats = treeCategories(k);
  var tops = treeLeafTops(k, 5);
  var det = $("detail");
  det.innerHTML = '<header><div><h2>' + k + '</h2><div class="path">ATTRIBUTE</div></div><button class="x" id="cx" type="button" aria-label="Close">x</button></header>'
    + '<div><div class="dl"><span>OVR <b>' + avg.toFixed(2) + '</b></span></div><div class="pb" style="margin:6px 0"><i style="width:' + Math.round(fr * 100) + '%"></i></div><div class="dl"><span>progress to ' + (Math.floor(avg) + 1) + '.00</span><span>' + Math.round(fr * 100) + '%</span></div></div>'
    + '<div class="dl"><span>CATEGORIES</span><span>' + cats.length + '</span></div>'
    + '<div class="clist" style="flex:none;max-height:34%">' + cats.map(function (c) {
        return '<div class="c' + (c.xp ? "" : " zero") + '"><span>' + esc(c.name) + '</span><em>' + c.avg.toFixed(2) + ' / ' + fmt(c.xp) + ' XP</em><div class="pb"><i style="width:' + Math.round((c.avg - Math.floor(c.avg)) * 100) + '%"></i></div></div>';
      }).join("") + '</div>'
    + '<div class="dl"><span>TOP SKILLS</span><span>' + tops.length + '</span></div>'
    + '<div class="clist">' + (tops.length ? tops.map(function (x) {
        return '<div class="c"><span>' + esc(x.name) + '</span><em>L' + x.level + ' / ' + fmt(x.xp) + ' XP</em><div class="pb"><i style="width:' + Math.round(x.progress) + '%"></i></div></div>';
      }).join("") : "<p>No XP in this attribute yet.</p>") + '</div>'
    + '<a class="btn main" href="#progress/tree/' + k + '"><span>OPEN IN SKILL TREE</span><small>full page</small></a>';
  det.classList.add("open"); $("cx").onclick = closeDet;
}
function openSkill(cap) {
  detOpen = { type: "skill", slug: cap.slug };
  [].forEach.call(document.querySelectorAll(".a"), function (b) { b.classList.remove("sel"); });
  [].forEach.call(document.querySelectorAll(".skill"), function (b) { b.classList.toggle("sel", b.dataset.slug === cap.slug); });
  var slugs = (DATA.overview || {}).capability_slugs || {};
  var capId = Object.keys(slugs).filter(function (id) { return slugs[id] === cap.slug; })[0];
  var concepts = ((DATA.overview || {}).concepts_by_capability || {})[capId] || [];
  var sorted = concepts.slice().sort(function (a, b) { return b.xp - a.xp; });
  var topXp = sorted.length ? Math.max(1, sorted[0].xp) : 1;
  var det = $("detail");
  det.innerHTML = '<header><div><h2>' + esc(cap.name.toUpperCase()) + '</h2><div class="path">LEVEL ' + cap.level + '</div></div><button class="x" id="cx" type="button" aria-label="Close">x</button></header>'
    + (cap.description ? "<p>" + esc(cap.description) + "</p>" : "")
    + '<div class="dl"><span>XP <b>' + fmt(cap.xp) + '</b></span><span>' + (cap.coverage || 0) + '% mapped</span></div>'
    + '<div class="pb" style="margin:6px 0"><i style="width:' + Math.round(cap.coverage || 0) + '%"></i></div>'
    + '<div class="dl"><span>CONCEPTS</span><span>' + sorted.length + '</span></div>'
    + '<div class="clist">' + (sorted.length ? sorted.map(function (c) {
        return '<div class="c' + (c.xp ? "" : " zero") + '"><span>' + esc(c.name) + '</span><em>L' + c.level + ' / ' + fmt(c.xp) + ' XP</em><div class="pb"><i style="width:' + Math.round((c.xp / topXp) * 100) + '%"></i></div></div>';
      }).join("") : "<p>No concept map for this capability yet.</p>") + '</div>'
    + '<a class="btn main" href="#learn/concepts/' + encodeURIComponent(cap.slug) + '"><span>OPEN SKILL PAGE</span><small>full page</small></a>';
  det.classList.add("open"); $("cx").onclick = closeDet;
}
function renderOverview() {
  var ov = DATA.overview || {};
  if (ov.overview_error || !DATA.overview) {
    $("stats").innerHTML = empty((DATA.overview_error) || "Overview data unavailable.");
    $("skills").innerHTML = ""; $("trio").innerHTML = ""; $("today").innerHTML = ""; $("wingbtns").innerHTML = "";
    $("lv").textContent = "-"; $("rtitle").textContent = ""; $("xp").innerHTML = ""; $("chip").textContent = "";
    $("bigcore").innerHTML = coreSvg(96);
    return;
  }
  var m = statMap(), best = bestStat();
  $("stats").innerHTML = ORDER.map(function (k) {
    var s = m[k] || { average_level: 0, xp: 0 };
    var frac = s.average_level - Math.floor(s.average_level), near = frac >= 0.85;
    return '<button type="button" class="a' + (k === best ? " top1" : "") + (near ? " near" : "") + '" data-stat="' + k + '" aria-label="' + k + ' summary"><span>' + k + "</span><b>" + s.average_level.toFixed(2) + "</b><i><u style=\"width:" + Math.round(frac * 100) + '%"></u></i><small>' + fmt(s.xp) + " XP</small></button>";
  }).join("");
  var skills = (ov.featured_capabilities || []).slice().sort(function (a, b) { return b.xp - a.xp; }).slice(0, 4);
  $("trio").innerHTML = "<span>" + fmt(ov.total_xp) + "<small>XP</small></span><span>" + fmt(ov.competency_count) + "<small>COMP</small></span><span>" + skills.length + "<small>ACTIVE</small></span>";
  $("chip").textContent = titleFor(ov.operator_level || 0);
  $("bigcore").innerHTML = coreSvg(96);
  $("skills").innerHTML = skills.map(function (s, i) {
    return '<button class="skill' + (s.coverage >= 85 ? " near" : "") + '" data-slug="' + esc(s.slug) + '" type="button" aria-label="' + esc(s.name) + ' level ' + s.level + '"><div class="ringp" style="--p:' + (s.coverage || 0) + '"><b>' + s.level + '</b></div><span>' + esc(s.name.toUpperCase()) + '</span></button>';
  }).join("") || empty("No active capabilities yet.");
  $("stats").onclick = function (e) {
    var b = e.target.closest(".a"); if (!b) return;
    (detOpen && detOpen.type === "stat" && detOpen.k === b.dataset.stat) ? closeDet() : openStat(b.dataset.stat);
  };
  $("skills").onclick = function (e) {
    var b = e.target.closest(".skill"); if (!b) return;
    var cap = skills.filter(function (s) { return s.slug === b.dataset.slug; })[0];
    if (!cap) return;
    (detOpen && detOpen.type === "skill" && detOpen.slug === cap.slug) ? closeDet() : openSkill(cap);
  };
  $("lv").textContent = ov.operator_level || 0;
  $("rtitle").textContent = titleFor(ov.operator_level || 0).toUpperCase();
  var into = Math.max(0, (ov.next_level_xp || 0) - (ov.xp_to_next_level || 0));
  $("xp").innerHTML = '<div class="rw"><span>XP</span><span>' + fmt(ov.total_xp) + ' total</span></div><div class="progress"><i style="width:' + (ov.level_progress || 0) + '%"></i></div><div class="rw"><span>' + fmt(ov.xp_to_next_level) + ' to level ' + ((ov.operator_level || 0) + 1) + '</span><span>' + Math.round(ov.level_progress || 0) + '%</span></div>';
  renderToday();
}

/* ---------- execution ---------- */
var execPick = null;
function execCatalogSelect() {
  var ex = DATA.execution || {};
  var statSel = $("ex-stat"), catSel = $("ex-cat"), subSel = $("ex-sub"), capSel = $("ex-cap");
  function stats() { return ex.catalog || []; }
  function cats(stat) { return stats().filter(function (c) { return c.stat === stat; }); }
  function fillStat() {
    var uniq = [].concat.apply([], stats().map(function (c) { return [c.stat]; })).filter(function (v, i, a) { return a.indexOf(v) === i; });
    statSel.innerHTML = uniq.map(function (s) { return '<option value="' + s + '">' + s + '</option>'; }).join("");
    fillCat();
  }
  function fillCat() {
    var opts = cats(statSel.value);
    catSel.innerHTML = opts.map(function (c) { return '<option value="' + esc(c.category) + '">' + esc(c.category) + '</option>'; }).join("");
    fillSub();
  }
  function fillSub() {
    var c = cats(statSel.value).filter(function (c) { return c.category === catSel.value; })[0];
    var subs = c ? Object.keys(c.subcategories) : [];
    subSel.innerHTML = subs.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join("");
    fillCap();
  }
  function fillCap() {
    var c = cats(statSel.value).filter(function (c) { return c.category === catSel.value; })[0];
    var caps = (c && c.subcategories[subSel.value]) || [];
    capSel.innerHTML = caps.map(function (cp) { return '<option value="' + esc(cp.name) + '">' + esc(cp.name) + " (L" + cp.level + ")</option>"; }).join("");
  }
  statSel.onchange = fillCat; catSel.onchange = fillSub; subSel.onchange = fillCap;
  fillStat();
  return { statSel: statSel, catSel: catSel, subSel: subSel, capSel: capSel };
}
function renderExecution() {
  var ex = DATA.execution;
  if (!ex) { setPage("g1", pn("EXECUTION", "", empty(DATA.execution_error || "Execution data unavailable."))); return; }
  var picks = [];
  var recordsHtml = (ex.records || []).slice(0, 12).map(function (r) {
    return '<div class="row dim"><span class="tag ' + (r.activity_type === "experiment" ? "sim" : "ok") + '" style="grid-row:1/3">' + esc((r.activity_type || "").toUpperCase()) + '</span><b>' + esc(r.title || "") + '</b><small>' + esc(r.scope || "") + ' / ' + fmt(r.xp_total || r.total_xp || 0) + ' XP</small></div>';
  }).join("") || empty("No execution records yet.");
  setPage("g21",
    pn("LOG PROJECT / EXPERIMENT", "", '<div class="two"><label class="f">TITLE<input id="ex-title" type="text" placeholder="What did you build?"></label><label class="f">TYPE<select id="ex-type"><option value="project">Project</option><option value="experiment">Experiment</option></select></label></div>'
      + '<div class="two"><label class="f">SCOPE<select id="ex-scope">' + Object.keys(ex.xp_by_scope || {}).sort(function (a, b) { return ex.xp_by_scope[a] - ex.xp_by_scope[b]; }).map(function (s) { return '<option value="' + s + '"' + (s === "medium" ? " selected" : "") + '>' + s.toUpperCase() + " (" + ex.xp_by_scope[s] + " XP)</option>"; }).join("") + '</select></label><div></div></div>'
      + '<div class="sec">CAPABILITY</div><div class="two"><label class="f">STAT<select id="ex-stat"></select></label><label class="f">CATEGORY<select id="ex-cat"></select></label></div>'
      + '<div class="two"><label class="f">SUBCATEGORY<select id="ex-sub"></select></label><label class="f">CAPABILITY<select id="ex-cap"></select></label></div>'
      + '<button type="button" class="btn main" id="ex-submit"><span>LOG COMPLETION</span></button>')
    + pn("RECENT", "", '<div class="btns">' + recordsHtml + '</div>')
  );
  var sel = execCatalogSelect();
  $("ex-submit").onclick = function () {
    var body = {
      title: $("ex-title").value, activity_type: $("ex-type").value, scope: $("ex-scope").value,
      capabilities: [{ stat: sel.statSel.value, category: sel.catSel.value, subcategory: sel.subSel.value, capability: sel.capSel.value }],
    };
    postJSON("/operator/execution/api", body, "execution");
  };
}

/* ---------- flights ---------- */
function renderFlights() {
  var fl = DATA.flights;
  if (!fl) { setPage("g1", pn("FLIGHTS", "", empty(DATA.flights_error || "Flight data unavailable."))); return; }
  var subs = Object.keys(fl.catalog || {});
  var records = (fl.records || []).slice(0, 10).map(function (r) {
    return '<div class="row dim"><span class="tag ' + (r.kind === "simulated" ? "sim" : "ok") + '" style="grid-row:1/3">' + esc((r.kind || "").toUpperCase()) + '</span><b>' + esc(r.aircraft || "") + '</b><small>' + (r.duration_minutes || 0) + ' min / ' + fmt(r.xp_total || 0) + ' XP</small></div>';
  }).join("") || empty("No flights logged yet.");
  var platformRows = ["real", "simulated"].reduce(function (acc, k) {
    return acc.concat((fl.platforms && fl.platforms[k]) || []);
  }, []).map(function (p) {
    var flown = p.flights ? p.flights + " flight" + (p.flights === 1 ? "" : "s") + " logged / " + fmt(p.xp) + " XP" : "not logged yet";
    var waiting = p.clips_waiting ? " · " + p.clips_waiting + " clip" + (p.clips_waiting === 1 ? "" : "s") + " waiting" : "";
    return '<div class="row dim"><span class="tag ' + (p.kind === "simulated" ? "sim" : "ok") + '" style="grid-row:1/3">' + esc((p.kind || "").toUpperCase()) + '</span><b>' + esc(p.name) + '</b><small>' + esc(flown) + waiting + '</small></div>';
  }).join("") || empty("No aircraft folders found under Flights/ yet.");
  setPage("g21",
    pn("LOG FLIGHT", "", '<div class="two"><label class="f">KIND<select id="fl-kind"><option value="real">Real</option><option value="simulated">Simulated</option></select></label><label class="f">AIRCRAFT<select id="fl-aircraft"></select></label></div>'
      + '<div class="two"><label class="f">DATE<input id="fl-date" type="date" value="' + esc(fl.today || "") + '"></label><label class="f">DURATION (min)<input id="fl-dur" type="number" min="1" step="1" value="10"></label></div>'
      + '<div class="sec">CAPABILITY (Aviation)</div><div class="two"><label class="f">SUBCATEGORY<select id="fl-sub"></select></label><label class="f">CAPABILITY<select id="fl-cap"></select></label></div>'
      + '<label class="f">EVIDENCE FILE (optional)<input id="fl-evidence" list="fl-evidence-list" placeholder="filename in raw/"><datalist id="fl-evidence-list"></datalist></label>'
      + '<button type="button" class="btn main" id="fl-submit"><span>LOG FLIGHT</span><small>' + (fl.hourly_xp_rate || 0) + ' XP/hr</small></button>')
    + pn("RECENT", "", '<div class="btns">' + records + '</div>')
    + pn("PLATFORMS", "", '<div class="btns">' + platformRows + '</div>')
  );
  var kindSel = $("fl-kind"), acSel = $("fl-aircraft"), subSel = $("fl-sub"), capSel = $("fl-cap");
  function fillAircraft() {
    var list = (fl.aircraft && fl.aircraft[kindSel.value]) || [];
    acSel.innerHTML = list.map(function (a) { return '<option value="' + esc(a) + '">' + esc(a) + '</option>'; }).join("");
    fillEvidence();
  }
  function fillSub() {
    subSel.innerHTML = subs.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join("");
    fillCap();
  }
  function fillCap() {
    var caps = (fl.catalog && fl.catalog[subSel.value]) || [];
    capSel.innerHTML = caps.map(function (c) { return '<option value="' + esc(c.name) + '">' + esc(c.name) + " (L" + c.level + ")</option>"; }).join("");
  }
  function fillEvidence() {
    var k = kindSel.value, a = acSel.value;
    if (!a) { $("fl-evidence-list").innerHTML = ""; return; }
    fetch("/operator/flights/evidence-files?kind=" + encodeURIComponent(k) + "&aircraft=" + encodeURIComponent(a))
      .then(function (r) { return r.json(); })
      .then(function (d) { $("fl-evidence-list").innerHTML = (d.files || []).map(function (f) { return '<option value="' + esc(f) + '">'; }).join(""); })
      .catch(function () {});
  }
  kindSel.onchange = fillAircraft; acSel.onchange = fillEvidence;
  fillAircraft(); fillSub();
  $("fl-submit").onclick = function () {
    var body = {
      kind: kindSel.value, aircraft: acSel.value, date: $("fl-date").value,
      duration_minutes: Number($("fl-dur").value || 0),
      capabilities: [{ subcategory: subSel.value, capability: capSel.value }],
      evidence_filename: $("fl-evidence").value || "",
    };
    postJSON("/operator/flights/api", body, "flights");
  };
}

/* ---------- challenges ---------- */
function goalRow(g, withCancel) {
  var pct = g.percentage != null ? g.percentage : (g.progress_xp != null && g.target_xp ? Math.round((g.progress_xp / g.target_xp) * 100) : null);
  return '<div class="row dim"><span class="tag ' + (g.status === "completed" ? "ok" : g.status === "expired" ? "bad" : "") + '" style="grid-row:1/3">' + esc((g.status || "").toUpperCase()) + '</span><b>' + esc(g.title || g.scope_label || "") + '</b><small>' + (g.scope_label ? esc(g.scope_label) + " / " : "") + fmt(g.target_xp) + ' XP target' + (pct != null ? " / " + pct + "%" : "") + '</small>'
    + (withCancel && g.status === "active" ? '<button type="button" class="x" data-cancel="' + esc(g.id) + '" style="grid-row:1/3;align-self:center">x</button>' : '<span class="r"></span>') + '</div>';
}
function renderChallenges() {
  var ch = DATA.challenges;
  if (!ch) { setPage("g1", pn("CHALLENGES", "", empty(DATA.challenges_error || "Challenges data unavailable."))); return; }
  var active = (ch.active_goals || []).map(function (g) { return goalRow(g, true); }).join("") || empty("No active challenges.");
  var done = (ch.completed_goals || []).map(function (g) { return goalRow(g, false); }).join("") || empty("No completed challenges yet.");
  var suggestions = (ch.suggestions || []).map(function (s) {
    return '<button type="button" class="row" data-sugg=\'' + esc(JSON.stringify(s)) + '\'><b>' + esc(s.title || s.scope_label || s.stat || "") + '</b><small>' + fmt(s.target_xp || 50) + ' XP suggested</small><span class="r">+</span></button>';
  }).join("") || empty("No suggestions right now.");
  var catalog = ch.catalog || [];
  setPage("g21",
    pn("ACTIVE", active.length ? String((ch.active_goals || []).length) : "", '<div class="btns">' + active + '</div>', "sp2")
    + pn("NEW CHALLENGE", "", '<div class="two"><label class="f">SCOPE<select id="ch-scopetype"><option value="stat">Whole stat</option><option value="category">Category</option><option value="competency">Specific capability</option></select></label><label class="f">DURATION<select id="ch-dur">' + (ch.durations || []).map(function (d) { return '<option value="' + d + '">' + d + ' days</option>'; }).join("") + '</select></label></div>'
      + '<div class="two"><label class="f">STAT<select id="ch-stat">' + (ch.main_stats || []).map(function (s) { return '<option value="' + s + '">' + s + '</option>'; }).join("") + '</select></label><label class="f" id="ch-cat-wrap" style="display:none">CATEGORY<select id="ch-cat"></select></label></div>'
      + '<div class="two" id="ch-cap-wrap" style="display:none"><label class="f">SUBCATEGORY<select id="ch-sub"></select></label><label class="f">CAPABILITY<select id="ch-cap"></select></label></div>'
      + '<div class="two"><label class="f">TITLE (optional)<input id="ch-title" type="text"></label><label class="f">TARGET XP<input id="ch-xp" type="number" min="10" max="5000" value="50"></label></div>'
      + '<button type="button" class="btn main" id="ch-submit"><span>CREATE CHALLENGE</span></button>')
    + pn("SUGGESTED", "", '<div class="btns">' + suggestions + '</div>')
    + pn("COMPLETED", "", '<div class="btns">' + done + '</div>')
  );
  var scopeSel = $("ch-scopetype"), statSel = $("ch-stat"), catSel = $("ch-cat"), subSel = $("ch-sub"), capSel = $("ch-cap");
  var catWrap = $("ch-cat-wrap"), capWrap = $("ch-cap-wrap");
  function catsFor(stat) { return catalog.filter(function (c) { return c.stat === stat; }); }
  function fillCat() {
    catSel.innerHTML = catsFor(statSel.value).map(function (c) { return '<option value="' + esc(c.category) + '">' + esc(c.category) + '</option>'; }).join("");
    fillSub();
  }
  function fillSub() {
    var c = catsFor(statSel.value).filter(function (c) { return c.category === catSel.value; })[0];
    var subs = c ? Object.keys(c.subcategories) : [];
    subSel.innerHTML = subs.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join("");
    fillCap();
  }
  function fillCap() {
    var c = catsFor(statSel.value).filter(function (c) { return c.category === catSel.value; })[0];
    var caps = (c && c.subcategories[subSel.value]) || [];
    capSel.innerHTML = caps.map(function (name) { return '<option value="' + esc(name) + '">' + esc(name) + '</option>'; }).join("");
  }
  function updateVisibility() {
    var t = scopeSel.value;
    catWrap.style.display = (t === "category" || t === "competency") ? "" : "none";
    capWrap.style.display = (t === "competency") ? "" : "none";
  }
  scopeSel.onchange = updateVisibility;
  statSel.onchange = fillCat; catSel.onchange = fillSub; subSel.onchange = fillCap;
  fillCat(); updateVisibility();
  $("ch-submit").onclick = function () {
    var t = scopeSel.value, scope = { stat: statSel.value };
    if (t === "category" || t === "competency") scope.category = catSel.value;
    if (t === "competency") { scope.subcategory = subSel.value; scope.capability = capSel.value; }
    postJSON("/operator/challenges/api/create", {
      scope_type: t, scope: scope,
      target_xp: Number($("ch-xp").value || 50), duration_days: Number($("ch-dur").value || 7),
      title: $("ch-title").value, source: "self",
    }, "challenges");
  };
  page.onclick = function (e) {
    var cancel = e.target.closest("[data-cancel]");
    if (cancel) { postJSON("/operator/challenges/api/" + encodeURIComponent(cancel.dataset.cancel) + "/cancel", {}, "challenges"); return; }
    var sugg = e.target.closest("[data-sugg]");
    if (sugg) {
      try {
        var s = JSON.parse(sugg.dataset.sugg);
        postJSON("/operator/challenges/api/create", {
          scope_type: s.scope_type || "stat", scope: s.scope || { stat: s.stat },
          target_xp: s.target_xp || 50, duration_days: s.duration_days || 7,
          title: s.title || "", source: "suggested",
        }, "challenges");
      } catch (err) { /* ignore malformed suggestion */ }
    }
  };
}

/* ---------- tasks (real form submit, backend expects form-encoded) ---------- */
function renderTasks() {
  var tk = DATA.tasks;
  if (!tk) { setPage("g1", pn("TASKS", "", empty(DATA.tasks_error || "Tasks data unavailable."))); return; }
  var dayBtns = (tk.days || []).map(function (d) {
    return '<button type="button" data-day="' + d.key + '" class="' + (d.key === tk.active_day.key ? "on" : "") + '">' + d.label + '</button>';
  }).join("");
  var catalog = tk.catalog || [];
  var logRows = (tk.day_log || []).map(function (l) {
    var when = l.created_at ? new Date(l.created_at) : null;
    var whenTxt = when && !isNaN(when.getTime()) ? when.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "";
    return '<div class="row plain dim"><b>' + esc(l.capability || "") + '</b><small>' + (l.hours || 0) + 'h / ' + fmt(l.xp || 0) + ' XP</small><span class="r">' + esc(whenTxt) + '</span></div>';
  }).join("") || empty("Nothing logged on a " + (tk.active_day.label || "this day") + " yet.");
  setPage("g21",
    pn(tk.active_day.focus || "TASKS", "", '<div class="days" id="tk-days">' + dayBtns + '</div><p class="note" style="margin-top:8px">' + esc(tk.active_day.desc || "") + '</p>', "sp2")
    + pn("LOG SESSION", "", '<form method="post" action="/operator/tasks/log" id="tk-form">'
        + '<input type="hidden" name="day" value="' + esc(tk.active_day.key) + '">'
        + '<div class="two"><label class="f">STAT<select name="stat" id="tk-stat"></select></label><label class="f">CATEGORY<select name="category" id="tk-cat"></select></label></div>'
        + '<div class="two"><label class="f">SUBCATEGORY<select name="subcategory" id="tk-sub"></select></label><label class="f">CAPABILITY<select name="capability" id="tk-cap"></select></label></div>'
        + '<label class="f">HOURS<input name="hours" type="number" min="0.1" max="24" step="0.1" value="1"></label>'
        + '<button type="submit" class="btn main"><span>LOG SESSION</span></button></form>')
    + pn("RECENT " + String(tk.active_day.label || "").toUpperCase() + " SESSIONS", "", '<div class="btns">' + logRows + '</div>')
  );
  $("tk-days").onclick = function (e) {
    var b = e.target.closest("[data-day]"); if (!b) return;
    fetchData(b.dataset.day).then(function () { route(); });
  };
  var statSel = $("tk-stat"), catSel = $("tk-cat"), subSel = $("tk-sub"), capSel = $("tk-cap");
  function stats() { var u = []; catalog.forEach(function (c) { if (u.indexOf(c.stat) < 0) u.push(c.stat); }); return u; }
  function fillStat() { statSel.innerHTML = stats().map(function (s) { return '<option value="' + s + '">' + s + '</option>'; }).join(""); fillCat(); }
  function fillCat() {
    var opts = catalog.filter(function (c) { return c.stat === statSel.value; });
    catSel.innerHTML = opts.map(function (c) { return '<option value="' + esc(c.category) + '">' + esc(c.category) + '</option>'; }).join(""); fillSub();
  }
  function fillSub() {
    var c = catalog.filter(function (c) { return c.stat === statSel.value && c.category === catSel.value; })[0];
    var subs = c ? Object.keys(c.subcategories) : [];
    subSel.innerHTML = subs.map(function (s) { return '<option value="' + esc(s) + '">' + esc(s) + '</option>'; }).join(""); fillCap();
  }
  function fillCap() {
    var c = catalog.filter(function (c) { return c.stat === statSel.value && c.category === catSel.value; })[0];
    var caps = (c && c.subcategories[subSel.value]) || [];
    capSel.innerHTML = caps.map(function (cp) { return '<option value="' + esc(cp.name) + '">' + esc(cp.name) + " (L" + cp.level + ")</option>"; }).join("");
  }
  statSel.onchange = fillCat; catSel.onchange = fillSub; subSel.onchange = fillCap;
  fillStat();
}

/* ---------- fitness ---------- */
function renderFitness() {
  var ft = DATA.fitness;
  if (!ft) { setPage("g1", pn("FITNESS", "", empty(DATA.fitness_error || "Fitness data unavailable."))); return; }
  var habits = (ft.habits || []).map(function (h) {
    return '<div class="exr"><span>' + esc(h.label) + '</span><em>L' + h.level + ' / ' + fmt(h.xp) + ' XP' + (h.secondary ? " + " + esc(h.secondary.label) : "") + '</em></div>';
  }).join("") || empty("No habits configured.");
  var inputs = (ft.habits || []).map(function (h) {
    return '<label class="f">' + esc(h.label) + " (" + esc(h.unit) + ', target ' + h.target + ')<input name="' + esc(h.key) + '" type="number" min="0" step="any"></label>';
  }).join("");
  var routineDays = ((ft.routine || {}).days || []).map(function (d) {
    return '<div class="exr"><span>' + esc(d.day) + '</span><em>' + esc(d.focus || d.name || "") + '</em></div>';
  }).join("") || empty("No weekly routine configured.");
  setPage("fit",
    '<aside class="pn" style="justify-self:start"><div class="bar-head"><span>DAILY HABITS</span><span>' + (ft.disc_average_level || 0).toFixed(2) + '</span></div><div class="frame">' + habits + '<div class="kv" style="margin-top:6px"><span>Streak</span><b>' + (ft.current_streak || 0) + ' days (best ' + (ft.longest_streak || 0) + ')</b></div></div></aside>'
    + '<div class="stage">' + (ft.muscular_strength_categories || []).map(function (c) {
        return '<button type="button" class="hs" data-hotspot="' + esc(c.hotspot) + '" style="slot:' + esc(c.hotspot) + '"><i>' + Math.floor(c.average_level) + '</i><span>' + esc(c.name.toUpperCase()) + '</span></button>';
      }).join("") + '</div>'
    + '<aside class="pn" style="justify-self:end"><div class="bar-head"><span>LOG TODAY</span><span>' + esc(ft.today_name || "") + '</span></div><div class="frame">'
      + '<form method="post" action="/operator/fitness/log">' + inputs + '<button type="submit" class="btn main" style="margin-top:6px"><span>LOG HABITS</span></button></form>'
      + '<form method="post" action="/operator/fitness/log-gym-day" style="margin-top:10px"><input type="hidden" name="day" value=""><button type="submit" class="btn"><span>LOG GYM DAY</span><small>' + esc((ft.todays_routine_day || {}).focus || "rest day") + '</small></button></form>'
      + '<div class="sec" style="margin-top:10px">WEEKLY ROUTINE</div>' + routineDays
      + '</div></aside>'
  );
}

/* ---------- journal: real in-hub "new entry" form, ported field-for-field
 * from the standalone journal.html (type picker + live XP preview, optional
 * tags/projects/domains/concepts/capabilities, optional manual XP + proof),
 * submitted as a real <form> POST to /operator/journal/create. That route's
 * _back() helper (modules/operator_journal.py) now redirects into this shell
 * with created=/error= instead of back to its own page; modules/operator_hud.py
 * forwards those into get_journal_dashboard_data() so DATA.journal.just_created
 * / .error are populated here exactly like the old page's banner. ---------- */
function renderJournal() {
  var jo = DATA.journal;
  if (!jo) { setPage("g1", pn("JOURNAL", "", empty(DATA.journal_error || "Journal data unavailable."))); return; }
  var catalog = jo.type_catalog || {};
  var types = jo.allowed_types || Object.keys(catalog);

  var banner = "";
  if (jo.error) {
    banner += '<div class="jpreview" style="border-color:var(--bad);margin-bottom:10px"><b style="color:var(--bad)">Couldn’t save that entry.</b><div style="margin-top:4px">' + esc(jo.error) + '</div></div>';
  }
  if (jo.just_created) {
    var jc = jo.just_created, baseXp = jc.base_xp || 0;
    var chips = baseXp > 0 ? (jc.xp_targets || []).map(function (t) {
      return '<span class="award"><b>' + Math.round((t.weight || 0) * baseXp) + ' XP</b> → ' + esc(t.competency_id) + '</span>';
    }).join("") : "";
    banner += '<div class="jpreview" style="margin-bottom:10px"><b>Saved: ' + esc(jc.title || "") + '</b><div style="margin-top:4px">'
      + (baseXp > 0 ? chips : "Recorded with no XP - just a note.") + '</div></div>';
  }

  var typeGrid = types.map(function (key) {
    var info = catalog[key] || {};
    var targets = (info.targets || []).map(function (t) { return t.name + " (" + t.stat + ")"; }).join(", ");
    return '<label data-tkey="' + esc(key) + '"><input type="checkbox" name="entry_types" value="' + esc(key) + '">'
      + '<div><b>' + esc(info.label || key) + '</b>' + (targets ? '<small>→ ' + esc(targets) + '</small>' : '') + '</div></label>';
  }).join("");

  var form = banner
    + '<form method="post" action="/operator/journal/create" id="journal-form">'
    + '<div style="display:grid;gap:10px">'
    + '<label class="f">TITLE<input type="text" name="title" placeholder="A few words about what this is" required></label>'
    + '<label class="f">WHAT’S ON YOUR MIND?<textarea name="body" placeholder="Write it exactly as you’d say it. This never gets edited or rewritten later." required></textarea></label>'
    + '<div><div class="sec">ENTRY TYPE (pick one or more)</div><p class="note">Picking more than one just splits the same total between them - it doesn’t add more XP.</p>'
    + '<div class="ttype" id="jn-types">' + typeGrid + '</div>'
    + '<div class="jpreview" id="jn-preview">Pick at least one type above to see where the XP will go.</div></div>'
    + '<details class="adv"><summary>Add project or concept tags (optional)</summary><div class="frame">'
    + '<div class="two"><label class="f">TAGS<input type="text" name="tags" placeholder="comma, separated"></label><label class="f">PROJECTS<input type="text" name="projects" placeholder="e.g. Shadow Ground Control"></label></div>'
    + '<div class="two" style="margin-top:10px"><label class="f">DOMAINS<input type="text" name="domains" placeholder="comma, separated"></label><label class="f">CONCEPTS<input type="text" name="concepts" placeholder="e.g. Camera Systems, REST APIs"></label></div>'
    + '<label class="f" style="margin-top:10px">CAPABILITIES<input type="text" name="capabilities" placeholder="comma, separated"></label>'
    + '</div></details>'
    + '<details class="adv"><summary>Give this entry its own XP instead of the automatic amount</summary><div class="frame">'
    + '<p class="note">Leave this closed and the entry just gets the automatic amount shown above. Only open this for something bigger than a normal note - it needs real proof.</p>'
    + '<div class="two"><label class="f">XP AMOUNT<input type="number" name="custom_xp" min="0" placeholder="e.g. 20"></label><label class="f">YOUR PROOF<input type="text" name="evidence_note" placeholder="A link, a commit, a file name"></label></div>'
    + '</div></details>'
    + '<button type="submit" class="btn main"><span>SAVE ENTRY</span></button>'
    + '</div></form>';

  var entries = (jo.entries || []).slice(0, 12).map(function (e) {
    return '<div class="row plain dim"><b>' + esc(e.title || "") + '</b><small>' + esc((e.entry_types || []).join(", ")) + '</small><span class="r">' + fmt(e.base_xp || e.xp || 0) + ' XP</span></div>';
  }).join("") || empty("No journal entries yet.");

  setPage("g21",
    pn("NEW ENTRY", "", form)
    + pn("RECENT ENTRIES", "", '<div class="btns">' + entries + '</div>')
  );

  function updatePreview() {
    var checked = Array.prototype.slice.call(page.querySelectorAll('#jn-types input:checked')).map(function (el) { return el.value; });
    var previewEl = $("jn-preview");
    var customXpEl = page.querySelector('input[name="custom_xp"]');
    var customXp = customXpEl ? parseInt(customXpEl.value, 10) : NaN;
    if (!checked.length) { previewEl.innerHTML = "Pick at least one type above to see where the XP will go."; return; }
    var perTypeWeight = 1 / checked.length, combined = {};
    checked.forEach(function (key) {
      var info = catalog[key]; if (!info) return;
      (info.targets || []).forEach(function (t) {
        var w = (t.weight || 0) * perTypeWeight;
        if (!combined[t.competency_id]) combined[t.competency_id] = { name: t.name, stat: t.stat, weight: 0 };
        combined[t.competency_id].weight += w;
      });
    });
    var totalXp = (customXp && customXp > 0) ? customXp : 30;
    var chips = Object.keys(combined).map(function (id) {
      var e = combined[id];
      return '<span class="award"><b>' + Math.round(e.weight * totalXp) + ' XP</b> → ' + esc(e.name) + ' (' + e.stat + ')</span>';
    }).join("");
    previewEl.innerHTML = '<b>' + totalXp + ' XP total</b><div style="margin-top:4px">' + chips + '</div>';
  }
  Array.prototype.forEach.call(page.querySelectorAll('#jn-types input'), function (el) {
    el.addEventListener("change", function () {
      el.closest("label").classList.toggle("on", el.checked);
      updatePreview();
    });
  });
  var customXpInput = page.querySelector('input[name="custom_xp"]');
  if (customXpInput) customXpInput.addEventListener("input", updatePreview);
  updatePreview();
}

/* ---------- learning: real in-hub library + notebook editor, against the
 * same /operator/learning/tracks/<id>/{notebook,evidence,complete} endpoints
 * the old notebook drawer (operator_notebook.js) used. Any unit can now be
 * opened/completed, in any order - not just whatever the server calls
 * "current" (see operator_learning.py's _resolve_unit_context docstring).
 * openNotebook(trackId, unitId) passes an explicit unitId when the operator
 * clicked a specific chapter/day chip; omitting it keeps the original
 * "open whatever's current" behavior (the plain CONTINUE button still works
 * exactly as before). Every write below (save/evidence/complete) is scoped
 * to whichever unit the open notebook actually resolved to server-side
 * (nb.unit_id), never to a stale client guess. Import Course / Reconcile
 * Boot.dev / Progress Import are real <form> POSTs too; their routes
 * redirect back into this shell (see operator_learning.py's _back()). ---------- */
var learningState = { openTrack: null, openUnit: null, nb: null, nbLoading: false, nbError: null, view: "courses", mapCapability: null };

function nbImgSrc(filename) {
  return "/operator/learning/tracks/" + encodeURIComponent(learningState.openTrack) + "/evidence/" + encodeURIComponent(filename);
}
function mdPreview(src) {
  if (!src || !src.trim()) return '<span class="muted">Nothing written yet.</span>';
  var lines = esc(src).split(/\r?\n/);
  var html = "", inList = null, para = [];
  var inline = function (t) {
    return t
      .replace(/!\[([^\]]*)\]\(([^)]+)\)/g, function (m, alt, target) {
        var files = (learningState.nb && learningState.nb.evidence_files) || [];
        if (files.indexOf(target) !== -1) return '<img src="' + nbImgSrc(target) + '" alt="' + alt + '" style="max-width:100%">';
        return '<span class="muted">[image: ' + (alt || target) + ']</span>';
      })
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>")
      .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  };
  var flush = function () { if (para.length) { html += "<p>" + inline(para.join(" ")) + "</p>"; para = []; } };
  var closeL = function () { if (inList) { html += "</" + inList + ">"; inList = null; } };
  lines.forEach(function (raw) {
    var line = raw.trim();
    if (!line) { flush(); closeL(); return; }
    var h = line.match(/^(#{1,3})\s+(.*)$/);
    if (h) { flush(); closeL(); html += "<h" + h[1].length + ">" + inline(h[2]) + "</h" + h[1].length + ">"; return; }
    var ul = line.match(/^[-*]\s+(.*)$/);
    if (ul) { flush(); if (inList !== "ul") { closeL(); html += "<ul>"; inList = "ul"; } html += "<li>" + inline(ul[1]) + "</li>"; return; }
    closeL(); para.push(line);
  });
  flush(); closeL();
  return html || '<span class="muted">Nothing written yet.</span>';
}

function openNotebook(trackId, unitId) {
  // merges rather than replaces learningState - the notebook only ever
  // opens from the Courses tab's unit chips, but keeping view/mapCapability
  // around means closing it back out doesn't silently reset an unrelated
  // part of the panel's state.
  learningState.openTrack = trackId; learningState.openUnit = unitId || null;
  learningState.nb = null; learningState.nbLoading = true; learningState.nbError = null;
  if (RT.room === "library") learningState.selTrack = trackId;
  rerenderLearn();
  var url = "/operator/learning/tracks/" + encodeURIComponent(trackId) + "/notebook";
  if (unitId) url += "?unit_id=" + encodeURIComponent(unitId);
  fetch(url)
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
    .then(function (res) {
      learningState.nbLoading = false;
      if (!res.ok) { learningState.nbError = (res.d && res.d.error) || "Couldn’t load this unit."; }
      else { learningState.nb = res.d; }
      rerenderLearn();
    })
    .catch(function () { learningState.nbLoading = false; learningState.nbError = "Network error."; rerenderLearn(); });
}
function closeNotebookState() {
  learningState.openTrack = null; learningState.openUnit = null;
  learningState.nb = null; learningState.nbLoading = false; learningState.nbError = null;
}
function closeNotebook() { closeNotebookState(); rerenderLearn(); }
function saveNotebook() {
  var nb = learningState.nb; if (!nb) return Promise.resolve();
  var payload = {};
  if (nb.unit_id) payload.unit_id = nb.unit_id;
  ["notes", "reflection", "evidence_text"].forEach(function (key) {
    var el = $("nb-in-" + key);
    if (el) payload[key] = el.value;
  });
  return fetch("/operator/learning/tracks/" + encodeURIComponent(learningState.openTrack) + "/notebook", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  })
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
    .then(function (res) {
      if (!res.ok) { toast((res.d && res.d.error) || "Couldn’t save."); return; }
      ["notes", "reflection", "evidence_text"].forEach(function (key) {
        var s = $("nb-stat-" + key); if (s) { s.classList.add("saved"); s.textContent = "SAVED"; }
      });
      toast("Notebook saved");
      loadNotebookIndex(true);
    })
    .catch(function () { toast("Network error - nothing saved."); });
}
function completeUnit() {
  var trackId = learningState.openTrack;
  var unitId = learningState.nb && learningState.nb.unit_id;
  saveNotebook().then(function () {
    var fd = new FormData();
    if (unitId) fd.append("unit_id", unitId);
    // Accept: JSON makes the server answer with what really happened
    // (ok / completed / already_completed) instead of redirecting. Before,
    // this always said "Unit complete", even when the engine failed.
    return fetch("/operator/learning/tracks/" + encodeURIComponent(trackId) + "/complete", {
      method: "POST", body: fd, headers: { "Accept": "application/json" },
    }).then(function (r) { return r.json().catch(function () { return { ok: r.ok }; }); });
  }).then(function (res) {
    var lines = res && res.output ? String(res.output).split("\n") : [];
    if (!res || !res.ok) {
      toast("Not completed: " + (lines.filter(Boolean).pop() || "the learning engine failed."));
      return;
    }
    if (res.already_completed) { toast("Already completed, nothing changed"); return; }
    if (!res.completed) {
      // The engine checks the unit's evidence files. Say what's missing
      // and keep the notebook open, instead of claiming it's done.
      var missing = lines.filter(function (l) { return /\[MISSING\]/.test(l); })
        .map(function (l) { return l.replace(/\[MISSING\]/, "").trim(); });
      toast(missing.length ? "Not complete yet. Missing: " + missing.join(", ") : "Not complete yet: " + (lines.filter(Boolean).pop() || ""));
      return;
    }
    toast("Unit complete");
    closeNotebookState();
    learningState.nbIndex = null;
    return fetchData(DAY).then(function () { route(); });
  }).catch(function () { toast("Network error."); });
}
function renderEvidenceChips() {
  var el = $("nb-chips"); if (!el) return;
  el.innerHTML = ((learningState.nb && learningState.nb.evidence_files) || []).map(function (n) {
    return '<span class="nb-chip">' + esc(n) + '</span>';
  }).join("");
}
function uploadEvidence(file) {
  var fd = new FormData(); fd.append("file", file);
  if (learningState.nb && learningState.nb.unit_id) fd.append("unit_id", learningState.nb.unit_id);
  return fetch("/operator/learning/tracks/" + encodeURIComponent(learningState.openTrack) + "/evidence", { method: "POST", body: fd })
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
    .then(function (res) {
      if (!res.ok) { toast((res.d && res.d.error) || "Upload failed"); return; }
      if (!learningState.nb.evidence_files) learningState.nb.evidence_files = [];
      if (learningState.nb.evidence_files.indexOf(res.d.filename) === -1) learningState.nb.evidence_files.push(res.d.filename);
      var el = $("nb-in-evidence_text");
      var ref = "\n![" + res.d.filename.replace(/\.[a-z0-9]+$/i, "").replace(/[_-]/g, " ") + "](" + res.d.filename + ")\n";
      el.value = (el.value ? el.value + "\n" : "") + ref.trim();
      $("nb-pv-evidence_text").innerHTML = mdPreview(el.value);
      renderEvidenceChips();
      var s = $("nb-stat-evidence_text"); if (s) { s.classList.remove("saved"); s.textContent = "UNSAVED"; }
    })
    .catch(function () { toast("Upload failed - network error."); });
}
function wireNotebookFields() {
  var nb = learningState.nb; if (!nb) return;
  ["notes", "reflection", "evidence_text"].forEach(function (key) {
    var el = $("nb-in-" + key); if (!el) return;
    el.value = nb[key] || "";
    $("nb-pv-" + key).innerHTML = mdPreview(el.value);
    el.addEventListener("input", function () {
      $("nb-pv-" + key).innerHTML = mdPreview(el.value);
      var s = $("nb-stat-" + key); if (s) { s.classList.remove("saved"); s.textContent = "UNSAVED"; }
    });
  });
  if (nb.evidence_text !== null && nb.evidence_text !== undefined) {
    renderEvidenceChips();
    var zone = $("nb-dropzone"), fileInput = $("nb-file-input");
    if (zone && fileInput) {
      zone.addEventListener("click", function () { fileInput.click(); });
      fileInput.addEventListener("change", function (e) { Array.prototype.forEach.call(e.target.files, uploadEvidence); });
      ["dragenter", "dragover"].forEach(function (evt) { zone.addEventListener(evt, function (e) { e.preventDefault(); zone.classList.add("drag"); }); });
      ["dragleave", "drop"].forEach(function (evt) { zone.addEventListener(evt, function (e) { e.preventDefault(); zone.classList.remove("drag"); }); });
      zone.addEventListener("drop", function (e) { if (e.dataTransfer.files.length) Array.prototype.forEach.call(e.dataTransfer.files, uploadEvidence); });
    }
  }
  var saveBtn = $("nb-save"); if (saveBtn) saveBtn.onclick = saveNotebook;
  var completeBtn = $("nb-complete"); if (completeBtn) completeBtn.onclick = completeUnit;
  var closeBtn = $("nb-close"); if (closeBtn) closeBtn.onclick = closeNotebook;
}
function renderNotebookPanel(closeLabel) {
  closeLabel = closeLabel || "CLOSE";
  if (learningState.nbLoading) return pn("NOTEBOOK", "", empty("Loading…"));
  if (learningState.nbError) return pn("NOTEBOOK", "", '<div class="jpreview" style="border-color:var(--bad)">' + esc(learningState.nbError) + '</div><button type="button" class="btn" id="nb-close" style="margin-top:10px"><span>' + esc(closeLabel) + '</span></button>');
  var nb = learningState.nb;
  if (!nb) return pn("NOTEBOOK", "", empty("Loading…"));

  var rewardItems = ((nb.reward_preview || {}).items || []).map(function (it) {
    return '<span class="award"><b>' + it.xp + ' XP</b> → ' + esc(it.name) + '</span>';
  }).join("");
  var field = function (key, label) {
    if (nb[key] === null || nb[key] === undefined) return "";
    return '<div style="margin-top:10px"><div class="sec">' + label + ' <span class="nb-status saved" id="nb-stat-' + key + '">SAVED</span></div>'
      + '<div class="nb-split"><div><div class="nb-pane-label">WRITE</div><textarea id="nb-in-' + key + '" style="min-height:100px"></textarea></div>'
      + '<div><div class="nb-pane-label">PREVIEW</div><div class="nb-preview" id="nb-pv-' + key + '"></div></div></div></div>';
  };
  var evidence = "";
  if (nb.evidence_text !== null && nb.evidence_text !== undefined) {
    evidence = '<div style="margin-top:10px"><div class="sec">EVIDENCE <span class="nb-status saved" id="nb-stat-evidence_text">SAVED</span></div>'
      + '<div class="nb-evidence-zone" id="nb-dropzone">Drag a file here, or click to browse<input type="file" id="nb-file-input" multiple></div>'
      + '<div class="nb-chips" id="nb-chips"></div>'
      + '<div class="nb-split"><div><div class="nb-pane-label">WRITE</div><textarea id="nb-in-evidence_text" style="min-height:100px"></textarea></div>'
      + '<div><div class="nb-pane-label">PREVIEW</div><div class="nb-preview" id="nb-pv-evidence_text"></div></div></div></div>';
  }
  var statusTag = nb.is_completed
    ? '<span class="tag ok">COMPLETED</span>'
    : (nb.is_current ? "" : '<span class="tag">OUT OF ORDER</span>');
  return pn(nb.track_title, "UNIT " + (nb.unit_index + 1) + "/" + nb.unit_count,
    '<div class="jpreview">' + ((nb.reward_preview || {}).total_xp != null ? (nb.reward_preview || {}).total_xp : "?") + ' XP on completion<div style="margin-top:4px">' + rewardItems + '</div></div>'
    + '<b style="display:block;margin-top:10px;font:700 18px var(--display);letter-spacing:.04em">' + esc(nb.unit_title) + ' ' + statusTag + '</b>'
    + field("notes", "NOTES") + field("reflection", "REFLECTION") + evidence
    + '<div class="btns h" style="margin-top:12px"><button type="button" class="btn" id="nb-save"><span>SAVE NOTEBOOK</span></button><button type="button" class="btn main" id="nb-complete"><span>MARK UNIT COMPLETE</span></button><button type="button" class="btn" id="nb-close"><span>' + esc(closeLabel) + '</span></button></div>'
  );
}

/* ---------- learning: Concept Map tab - "the old thing" he asked to have
 * restored into the new hub. Built entirely from data the HUD already
 * fetches (DATA.overview.featured_capabilities / concepts_by_capability /
 * capability_slugs - same fields Overview's signature-skills drill-down
 * already uses, see openSkill() above), so it needed no new backend route
 * for the list+grid views themselves. ---------- */
function slugToCapId(slug) {
  var slugs = (DATA.overview || {}).capability_slugs || {};
  return Object.keys(slugs).filter(function (id) { return slugs[id] === slug; })[0];
}
function capabilityConceptCounts(capId) {
  var concepts = ((DATA.overview || {}).concepts_by_capability || {})[capId] || [];
  var started = concepts.filter(function (c) { return c.xp > 0 || c.status !== "Not Started"; }).length;
  return { started: started, total: concepts.length, concepts: concepts };
}
/* ---------- skill page: full in-HUD tiered concept-map + capability info,
 * reached via #learn/concepts/<slug> from the Concept Map room's cards
 * or Overview's Signature Skills "OPEN SKILL PAGE" (see openSkill() above).
 * Replaces the old cramped tile-grid drill-down AND the standalone
 * /operator/capabilities/<slug> page as the actual destination - that route
 * still exists server-side (and its get_capability_data() is exactly what
 * this fetches, via the thin /data JSON sibling added alongside it) but
 * nothing in the HUD links out to it anymore. ---------- */
var skillState = { slug: null, data: null, loading: false, error: null };
function backToCapabilities() {
  location.hash = skillCameFrom || "#learn/concepts";
}
// A skill page opened from the Skill Tree goes back to the tree; from
// anywhere else it goes back to the Concept Map list.
var skillCameFrom = null, lastHash = null;
function currentHashSlug() {
  var parts = (location.hash || "").slice(1).split("/");
  var part = (parts[0] === "learn" ? parts[2] : parts[1]) || "";
  try { return decodeURIComponent(part); } catch (e) { return part; }
}
function loadSkill(slug) {
  skillState = { slug: slug, data: null, loading: true, error: null };
  fetch("/operator/capabilities/" + encodeURIComponent(slug) + "/data")
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
    .then(function (res) {
      if (skillState.slug !== slug) return; // superseded by a newer navigation
      skillState.loading = false;
      if (!res.ok) { skillState.error = (res.d && res.d.error) || "Couldn't load this capability."; }
      else { skillState.data = res.d; }
      if (currentHashSlug() === slug) renderSkillPage(slug);
    })
    .catch(function () {
      if (skillState.slug !== slug) return;
      skillState.loading = false; skillState.error = "Network error - couldn't reach the server.";
      if (currentHashSlug() === slug) renderSkillPage(slug);
    });
}
function renderSkillPage(slugRaw) {
  var slug = decodeURIComponent(slugRaw || "");
  var backBtn = '<button type="button" class="cm-back" id="skl-back">&larr; ' + (skillCameFrom ? "SKILL TREE" : "ALL CAPABILITIES") + '</button>';
  if (!slug) { setPage("g1", backBtn + empty("No capability specified.")); page.onclick = function (e) { if (e.target.closest("#skl-back")) backToCapabilities(); }; return; }
  if (skillState.slug !== slug) loadSkill(slug);
  if (skillState.slug !== slug || skillState.loading) {
    setPage("g1", backBtn + empty("Loading capability..."));
    page.onclick = function (e) { if (e.target.closest("#skl-back")) backToCapabilities(); };
    return;
  }
  if (skillState.error || !skillState.data) {
    setPage("g1", backBtn + empty(skillState.error || "Capability not found."));
    page.onclick = function (e) { if (e.target.closest("#skl-back")) backToCapabilities(); };
    return;
  }
  var cap = skillState.data;
  setCrumbExtra(cap.name.toUpperCase());

  var tierCols = (cap.tiers || []).map(function (tier) {
    var cards = (tier.concepts || []).map(function (c) {
      var started = c.xp > 0 || c.status !== "Not Started";
      return '<article class="skl-card' + (started ? "" : " zero") + '"><h3>' + esc(c.name) + '</h3><small>' + (started ? ("L" + c.level + " / " + fmt(c.xp) + " XP") : "not started") + '</small>'
        + (c.description ? '<p>' + esc(c.description) + '</p>' : "")
        + ((c.prerequisite_names || []).length ? '<small class="skl-suggested">suggested after: ' + esc(c.prerequisite_names.join(", ")) + '</small>' : "")
        + '</article>';
    }).join("");
    return '<div class="skl-col"><p class="skl-tier-label">' + esc(tier.label) + '</p>' + cards + '</div>';
  }).join("");
  var mapBody = '<div class="skl-head"><span>' + (cap.started_count || 0) + ' / ' + ((cap.concepts || []).length) + ' started</span></div>'
    + '<p class="note">Free order. Prerequisites are suggestions, not locks - any concept earns XP in any order.</p>'
    + '<div class="skl-tiers">' + (tierCols || empty("No concept map for this capability yet.")) + '</div>';

  var chips = (cap.relationships || []).map(function (r) { return '<span class="tag">' + esc(r.label) + '</span>'; }).join("");
  var infoBody = backBtn
    + '<div style="width:72px;margin:4px auto 10px"><div class="ringp" style="--p:' + (cap.coverage || 0) + '"><b style="font-size:20px">' + cap.level + '</b></div></div>'
    + (cap.description ? '<p class="note">' + esc(cap.description) + '</p>' : "")
    + '<div class="dl" style="margin-top:8px"><span>XP</span><b>' + fmt(cap.xp) + '</b></div>'
    + '<div class="dl"><span>COVERAGE</span><b>' + (cap.coverage || 0) + '%</b></div>'
    + '<div class="pb" style="margin:6px 0"><i style="width:' + Math.round(cap.coverage || 0) + '%"></i></div>'
    + (chips ? '<div class="sec" style="margin-top:10px">RELATED</div><div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">' + chips + '</div>' : "")
    + '<div class="btns" style="margin-top:12px">'
    + '<a class="btn" href="#train/ops"><span>LOG HOURS</span></a>'
    + '<a class="btn" href="#train/projects"><span>LOG PROJECT</span></a>'
    + '<a class="btn" href="#progress/challenges"><span>SET CHALLENGE</span></a>'
    + '</div>';

  var tracks = cap.tracks || [];
  var tracksBody = tracks.length
    ? '<div class="btns">' + tracks.map(function (t) {
        return '<button type="button" class="row plain" data-track="' + esc(t.id) + '"><b>' + esc(t.title) + '</b><small>' + esc(t.provider || "") + ' · ' + t.completed + '/' + t.total + ' units · ' + fmt(t.xp) + ' XP</small><span class="r">' + t.percentage + '%</span></button>';
      }).join("") + '</div><p class="note" style="margin-top:8px">Click a course to open it in the Library.</p>'
    : empty("No tracks linked to this capability yet.");

  setPage("g12",
    pn(cap.name.toUpperCase(), "LV " + cap.level, infoBody)
    + pn("CONCEPT MAP", "", mapBody)
    + pn("LEARNING TRACKS", tracks.length + " linked", tracksBody)
  );
  page.onclick = function (e) {
    if (e.target.closest("#skl-back")) { backToCapabilities(); return; }
    var tr = e.target.closest("[data-track]");
    if (tr) openTrackInLibrary(tr.dataset.track);
  };
}

/* ---------- operator home: TODAY and the three wing doors ---------- */
var WEEKDAY_KEYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"];
function todayKey() { return WEEKDAY_KEYS[new Date().getDay()]; }
function trackIsDone(t) { return t.status === "Complete" || (t.unit_count > 0 && t.completed_count >= t.unit_count); }
// The course to suggest next: the in-progress one with the most work in it.
function pickContinueTrack() {
  var tracks = (DATA.learning || {}).tracks || [];
  var live = tracks.filter(function (t) { return !trackIsDone(t) && t.status !== "Backlog"; });
  live.sort(function (a, b) { return (b.completed_count || 0) - (a.completed_count || 0); });
  return live[0] || tracks[0] || null;
}
function todaysPlannerDay() {
  var days = (DATA.tasks || {}).days || [];
  return days.filter(function (d) { return d.key === todayKey(); })[0] || null;
}
// An active challenge if there is one, else the achievement milestone closest to unlocking.
function nextGoal() {
  var ch = DATA.challenges || {};
  var g = (ch.active_goals || [])[0];
  if (g) {
    var pct = g.percentage != null ? g.percentage : (g.target_xp ? Math.round(((g.progress_xp || 0) / g.target_xp) * 100) : 0);
    return { title: g.title || g.scope_label || "Active challenge", sub: "challenge · " + pct + "% of " + fmt(g.target_xp) + " XP", href: "#progress/challenges" };
  }
  var best = null;
  ((DATA.achievements || {}).tracks || []).forEach(function (t) {
    var m = (t.milestones || []).filter(function (x) { return !x.unlocked; })[0];
    if (m && (!best || (m.progress_percentage || 0) > (best.m.progress_percentage || 0))) best = { t: t, m: m };
  });
  if (best) return { title: best.t.label + " to L" + best.m.level_threshold + ": " + best.m.title, sub: "next achievement · " + best.t.label + " is L" + (best.t.current_level || 0), href: "#progress/achievements" };
  return { title: "Set a challenge", sub: "no goals running", href: "#progress/challenges" };
}
function milestoneCounts() {
  var done = 0, total = 0;
  ((DATA.achievements || {}).tracks || []).forEach(function (t) {
    (t.milestones || []).forEach(function (m) { total++; if (m.unlocked) done++; });
  });
  return { done: done, total: total };
}
function trainXp() {
  var hs = (DATA.analytics || {}).hub_summary || {};
  return ["tasks", "execution", "flights", "fitness", "journal"].reduce(function (sum, k) { return sum + ((hs[k] || {}).xp || 0); }, 0);
}
function renderToday() {
  var le = DATA.learning || {};
  var t = pickContinueTrack(), day = todaysPlannerDay(), goal = nextGoal(), ms = milestoneCounts();
  var rows = "";
  if (t) rows += '<a class="t-learn" href="#learn/library" data-seltrack="' + esc(t.id) + '"><i></i><span><b>' + esc(t.title) + '</b><small>' + (t.completed_count || 0) + ' of ' + (t.unit_count || 0) + ' units · ' + esc(t.provider || "") + '</small></span><em>LEARN</em></a>';
  if (day) rows += '<a class="t-train" href="#train/ops"><i></i><span><b>' + esc(day.focus || day.label) + '</b><small>' + esc(day.label) + "'s planner focus · log hours</small></span><em>TRAIN</em></a>";
  rows += '<a class="t-progress" href="' + goal.href + '"><i></i><span><b>' + esc(goal.title) + '</b><small>' + esc(goal.sub) + '</small></span><em>PROGRESS</em></a>';
  $("today").innerHTML = '<div class="t-head">TODAY</div>' + rows;
  $("wingbtns").innerHTML =
    '<a class="t-learn" href="#learn">LEARN<small>' + (le.track_count || 0) + ' courses · ' + (le.completed_units || 0) + '/' + (le.total_units || 0) + ' units</small></a>'
    + '<a class="t-train" href="#train">TRAIN<small>5 rooms · ' + fmt(trainXp()) + ' XP logged</small></a>'
    + '<a class="t-progress" href="#progress">PROGRESS<small>' + ms.done + ' of ' + ms.total + ' milestones</small></a>';
}

/* ---------- shared pieces for wing hubs and rooms (ML Lab pattern:
 * a map panel on the left, numbered room cards on the right) ---------- */
function roomHead(title, sub, right) {
  return '<div class="room-head"><div><h1>' + esc(title) + '</h1>' + (sub ? '<p>' + esc(sub) + '</p>' : "") + '</div>' + (right || "") + '</div>';
}
function hstat(label, value, of) {
  return '<div class="hstat"><span>' + esc(label) + '</span><b>' + value + (of != null ? ' <small>/ ' + of + '</small>' : "") + '</b></div>';
}
function rcStats(items) {
  return '<div class="rc-stats" style="grid-template-columns:repeat(' + items.length + ',minmax(0,1fr))">'
    + items.map(function (it) { return '<span><b>' + esc(String(it[0])) + '</b>' + esc(it[1]) + '</span>'; }).join("") + '</div>';
}
function pips(on, total) {
  var s = "";
  for (var i = 0; i < total; i++) s += '<i' + (i < on ? ' class="on"' : "") + '></i>';
  return '<div class="pips">' + s + '</div>';
}
// o: { n, tag, title, desc, href, body, dashed, span }
function roomCard(o) {
  var inner = '<div class="rc-top"><span>' + o.n + '</span><em>' + esc(o.tag || "") + '</em></div>'
    + '<div><b class="rc-t">' + esc(o.title) + '</b><p>' + esc(o.desc) + '</p></div>' + (o.body || "");
  var cls = "rcard" + (o.dashed ? " dashed" : "") + (o.span ? " span2" : "");
  return o.href
    ? '<a class="' + cls + '" href="' + o.href + '">' + inner + '<span class="rc-open">Open room &rarr;</span></a>'
    : '<div class="' + cls + '">' + inner + '</div>';
}
function flowStrip(steps) {
  return '<div class="flow" aria-label="How XP flows"><em>FLOW</em>' + steps.map(function (s, i) { return (i ? "<em>&rarr;</em>" : "") + '<span>' + esc(s) + '</span>'; }).join("") + '</div>';
}
function ringArc(cx, cy, r, p) {
  if (p <= 0) return "";
  if (p >= 100) p = 99.9;
  var a0 = -Math.PI / 2, a1 = a0 + Math.PI * 2 * p / 100;
  return "M" + (cx + r * Math.cos(a0)).toFixed(1) + " " + (cy + r * Math.sin(a0)).toFixed(1) + " A" + r + " " + r + " 0 " + (p > 50 ? 1 : 0) + " 1 " + (cx + r * Math.cos(a1)).toFixed(1) + " " + (cy + r * Math.sin(a1)).toFixed(1);
}

/* ---------- LEARN hub ---------- */
function knowledgeRings(groups, centerValue, centerLabel) {
  var gs = groups.slice().sort(function (a, b) { return (b.total_units || 0) - (a.total_units || 0); }).slice(0, 6);
  var shades = ["#70ffb4", "#4fd99a", "#35b07c", "#2c9a6b", "#24835c", "#1d6e4e"];
  var s = '<g fill="none" stroke-width="13" stroke-linecap="round">', labels = "";
  gs.forEach(function (g, i) {
    var r = 190 - i * 30, pct = g.percentage || 0;
    s += '<circle cx="220" cy="220" r="' + r + '" stroke="rgba(112,255,180,.1)"/>';
    var d = ringArc(220, 220, r, pct);
    if (d) s += '<path d="' + d + '" stroke="' + (pct < 5 ? "#ffcf5c" : shades[i]) + '"/>';
    labels += '<text x="206" y="' + (224 - r) + '">' + esc(String(g.domain || "").toUpperCase()) + " " + Math.round(pct) + '%</text>';
  });
  s += '</g><g font-family="IBM Plex Mono, monospace" font-size="12" font-weight="600" letter-spacing="1.2" fill="#cfe9dc" text-anchor="end">' + labels + '</g>';
  var aria = gs.map(function (g) { return g.domain + " " + g.completed_units + " of " + g.total_units; }).join(", ");
  return '<svg class="kmap" viewBox="0 0 440 440" role="img" aria-label="Units done per domain: ' + esc(aria) + '">' + s
    + '<circle cx="220" cy="220" r="44" fill="#70ffb4"/><text x="220" y="222" text-anchor="middle" font-family="Chakra Petch, sans-serif" font-size="30" font-weight="700" fill="#08110d">' + esc(String(centerValue)) + '</text>'
    + '<text x="220" y="242" text-anchor="middle" font-family="IBM Plex Mono, monospace" font-size="11" font-weight="600" fill="#0e3a26" letter-spacing="2">' + esc(centerLabel) + '</text></svg>';
}
function allCapabilityCounts() {
  var caps = ((DATA.overview || {}).featured_capabilities || []).slice().sort(function (a, b) { return b.xp - a.xp; });
  return caps.map(function (c) { return { cap: c, counts: capabilityConceptCounts(slugToCapId(c.slug)) }; });
}
function renderLearnHub() {
  var le = DATA.learning;
  if (!le) { setPage("g1", pn("LEARN", "", empty(DATA.learning_error || "Learning data unavailable."))); return; }
  loadNotebookIndex();
  var groups = le.library_groups || [], tracks = le.tracks || [];
  var t = pickContinueTrack();
  var right = '<div class="hstats">' + hstat("UNITS DONE", fmt(le.completed_units || 0), fmt(le.total_units || 0)) + hstat("LEARNING XP", fmt(le.total_track_xp || 0))
    + (t ? '<a class="hcta" href="#learn/library" data-seltrack="' + esc(t.id) + '"><span>CONTINUE</span><b>' + esc(t.title) + '</b></a>' : "") + '</div>';
  var weakest = groups.filter(function (g) { return g.total_units > 0; }).sort(function (a, b) { return a.percentage - b.percentage; })[0];
  var map = '<section class="hub-map" aria-label="Knowledge map"><div class="hm-head"><span>KNOWLEDGE MAP</span><span>units done per domain</span></div>'
    + (groups.length ? knowledgeRings(groups, fmt(le.completed_units || 0), "UNITS") : empty("No courses yet."))
    + (weakest ? '<div class="hm-foot"><div><small>WEAKEST DOMAIN</small><b>' + esc(weakest.domain) + ' · ' + weakest.completed_units + ' of ' + weakest.total_units + '</b></div><a href="#learn/library">open &rarr;</a></div>' : "")
    + '</section>';

  var inProgress = tracks.filter(function (x) { return !trackIsDone(x) && x.status !== "Backlog"; }).length;
  var synced = tracks.filter(trackIsSynced).length;
  var caps = allCapabilityCounts();
  var conceptTotal = caps.reduce(function (s, c) { return s + c.counts.total; }, 0);
  var bestCov = caps.slice().sort(function (a, b) { return (b.cap.coverage || 0) - (a.cap.coverage || 0); })[0];
  var topCap = caps[0];
  var chips = caps.slice(0, 4).map(function (c, i) { return '<span' + (i < 2 ? ' class="on"' : "") + '>' + esc(c.cap.name.toUpperCase()) + ' L' + c.cap.level + '</span>'; }).join("")
    + (caps.length > 4 ? '<span class="more">+' + (caps.length - 4) + '</span>' : "");
  var nbi = learningState.nbIndex;
  var cards = roomCard({ n: "01", tag: inProgress + " IN PROGRESS", title: "Library", desc: "Courses by domain, units in any order", href: "#learn/library",
      body: pips(Math.min(5, Math.round((le.overall_percentage || 0) / 20)), 5) + rcStats([[tracks.length, "courses"], [fmt(le.completed_units || 0), "units done"], [synced, "synced from providers"]]) })
    + roomCard({ n: "02", tag: caps.length + " CAPABILITIES", title: "Concept Map", desc: "Capabilities, each opening its tiered skill page", href: "#learn/concepts",
      body: '<div class="chiprow">' + chips + '</div>' + rcStats([[conceptTotal, "concepts"], [bestCov ? Math.round(bestCov.cap.coverage || 0) + "%" : "0%", "best coverage" + (bestCov ? " (" + bestCov.cap.name + ")" : "")], [topCap ? fmt(topCap.cap.xp) : 0, (topCap ? topCap.cap.name : "top") + " XP"]]) })
    + roomCard({ n: "03", tag: "ACROSS ALL COURSES", title: "Notebook", desc: "Every note, reflection and piece of evidence in one place", href: "#learn/notebook",
      body: nbi && !nbi.error ? rcStats([[nbi.units_with_notes || 0, "units with notes"], [nbi.reflections || 0, "reflections"], [nbi.evidence_sets || 0, "evidence sets"]]) + '<p>Shows what each unit still needs before it can complete</p>' : '<p>Loading…</p>' })
    + roomCard({ n: "04", tag: "ADMIN", title: "Import & Sync", desc: "Bring a course in or pull progress from a provider", dashed: true,
      body: '<div class="rc-btns"><a href="#learn/import">IMPORT COURSE</a><a href="#learn/import">SNAPSHOT</a><a href="#learn/import">BOOT.DEV</a></div>' });
  setPage("custom hubp", roomHead("Learn", "Courses earn the XP. Concepts show where it landed.", right)
    + '<div class="hub-grid">' + map + '<section class="rcards" aria-label="Rooms">' + cards + '</section></div>'
    + flowStrip(["course", "unit + evidence", "concepts", "capability XP", "attribute"]));
}

/* ---------- LEARN / Library: courses by domain + the selected course ---------- */
var libFilter = "all";
function trackIsSynced(t) { return !(t.units || []).length || /boot\.dev/i.test(t.provider || ""); }
function libMatches(t) {
  if (libFilter === "progress") return !trackIsDone(t) && t.status !== "Backlog";
  if (libFilter === "backlog") return t.status === "Backlog";
  if (libFilter === "synced") return trackIsSynced(t);
  if (libFilter === "done") return trackIsDone(t);
  return true;
}
function findTrack(id) { return ((DATA.learning || {}).tracks || []).filter(function (t) { return t.id === id; })[0] || null; }
// "Section 1: Intro - Navigation tools" -> ["Section 1: Intro", "Navigation tools"]
function unitSection(title) {
  var s = String(title || ""), i = s.indexOf(" - ");
  return i > 0 ? [s.slice(0, i).trim(), s.slice(i + 3).trim()] : [null, s];
}
function skillSlugFor(t) { return ((DATA.overview || {}).capability_names || {})[t.skill] || null; }
function libRow(t, selId) {
  var done = trackIsDone(t), noUnits = !(t.units || []).length, cu = t.current_unit, sel = t.id === selId;
  var sub = esc((t.provider || "").toUpperCase()) + " · " + (done ? "complete" : t.status === "Backlog" ? "backlog"
    : noUnits ? "lessons on " + esc(t.provider || "the provider") + ", progress syncs in" : cu ? "next: " + esc(unitSection(cu.title)[1]) : esc(t.status || ""));
  var action;
  if (sel) action = '<span class="lib-selected">SELECTED</span>';
  else if (done) action = '<span class="tag ok">DONE</span>';
  else if (noUnits && t.source_url) action = '<a class="btn" href="' + esc(t.source_url) + '" target="_blank" rel="noopener"><span>OPEN ' + esc((t.provider || "COURSE").toUpperCase()) + '</span></a>';
  else if (t.status === "Backlog") action = '<span class="tag">BACKLOG</span>';
  else if (cu) action = '<button type="button" class="btn" data-nb="' + esc(t.id) + '" data-unit="' + esc(cu.id || "") + '"><span>' + (t.completed_count ? "CONTINUE" : "START") + '</span></button>';
  else action = "";
  return '<div class="lib-row' + (sel ? " sel" : "") + (t.status === "Backlog" ? " dim" : "") + '" data-track-row="' + esc(t.id) + '">'
    + '<button type="button" class="lib-title" data-sel="' + esc(t.id) + '"><b>' + esc(t.title) + '</b><small>' + sub + '</small></button>'
    + '<div class="lib-prog"><small>' + (t.completed_count || 0) + ' / ' + (t.unit_count || 0) + '</small>' + pb(t.percentage) + '</div>'
    + '<div class="lib-act">' + action + '</div></div>';
}
function courseDetail(t) {
  if (!t) return '<div class="cdetail">' + empty("No courses yet. Import one in Import & Sync.") + '</div>';
  var done = trackIsDone(t), units = t.units || [], cu = t.current_unit, rp = t.reward_preview || {};
  var path = String(t.knowledge_path || "").split(">").map(function (s) { return s.trim(); }).filter(Boolean);
  var where = path.length > 2 ? path[1] + " / " + path[path.length - 1] : path.slice(1).join(" / ");
  var html = '<div class="cd-head"><div><div class="cd-path">' + esc(String(t.provider || "").toUpperCase()) + (where ? " · " + esc(where.toUpperCase()) : "") + '</div><h2>' + esc(t.title) + '</h2></div>'
    + '<div class="cd-ring"><div class="ringp" style="--p:' + (t.percentage || 0) + '"><b style="font-size:12px">' + Math.round(t.percentage || 0) + '%</b></div></div></div>'
    + rcStats([[(t.completed_count || 0) + " / " + (t.unit_count || 0), "units"], [fmt(t.total_xp || 0), "XP earned"], [rp.total_xp != null && !done ? rp.total_xp : "-", "XP next unit"]]);
  if (done) {
    html += '<div class="cd-next"><div><small>COMPLETE</small><b>Every unit is done</b></div></div>';
  } else if (!units.length) {
    html += '<div class="cd-next"><div><small>SYNCED COURSE</small><b>Lessons live on ' + esc(t.provider || "the provider's site") + '</b><p>Progress syncs in from there: ' + (t.completed_count || 0) + ' of ' + (t.unit_count || 0) + ' done.</p></div>'
      + (t.source_url ? '<a class="btn main" href="' + esc(t.source_url) + '" target="_blank" rel="noopener"><span>OPEN ' + esc(String(t.provider || "").toUpperCase()) + '</span></a>' : "") + '</div>';
  } else if (cu) {
    var feeds = (rp.items || []).map(function (i) { return i.name; }).join(", ");
    var needs = ((t.evidence || {}).items || []).map(function (i) { return (i.passed ? "✓ " : "") + i.name; }).join(", ");
    html += '<div class="cd-next"><div><small>NEXT UNIT</small><b>' + esc(unitSection(cu.title)[1]) + '</b><p>' + (feeds ? "feeds " + esc(feeds) : "") + (needs ? (feeds ? " · " : "") + "needs " + esc(needs) : "") + '</p></div>'
      + '<button type="button" class="btn main" data-nb="' + esc(t.id) + '" data-unit="' + esc(cu.id || "") + '"><span>OPEN NOTEBOOK</span></button></div>';
  }
  if (units.length) {
    var secs = [], byName = {};
    units.forEach(function (u) {
      var p = unitSection(u.title), name = p[0] || "Units";
      if (!byName[name]) { byName[name] = { name: name, items: [] }; secs.push(byName[name]); }
      byName[name].items.push({ u: u, label: p[1] || u.id });
    });
    html += secs.map(function (sec, si) {
      var doneN = sec.items.filter(function (x) { return x.u.completed; }).length;
      var open = secs.length === 1 || sec.items.some(function (x) { return x.u.is_current; }) || (si === 0 && !cu);
      return '<details class="cd-sec"' + (open ? " open" : "") + '><summary><span>' + esc(sec.name.toUpperCase()) + '</span><em>' + doneN + ' / ' + sec.items.length + '</em></summary><div class="lib-unit-grid">'
        + sec.items.map(function (x) {
          return '<button type="button" class="lib-unit-chip' + (x.u.completed ? " done" : "") + (x.u.is_current ? " current" : "") + '" data-nb="' + esc(t.id) + '" data-unit="' + esc(x.u.id || "") + '" title="' + esc(x.u.title || "") + '">' + esc(x.label) + '</button>';
        }).join("") + '</div></details>';
    }).join("");
    html += '<p class="note">Open any unit, in any order. Out-of-order work still earns full XP.</p>';
  }
  var slug = skillSlugFor(t);
  if (slug) html += '<div class="cd-foot"><span>Feeds ' + esc(t.skill) + '</span><a href="#learn/concepts/' + esc(slug) + '">' + esc(t.skill) + ' skill page &rarr;</a></div>';
  return '<div class="cdetail">' + html + '</div>';
}
function notebookUnsaved() { return !!page.querySelector(".nb-status:not(.saved)"); }
function renderLibrary() {
  var le = DATA.learning;
  if (!le) { setPage("g1", pn("LIBRARY", "", empty(DATA.learning_error || "Learning data unavailable."))); return; }
  var tracks = le.tracks || [];
  var sel = findTrack(learningState.selTrack) || pickContinueTrack();
  if (sel) learningState.selTrack = sel.id;
  var n = function (f) { var keep = libFilter; libFilter = f; var c = tracks.filter(libMatches).length; libFilter = keep; return c; };
  var filters = '<div class="lib-filters" role="group" aria-label="Filter courses">'
    + [["all", "ALL"], ["progress", "IN PROGRESS"], ["backlog", "BACKLOG"], ["synced", "SYNCED"], ["done", "DONE"]].filter(function (f) { return f[0] === "all" || n(f[0]) > 0; }).map(function (f) {
      return '<button type="button" data-libf="' + f[0] + '"' + (libFilter === f[0] ? ' class="on"' : "") + '>' + f[1] + ' ' + n(f[0]) + '</button>';
    }).join("") + '</div>';
  var list = (le.library_groups || []).map(function (g) {
    var rows = [];
    (g.categories || []).forEach(function (c) { (c.tracks || []).forEach(function (t) { if (libMatches(t)) rows.push(t); }); });
    if (!rows.length) return "";
    var hasSel = sel && rows.some(function (t) { return t.id === sel.id; });
    return '<div class="lib-dom' + (hasSel ? " has-sel" : "") + '"><div class="lib-dom-head"><span>' + esc(String(g.domain || "").toUpperCase()) + '</span><em>' + g.completed_units + ' / ' + g.total_units + ' · ' + Math.round(g.percentage || 0) + '%</em></div>'
      + rows.map(function (t) { return libRow(t, sel ? sel.id : null); }).join("") + '</div>';
  }).join("") || empty("No courses match this filter.");
  var side = learningState.openTrack ? renderNotebookPanel("BACK TO COURSE") : courseDetail(sel);
  setPage("custom", roomHead("Library", tracks.length + " courses across " + (le.library_groups || []).length + " domains. Open any unit, in any order.", filters)
    + '<div class="lib2"><section class="lib-list" aria-label="Courses">' + list + '</section><section class="lib-side" aria-label="Selected course">' + side + '</section></div>');
  page.onclick = function (e) {
    var f = e.target.closest("[data-libf]");
    if (f) { libFilter = f.dataset.libf; renderLibrary(); return; }
    var nb = e.target.closest("[data-nb]");
    if (nb) { e.preventDefault(); openNotebook(nb.dataset.nb, nb.dataset.unit || null); return; }
    var s = e.target.closest("[data-sel]");
    if (s) {
      if (learningState.openTrack && notebookUnsaved()) { toast("Save or close the notebook first"); return; }
      if (learningState.openTrack) closeNotebookState();
      learningState.selTrack = s.dataset.sel; renderLibrary(); return;
    }
  };
  var closeBtn = $("nb-close");
  if (closeBtn) closeBtn.onclick = closeNotebook;
  if (learningState.openTrack && learningState.nb) wireNotebookFields();
  if (learningState.flashTrack) {
    var row = page.querySelector('[data-track-row="' + learningState.flashTrack.replace(/"/g, "") + '"]');
    if (row) { if (row.scrollIntoView) row.scrollIntoView({ block: "center" }); row.classList.add("flash"); }
    learningState.flashTrack = null;
  }
}
// Opens the Library on one course (from a skill page or the home screen).
function openTrackInLibrary(trackId) {
  learningState.selTrack = trackId; learningState.flashTrack = trackId;
  if (learningState.openTrack) closeNotebookState();
  if (location.hash === "#learn/library") renderLibrary(); else location.hash = "#learn/library";
}
// Re-render whichever LEARN room the notebook lives in right now.
function rerenderLearn() {
  if (RT.wing === "learn" && RT.room === "notebook") renderNotebookRoom();
  else if (RT.wing === "learn" && RT.room === "library") renderLibrary();
}

/* ---------- LEARN / Concept Map: every capability, then its skill page ---------- */
function renderConceptRoom() {
  var all = allCapabilityCounts();
  if (!all.length) { setPage("custom", roomHead("Concept Map", "") + empty("No capabilities tracked yet.")); return; }
  var card = function (x) {
    var c = x.cap, k = x.counts;
    return '<a class="cap-card' + (k.total ? "" : " dim") + '" href="#learn/concepts/' + esc(c.slug) + '"><div class="ringp" style="--p:' + (c.coverage || 0) + '"><b>' + c.level + '</b></div>'
      + '<div><b>' + esc(c.name) + '</b><small>' + (k.total ? k.started + ' of ' + k.total + ' concepts started' : 'no concept map yet') + '</small>'
      + pb(c.coverage) + '<small>' + Math.round(c.coverage || 0) + '% coverage · ' + fmt(c.xp) + ' XP</small></div></a>';
  };
  var mapped = all.filter(function (x) { return x.counts.total; }), unmapped = all.filter(function (x) { return !x.counts.total; });
  setPage("custom", roomHead("Concept Map", all.length + " capabilities. Open one to see its concepts in tiers.")
    + '<div class="cap-grid">' + mapped.map(card).join("") + '</div>'
    + (unmapped.length ? '<div class="sec" style="margin:18px 0 10px">NO CONCEPT MAP YET</div><div class="cap-grid">' + unmapped.map(card).join("") + '</div>' : ""));
}

/* ---------- LEARN / Notebook: units with notebook work, across courses ---------- */
var nbFilter = "all";
function loadNotebookIndex(force) {
  if (learningState.nbIndexLoading || (learningState.nbIndex && !force)) return;
  learningState.nbIndexLoading = true;
  fetch("/operator/learning/notebook-index")
    .then(function (r) { return r.json(); })
    .then(function (d) { learningState.nbIndex = d; })
    .catch(function () { learningState.nbIndex = { units: [], error: "Couldn't load the notebook list." }; })
    .then(function () {
      learningState.nbIndexLoading = false;
      // never re-render over an open editor (it would wipe what's being typed)
      if (RT.wing === "learn" && !learningState.openTrack && (RT.room === "notebook" || !RT.room)) {
        if (RT.room === "notebook") renderNotebookRoom(); else renderLearnHub();
      }
    });
}
function nbUnitStatus(u) {
  if (u.completed) return ["COMPLETED", "ok", "done"];
  if (u.required_count && u.passed_count === u.required_count) return ["READY TO COMPLETE", "ready", "ready"];
  return ["NEEDS " + (u.required_count - u.passed_count), "", "work"];
}
function renderNotebookRoom() {
  loadNotebookIndex();
  var idx = learningState.nbIndex;
  var units = (idx && idx.units) || [];
  var counts = { all: units.length, ready: 0, work: 0, done: 0 };
  units.forEach(function (u) { counts[nbUnitStatus(u)[2]]++; });
  var filters = '<div class="lib-filters" role="group" aria-label="Filter units">' + [["all", "ALL"], ["ready", "READY TO COMPLETE"], ["work", "NEEDS WORK"], ["done", "COMPLETED"]].map(function (f) {
    return '<button type="button" data-nbf="' + f[0] + '"' + (nbFilter === f[0] ? ' class="on"' : "") + '>' + f[1] + ' ' + counts[f[0]] + '</button>';
  }).join("") + '</div>';
  var stats = idx && !idx.error ? '<div class="hstats">' + hstat("UNITS WITH NOTES", idx.units_with_notes || 0) + hstat("REFLECTIONS", idx.reflections || 0) + hstat("EVIDENCE SETS", idx.evidence_sets || 0) + '</div>' : "";
  var list;
  if (!idx) list = empty("Loading…");
  else if (idx.error) list = empty(idx.error);
  else {
    list = units.filter(function (u) { return nbFilter === "all" || nbUnitStatus(u)[2] === nbFilter; }).map(function (u) {
      var st = nbUnitStatus(u), sel = learningState.openTrack === u.track_id && learningState.nb && learningState.nb.unit_id === u.unit_id;
      return '<button type="button" class="nbi' + (sel ? " sel" : "") + '" data-nb="' + esc(u.track_id) + '" data-unit="' + esc(u.unit_id) + '"><b>' + esc(unitSection(u.unit_title)[1]) + '</b><span class="tag ' + st[1] + '">' + st[0] + '</span><small>' + esc(u.track_title) + (u.is_current ? " · next up" : "") + '</small>'
        + '<span class="nbi-checks">' + u.checks.map(function (c) { return '<i class="' + (c.passed ? "ok" : "") + '">' + (c.passed ? "✓ " : "") + esc(c.name) + '</i>'; }).join("") + '</span></button>';
    }).join("") || empty("Nothing here for this filter.");
  }
  var side = learningState.openTrack ? renderNotebookPanel("CLOSE") : '<div class="cdetail">' + empty("Pick a unit to open its notebook. Units show up here once they have notes or evidence, or are next up in a course.") + '</div>';
  setPage("custom", roomHead("Notebook", "Notes, reflections and evidence from every course. Each unit shows what it still needs.", stats)
    + filters + '<div class="nb2"><section class="nb-list" aria-label="Units">' + list + '</section><section class="nb-side" aria-label="Notebook">' + side + '</section></div>');
  page.onclick = function (e) {
    var f = e.target.closest("[data-nbf]");
    if (f) { nbFilter = f.dataset.nbf; renderNotebookRoom(); return; }
    var nb = e.target.closest("[data-nb]");
    if (nb) {
      if (learningState.openTrack && notebookUnsaved()) { toast("Save or close the notebook first"); return; }
      openNotebook(nb.dataset.nb, nb.dataset.unit || null);
    }
  };
  var closeBtn = $("nb-close");
  if (closeBtn) closeBtn.onclick = closeNotebook;
  if (learningState.openTrack && learningState.nb) wireNotebookFields();
}

/* ---------- LEARN / Import & Sync: the admin forms, with their last result ---------- */
function renderImportRoom() {
  var out = learningState.lastOutput;
  var cards = pn("IMPORT COURSE", "", '<p class="note">A course manifest, or a resource folder with one in it.</p><form method="post" action="/operator/learning/import" style="display:grid;gap:10px">'
      + '<label class="f">MANIFEST OR RESOURCE PATH<input type="text" name="manifest_path" placeholder="learning/resources/udemy/course_name" required></label>'
      + '<button type="submit" class="btn main"><span>IMPORT</span></button></form>')
    + pn("PROGRESS SNAPSHOT", "", '<p class="note">Bring in progress saved from a provider page.</p><form method="post" action="/operator/learning/provider-progress" style="display:grid;gap:10px">'
      + '<label class="f">SNAPSHOT PATH<input type="text" name="snapshot_path" placeholder="learning/resources/youtube/course_name/progress_snapshot.json" required></label>'
      + '<label style="display:flex;gap:6px;align-items:center;font:500 11px var(--mono);color:var(--muted)"><input type="checkbox" name="dry_run" style="width:auto" checked> Dry run (preview only)</label>'
      + '<button type="submit" class="btn main"><span>SYNCHRONISE</span></button></form>')
    + pn("BOOT.DEV", "", '<p class="note">Re-count Boot.dev lessons from history. Never awards XP twice.</p><form method="post" action="/operator/learning/providers/bootdev/reconcile"><button type="submit" class="btn main"><span>RECONCILE BOOT.DEV</span></button></form>');
  setPage("custom", roomHead("Import & Sync", "Bring a course in, or pull progress from a provider.")
    + '<div class="imp-grid">' + cards + '</div>'
    + '<div style="margin-top:14px">' + pn("LAST RESULT", "", out ? '<pre class="imp-out">' + esc(out) + '</pre>' : empty("Results from the forms above show here.")) + '</div>');
}

/* ---------- TRAIN hub: the week's planner, XP by room, five rooms ---------- */
function renderTrainHub() {
  var tk = DATA.tasks || {}, ex = DATA.execution || {}, fl = DATA.flights || {}, ft = DATA.fitness || {};
  var hs = (DATA.analytics || {}).hub_summary || {};
  var day = todaysPlannerDay();
  var right = '<div class="hstats">' + hstat("XP LOGGED HERE", fmt(trainXp())) + hstat("GYM STREAK", (ft.current_streak || 0) + ' <small>days</small>')
    + (day ? '<a class="hcta" href="#train/ops"><span>LOG NOW · ' + esc(String(day.label || "").toUpperCase()) + '</span><b>' + esc(day.focus || "") + '</b></a>' : "") + '</div>';
  var week = (tk.days || []).map(function (d) {
    return '<div' + (d.key === todayKey() ? ' class="now"' : "") + '><b>' + esc(String(d.label || "").toUpperCase()) + '</b><span>' + esc(d.focus || "") + '</span></div>';
  }).join("") || empty("No planner days configured.");
  var byRoom = [["Gym", "fitness"], ["Journal", "journal"], ["Daily Ops", "tasks"], ["Projects", "execution"], ["Flight Deck", "flights"]]
    .map(function (r) { return [r[0], (hs[r[1]] || {}).xp || 0]; }).sort(function (a, b) { return b[1] - a[1]; });
  var maxXp = Math.max(1, byRoom[0] ? byRoom[0][1] : 1);
  var bars = byRoom.map(function (r) { return '<div><span>' + r[0] + '</span><i><u style="width:' + Math.round(r[1] / maxXp * 100) + '%"></u></i><em>' + fmt(r[1]) + '</em></div>'; }).join("");
  var map = '<section class="hub-map" aria-label="This week"><div class="hm-head"><span>THIS WEEK</span><span>planner focus</span></div><div class="weekl">' + week + '</div>'
    + '<div class="hm-head" style="margin-top:6px"><span>XP BY ROOM, ALL TIME</span></div><div class="hbars">' + bars + '</div></section>';

  var flights = (fl.summary || {}).total || 0;
  var aircraft = ((fl.aircraft || {}).real || []).length + ((fl.aircraft || {}).simulated || []).length;
  var waiting = ["real", "simulated"].reduce(function (s, k) { return s + ((fl.platforms || {})[k] || []).reduce(function (a, p) { return a + (p.clips_waiting || 0); }, 0); }, 0);
  var scopes = Object.keys(ex.xp_by_scope || {}).map(function (k) { return ex.xp_by_scope[k]; }).sort(function (a, b) { return a - b; });
  var habits = (ft.habits || []).slice(0, 6).map(function (h) { return ["L" + (h.level || 0), String(h.label || "").toLowerCase()]; });
  var routine = ft.todays_routine_day || null;
  var cards = roomCard({ n: "01", tag: (fl.hourly_xp_rate || 20) + " XP / HOUR", title: "Daily Ops", desc: "Planner sessions, hours on a capability", href: "#train/ops",
      body: rcStats([[(hs.tasks || {}).count || 0, "sessions"], [fmt((hs.tasks || {}).xp || 0), "XP"]]) })
    + roomCard({ n: "02", tag: scopes.length ? scopes.join(" / ") + " XP" : "BY SCOPE", title: "Projects", desc: "Builds and experiments, by scope", href: "#train/projects",
      body: rcStats([[(ex.records || []).length, "logged"], [fmt((hs.execution || {}).xp || 0), "XP"]]) })
    + roomCard({ n: "03", tag: waiting ? waiting + " CLIP" + (waiting === 1 ? "" : "S") + " WAITING" : "REAL + SIM", title: "Flight Deck", desc: "Real and sim flights, footage as evidence", href: "#train/flights", dashed: !flights,
      body: rcStats([[flights, "flights logged"], [aircraft, "aircraft"]]) })
    + roomCard({ n: "04", tag: routine ? String(ft.today_name || "").toUpperCase() + " · " + String(routine.focus || "").split("(")[0].trim().toUpperCase() : "REST DAY", title: "Gym", desc: "Daily habits, gym days and the body map", href: "#train/gym", span: true,
      body: habits.length ? rcStats(habits) : "" })
    + roomCard({ n: "05", tag: "30 XP / ENTRY", title: "Journal", desc: "Write it as you'd say it", href: "#train/journal",
      body: rcStats([[(hs.journal || {}).count || 0, "entries"], [fmt((hs.journal || {}).xp || 0), "XP"]]) });
  setPage("custom hubp", roomHead("Train", "Five rooms where XP is earned. Log it as it happens.", right)
    + '<div class="hub-grid">' + map + '<section class="rcards c3" aria-label="Rooms">' + cards + '</section></div>');
}

/* ---------- PROGRESS hub: attributes 0 to 1, four rooms ---------- */
function renderProgressHub() {
  var ov = DATA.overview || {}, an = DATA.analytics || {}, ch = DATA.challenges || {}, ac = DATA.achievements || {};
  var stats = an.stats || {}, ms = milestoneCounts();
  var right = '<div class="hstats">' + hstat("OVERALL", (ov.overall || 0).toFixed(2)) + hstat("TOTAL XP", fmt(ov.total_xp || 0)) + hstat("MILESTONES", ms.done, ms.total) + '</div>';
  var list = ORDER.map(function (k) { var s = stats[k] || {}; return { k: k, lvl: s.average_level || 0, xp: s.xp || 0 }; })
    .sort(function (a, b) { return (b.lvl - a.lvl) || (b.xp - a.xp); });
  var leaves = {};
  ORDER.forEach(function (k) {
    leaves[k] = (function count(n) { var kids = (n && n.children) || {}; var names = Object.keys(kids); return names.length ? names.reduce(function (s, x) { return s + count(kids[x]); }, 0) : (n ? 1 : 0); })((ov.tree || {})[k]);
  });
  var bars = list.map(function (s, i) {
    return '<div' + (i === 0 && s.lvl > 0 ? ' class="top"' : "") + '><div class="ab-h"><b>' + s.k + '</b><span><b>' + s.lvl.toFixed(2) + '</b> <small>· ' + fmt(s.xp) + ' XP' + (i === 0 && s.lvl > 0 ? " · strongest" : "") + '</small></span></div>' + pb(s.lvl * 100, i === 0) + '</div>';
  }).join("");
  var mostXp = list.slice().sort(function (a, b) { return b.xp - a.xp; })[0];
  var note = mostXp && list[0] && mostXp.k !== list[0].k && leaves[mostXp.k]
    ? '<p class="note">' + mostXp.k + ' has the most XP but spreads it over ' + leaves[mostXp.k] + ' skills, so it moves slowest.</p>' : "";
  var zero = list.filter(function (s) { return s.lvl === 0; }).map(function (s) { return s.k; });
  var map = '<section class="hub-map" aria-label="Attributes"><div class="hm-head"><span>ATTRIBUTES</span><span>0.00 to 1.00</span></div><div class="attrbars">' + bars + '</div>' + note
    + (zero.length ? '<div class="hm-foot"><div><small>UNTOUCHED</small><b>' + esc(zero.join(", ")) + ' at 0.00</b></div><a href="#progress/challenges">set a challenge &rarr;</a></div>' : "") + '</section>';

  var cats = ORDER.map(function (k) { return [k, Object.keys((((ov.tree || {})[k]) || {}).children || {}).length]; }).sort(function (a, b) { return b[1] - a[1]; });
  var totalLeaves = ORDER.reduce(function (s, k) { return s + leaves[k]; }, 0);
  var catbar = '<div class="catbar">' + cats.map(function (c) { return '<span style="flex:' + Math.max(1, c[1]) + '" title="' + c[0] + ': ' + c[1] + ' categories">' + c[0] + ' ' + c[1] + '</span>'; }).join("") + '</div>';
  var hs = an.hub_summary || {};
  var hubKeys = Object.keys(hs).sort(function (a, b) { return (hs[b].xp || 0) - (hs[a].xp || 0); });
  var awards = hubKeys.reduce(function (s, k) { return s + (hs[k].count || 0); }, 0);
  var nextLines = (ac.tracks || []).map(function (t) {
    var m = (t.milestones || []).filter(function (x) { return !x.unlocked; })[0];
    return m ? '<div class="kv"><span>' + esc(t.label) + ' · next <b>' + esc(m.title) + '</b> at L' + m.level_threshold + '</span><b>L' + (t.current_level || 0) + '</b></div>' : "";
  }).join("");
  var sugg = (ch.suggestions || [])[0];
  var active = (ch.active_goals || []).length;
  var cards = roomCard({ n: "01", tag: "7 STATS · " + totalLeaves + " SKILLS", title: "Skill Tree", desc: "Stat, category, group, skill. Skills with a page open it.", href: "#progress/tree",
      body: catbar + '<p>categories per stat</p>' })
    + roomCard({ n: "02", tag: hubKeys.length + " HUBS REPORTING", title: "Stats", desc: "XP over time, by hub and by category", href: "#progress/stats",
      body: rcStats(hubKeys.slice(0, 2).map(function (k) { return [fmt(hs[k].xp || 0), k + " XP"]; }).concat([[awards, "awards"]])) })
    + roomCard({ n: "03", tag: ms.done + " / " + ms.total + " CLEARED", title: "Achievements", desc: "Skill milestones and the Ogun titles they carry", href: "#progress/achievements",
      body: '<div style="display:grid;gap:6px">' + (nextLines || '<p>Every milestone cleared.</p>') + '</div>' })
    + roomCard({ n: "04", tag: active ? active + " ACTIVE" : "NONE ACTIVE", title: "Challenges", desc: "Timed XP goals you set yourself", href: "#progress/challenges", dashed: !active,
      body: rcStats([[active, "active"], [(ch.expired_goals || []).length, "expired"], [(ch.completed_goals || []).length, "completed"]])
        + (sugg ? '<p>Suggested: ' + esc(sugg.title || sugg.label || "") + ' · ' + fmt(sugg.target_xp || 50) + ' XP in ' + (sugg.duration_days || 7) + ' days</p>' : "") });
  setPage("custom hubp", roomHead("Progress", "What the work has added up to, and what to aim at next.", right)
    + '<div class="hub-grid">' + map + '<section class="rcards" aria-label="Rooms">' + cards + '</section></div>');
}

/* ---------- analytics: cards + a cumulative-XP-over-time graph, ported
 * from the mockup's anChart(), driven by stat_timeseries.points (t/stat/cum
 * from operator_analytics.py's _stat_timeseries_hub_summary_and_activity,
 * same field names as every other real consumer of that data). ---------- */
var STC = { CON: "#ff8a7a", INT: "#70ffb4", STR: "#ffcf5c", DEX: "#67e8f9", DISC: "#c4a3ff", WILL: "#ff9de2", SPIRIT: "#a3e635" };
var anView = "cards", anStat = null;
function anChart(an) {
  var pts = ((an.stat_timeseries || {}).points) || [];
  var final = (an.stat_timeseries || {}).final_cumulative || {};
  if (!pts.length) return empty("No XP history yet.");
  var W = 620, H = 250, L = 44, R = 12, T = 12, B = 26;
  var ts = pts.map(function (p) { return Date.parse(p.t); });
  var t0 = Math.min.apply(null, ts), t1 = Math.max.apply(null, ts);
  var ym = Math.max.apply(null, ORDER.map(function (k) { return final[k] || 0; })) || 1;
  var X = function (t) { return L + (t - t0) / Math.max(1, t1 - t0) * (W - L - R); };
  var Y = function (v) { return T + (1 - v / ym) * (H - T - B); };
  var s = "";
  [0, 0.5, 1].forEach(function (f) {
    var y = Y(ym * f);
    s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + y + '" y2="' + y + '" stroke="rgba(255,255,255,.1)"/><text x="' + (L - 6) + '" y="' + (y + 3) + '" text-anchor="end" font-size="10" fill="#8eaa9b" font-family="IBM Plex Mono,monospace">' + fmt(Math.round(ym * f)) + '</text>';
  });
  var d0 = new Date(t0), d1 = new Date(t1);
  var mf = function (d) { return d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }); };
  s += '<text x="' + L + '" y="' + (H - 6) + '" font-size="10" fill="#8eaa9b" font-family="IBM Plex Mono,monospace">' + mf(d0) + '</text><text x="' + (W - R) + '" y="' + (H - 6) + '" text-anchor="end" font-size="10" fill="#8eaa9b" font-family="IBM Plex Mono,monospace">' + mf(d1) + '</text>';
  var dots = "";
  ORDER.forEach(function (k) {
    var P = pts.filter(function (p) { return p.stat === k; });
    if (!P.length) return;
    var dim = anStat && anStat !== k;
    var d = "M" + X(Date.parse(P[0].t)).toFixed(1) + " " + Y(0).toFixed(1);
    P.forEach(function (p) { d += "H" + X(Date.parse(p.t)).toFixed(1) + "V" + Y(p.cum).toFixed(1); });
    d += "H" + (W - R);
    s += '<path d="' + d + '" fill="none" stroke="' + STC[k] + '" stroke-width="2" opacity="' + (dim ? 0.25 : 1) + '"><title>' + k + " " + fmt(final[k] || 0) + ' XP</title></path>';
    // real per-point hover targets: a small visible dot plus a larger
    // invisible hit circle (easier to land the cursor on) carrying the
    // point's date/stat/value as data-* attrs, read by the mousemove
    // handler wired below in renderAnalytics(). Skipped for a dimmed
    // (unselected) stat so hover stays scoped to what's actually visible.
    if (!dim) {
      P.forEach(function (p) {
        var cx = X(Date.parse(p.t)).toFixed(1), cy = Y(p.cum).toFixed(1);
        dots += '<circle class="an-hit" cx="' + cx + '" cy="' + cy + '" r="9" data-t="' + esc(p.t) + '" data-stat="' + k + '" data-cum="' + p.cum + '"/>'
          + '<circle class="an-dot" cx="' + cx + '" cy="' + cy + '" r="2.5" fill="' + STC[k] + '"/>';
      });
    }
  });
  s += dots;
  return '<div class="an-chart-wrap"><svg viewBox="0 0 ' + W + ' ' + H + '" width="100%" preserveAspectRatio="none" role="img" aria-label="Cumulative XP over time by attribute">' + s + '</svg><div class="an-tip" id="an-tip"></div></div>'
    + '<div class="lg">' + ORDER.map(function (k) { return '<button type="button" data-lg="' + k + '" class="' + (anStat === k ? "on" : "") + '"><i style="background:' + STC[k] + '"></i>' + k + ' <span>' + fmt(final[k] || 0) + '</span></button>'; }).join("") + '</div>';
}
function renderAnalytics() {
  var an = DATA.analytics;
  if (!an) { setPage("g1", pn("ANALYTICS", "", empty(DATA.analytics_error || "Analytics data unavailable."))); return; }
  var stats = an.stats || {};
  var statCards = ORDER.map(function (k) {
    var s = stats[k] || { xp: 0, average_level: 0 };
    return '<button type="button" class="sc' + (anStat === k ? " on" : "") + '" data-stat="' + k + '"><span>' + k + '</span><b>' + s.average_level.toFixed(2) + '</b><i class="pb"><u style="width:' + Math.round((s.average_level - Math.floor(s.average_level)) * 100) + '%"></u></i><small>' + fmt(s.xp) + ' XP</small></button>';
  }).join("");
  var body = statCards ? '<div class="sgrid">' + statCards + '</div>' : "";
  if (anView === "graph") { body = anChart(an); }
  else if (anStat) {
    var cats = (an.full_category_rollup || {})[anStat] || [];
    body += '<div class="sec" style="margin-top:6px">' + anStat + ' CATEGORIES</div>' + (cats.length ? cats.slice().sort(function (a, b) { return (b.xp || 0) - (a.xp || 0); }).map(function (c) {
      return '<div class="hb" style="grid-template-columns:1fr 60px 70px"><span title="' + esc(c.category || "") + '">' + esc((c.category || "").toUpperCase()) + '</span><em>' + (c.average_level || 0).toFixed(2) + '</em><em>' + fmt(c.xp || 0) + ' XP</em></div>';
    }).join("") : empty("No category breakdown for " + anStat + " yet.")) + '<a class="btn" href="#progress/tree/' + anStat + '"><span>OPEN ' + anStat + ' TREE</span></a>';
  }
  var hubs = Object.keys(an.hub_summary || {}).map(function (h) {
    var v = an.hub_summary[h];
    return '<a class="hubc" href="' + hubHref(h) + '"><span>' + h.toUpperCase() + '</span><b>' + fmt(v.xp) + ' XP</b><small>' + v.count + ' awards</small></a>';
  }).join("");
  var topCats = (an.category_rollup || []).slice(0, 10).map(function (c) {
    return '<div class="hb"><span>' + esc(c.name || c.category || "") + '</span><div class="pb"><i style="width:' + Math.round((c.average_level ? (c.average_level - Math.floor(c.average_level)) * 100 : 0)) + '%"></i></div><em>' + fmt(c.xp || 0) + ' XP</em></div>';
  }).join("") || empty("No category data yet.");
  var timeline = (an.timeline || []).slice(0, 15).map(function (t) {
    return '<div><span>' + esc((t.hub || "").toUpperCase()) + '</span><span>' + esc(t.label || "") + '</span><em>+' + fmt(t.xp || 0) + '</em></div>';
  }).join("") || empty("No recent activity.");
  var toggle = '<span class="seg" style="display:inline-flex"><button type="button" data-av="cards" class="' + (anView === "cards" ? "on" : "") + '" style="padding:1px 10px">CARDS</button><button type="button" data-av="graph" class="' + (anView === "graph" ? "on" : "") + '" style="padding:1px 10px">GRAPH</button></span>';
  setPage("an",
    pn("MAIN STATS", toggle, body, "sp2")
    + pn("HUBS", "", '<div class="hubs">' + hubs + '</div>')
    + pn("RECENT ACTIVITY", "", '<div class="tl">' + timeline + '</div>')
    + pn("TOP CATEGORIES", "", topCats)
  );
  page.onclick = function (e) {
    var v = e.target.closest("[data-av]"), s = e.target.closest("[data-stat]"), g = e.target.closest("[data-lg]");
    if (v) { anView = v.dataset.av; renderAnalytics(); }
    else if (s) { anStat = anStat === s.dataset.stat ? null : s.dataset.stat; renderAnalytics(); }
    else if (g) { anStat = anStat === g.dataset.lg ? null : g.dataset.lg; renderAnalytics(); }
  };
  if (anView === "graph") {
    var chartWrap = page.querySelector(".an-chart-wrap"), tip = $("an-tip");
    if (chartWrap && tip) {
      chartWrap.addEventListener("mousemove", function (e) {
        var hit = e.target.closest(".an-hit");
        if (!hit) { tip.style.display = "none"; return; }
        var when = new Date(hit.dataset.t);
        var df = isNaN(when.getTime()) ? hit.dataset.t : when.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
        tip.innerHTML = '<b>' + esc(hit.dataset.stat) + '</b><small>' + esc(df) + '</small><em>' + fmt(Number(hit.dataset.cum) || 0) + ' XP</em>';
        var box = chartWrap.getBoundingClientRect();
        tip.style.left = Math.min(box.width - 10, e.clientX - box.left + 12) + "px";
        tip.style.top = Math.max(0, e.clientY - box.top - 34) + "px";
        tip.style.display = "block";
      });
      chartWrap.addEventListener("mouseleave", function () { tip.style.display = "none"; });
    }
  }
}

/* ---------- achievements ---------- */
function renderAchievements() {
  var ac = DATA.achievements;
  if (!ac) { setPage("g1", pn("ACHIEVEMENTS", "", empty(DATA.achievements_error || "Achievements data unavailable."))); return; }
  var tracks = (ac.tracks || []).map(function (t) {
    var ms = (t.milestones || []).map(function (m) {
      return '<div class="ach' + (m.unlocked ? " done" : "") + '"><div class="ic"><i>L' + m.level_threshold + '</i></div><b>' + esc(m.title) + '</b><small>' + m.current_xp_display + ' / ' + m.xp_needed_display + ' XP</small><div class="pb"><i style="width:' + (m.progress_percentage || 0) + '%"></i></div></div>';
    }).join("");
    var cs = (t.courses || []).map(function (c) {
      return '<div class="ach' + (c.unlocked ? " done" : "") + '"><div class="ic"><i>C</i></div><b>' + esc(c.title) + '</b><small>' + esc(c.course_status || "") + '</small></div>';
    }).join("");
    return pn(t.label, t.current_xp_display + " XP / L" + t.current_level, (ms || empty("No milestones.")) + cs);
  }).join("");
  setPage("g3", tracks || empty("No achievement tracks yet."));
}

/* ---------- skill tree: horizontal cascading columns, ported from the
 * mockup's own V.tree() - each depth is its own .col, clicking a row at
 * depth N replaces the path from N onward and the columns to the right
 * re-render, same side-by-side cascade as the approved mockup. ---------- */
var treeState = { stat: "INT", path: [] };
function nodeXp(node) { return sumXp(node); }
function bestChainFrom(node) {
  var path = [];
  while (node && node.children && Object.keys(node.children).length) {
    var kids = node.children, bestName = null, bestAvg = -1;
    Object.keys(kids).forEach(function (name) {
      var avg = kids[name].average_level || 0;
      if (avg > bestAvg) { bestAvg = avg; bestName = name; }
    });
    if (bestName == null) break;
    path.push(bestName);
    node = kids[bestName];
  }
  return path;
}
function renderTree(initial) {
  if (initial && initial !== treeState.stat) { treeState = { stat: initial, path: [] }; }
  var ov = DATA.overview || {};
  var tree = ov.tree || {};
  var statAvg = function (k) { return ((tree[k] || {}).average_level || 0).toFixed(2); };
  var tabs = ORDER.map(function (s) {
    return '<button type="button" data-s="' + s + '" class="' + (s === treeState.stat ? "on" : "") + '">' + s + '<small>' + statAvg(s) + '</small></button>';
  }).join("");

  if (!treeState.path.length) {
    treeState.path = bestChainFrom(tree[treeState.stat]);
  }

  var slugs = ov.capability_slugs || {};
  var cols = "", node = tree[treeState.stat], lvl = 0, crumb = [treeState.stat], picked = null;
  while (node && node.children && Object.keys(node.children).length) {
    var kids = node.children;
    var names = Object.keys(kids);
    var selName = treeState.path[lvl];
    var rows = names.map(function (name) {
      var c = kids[name];
      var hasKids = c.children && Object.keys(c.children).length;
      if (!hasKids) {
        // A skill with its own capability page opens it (#learn/concepts/<slug>);
        // any other skill shows its details under the columns.
        var slug = c.competency_id ? slugs[c.competency_id] : null;
        if (name === selName) picked = { name: name, node: c, slug: slug };
        return '<button type="button" class="row' + (name === selName ? " sel" : "") + (c.xp ? "" : " dim") + '" data-l="' + lvl + '" data-n="' + esc(name) + '"' + (slug ? ' data-skill="' + esc(slug) + '"' : "") + '>' + mini(c.level_progress || 0, c.level || 0) + '<b>' + esc(name) + '</b><small>' + fmt(c.xp || 0) + ' XP' + (slug ? " · page" : "") + '</small><span class="r">' + (slug ? "&rsaquo;" : (c.xp ? Math.round(c.level_progress || 0) + "%" : "-")) + '</span></button>';
      }
      var count = Object.keys(c.children).length;
      var avg = c.average_level || 0;
      return '<button type="button" class="row' + (name === selName ? " sel" : "") + '" data-l="' + lvl + '" data-n="' + esc(name) + '"><div style="width:6px"></div><b>' + esc(name) + '</b><small>' + count + ' groups</small><span class="r">' + avg.toFixed(2) + '</span></button>';
    }).join("");
    cols += '<div class="col">' + (rows || empty("Nothing here yet.")) + '</div>';
    var nextName = treeState.path[lvl];
    var next = nextName ? kids[nextName] : null;
    if (next && next.children && Object.keys(next.children).length) {
      crumb.push(nextName); node = next; lvl++;
    } else {
      node = null;
    }
  }

  var detail = "";
  if (picked) {
    var pn_ = picked.node;
    detail = '<div class="tree-detail"><div><b>' + esc(picked.name) + '</b><small>' + esc(crumb.concat([picked.name]).join(" / ")) + '</small></div>'
      + '<div class="kv"><span>Level</span><b>' + (pn_.level || 0) + '</b></div>'
      + '<div class="kv"><span>XP</span><b>' + fmt(pn_.xp || 0) + '</b></div>'
      + '<div class="kv"><span>To next level</span><b>' + fmt(pn_.xp_to_next_level || 0) + ' XP</b></div>'
      + '<div class="btns h"><a class="btn" href="#train/ops"><span>LOG HOURS</span></a><a class="btn" href="#train/projects"><span>LOG PROJECT</span></a></div></div>';
  }
  setPage("g1 fill",
    pn("SKILL TREE", esc(crumb.join(" / ")), '<div class="tabs">' + tabs + '</div><div class="cols">' + cols + '</div>' + detail + '<p class="note">Click a group to open it. Skills marked &rsaquo; open their own page; other skills show their details here. Dim rows have no XP yet.</p>')
  );
  page.onclick = function (e) {
    var s = e.target.closest("[data-s]"), r = e.target.closest("[data-l]");
    if (s) { treeState = { stat: s.dataset.s, path: [] }; renderTree(); return; }
    if (r && r.dataset.skill) { location.hash = "#learn/concepts/" + encodeURIComponent(r.dataset.skill); return; }
    if (r) {
      var lvl2 = +r.dataset.l;
      treeState.path = treeState.path.slice(0, lvl2).concat([r.dataset.n]);
      renderTree();
    }
  };
}

/* ---------- POST helper: fetch JSON, refetch data, re-render, toast ---------- */
function postJSON(url, body, viewAfter) {
  fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
    .then(function (res) {
      if (!res.ok) { toast(res.d && res.d.error ? res.d.error : "That didn't save."); return; }
      toast("Saved");
      return fetchData(DAY).then(function () {
        route();
      });
    })
    .catch(function () { toast("Network error - nothing saved."); });
}

/* ---------- 3D model hotspots (fitness) ---------- */
function positionHotspots() {
  if (!mv || root.getAttribute("data-view") !== "fitness") return;
  document.querySelectorAll(".hs[data-hotspot]").forEach(function (b) {
    var cat = ((DATA.fitness && DATA.fitness.muscular_strength_categories) || []).filter(function (c) { return c.hotspot === b.dataset.hotspot; })[0];
    if (!cat) return;
    b.setAttribute("slot", "hotspot-" + cat.hotspot);
    b.setAttribute("data-position", cat.position);
    b.setAttribute("data-normal", cat.normal);
    mv.appendChild(b);
  });
}

/* ---------- router ---------- */
function parseRoute() {
  var parts = (location.hash || "#overview").slice(1).split("/").filter(function (p) { return p !== ""; });
  var head = parts[0] || "overview";
  if (LEGACY_ROUTES[head]) {
    parts = LEGACY_ROUTES[head].split("/").concat(parts.slice(1));
    head = parts[0];
    history.replaceState(null, "", location.pathname + location.search + "#" + parts.join("/"));
  }
  var w = WING_BY_KEY[head];
  if (!w) return { wing: null, room: null, extra: [], crumbExtra: null };
  var room = parts[1] && w.rooms.some(function (r) { return r[0] === parts[1]; }) ? parts[1] : null;
  return { wing: head, room: room, extra: room ? parts.slice(2) : [], crumbExtra: null };
}
function route() {
  // A redirect back from a form sets the hash before the first data fetch
  // has finished; that hashchange used to run here with no data and throw.
  // The fetch calls route() itself once data arrives.
  if (!DATA) return;
  RT = parseRoute();
  closeDet();
  // Each view sets its own page.onclick. Clear the last one first, so a
  // view that doesn't set one never runs another view's handler.
  page.onclick = null;
  var key = RT.wing ? RT.wing + (RT.room ? "/" + RT.room : "") : "overview";
  var isSkill = key === "learn/concepts" && !!RT.extra[0];
  if (isSkill) {
    if (lastHash && lastHash.indexOf("#learn/concepts/") !== 0) skillCameFrom = lastHash.indexOf("#progress/tree") === 0 ? lastHash : null;
  } else skillCameFrom = null;
  if (lastHash !== location.hash) page.scrollTop = 0;
  lastHash = location.hash;
  root.setAttribute("data-view", !RT.wing ? "overview" : !RT.room ? "hub" : isSkill ? "skill" : ROOM_VIEW[key]);
  if (RT.wing) root.setAttribute("data-wing", RT.wing); else root.removeAttribute("data-wing");
  renderChrome();
  switch (key) {
    case "overview": renderOverview(); return;
    case "learn": renderLearnHub(); return;
    case "learn/library": renderLibrary(); return;
    case "learn/concepts": if (isSkill) renderSkillPage(RT.extra[0]); else renderConceptRoom(); return;
    case "learn/notebook": renderNotebookRoom(); return;
    case "learn/import": renderImportRoom(); return;
    case "train": renderTrainHub(); return;
    case "train/ops": renderTasks(); return;
    case "train/projects": renderExecution(); return;
    case "train/flights": renderFlights(); return;
    case "train/gym": renderFitness(); setTimeout(positionHotspots, 300); return;
    case "train/journal": renderJournal(); return;
    case "progress": renderProgressHub(); return;
    case "progress/tree": renderTree(RT.extra[0] || treeState.stat); return;
    case "progress/stats": renderAnalytics(); return;
    case "progress/achievements": renderAchievements(); return;
    case "progress/challenges": renderChallenges(); return;
  }
}
window.addEventListener("hashchange", route);

/* ---------- boot ---------- */
var RETURN_EXTRA = "";  // one-shot query string for the first data fetch after a redirect
function fetchData(dayKey) {
  DAY = dayKey || DAY;
  var url = "/operator/hud/data" + (DAY ? "?day=" + encodeURIComponent(DAY) : "");
  if (RETURN_EXTRA) { url += (url.indexOf("?") < 0 ? "?" : "&") + RETURN_EXTRA; RETURN_EXTRA = ""; }
  return fetch(url).then(function (r) { return r.json(); }).then(function (d) {
    DATA = d; DAY = d.day_key;
    return d;
  });
}
function handleReturnParams() {
  var qs = new URLSearchParams(location.search);
  var hudView = qs.get("hud_view");
  var error = qs.get("error"), output = qs.get("output"), logged = qs.get("logged"), day = qs.get("day");
  var created = qs.get("created");
  if (error) toast(error);
  else if (logged) toast("Logged");
  else if (created) toast("Saved");
  else if (output) toast(output.split("\n")[0]);
  // The Journal's "just saved / couldn't save" banner is built server-side
  // from these two params. They used to be dropped here, so the banner never
  // showed after saving an entry. Pass them to the first data fetch.
  if ((created || error) && (hudView === "journal" || hudView === "train/journal")) {
    RETURN_EXTRA = [created ? "created=" + encodeURIComponent(created) : "", error ? "error=" + encodeURIComponent(error) : ""].filter(Boolean).join("&");
  }
  if (output && hudView === "learn/import") learningState.lastOutput = output;
  if (day) DAY = day;
  if (hudView) location.hash = "#" + hudView;
  if (qs.toString()) history.replaceState(null, "", location.pathname + location.hash);
}
handleReturnParams();
fetchData(DAY).then(function () {
  $("loading").style.visibility = "hidden";
  route();
}).catch(function () {
  $("loading").textContent = "COULD NOT LOAD OPERATOR DATA";
});
})();
