// Manuals study app — front end (no external libraries; works offline apart from the Claude API call).
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
// every request carries the per-start token (the local server refuses changes from anywhere else)
const TOKEN = document.querySelector('meta[name="pz-token"]')?.content || "";
const _fetch = window.fetch.bind(window);
window.fetch = (u, opt = {}) => _fetch(u, { ...opt, headers: { ...(opt.headers || {}), "X-PZ-Token": TOKEN } });
const api = async (u, opt) => { const r = await fetch(u, opt); if (!r.ok) throw new Error(`${r.status} ${await r.text()}`); return r.json(); };

const state = { aircraft: "", conv: null, busy: false, fleet: [], manuals: [] };

// ---------------- header: tabs, aircraft, health ----------------
document.querySelectorAll("nav .tab").forEach(b => b.onclick = () => {
  document.querySelectorAll("nav .tab").forEach(x => x.classList.toggle("active", x === b));
  document.querySelectorAll(".pane").forEach(p => p.classList.toggle("active", p.id === b.dataset.tab));
  if (b.dataset.tab === "history") loadHistory();
  if (b.dataset.tab === "docs") loadDocs();
});

async function init() {
  state.fleet = await api("/api/fleet");
  const sel = $("#aircraft");
  for (const variant of [...new Set(state.fleet.map(f => f.variant))]) {
    const g = document.createElement("optgroup"); g.label = variant;
    state.fleet.filter(f => f.variant === variant).forEach(f =>
      g.append(new Option(`${f.reg}${f.radar ? "  · " + f.radar : ""}`, f.reg)));
    sel.append(g);
  }
  if (!state.fleet.length) $("label.ac").hidden = true;    // no fleet table in this library
  sel.value = localStorage.getItem("aircraft") || "";
  $("#effort").value = localStorage.getItem("effort") || "low";
  await fillModels();
  $("#model").value = [...$("#model").options].some(o => o.value === localStorage.getItem("model")) ? localStorage.getItem("model") : $("#model").value;
  $("#model").onchange = () => { localStorage.setItem("model", $("#model").value); state.conv = null; };
  $("#effort").onchange = () => localStorage.setItem("effort", $("#effort").value);
  sel.onchange = () => { localStorage.setItem("aircraft", sel.value); setAircraft(sel.value, true); };
  setAircraft(sel.value, false);

  state.manuals = await api("/api/manuals");
  const ms = $("#manual");
  state.manuals.forEach(m => ms.append(new Option(
    `${m.manual} — Rev ${m.rev_label}${m.status !== "current" ? " (ARCHIVED)" : ""}`, m.rev_id)));
  ms.onchange = () => loadToc(+ms.value);
  loadToc(+ms.value);

  loadBudget();
  loadDocs();
  const st = await api("/api/status");
  $("#health").innerHTML = [
    st.api_key ? "Claude ✓" : `<span class="bad" title="Put the key in ${esc(st.key_file)}">No API key</span>`,
    st.search.meaning ? "Search ✓" : `<span class="bad" title="The search index was built with an older model — re-index it (Documents tab). Until then: keyword search only.">Keyword search only</span>`,
  ].join(" · ");
}

function setAircraft(reg, fresh) {
  state.aircraft = reg;
  const f = state.fleet.find(x => x.reg === reg);
  $("#acinfo").textContent = f ? `${f.variant} · ${f.model} · radar ${f.radar || "?"}` : (state.fleet.length ? `answers cover all ${state.fleet.length} aircraft` : "");
  if (fresh && state.conv) { state.conv = null; note("Aircraft changed — new conversation."); }
  if (curSection) openSection(curSection, false);
}

// ---------------- splitter ----------------
(() => {
  const sp = $("#splitter"), left = $("#left");
  sp.onmousedown = e => {
    e.preventDefault();
    const move = ev => left.style.width = Math.max(320, Math.min(window.innerWidth - 300, ev.clientX)) + "px";
    const up = () => { document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); fitPage(); };
    document.addEventListener("mousemove", move); document.addEventListener("mouseup", up);
  };
})();

// ---------------- markdown (small, safe: escape first) ----------------
function inline(s) {
  return s.replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<i>$2</i>");
}
function md(src) {
  const lines = esc(src).split("\n"); let out = "", list = null, para = [];
  const flushP = () => { if (para.length) { out += `<p>${inline(para.join(" "))}</p>`; para = []; } };
  const flushL = () => { if (list) { out += `</${list}>`; list = null; } };
  for (const l of lines) {
    let m;
    if ((m = l.match(/^\s*#{1,6}\s+(.*)/))) { flushP(); flushL(); out += `<h4>${inline(m[1])}</h4>`; }
    else if ((m = l.match(/^\s*[-*•]\s+(.*)/))) { flushP(); if (list !== "ul") { flushL(); out += "<ul>"; list = "ul"; } out += `<li>${inline(m[1])}</li>`; }
    else if ((m = l.match(/^\s*\d+[.)]\s+(.*)/))) { flushP(); if (list !== "ol") { flushL(); out += "<ol>"; list = "ol"; } out += `<li>${inline(m[1])}</li>`; }
    else if (!l.trim()) { flushP(); flushL(); }
    else if (list) { out = out.replace(/<\/li>$/, " " + inline(l.trim()) + "</li>"); }
    else para.push(l.trim());
  }
  flushP(); flushL();
  return out;
}

// ---------------- Ask ----------------
const thread = $("#thread");
function note(t) { const d = document.createElement("div"); d.className = "status"; d.textContent = t; thread.append(d); }
function scrollDown() { thread.scrollTop = thread.scrollHeight; }

$(".examples").onclick = e => { if (e.target.tagName === "BUTTON") { $("#q").value = e.target.textContent; askNow(); } };
$("#askform").onsubmit = e => { e.preventDefault(); askNow(); };
$("#q").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); askNow(); } };
$("#newchat").onclick = () => { state.conv = null; thread.innerHTML = ""; speechSynthesis.cancel(); clearViewer(); };

// One Q&A on screen. Used live (streaming) and for saved answers from History (no API call).
// Answer model: blocks [{text, refs:[n]}]; refs numbered per answer, de-duplicated by chunk+page+text.
function qaBox(container, q, meta) {
  const u = document.createElement("div"); u.className = "msg user"; u.textContent = q;
  if (meta) { const s = document.createElement("div"); s.className = "qmeta"; s.textContent = meta; u.append(s); }
  const m = document.createElement("div"); m.className = "msg bot";
  m.innerHTML = `<div class="statuses"></div><div class="answer"></div><div class="refs"></div><div class="cost"></div>`;
  container.append(u, m);
  const box = { m, blocks: new Map(), refs: [], refKey: new Map() };
  box.render = () => {
    let s = "";
    for (const b of box.blocks.values()) {
      s += b.text;
      if (b.refs.length) s += b.refs.map(n => `\u0000${n}\u0000`).join("");
    }
    $(".answer", m).innerHTML = md(s).replace(/\u0000(\d+)\u0000/g, (_, n) => {
      const r = box.refs[n - 1];
      return `<a class="cite${r.status !== "current" ? " arch" : ""}" data-n="${n}" title="${esc(r.label)} — ${esc(r.applicability)}">${n}</a>`;
    });
    $(".refs", m).innerHTML = box.refs.map((r, i) =>
      `<div data-n="${i + 1}"><b>[${i + 1}]</b> ${esc(r.manual)} ${esc(r.section)} ${esc(r.title)} — ${esc(r.printed_ref || r.page_ref)}` +
      ` <span class="badge">Applies: ${esc(r.applicability)}</span>` +
      (r.status !== "current" ? ` <span class="badge arch">ARCHIVED Rev ${esc(r.rev)}</span>` : "") +
      (r.located ? "" : ` <span class="badge notloc" title="The exact words could not be pinned on the page — the page is shown">page only</span>`) +
      `</div>`).join("");
  };
  box.block = b => box.blocks.get(b) || box.blocks.set(b, { text: "", refs: [] }).get(b);
  box.cite = (b, r) => {
    const k = `${r.chunk}|${r.page}|${r.cited_text}`;
    let n = box.refKey.get(k);
    if (!n) { box.refs.push(r); n = box.refs.length; box.refKey.set(k, n); }
    const bl = box.block(b); if (!bl.refs.includes(n)) bl.refs.push(n);
    return n;
  };
  m.addEventListener("click", e => {
    const t = e.target.closest("[data-n]"); if (!t) return;
    document.querySelectorAll("a.cite.active").forEach(a => a.classList.remove("active"));
    if (t.tagName === "A") t.classList.add("active");
    openRef(box.refs[t.dataset.n - 1]);
  });
  return box;
}

