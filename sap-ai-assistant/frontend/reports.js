/* MIKE Reports: library, parameter form, KPI cards, charts, sortable tables, Excel/CSV export, print.
   Loaded after app.js's helpers exist; app.js calls MikeReports.init({...}) and MikeReports.show(). */
(function () {
  "use strict";
  let X = null;                                   // helpers from app.js
  const R = { cat: null, reports: [], cats: [], periodParams: [], cur: null, view: "library", q: "", cat_sel: "all", last: null, form: {} };
  const favs = () => { try { return new Set(JSON.parse(X.ls.get("mike.repfavs") || "[]")); } catch (e) { return new Set(); } };
  const saveFavs = s => X.ls.set("mike.repfavs", JSON.stringify([...s]));
  const $ = (s, r) => (r || document).querySelector(s);
  const h = (...a) => X.h(...a);

  /* ---------- formatting ---------- */
  const nf = (n, d) => Number(n).toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d == null ? 2 : d });
  function fmt(v, type) {
    if (v == null || v === "") return "";
    if (typeof v === "number" || (type !== "text" && type !== "date" && !isNaN(v))) {
      const n = Number(v);
      switch (type) {
        case "money": return nf(n, Math.abs(n) >= 1000 ? 0 : 2);
        case "int": return nf(n, 0);
        case "days": return nf(n, 0);
        case "pct": return nf(n, 1) + "%";
        case "num": return nf(n, 2);
        default: return typeof v === "number" ? nf(n, 2) : String(v);
      }
    }
    if (type === "date") return String(v).slice(0, 10);
    return String(v);
  }
  function kpiText(k) {
    if (k.value == null) return "—";
    switch (k.format) {
      case "money": return nf(k.value, Math.abs(k.value) >= 1000 ? 0 : 2);
      case "int": return nf(k.value, 0);
      case "pct": return nf(k.value, 1) + "%";
      case "days": return nf(k.value, 1) + " d";
      case "num": return nf(k.value, 2);
      default: return String(k.value);
    }
  }

  /* ---------- library ---------- */
  async function loadCatalog() {
    if (R.reports.length) return;
    const d = await X.api("/api/reports");
    R.reports = d.reports; R.cats = d.categories; R.periodParams = d.period_params;
    try { R.unseen = (await X.api("/api/jobs")).unseen_alerts || 0; } catch (e) { R.unseen = 0; }
    try { R.unseenIns = (await X.api("/api/insights?unseen=true")).unseen || 0; } catch (e) { R.unseenIns = 0; }
  }
  function body() { return $("#repBody"); }

  async function show() {
    const b = body(); b.innerHTML = "";
    b.appendChild(h("div", "empty", "Loading reports…"));
    try { await loadCatalog(); } catch (e) { b.innerHTML = ""; b.appendChild(h("div", "warnbox", e.message)); return; }
    if (R.cur) openReport(R.cur.id, true); else library();
  }

  function library() {
    R.cur = null; R.view = "library";
    const b = body(); b.innerHTML = "";
    const head = h("div", "page-h"); head.appendChild(h("h2", "", "Reports"));
    head.appendChild(tabs("library"));
    const q = h("input"); q.type = "search"; q.placeholder = "Search " + R.reports.length + " reports (e.g. margin, ageing, stock)"; q.value = R.q; q.className = "rp-search"; q.setAttribute("aria-label", "Search reports");
    head.appendChild(q); b.appendChild(head);
    b.appendChild(h("p", "muted rp-lead", "Ready-made reports computed live from SAP. Open one, choose a period, then export to Excel or print. No separate BI tool needed."));
    const chips = h("div", "rp-chips"); b.appendChild(chips);
    const grid = h("div", "rp-grid"); b.appendChild(grid);
    const F = favs();

    const draw = () => {
      chips.innerHTML = "";
      const mk = (id, label, n) => { const c = h("button", "rp-chip" + (R.cat_sel === id ? " on" : ""), label + (n != null ? " " + n : "")); c.type = "button"; c.addEventListener("click", () => { R.cat_sel = id; draw(); }); chips.appendChild(c); };
      mk("all", "All", R.reports.length);
      if (F.size) mk("fav", "★ Favourites", F.size);
      R.cats.forEach(c => c.count && mk(c.id, c.label, c.count));
      const words = R.q.toLowerCase().split(/\s+/).filter(Boolean);
      const list = R.reports.filter(r => {
        if (R.cat_sel === "fav" ? !F.has(r.id) : (R.cat_sel !== "all" && r.category !== R.cat_sel)) return false;
        const hay = (r.id + " " + r.title + " " + r.description + " " + r.tags.join(" ") + " " + r.category_label).toLowerCase();
        return words.every(w => hay.includes(w));
      });
      grid.innerHTML = "";
      if (!list.length) { grid.appendChild(h("div", "empty", "No report matches. Try fewer words.")); return; }
      list.forEach(r => {
        const card = h("div", "rp-card"); card.tabIndex = 0; card.setAttribute("role", "button");
        const top = h("div", "rp-card-top"); top.appendChild(h("span", "rp-tag rp-" + r.category, r.category_label));
        const star = h("button", "rp-star" + (F.has(r.id) ? " on" : ""), F.has(r.id) ? "★" : "☆"); star.type = "button"; star.title = "Favourite"; star.setAttribute("aria-label", "Favourite " + r.title);
        star.addEventListener("click", e => { e.stopPropagation(); F.has(r.id) ? F.delete(r.id) : F.add(r.id); saveFavs(F); draw(); });
        top.appendChild(star); card.appendChild(top);
        card.appendChild(h("b", "", r.title)); card.appendChild(h("p", "", r.description));
        const go = () => openReport(r.id);
        card.addEventListener("click", go); card.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
        grid.appendChild(card);
      });
    };
    q.addEventListener("input", () => { R.q = q.value; draw(); });
    draw();
  }

  function tabs(active) {
    const t = h("div", "rp-tabs");
    [["library", "Library", library], ...(R.extraViews || []).map(v => [v.id, v.label, v.fn]), ["jobs", "Schedules & alerts", jobsView]].forEach(([id, label, fn]) => {
      const b = h("button", "rp-tab" + (active === id ? " on" : ""), label); b.type = "button";
      const n = id === "jobs" ? R.unseen : id === "insights" ? R.unseenIns : 0;
      if (n) b.appendChild(h("span", "rp-badge", String(n)));
      b.addEventListener("click", () => { R.cur = null; fn(); }); t.appendChild(b);
    });
    return t;
  }

  /* ---------- schedules & alerts ---------- */
  const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const when = j => { const s = j.spec; if (j.kind === "alert") return "checked every " + (s.every_minutes >= 60 ? s.every_minutes / 60 + " h" : s.every_minutes + " min");
    const hh = String(s.hour).padStart(2, "0") + ":00"; return s.frequency === "daily" ? "every day at " + hh : s.frequency === "weekly" ? "every " + DAYS[s.weekday] + " at " + hh : "day " + s.day + " of each month at " + hh; };

  async function jobsView() {
    R.cur = null; R.view = "jobs";
    const b = body(); b.innerHTML = "";
    const head = h("div", "page-h"); head.appendChild(h("h2", "", "Reports")); head.appendChild(tabs("jobs")); b.appendChild(head);
    b.appendChild(h("p", "muted rp-lead", "Schedules e-mail a report (Excel attached) on a timetable. Alerts watch one figure and tell you when it crosses a limit. Create them from any report with the Schedule and Alert buttons."));
    const box = h("div"); b.appendChild(box); box.appendChild(h("div", "empty", "Loading…"));
    try {
      const [d, st] = await Promise.all([X.api("/api/jobs"), X.api("/api/jobs/status")]);
      R.unseen = 0; box.innerHTML = "";
      if (!st.email_configured) box.appendChild(h("div", "warnbox", "E-mail is not set up yet (SMTP_HOST and SMTP_FROM in the .env file), so schedules cannot be created and alerts will only show here."));
      if (d.alert_events.length) {
        const a = h("section", "rp-table"); a.appendChild(h("h3", "", "Recent alerts"));
        d.alert_events.slice(0, 8).forEach(e => a.appendChild(h("p", "rp-alert" + (e.seen ? "" : " new"), e.ts.slice(0, 16).replace("T", " ") + " · " + e.name + " — " + e.message)));
        const ok = h("button", "btn small", "Mark all as seen"); ok.type = "button"; ok.addEventListener("click", async () => { await X.api("/api/jobs/alerts/seen", { method: "POST" }); jobsView(); }); a.appendChild(ok); box.appendChild(a);
      }
      if (R.hooks.jobsExtra) await R.hooks.jobsExtra(box, d);
      if (!d.jobs.length) { box.appendChild(h("div", "empty", "Nothing yet. Open a report and press Schedule or Alert.")); return; }
      const t = h("section", "rp-table"), tb = h("table", "rp-jobs"), hd = h("tr");
      ["Name", "Type", "Report", "When", "Sent to", "Last run", "Result", ""].forEach(c => hd.appendChild(h("th", "", c)));
      tb.appendChild(h("thead")).appendChild(hd);
      const body_ = h("tbody"); tb.appendChild(body_);
      d.jobs.forEach(j => {
        const r = h("tr"), rep = R.reports.find(x => x.id === j.report_id);
        const res = h("td", j.last_status === "error" ? "neg" : "", j.last_message || "Not run yet"); res.style.whiteSpace = "normal"; res.style.minWidth = "200px";
        r.append(h("td", "", j.name + (j.enabled ? "" : " (off)")), h("td", "", j.kind === "alert" ? "Alert: " + j.spec.kpi + " " + j.spec.op + " " + j.spec.threshold : "Schedule"),
                 h("td", "", rep ? rep.title : j.report_id), h("td", "", when(j)), h("td", "", j.recipients.join(", ") || "in app only"),
                 h("td", "", j.last_run ? j.last_run.replace("T", " ").slice(0, 16) : "—"), res);
        const act = h("td"); act.style.whiteSpace = "nowrap";
        const mk = (label, fn) => { const x = h("button", "btn small", label); x.type = "button"; x.addEventListener("click", fn); act.appendChild(x); act.appendChild(document.createTextNode(" ")); };
        mk("Run now", async ev => { ev.target.disabled = true; try { const o = await X.api("/api/jobs/" + j.id + "/run", { method: "POST" }); X.toast(o.message, 5000); } catch (e) { X.toast(e.message, 6000); } jobsView(); });
        mk(j.enabled ? "Turn off" : "Turn on", async () => { await X.api("/api/jobs/" + j.id, { method: "PATCH", body: { enabled: !j.enabled } }); jobsView(); });
        mk("Delete", async () => { if (!confirm("Delete '" + j.name + "'?")) return; await X.api("/api/jobs/" + j.id, { method: "DELETE" }); jobsView(); });
        r.appendChild(act); body_.appendChild(r);
      });
      const sc = h("div", "rp-scroll"); sc.appendChild(tb); t.appendChild(sc); box.appendChild(t);
    } catch (e) { box.innerHTML = ""; box.appendChild(h("div", "warnbox", e.message)); }
  }

  function jobDialog(kind, opts) {
    opts = opts || {};
    const rep = R.cur, res = R.last; if (!rep || !res) return;
    let dlg = $("#jobDlg"); if (dlg) dlg.remove();
    dlg = h("dialog", "rp-drill rp-job"); dlg.id = "jobDlg";
    const hd = h("div", "dlg-h"); hd.appendChild(h("h3", "", (kind === "alert" ? "Alert on " : "Schedule ") + rep.title));
    const x = h("button", "icon-btn"); x.type = "button"; x.setAttribute("aria-label", "Close"); x.appendChild(X.icon("i-x")); x.addEventListener("click", () => dlg.close()); hd.appendChild(x);
    const bd = h("form", "dlg-b rp-form rp-jobform"); const msg = h("div", "warnbox hidden");
    const inp = (type, val, attrs) => { const e = h("input"); e.type = type; e.value = val; Object.assign(e, attrs || {}); return e; };
    const sel = (opts, val) => { const e = h("select"); opts.forEach(([v, l]) => { const o = h("option", "", l); o.value = v; e.appendChild(o); }); e.value = val; return e; };
    const name = inp("text", opts.name || (kind === "alert" ? "Alert: " : "") + rep.title); name.maxLength = 80;
    const to = inp("text", ""); to.placeholder = "name@company.com, another@company.com";
    bd.appendChild(field("Name", name)); bd.appendChild(field(kind === "alert" ? "E-mail to (optional)" : "E-mail to", to));
    let f = {};
    if (kind === "schedule") {
      f.freq = sel([["daily", "Every day"], ["weekly", "Every week"], ["monthly", "Every month"]], opts.freq || "weekly");
      f.wd = sel(DAYS.map((d, i) => [i, d]), 0); f.day = inp("number", 1, { min: 1, max: 28 }); f.hour = sel([...Array(24).keys()].map(i => [i, String(i).padStart(2, "0") + ":00"]), opts.hour != null ? opts.hour : 7);
      f.fmt = sel([["xlsx", "Excel file"], ["csv", "CSV (first table)"], ["none", "No attachment"]], "xlsx");
      const wW = field("Day of week", f.wd), wD = field("Day of month (1-28)", f.day);
      const sync = () => { wW.classList.toggle("hidden", f.freq.value !== "weekly"); wD.classList.toggle("hidden", f.freq.value !== "monthly"); }; f.freq.addEventListener("change", sync); 
      bd.append(field("How often", f.freq), wW, wD, field("Time (server clock)", f.hour), field("Attachment", f.fmt)); sync();
      bd.appendChild(h("p", "muted rp-tnote", "The period you chose (" + (res.period ? res.period.label : "n/a") + ") is used each time; presets such as 'last month' move forward automatically."));
    } else {
      const nums = res.kpis.filter(k => typeof k.value === "number");
      if (!nums.length) { bd.appendChild(h("div", "warnbox", "This report has no numeric figure to watch.")); }
      f.kpi = sel(nums.map(k => [k.label, k.label + " (now " + kpiText(k) + ")"]), nums[0] ? nums[0].label : "");
      f.op = sel([[">", "goes above"], ["<", "falls below"], [">=", "reaches or exceeds"], ["<=", "reaches or falls under"]], ">");
      f.th = inp("number", nums[0] ? nums[0].value : 0, { step: "any" });
      f.every = sel([[15, "15 minutes"], [60, "hour"], [240, "4 hours"], [1440, "day"]], 60);
      f.cool = sel([[0, "every check"], [24, "once a day"], [168, "once a week"]], 24);
      bd.append(field("Watch", f.kpi), field("When it", f.op), field("Limit", f.th), field("Check every", f.every), field("Tell me", f.cool));
    }
    const ft = h("div", "rp-drill-f"); const save = h("button", "btn primary", "Save"); save.type = "submit"; ft.appendChild(save);
    bd.addEventListener("submit", async e => {
      e.preventDefault(); save.disabled = true; msg.classList.add("hidden");
      const q = new URLSearchParams(query()), params = {}; q.forEach((v, k) => { params[k] = v; });
      const spec = kind === "schedule" ? { frequency: f.freq.value, weekday: +f.wd.value, day: +f.day.value, hour: +f.hour.value, format: f.fmt.value }
        : { kpi: f.kpi.value, op: f.op.value, threshold: +f.th.value, every_minutes: +f.every.value, cooldown_hours: +f.cool.value };
      try {
        const j = await X.api("/api/jobs", { method: "POST", body: { kind, name: name.value.trim(), report_id: rep.id, params, spec, recipients: to.value.split(/[,;\s]+/).filter(Boolean) } });
        dlg.close(); X.toast((kind === "alert" ? "Alert" : "Schedule") + " saved. Next check: " + j.next_run.replace("T", " ").slice(0, 16), 5000);
      } catch (err) { msg.textContent = err.message; msg.classList.remove("hidden"); save.disabled = false; }
    });
    bd.appendChild(msg); dlg.append(hd, bd, ft); document.body.appendChild(dlg); dlg.addEventListener("close", () => dlg.remove());
    ft.querySelector("button").addEventListener("click", () => bd.requestSubmit());
    dlg.showModal();
  }

  /* ---------- one report ---------- */
  function openReport(id, keep) {
    const rep = R.reports.find(r => r.id === id); if (!rep) { library(); return; }
    R.cur = rep; R.view = "report";
    if (!keep || !R.form[id]) R.form[id] = defaults(rep);
    const b = body(); b.innerHTML = "";
    const back = h("button", "btn small", "← All reports"); back.type = "button"; back.addEventListener("click", library);
    const head = h("div", "page-h"); head.append(back, h("h2", "", rep.title)); b.appendChild(head);
    b.appendChild(h("p", "muted rp-lead", rep.description));
    b.appendChild(form(rep));
    const out = h("div", "rp-out", ""); out.id = "repOut"; b.appendChild(out);
    const need = rep.params.some(p => p.required && !R.form[id][p.key]);
    if (need) out.appendChild(h("div", "empty", "Fill in the required field above, then press Run."));
    else run();
  }
  function defaults(rep) {
    const f = {};
    if (rep.period) f.period = rep.period;
    rep.params.forEach(p => { f[p.key] = p.default == null ? "" : p.default; });
    return f;
  }
  function field(label, input, help) {
    const w = h("label", "rp-f"); w.appendChild(h("span", "", label)); w.appendChild(input); if (help) w.title = help; return w;
  }
  function form(rep) {
    const f = R.form[rep.id], box = h("form", "rp-form"); box.addEventListener("submit", e => { e.preventDefault(); run(); });
    if (rep.period) {
      const sel = h("select"); R.periodParams[0].choices.forEach(([v, l]) => { const o = h("option", "", l); o.value = v; sel.appendChild(o); });
      sel.value = f.period || rep.period;
      const from = h("input"); from.type = "date"; from.value = f.start || ""; const to = h("input"); to.type = "date"; to.value = f.end || "";
      const wf = field("From", from), wt = field("To", to);
      const toggle = () => { const c = sel.value === "custom"; wf.classList.toggle("hidden", !c); wt.classList.toggle("hidden", !c); };
      sel.addEventListener("change", () => { f.period = sel.value; toggle(); });
      from.addEventListener("change", () => { f.start = from.value; }); to.addEventListener("change", () => { f.end = to.value; });
      box.append(field("Period", sel), wf, wt); toggle();
    }
    rep.params.forEach(p => {
      let el;
      if (p.kind === "choice") { el = h("select"); p.choices.forEach(([v, l]) => { const o = h("option", "", l); o.value = v; el.appendChild(o); }); el.value = f[p.key]; el.addEventListener("change", () => { f[p.key] = el.value; }); }
      else if (p.kind === "bool") { el = h("input"); el.type = "checkbox"; el.checked = f[p.key] === true || f[p.key] === "true"; el.addEventListener("change", () => { f[p.key] = el.checked; }); }
      else if (p.kind === "int") { el = h("input"); el.type = "number"; el.min = p.minimum; el.max = p.maximum; el.value = f[p.key]; el.addEventListener("input", () => { f[p.key] = el.value; }); }
      else if (p.kind === "date") { el = h("input"); el.type = "date"; el.value = f[p.key]; el.addEventListener("change", () => { f[p.key] = el.value; }); }
      else { el = h("input"); el.type = "text"; el.value = f[p.key]; el.placeholder = p.lookup ? p.lookup + " code" : ""; el.addEventListener("input", () => { f[p.key] = el.value.trim(); }); if (p.required) el.required = true; }
      box.appendChild(field(p.label + (p.required ? " *" : ""), el, p.help));
      if (p.kind === "bool") box.lastChild.classList.add("rp-check");
    });
    const go = h("button", "btn primary", "Run report"); go.type = "submit"; go.id = "repRun"; box.appendChild(go);
    return box;
  }
  function query(extra) {
    const f = R.form[R.cur.id], q = new URLSearchParams();
    Object.keys(f).forEach(k => {
      let v = f[k]; if (v === "" || v == null || v === false) { if (v === false) q.set(k, "false"); return; }
      if ((k === "start" || k === "end") && f.period !== "custom") return;
      q.set(k, v === true ? "true" : v);
    });
    Object.keys(extra || {}).forEach(k => q.set(k, extra[k]));
    return q.toString();
  }

  async function run(refresh) {
    const out = $("#repOut"), btn = $("#repRun"), rep = R.cur; if (!out || !rep) return;
    if (btn) btn.disabled = true;
    out.innerHTML = ""; out.appendChild(h("div", "empty", "Reading SAP and calculating…"));
    try {
      const res = await X.api("/api/reports/" + encodeURIComponent(rep.id) + "?" + query(refresh === true ? { refresh: 1 } : null));
      if (R.cur !== rep) return;
      R.last = res; render(out, res);
    } catch (e) { out.innerHTML = ""; out.appendChild(h("div", "warnbox", e.message)); }
    if (btn) btn.disabled = false;
  }

  function render(out, res) {
    out.innerHTML = "";
    const bar = h("div", "rp-bar");
    const meta = [res.period ? res.period.label : null, res.rows_read ? nf(res.rows_read) + " records read" : null, (res.cached ? "saved result from " + res.cache_age_s + " s ago" : "ready in " + (res.duration_ms / 1000).toFixed(1) + " s"),
      { sql: "read from SQL Server", service_layer: "read via SAP Service Layer", mixed: "read from SQL Server + Service Layer" }[res.data_source]].filter(Boolean).join(" · ");
    bar.appendChild(h("span", "muted", meta));
    const sp = h("span", "grow"); bar.appendChild(sp);
    const rf = h("button", "btn small", "Refresh"); rf.type = "button"; rf.prepend(X.icon("i-refresh", 15)); rf.title = "Read SAP again instead of using the saved result"; rf.addEventListener("click", () => run(true));
    const xl = h("button", "btn small", "Excel"); xl.type = "button"; xl.prepend(X.icon("i-down", 15)); xl.title = "Download every table as an .xlsx workbook"; xl.addEventListener("click", () => download("xlsx"));
    const pr = h("button", "btn small", "Print / PDF"); pr.type = "button"; pr.addEventListener("click", () => { document.body.classList.add("printing-report"); window.print(); setTimeout(() => document.body.classList.remove("printing-report"), 500); });
    const ask = h("button", "btn small", "Ask MIKE about this"); ask.type = "button"; ask.addEventListener("click", askMike);
    const sch = h("button", "btn small", "Schedule"); sch.type = "button"; sch.title = "E-mail this report on a timetable"; sch.addEventListener("click", () => jobDialog("schedule"));
    const pin = h("button", "btn small", "Pin"); pin.type = "button"; pin.title = "Pin a figure, chart or table from this report to a dashboard"; pin.addEventListener("click", () => R.hooks.pin && R.hooks.pin(R.cur, res, query()));
    const alr = h("button", "btn small", "Alert"); alr.type = "button"; alr.title = "Get told when a figure crosses a limit"; alr.addEventListener("click", () => jobDialog("alert"));
    bar.append(rf, xl, pr, pin, sch, alr, ask); out.appendChild(bar);
    if ((res.highlights || []).length) { const hl = h("div", "rp-hl"); hl.appendChild(h("b", "", "Highlights")); const ul = h("ul"); res.highlights.forEach(t => ul.appendChild(h("li", "", t))); hl.appendChild(ul); out.appendChild(hl); }

    (res.warnings || []).forEach(w => out.appendChild(h("div", "warnbox", "⚠ " + w)));
    if (res.kpis.length) {
      const k = h("div", "kpis rp-kpis");
      res.kpis.forEach(x => {
        const c = h("div", "kpi"); c.appendChild(h("div", "l", x.label)); c.appendChild(h("div", "v", kpiText(x)));
        if (x.change_pct != null) { const up = x.change_pct >= 0; c.appendChild(h("div", "rp-delta " + (up ? "up" : "down"), (up ? "▲ " : "▼ ") + nf(Math.abs(x.change_pct), 1) + "%" + (x.hint ? " " + x.hint : ""))); }
        else if (x.hint) c.appendChild(h("div", "rp-hint", x.hint));
        k.appendChild(c);
      });
      out.appendChild(k);
    }
    if (res.charts.length) { const g = h("div", "grid2 rp-charts"); res.charts.forEach(s => g.appendChild(X.drawChart(s))); out.appendChild(g); }
    res.tables.forEach((t, i) => out.appendChild(table(t, i)));
    if (!res.kpis.length && !res.tables.length && !res.charts.length) out.appendChild(h("div", "empty", res.notes[0] || "No data for these settings."));
    if (res.notes.length) { const n = h("div", "rp-notes"); n.appendChild(h("b", "", "How to read this")); res.notes.forEach(t => n.appendChild(h("p", "", t))); out.appendChild(n); }
  }

  function table(t, idx) {
    const wrap = h("section", "rp-table"), head = h("div", "rp-table-h");
    head.appendChild(h("h3", "", t.title + (t.row_count > 12 ? "  (" + nf(t.row_count) + ")" : "")));
    const sp = h("span", "grow"); head.appendChild(sp);
    let search = null;
    if (t.rows.length > 10) { search = h("input"); search.type = "search"; search.placeholder = "Filter rows"; search.className = "rp-filter"; search.setAttribute("aria-label", "Filter " + t.title); head.appendChild(search); }
    if (t.rows.length) { const csv = h("button", "btn small", "CSV"); csv.type = "button"; csv.title = "Download this table as CSV"; csv.addEventListener("click", () => download("csv", idx)); head.appendChild(csv); }
    wrap.appendChild(head);
    if (t.note) wrap.appendChild(h("p", "muted rp-tnote", t.note));
    if (t.drill && !t.noDrill) wrap.appendChild(h("p", "muted rp-tnote", "Click a row to see the documents behind it."));
    const scroller = h("div", "rp-scroll"), tb = h("table"), thead = h("thead"), tr = h("tr"), tbody = h("tbody");
    let sortKey = null, dir = 1, shown = 100;
    const numeric = c => ["money", "int", "num", "pct", "days"].includes(c.type);
    t.columns.forEach(c => { const th = h("th", numeric(c) ? "n" : "", c.label); th.tabIndex = 0; th.title = "Sort"; const s = () => { dir = sortKey === c.key ? -dir : 1; sortKey = c.key; draw(); }; th.addEventListener("click", s); th.addEventListener("keydown", e => { if (e.key === "Enter") s(); }); tr.appendChild(th); });
    thead.appendChild(tr); tb.append(thead, tbody); scroller.appendChild(tb); wrap.appendChild(scroller);
    const more = h("button", "btn small rp-more", ""); more.type = "button"; more.addEventListener("click", () => { shown += 200; draw(); }); wrap.appendChild(more);
    const draw = () => {
      let rows = t.rows.slice(); const f = search && search.value.trim().toLowerCase();
      if (f) rows = rows.filter(r => t.columns.some(c => String(r[c.key] == null ? "" : r[c.key]).toLowerCase().includes(f)));
      if (sortKey) rows.sort((a, b) => { const x = a[sortKey], y = b[sortKey]; if (x == null) return 1; if (y == null) return -1; return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true })) * dir; });
      tbody.innerHTML = "";
      rows.slice(0, shown).forEach(r => { const row = h("tr"); if (t.drill && !t.noDrill) { row.className = "drillable"; row.tabIndex = 0; row.title = t.drill.label || "Show documents"; const go = () => drillOpen(t.drill, r); row.addEventListener("click", go); row.addEventListener("keydown", e => { if (e.key === "Enter") go(); }); } t.columns.forEach(c => { const v = r[c.key]; const td = h("td", numeric(c) ? "n" : "", fmt(v, c.type)); if (numeric(c) && typeof v === "number" && v < 0) td.classList.add("neg"); row.appendChild(td); }); tbody.appendChild(row); });
      if (!rows.length) { const row = h("tr"); const td = h("td", "muted", "No rows"); td.colSpan = t.columns.length; row.appendChild(td); tbody.appendChild(row); }
      if (t.total && !f) { const row = h("tr", "tot"); t.columns.forEach(c => { const v = t.total[c.key]; row.appendChild(h("td", numeric(c) ? "n" : "", v == null ? "" : fmt(v, c.type))); }); tbody.appendChild(row); }
      $("th.s", thead) && $("th.s", thead).classList.remove("s");
      if (sortKey) { const i = t.columns.findIndex(c => c.key === sortKey); tr.children[i].className += " s"; tr.children[i].dataset.dir = dir > 0 ? "▲" : "▼"; }
      more.classList.toggle("hidden", rows.length <= shown); more.textContent = "Show more (" + nf(rows.length - shown) + " left)";
    };
    if (search) search.addEventListener("input", () => { shown = 100; draw(); });
    draw();
    if (t.truncated) wrap.appendChild(h("p", "warnbox", "Showing the first " + nf(t.rows.length) + " of " + nf(t.row_count) + " rows. The Excel/CSV export contains all of them."));
    return wrap;
  }

  async function download(kind, idx, rid, qs) {
    const rep = R.cur; rid = rid || (rep && rep.id); if (!rid) return;
    X.toast("Preparing " + (kind === "xlsx" ? "Excel file" : "CSV") + "…", 2500);
    try {
      const base = qs != null ? qs : query(), extra = new URLSearchParams({ format: kind, table: idx || 0 }).toString();
      const res = await fetch("/api/reports/" + encodeURIComponent(rid) + "/export?" + base + (base ? "&" : "") + extra, { headers: X.token() ? { Authorization: "Bearer " + X.token() } : {} });
      if (!res.ok) { let d = null; try { d = (await res.json()).detail; } catch (e) { /* not json */ } throw new Error(d || "Export failed (" + res.status + ")"); }
      const blob = await res.blob(), m = /filename="([^"]+)"/.exec(res.headers.get("content-disposition") || "");
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = m ? m[1] : rid + "." + kind; document.body.appendChild(a); a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    } catch (e) { X.toast(e.message, 6000); }
  }

  /* ---------- drill-down: the documents behind a row ---------- */
  async function drillOpen(d, row) {
    const f = R.form[R.cur.id] || {}, q = new URLSearchParams();
    Object.keys(d.params).forEach(k => q.set(k, d.params[k]));
    Object.keys(d.from_row).forEach(k => { if (row[d.from_row[k]] != null) q.set(k, row[d.from_row[k]]); });
    if (d.period && f.period) { q.set("period", f.period); if (f.period === "custom") { q.set("start", f.start || ""); q.set("end", f.end || ""); } }
    else if (!d.period) { const e = new Date(), s = new Date(e.getTime() - 3650 * 864e5); q.set("period", "custom"); q.set("start", s.toISOString().slice(0, 10)); q.set("end", e.toISOString().slice(0, 10)); }
    const rid = d.report, qs = q.toString();
    let dlg = $("#drillDlg"); if (dlg) dlg.remove();
    dlg = h("dialog", "rp-drill"); dlg.id = "drillDlg";
    const hd = h("div", "dlg-h"); hd.appendChild(h("h3", "", (d.label || "Documents") + " · " + (row.name || row.code || "")));
    const x = h("button", "icon-btn"); x.type = "button"; x.setAttribute("aria-label", "Close"); x.appendChild(X.icon("i-x")); x.addEventListener("click", () => dlg.close()); hd.appendChild(x);
    const bd = h("div", "dlg-b rp-drill-b"); bd.appendChild(h("div", "empty", "Reading SAP…"));
    const ft = h("div", "rp-drill-f");
    const xl = h("button", "btn small", "Excel"); xl.type = "button"; xl.addEventListener("click", () => download("xlsx", 0, rid, qs));
    const full = h("button", "btn small", "Open as full report"); full.type = "button";
    full.addEventListener("click", () => { dlg.close(); const rep = R.reports.find(r => r.id === rid); R.form[rid] = Object.assign(defaults(rep), Object.fromEntries(q)); openReport(rid, true); });
    ft.append(xl, full); dlg.append(hd, bd, ft); document.body.appendChild(dlg); dlg.addEventListener("close", () => dlg.remove());
    dlg.showModal();
    try {
      const res = await X.api("/api/reports/" + encodeURIComponent(rid) + "?" + qs);
      bd.innerHTML = "";
      if (res.period) bd.appendChild(h("p", "muted rp-tnote", res.period.label));
      (res.warnings || []).forEach(w => bd.appendChild(h("div", "warnbox", "⚠ " + w)));
      res.tables.forEach((t, i) => { t.noDrill = true; bd.appendChild(table(t, i)); });
      if (!res.tables.length || !res.tables[0].rows.length) bd.appendChild(h("div", "empty", "No documents found."));
    } catch (e) { bd.innerHTML = ""; bd.appendChild(h("div", "warnbox", e.message)); }
  }

  function askMike() {
    const r = R.last; if (!r) return;
    X.askMike("Explain the '" + r.title + "' report" + (r.period ? " for " + r.period.label : "") + ": what stands out, and what should I look at or do about it?");
  }

  /* ---------- hooks for dashboards.js ---------- */
  R.hooks = {}; R.extraViews = [];
  function openWith(id, params) {
    const rep = R.reports.find(r => r.id === id); if (!rep) return;
    R.form[id] = Object.assign(defaults(rep), params || {}); openReport(id, true);
  }
  const api_ = {
    X: () => X, h: (...a) => h(...a), nf, fmt, kpiText, body, field, tabs, openWith, R,
    registerView(v) { R.extraViews.push(v); },
    onJobsExtra(fn) { R.hooks.jobsExtra = fn; }, onPin(fn) { R.hooks.pin = fn; },
    briefingDialog() {
      const rep = R.reports.find(r => r.id === "exec.briefing"); if (!rep) return;
      R.cur = rep; R.form[rep.id] = defaults(rep); R.last = { period: null, kpis: [] };
      jobDialog("schedule", { name: "Morning briefing", freq: "daily", hour: 7 });
    },
  };
  window.MikeReports = { init(helpers) { X = helpers; if (window.MikeDash) window.MikeDash.init(api_); }, show, open: id => { R.cur = R.reports.find(r => r.id === id) || null; } };
})();
