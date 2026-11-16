/* MIKE web app: login, chat (text + voice + charts), dashboard, proposals, audit, users. No build step. */
(function () {
  "use strict";
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const V = window.MikeVoice, C = window.MikeCharts, Lv = window.MikeLive;

  const ls = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
    del(k) { try { localStorage.removeItem(k); } catch (e) { /* ignore */ } },
  };

  const DEFAULTS = { mode: "both", lang: "en-US", voiceURI: "", rate: 1, auto: true, wake: false, theme: "auto", nvoice: "Sulafat", barge: true, pause: 1000 };
  const S = {
    token: ls.get("mike.token"), me: null, convoId: null, convos: [], busy: false, view: "chat",
    settings: Object.assign({}, DEFAULTS, safeJSON(ls.get("mike.settings"))),
    handsFree: false, quietRounds: 0, lastText: "", sap: null, pending: 0,
  };
  function safeJSON(t) { try { return JSON.parse(t) || {}; } catch (e) { return {}; } }
  function saveSettings() { ls.set("mike.settings", JSON.stringify(S.settings)); }

  /* ---------- helpers ---------- */
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  function h(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function icon(id, size) { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"); s.setAttribute("width", size || 18); s.setAttribute("height", size || 18); s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor"); s.setAttribute("stroke-width", "2"); s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round"); const u = document.createElementNS("http://www.w3.org/2000/svg", "use"); u.setAttribute("href", "#" + id); s.appendChild(u); return s; }
  function iconBtn(id, title, onclick, cls) { const b = h("button", "icon-btn " + (cls || "")); b.type = "button"; b.title = title; b.setAttribute("aria-label", title); b.appendChild(icon(id)); b.addEventListener("click", onclick); return b; }
  function toast(msg, ms) { $$("#toasts .toast").forEach(x => x.remove()); const t = h("div", "toast", msg); $("#toasts").appendChild(t); setTimeout(() => t.remove(), ms || 4200); }
  const money = n => n == null ? "—" : Number(n).toLocaleString(undefined, { maximumFractionDigits: 0 });
  function ago(iso) {
    const d = new Date(iso); if (isNaN(d)) return "";
    const s = (Date.now() - d) / 1000;
    if (s < 60) return "just now"; if (s < 3600) return Math.floor(s / 60) + " min ago";
    if (s < 86400) return Math.floor(s / 3600) + " h ago";
    return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  }

  async function api(path, opts) {
    opts = opts || {};
    const res = await fetch(path, {
      method: opts.method || "GET",
      headers: Object.assign({ "Content-Type": "application/json" }, S.token ? { Authorization: "Bearer " + S.token } : {}),
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    if (res.status === 401 && S.token && !path.includes("/auth/login")) { signOut(); throw new Error("Your session expired. Please sign in again."); }
    if (res.status === 204) return null;
    let data = null; try { data = await res.json(); } catch (e) { /* not json */ }
    if (!res.ok) {
      let d = data && data.detail;
      if (Array.isArray(d)) d = d.map(x => x.msg || JSON.stringify(x)).join("; ");
      const err = new Error(d || ("Request failed (" + res.status + ")")); err.status = res.status; throw err;
    }
    return data;
  }
  const can = perm => !!(S.me && S.me.permissions && S.me.permissions.includes(perm));

  /* ---------- markdown (escape first, then format) ---------- */
  function inline(s) {
    s = esc(s);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[\s(])\*([^*\s][^*]*?)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>");
    s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    return s;
  }
  const isNum = t => /^[\s$€£]*[-+]?[\d,.]+\s*(%|[A-Za-z]{0,3})?\s*$/.test(t) && /\d/.test(t);
  function md(src) {
    const lines = String(src || "").replace(/\r/g, "").split("\n");
    let out = "", i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (/^\s*```/.test(line)) {
        const buf = []; i++;
        while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]);
        i++; out += "<pre><code>" + esc(buf.join("\n")) + "</code></pre>"; continue;
      }
      if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && /-/.test(lines[i + 1])) {
        const split = r => r.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
        const head = split(line); i += 2; const rows = [];
        while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(split(lines[i++]));
        const numCol = head.map((_, c) => rows.length && rows.every(r => !r[c] || isNum(r[c])));
        out += '<div class="tablewrap"><table><thead><tr>' + head.map((c, k) => `<th class="${numCol[k] ? "num" : ""}">${inline(c)}</th>`).join("") + "</tr></thead><tbody>" +
          rows.map(r => "<tr>" + head.map((_, k) => `<td class="${numCol[k] ? "num" : ""}">${inline(r[k] || "")}</td>`).join("") + "</tr>").join("") + "</tbody></table></div>";
        continue;
      }
      let m;
      if ((m = line.match(/^\s{0,3}(#{1,4})\s+(.*)$/))) { const n = Math.min(4, m[1].length + 1); out += `<h${n}>${inline(m[2])}</h${n}>`; i++; continue; }
      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { out += "<hr>"; i++; continue; }
      if (/^\s*>/.test(line)) { const b = []; while (i < lines.length && /^\s*>/.test(lines[i])) b.push(lines[i++].replace(/^\s*>\s?/, "")); out += "<blockquote>" + inline(b.join(" ")) + "</blockquote>"; continue; }
      if (/^\s*([-*•]|\d+[.)])\s+/.test(line)) {
        const ordered = /^\s*\d+[.)]\s+/.test(line), items = [];
        while (i < lines.length && /^\s*([-*•]|\d+[.)])\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*([-*•]|\d+[.)])\s+/, ""));
        out += (ordered ? "<ol>" : "<ul>") + items.map(t => "<li>" + inline(t) + "</li>").join("") + (ordered ? "</ol>" : "</ul>"); continue;
      }
      if (!line.trim()) { i++; continue; }
      const p = [];
      while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,4}\s|>|\|)/.test(lines[i]) && !/^\s*([-*•]|\d+[.)])\s+/.test(lines[i])) p.push(lines[i++]);
      out += "<p>" + inline(p.join(" ")) + "</p>";
    }
    return out;
  }

  /* ---------- theme ---------- */
  const mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  function effectiveTheme() { return S.settings.theme === "auto" ? (mq && mq.matches ? "dark" : "light") : S.settings.theme; }
  function applyTheme() {
    document.documentElement.setAttribute("data-theme", effectiveTheme());
    const use = $("#themeBtn use"); if (use) use.setAttribute("href", effectiveTheme() === "dark" ? "#i-sun" : "#i-sun");
    $$(".chart").forEach(el => { if (el._spec) el.replaceWith(drawChart(el._spec)); });
  }
  if (mq && mq.addEventListener) mq.addEventListener("change", () => { if (S.settings.theme === "auto") applyTheme(); });

  function drawChart(spec) { const el = C.render(spec); el._spec = spec; return el; }

  /* ---------- auth ---------- */
  function signOut() {
    Lv.stopSay(); V.cancelListen(); S.handsFree = false;
    S.token = null; S.me = null; S.convoId = null; ls.del("mike.token");
    $("#app").classList.add("hidden"); $("#login").classList.remove("hidden");
    $("#logIn").innerHTML = ""; clearTimeout(S.sapTimer);
  }
  async function enter() {
    S.me = await api("/api/auth/me");
    $("#login").classList.add("hidden"); $("#app").classList.remove("hidden");
    $("#whoName").textContent = S.me.username; $("#whoRole").textContent = S.me.role;
    $("#avatar").textContent = S.me.username.slice(0, 1).toUpperCase();
    $$("#nav button").forEach(b => { const p = b.dataset.perm; b.classList.toggle("hidden", !!p && !can(p)); });
    newChat(); loadConvos(); refreshSap(); refreshPending();
    applyMode();
  }
  $("#loginForm").addEventListener("submit", async e => {
    e.preventDefault(); $("#loginErr").textContent = ""; $("#loginBtn").disabled = true;
    try {
      const r = await api("/api/auth/login", { method: "POST", body: { username: $("#u").value.trim(), password: $("#p").value } });
      S.token = r.access_token; ls.set("mike.token", S.token); $("#p").value = ""; await enter();
    } catch (err) { $("#loginErr").textContent = err.message; }
    $("#loginBtn").disabled = false;
  });
  $("#logout").addEventListener("click", signOut);

  /* ---------- SAP status ---------- */
  async function refreshSap() {
    clearTimeout(S.sapTimer);
    try {
      const st = await api("/api/ai/status?check_sap=true");
      S.sap = st.sap; S.llmOk = st.llm_configured; S.execMode = st.execution_mode;
      const row = $("#sapStatus"), dot = $(".dot", row), label = row.lastElementChild;
      if (st.sap && st.sap.connected) {
        dot.className = "dot ok"; label.textContent = "SAP connected" + (st.sap.company ? " · " + st.sap.company : "");
        row.title = (st.sap.database || "") + " · " + st.sap.latency_ms + " ms";
      } else {
        dot.className = "dot bad"; label.textContent = "SAP not reachable"; row.title = (st.sap && st.sap.error) || "";
      }
      if (!st.llm_configured && !S.warnedLlm) { S.warnedLlm = true; toast("MIKE's AI model is not configured: " + (st.llm_error || "set LLM_API_KEY"), 9000); }
    } catch (e) { /* ignore: next poll */ }
    S.sapTimer = setTimeout(refreshSap, 60000);
  }
  $("#sapStatus").addEventListener("click", () => { toast("Checking SAP…", 1500); refreshSap(); });

  window.MikeReports.init({ h, api, toast, icon, drawChart, ls, token: () => S.token,
    askMike(text) { showView("chat"); const i = $("#input"); i.value = text; i.dispatchEvent(new Event("input")); i.focus(); } });

  /* ---------- views ---------- */
  const TITLES = { chat: null, dashboard: "Dashboard", reports: "Reports", proposals: "Proposals", audit: "Audit log", users: "Users" };
  function showView(v) {
    S.view = v;
    $$("#nav button").forEach(b => b.classList.toggle("active", b.dataset.view === v));
    $$(".view").forEach(el => el.classList.add("hidden"));
    $("#" + v + "View").classList.remove("hidden");
    $("#title").textContent = TITLES[v] || S.title || "New chat";
    document.body.classList.remove("nav-open");
    if (v === "dashboard") loadDashboard();
    if (v === "reports") window.MikeReports.show();
    if (v === "proposals") loadProposals();
    if (v === "audit") loadAudit();
    if (v === "users") loadUsers();
    if (v === "chat") $("#input").focus();
  }
  $("#nav").addEventListener("click", e => { const b = e.target.closest("button[data-view]"); if (b) showView(b.dataset.view); });
  $("#menuBtn").addEventListener("click", () => document.body.classList.add("nav-open"));
  $("#scrim").addEventListener("click", () => document.body.classList.remove("nav-open"));

  /* ---------- conversations ---------- */
  function groupOf(iso) {
    const d = new Date(iso), n = new Date(), day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const diff = (day(n) - day(d)) / 86400000;
    return diff <= 0 ? "Today" : diff === 1 ? "Yesterday" : diff < 8 ? "Previous 7 days" : "Older";
  }
  async function loadConvos() {
    try { S.convos = (await api("/api/ai/conversations")).conversations; } catch (e) { return; }
    renderConvos();
  }
  function renderConvos() {
    if (S.renaming) return;                       // never rebuild the list under an open rename box
    const box = $("#convos"), q = $("#convoSearch").value.trim().toLowerCase(); box.innerHTML = "";
    const list = S.convos.filter(c => !q || (c.title || "").toLowerCase().includes(q));
    if (!list.length) { box.appendChild(h("div", "empty", q ? "No match" : "No conversations yet")); return; }
    let last = "";
    list.forEach(c => {
      const g = groupOf(c.created_at); if (g !== last) { box.appendChild(h("div", "convo-group", g)); last = g; }
      const row = h("div", "convo" + (c.id === S.convoId ? " active" : ""));
      const t = h("button", "t", c.title || "Untitled"); t.type = "button"; t.title = c.title || "";
      t.addEventListener("click", () => { if (c.id !== S.convoId || S.view !== "chat") openConvo(c.id); });
      row.append(t, iconBtn("i-edit", "Rename", () => renameConvo(c, row, t), "x"), iconBtn("i-trash", "Delete conversation", () => deleteConvo(c), "x"));
      box.appendChild(row);
    });
  }
  function renameConvo(c, row, btn) {
    const inp = h("input"); inp.type = "text"; inp.value = c.title || ""; inp.maxLength = 80;
    row.replaceChild(inp, btn); inp.focus(); inp.select(); S.renaming = true;
    let done = false;
    const finish = async save => {
      if (done) return; done = true; S.renaming = false;
      const v = inp.value.trim();
      if (save && v && v !== c.title) { try { await api("/api/ai/conversations/" + c.id, { method: "PATCH", body: { title: v } }); c.title = v; if (c.id === S.convoId) setTitle(v); } catch (e) { toast(e.message); } }
      renderConvos();
    };
    inp.addEventListener("keydown", e => { if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); });
    inp.addEventListener("blur", () => finish(true));
  }
  async function deleteConvo(c) {
    if (!confirm("Delete this conversation? This cannot be undone.")) return;
    try { await api("/api/ai/conversations/" + c.id, { method: "DELETE" }); } catch (e) { toast(e.message); return; }
    if (c.id === S.convoId) newChat();
    loadConvos();
  }
  function setTitle(t) { S.title = t; if (S.view === "chat") $("#title").textContent = t || "New chat"; }
  $("#convoSearch").addEventListener("input", renderConvos);

  function newChat() {
    Lv.stopSay(); V.cancelListen(); hideListening();
    S.convoId = null; setTitle("New chat"); showView("chat"); renderHero(); renderConvos();
  }
  $("#newChat").addEventListener("click", newChat);

  async function openConvo(id) {
    Lv.stopSay(); showView("chat");
    try {
      const r = await api("/api/ai/conversations/" + id + "/messages");
      S.convoId = id; setTitle(r.conversation.title); $("#logIn").innerHTML = "";
      r.messages.forEach(m => { if (m.role === "user") addUser(m.content); else addBot(Object.assign({ answer: m.content }, m.meta || {}), { history: true }); });
      renderConvos(); scrollEnd(true);
    } catch (e) { toast(e.message); }
  }

  /* ---------- chat rendering ---------- */
  const GROUPS = [
    ["Look up", ["How many open sales orders do we have?", "Show the 10 most recent purchase orders", "Which items are below minimum stock?"]],
    ["Analyse", ["Which customers have overdue balances?", "Total purchase orders by supplier this year", "Who are our top 5 customers this year?"]],
    ["Visualise", ["Chart our monthly sales for the last 6 months", "Pie chart of receivables by days overdue", "Bar chart of the top 10 items by quantity sold this year"]],
    ["Predict & act", ["Which items should we reorder, and how much?", "Identify unusual purchase prices in the last year", "Prepare a purchase order for the most urgent item"]],
    ["Reports", ["Show the sales overview report for this month", "Receivables ageing report", "Gross margin by customer this year"]],
    ["Post transactions", ["Create a sales order for customer C20000: 5 of A00001 at 20 each", "Copy sales order 110 into a delivery", "Record a payment from C20000 against invoice 1003 into bank account 1000"]],
    ["Ask me anything", ["How do I post an incoming payment in SAP?", "What is the difference between a sales quotation and a sales order?", "Hey Mike, what can you do?"]],
  ];
  function renderHero() {
    const box = $("#logIn"); box.innerHTML = "";
    const hero = h("div", "hero");
    const mark = h("div", "logo-mark", "M");
    const first = (S.me && S.me.username) || "there";
    hero.append(mark, h("h2", "", "Hi " + first + ", I'm MIKE"),
      h("div", "muted", "Ask me anything about your SAP Business One data, say it out loud, or ask for a chart. I read live from SAP."));
    const chips = h("div", "chips");
    GROUPS.forEach(([name, qs]) => {
      const g = h("div", "chip-group"); g.appendChild(h("h4", "", name));
      qs.forEach(q => { const b = h("button", "chip", q); b.type = "button"; b.addEventListener("click", () => send(q)); g.appendChild(b); });
      chips.appendChild(g);
    });
    hero.appendChild(chips); box.appendChild(hero);
  }
  function clearHero() { const hero = $(".hero"); if (hero) hero.remove(); }
  function scrollEnd(instant) { const l = $("#log"); l.style.scrollBehavior = instant ? "auto" : "smooth"; l.scrollTop = l.scrollHeight; }

  function addUser(text) {
    clearHero();
    const m = h("div", "msg user"), av = h("div", "av", (S.me && S.me.username.slice(0, 1).toUpperCase()) || "U"), b = h("div", "bubble", text);
    m.append(av, b); $("#logIn").appendChild(m); scrollEnd();
  }
  function groundingTag(g) {
    if (!g) return null;
    const v = g.verdict;
    if (v === "verified") return ["tag ok", "✓ Figures checked against SAP data", ""];
    if (v === "review") return ["tag warn", "⚠ Some figures could not be verified", (g.ungrounded || []).map(u => u.value + " (" + u.context + ")").join("\n")];
    if (v === "general") return ["tag", "General answer · no SAP data used", "This answer comes from general knowledge, not from your company's data."];
    return ["tag acc", "Based on live SAP data", ""];
  }
  function addBot(r, o) {
    o = o || {}; clearHero();
    const mode = S.settings.mode, voiceOnly = mode === "voice" && !o.history && !r.isError;
    const m = h("div", "msg bot" + (r.isError ? " err" : "")), av = h("div", "av", "M"), bub = h("div", "bubble" + (voiceOnly ? " voice-only" : ""));
    const note = h("div", "voice-note"); note.append(icon("i-speaker"), h("span", "", "Spoken answer"));
    const show = h("button", "btn small", "Show text"); show.type = "button";
    show.addEventListener("click", () => { bub.classList.add("show-text"); });
    note.appendChild(show); bub.appendChild(note);
    const body = h("div", "md"); body.innerHTML = md(r.answer); bub.appendChild(body);
    (r.charts || []).forEach(spec => bub.appendChild(drawChart(spec)));

    const meta = h("div", "meta");
    if (!r.isError) {
      if (r.agent && r.agent !== "general") meta.appendChild(h("span", "tag acc", r.agent + " agent"));
      const gt = groundingTag(r.grounding);
      if (gt) { const t = h("span", gt[0], gt[1]); if (gt[2]) t.title = gt[2]; meta.appendChild(t); }
      const cards = (r.proposal_cards && r.proposal_cards.length) ? r.proposal_cards : (r.proposals || []).map(p => typeof p === "string" ? { id: p } : p);
      cards.forEach(p => {
        const id = p.id || p.proposal_id;
        const b = h("button", "btn small", "Review " + (p.label ? p.label.toLowerCase() + " " : "proposal ") + String(id).slice(0, 8)); b.type = "button";
        b.addEventListener("click", () => { S.propFilter = ""; S.propCat = ""; S.propSearch = ""; S.hl = id; showView("proposals"); }); meta.appendChild(b);
      });
      meta.appendChild(h("span", "spacer"));
      if (r.latency_ms) meta.appendChild(h("span", "muted", (r.latency_ms / 1000).toFixed(1) + " s"));
      meta.appendChild(iconBtn("i-speaker", "Read aloud", () => readAloud(r.answer, true)));
      meta.appendChild(iconBtn("i-copy", "Copy answer", () => { (navigator.clipboard ? navigator.clipboard.writeText(r.answer) : Promise.reject()).then(() => toast("Copied"), () => toast("Copy not available in this browser")); }));
    } else {
      const retry = h("button", "btn small", "Try again"); retry.type = "button"; retry.addEventListener("click", () => { m.remove(); send(S.lastText, { retry: true }); });
      meta.append(retry);
    }
    bub.appendChild(meta);

    const ev = (r.evidence || []).filter(e => e);
    if (ev.length) {
      const d = h("details", "evidence"); d.appendChild(h("summary", "", "How MIKE got this (" + ev.length + " step" + (ev.length > 1 ? "s" : "") + ")"));
      const ul = h("ul");
      ev.forEach(e => {
        const li = h("li"); li.appendChild(h("span", "ev-tool mono", e.tool));
        li.appendChild(h("span", e.ok ? "muted" : "bad", e.summary || (e.ok ? "ok" : "failed")));
        if (e.truncated && e.truncated.length) li.appendChild(h("span", "tag warn", "truncated"));
        if (e.ms != null) li.appendChild(h("span", "muted", e.ms + " ms"));
        ul.appendChild(li);
      });
      d.appendChild(ul); bub.appendChild(d);
    }
    m.append(av, bub); $("#logIn").appendChild(m); scrollEnd();
    return m;
  }
  function typing() {
    const m = h("div", "msg bot"), av = h("div", "av", "M"), b = h("div", "bubble typing"), d = h("span", "dots"); d.append(h("i"), h("i"), h("i"));
    const label = h("span", "", "MIKE is checking SAP…"); b.append(d, label); m.append(av, b); $("#logIn").appendChild(m); scrollEnd();
    const t0 = Date.now(), timer = setInterval(() => { const s = Math.floor((Date.now() - t0) / 1000); label.textContent = "MIKE is checking SAP… " + (s > 4 ? s + "s" : ""); }, 1000);
    return () => { clearInterval(timer); m.remove(); };
  }

  /* ---------- live voice conversation ---------- */
  Lv.init({ api, token: () => S.token, settings: () => S.settings, toast,
    ask: text => send(text, { live: true }),
    spoken: r => V.cleanForSpeech(r.answer, { maxChars: 900, tableRows: 4, moreHint: "The details are on screen." }) + (r.charts && r.charts.length ? " I've drawn a chart on screen." : ""),
    greeting: () => "Hi " + ((S.me && (S.me.full_name || S.me.username)) || "there").split(" ")[0] + ", I'm listening.",
    onEnd: () => { setSpeaking(false); $("#live").classList.remove("on"); } });
  $("#live").addEventListener("click", () => { if (Lv.active) Lv.stop(); else { if (S.view !== "chat") showView("chat"); S.handsFree = false; syncHands(); $("#live").classList.add("on"); Lv.start().then(() => { if (!Lv.active) $("#live").classList.remove("on"); }); } });

  /* ---------- sending ---------- */
  const input = $("#input");
  function autosize() { input.style.height = "auto"; input.style.height = Math.min(180, input.scrollHeight) + "px"; }
  input.addEventListener("input", autosize);
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
  $("#send").addEventListener("click", () => send());

  async function send(text, o) {
    o = o || {};
    text = (text != null ? text : input.value).trim();
    if (!text || S.busy) return;
    if (S.view !== "chat") showView("chat");
    Lv.stopSay(); V.cancelListen(); hideListening();
    S.busy = true; S.lastText = text; $("#send").disabled = true;
    if (!o.retry) addUser(text);
    input.value = ""; autosize();
    const stop = typing();
    try {
      const r = await api("/api/ai/chat", { method: "POST", body: { message: text, conversation_id: S.convoId, voice: !!o.live } });
      stop();
      const first = !S.convoId; S.convoId = r.conversation_id; if (first) setTitle(text.slice(0, 60));
      addBot(r); loadConvos();
      if (r.proposals && r.proposals.length) refreshPending();
      if (!o.live) speakAnswer(r);
      return r;
    } catch (e) {
      stop();
      addBot({ answer: "**I couldn't complete that.** " + e.message, isError: true });
      if (!o.live) { S.quiet = true; afterTurn(); }
      return { isError: true, answer: e.message };
    } finally { S.busy = false; $("#send").disabled = false; }
  }

  /* ---------- speech out ---------- */
  function speechOptions() { return { lang: S.settings.lang, voiceURI: S.settings.voiceURI, rate: S.settings.rate }; }
  function setSpeaking(on) { $("#speaking").classList.toggle("hidden", !on); }
  function speakAnswer(r) {
    const mode = S.settings.mode;
    if (mode === "text" || !(V.supportsTTS || Lv.serverVoiceOn())) { afterTurn(); return; }
    const voiceMode = mode === "voice";
    let text = V.cleanForSpeech(r.answer, { maxChars: voiceMode ? 1500 : 600, tableRows: voiceMode ? 6 : 0, moreHint: voiceMode ? "" : "The full details are on screen." });
    if (r.charts && r.charts.length) text += voiceMode ? " I've also drawn a chart; it's on screen." : "";
    Lv.say(text, { rate: S.settings.rate, onstart: () => setSpeaking(true), onend: () => { setSpeaking(false); afterTurn(); } });
  }
  function readAloud(answer, full) {
    if (!V.supportsTTS && !Lv.serverVoiceOn()) { toast("This browser cannot read aloud."); return; }
    if (Lv.speaking()) { Lv.stopSay(); setSpeaking(false); return; }
    Lv.say(V.cleanForSpeech(answer, { maxChars: 2500, tableRows: 8 }), { rate: S.settings.rate, onstart: () => setSpeaking(true), onend: () => setSpeaking(false) });
  }
  $("#stopSpeak").addEventListener("click", () => { Lv.stopSay(); setSpeaking(false); });

  /* ---------- speech in ---------- */
  function showListening(on) {
    $("#listenBanner").classList.toggle("on", on); $("#mic").classList.toggle("on", on);
    if (on) $("#liveText").textContent = "";
  }
  function hideListening() { showListening(false); }
  function startListening(opts) {
    opts = opts || {};
    if (!V.supportsSTT) { toast("Voice input works in Chrome, Edge and Safari. You can still type."); S.handsFree = false; syncHands(); return; }
    if (S.busy) return;
    Lv.stopSay(); setSpeaking(false);
    V.listen({
      lang: S.settings.lang,
      onStart: () => showListening(true),
      onInterim: t => { $("#liveText").textContent = t; },
      onFinal: t => {
        hideListening(); S.quietRounds = 0;
        if (S.settings.wake && S.handsFree && !/\bmike\b/i.test(t)) { if (S.handsFree) setTimeout(() => startListening(), 250); return; }
        input.value = t; autosize();
        if (S.settings.auto) send(t); else input.focus();
      },
      onCancel: hideListening,
      onError: code => {
        hideListening();
        const msg = {
          "not-allowed": "Microphone access is blocked. Click the lock icon in the address bar and allow the microphone.",
          "service-not-allowed": "Speech recognition is not allowed in this browser.",
          "audio-capture": "No microphone was found.",
          "network": "Speech recognition needs an internet connection (your browser sends the audio to its speech service).",
          "unsupported": "Voice input works in Chrome, Edge and Safari.",
          "start-failed": "Could not start the microphone. Try again.",
        }[code];
        if (msg) { toast(msg, 7000); S.handsFree = false; syncHands(); return; }
        if (code === "no-speech") {
          if (S.handsFree && ++S.quietRounds < 3) { startListening(); return; }
          if (S.handsFree) { S.handsFree = false; syncHands(); toast("Hands-free mode paused: I didn't hear anything."); }
          else toast("I didn't hear anything. Try again.");
        }
      },
    });
  }
  $("#mic").addEventListener("click", () => { if (V.listening) { V.cancelListen(); hideListening(); } else startListening(); });
  $("#cancelListen").addEventListener("click", () => { V.cancelListen(); hideListening(); S.handsFree = false; syncHands(); });
  function syncHands() { $("#hands").classList.toggle("hands", S.handsFree); $("#hands").title = S.handsFree ? "Hands-free is ON: click to turn off" : "Hands-free conversation (MIKE listens again after answering)"; }
  $("#hands").addEventListener("click", () => {
    S.handsFree = !S.handsFree; S.quietRounds = 0; syncHands();
    if (S.handsFree) { if (S.settings.mode === "text") { S.settings.mode = "both"; saveSettings(); applyMode(); } toast("Hands-free on. Speak your question; say \"Mike\" first if you enabled that."); startListening(); }
    else { V.cancelListen(); hideListening(); }
  });
  function afterTurn() { if (S.handsFree && !S.busy) setTimeout(() => { if (S.handsFree && !Lv.speaking()) startListening(); }, 400); }

  /* ---------- answer mode ---------- */
  function applyMode() {
    $$("#modeSeg button").forEach(b => b.classList.toggle("on", b.dataset.mode === S.settings.mode));
    $("#setMode").value = S.settings.mode;
    if (S.settings.mode === "text") { Lv.stopSay(); setSpeaking(false); }
    $("#mic").disabled = !V.supportsSTT; $("#hands").disabled = !V.supportsSTT;
    if (!V.supportsSTT) $("#mic").title = "Voice input needs Chrome, Edge or Safari";
  }
  $("#modeSeg").addEventListener("click", e => {
    const b = e.target.closest("button[data-mode]"); if (!b) return;
    S.settings.mode = b.dataset.mode; saveSettings(); applyMode();
    toast({ text: "MIKE will answer in writing.", voice: "MIKE will answer by voice (text hidden until you ask).", both: "MIKE will speak and write." }[b.dataset.mode]);
  });

  /* ---------- settings dialog ---------- */
  const dlg = $("#settings");
  async function fillVoices() {
    const sel = $("#setVoice"), list = await V.voices(); sel.innerHTML = "";
    const lang = S.settings.lang.slice(0, 2);
    const mine = list.filter(v => v.lang && v.lang.slice(0, 2) === lang), rest = list.filter(v => !mine.includes(v));
    sel.appendChild(new Option("Automatic", ""));
    [...mine, ...rest].forEach(v => sel.appendChild(new Option(v.name + " (" + v.lang + ")", v.voiceURI)));
    sel.value = S.settings.voiceURI;
  }
  $("#settingsBtn").addEventListener("click", async () => {
    $("#setLang").value = S.settings.lang; $("#setRate").value = S.settings.rate; $("#rateVal").textContent = (+S.settings.rate).toFixed(1);
    $("#setAuto").checked = S.settings.auto; $("#setWake").checked = S.settings.wake; $("#setTheme").value = S.settings.theme; $("#setMode").value = S.settings.mode;
    $("#voiceSupport").textContent = (V.supportsSTT ? "Listening: supported. " : "Listening: not supported in this browser. ") + (V.supportsTTS ? "Speaking: supported." : "Speaking: not supported.");
    const st = await Lv.loadStatus(true), nv = $("#setNVoice"); nv.innerHTML = "";
    if (st.tts) st.voices.forEach(v => nv.appendChild(new Option(v.label, v.id)));
    nv.appendChild(new Option("Browser voice (basic)", "")); nv.value = st.tts ? S.settings.nvoice : "";
    nv.disabled = !st.tts; $("#setBarge").checked = S.settings.barge !== false; $("#setPause").value = String(S.settings.pause || 1000);
    $("#voiceSupport").textContent += st.tts ? " Natural voice: on." : " Natural voice: add GEMINI_API_KEY on the server.";
    $("#voiceSupport").textContent += st.stt ? " Accurate listening: on (" + st.stt_provider + ")." : "";
    await fillVoices(); dlg.showModal();
  });
  $("#closeSettings").addEventListener("click", () => dlg.close());
  dlg.addEventListener("click", e => { if (e.target === dlg) dlg.close(); });
  const bind = (id, key, conv, after) => $(id).addEventListener("change", e => { S.settings[key] = conv ? conv(e.target) : e.target.value; saveSettings(); after && after(); });
  bind("#setMode", "mode", null, applyMode);
  bind("#setLang", "lang", null, () => { S.settings.voiceURI = ""; saveSettings(); fillVoices(); });
  bind("#setVoice", "voiceURI");
  bind("#setAuto", "auto", t => t.checked);
  bind("#setWake", "wake", t => t.checked);
  bind("#setTheme", "theme", null, applyTheme);
  $("#setRate").addEventListener("input", e => { S.settings.rate = +e.target.value; $("#rateVal").textContent = (+e.target.value).toFixed(1); saveSettings(); });
  $("#testVoice").addEventListener("click", async () => {
    Lv.resetFailure(); await Lv.loadStatus(true);
    const note = $("#voiceSupport"), natural = S.settings.nvoice && Lv.status && Lv.status.tts;
    note.textContent = natural ? "Loading the natural voice…" : (S.settings.nvoice ? "Natural voice is not set up on the server; using the browser voice." : "");
    Lv.say("Hi, I'm Mike. I can talk with you about your SAP data, and you can interrupt me whenever you like.",
      { rate: S.settings.rate, onstart: () => { if (natural) note.textContent = "Natural voice: " + S.settings.nvoice; },
        onfallback: why => { note.textContent = "Natural voice failed: " + why + " Using the browser voice."; } });
  });
  bind("#setNVoice", "nvoice", null, () => { Lv.resetFailure(); });
  bind("#setBarge", "barge", t => t.checked);
  bind("#setPause", "pause", t => +t.value);
  $("#themeBtn").addEventListener("click", () => { S.settings.theme = effectiveTheme() === "dark" ? "light" : "dark"; saveSettings(); applyTheme(); });

  /* ---------- dashboard ---------- */
  async function loadDashboard(force) {
    const body = $("#dashBody"); body.innerHTML = "";
    const head = h("div", "page-h"); head.append(h("h2", "", "Live SAP dashboard"));
    const rb = h("button", "btn small", "Refresh"); rb.type = "button"; rb.prepend(icon("i-refresh", 15)); rb.addEventListener("click", () => loadDashboard(true)); head.appendChild(rb); body.appendChild(head);
    const wait = h("div", "empty", "Reading from SAP…"); body.appendChild(wait);
    try {
      const d = await api("/api/ai/dashboard" + (force === true ? "?refresh=true" : "")); wait.remove();
      if (d.refreshing || d.complete === false) { clearTimeout(S.dashT); S.dashT = setTimeout(() => { if (S.view === "dashboard") loadDashboard(); }, 8000); }
      const k = h("div", "kpis");
      d.kpis.forEach(x => {
        const c = h("div", "kpi"); c.appendChild(h("div", "l", x.label));
        c.appendChild(h("div", "v", x.value == null ? "—" : x.format === "money" ? money(x.value) : String(x.value)));
        if (x.error) { c.appendChild(h("div", "e", "Unavailable: " + x.error)); const rt = h("button", "btn small", "Retry"); rt.type = "button"; rt.addEventListener("click", () => loadDashboard(true)); c.appendChild(rt); }
        else if (x.stale_at) c.appendChild(h("div", "muted", "Last good value, " + ago(x.stale_at) + " — retrying"));
        k.appendChild(c);
      });
      body.appendChild(k);
      const g = h("div", "grid2"); d.charts.forEach(spec => g.appendChild(drawChart(spec))); body.appendChild(g);
      body.appendChild(h("div", "muted", "Updated " + ago(d.generated_at) + (d.cached ? " (cached for a minute)" : "") + " · amounts in local currency as stored in SAP"));
    } catch (e) { wait.className = "warnbox"; wait.textContent = e.message; }
  }

  /* ---------- proposals ---------- */
  const STAT = { pending: "warn", approved: "acc", executed: "ok", failed: "warn", rejected: "" };
  const CATS = [["", "All areas"], ["sales", "Sales"], ["purchasing", "Purchasing"], ["inventory", "Inventory"], ["finance", "Finance"], ["masterdata", "Master data"]];
  async function refreshPending() {
    try {
      const r = await api("/api/ai/proposals?status=pending"); S.pending = r.count;
      const b = $("#propBadge"); b.textContent = r.count; b.classList.toggle("hidden", !r.count);
    } catch (e) { /* ignore */ }
  }
  setInterval(() => { if (S.token) refreshPending(); }, 30000);
  async function loadProposals(filter) {
    const body = $("#propBody"); filter = filter != null ? filter : (S.propFilter || "");
    S.propFilter = filter; body.innerHTML = "";
    const head = h("div", "page-h"); head.append(h("h2", "", "Proposals awaiting your decision"));
    const sel = h("select"); sel.style.width = "auto"; sel.setAttribute("aria-label", "Filter by status");
    [["", "All"], ["pending", "Pending"], ["executed", "Executed"], ["approved", "Approved"], ["failed", "Failed"], ["rejected", "Rejected"]].forEach(([v, t]) => sel.appendChild(new Option(t, v)));
    sel.value = filter; sel.addEventListener("change", () => loadProposals(sel.value));
    const cat = h("select"); cat.style.width = "auto"; cat.setAttribute("aria-label", "Filter by area");
    CATS.forEach(([v, t]) => cat.appendChild(new Option(t, v)));
    cat.value = S.propCat || "";
    const q = h("input"); q.type = "search"; q.placeholder = "Find by SAP number, proposal id, partner…"; q.style.width = "260px";
    q.value = S.propSearch || ""; q.setAttribute("aria-label", "Search proposals");
    let qt = null; q.addEventListener("input", () => { clearTimeout(qt); qt = setTimeout(() => { S.propSearch = q.value.trim(); loadProposals(); }, 350); });
    const csv = h("a", "btn small", "Download posted documents (CSV)"); csv.href = "#"; csv.title = "Every document MIKE created in SAP, with its SAP number";
    csv.addEventListener("click", async ev => {
      ev.preventDefault();
      try {
        const res = await fetch("/api/ai/posted.csv", { headers: { Authorization: "Bearer " + S.token } });
        if (!res.ok) throw new Error("Could not download");
        const a = document.createElement("a"); a.href = URL.createObjectURL(await res.blob()); a.download = "mike-posted-documents.csv"; a.click();
      } catch (e) { toast(e.message); }
    });
    head.append(sel, cat, q, csv); body.appendChild(head);
    body.appendChild(h("div", "muted", "MIKE can only prepare these. Nothing reaches SAP until a person with the right approval role approves it. " +
      "Documents are created as " + (S.execMode === "post" ? "real, posted documents" : "SAP drafts") + "; payments, journal entries, goods movements, master data and close/cancel always post immediately."));
    const list = h("div", "stack"); list.style.marginTop = "14px"; body.appendChild(list);
    cat.addEventListener("change", () => { S.propCat = cat.value; drawList(); });
    let rows = [];
    function drawList() {
      list.innerHTML = "";
      const shown = rows.filter(p => !S.propCat || p.category === S.propCat);
      if (!shown.length) { list.appendChild(h("div", "empty", "No proposals match" + (S.propSearch ? " “" + S.propSearch + "”" : "") + ". Ask MIKE, for example: “Create a sales order for customer C20000: 5 of A00001” or “Record a payment from C20000 against invoice 123”.")); return; }
      shown.forEach(p => { const c = proposalCard(p); if (p.id === S.hl) c.classList.add("hl"); list.appendChild(c); });
    }
    try {
      const qs = new URLSearchParams(); if (filter) qs.set("status", filter); if (S.propSearch) qs.set("search", S.propSearch);
      const r = await api("/api/ai/proposals" + (qs.toString() ? "?" + qs : ""));
      rows = r.proposals;
      // a proposal MIKE just created in chat is always shown, whatever filter was left on from before
      if (S.hl && !rows.some(p => p.id === S.hl)) {
        try { const x = await api("/api/ai/proposals/" + S.hl); rows = [x, ...rows]; S.propCat = ""; cat.value = ""; } catch (e) { /* not visible to this user */ }
      }
      if (S.hl && S.propCat) { const hp = rows.find(p => p.id === S.hl); if (hp && hp.category !== S.propCat) { S.propCat = ""; cat.value = ""; } }
      drawList();
      const hl = list.querySelector(".hl"); if (hl) { hl.scrollIntoView({ block: "center" }); }
      S.hl = null;
    } catch (e) { list.appendChild(h("div", "warnbox", e.message)); }
  }
  function proposalCard(p) {
    const c = h("div", "card"), head = h("div", "prop-head");
    head.append(h("b", "", (p.label || p.kind) + " · " + p.id.slice(0, 8)));
    if (p.category) head.appendChild(h("span", "tag", p.category));
    head.appendChild(h("span", "tag " + (p.direct_post ? "bad" : "acc"), p.direct_post ? "posts immediately" : "creates a draft"));
    head.appendChild(h("span", "tag " + (STAT[p.status] || ""), p.status));
    c.appendChild(head);
    const kv = h("dl", "kv"), view = p.view || { facts: [], columns: [], rows: [] };
    const add = (k, v) => { if (v != null && v !== "") { kv.append(h("dt", "", k), h("dd", "", String(v))); } };
    add("Requested by", p.created_by + " · " + ago(p.created_at));
    view.facts.forEach(f => add(f[0], f[1]));
    add("Why", p.rationale);
    if (p.decided_by) add("Decision", p.status + " by " + p.decided_by + (p.decision_note ? " · " + p.decision_note : ""));
    c.appendChild(kv);
    if (view.rows && view.rows.length) {
      const wrap = h("div", "tablewrap"), t = h("table"), tr = h("tr");
      view.columns.forEach((k, i) => tr.appendChild(h("th", i ? "num" : "", k))); t.appendChild(tr);
      view.rows.forEach(rw => { const r = h("tr"); rw.forEach((v, i) => r.appendChild(h("td", i ? "num" : "", v == null ? "" : String(v)))); t.appendChild(r); });
      wrap.appendChild(t); c.appendChild(wrap);
    }
    ((p.validation && p.validation.warnings) || []).forEach(w => c.appendChild(h("div", "warnbox", "⚠ " + w)));
    if (p.sap_result) {
      const r = p.sap_result;
      if (r.error) {
        c.appendChild(h("div", "warnbox", "SAP said: " + r.error));
      } else {
        const sap = p.sap || {}, box = h("div", "sapno");
        const num = sap.number != null ? sap.number : (r.doc_num != null ? r.doc_num : (r.key != null ? r.key : r.doc_entry));
        box.appendChild(h("span", "tag " + (r.mode === "draft" ? "acc" : "ok"), r.mode === "draft" ? "Draft created in SAP" : "Posted in SAP"));
        box.appendChild(h("b", "", r.reference || ("Document " + num)));
        if (num != null) {
          const cp = h("button", "btn small", "Copy " + (typeof num === "number" ? "number" : "code")); cp.type = "button";
          cp.addEventListener("click", async () => { try { await navigator.clipboard.writeText(String(num)); toast("Copied " + num + " · search it in SAP"); } catch (e) { toast(String(num)); } });
          box.appendChild(cp);
        }
        if (r.verified_in_sap === false) box.appendChild(h("span", "muted", "(could not be re-read from SAP — check it there)"));
        if (r.recovered) box.appendChild(h("span", "muted", "(found in SAP after a connection problem; not posted twice)"));
        if (r.total_differs) box.appendChild(h("div", "warnbox", "⚠ " + r.total_differs));
        if (p.executed_at) box.appendChild(h("div", "muted", "Posted " + ago(p.executed_at) + " · proposal " + p.id));
        c.appendChild(box);
      }
    }
    if (p.status === "failed" && p.approvable) {
      const act = h("div", "actions"), rt = h("button", "btn primary", "Retry"); rt.type = "button";
      rt.title = "MIKE first checks SAP so nothing is posted twice";
      rt.addEventListener("click", async () => {
        rt.disabled = true;
        try { const x = await api("/api/ai/proposals/" + p.id + "/retry", { method: "POST", body: {} }); toast(x.status === "executed" ? "Posted · " + ((x.sap && x.sap.text) || "done") : "Failed again: " + ((x.sap_result && x.sap_result.error) || ""), 9000); }
        catch (e) { toast(e.message, 8000); }
        S.hl = p.id; loadProposals(); refreshPending();
      });
      act.appendChild(rt); c.appendChild(act);
    }
    if (p.status === "pending") {
      const act = h("div", "actions");
      if (p.approvable) {
        const ok = h("button", "btn primary", p.direct_post ? "Approve & post" : "Approve → create SAP draft"); ok.type = "button";
        ok.addEventListener("click", async () => {
          const what = (p.label || "proposal").toLowerCase();
          if (!confirm(p.direct_post ? "Approve this " + what + "?\n\nIt will be POSTED to SAP immediately. Check the details first." : "Approve this " + what + "?\n\nIt will be created in SAP as a DRAFT for review.")) return;
          ok.disabled = true; try {
            const x = await api("/api/ai/proposals/" + p.id + "/approve", { method: "POST", body: {} });
            toast(x.status === "executed" ? ((x.sap && x.sap.text) || "Done") + " · " + (x.sap_result && x.sap_result.mode === "draft" ? "draft created in SAP" : "posted in SAP") : "SAP refused: " + ((x.sap_result && x.sap_result.error) || "see the proposal"), 10000);
          } catch (e) { toast(e.message, 8000); }
          S.propFilter = ""; S.hl = p.id; loadProposals(""); refreshPending();
        });
        const no = h("button", "btn danger", "Reject"); no.type = "button";
        no.addEventListener("click", async () => {
          const note = prompt("Reason for rejecting (optional):"); if (note === null) return;
          try { await api("/api/ai/proposals/" + p.id + "/reject", { method: "POST", body: { note: note || null } }); toast("Rejected"); } catch (e) { toast(e.message); }
          S.propFilter = ""; loadProposals(""); refreshPending();
        });
        act.append(ok, no);
      } else act.appendChild(h("span", "muted", "Waiting for a user with " + (p.category || "the right") + " approval rights" + (S.me && S.me.username === p.created_by ? " (self-approval is off)" : "") + "."));
      c.appendChild(act);
    }
    return c;
  }

  /* ---------- audit ---------- */
  async function loadAudit(f) {
    f = f || S.auditFilter || {}; S.auditFilter = f;
    const body = $("#auditBody"); body.innerHTML = "";
    const head = h("div", "page-h"); head.appendChild(h("h2", "", "Audit log"));
    const ev = h("input"); ev.type = "text"; ev.placeholder = "Event (e.g. tool_call)"; ev.value = f.event || ""; ev.style.width = "190px";
    const us = h("input"); us.type = "text"; us.placeholder = "User"; us.value = f.username || ""; us.style.width = "140px";
    const go = h("button", "btn small", "Apply"); go.type = "button"; go.addEventListener("click", () => loadAudit({ event: ev.value.trim(), username: us.value.trim() }));
    head.append(ev, us, go); body.appendChild(head);
    try {
      const q = new URLSearchParams({ limit: 200 }); if (f.event) q.set("event", f.event); if (f.username) q.set("username", f.username);
      const r = await api("/api/ai/audit?" + q);
      if (!r.events.length) { body.appendChild(h("div", "empty", "No events match.")); return; }
      const wrap = h("div", "tablewrap"), t = h("table"), hr = h("tr");
      ["When", "User", "Event", "Subject", "Result", "Details"].forEach(x => hr.appendChild(h("th", "", x))); t.appendChild(hr);
      r.events.forEach(e => {
        const tr = h("tr");
        tr.append(h("td", "", new Date(e.ts).toLocaleString()), h("td", "", e.username || ""), h("td", "mono", e.event), h("td", "mono", (e.subject || "").slice(0, 18)), h("td", "", e.ok ? "ok" : "failed"));
        const td = h("td"); td.style.whiteSpace = "normal"; td.style.maxWidth = "380px";
        const d = h("details"); d.appendChild(h("summary", "muted", "view")); const pre = h("pre", "mono", JSON.stringify(e.detail, null, 1)); pre.style.cssText = "margin:6px 0;font-size:12px;white-space:pre-wrap"; d.appendChild(pre); td.appendChild(d);
        tr.appendChild(td); t.appendChild(tr);
      });
      wrap.appendChild(t); body.appendChild(wrap);
    } catch (e) { body.appendChild(h("div", "warnbox", e.message)); }
  }

  /* ---------- users ---------- */
  async function loadUsers() {
    const body = $("#usersBody"); body.innerHTML = "";
    const head = h("div", "page-h"); head.appendChild(h("h2", "", "Users")); body.appendChild(head);
    const form = h("form", "card"); form.style.marginBottom = "14px";
    form.innerHTML = '<b>Add a user</b><div class="row" style="margin-top:8px"><div><label for="nu">Username</label><input id="nu" type="text" required minlength="3" autocomplete="off"></div>' +
      '<div><label for="np">Password (10+ characters)</label><input id="np" type="password" required minlength="10" autocomplete="new-password"></div>' +
      '<div><label for="nr">Role</label><select id="nr"><option value="viewer">viewer · read</option><option value="analyst">analyst · + analytics</option><option value="sales">sales · sales documents</option><option value="buyer">buyer · purchasing documents</option><option value="warehouse">warehouse · inventory</option><option value="accountant">accountant · payments &amp; journals</option><option value="admin">admin · everything</option></select></div></div>' +
      '<div class="err" id="nuErr"></div><button class="btn primary">Create user</button>';
    form.addEventListener("submit", async e => {
      e.preventDefault(); $("#nuErr", form).textContent = "";
      try { await api("/api/auth/users", { method: "POST", body: { username: $("#nu", form).value.trim(), password: $("#np", form).value, role: $("#nr", form).value } }); toast("User created"); loadUsers(); }
      catch (err) { $("#nuErr", form).textContent = err.message; }
    });
    body.appendChild(form);
    try {
      const r = await api("/api/auth/users"), wrap = h("div", "tablewrap"), t = h("table"), hr = h("tr");
      ["User", "Role", "Status", ""].forEach(x => hr.appendChild(h("th", "", x))); t.appendChild(hr);
      r.users.forEach(u => {
        const tr = h("tr"); tr.append(h("td", "", u.username), h("td", "", u.role), h("td", "", u.active ? "active" : "disabled"));
        const td = h("td");
        if (u.username !== S.me.username) {
          const b = h("button", "btn small", u.active ? "Disable" : "Enable"); b.type = "button";
          b.addEventListener("click", async () => { try { await api("/api/auth/users/" + encodeURIComponent(u.username), { method: "PATCH", body: { active: !u.active } }); loadUsers(); } catch (e) { toast(e.message); } });
          td.appendChild(b);
        }
        tr.appendChild(td); t.appendChild(tr);
      });
      wrap.appendChild(t); body.appendChild(wrap);
    } catch (e) { body.appendChild(h("div", "warnbox", e.message)); }
  }

  /* ---------- keyboard ---------- */
  document.addEventListener("keydown", e => {
    if (e.altKey && e.key.toLowerCase() === "m" && S.me) { e.preventDefault(); $("#mic").click(); }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && S.me) { e.preventDefault(); document.body.classList.add("nav-open"); $("#convoSearch").focus(); }
    if (e.key === "Escape") { if (V.speaking) { Lv.stopSay(); setSpeaking(false); } if (V.listening) { V.cancelListen(); hideListening(); } }
  });

  /* ---------- boot ---------- */
  applyTheme();
  (async () => {
    if (S.token) { try { await enter(); return; } catch (e) { /* fall through */ } }
    $("#login").classList.remove("hidden");
  })();
})();