async function askNow() {
  const q = $("#q").value.trim();
  if (!q || state.busy) return;
  await state.ready;                    // the model menu is filled during start-up — never read it before
  if ($("#model").value === "search") return searchAnswer(q);
  $(".hint")?.remove();
  state.busy = true; $("#send").disabled = true; $("#q").value = "";
  speechSynthesis.cancel();
  const box = qaBox(thread, q), m = box.m, u = m.previousElementSibling;
  let overBudget = false;
  scrollDown();
  const working = document.createElement("div"); working.className = "status working"; working.textContent = "Working…";
  $(".statuses", m).append(working);
  const rec = { question: q, aircraft: state.aircraft, model: $("#model").value, effort: $("#effort").value, errors: [] };

  try {
    const res = await fetch("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, conv: state.conv, aircraft: state.aircraft, effort: rec.effort, model: rec.model }) });
    const reader = res.body.getReader(), dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const line = buf.slice(0, i); buf = buf.slice(i + 2);
        if (!line.startsWith("data: ")) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.t === "conv") state.conv = ev.conv;
        else if (ev.t === "over_budget") { overBudget = true; }
        else if (ev.t === "block") box.block(ev.b);
        else if (ev.t === "text") { working.remove(); box.block(ev.b).text += ev.d; box.render(); }
        else if (ev.t === "cite") { const first = !box.refs.length; box.cite(ev.b, ev.ref); if (first) openRef(ev.ref); box.render(); }
        else if (ev.t === "status") { const d = document.createElement("div"); d.className = "status"; d.textContent = ev.d; $(".statuses", m).append(d); }
        else if (ev.t === "error") { rec.errors.push(ev.d); const d = document.createElement("div"); d.className = "err"; d.textContent = ev.d; m.append(d); }
        else if (ev.t === "done" && ev.cost !== undefined) {
          Object.assign(rec, { cost: ev.cost, secs: ev.secs, conv: ev.conv });
          $(".cost", m).textContent = ev.cost == null ? `${ev.secs}s · cost unknown (no price set for this model)`
            : `${ev.secs}s · $${ev.cost.toFixed(3)} (conversation $${ev.conv_cost.toFixed(3)})`;
        }
        scrollDown();
      }
    }
  } catch (e) {
    const d = document.createElement("div"); d.className = "err"; d.textContent = "Connection error: " + e.message; m.append(d);
  }
  working.remove();
  state.busy = false; $("#send").disabled = false;
  if (overBudget) {                  // monthly budget reached → answered free instead (server refused the API call)
    u.remove(); m.remove(); $("#q").value = q;
    await searchAnswer(q, "Monthly budget reached — free search answer (no API call). Change the budget in the header.");
    loadBudget(); return;
  }
  loadBudget();
  if ([...box.blocks.values()].some(b => b.text.trim())) {   // keep it in History (local file on this laptop)
    rec.blocks = [...box.blocks.values()]; rec.refs = box.refs;
    fetch("/api/history", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(rec) })
      .then(() => { historyStale = true; }).catch(() => {});
  }
  if ($("#speak").checked) speak();
}

// ---------------- Free answer: search only, no API call ----------------
async function searchAnswer(q, why) {
  $(".hint")?.remove();
  state.busy = true; $("#send").disabled = true; $("#q").value = "";
  speechSynthesis.cancel();
  const box = qaBox(thread, q), m = box.m;
  const st = document.createElement("div"); st.className = "status free";
  st.textContent = why || "Search only — the best passages from the manuals (free, no AI). Click a reference to see it on the page.";
  $(".statuses", m).append(st);
  scrollDown();
  try {
    const hits = await api("/api/search_answer", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, aircraft: state.aircraft }) });
    if (!hits.length) box.block(0).text = "Nothing found in the manuals for that — try other words.";
    hits.forEach((h, i) => {
      const r = h.ref;
      box.block(`${i}t`).text = (i ? "\n\n" : "") + `**${r.manual} ${r.section} ${r.title}** · applies to: ${r.applicability} `;
      box.cite(`${i}t`, r);                           // reference chip right after its own title
      box.block(`${i}e`).text = `\n\n${h.excerpt}`;
    });
    box.render();
    if (hits[0]) openRef(hits[0].ref);
    $(".cost", m).textContent = "free";
    fetch("/api/history", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q, aircraft: state.aircraft, model: "search", cost: 0, secs: 0,
                             blocks: [...box.blocks.values()], refs: box.refs, errors: [] }) })
      .then(() => { historyStale = true; }).catch(() => {});
  } catch (e) {
    const d = document.createElement("div"); d.className = "err"; d.textContent = "Search failed: " + e.message; m.append(d);
  }
  state.busy = false; $("#send").disabled = false; scrollDown();
}

// ---------------- Monthly budget (header) ----------------
async function loadBudget() {
  const b = await api("/api/budget");
  const el = $("#budget");
  el.textContent = b.budget != null ? `This month $${b.spent.toFixed(2)} of $${b.budget.toFixed(2)}` : `This month $${b.spent.toFixed(2)} · set budget`;
  el.classList.toggle("over", !!b.over);
  el.title = b.over ? "Budget reached — Ask answers free (search only) until next month. Click to change."
                    : "Click to set a monthly budget. When it is reached, Ask answers free (search only).";
}
$("#budget").onclick = async () => {
  const cur = (await api("/api/budget")).budget;
  const v = prompt("Monthly budget for Claude answers, in US$ (empty = no budget):", cur ?? "");
  if (v === null) return;
  await api("/api/budget", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ budget: v.trim() ? parseFloat(v) : null }) });
  loadBudget();
};

// ---------------- History (saved Q&A, opened without any API call) ----------------
let historyStale = true, historyRows = [];
async function loadHistory() {
  if (historyStale) { historyRows = await api("/api/history"); historyStale = false; }
  const f = $("#hq").value.trim().toLowerCase();
  const rows = historyRows.filter(r => !f || r.question.toLowerCase().includes(f));
  $("#hlist").innerHTML = rows.map(r => `<div class="hit" data-id="${esc(r.id)}"><div class="t">${esc(r.question)}</div>` +
    `<div class="x">${esc(r.at.replace("T", " ").slice(0, 16))} · ${esc(r.aircraft || "whole fleet")}` +
    `${r.cost != null ? " · $" + r.cost.toFixed(3) : ""}</div></div>`).join("") ||
    `<div class="hint">${f ? "No match." : "No questions yet — answers are saved here automatically."}</div>`;
}
$("#hq").oninput = () => loadHistory();
$("#hlist").onclick = async e => {
  const el = e.target.closest(".hit[data-id]"); if (!el) return;
  document.querySelectorAll("#hlist .hit.sel").forEach(x => x.classList.remove("sel")); el.classList.add("sel");
  const r = await api(`/api/history/${encodeURIComponent(el.dataset.id)}`);
  const view = $("#hview"); view.innerHTML = "";
  const box = qaBox(view, r.question, `${r.at.replace("T", " ").slice(0, 16)} · ${r.aircraft || "whole fleet"} · saved answer (no new call)`);
  r.refs.forEach(ref => box.refs.push(ref));
  r.blocks.forEach((b, i) => box.blocks.set(i, b));
  box.render();
  (r.errors || []).forEach(t => { const d = document.createElement("div"); d.className = "err"; d.textContent = t; box.m.append(d); });
  if (r.model === "search") $(".cost", box.m).textContent = "search only · free";
  else if (r.cost != null) $(".cost", box.m).textContent = `${r.secs}s · $${r.cost.toFixed(3)} · ${r.model || ""}`;
  clearViewer();
};

