/* Dependency-free SVG charts: bar, hbar, line, area, pie, doughnut.
   MikeCharts.render(spec) -> HTMLElement.  spec = {type,title,labels,series:[{name,values}],unit,x_label,y_label} */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const FONT = "system-ui,-apple-system,Segoe UI,Roboto,sans-serif";

  function svg(tag, attrs, kids) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
    (kids || []).forEach(c => e.appendChild(typeof c === "string" ? document.createTextNode(c) : c));
    return e;
  }
  function html(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const palette = () => [1, 2, 3, 4, 5, 6, 7, 8].map(i => css("--c" + i) || "#4f46e5");

  function compact(n) {
    const a = Math.abs(n);
    if (a >= 1e9) return +(n / 1e9).toFixed(1) + "B";
    if (a >= 1e6) return +(n / 1e6).toFixed(1) + "M";
    if (a >= 1e4) return +(n / 1e3).toFixed(1) + "K";
    return Number.isInteger(n) ? String(n) : String(+n.toFixed(2));
  }
  function full(n, unit) {
    const s = Number(n).toLocaleString(undefined, { maximumFractionDigits: 2 });
    return unit ? s + " " + unit : s;
  }
  function short(s, n) { s = String(s); return s.length > n ? s.slice(0, n - 1) + "…" : s; }

  function niceScale(min, max, ticks) {
    if (min > 0) min = 0;
    if (max < 0) max = 0;
    if (min === max) max = min + 1;
    const raw = (max - min) / ticks, mag = Math.pow(10, Math.floor(Math.log10(raw))), r = raw / mag;
    const step = (r <= 1 ? 1 : r <= 2 ? 2 : r <= 2.5 ? 2.5 : r <= 5 ? 5 : 10) * mag;
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step, out = [];
    for (let v = lo; v <= hi + step / 2; v += step) out.push(+v.toFixed(10));
    return { lo, hi, ticks: out };
  }

  /* ---------- cartesian: bar / line / area ---------- */
  function cartesian(spec, c, colors, horizontal) {
    const W = 640, n = spec.labels.length, S = spec.series;
    const all = S.flatMap(s => s.values);
    const sc = niceScale(Math.min(...all), Math.max(...all), 5);
    const rotate = !horizontal && (n > 7 || spec.labels.some(l => String(l).length > 10));
    const lab = horizontal ? Math.min(150, Math.max(60, ...spec.labels.map(l => Math.min(22, String(l).length) * 6.4))) : 0;
    const m = horizontal
      ? { l: lab + 14, r: 56, t: 12, b: 28 }
      : { l: 58, r: 14, t: 14, b: rotate ? 66 : 34 };
    const H = horizontal ? Math.max(180, m.t + m.b + n * (S.length > 1 ? 14 * S.length + 12 : 30)) : 300;
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": spec.title, "font-family": FONT, "font-size": "11" });
    const val = v => horizontal ? m.l + (v - sc.lo) / (sc.hi - sc.lo) * pw : m.t + ph - (v - sc.lo) / (sc.hi - sc.lo) * ph;

    // grid + value-axis labels
    sc.ticks.forEach(t => {
      const p = val(t);
      root.appendChild(horizontal
        ? svg("line", { x1: p, x2: p, y1: m.t, y2: m.t + ph, stroke: c.grid, "stroke-width": 1 })
        : svg("line", { x1: m.l, x2: m.l + pw, y1: p, y2: p, stroke: c.grid, "stroke-width": 1 }));
      root.appendChild(horizontal
        ? svg("text", { x: p, y: m.t + ph + 16, "text-anchor": "middle", fill: c.muted }, [compact(t)])
        : svg("text", { x: m.l - 8, y: p + 4, "text-anchor": "end", fill: c.muted }, [compact(t)]));
    });
    const zero = val(0);
    root.appendChild(horizontal
      ? svg("line", { x1: zero, x2: zero, y1: m.t, y2: m.t + ph, stroke: c.muted, "stroke-width": 1 })
      : svg("line", { x1: m.l, x2: m.l + pw, y1: zero, y2: zero, stroke: c.muted, "stroke-width": 1 }));

    const band = (horizontal ? ph : pw) / n;
    const pos = i => (horizontal ? m.t : m.l) + band * i + band / 2;
    const tip = (si, i) => `${spec.labels[i]} · ${S[si].name}: ${full(S[si].values[i], spec.unit)}`;

    // category labels
    spec.labels.forEach((l, i) => {
      if (horizontal) {
        root.appendChild(svg("text", { x: m.l - 8, y: pos(i) + 4, "text-anchor": "end", fill: c.text }, [short(l, 22)]));
      } else if (rotate) {
        const x = pos(i), y = m.t + ph + 14;
        root.appendChild(svg("text", { x, y, "text-anchor": "end", fill: c.text, transform: `rotate(-35 ${x} ${y})` }, [short(l, 16)]));
      } else {
        root.appendChild(svg("text", { x: pos(i), y: m.t + ph + 18, "text-anchor": "middle", fill: c.text }, [short(l, 12)]));
      }
    });

    if (spec.type === "bar" || spec.type === "hbar") {
      const gw = band * 0.72, bw = gw / S.length;
      S.forEach((s, si) => s.values.forEach((v, i) => {
        const off = -gw / 2 + si * bw, a = val(0), b = val(v);
        const rect = horizontal
          ? svg("rect", { x: Math.min(a, b), y: pos(i) + off, width: Math.max(1, Math.abs(b - a)), height: bw - 2, fill: colors[si % 8], rx: 3 })
          : svg("rect", { x: pos(i) + off, y: Math.min(a, b), width: bw - 2, height: Math.max(1, Math.abs(b - a)), fill: colors[si % 8], rx: 3 });
        rect.appendChild(svg("title", {}, [tip(si, i)]));
        root.appendChild(rect);
        if (S.length === 1 && n <= 12) {
          root.appendChild(horizontal
            ? svg("text", { x: Math.max(a, b) + 5, y: pos(i) + off + bw / 2 + 3, fill: c.text, "font-weight": 600 }, [compact(v)])
            : svg("text", { x: pos(i) + off + bw / 2 - 1, y: (v >= 0 ? Math.min(a, b) - 5 : Math.max(a, b) + 12), "text-anchor": "middle", fill: c.text, "font-weight": 600 }, [compact(v)]));
        }
      }));
    } else {
      S.forEach((s, si) => {
        const pts = s.values.map((v, i) => [pos(i), val(v)]);
        const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
        if (spec.type === "area") {
          root.appendChild(svg("path", { d: `${d} L${pts[pts.length - 1][0]} ${zero} L${pts[0][0]} ${zero} Z`, fill: colors[si % 8], opacity: 0.16 }));
        }
        root.appendChild(svg("path", { d, fill: "none", stroke: colors[si % 8], "stroke-width": 2.4, "stroke-linejoin": "round", "stroke-linecap": "round" }));
        pts.forEach((p, i) => {
          const dot = svg("circle", { cx: p[0], cy: p[1], r: n > 24 ? 2 : 3.6, fill: c.surface, stroke: colors[si % 8], "stroke-width": 2 });
          dot.appendChild(svg("title", {}, [tip(si, i)]));
          root.appendChild(dot);
        });
      });
    }
    if (spec.y_label && !horizontal) root.appendChild(svg("text", { x: 12, y: m.t + ph / 2, fill: c.muted, transform: `rotate(-90 12 ${m.t + ph / 2})`, "text-anchor": "middle" }, [spec.y_label]));
    return root;
  }

  /* ---------- pie / doughnut ---------- */
  function pie(spec, c, colors) {
    const W = 640, H = 270, cx = 190, cy = 135, R = 108, r = spec.type === "doughnut" ? 62 : 0;
    const vals = spec.series[0].values, total = vals.reduce((a, b) => a + b, 0) || 1;
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": spec.title, "font-family": FONT, "font-size": "12" });
    let a0 = -Math.PI / 2;
    const pt = (rad, a) => [cx + rad * Math.cos(a), cy + rad * Math.sin(a)];
    vals.forEach((v, i) => {
      if (v <= 0) return;
      const frac = v / total, a1 = a0 + frac * Math.PI * 2, col = colors[i % 8];
      let node;
      if (frac > 0.9999) {
        node = svg("circle", { cx, cy, r: R, fill: col });
        if (r) root.appendChild(node), node = svg("circle", { cx, cy, r, fill: c.surface });
      } else {
        const [x0, y0] = pt(R, a0), [x1, y1] = pt(R, a1), large = a1 - a0 > Math.PI ? 1 : 0;
        let d = `M${x0} ${y0} A${R} ${R} 0 ${large} 1 ${x1} ${y1}`;
        if (r) { const [x2, y2] = pt(r, a1), [x3, y3] = pt(r, a0); d += ` L${x2} ${y2} A${r} ${r} 0 ${large} 0 ${x3} ${y3} Z`; }
        else d += ` L${cx} ${cy} Z`;
        node = svg("path", { d, fill: col, stroke: c.surface, "stroke-width": 2 });
      }
      node.appendChild(svg("title", {}, [`${spec.labels[i]}: ${full(v, spec.unit)} (${(frac * 100).toFixed(1)}%)`]));
      root.appendChild(node);
      a0 = a1;
    });
    if (r) {
      root.appendChild(svg("text", { x: cx, y: cy - 2, "text-anchor": "middle", "font-size": 18, "font-weight": 700, fill: c.text }, [compact(total)]));
      root.appendChild(svg("text", { x: cx, y: cy + 16, "text-anchor": "middle", fill: c.muted }, ["total" + (spec.unit ? " " + spec.unit : "")]));
    }
    // legend inside the svg (right side)
    vals.forEach((v, i) => {
      const y = 26 + i * 22;
      root.appendChild(svg("rect", { x: 360, y: y - 10, width: 12, height: 12, rx: 3, fill: colors[i % 8] }));
      root.appendChild(svg("text", { x: 380, y, fill: c.text }, [short(spec.labels[i], 26)]));
      root.appendChild(svg("text", { x: 620, y, "text-anchor": "end", fill: c.muted }, [(v / total * 100).toFixed(1) + "%"]));
    });
    return root;
  }

  /* ---------- wrapper ---------- */
  function dataTable(spec) {
    const wrap = html("div", "tablewrap"), t = html("table"), th = html("tr");
    ["", ...spec.series.map(s => s.name + (spec.unit ? " (" + spec.unit + ")" : ""))].forEach((h, i) => { const c = html("th", i ? "num" : "", h); th.appendChild(c); });
    t.appendChild(th);
    spec.labels.forEach((l, i) => {
      const tr = html("tr"); tr.appendChild(html("td", "", l));
      spec.series.forEach(s => tr.appendChild(html("td", "num", full(s.values[i]))));
      t.appendChild(tr);
    });
    wrap.appendChild(t);
    return wrap;
  }

  function icon(id) {
    const s = svg("svg", { width: 16, height: 16 }); s.appendChild(svg("use", { href: "#" + id })); return s;
  }

  function download(svgEl, name, bg) {
    const clone = svgEl.cloneNode(true);
    const vb = svgEl.viewBox.baseVal, scale = 2;
    clone.setAttribute("xmlns", NS);
    clone.setAttribute("width", vb.width * scale); clone.setAttribute("height", vb.height * scale);
    clone.insertBefore(svg("rect", { x: 0, y: 0, width: vb.width, height: vb.height, fill: bg }), clone.firstChild);
    const url = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(new XMLSerializer().serializeToString(clone));
    const img = new Image();
    img.onload = () => {
      const cv = document.createElement("canvas"); cv.width = vb.width * scale; cv.height = vb.height * scale;
      cv.getContext("2d").drawImage(img, 0, 0);
      cv.toBlob(b => {
        const a = document.createElement("a"); a.href = URL.createObjectURL(b);
        a.download = name.replace(/[^\w\-]+/g, "_").slice(0, 60) + ".png"; a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      });
    };
    img.src = url;
  }

  function render(spec) {
    const colors = palette();
    const c = { text: css("--text"), muted: css("--muted"), grid: css("--border"), surface: css("--surface") };
    const box = html("figure", "chart"); box.style.margin = "12px 0";
    const head = html("div", "chart-head"); head.appendChild(html("b", "", spec.title));
    const bTable = html("button", "icon-btn"); bTable.title = "Show data table"; bTable.setAttribute("aria-label", "Show data table"); bTable.appendChild(icon("i-table"));
    const bPng = html("button", "icon-btn"); bPng.title = "Download as image"; bPng.setAttribute("aria-label", "Download chart as image"); bPng.appendChild(icon("i-down"));
    head.append(bTable, bPng); box.appendChild(head);

    let chart;
    try {
      chart = (spec.type === "pie" || spec.type === "doughnut") ? pie(spec, c, colors) : cartesian(spec, c, colors, spec.type === "hbar");
    } catch (e) {
      box.appendChild(html("div", "empty", "This chart could not be drawn.")); box.appendChild(dataTable(spec)); return box;
    }
    box.appendChild(chart);

    if (spec.series.length > 1) {
      const lg = html("div", "legend");
      spec.series.forEach((s, i) => { const sp = html("span"); const sw = html("i"); sw.style.background = colors[i % 8]; sp.append(sw, s.name); lg.appendChild(sp); });
      box.appendChild(lg);
    }
    const tbl = html("div", "chart-data hidden"); tbl.appendChild(dataTable(spec)); box.appendChild(tbl);
    bTable.addEventListener("click", () => tbl.classList.toggle("hidden"));
    bPng.addEventListener("click", () => download(chart, spec.title, css("--surface") || "#fff"));
    return box;
  }

  window.MikeCharts = { render, compact, full };
})();
