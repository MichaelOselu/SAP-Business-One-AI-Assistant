/* MIKE: dashboards, "what MIKE noticed", budgets, morning-briefing setup and data-feed tokens.
   Plugs into the Reports page as extra tabs (see reports.js: registerView, onPin, onJobsExtra). */
(function () {
  "use strict";
  let C = null, X = null;
  const h = (...a) => C.h(...a);
  const THIS_YEAR = new Date().getFullYear();
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const D = { list: [], templates: [], sel: null };

  const btn = (label, fn, cls) => { const b = h("button", "btn small" + (cls ? " " + cls : ""), label); b.type = "button"; if (fn) b.addEventListener("click", fn); return b; };
  const pageHead = (title, active) => { const hd = h("div", "page-h"); hd.appendChild(h("h2", "", title)); hd.appendChild(C.tabs(active)); return hd; };
  const warn = msg => h("div", "warnbox", msg);
  const report = id => C.R.reports.find(r => r.id === id);

  /* ====================== dashboards ====================== */
  async function dashView() {
    const b = C.body(); b.innerHTML = ""; C.R.view = "dash";
    b.appendChild(pageHead("Reports", "dash"));
    const box = h("div"); b.appendChild(box); box.appendChild(h("div", "empty", "Loading…"));
    try {
      const d = await X.api("/api/dashboards");
      D.list = d.dashboards; D.templates = d.templates;
      if (!D.list.find(x => x.id === D.sel)) D.sel = D.list.length ? D.list[0].id : null;
      drawDash(box);
    } catch (e) { box.innerHTML = ""; box.appendChild(warn(e.message)); }
  }

  function drawDash(box) {
    box.innerHTML = "";
    const cur = D.list.find(x => x.id === D.sel);
    const bar = h("div", "rp-bar");
    if (D.list.length) {
      const sel = h("select", "rp-dsel"); sel.setAttribute("aria-label", "Dashboard");
      D.list.forEach(x => { const o = h("option", "", x.name + (x.mine ? "" : " (shared by " + x.owner + ")")); o.value = x.id; sel.appendChild(o); });
      sel.value = D.sel; sel.addEventListener("change", () => { D.sel = sel.value; drawDash(box); });
      bar.appendChild(sel);
    }
    const tpl = h("select", "rp-dsel"); tpl.setAttribute("aria-label", "Template");
    tpl.appendChild(Object.assign(h("option", "", "New from template…"), { value: "" }));
    D.templates.forEach(t => tpl.appendChild(Object.assign(h("option", "", t.name + " (" + t.widgets + " tiles)"), { value: t.name })));
    tpl.addEventListener("change", async () => {
      if (!tpl.value) return;
      try { const nd = await X.api("/api/dashboards/from-template", { method: "POST", body: { template: tpl.value } }); D.sel = nd.id; dashView(); } catch (e) { X.toast(e.message, 5000); tpl.value = ""; }
    });
    bar.appendChild(tpl);
    bar.appendChild(btn("New empty", async () => {
      const name = prompt("Name of the dashboard"); if (!name) return;
      try { const nd = await X.api("/api/dashboards", { method: "POST", body: { name: name.trim(), widgets: [] } }); D.sel = nd.id; dashView(); } catch (e) { X.toast(e.message, 5000); }
    }));
    if (cur && cur.mine) {
      bar.appendChild(h("span", "grow"));
      const sh = h("label", "rp-share"); const cb = h("input"); cb.type = "checkbox"; cb.checked = cur.shared; sh.append(cb, document.createTextNode(" Share with everyone"));
      cb.addEventListener("change", async () => { try { await X.api("/api/dashboards/" + cur.id, { method: "PUT", body: { shared: cb.checked } }); cur.shared = cb.checked; X.toast(cb.checked ? "Shared: everyone can view it." : "Now private.", 3000); } catch (e) { X.toast(e.message, 5000); } });
      bar.append(sh, btn("Rename", async () => { const n = prompt("New name", cur.name); if (!n) return; await X.api("/api/dashboards/" + cur.id, { method: "PUT", body: { name: n.trim() } }); dashView(); }),
        btn("Delete", async () => { if (!confirm("Delete '" + cur.name + "'?")) return; await X.api("/api/dashboards/" + cur.id, { method: "DELETE" }); D.sel = null; dashView(); }));
    }
    if (cur) bar.appendChild(btn("Refresh", () => loadWidgets(box, cur, true)));
    box.appendChild(bar);
    if (!cur) {
      box.appendChild(h("p", "muted rp-lead", "A dashboard puts the figures you care about on one screen. Start from a template for your role, then pin anything from any report with its Pin button."));
      const g = h("div", "rp-grid");
      D.templates.forEach(t => { const c = h("div", "rp-card"); c.tabIndex = 0; c.setAttribute("role", "button"); c.append(h("b", "", t.name), h("p", "", t.widgets + " tiles ready to go."));
        const go = async () => { try { const nd = await X.api("/api/dashboards/from-template", { method: "POST", body: { template: t.name } }); D.sel = nd.id; dashView(); } catch (e) { X.toast(e.message, 5000); } };
        c.addEventListener("click", go); c.addEventListener("keydown", e => { if (e.key === "Enter") go(); }); g.appendChild(c); });
      box.appendChild(g); return;
    }
    const grid = h("div", "rp-dgrid"); grid.id = "dashGrid"; box.appendChild(grid);
    loadWidgets(box, cur, false);
  }

  async function loadWidgets(box, cur, refresh) {
    const grid = $id("dashGrid", box); if (!grid) return;
    grid.innerHTML = ""; if (!cur.widgets.length) { grid.appendChild(h("div", "empty", "No tiles yet. Open any report and press Pin.")); return; }
    grid.appendChild(h("div", "empty", "Reading SAP…"));
    try {
      const d = await X.api("/api/dashboards/" + cur.id + "/data" + (refresh ? "?refresh=true" : ""));
      if (D.sel !== cur.id) return;
      grid.innerHTML = "";
      d.widgets.forEach(w => grid.appendChild(tile(w, cur)));
    } catch (e) { grid.innerHTML = ""; grid.appendChild(warn(e.message)); }
  }
  const $id = (id, root) => (root || document).querySelector("#" + id);

  function tile(w, cur) {
    const c = h("section", "rp-w" + (w.type === "chart" ? " wide" : w.type === "table" ? " wide" : ""));
    const hd = h("div", "rp-w-h"); const t = h("button", "rp-w-t", w.title); t.type = "button"; t.title = "Open the full report";
    t.addEventListener("click", () => { C.R.cur = null; C.openWith(w.report, w.params); }); hd.appendChild(t);
    if (cur.mine) { const x = h("button", "rp-w-x", "×"); x.type = "button"; x.title = "Remove this tile"; x.setAttribute("aria-label", "Remove " + w.title);
      x.addEventListener("click", async () => { const rest = cur.widgets.filter(k => k.id !== w.id); try { const nd = await X.api("/api/dashboards/" + cur.id, { method: "PUT", body: { widgets: rest } }); Object.assign(cur, nd); c.remove(); } catch (e) { X.toast(e.message, 5000); } }); hd.appendChild(x); }
    c.appendChild(hd);
    if (w.error) { c.appendChild(h("p", "muted rp-w-err", w.error)); return c; }
    if (w.type === "kpi") {
      c.appendChild(h("div", "rp-w-v", C.kpiText(w)));
      if (w.change_pct != null) { const up = w.change_pct >= 0; c.appendChild(h("div", "rp-delta " + (up ? "up" : "down"), (up ? "▲ " : "▼ ") + C.nf(Math.abs(w.change_pct), 1) + "%" + (w.hint ? " " + w.hint : ""))); }
      else if (w.hint) c.appendChild(h("div", "rp-hint", w.hint));
    } else if (w.type === "chart") { c.appendChild(X.drawChart(w.chart)); }
    else {
      const tb = h("table"), th = h("tr"); const cols = w.table.columns.slice(0, 6);
      cols.forEach(k => th.appendChild(h("th", /^(money|int|num|pct|days)$/.test(k.type) ? "n" : "", k.label))); tb.appendChild(h("thead")).appendChild(th);
      const bd = h("tbody"); tb.appendChild(bd);
      w.table.rows.forEach(r => { const tr = h("tr"); cols.forEach(k => tr.appendChild(h("td", /^(money|int|num|pct|days)$/.test(k.type) ? "n" : "", C.fmt(r[k.key], k.type)))); bd.appendChild(tr); });
      const sc = h("div", "rp-scroll small"); sc.appendChild(tb); c.appendChild(sc);
      if (w.table.row_count > w.table.rows.length) c.appendChild(h("div", "rp-hint", "Top " + w.table.rows.length + " of " + w.table.row_count + ". Click the title for all."));
    }
    return c;
  }

  /* ---------- pin from a report ---------- */
  async function pinDialog(rep, res, query) {
    let dlg = document.querySelector("#pinDlg"); if (dlg) dlg.remove();
    dlg = h("dialog", "rp-drill rp-job"); dlg.id = "pinDlg";
    const hd = h("div", "dlg-h"); hd.appendChild(h("h3", "", "Pin to a dashboard"));
    const x = h("button", "icon-btn"); x.type = "button"; x.setAttribute("aria-label", "Close"); x.appendChild(X.icon("i-x")); x.addEventListener("click", () => dlg.close()); hd.appendChild(x);
    const bd = h("form", "dlg-b rp-form rp-jobform"); const msg = h("div", "warnbox hidden");
    const opts = [];
    (res.kpis || []).forEach(k => opts.push({ t: "kpi", key: k.label, label: "Figure: " + k.label + " (" + C.kpiText(k) + ")" }));
    (res.charts || []).forEach((c, i) => opts.push({ t: "chart", key: c.title, index: i, label: "Chart: " + c.title }));
    (res.tables || []).forEach((tb, i) => opts.push({ t: "table", key: tb.title, index: i, label: "Table: " + tb.title }));
    const what = h("select"); opts.forEach((o, i) => what.appendChild(Object.assign(h("option", "", o.label), { value: i })));
    const title = h("input"); title.type = "text"; title.maxLength = 70;
    const setTitle = () => { const o = opts[what.value]; title.value = o ? (o.t === "kpi" ? o.key : o.key) : ""; }; what.addEventListener("change", setTitle); setTitle();
    let dashes = [];
    try { dashes = (await X.api("/api/dashboards")).dashboards.filter(d => d.mine); } catch (e) { /* offer a new one only */ }
    const dsel = h("select"); dashes.forEach(d => dsel.appendChild(Object.assign(h("option", "", d.name), { value: d.id }))); dsel.appendChild(Object.assign(h("option", "", "＋ A new dashboard…"), { value: "__new" }));
    const nname = h("input"); nname.type = "text"; nname.placeholder = "Name of the new dashboard"; nname.maxLength = 60;
    const nw = C.field("New dashboard name", nname); const sync = () => nw.classList.toggle("hidden", dsel.value !== "__new"); dsel.addEventListener("change", sync); sync();
    bd.append(C.field("Pin", what), C.field("Tile title", title), C.field("To dashboard", dsel), nw);
    if (!opts.length) bd.appendChild(warn("This report has nothing to pin yet."));
    const ft = h("div", "rp-drill-f"); const save = h("button", "btn primary", "Pin"); save.type = "submit"; ft.appendChild(save);
    bd.addEventListener("submit", async e => {
      e.preventDefault(); const o = opts[what.value]; if (!o) return; save.disabled = true; msg.classList.add("hidden");
      const params = {}; new URLSearchParams(query).forEach((v, k) => { if (k !== "refresh") params[k] = v; });
      const widget = { title: title.value.trim() || o.key, report: rep.id, type: o.t, params, ...(o.t === "kpi" ? { kpi: o.key } : { index: o.index, match: o.key.slice(0, 60) }) };
      try {
        if (dsel.value === "__new") { if (!nname.value.trim()) throw new Error("Give the new dashboard a name."); const nd = await X.api("/api/dashboards", { method: "POST", body: { name: nname.value.trim(), widgets: [widget] } }); D.sel = nd.id; }
        else { await X.api("/api/dashboards/" + dsel.value + "/pin", { method: "POST", body: { widget } }); D.sel = dsel.value; }
        dlg.close(); X.toast("Pinned. Open the Dashboards tab to see it.", 4000);
      } catch (err) { msg.textContent = err.message; msg.classList.remove("hidden"); save.disabled = false; }
    });
    bd.appendChild(msg); dlg.append(hd, bd, ft); document.body.appendChild(dlg); dlg.addEventListener("close", () => dlg.remove());
    ft.querySelector("button").addEventListener("click", () => bd.requestSubmit());
    dlg.showModal();
  }

  /* ====================== what MIKE noticed ====================== */
  const INS = { days: 30, kind: "", sev: "", q: "", dismissed: false };
  const SEV = { critical: "Critical", warning: "Look at", info: "For information" };
  const fmt = v => (v == null ? "" : Number(v).toLocaleString(undefined, { maximumFractionDigits: 0 }));
  async function insightsView() {
    const b = C.body(); b.innerHTML = ""; C.R.view = "insights";
    b.appendChild(pageHead("Reports", "insights"));
    const box = h("div"); b.appendChild(box); box.appendChild(h("div", "empty", "Loading…"));
    try {
      const qs = new URLSearchParams({ days: INS.days }); if (INS.kind) qs.set("kind", INS.kind); if (INS.sev) qs.set("severity", INS.sev); if (INS.dismissed) qs.set("include_dismissed", "true");
      const d = await X.api("/api/insights?" + qs);
      box.innerHTML = "";
      clearTimeout(INS.poll);
      if (d.scanning) { INS.poll = setTimeout(() => { if (C.R.view === "insights") insightsView(); }, 6000); box.appendChild(h("div", "muted", "Checking your SAP data right now — this list updates in a moment…")); }
      const sm = d.summary;

      // headline + tiles
      const top = h("section", "ins-top"); top.appendChild(h("p", "ins-head", sm.headline));
      const tiles = h("div", "ins-tiles");
      [["critical", "Critical", sm.by_severity.critical], ["warning", "To look at", sm.by_severity.warning], ["info", "For information", sm.by_severity.info]].forEach(([k, label, n]) => {
        const t = h("button", "ins-tile " + k + (INS.sev === k ? " on" : ""), ""); t.type = "button";
        t.append(h("b", "", String(n)), h("span", "", label)); t.addEventListener("click", () => { INS.sev = INS.sev === k ? "" : k; insightsView(); }); tiles.appendChild(t);
      });
      const amt = h("div", "ins-tile amt"); amt.append(h("b", "", fmt(sm.impact)), h("span", "", "involved in total")); tiles.appendChild(amt);
      top.appendChild(tiles); box.appendChild(top);

      // area chips
      const chips = h("div", "ins-chips");
      const chip = (label, val, n) => { const c = h("button", "ins-chip" + (INS.kind === val ? " on" : ""), label + (n != null ? " " + n : "")); c.type = "button"; c.addEventListener("click", () => { INS.kind = val; insightsView(); }); return c; };
      chips.appendChild(chip("All areas", "", null));
      sm.by_kind.forEach(k => chips.appendChild(chip(k.kind, k.kind, k.n)));
      box.appendChild(chips);

      // toolbar
      const bar = h("div", "rp-bar");
      const dsel = h("select", "rp-dsel"); dsel.setAttribute("aria-label", "Period");
      [[7, "Last 7 days"], [30, "Last 30 days"], [90, "Last 90 days"]].forEach(([v, l]) => dsel.appendChild(Object.assign(h("option", "", l), { value: v })));
      dsel.value = INS.days; dsel.addEventListener("change", () => { INS.days = +dsel.value; insightsView(); });
      const q = h("input", "ins-q"); q.type = "search"; q.placeholder = "Search findings…"; q.value = INS.q; q.setAttribute("aria-label", "Search findings");
      q.addEventListener("input", () => { INS.q = q.value; drawCards(); });
      const dis = h("label", "ins-check"); const cb = h("input"); cb.type = "checkbox"; cb.checked = INS.dismissed; cb.addEventListener("change", () => { INS.dismissed = cb.checked; insightsView(); }); dis.append(cb, document.createTextNode(" Show dismissed"));
      bar.append(dsel, q, dis, h("span", "grow"));
      bar.appendChild(btn("Download CSV", async () => {
        try { const res = await fetch("/api/insights/report.csv?days=" + INS.days, { headers: { Authorization: "Bearer " + X.token() } }); if (!res.ok) throw new Error("Could not download the report."); const a = document.createElement("a"); a.href = URL.createObjectURL(await res.blob()); a.download = "what-mike-noticed.csv"; a.click(); }
        catch (e) { X.toast(e.message, 5000); }
      }));
      bar.appendChild(btn("Print", () => window.print()));
      bar.appendChild(btn("Scan now", async ev => { ev.target.disabled = true; ev.target.textContent = "Scanning…"; try { const r = await X.api("/api/insights/scan", { method: "POST" }); X.toast(r.new + " new finding(s) from " + r.checked + " of " + r.total_checks + " checks" + (r.errors.length ? "; " + r.errors.length + " could not run" : ""), 6000); } catch (e) { X.toast(e.message, 5000); } insightsView(); }, "primary"));
      if (d.unseen) bar.appendChild(btn("Mark all as seen", async () => { await X.api("/api/insights/seen", { method: "POST" }); C.R.unseenIns = 0; insightsView(); }));
      box.appendChild(bar);
      const lr = d.last_result;
      const foot = h("p", "muted ins-foot", (d.last_scan ? "Last scan " + d.last_scan.replace("T", " ").slice(0, 16) : "No scan yet") + " · " + d.total_checks + " checks across sales, finance, banking, purchasing, stock, controls, production and customers."
        + (lr && lr.errors && lr.errors.length ? " " + lr.errors.length + " check(s) could not run: " + lr.errors.map(e => (report(e.report) ? report(e.report).title : e.report) + " (" + e.reason + ")").join("; ") : ""));
      box.appendChild(foot);

      const list = h("div"); box.appendChild(list);
      function drawCards() {
        list.innerHTML = "";
        const needle = INS.q.trim().toLowerCase();
        const rows = d.insights.filter(i => !needle || (i.title + " " + (i.detail || "") + " " + (i.action || "") + " " + i.kind).toLowerCase().includes(needle));
        if (!rows.length) { list.appendChild(h("div", "empty", d.insights.length ? "No findings match your search." : "Nothing noteworthy for this selection, or the first scan has not run yet. Press Scan now to run it.")); return; }
        rows.forEach(i => {
          const c = h("div", "rp-ins " + i.severity + (i.seen ? "" : " new") + (i.dismissed ? " dismissed" : ""));
          c.appendChild(h("span", "rp-dot", "")); const tx = h("div", "rp-ins-t");
          const top = h("div", "ins-row"); top.appendChild(h("b", "", i.title));
          top.appendChild(h("span", "ins-sev " + i.severity, SEV[i.severity] || i.severity));
          if (i.impact) top.appendChild(h("span", "ins-amt", fmt(i.impact)));
          tx.appendChild(top);
          tx.appendChild(h("p", "", i.detail || ""));
          if (i.action) { const a = h("p", "ins-act"); a.append(h("b", "", "What to do: "), document.createTextNode(i.action)); tx.appendChild(a); }
          tx.appendChild(h("span", "muted", i.kind + " · " + i.ts.slice(0, 10) + (i.report_id && report(i.report_id) ? " · " + report(i.report_id).title : "")));
          c.appendChild(tx);
          const acts = h("div", "ins-acts");
          if (i.report_id && report(i.report_id)) acts.appendChild(btn("Open report", () => { C.R.cur = null; C.openWith(i.report_id, i.params || {}); }));
          acts.appendChild(btn("Ask MIKE", () => X.askMike("Tell me more about this finding and what I should do: " + i.title + ". " + (i.detail || ""))));
          acts.appendChild(btn(i.dismissed ? "Restore" : "Dismiss", async ev => { ev.target.disabled = true; try { await X.api("/api/insights/" + i.id + "/dismiss" + (i.dismissed ? "?undo=true" : ""), { method: "POST" }); } catch (e) { X.toast(e.message, 4000); } insightsView(); }));
          c.appendChild(acts); list.appendChild(c);
        });
      }
      drawCards();
    } catch (e) { box.innerHTML = ""; box.appendChild(warn(e.message)); }
  }

  /* ====================== budgets ====================== */
  const B = { year: THIS_YEAR };
  async function budgetsView() {
    const b = C.body(); b.innerHTML = ""; C.R.view = "budgets";
    b.appendChild(pageHead("Reports", "budgets"));
    b.appendChild(h("p", "muted rp-lead", "Targets you enter here (not in SAP) switch on the vs-budget report, attainment alerts, the morning briefing's budget line, bonus-over-budget commission and project cost budgets."));
    const box = h("div"); b.appendChild(box); box.appendChild(h("div", "empty", "Loading…"));
    try {
      const d = await X.api("/api/budgets"); box.innerHTML = "";
      const can = d.can_edit, all = d.budgets;
      if (!can) box.appendChild(h("div", "warnbox", "You can view budgets. Ask an administrator or accountant to change them."));
      const yr = h("select", "rp-dsel"); [THIS_YEAR - 1, THIS_YEAR, THIS_YEAR + 1].forEach(y => yr.appendChild(Object.assign(h("option", "", String(y)), { value: y }))); yr.value = B.year;
      yr.addEventListener("change", () => { B.year = +yr.value; budgetsView(); });
      const yb = h("div", "rp-bar"); yb.append(h("b", "", "Year"), yr); box.appendChild(yb);
      const months = (kind, dim, key) => MONTHS.map((_, m) => { const r = all.find(x => x.kind === kind && x.dimension === dim && x.key === key && x.year === B.year && x.month === m + 1); return r ? r.amount : ""; });
      const numInput = v => { const i = h("input"); i.type = "number"; i.min = 0; i.step = "any"; i.value = v; i.disabled = !can; return i; };

      // company
      const sec1 = h("section", "rp-table"); sec1.appendChild(h("h3", "", "Company sales budget, " + B.year));
      const grid = h("div", "rp-mgrid"); const cin = months("sales", "company", "all").map((v, m) => { const i = numInput(v); i.setAttribute("aria-label", MONTHS[m]); grid.appendChild(C.field(MONTHS[m], i)); return i; }); sec1.appendChild(grid);
      const tot = h("input"); tot.type = "number"; tot.placeholder = "Annual total"; tot.disabled = !can;
      const sp = btn("Spread evenly", () => { const v = +tot.value; if (v > 0) cin.forEach(i => { i.value = Math.round(v / 12 * 100) / 100; }); });
      const sv = btn("Save", async () => { try { await X.api("/api/budgets", { method: "PUT", body: { rows: cin.map((i, m) => ({ kind: "sales", dimension: "company", key: "all", year: B.year, month: m + 1, amount: +i.value || 0 })).filter((r, m) => cin[m].value !== "") } }); X.toast("Company budget saved.", 3000); budgetsView(); } catch (e) { X.toast(e.message, 6000); } }, "primary");
      if (can) { const r = h("div", "rp-bar"); r.append(tot, sp, sv); sec1.appendChild(r); } box.appendChild(sec1);

      // salespeople
      const sec2 = h("section", "rp-table"); sec2.appendChild(h("h3", "", "Salesperson budgets, " + B.year));
      sec2.appendChild(h("p", "muted rp-tnote", "Use the SAP salesperson code (the Code column in Margin by salesperson)."));
      const keys = [...new Set(all.filter(x => x.kind === "sales" && x.dimension === "salesperson" && x.year === B.year).map(x => x.key))];
      const t2 = h("table", "rp-btab"), hr = h("tr"); ["Code", ...MONTHS, ""].forEach(c => hr.appendChild(h("th", "", c))); t2.appendChild(h("thead")).appendChild(hr); const tb2 = h("tbody"); t2.appendChild(tb2);
      const rows2 = [];
      const addRow = key => { const tr = h("tr"), ci = h("input"); ci.type = "text"; ci.value = key; ci.maxLength = 20; ci.disabled = !can || !!key; ci.setAttribute("aria-label", "Salesperson code"); tr.appendChild(h("td")).appendChild(ci);
        const ins = months("sales", "salesperson", key).map(v => { const i = numInput(v); tr.appendChild(h("td")).appendChild(i); return i; });
        const del = h("td"); if (can) del.appendChild(btn("Remove", async () => { if (key) { try { await X.api("/api/budgets?kind=sales&dimension=salesperson&key=" + encodeURIComponent(key) + "&year=" + B.year, { method: "DELETE" }); } catch (e) { X.toast(e.message, 5000); return; } } tr.remove(); rows2.splice(rows2.findIndex(r => r.tr === tr), 1); }));
        tr.appendChild(del); tb2.appendChild(tr); rows2.push({ tr, ci, ins }); };
      keys.forEach(addRow);
      const sc2 = h("div", "rp-scroll small"); sc2.appendChild(t2); sec2.appendChild(sc2);
      if (can) { const r = h("div", "rp-bar"); r.append(btn("Add salesperson", () => addRow("")), btn("Save", async () => {
        const rows = []; rows2.forEach(({ ci, ins }) => { const k = ci.value.trim(); if (!k) return; ins.forEach((i, m) => { if (i.value !== "") rows.push({ kind: "sales", dimension: "salesperson", key: k, year: B.year, month: m + 1, amount: +i.value || 0 }); }); });
        if (!rows.length) { X.toast("Nothing to save.", 3000); return; }
        try { await X.api("/api/budgets", { method: "PUT", body: { rows } }); X.toast("Salesperson budgets saved.", 3000); budgetsView(); } catch (e) { X.toast(e.message, 6000); } }, "primary")); sec2.appendChild(r); }
      box.appendChild(sec2);

      // projects
      const sec3 = h("section", "rp-table"); sec3.appendChild(h("h3", "", "Project cost budgets (whole project)"));
      const pk = all.filter(x => x.kind === "project"); const t3 = h("table", "rp-btab"), hr3 = h("tr"); ["Project code", "Cost budget", ""].forEach(c => hr3.appendChild(h("th", "", c))); t3.appendChild(h("thead")).appendChild(hr3);
      const tb3 = h("tbody"); t3.appendChild(tb3); const rows3 = [];
      const addP = (key, val) => { const tr = h("tr"), ci = h("input"); ci.type = "text"; ci.value = key; ci.disabled = !can || !!key; ci.maxLength = 20; const ai = numInput(val); tr.appendChild(h("td")).appendChild(ci); tr.appendChild(h("td")).appendChild(ai);
        const del = h("td"); if (can) del.appendChild(btn("Remove", async () => { if (key) { try { await X.api("/api/budgets?kind=project&dimension=project&key=" + encodeURIComponent(key) + "&year=0", { method: "DELETE" }); } catch (e) { X.toast(e.message, 5000); return; } } tr.remove(); rows3.splice(rows3.findIndex(r => r.tr === tr), 1); }));
        tr.appendChild(del); tb3.appendChild(tr); rows3.push({ tr, ci, ai }); };
      pk.forEach(p => addP(p.key, p.amount)); sec3.appendChild(t3);
      if (can) { const r = h("div", "rp-bar"); r.append(btn("Add project", () => addP("", "")), btn("Save", async () => {
        const rows = rows3.filter(x => x.ci.value.trim() && x.ai.value !== "").map(x => ({ kind: "project", dimension: "project", key: x.ci.value.trim(), year: 0, month: 0, amount: +x.ai.value || 0 }));
        if (!rows.length) { X.toast("Nothing to save.", 3000); return; }
        try { await X.api("/api/budgets", { method: "PUT", body: { rows } }); X.toast("Project budgets saved.", 3000); budgetsView(); } catch (e) { X.toast(e.message, 6000); } }, "primary")); sec3.appendChild(r); }
      box.appendChild(sec3);
    } catch (e) { box.innerHTML = ""; box.appendChild(warn(e.message)); }
  }

  /* ====================== schedules tab extras: briefing + data feeds ====================== */
  async function jobsExtra(box) {
    const quick = h("section", "rp-table");
    quick.appendChild(h("h3", "", "Morning briefing"));
    quick.appendChild(h("p", "muted rp-tnote", "One e-mail every morning with cash, yesterday's and this month's sales, overdue receivables and payables, stock risks and what MIKE noticed."));
    quick.appendChild(btn("Set up the morning briefing", () => C.briefingDialog(), "primary")); box.appendChild(quick);

    let tokens = null;
    try { tokens = (await X.api("/api/feed/tokens")).tokens; } catch (e) { return; }                         // only administrators see this
    const sec = h("section", "rp-table"); sec.appendChild(h("h3", "", "Data feeds for Power BI and Excel"));
    sec.appendChild(h("p", "muted rp-tnote", "A feed gives Power BI, Excel or another tool read-only access to any report as CSV or JSON. Treat a token like a password: it is shown once and can be revoked here."));
    const out = h("div"); sec.appendChild(out);
    const paint = () => {
      out.innerHTML = "";
      if (tokens.length) { const t = h("table", "rp-jobs"), hr = h("tr"); ["Name", "Created", "Last used", ""].forEach(c => hr.appendChild(h("th", "", c))); t.appendChild(h("thead")).appendChild(hr); const tb = h("tbody"); t.appendChild(tb);
        tokens.forEach(k => { const tr = h("tr"); tr.append(h("td", "", k.name), h("td", "", k.created_at.slice(0, 10)), h("td", "", k.last_used ? k.last_used.slice(0, 16).replace("T", " ") : "never"));
          const td = h("td"); td.appendChild(btn("Revoke", async () => { if (!confirm("Revoke '" + k.name + "'? Tools using it will stop working.")) return; await X.api("/api/feed/tokens/" + k.id, { method: "DELETE" }); tokens = tokens.filter(z => z.id !== k.id); paint(); })); tr.appendChild(td); tb.appendChild(tr); });
        out.appendChild(t); } else out.appendChild(h("p", "muted", "No feeds yet."));
      const r = h("div", "rp-bar"), nm = h("input"); nm.type = "text"; nm.placeholder = "Name, e.g. Power BI finance"; nm.maxLength = 60; nm.className = "rp-filter";
      r.append(nm, btn("Create feed token", async () => {
        if (nm.value.trim().length < 2) { X.toast("Give the feed a name.", 3000); return; }
        try { const k = await X.api("/api/feed/tokens", { method: "POST", body: { name: nm.value.trim() } }); tokens.unshift({ id: k.id, name: k.name, created_at: new Date().toISOString(), last_used: null });
          paint(); const url = location.origin + "/api/feed/sales.by_customer?period=this_year&token=" + k.token;
          const sh = h("div", "warnbox"); sh.appendChild(h("b", "", "Copy this now, it will not be shown again.")); const code = h("code", "rp-token", k.token); sh.appendChild(code);
          sh.appendChild(h("p", "", "Example (Power BI: Get data, Web, paste this address): " + url)); sh.appendChild(btn("Copy token", async () => { try { await navigator.clipboard.writeText(k.token); X.toast("Copied.", 2000); } catch (e) { X.toast("Select and copy it by hand.", 3000); } })); out.prepend(sh);
        } catch (e) { X.toast(e.message, 6000); } }, "primary"));
      out.appendChild(r);
    };
    paint(); box.appendChild(sec);
  }

  window.MikeDash = {
    init(ctx) {
      C = ctx; X = ctx.X();
      C.registerView({ id: "dash", label: "Dashboards", fn: dashView });
      C.registerView({ id: "insights", label: "What MIKE noticed", fn: insightsView });
      C.registerView({ id: "budgets", label: "Budgets", fn: budgetsView });
      C.onPin(pinDialog); C.onJobsExtra(jobsExtra);
    },
  };
})();