// ---------------- voice ----------------
function speak() {
  const clean = $(".answer", thread.lastElementChild)?.cloneNode(true);
  clean?.querySelectorAll("a.cite").forEach(a => a.remove());
  const u = new SpeechSynthesisUtterance((clean?.innerText || "").replace(/\s+/g, " "));
  u.lang = "en-GB"; u.rate = 1.05;
  const btn = $("#stopread");
  u.onstart = () => { btn.hidden = false; };
  u.onend = u.onerror = () => { if (!speechSynthesis.speaking) btn.hidden = true; };
  speechSynthesis.speak(u);
}
// Speech input: record in the browser, transcribe LOCALLY (Whisper on this laptop, /api/stt).
// Click 🎤 → speak → it stops by itself after ~1.5 s of silence (or click again). The button glows with your voice level.
(() => {
  const mic = $("#mic");
  let rec = null, ctx = null, stream = null, raf = 0;
  const stop = () => { if (rec && rec.state === "recording") rec.stop(); };
  mic.onclick = async () => {
    if (rec) { stop(); return; }
    speechSynthesis.cancel();
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
    catch (e) { note("Microphone not available: " + e.message + " — check Windows Settings › Privacy › Microphone and the browser's site permission."); return; }
    const chunks = [];
    rec = new MediaRecorder(stream, { mimeType: "audio/webm;codecs=opus" });
    rec.ondataavailable = e => e.data.size && chunks.push(e.data);
    // level meter + silence detection
    ctx = new AudioContext(); const an = ctx.createAnalyser(); an.fftSize = 1024;
    ctx.createMediaStreamSource(stream).connect(an);
    const buf = new Float32Array(an.fftSize); const t0 = performance.now();
    let heard = false, lastLoud = performance.now(), peak = 0;
    const tick = () => {
      an.getFloatTimeDomainData(buf);
      let sum = 0; for (const v of buf) sum += v * v;
      const rms = Math.sqrt(sum / buf.length); peak = Math.max(peak, rms);
      mic.style.boxShadow = `0 0 ${Math.min(24, rms * 400)}px ${Math.min(10, rms * 200)}px rgba(255,107,107,.8)`;
      const now = performance.now();
      if (rms > 0.02) { heard = true; lastLoud = now; }
      if ((heard && now - lastLoud > 1500) || now - t0 > 30000 || (!heard && now - t0 > 8000)) { stop(); return; }
      raf = requestAnimationFrame(tick);
    };
    rec.onstop = async () => {
      cancelAnimationFrame(raf); mic.style.boxShadow = ""; mic.classList.remove("on");
      stream.getTracks().forEach(t => t.stop()); ctx.close(); rec = null;
      if (!heard) { note(`No speech heard (peak level ${peak.toFixed(3)}). If that is ~0.000 the browser is getting silence — check which microphone Windows/Edge uses.`); return; }
      mic.disabled = true; mic.textContent = "⏳";
      try {
        const r = await fetch("/api/stt", { method: "POST", body: new Blob(chunks, { type: "audio/webm" }) });
        if (!r.ok) throw new Error(await r.text());
        const j = await r.json();
        if (j.text) { $("#q").value = ($("#q").value ? $("#q").value + " " : "") + j.text; $("#speak").checked = true; askNow(); }
        else note("Heard audio but no words were recognised — try again, a little closer.");
      } catch (e) { note("Speech recognition failed: " + e.message); }
      mic.disabled = false; mic.textContent = "🎤";
    };
    rec.start(); mic.classList.add("on"); tick();
  };
})();

// ---------------- PDF viewer ----------------
const V = { rev: null, page: 1, pages: 1, zoom: 1, w: 0, h: 0, hl: {}, ref: null };
const vimg = $("#vimg");

async function showPage(rev, page, hl) {
  if (hl !== undefined) V.hl = hl || {};
  if (rev !== V.rev) { V.rev = rev; }
  const info = await api(`/api/pageinfo/${rev}/${page}`);
  Object.assign(V, { page, pages: info.pages, w: info.width, h: info.height });
  $("#pageno").value = page; $("#pageno").max = info.pages; $("#pagecount").textContent = `/ ${info.pages}`;
  $("#vlabel").innerHTML = `${esc(info.manual)} ${esc(info.printed_ref || "")} ` +
    `<span class="badge">PDF p.${page}</span>` +
    (info.status !== "current" ? `<span class="badge arch">ARCHIVED Rev ${esc(info.rev)}</span>` : `<span class="badge">Rev ${esc(info.rev)}</span>`);
  vimg.onload = () => { fitPage(); drawHl(); };
  vimg.src = `/api/page/${rev}/${page}.png?zoom=2`;
}
function fitPage() {
  if (!V.w) return;
  const avail = $("#vscroll").clientWidth - 30;
  const w = Math.min(avail, 1100) * V.zoom;
  vimg.style.width = w + "px";
  drawHl();
}
function drawHl() {
  const box = $("#vhl"); box.innerHTML = "";
  const rects = V.hl[V.page] || []; if (!rects.length || !V.w) return;
  const s = vimg.clientWidth / V.w;
  let first = null;
  for (const [x0, y0, x1, y1] of rects) {
    const d = document.createElement("div");
    Object.assign(d.style, { left: (x0 - 2) * s + "px", top: (y0 - 1) * s + "px", width: (x1 - x0 + 4) * s + "px", height: (y1 - y0 + 2) * s + "px" });
    box.append(d); first = first || d;
  }
  const sc = $("#vscroll");
  sc.scrollTop = Math.max(0, first.offsetTop + $("#vpage").offsetTop - sc.clientHeight / 3);
}
function openRef(r) {
  V.ref = r;
  $("#vmeta").innerHTML = `<b>${esc(r.manual)} ${esc(r.section)}</b> ${esc(r.title)} · Applicable to: ${esc(r.applicability)}` +
    ` · Rev ${esc(r.rev)} (${esc(r.rev_date)})` + (r.status !== "current" ? ` <span class="badge arch">ARCHIVED — superseded</span>` : "") +
    (r.located ? "" : ` <span class="badge notloc">exact words not pinned — check the page</span>`);
  showPage(r.rev_id, r.page, { [r.page]: r.rects });
}
function clearViewer() {
  Object.assign(V, { rev: null, page: 1, pages: 1, w: 0, h: 0, hl: {}, ref: null });
  vimg.src = "data:,"; vimg.style.width = "0"; $("#vhl").innerHTML = ""; $("#vmeta").innerHTML = "";
  $("#vlabel").textContent = "No page open — click a reference or a section."; $("#pageno").value = ""; $("#pagecount").textContent = "";
}
$("#prev").onclick = () => V.rev && V.page > 1 && showPage(V.rev, V.page - 1);
$("#next").onclick = () => V.rev && V.page < V.pages && showPage(V.rev, V.page + 1);
$("#pageno").onchange = e => V.rev && showPage(V.rev, Math.max(1, Math.min(V.pages, +e.target.value)));
$("#zin").onclick = () => { V.zoom = Math.min(3, V.zoom * 1.2); fitPage(); };
$("#zout").onclick = () => { V.zoom = Math.max(.4, V.zoom / 1.2); fitPage(); };
$("#backref").onclick = () => V.ref && openRef(V.ref);
window.onresize = fitPage;
document.addEventListener("keydown", e => {
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
  if (e.key === "ArrowLeft") $("#prev").click();
  if (e.key === "ArrowRight") $("#next").click();
});

// ---------------- Library ----------------
let curSection = null;
async function loadToc(rev) {
  const rows = await api(`/api/toc/${rev}`);
  const root = { kids: [], level: 0 }, stack = [root];
  for (const [id, level, number, title, page, kind] of rows) {
    const n = { id, level, number, title, page, kind, kids: [] };
    while (stack.length > 1 && stack[stack.length - 1].level >= level) stack.pop();
    stack[stack.length - 1].kids.push(n); stack.push(n);
  }
  const toc = $("#toc"); toc.innerHTML = "";
  const build = (n) => {
    const d = document.createElement("div"); d.className = "node";
    d.innerHTML = `<div class="row" data-id="${n.id}"><span class="tw">${n.kids.length ? "▸" : ""}</span>` +
      `<span class="num">${esc(n.number)}</span> <span>${esc(n.title)}</span></div><div class="kids"></div>`;
    const kids = $(".kids", d); let built = false;
    $(".row", d).onclick = () => {
      if (n.kids.length) {
        if (!built) { n.kids.forEach(k => kids.append(build(k))); built = true; }
        d.classList.toggle("open"); $(".tw", d).textContent = d.classList.contains("open") ? "▾" : "▸";
      }
      document.querySelectorAll(".row.sel").forEach(x => x.classList.remove("sel"));
      $(".row", d).classList.add("sel");
      openSection(n.id, true);
    };
    return d;
  };
  // a single top node (the manual itself) → show its children directly
  const top = root.kids.length === 1 && root.kids[0].kids.length ? root.kids[0].kids : root.kids;
  top.forEach(n => toc.append(build(n)));
  $("#sectext").innerHTML = `<div class="hint">Pick a section on the left. Text is the indexed extract; the page on the right is the original.</div>`;
}

async function openSection(id, showPdf) {
  curSection = id;
  const s = await api(`/api/section/${id}?aircraft=${encodeURIComponent(state.aircraft)}`);
  const box = $("#sectext");
  box.innerHTML = `<h2 class="sec">${esc(s.manual)} ${esc(s.number)} ${esc(s.title)}</h2>` +
    `<div class="chunk meta" style="border:0;padding:0">${esc(s.path)} · Rev ${esc(s.rev)} (${esc(s.rev_date)})` +
    (s.ref_start ? ` · ${esc(s.ref_start)}${s.ref_end !== s.ref_start ? " – " + esc(s.ref_end) : ""}` : "") + `</div>` +
    (s.chunks.length ? "" : `<div class="hint">Heading only — open a sub-section.</div>`) +
    s.chunks.map((c, i) => `<div class="chunk${c.applies ? "" : " na"}" data-i="${i}">` +
      `<div class="meta">${esc(c.ref_start || "")} · Applicable to: ${esc(c.applicability)}${c.applies ? "" : " — NOT for " + esc(state.aircraft)}</div>` +
      `${esc(c.text)}</div>`).join("");
  box.scrollTop = 0;
  box.onclick = async e => {
    const el = e.target.closest(".chunk[data-i]"); if (!el) return;
    const c = s.chunks[+el.dataset.i];
    const pages = []; for (let p = c.page_start; p <= c.page_end; p++) pages.push(p);
    const loc = await api("/api/locate", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rev_id: s.rev_id, pages, text: c.text }) });
    const hl = {}; loc.forEach(l => hl[l.page] = l.rects);
    V.ref = null; $("#vmeta").innerHTML = `${esc(s.manual)} ${esc(s.number)} ${esc(s.title)} · Applicable to: ${esc(c.applicability)}`;
    showPage(s.rev_id, loc[0]?.page || c.page_start, hl);
  };
  if (showPdf && s.page_start) {
    $("#vmeta").innerHTML = `${esc(s.manual)} ${esc(s.number)} ${esc(s.title)} · Applicable to: ${esc(s.applicability)}`;
    V.ref = null; showPage(s.rev_id, s.page_start, {});
  }
}

let searchTimer = null;
$("#libq").oninput = () => {
  clearTimeout(searchTimer);
  const q = $("#libq").value.trim();
  if (!q) { loadToc(+$("#manual").value); return; }
  searchTimer = setTimeout(async () => {
    const hits = await api(`/api/search?q=${encodeURIComponent(q)}&aircraft=${encodeURIComponent(state.aircraft)}`);
    $("#toc").innerHTML = hits.map((h, i) => `<div class="hit" data-i="${i}"><div class="t">${esc(h.manual)} ${esc(h.section)} ${esc(h.title)}</div>` +
      `<div class="x">${esc(h.page_ref)} · ${esc(h.applicability)}\n${esc(h.text.slice(0, 300))}</div></div>`).join("") ||
      `<div class="hint">Nothing found.</div>`;
    $("#toc").onclick = async e => {
      const el = e.target.closest(".hit"); if (!el) return;
      const h = hits[+el.dataset.i];
      const pages = [h.pdf_page, h.pdf_page + 1];
      const loc = await api("/api/locate", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rev_id: h.rev_id, pages, text: h.text }) });
      const hl = {}; loc.forEach(l => hl[l.page] = l.rects);
      $("#sectext").innerHTML = `<h2 class="sec">${esc(h.manual)} ${esc(h.section)} ${esc(h.title)}</h2>` +
        `<div class="chunk"><div class="meta">${esc(h.page_ref)} · Applicable to: ${esc(h.applicability)}</div>${esc(h.text)}</div>`;
      $("#vmeta").innerHTML = `${esc(h.manual)} ${esc(h.section)} ${esc(h.title)} · Applicable to: ${esc(h.applicability)}`;
      V.ref = null; showPage(h.rev_id, loc[0]?.page || h.pdf_page, hl);
    };
  }, 350);
};

state.ready = init().catch(e => { $("#health").innerHTML = `<span class="bad">${esc(e.message)}</span>`; });

// Stop read-aloud: the button (shown only while reading) or Esc anywhere.
function stopReading() { speechSynthesis.cancel(); $("#stopread").hidden = true; }
$("#stopread").onclick = stopReading;
document.addEventListener("keydown", e => { if (e.key === "Escape" && speechSynthesis.speaking) stopReading(); });

// ---------------- Documents: list, add / new revision / remove, data folder ----------------
const D = { lib: null, timer: null, wasActive: false, started: false };
const showTab = name => document.querySelector(`nav .tab[data-tab="${name}"]`).click();
const STAGE = { waiting: "Waiting", downloading: "Downloading the search model (once)", reading: "Reading pages", embedding: "Indexing passages", comparing: "Comparing with the current revision", done: "Done" };

function modal(title, body, buttons = [{ id: "ok", label: "Close" }]) {
  const dlg = $("#dlg");
  $(".dh", dlg).textContent = title;
  $(".db", dlg).innerHTML = body;
  const foot = $(".df", dlg); foot.innerHTML = "";
  return new Promise(resolve => {
    buttons.forEach(b => {
      const el = document.createElement("button"); el.textContent = b.label; if (b.cls) el.className = b.cls;
      el.onclick = () => { dlg.close(); resolve(b.id); };
      foot.append(el);
    });
    dlg.onclose = () => resolve(null);
    dlg.showModal();
  });
}

async function refreshManuals() {
  state.manuals = await api("/api/manuals");
  const ms = $("#manual"), keep = ms.value;
  ms.innerHTML = "";
  state.manuals.forEach(m => ms.append(new Option(
    `${m.manual} — Rev ${m.rev_label}${m.status !== "current" ? " (ARCHIVED)" : ""}`, m.rev_id)));
  if ([...ms.options].some(o => o.value === keep)) ms.value = keep;
  loadToc(+ms.value);
}

async function loadDocs() {
  let L;
  try { L = await api("/api/library"); }
  catch (e) { $("#doclist").innerHTML = `<div class="err">${esc(e.message)}</div>`; return; }
  D.lib = L;
  $("#docadd").hidden = !L.editable || (L.data && L.data.missing);
  $("#dropzone").hidden = !L.editable || (L.data && L.data.missing);
  $("#docnote").textContent = L.note || "";
  renderReindex(L.search, L.editable, L.jobs);
  renderFolder(L.data);
  renderUploads(L.uploads, L.editable);
  renderJobs(L.jobs);
  renderDocs(L.documents, L.editable);
  const active = L.jobs.some(j => j.state === "queued" || j.state === "running");
  clearTimeout(D.timer);
  if (active) D.timer = setTimeout(loadDocs, 1000);
  if (D.wasActive && !active) refreshManuals();
  D.wasActive = active;
  if (!D.started) {
    D.started = true;
    if (L.editable && !L.documents.length && !L.jobs.length) showTab("docs");     // first start: add documents
    if (L.first_run) firstRun(L);
  }
}

// --- adding ---
async function addFiles(files) {
  const pdfs = [...files].filter(f => /\.pdf$/i.test(f.name));
  if (pdfs.length < files.length) modal("Only PDF files", "Some of those files are not PDFs and were left out.");
  for (const f of pdfs) {
    const tmp = document.createElement("div"); tmp.className = "card";
    tmp.innerHTML = `<h4>${esc(f.name)}</h4><div class="status working">Reading the file…</div>`;
    $("#uploads").prepend(tmp);
    try { await api(`/api/docs/upload?name=${encodeURIComponent(f.name)}`, { method: "POST", body: f }); }
    catch (e) { modal(`Could not read ${f.name}`, `<div class="err">${esc(e.message)}</div>`); }
    tmp.remove();
    await loadDocs();
  }
}
$("#docfile").onchange = e => { addFiles(e.target.files); e.target.value = ""; };
(() => {
  const z = $("#docs");
  z.addEventListener("dragover", e => { if (!D.lib || !D.lib.editable) return; e.preventDefault(); $("#dropzone").classList.add("over"); });
  z.addEventListener("dragleave", e => { if (e.target === $("#dropzone")) $("#dropzone").classList.remove("over"); });
  z.addEventListener("drop", e => {
    $("#dropzone").classList.remove("over");
    if (!D.lib || !D.lib.editable) return;
    e.preventDefault(); addFiles(e.dataTransfer.files);
  });
})();

function uploadCard(u) {
  const c = document.createElement("div");
  c.className = "card" + (u.refuse ? " bad" : ""); c.dataset.id = u.id;
  const head = `<h4>${esc(u.filename)}</h4>` +
    (u.pages ? `<div class="dim small">${u.pages} pages · ${esc(u.format_label || u.format)}</div>` : "");
  const discard = `<button data-act="discard">Discard</button>`;
  if (u.refuse) { c.innerHTML = head + `<div class="msg2 err">${esc(u.refuse)}</div><div class="btns">${discard}</div>`; return c; }
  if (u.duplicate) {
    c.innerHTML = head + `<div class="msg2">This exact file is already in your library: <b>${esc(u.duplicate.manual)}</b>,
      revision ${esc(u.duplicate.rev_label)}${u.duplicate.status !== "current" ? " (an older revision)" : ""}. Nothing to add.</div>
      <div class="btns">${discard}</div>`;
    return c;
  }
  const scanned = u.scanned ? `<div class="warnline">${u.scanned} page(s) are pictures with no text (scanned, or a full-page image) — nothing on them can be searched (pages ${esc(u.scanned_pages)}).</div>` : "";
  const matches = u.matches.map((m, i) => `<label class="choice"><input type="radio" name="as-${u.id}" value="${esc(m.manual)}">
      New revision of <b>${esc(m.manual)}</b> — ${esc(m.title || "")} <span class="dim">(current revision ${esc(m.rev || "?")}; ${esc(m.why)})</span></label>`).join("");
  const ask = u.matches.length ? `<div class="msg2">This looks like a document you already have. Which is it?</div>${matches}
      <label class="choice"><input type="radio" name="as-${u.id}" value=""> A separate document</label>` : "";
  const rev = u.rev_from_document
    ? `<div class="row2"><label class="f">Revision</label><span class="dim">read from the document</span></div>`
    : `<div class="row2"><label class="f">Revision / date</label><input type="text" data-f="rev" value="${esc(u.rev_hint || u.date_hint || u.file_date || "")}">
       <span class="dim small">${u.rev_hint || u.date_hint ? "found on the first pages — check it" : "file date — change it to the revision if you know it"}</span></div>`;
  c.innerHTML = head + scanned + ask +
    `<div class="row2 newdoc"${u.matches.length ? " hidden" : ""}><label class="f">Short name</label><input type="text" data-f="manual" value="${esc(u.suggested_id)}">
       <span class="dim small">used in references, e.g. “${esc(u.suggested_id)} 3.2”</span></div>
     <div class="row2 newdoc"${u.matches.length ? " hidden" : ""}><label class="f">Title</label><input type="text" data-f="title" value="${esc(u.title || "")}"></div>
     ${rev}<div class="msg2 err" data-f="err"></div>
     <div class="btns">${discard}<button class="primary" data-act="add">Add to library</button></div>`;
  c.querySelectorAll(`input[name="as-${u.id}"]`).forEach(r => r.onchange = () =>
    c.querySelectorAll(".newdoc").forEach(x => x.hidden = r.value !== ""));
  return c;
}

function renderUploads(list) {
  const box = $("#uploads");
  const ids = new Set(list.map(u => u.id));
  box.querySelectorAll(".card[data-id]").forEach(c => { if (!ids.has(c.dataset.id)) c.remove(); });
  for (const u of list) if (!box.querySelector(`.card[data-id="${u.id}"]`)) box.append(uploadCard(u));    // keep what is being typed
  box.onclick = async e => {
    const b = e.target.closest("button[data-act]"); if (!b) return;
    const c = b.closest(".card"), id = c.dataset.id;
    if (b.dataset.act === "discard") { await api(`/api/docs/upload/${id}`, { method: "DELETE" }); c.remove(); return; }
    const u = (D.lib.uploads || []).find(x => x.id === id) || {};
    const pick = c.querySelector(`input[name="as-${id}"]:checked`);
    const err = c.querySelector('[data-f="err"]');
    if (u.matches && u.matches.length && !pick) { err.textContent = "Choose: a new revision of one of these, or a separate document."; return; }
    const val = f => (c.querySelector(`[data-f="${f}"]`) || {}).value;
    const body = { upload: id, rev: val("rev") || null };
    if (pick && pick.value) body.revision_of = pick.value;
    else { body.manual = val("manual"); body.title = val("title"); }
    b.disabled = true;
    try { await api("/api/docs/add", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); c.remove(); }
    catch (e2) { err.textContent = e2.message.replace(/^\d+ /, "").replace(/^\{"detail":"(.*)"\}$/, "$1"); b.disabled = false; return; }
    loadDocs();
  };
}

// --- progress ---
function renderJobs(list) {
  const box = $("#joblist");
  if (!list.length) { box.innerHTML = ""; return; }
  const finished = list.some(j => j.state === "done" || j.state === "failed");
  box.innerHTML = list.map(j => {
    const pct = j.total ? Math.round(100 * (j.done || 0) / j.total) : null;
    let line, bar = "";
    if (j.state === "failed") line = `<div class="err">${esc(j.error)}</div>`;
    else if (j.state === "done") {
      const r = j.result || {};
      line = r.result === "added" ? `<div class="msg2">✓ Added as <b>${esc(j.manual)}</b>, revision ${esc(r.rev || "?")} — ${r.counts ? r.counts.sections + " sections, " + r.counts.chunks + " passages" : ""}</div>`
        : r.result === "revised" ? `<div class="msg2">✓ <b>${esc(j.manual)}</b>: revision ${esc(r.previous_rev)} → ${esc(r.rev)} is now current; the old one is kept as an archived revision.
             ${r.summary ? `${r.summary.changed} sections changed, ${r.summary.added} added, ${r.summary.removed} removed.` : ""}
             <button class="small" data-report="${esc(j.manual)}">What changed</button></div>`
        : r.result === "unchanged" ? `<div class="msg2">No content changes against the current revision of <b>${esc(j.manual)}</b> — nothing new was added.</div>`
        : r.result === "skipped" ? `<div class="msg2">This exact file was already in the library — skipped.</div>`
        : r.result === "reindexed" ? `<div class="msg2">✓ Search index rebuilt: ${r.passages} passages with the current search model (${r.secs}s).</div>` : "";
      if (r.warnings && r.warnings.length) line += r.warnings.map(w => `<div class="warnline">${esc(w)}</div>`).join("");
    } else {
      const amount = j.stage === "downloading" ? ` — ${(j.done / 1e6).toFixed(0)} of ${(j.total / 1e6).toFixed(0)} MB` : ` — ${j.done} of ${j.total}`;
      line = `<div class="dim small">${esc(STAGE[j.stage] || j.stage)}${pct !== null ? amount : ""}</div>`;
      bar = `<div class="bar${pct === null ? " indet" : ""}"><div style="width:${pct ?? 0}%"></div></div>`;
    }
    return `<div class="card"><h4>${esc(j.file)} <span class="dim small">→ ${esc(j.manual)}</span></h4>${bar}${line}
      ${j.log && j.log.length ? `<details class="small dim"><summary>Details</summary><pre>${esc(j.log.join("\n"))}</pre></details>` : ""}</div>`;
  }).join("") + (finished ? `<div class="btns" style="text-align:right;margin-bottom:10px"><button class="small" id="jobclear">Clear finished</button></div>` : "");
  const cl = $("#jobclear"); if (cl) cl.onclick = async () => { await api("/api/jobs/clear", { method: "POST" }); loadDocs(); };
  box.querySelectorAll("[data-report]").forEach(b => b.onclick = () => showReport(b.dataset.report));
}

// --- the search index was made by another model: offer to rebuild it ---
function renderReindex(s, editable, jobsList) {
  const box = $("#reindex");
  const running = jobsList.some(j => j.file === "Search index" && (j.state === "queued" || j.state === "running"));
  if (!s || !s.needs_reindex || running) { box.innerHTML = ""; return; }
  box.innerHTML = `<div class="card bad"><b>Search index needs rebuilding</b>
    <div class="msg2">It was built with an older search model, so search is matching keywords only. Rebuilding re-reads
    nothing — it remakes the search data for all ${s.passages} passages (a few minutes).</div>
    ${editable ? `<div class="btns"><button class="primary" id="doreindex">Rebuild now</button></div>`
      : `<div class="msg2 dim">This library is managed elsewhere — rebuild it there.</div>`}</div>`;
  const b = $("#doreindex");
  if (b) b.onclick = async () => { b.disabled = true; try { await api("/api/library/reindex", { method: "POST" }); } catch (e) { modal("Not started", esc(e.message)); } loadDocs(); };
}

// --- the list ---
function renderDocs(docs, editable) {
  const box = $("#doclist");
  if (!docs.length) { box.innerHTML = `<div class="empty">No documents yet${editable ? " — add your PDFs above." : "."}</div>`; return; }
  box.innerHTML = `<table class="docs"><tr><th>Document</th><th>Revision</th><th class="n">Pages</th><th class="n">Sections</th><th></th></tr>` +
    docs.map(d => {
      const c = d.current, older = d.archived.length;
      return `<tr><td><b>${esc(d.manual)}</b><div class="t">${esc(c.title || "")}</div></td>
        <td>${esc(c.rev_label || "?")}${c.rev_date ? `<div class="t">${esc(c.rev_date)}</div>` : ""}
          ${older ? `<div class="t" title="${esc(d.archived.map(a => a.rev).join(", "))}">+ ${older} older revision${older > 1 ? "s" : ""} kept</div>` : ""}</td>
        <td class="n">${c.pages ?? ""}</td><td class="n">${c.sections}</td>
        <td class="acts"><button data-open="${c.id}">Open</button>
          ${d.has_report ? `<button data-report="${esc(d.manual)}">What changed</button>` : ""}
          ${editable ? `<button data-edit="${esc(d.manual)}">Edit</button><button class="danger" data-remove="${esc(d.manual)}">Remove</button>` : ""}</td></tr>`;
    }).join("") + `</table>`;
  box.querySelectorAll("[data-open]").forEach(b => b.onclick = () => { showTab("library"); $("#manual").value = b.dataset.open; loadToc(+b.dataset.open); });
  box.querySelectorAll("[data-report]").forEach(b => b.onclick = () => showReport(b.dataset.report));
  box.querySelectorAll("[data-edit]").forEach(b => b.onclick = () => editDoc(docs.find(d => d.manual === b.dataset.edit)));
  box.querySelectorAll("[data-remove]").forEach(b => b.onclick = () => removeDoc(docs.find(d => d.manual === b.dataset.remove)));
}

async function showReport(manual) {
  try {
    const r = await api(`/api/docs/${encodeURIComponent(manual)}/report`);
    modal(`What changed — ${manual}`, `<div class="answer">${md(r.report)}</div>`);
  } catch (e) { modal("No report", esc(e.message)); }
}

async function editDoc(d) {
  const ok = await modal(`Edit ${d.manual}`,
    `<div class="row2"><label class="f">Title</label><input type="text" id="ed-title" value="${esc(d.current.title || "")}"></div><br>
     <div class="row2"><label class="f">Revision</label><input type="text" id="ed-rev" value="${esc(d.current.rev_label || "")}"></div>
     <p class="dim small">The short name (${esc(d.manual)}) stays as it is — references use it.</p>`,
    [{ id: null, label: "Cancel" }, { id: "save", label: "Save", cls: "primary" }]);
  if (ok !== "save") return;
  const title = $("#ed-title").value, rev = $("#ed-rev").value;
  await api(`/api/docs/${encodeURIComponent(d.manual)}/edit`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title, rev }) });
  loadDocs(); refreshManuals();
}

async function removeDoc(d) {
  const n = 1 + d.archived.length;
  const ok = await modal(`Remove ${d.manual}?`,
    `<p>This removes <b>${esc(d.manual)}</b> (${esc(d.current.title || "")}) from the library: ${n} revision${n > 1 ? "s" : ""},
     the copies stored in the data folder and any change reports. Your own original file is not touched.</p>
     <p>Past answers in History that cite it will no longer open its pages.</p>`,
    [{ id: null, label: "Cancel" }, { id: "rm", label: "Remove", cls: "danger" }]);
  if (ok !== "rm") return;
  try { await api(`/api/docs/${encodeURIComponent(d.manual)}`, { method: "DELETE" }); }
  catch (e) { modal("Not removed", `<div class="err">${esc(e.message)}</div>`); }
  clearViewer(); loadDocs(); refreshManuals();
}

// --- the data folder ---
function renderFolder(data) {
  const box = $("#datafolder"), ban = $("#folderbanner");
  if (!data) { box.innerHTML = ""; ban.innerHTML = ""; return; }
  ban.innerHTML = data.missing ? `<div class="card bad"><b>Your data folder can't be found</b><div class="msg2"><code>${esc(data.current)}</code></div>
      <div class="msg2">If it is on a drive that is unplugged, plug it in and start the app again. Otherwise choose where your library is (or start a new one).</div>
      <div class="btns"><button class="primary" id="fbchoose">Choose folder…</button></div></div>` : "";
  box.innerHTML = `Data folder: <code>${esc(data.current)}</code>${data.is_default ? " (default)" : ""} <button class="small" id="fchange">Change…</button>
    ${data.warning ? `<div class="warnline">⚠ ${esc(data.warning)}</div>` : ""}`;
  $("#fchange").onclick = () => chooseFolder(data);
  if ($("#fbchoose")) $("#fbchoose").onclick = () => chooseFolder(data);
}

async function chooseFolder(data) {
  const body = `<p>Your documents, index, history and settings all live in one folder. You can keep the default or choose any folder.</p>
    <div class="row2"><input type="text" id="fpath" placeholder="e.g. D:\\Pressure Zero" value="">
      <button id="fbrowse">Browse…</button></div>
    <div class="small dim" style="margin-top:6px">Default: <code>${esc(data.default)}</code> <button class="small" id="fdef">Use the default</button></div>
    <div id="fcheck" class="msg2" style="margin-top:10px"></div>`;
  const p = modal("Data folder", body, [{ id: null, label: "Cancel" }, { id: "go", label: "Continue", cls: "primary" }]);
  let mode = null;
  const go = [...$("#dlg .df").children].pop(); go.disabled = true;
  const check = async () => {
    const path = $("#fpath").value.trim(); mode = null; go.disabled = true;
    if (!path) { $("#fcheck").innerHTML = ""; return; }
    let c; try { c = await api(`/api/datafolder/check?path=${encodeURIComponent(path)}`); } catch (e) { $("#fcheck").textContent = e.message; return; }
    const warn = c.warning ? `<div class="warnline">⚠ ${esc(c.warning)}</div>` : "";
    if (c.has_library) { mode = "use"; $("#fcheck").innerHTML = `That folder already holds a library. <b>Continue</b> will use it (your current folder is left as it is).${warn}`; }
    else if (!c.exists || c.empty) {
      mode = data.missing ? "new" : "move";
      $("#fcheck").innerHTML = (data.missing ? "<b>Continue</b> starts a new, empty library there."
        : "<b>Continue</b> copies your whole library there, checks every file, and only then switches. Your current folder is left as it is — delete it yourself when you're happy.") + warn;
    } else { $("#fcheck").innerHTML = `<span class="err">That folder has other files in it — choose an empty or new folder, or a folder that holds a library.</span>`; return; }
    go.disabled = false;
  };
  $("#fpath").oninput = () => { clearTimeout(D.ft); D.ft = setTimeout(check, 400); };
  $("#fdef").onclick = () => { $("#fpath").value = data.default; check(); };
  $("#fbrowse").onclick = async () => {
    $("#fcheck").textContent = "A folder window has opened (it may be behind this one)…";
    const r = await api("/api/datafolder/browse", { method: "POST" });
    if (r.path) { $("#fpath").value = r.path; } else { $("#fcheck").textContent = ""; }
    check();
  };
  if ((await p) !== "go" || !mode) return;
  const path = $("#fpath").value.trim();
  modal("Data folder", `<div class="status working">${mode === "move" ? "Copying and checking your library…" : "Switching…"}</div>`, []);
  try {
    const r = await api("/api/datafolder", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path, mode }) });
    $("#dlg").close();
    modal("Data folder changed", `<p>${mode === "move" ? `Your library was copied to <code>${esc(r.moved_to)}</code> and checked (${r.files} files).` :
      mode === "use" ? `The app will use the library in <code>${esc(r.using)}</code>.` : `A new library will start in <code>${esc(r.new_library)}</code>.`}</p>
      <p>${r.auto_restart ? "<b>The app is restarting</b> with the new folder…" : "<b>The app has stopped. Start it again</b> to use the new folder."}</p>
      ${r.old_folder ? `<p class="dim">The old folder <code>${esc(r.old_folder)}</code> was left as it was — delete it yourself when you're happy.</p>` : ""}
      ${r.warning ? `<div class="warnline">⚠ ${esc(r.warning)}</div>` : ""}`, []);
  } catch (e) {
    $("#dlg").close();
    modal("Data folder not changed", `<div class="err">${esc(e.message.replace(/^\d+ /, ""))}</div><p>Nothing was switched; your library is where it was.</p>`);
  }
}

// ---------------- Settings: AI providers, keys (Windows Credential Manager), models + prices ----------------
async function fillModels() {
  const sel = $("#model");
  // first fill: the saved choice (or Opus, the default since 12-18); later refills: what is selected now
  const keep = fillModels.done ? sel.value : (localStorage.getItem("model") || "claude-opus-5-5");
  fillModels.done = true;
  let list = [];
  try { list = await api("/api/models"); } catch (e) { /* keep Search only */ }
  sel.innerHTML = "";
  sel.append(new Option("Search only (free)", "search"));
  const provs = [...new Set(list.map(m => m.provider))];
  for (const p of provs) {
    const ms = list.filter(m => m.provider === p);
    const parent = provs.length > 1 ? Object.assign(document.createElement("optgroup"), { label: PROV_LABEL[p] || p }) : sel;
    ms.forEach(m => parent.append(new Option(m.label + (m.priced ? "" : " (no price set)"), m.id)));
    if (parent !== sel) sel.append(parent);
  }
  sel.value = [...sel.options].some(o => o.value === keep) ? keep : ([...sel.options].some(o => o.value === "claude-opus-5-5") ? "claude-opus-5-5" : "search");
}
const PROV_LABEL = { claude: "Claude", openai: "ChatGPT", gemini: "Gemini", xai: "Grok" };

async function openSettings() {
  modal("Settings — AI providers", `<p class="small dim">Answers can come from any provider you add a key for.
    Keys are kept in <b>Windows Credential Manager</b> on this computer — never in files, never shown again in full.
    Only the question and the manual passages it needs are sent to the provider you choose.</p><div id="provlist">Loading…</div>
    <p class="small dim" id="aboutline"></p>`);
  api("/api/about").then(a => {
    const el = $("#aboutline"); if (!el) return;
    const label = { readme: "Read me", licence: "Licence", notices: "Third-party notices", source: "Source code" };
    el.innerHTML = `<b>${esc(a.name)}</b> · version ${esc(a.version)} · ${esc(a.licence)} · ${esc(a.copyright)}<br>` +
      Object.entries(a.files).filter(([, ok]) => ok).map(([k]) => `<button class="small" data-about="${k}">${label[k]}</button>`).join(" ");
    el.querySelectorAll("[data-about]").forEach(b => b.onclick = () => api(`/api/about/open/${b.dataset.about}`, { method: "POST" }).catch(e => modal("Not available", esc(e.message))));
  }).catch(() => {});
  await renderProviders();
}

async function renderProviders() {
  const box = $("#provlist"); if (!box) return;
  const list = await api("/api/providers");
  box.innerHTML = list.map(p => `<div class="card prov" data-p="${p.id}">
    <h4>${esc(p.label)}</h4>
    ${p.note ? `<div class="warnline">${esc(p.note)}</div>` : ""}
    <div class="row2"><label class="f">API key</label>${p.key.has_key
      ? `<span>saved${p.key.ends ? ` · ends …${esc(p.key.ends)}` : ""} <span class="dim small">(${esc(p.key.source)})</span></span>
         ${p.key.source === "Windows Credential Manager" ? `<button class="small" data-act="delkey">Remove</button>` : ""}`
      : `<input type="password" data-f="key" placeholder="Paste your API key" autocomplete="off">
         <button class="small primary" data-act="savekey">Save</button>`}
      <a class="small" href="${esc(p.keys_page)}" target="_blank" rel="noopener">get a key</a></div>
    <div class="row2"><label class="f"></label><button class="small" data-act="test" ${p.key.has_key ? "" : "disabled"}>Test key and list models</button>
      <span class="small" data-f="testres"></span></div>
    <div data-f="models">${modelsTable(p, p.models.map(m => ({ ...m, on: true })))}</div>
  </div>`).join("");
  box.querySelectorAll(".prov").forEach(card => {
    const pid = card.dataset.p, p = list.find(x => x.id === pid);
    card.onclick = async e => {
      const b = e.target.closest("button[data-act]"); if (!b) return;
      const res = card.querySelector('[data-f="testres"]');
      try {
        if (b.dataset.act === "savekey") {
          await api(`/api/providers/${pid}/key`, { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ key: card.querySelector('[data-f="key"]').value }) });
          await renderProviders(); fillModels();
        } else if (b.dataset.act === "delkey") {
          const ok = await confirmInline(card, `Remove the ${p.label} key from this computer?`); if (!ok) return;
          await api(`/api/providers/${pid}/key`, { method: "DELETE" }); await renderProviders(); fillModels();
        } else if (b.dataset.act === "test") {
          res.textContent = "Checking…"; b.disabled = true;
          const r = await api(`/api/providers/${pid}/test`, { method: "POST" }); b.disabled = false;
          res.innerHTML = r.ok ? `<span style="color:var(--ok)">✓ ${esc(r.detail)}</span>` : `<span class="err">${esc(r.detail)}</span>`;
          if (r.ok) {
            const have = Object.fromEntries(p.models.map(m => [m.id, m]));
            const rows = r.models.map(m => have[m.id] ? { ...have[m.id], on: true }
              : { id: m.id, label: m.id, in: m.suggested ? m.suggested[0] : null, out: m.suggested ? m.suggested[1] : null,
                  effort: false, on: false, suggested: !!m.suggested });
            p.models.filter(m => !r.models.some(x => x.id === m.id)).forEach(m => rows.unshift({ ...m, on: true }));
            card.querySelector('[data-f="models"]').innerHTML = modelsTable(p, rows);
          }
        } else if (b.dataset.act === "savemodels") {
          const rows = [...card.querySelectorAll("tr[data-id]")].filter(tr => tr.querySelector('[data-f="on"]').checked).map(tr => ({
            id: tr.dataset.id, label: tr.querySelector('[data-f="label"]').value, in: tr.querySelector('[data-f="in"]').value,
            out: tr.querySelector('[data-f="out"]').value, effort: tr.querySelector('[data-f="effort"]').checked }));
          await api(`/api/providers/${pid}/models`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ models: rows }) });
          card.querySelector('[data-f="saved"]').textContent = "✓ saved"; fillModels();
        }
      } catch (err) { res.innerHTML = `<span class="err">${esc(err.message.replace(/^\d+ /, "").replace(/^\{"detail":"(.*)"\}$/, "$1"))}</span>`; b.disabled = false; }
    };
  });
}

function modelsTable(p, rows) {
  if (!rows.length) return `<div class="small dim">No models yet — save a key, then “Test key and list models”.</div>`;
  return `<table class="docs models"><tr><th>Offer</th><th>Model</th><th>Name in the menu</th><th>$ in / out per 1M tokens</th><th title="Send Quick/Normal/Thorough as the provider's reasoning-effort setting">Effort</th></tr>` +
    rows.map(m => `<tr data-id="${esc(m.id)}"><td><input type="checkbox" data-f="on" ${m.on ? "checked" : ""}></td>
      <td class="t">${esc(m.id)}${m.suggested ? ` <span class="badge" title="Pre-filled from the provider's pricing page on ${esc(p.prices_as_of)} — check it">suggested price</span>` : ""}</td>
      <td><input type="text" data-f="label" value="${esc(m.label)}"></td>
      <td><input type="text" data-f="in" class="price" value="${m.in ?? ""}"> / <input type="text" data-f="out" class="price" value="${m.out ?? ""}"></td>
      <td><input type="checkbox" data-f="effort" ${m.effort ? "checked" : ""}></td></tr>`).join("") +
    `</table><div class="btns"><span class="small dim">Prices: <a href="${esc(p.pricing_page)}" target="_blank" rel="noopener">${esc(p.label)} pricing</a>
      · a model without a price cannot be used while a monthly budget is set.</span>
      <span class="small" data-f="saved"></span><button class="small primary" data-act="savemodels">Save models</button></div>`;
}

function confirmInline(card, text) {
  return new Promise(res => {
    const d = document.createElement("div"); d.className = "msg2";
    d.innerHTML = `${esc(text)} <button class="small danger">Remove</button> <button class="small">Cancel</button>`;
    card.append(d);
    const [yes, no] = d.querySelectorAll("button");
    yes.onclick = ev => { ev.stopPropagation(); d.remove(); res(true); };
    no.onclick = ev => { ev.stopPropagation(); d.remove(); res(false); };
  });
}
$("#settings").onclick = openSettings;

// ---------------- first start: a short walk-through (only while the library is empty) ----------------
async function firstRun(L) {
  const step = (n, title, body, buttons) => modal(`${title}  ·  ${n} of 3`, body, buttons);
  let r = await step(1, "Welcome to Pressure Zero", `
    <p>Pressure Zero lets you study <b>your own</b> manuals: search them, read them beside the original pages, and —
    if you want — ask an AI questions that are answered only from your documents, with every reference opening the page.</p>
    <p class="warnline">⚠ A study aid, not an operational document. Always use your company's current documents in operation.</p>
    <p>Everything stays on this computer. Only when you ask an AI a question are that question and the passages it
    needs sent to the AI provider you chose.</p>
    <p class="small">Your library will be kept in <code>${esc(L.data ? L.data.current : "")}</code>
      <button class="small" id="wizfolder">Choose another folder…</button></p>`,
    [{ id: "skip", label: "Skip the introduction" }, { id: "next", label: "Next", cls: "primary" }]);
  if (r === "next") {
    r = await step(2, "Add your documents", `
      <p>Add the PDF manuals you want to study. Each one is read, split into its sections and indexed <b>on this
      computer</b> — nothing is uploaded. Large manuals take a few minutes.</p>
      <p>You can add, replace (new revision) or remove documents at any time on the <b>Documents</b> tab.</p>
      <p class="small dim">Scanned PDFs (pictures of pages, no text) cannot be searched yet.</p>`,
      [{ id: "later", label: "Later" }, { id: "pick", label: "Choose PDFs…", cls: "primary" }]);
    if (r === "pick") { showTab("docs"); $("#docfile").click(); }
    r = await step(3, "Answers from an AI (optional)", `
      <p><b>Search only</b> is free and needs no account: it finds the best passages and opens the pages.</p>
      <p>For written answers with references, add an API key from Claude, ChatGPT, Gemini or Grok in
      <b>Settings (⚙)</b>. You pay that provider directly; set a monthly budget with the button at the top.</p>
      <p class="small dim">Only Claude has been tested with a real key so far.</p>`,
      [{ id: "search", label: "Use Search only for now" }, { id: "key", label: "Add a key", cls: "primary" }]);
    if (r === "key") openSettings();
  }
  await api("/api/firstrun/done", { method: "POST" });
}
document.addEventListener("click", e => { if (e.target.id === "wizfolder" && D.lib && D.lib.data) { $("#dlg").close(); chooseFolder(D.lib.data); } });
