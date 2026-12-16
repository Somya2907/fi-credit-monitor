/* fi-credit-monitor dashboard: a read-only view of reports/. Every number shown is an engine or
   tool output from the API, formatted here; nothing is estimated or generated in the page. */
"use strict";

// ---------------------------------------------------------------- utilities
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);
const MINUS = "−";
const isNum = (v) => typeof v === "number" && isFinite(v);

const cache = new Map();
async function api(path) {
  if (cache.has(path)) return cache.get(path);
  const p = fetch(path).then(async (r) => {
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.error || `${r.status} ${path}`);
    return body;
  });
  cache.set(path, p);
  p.catch(() => cache.delete(path));
  return p;
}

const signed = (v, s) => (v < 0 ? MINUS : v > 0 ? "+" : "") + s;
const fixed = (v, d) => Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const f = {
  num: (v, d = 2) => (isNum(v) ? (v < 0 ? MINUS : "") + fixed(v, d) : "–"),
  sgn: (v, d = 2) => (isNum(v) ? signed(Number(v.toFixed(d)), fixed(v, d)) : "–"),
  mm: (usd, d = 2, sign = false) => (isNum(usd) ? (sign ? signed(usd, "") : usd < 0 ? MINUS : "") + "$" + fixed(usd / 1e6, d) + "mm" : "–"),
  k: (usd, d = 1, sign = true) => (isNum(usd) ? (sign ? signed(usd, "") : usd < 0 ? MINUS : "") + "$" + fixed(usd / 1e3, d) + "k" : "–"),
  usd: (v) => (isNum(v) ? (v < 0 ? MINUS : "") + "$" + fixed(v, 0) : "–"),
  bp: (v, d = 1, sign = true) => (isNum(v) ? (sign ? f.sgn(v, d) : f.num(v, d)) + " bp" : "–"),
  pct: (v, d = 2, sign = false) => (isNum(v) ? (sign ? f.sgn(v, d) : f.num(v, d)) + "%" : "–"),
  x: (v, d = 2) => (isNum(v) ? f.num(v, d) + "×" : "–"),
  short: (d) => (d ? d.slice(5).replace("-", "/") : "–"),
};
const cls = (v) => (isNum(v) ? (v > 0 ? "pos" : v < 0 ? "neg" : "") : "");

// ---------------------------------------------------------------- tooltip
const tip = $("#tip");
document.addEventListener("pointermove", (e) => {
  const t = e.target.closest?.("[data-tip]");
  if (!t) { tip.hidden = true; return; }
  tip.textContent = t.getAttribute("data-tip");
  tip.hidden = false;
  const pad = 14, w = tip.offsetWidth, h = tip.offsetHeight;
  let x = e.clientX + pad, y = e.clientY + pad;
  if (x + w > innerWidth - 8) x = e.clientX - w - pad;
  if (y + h > innerHeight - 8) y = e.clientY - h - pad;
  tip.style.left = x + "px"; tip.style.top = y + "px";
});
document.addEventListener("pointerleave", () => (tip.hidden = true));

// ---------------------------------------------------------------- charts (SVG)
// Bars: thin marks, 4px rounded data end, anchored at zero. Value labels are selective.
function barPathH(x0, x1, y, h) {
  const r = Math.min(4, h / 2, Math.abs(x1 - x0));
  if (Math.abs(x1 - x0) < 0.5) return `M${x0} ${y}h0.5v${h}h-0.5Z`;
  if (x1 >= x0) return `M${x0} ${y}H${x1 - r}Q${x1} ${y} ${x1} ${y + r}V${y + h - r}Q${x1} ${y + h} ${x1 - r} ${y + h}H${x0}Z`;
  return `M${x0} ${y}H${x1 + r}Q${x1} ${y} ${x1} ${y + r}V${y + h - r}Q${x1} ${y + h} ${x1 + r} ${y + h}H${x0}Z`;
}
function barPathV(x, w, y0, y1) {
  const r = Math.min(4, w / 2, Math.abs(y1 - y0));
  if (Math.abs(y1 - y0) < 0.5) return `M${x} ${y0}h${w}v-0.5h${-w}Z`;
  if (y1 <= y0) return `M${x} ${y0}V${y1 + r}Q${x} ${y1} ${x + r} ${y1}H${x + w - r}Q${x + w} ${y1} ${x + w} ${y1 + r}V${y0}Z`;
  return `M${x} ${y0}V${y1 - r}Q${x} ${y1} ${x + r} ${y1}H${x + w - r}Q${x + w} ${y1} ${x + w} ${y1 - r}V${y0}Z`;
}
function niceTicks(lo, hi, n = 4) {
  if (lo === hi) { lo -= 1; hi += 1; }
  const step0 = (hi - lo) / n, mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0);
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(+v.toFixed(10));
  return out;
}

/** Horizontal bars. data: [{label, value, tip?, color?}]. Diverging around zero when signs mix. */
function hbars(data, { fmt = (v) => f.num(v), width = 560, rowH = 24, labelW = 170, color } = {}) {
  if (!data.length) return `<div class="empty">No data</div>`;
  const vals = data.map((d) => d.value);
  let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
  const padR = 72, padL = lo < 0 ? 84 : 0;
  const x = (v) => labelW + padL + ((v - lo) / (hi - lo || 1)) * (width - labelW - padL - padR);
  const h = data.length * rowH + 6;
  const bh = Math.min(14, rowH - 8);
  let s = `<svg viewBox="0 0 ${width} ${h}" width="${width}" height="${h}" role="img">`;
  s += `<line class="zero" x1="${x(0)}" x2="${x(0)}" y1="0" y2="${h - 4}"/>`;
  data.forEach((d, i) => {
    const y = i * rowH + (rowH - bh) / 2;
    const c = d.color || color || (d.value < 0 ? "var(--neg)" : "var(--pos)");
    const t = d.tip || `${d.label}: ${fmt(d.value)}`;
    s += `<g data-tip="${esc(t)}"><rect class="hit" x="0" y="${i * rowH}" width="${width}" height="${rowH}"/>`;
    s += `<text x="${labelW - 10}" y="${y + bh / 2 + 4}" text-anchor="end">${esc(d.label)}</text>`;
    s += `<path class="mark-hover" d="${barPathH(x(0), x(d.value), y, bh)}" fill="${c}"/>`;
    const lx = d.value < 0 ? x(d.value) - 6 : x(d.value) + 6;
    s += `<text class="lbl" x="${lx}" y="${y + bh / 2 + 4}" text-anchor="${d.value < 0 ? "end" : "start"}">${esc(fmt(d.value))}</text></g>`;
  });
  return s + `</svg>`;
}

/** Vertical bars over categories. data: [{label, value, tip?}] */
function vbars(data, { fmt = (v) => f.num(v), width = 560, height = 200, labels = "all", color, yfmt } = {}) {
  if (!data.length) return `<div class="empty">No data</div>`;
  const vals = data.map((d) => d.value);
  const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
  const padT = 18, padB = 24 + (lo < 0 && labels !== "none" ? 16 : 0), padL = 52, padR = 8;
  const ticks = niceTicks(lo, hi);
  const ylo = Math.min(lo, ticks[0]), yhi = Math.max(hi, ticks[ticks.length - 1]);
  const y = (v) => padT + (1 - (v - ylo) / (yhi - ylo || 1)) * (height - padT - padB);
  const bw = (width - padL - padR) / data.length, w = Math.min(28, bw * 0.55);
  let s = `<svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img">`;
  ticks.forEach((t) => {
    s += `<line class="gridline" x1="${padL}" x2="${width - padR}" y1="${y(t)}" y2="${y(t)}"/>`;
    s += `<text x="${padL - 6}" y="${y(t) + 4}" text-anchor="end">${esc((yfmt || fmt)(t))}</text>`;
  });
  s += `<line class="zero" x1="${padL}" x2="${width - padR}" y1="${y(0)}" y2="${y(0)}"/>`;
  const maxAbs = Math.max(...vals.map(Math.abs));
  data.forEach((d, i) => {
    const cx = padL + bw * i + bw / 2;
    const c = d.color || color || (d.value < 0 ? "var(--neg)" : "var(--pos)");
    s += `<g data-tip="${esc(d.tip || `${d.label}: ${fmt(d.value)}`)}"><rect class="hit" x="${padL + bw * i}" y="0" width="${bw}" height="${height}"/>`;
    s += `<path class="mark-hover" d="${barPathV(cx - w / 2, w, y(0), y(d.value))}" fill="${c}"/>`;
    s += `<text x="${cx}" y="${height - 6}" text-anchor="middle">${esc(d.label)}</text>`;
    const show = labels === "all" || (labels === "extremes" && Math.abs(d.value) === maxAbs);
    if (show) {
      const ly = d.value < 0 ? y(d.value) + 13 : y(d.value) - 5;
      s += `<text class="lbl" x="${cx}" y="${ly}" text-anchor="middle">${esc(fmt(d.value))}</text>`;
    }
    s += `</g>`;
  });
  return s + `</svg>`;
}

/** Lines over categories. series: [{name, values, color}]; one shared y-axis (same unit only). */
function lines(cats, series, { fmt = (v) => f.num(v), width = 560, height = 220, yfmt } = {}) {
  const all = series.flatMap((s) => s.values).filter(isNum);
  let lo = Math.min(...all), hi = Math.max(...all);
  const pad = (hi - lo) * 0.08 || 0.1; lo -= pad; hi += pad;
  const ticks = niceTicks(lo, hi);
  lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
  const padT = 10, padB = 24, padL = 52, padR = 10;
  const bw = (width - padL - padR) / cats.length;
  const x = (i) => padL + bw * i + bw / 2;
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (height - padT - padB);
  let s = `<svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img">`;
  ticks.forEach((t) => {
    s += `<line class="gridline" x1="${padL}" x2="${width - padR}" y1="${y(t)}" y2="${y(t)}"/>`;
    s += `<text x="${padL - 6}" y="${y(t) + 4}" text-anchor="end">${esc((yfmt || fmt)(t))}</text>`;
  });
  cats.forEach((c, i) => (s += `<text x="${x(i)}" y="${height - 6}" text-anchor="middle">${esc(c)}</text>`));
  series.forEach((se) => {
    const pts = se.values.map((v, i) => (isNum(v) ? `${x(i)},${y(v)}` : null)).filter(Boolean);
    s += `<polyline points="${pts.join(" ")}" fill="none" stroke="${se.color}" stroke-width="2" stroke-linejoin="round" ${se.dash ? `stroke-dasharray="${se.dash}"` : ""}/>`;
  });
  series.forEach((se) => se.values.forEach((v, i) => {
    if (isNum(v)) s += `<circle cx="${x(i)}" cy="${y(v)}" r="4" fill="${se.color}" stroke="var(--surface-1)" stroke-width="2"/>`;
  }));
  cats.forEach((c, i) => {
    const t = `${c}\n` + series.map((se) => `${se.name}: ${fmt(se.values[i])}`).join("\n");
    s += `<g class="band" data-tip="${esc(t)}"><rect class="hit" x="${padL + bw * i}" y="0" width="${bw}" height="${height - padB}"/>`;
    s += `<line class="hl" x1="${x(i)}" x2="${x(i)}" y1="${padT}" y2="${height - padB}"/></g>`;
  });
  return s + `</svg>`;
}

/** Waterfall from zero: steps float on the running total, the total bar starts at zero. */
function waterfall(steps, { fmt = (v) => f.num(v), dfmt, width = 560, height = 230 } = {}) {
  let run = 0;
  const bars = steps.map((st) => {
    if (st.total) return { ...st, a: 0, b: st.value };
    const a = run; run += st.value; return { ...st, a, b: run };
  });
  const ext = bars.flatMap((b) => [b.a, b.b]);
  const lo = Math.min(0, ...ext), hi = Math.max(0, ...ext);
  const ticks = niceTicks(lo, hi);
  const ylo = Math.min(lo, ticks[0]), yhi = Math.max(hi, ticks[ticks.length - 1]);
  const padT = 20, padB = 26, padL = 56, padR = 8;
  const y = (v) => padT + (1 - (v - ylo) / (yhi - ylo || 1)) * (height - padT - padB);
  const bw = (width - padL - padR) / bars.length, w = Math.min(40, bw * 0.5);
  let s = `<svg viewBox="0 0 ${width} ${height}" width="${width}" height="${height}" role="img">`;
  ticks.forEach((t) => {
    s += `<line class="gridline" x1="${padL}" x2="${width - padR}" y1="${y(t)}" y2="${y(t)}"/>`;
    s += `<text x="${padL - 6}" y="${y(t) + 4}" text-anchor="end">${esc(fmt(t))}</text>`;
  });
  s += `<line class="zero" x1="${padL}" x2="${width - padR}" y1="${y(0)}" y2="${y(0)}"/>`;
  bars.forEach((b, i) => {
    const cx = padL + bw * i + bw / 2;
    const c = b.total ? "var(--neutral)" : b.value < 0 ? "var(--neg)" : "var(--pos)";
    const top = Math.min(y(b.a), y(b.b)), bot = Math.max(y(b.a), y(b.b));
    s += `<g data-tip="${esc(b.tip || `${b.label}: ${fmt(b.value)}`)}"><rect class="hit" x="${padL + bw * i}" y="0" width="${bw}" height="${height}"/>`;
    if (b.total) s += `<path class="mark-hover" d="${barPathV(cx - w / 2, w, y(0), y(b.b))}" fill="${c}"/>`;
    else s += `<rect class="mark-hover" x="${cx - w / 2}" y="${top}" width="${w}" height="${Math.max(1, bot - top)}" rx="2" fill="${c}"/>`;
    if (i < bars.length - 1 && !bars[i + 1].total) {
      s += `<line x1="${cx + w / 2}" x2="${cx + bw - w / 2}" y1="${y(b.b)}" y2="${y(b.b)}" stroke="var(--text-muted)" stroke-dasharray="2 2"/>`;
    }
    const ly = b.value < 0 && !b.total ? bot + 13 : top - 6;
    s += `<text class="${b.total ? "lbl-strong" : "lbl"}" x="${cx}" y="${ly}" text-anchor="middle">${esc((dfmt || fmt)(b.value))}</text>`;
    s += `<text x="${cx}" y="${height - 6}" text-anchor="middle">${esc(b.label)}</text></g>`;
  });
  return s + `</svg>`;
}

// ---------------------------------------------------------------- tables
const TABLES = new Map();
let tableSeq = 0;
/** cols: [{key, label, num?, fmt?(v,row), sort?(row)}]; opts: {sortable, rowAttrs(row,i), limit} */
function table(cols, rows, opts = {}) {
  const id = "t" + ++tableSeq;
  TABLES.set(id, { cols, rows: rows.slice(), opts, sort: opts.sort || null });
  return `<div class="tbl-wrap" data-tid="${id}">${renderTable(id)}</div>`;
}
function renderTable(id) {
  const { cols, rows, opts, sort } = TABLES.get(id);
  let rs = rows;
  if (sort) {
    const col = cols.find((c) => c.key === sort.key);
    const val = (r) => (col.sort ? col.sort(r) : r[col.key]);
    rs = rows.slice().sort((a, b) => {
      const va = val(a), vb = val(b);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      return (va < vb ? -1 : va > vb ? 1 : 0) * (sort.dir === "asc" ? 1 : -1);
    });
  }
  let h = `<table><thead><tr>`;
  cols.forEach((c) => {
    const s = sort && sort.key === c.key ? (sort.dir === "asc" ? "ascending" : "descending") : null;
    h += `<th class="${c.num ? "num " : ""}${opts.sortable ? "sortable" : ""}" data-col="${c.key}" ${s ? `aria-sort="${s}"` : ""} ${c.title ? `title="${esc(c.title)}"` : ""}>${esc(c.label)}</th>`;
  });
  h += `</tr></thead><tbody>`;
  rs.forEach((r, i) => {
    const attrs = opts.rowAttrs ? opts.rowAttrs(r, i) : "";
    h += `<tr ${attrs}>` + cols.map((c) => `<td class="${c.num ? "num" : ""}">${c.fmt ? c.fmt(r[c.key], r) : esc(r[c.key] ?? "–")}</td>`).join("") + `</tr>`;
    if (opts.after) h += opts.after(r) || "";
  });
  return h + `</tbody></table>`;
}
document.addEventListener("click", (e) => {
  const th = e.target.closest("th.sortable");
  if (!th) return;
  const wrap = th.closest("[data-tid]"), t = TABLES.get(wrap.dataset.tid), key = th.dataset.col;
  const col = t.cols.find((c) => c.key === key);
  t.sort = t.sort && t.sort.key === key ? { key, dir: t.sort.dir === "asc" ? "desc" : "asc" } : { key, dir: col.num ? "desc" : "asc" };
  wrap.innerHTML = renderTable(wrap.dataset.tid);
});

// ---------------------------------------------------------------- responsive chart slots
// Charts are drawn at their container's real width (1:1, so text stays 11px) and redrawn on resize.
const CHARTS = new Map();
let chartSeq = 0;
function slot(fn) {
  const id = "k" + ++chartSeq;
  CHARTS.set(id, fn);
  return `<div class="chart" data-chart="${id}"></div>`;
}
function mountCharts(root = document) {
  $$("[data-chart]", root).forEach((el) => {
    if (el.offsetParent === null) return;              // hidden (table view or other tab)
    const w = Math.max(280, Math.floor(el.clientWidth));
    if (+el.dataset.w === w) return;
    el.dataset.w = w;
    el.innerHTML = CHARTS.get(el.dataset.chart)(w);
  });
}
let resizeTimer;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => mountCharts(), 120); });

// ---------------------------------------------------------------- cards
let cardSeq = 0;
/** A card with an optional Chart/Table toggle so every chart has a table view. */
function card({ title, note = "", chart = "", tableHTML = "", body = "", legend = "", extra = "" }) {
  const id = "c" + ++cardSeq;
  const toggle = chart && tableHTML
    ? `<div class="seg" role="group" aria-label="View"><button aria-pressed="true" data-view="chart" data-card="${id}">Chart</button><button aria-pressed="false" data-view="table" data-card="${id}">Table</button></div>`
    : "";
  return `<div class="card" id="${id}"><div class="card-head"><div class="titles"><h2>${title}</h2>${note ? `<p class="note">${note}</p>` : ""}</div>${extra}${toggle}</div>
    ${legend}${chart ? `<div data-pane="chart">${typeof chart === "function" ? slot(chart) : `<div class="chart">${chart}</div>`}</div>` : ""}${tableHTML ? `<div data-pane="table" ${chart ? "hidden" : ""}>${tableHTML}</div>` : ""}${body}</div>`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-view][data-card]");
  if (!b) return;
  const c = document.getElementById(b.dataset.card);
  $$("[data-view]", c).forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  $$("[data-pane]", c).forEach((p) => (p.hidden = p.dataset.pane !== b.dataset.view));
  mountCharts(c);
});
const kpi = (label, value, sub = "", tipText = "") =>
  `<div class="kpi" ${tipText ? `data-tip="${esc(tipText)}"` : ""}><div class="label">${esc(label)}</div><div class="value">${value}</div>${sub ? `<div class="sub">${sub}</div>` : ""}</div>`;
const legendHTML = (items) => `<div class="legend">${items.map(([name, color, line]) => `<span><i class="${line ? "line" : ""}" style="background:${color}"></i>${esc(name)}</span>`).join("")}</div>`;
const chip = (kind, text, tipText = "") => `<span class="chip ${kind}" ${tipText ? `data-tip="${esc(tipText)}"` : ""}><span class="dot"></span>${esc(text)}</span>`;
const empty = (msg) => `<div class="card"><div class="empty">${esc(msg)}</div></div>`;

function statusChip(card) {
  if (!card) return chip("muted", "no brief");
  const v = `${card.claims_verified}/${card.claims_total} verified`;
  if (card.status === "published") return chip("good", `✓ Brief published · ${v}`, `Run ${card.run_id}: ${f.num(card.latency_s, 0)} s, $${f.num(card.cost_usd, 2)}`);
  return chip("bad", `✕ Brief blocked · ${v}`, card.stop_reason || "Claims failed verification");
}

// ---------------------------------------------------------------- markdown (brief)
const S_OPEN = "", S_MID = "", S_CLOSE = "";
function inline(s) {
  return s
    .replace(/`([^`]+)`/g, (m, c) => `<code>${c}</code>`)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\s][^*]*?)\*(?!\*)/g, "$1<em>$2</em>")
    .replace(/\[(E\d+(?:,\s*E\d+)*)\]/g, (m, ids) => ids.split(/,\s*/).map((e) => `<button class="cite" data-ev="${e}">${e}</button>`).join(""))
    .replace(/<strong>(E\d+)<\/strong>/g, `<button class="cite" data-ev="$1">$1</button>`)
    .replace(new RegExp(`${S_OPEN}(\\d+)${S_MID}`, "g"), `<button class="claim" data-span="$1">`)
    .replace(new RegExp(S_CLOSE, "g"), `</button>`);
}
/** Minimal markdown for the brief: headings, paragraphs, bullets, bold, italics, code, rules. */
function markdown(md, spans = []) {
  let src = md;
  spans.slice().sort((a, b) => b.start - a.start).forEach((sp, k) => {
    const idx = spans.indexOf(sp);
    src = src.slice(0, sp.start) + S_OPEN + idx + S_MID + src.slice(sp.start, sp.end) + S_CLOSE + src.slice(sp.end);
  });
  const out = [];
  let list = null, para = [];
  const flushPara = () => { if (para.length) { out.push(`<p>${inline(esc(para.join(" ")))}</p>`); para = []; } };
  const flushList = () => { if (list) { out.push(`<ul>${list.map((li) => `<li>${inline(esc(li))}</li>`).join("")}</ul>`); list = null; } };
  for (const raw of src.split("\n")) {
    const line = raw.trimEnd();
    if (!line.trim()) { flushPara(); flushList(); continue; }
    let m;
    if ((m = line.match(/^(#{1,3})\s+(.*)$/))) { flushPara(); flushList(); out.push(`<h${m[1].length}>${inline(esc(m[2]))}</h${m[1].length}>`); continue; }
    if (/^---+$/.test(line)) { flushPara(); flushList(); out.push("<hr>"); continue; }
    if ((m = line.match(/^\s*[-*]\s+(.*)$/))) { flushPara(); (list ||= []).push(m[1]); continue; }
    if ((m = line.match(/^\*\*([^*]+)\*\*$/))) { flushPara(); flushList(); out.push(`<strong class="para-head">${esc(m[1])}</strong>`); continue; }
    if (list) { list[list.length - 1] += " " + line.trim(); continue; }
    para.push(line.trim());
  }
  flushPara(); flushList();
  return out.join("\n");
}

// ---------------------------------------------------------------- state & routing
const state = { tab: "overview", date: null, dates: [] };
const TABS = ["overview", "brief", "risk", "changes", "credit", "validation", "evals"];

function readHash() {
  const [tab, date] = location.hash.replace(/^#\/?/, "").split("/");
  if (TABS.includes(tab)) state.tab = tab;
  if (date && state.dates.some((d) => d.date === date)) state.date = date;
}
function writeHash() { history.replaceState(null, "", `#${state.tab}/${state.date || ""}`); }

async function render() {
  $$(".tab").forEach((t) => t.setAttribute("aria-selected", String(t.dataset.tab === state.tab)));
  TABS.forEach((t) => ($("#view-" + t).hidden = t !== state.tab));
  writeHash();
  const el = $("#view-" + state.tab);
  el.innerHTML = `<div class="empty">Loading…</div>`;
  CHARTS.clear(); TABLES.clear();
  try {
    const day = state.date ? await api(`/api/day/${state.date}`) : null;
    $("#status-chip").innerHTML = statusChip(day && day.brief_status);
    await VIEWS[state.tab](el, day);
    mountCharts(el);
  } catch (err) {
    el.innerHTML = empty(`Could not load: ${err.message}`);
  }
}

// ---------------------------------------------------------------- views
const VIEWS = {};

VIEWS.overview = async (el, day) => {
  if (!day || !day.risk) { el.innerHTML = empty("No risk report for this date. Run: python -m fimon.cli all"); return; }
  const r = day.risk, s = r.summary, ch = day.changes;
  const p = ch && ch.portfolio;
  let h = `<div class="kpis">
    ${kpi("Market value", f.mm(s.market_value, 1), `${f.num(s.n_bonds, 0)} bonds · ${f.pct(s.corp_weight_pct, 1)} corporates`)}
    ${kpi("Yield", f.pct(s.yield_pct, 2), "market-value weighted YTM")}
    ${kpi("Modified duration", f.num(s.mod_duration, 2), `convexity ${f.num(s.convexity, 1)}`)}
    ${kpi("DV01", f.usd(s.dv01), `full revaluation ${f.usd(r.dv01_full_revaluation)}`, "Analytic DV01 shifts each bond's own yield; full revaluation shifts the Treasury par curve and re-bootstraps it, holding z-spreads fixed.")}
    ${kpi("CS01", f.usd(s.cs01), `corp avg G-spread ${f.bp(s.corp_avg_g_spread_bp, 1, false)}`)}
    ${kpi("Day P&L", p ? `<span class="${cls(p.total)}">${f.mm(p.total, 2, true)}</span>` : "–", ch ? `${f.short(ch.from)} → ${f.short(ch.to)}, full revaluation` : "needs two snapshots")}
  </div>`;

  // attribution + curve
  let left = "", right = "";
  if (p) {
    const steps = [["Roll", p.roll], ["Curve", p.curve], ["Treasury basis", p.basis], ["Spread", p.spread]];
    const wf = (w) => waterfall([...steps.map(([label, value]) => ({ label, value, tip: `${label}: ${f.mm(value, 3, true)}` })),
      { label: "Total", value: p.total, total: true, tip: `Total: ${f.mm(p.total, 3, true)}\nresidual ${f.usd(p.residual)}` }],
      { fmt: (v) => f.mm(v, 1), dfmt: (v) => f.mm(v, 2, true), width: w, height: 300 });
    const a = ch.by_asset_type || {};
    const rows = [...steps, ["Total", p.total]].map(([k, v]) => ({ k, v, c: a.corporate?.[k === "Treasury basis" ? "basis" : k.toLowerCase()], t: a.treasury?.[k === "Treasury basis" ? "basis" : k.toLowerCase()] }));
    left = card({
      title: "P&amp;L attribution", note: `${esc(ch.from)} → ${esc(ch.to)} · ${f.num(p.n_bonds, 0)} bonds held both days · max |residual| per bond ${f.usd(ch.reconciliation?.max_abs_residual_usd)}`,
      chart: wf,
      tableHTML: table([{ key: "k", label: "Component" }, { key: "v", label: "Portfolio", num: 1, fmt: (v) => f.mm(v, 3, true) },
        { key: "c", label: "Corporates", num: 1, fmt: (v) => f.mm(v, 3, true) }, { key: "t", label: "Treasuries", num: 1, fmt: (v) => f.mm(v, 3, true) }], rows),
    });
    const cc = ch.curve_change;
    const tenors = Object.keys(cc.tenor_change_bp);
    right = card({
      title: "Treasury par curve", note: `CMT par yields, ${esc(ch.from)} vs ${esc(ch.to)} · 2s10s ${f.num(cc["2s10s"].day1_bp, 0)} bp (${f.sgn(cc["2s10s"].change_bp, 0)}) · 5s30s ${f.num(cc["5s30s"].day1_bp, 0)} bp (${f.sgn(cc["5s30s"].change_bp, 0)})`,
      legend: legendHTML([[esc(ch.from), "var(--series-2)", 1], [esc(ch.to), "var(--series-1)", 1]]),
      chart: (w) => lines(tenors, [{ name: ch.from, values: tenors.map((t) => cc.level_day0_pct[t]), color: "var(--series-2)", dash: "4 3" },
        { name: ch.to, values: tenors.map((t) => cc.level_day1_pct[t]), color: "var(--series-1)" }], { fmt: (v) => f.pct(v, 2), height: 190, width: w })
        + `<div class="note" style="margin:10px 0 2px">Change, bp</div>`
        + vbars(tenors.map((t) => ({ label: t, value: cc.tenor_change_bp[t], tip: `${t}: ${f.bp(cc.tenor_change_bp[t], 0)}` })), { fmt: (v) => f.sgn(v, 0), height: 130, width: w }),
      tableHTML: table([{ key: "t", label: "Tenor" }, { key: "a", label: esc(ch.from), num: 1, fmt: (v) => f.pct(v, 2) }, { key: "b", label: esc(ch.to), num: 1, fmt: (v) => f.pct(v, 2) }, { key: "c", label: "Change", num: 1, fmt: (v) => f.bp(v, 0) }],
        tenors.map((t) => ({ t, a: cc.level_day0_pct[t], b: cc.level_day1_pct[t], c: cc.tenor_change_bp[t] }))),
    });
  } else {
    left = empty("No day-over-day changes for this date (needs a previous snapshot).");
  }
  h += `<div class="grid g-2">${left}${right}</div>`;

  // brief summary + watchlist + data check
  let briefCard = "";
  try {
    const b = await api(`/api/brief/${state.date}`);
    const m = b.markdown.match(/\*\*Summary\*\*\n([\s\S]*?)\n\n\*\*/);
    const off = m ? b.markdown.indexOf(m[1]) : -1;
    const spans = off >= 0 ? b.spans.filter((sp) => sp.start >= off && sp.end <= off + m[1].length).map((sp) => ({ ...sp, start: sp.start - off, end: sp.end - off })) : [];
    const c = b.card || {};
    briefCard = card({
      title: "AI brief: summary", note: `${statusChip(c)} &nbsp; ${f.num(c.n_tool_calls, 0)} tool calls · $${f.num(c.cost_usd, 2)} · ${f.num(c.latency_s, 0)} s · ${esc(c.revisions)} revision(s)`,
      body: `<div class="md plain">${m ? markdown(m[1], spans) : `<p class="empty">No summary section.</p>`}</div><p style="margin:8px 0 0"><a href="#brief/${state.date}" data-goto="brief">Open the brief with claim-by-claim verification →</a></p>`,
    });
  } catch { briefCard = card({ title: "AI brief", body: `<div class="empty">No brief for this date. Run: python -m fimon.cli brief --date ${esc(state.date)}</div>` }); }

  const cr = day.credit;
  let wl = "";
  if (cr) {
    const by = Object.fromEntries(cr.issuers.map((i) => [i.issuer, i]));
    wl = card({
      title: "Credit watchlist", note: esc(cr.rules.watchlist),
      body: table([{ key: "issuer", label: "Issuer", fmt: (v, r) => `${esc(r.ticker || "")} <span class="sub">${esc(v)}</span>` },
        { key: "weight_pct", label: "LQD wt", num: 1, fmt: (v) => f.pct(v, 2) },
        { key: "flags", label: "Triggers", fmt: (v) => ruleFlags(v) }], cr.summary.watchlist.map((n) => by[n]).filter(Boolean)),
    });
  }
  h += `<div class="grid g-21" style="margin-top:16px">${briefCard}${wl}</div>`;
  h += dataCheck(day);
  el.innerHTML = h;
};

function dataCheck(day) {
  const ch = day.changes;
  if (!ch) return "";
  const rows = Object.entries(ch.data).map(([d, v]) => ({ d, ...v }));
  const warn = ch.freshness_warnings || [];
  return `<div class="section-title">Data check</div><div class="grid g-2">${card({
    title: "Snapshots", note: warn.length ? warn.map(esc).join("<br>") : "No freshness warnings: curve and holdings dates agree.",
    body: table([{ key: "d", label: "Snapshot" }, { key: "holdings_as_of", label: "Holdings as of" }, { key: "curve_date", label: "Curve date" },
      { key: "n_GOVT", label: "GOVT bonds", num: 1 }, { key: "n_LQD", label: "LQD bonds", num: 1 }, { key: "holdings_source", label: "Source" }], rows),
  })}${card({ title: "Method", body: `<p class="note" style="margin:0">${esc(ch.method)}</p>` })}</div>`;
}

const RULE_CODE = { "debt/EBITDA > 4x": "L", "EBIT/interest < 3x": "C", "debt/EBITDA up > 1x YoY": "ΔL" };
function ruleFlags(flags) {
  if (!flags) return "–";
  const on = new Map((flags.reasons || []).map((r) => [r.rule, r]));
  return Object.entries(RULE_CODE).map(([rule, code]) => {
    const r = on.get(rule);
    return `<span class="flag ${r ? "on" : ""}" data-tip="${esc(rule + (r ? `: ${f.num(r.value, 2)}` + (r.interest_basis ? ` (${r.interest_basis})` : "") : ": not triggered"))}">${code}</span>`;
  }).join("") + (flags.status && flags.status !== "ok" ? ` <span class="sub">${esc(flags.status.split(":")[0])}</span>` : "");
}

// ---------------------------------------------------------------- brief view
function resolvePath(obj, path) {
  // field paths are dotted, but keys can contain dots ("0.949"): match the longest key at each level
  const parts = path.split(".");
  let cur = obj, i = 0;
  const keys = [];
  while (i < parts.length && cur && typeof cur === "object") {
    let found = false;
    for (let j = parts.length; j > i; j--) {
      const k = parts.slice(i, j).join(".");
      if (Object.prototype.hasOwnProperty.call(cur, k)) { cur = cur[k]; keys.push(k); i = j; found = true; break; }
    }
    if (!found) return { found: false };
  }
  return i === parts.length ? { found: true, value: cur, keys } : { found: false };
}
function jsonHTML(obj, highlightKey) {
  const txt = JSON.stringify(obj, null, 2);
  let h = esc(txt);
  if (highlightKey) h = h.replace(new RegExp(`(&quot;${highlightKey.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}&quot;: [^,\\n]+)`), `<span class="hit-key">$1</span>`);
  return h;
}

VIEWS.brief = async (el) => {
  let b;
  try { b = await api(`/api/brief/${state.date}`); } catch { el.innerHTML = empty(`No brief for ${state.date}. Run: python -m fimon.cli brief --date ${state.date}`); return; }
  const c = b.card || {};
  const ledger = Object.fromEntries(b.ledger.map((e) => [e.id, e]));
  const failedIdx = new Set();
  b.claims.forEach((cl, i) => { if (cl.status !== "verified") failedIdx.add(i); });
  const kinds = {};
  b.claims.forEach((cl) => { const k = (kinds[cl.kind] ||= { n: 0, ok: 0 }); k.n++; if (cl.status === "verified") k.ok++; });

  const hist = b.history.map((hh, i) => `<div class="verdict"><span class="mark ${hh.failures.length ? "no" : "ok"}">${hh.failures.length ? "✕" : "✓"}</span><div>
    <div><b>Draft ${i + 1}</b>: ${hh.n_verified}/${hh.n_claims} claims verified${hh.failures.length ? `, ${hh.failures.length} check(s) failed` : ""}</div>
    ${hh.failures.slice(0, 8).map((x) => `<div class="why">“${esc(x.number || "")}” ${esc(x.problem || "")}<br><span class="sub">${esc((x.sentence || "").slice(0, 160))}</span></div>`).join("")}
    ${hh.failures.length > 8 ? `<div class="why">… ${hh.failures.length - 8} more</div>` : ""}</div></div>`).join("");

  const overview = `<h3>Verification</h3>
    <div style="margin-bottom:8px">${statusChip(c)}</div>
    <dl class="kv">
      <dt>Claims</dt><dd>${Object.entries(kinds).map(([k, v]) => `${v.ok}/${v.n} ${esc(k)}`).join(" · ")}</dd>
      <dt>Writer</dt><dd>${esc(c.model)}</dd><dt>Verifier</dt><dd>${esc(c.verifier_model)}</dd>
      <dt>Run</dt><dd>${esc(c.run_id)} · ${esc((c.run_at || "").replace("T", " ").slice(0, 16))} UTC</dd>
      <dt>Cost</dt><dd>$${f.num(c.cost_usd, 4)} of $${f.num(c.cost_cap_usd, 2)} cap</dd>
      <dt>Latency</dt><dd>${f.num(c.latency_s, 1)} s · ${f.num(c.n_tool_calls, 0)} tool calls · ${f.num(c.n_llm_calls, 0)} model calls</dd>
      <dt>Data check</dt><dd>${c.data_warnings && c.data_warnings.length ? c.data_warnings.map(esc).join("<br>") : "clean"}</dd>
    </dl>
    ${b.failures.length ? `<h3>Unresolved failures</h3>` + b.failures.map((x) => `<div class="verdict"><span class="mark no">✕</span><div>${esc(x.problem || x.status)}<div class="why">${esc(x.sentence || "")}</div></div></div>`).join("") : ""}
    <h3>Revision history</h3>${hist || `<div class="empty">No history recorded.</div>`}
    <p class="note" style="margin-top:12px">Click a marked number to see the claim the verifier extracted and the source value. Click an <span class="cite">E#</span> to see the tool call and its output.</p>`;

  el.innerHTML = `<div class="brief-layout">
    <div class="card"><div class="card-head"><div class="titles"><h2>${esc(b.file)}</h2><p class="note">Every number is underlined: green = verified against the cited tool output${failedIdx.size ? ", red = failed" : ""}.</p></div>
      <div class="seg" role="group" aria-label="Underlines"><button aria-pressed="true" data-marks="on">Marks</button><button aria-pressed="false" data-marks="off">Plain</button></div></div>
      <div class="md" id="brief-md">${markdown(b.markdown, b.spans)}</div></div>
    <div class="card panel" id="brief-panel">${overview}</div></div>`;

  $$("#brief-md .claim").forEach((btn) => {
    const sp = b.spans[+btn.dataset.span];
    if (sp.claims.some((i) => failedIdx.has(i))) btn.classList.add("failed");
    btn.setAttribute("aria-label", `Claim: ${btn.textContent}`);
  });
  const panel = $("#brief-panel");
  const back = `<p style="margin:0 0 10px"><a href="#" data-panel-back>← Verification summary</a></p>`;
  const activate = (node) => { $$("#brief-md .active").forEach((n) => n.classList.remove("active")); node?.classList.add("active"); };

  const showEvidence = (id, highlight) => {
    const e = ledger[id];
    if (!e) { panel.innerHTML = back + `<div class="empty">${esc(id)} is not in the ledger.</div>`; return; }
    const args = Object.entries(e.args || {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ");
    panel.innerHTML = back + `<h3>${esc(e.id)} · <code>${esc(e.tool)}(${esc(args)})</code></h3>
      ${e.source ? `<p class="note"><b>Source:</b> ${esc(e.source)}${e.as_of ? ` · <b>as of</b> ${esc(e.as_of)}` : ""}</p>` : ""}
      <p class="note">Tool output recorded in the evidence ledger (run ${esc(e.run_id)}). The brief may cite only these values.</p>
      <pre class="json">${jsonHTML(e.output, highlight)}</pre>`;
  };
  const showClaim = (spanIdx) => {
    const sp = b.spans[spanIdx];
    const parts = sp.claims.map((i) => {
      const cl = b.claims[i], ok = cl.status === "verified";
      let src = "";
      for (const ev of cl.cited_evidence || []) {
        const e = ledger[ev];
        if (e && cl.field) { const r = resolvePath(e.output, cl.field); if (r.found) { src = `${ev} › ${cl.field} = ${typeof r.value === "object" ? JSON.stringify(r.value) : r.value}`; break; } }
      }
      return `<div class="verdict"><span class="mark ${ok ? "ok" : "no"}">${ok ? "✓" : "✕"}</span><div><b>${ok ? "Verified" : esc(cl.status)}</b> · ${esc(cl.kind)}
        <dl class="kv" style="margin-top:6px">
          <dt>Number</dt><dd>${esc(cl.number || "–")}${isNum(cl.value) ? ` → ${esc(cl.value)} ${esc(cl.unit || "")}` : ""}</dd>
          <dt>Field</dt><dd><code>${esc(cl.field || "–")}</code></dd>
          ${cl.entity ? `<dt>Entity</dt><dd>${esc(cl.entity)}</dd>` : ""}
          ${cl.direction ? `<dt>Direction</dt><dd>${esc(cl.direction)}</dd>` : ""}
          ${cl.range_part ? `<dt>Range part</dt><dd>${esc(cl.range_part)}</dd>` : ""}
          <dt>Source</dt><dd>${src ? esc(src) : "–"}</dd>
          <dt>Cites</dt><dd>${(cl.cited_evidence || []).map((e) => `<button class="cite" data-ev="${esc(e)}" data-field="${esc((cl.field || "").split(".").pop())}">${esc(e)}</button>`).join(" ")}</dd>
        </dl><div class="why" style="margin-top:4px">${esc(cl.reason || "")}</div></div></div>`;
    }).join("");
    const sentence = b.claims[sp.claims[0]].text;
    const others = b.claims.filter((cl) => cl.text === sentence && !cl.number);
    panel.innerHTML = back + `<h3>Claim</h3><p class="note">${esc(sentence)}</p>${parts}
      ${others.length ? `<h3>Other checks on this sentence</h3>` + others.map((cl) => `<div class="verdict"><span class="mark ${cl.status === "verified" ? "ok" : "no"}">${cl.status === "verified" ? "✓" : "✕"}</span><div>${esc(cl.kind)}${cl.direction ? ` (${esc(cl.direction)}${cl.entity ? `, ${esc(cl.entity)}` : ""})` : ""}<div class="why">${esc(cl.reason || "")}</div></div></div>`).join("") : ""}`;
  };

  el.onclick = (e) => {
    const mk = e.target.closest("[data-marks]");
    if (mk) { $$("[data-marks]", el).forEach((x) => x.setAttribute("aria-pressed", String(x === mk))); $("#brief-md").classList.toggle("plain", mk.dataset.marks === "off"); return; }
    const cl = e.target.closest(".claim");
    if (cl) { activate(cl); showClaim(+cl.dataset.span); return; }
    const ct = e.target.closest(".cite");
    if (ct) { if (ct.closest("#brief-md")) activate(ct); showEvidence(ct.dataset.ev, ct.dataset.field); return; }
    if (e.target.closest("[data-panel-back]")) { e.preventDefault(); activate(null); panel.innerHTML = overview; }
  };
};

// ---------------------------------------------------------------- risk view
VIEWS.risk = async (el, day) => {
  if (!day || !day.risk) { el.innerHTML = empty("No risk report for this date."); return; }
  const r = day.risk, s = r.summary;
  const sc = r.scenarios;
  const scen = card({
    title: "Scenarios, full revaluation", note: `P&amp;L on ${f.mm(s.market_value, 1)} market value; every bond is repriced, no duration approximation`,
    chart: (w) => hbars(sc.map((x) => ({ label: x.scenario, value: x.pnl / 1e6, tip: `${x.scenario}: ${f.mm(x.pnl, 2, true)} (${f.pct(x.pnl_pct, 2, true)})\n${x.description}\nTreasuries ${f.mm(x.pnl_by_type.treasury, 2, true)} · corporates ${f.mm(x.pnl_by_type.corporate, 2, true)}` })),
      { fmt: (v) => (v < 0 ? MINUS : "+") + "$" + fixed(v, 2) + "mm", labelW: 120, width: w }),
    tableHTML: table([{ key: "scenario", label: "Scenario", fmt: (v, x) => `${esc(v)}<div class="sub">${esc(x.description)}</div>` },
      { key: "pnl", label: "P&L", num: 1, fmt: (v) => f.mm(v, 2, true) }, { key: "pnl_pct", label: "% MV", num: 1, fmt: (v) => f.pct(v, 2, true) },
      { key: "t", label: "Treasuries", num: 1, fmt: (v, x) => f.mm(x.pnl_by_type.treasury, 2, true) }, { key: "c", label: "Corporates", num: 1, fmt: (v, x) => f.mm(x.pnl_by_type.corporate, 2, true) }], sc),
  });
  const kr = Object.entries(r.key_rate_dv01).map(([t, v]) => ({ label: +t < 1 ? `${+t * 12}m` : `${+t}y`, value: v }));
  const krd = card({
    title: "Key-rate DV01", note: `Triangular bumps on the Treasury par curve, full revaluation · sum ${f.usd(kr.reduce((a, b) => a + b.value, 0))} vs parallel ${f.usd(r.dv01_full_revaluation)}`,
    chart: (w) => vbars(kr, { fmt: (v) => f.usd(v), yfmt: (v) => "$" + fixed(v / 1e3, 0) + "k", labels: "extremes", color: "var(--series-1)", width: w, height: 220 }),
    tableHTML: table([{ key: "label", label: "Key rate" }, { key: "value", label: "DV01", num: 1, fmt: (v) => f.usd(v) }], kr),
  });
  const hg = r.hedge;
  const buckets = Object.keys(hg.bucket_hedge_short_face);
  const hedge = card({
    title: "Bucket hedge", note: `Short Treasury face that neutralises each bucket's DV01 · single-instrument alternative: ${f.mm(hg.single_10y_short_face, 1)} of 10y`,
    body: table([{ key: "b", label: "Bucket" }, { key: "dv", label: "DV01 before", num: 1, fmt: (v) => f.usd(v) },
      { key: "face", label: "Short face", num: 1, fmt: (v) => f.mm(v, 1) }, { key: "res", label: "DV01 after", num: 1, fmt: (v) => f.usd(v) }],
      buckets.map((b) => ({ b, dv: hg.bucket_dv01_before[b], face: hg.bucket_hedge_short_face[b], res: hg.residual_bucket_dv01_after[b] }))),
  });
  const sec = Object.entries(r.corp_g_spread_by_sector_bp).sort((a, b) => b[1] - a[1]).map(([label, value]) => ({ label, value }));
  const spreads = card({
    title: "Corporate G-spread by sector", note: "Market-value weighted, vs the interpolated par curve. No ratings in the data, so this largely reflects credit quality.",
    chart: (w) => hbars(sec, { fmt: (v) => f.num(v, 1) + " bp", color: "var(--series-1)", labelW: 230, rowH: 22, width: w }),
    tableHTML: table([{ key: "label", label: "Sector" }, { key: "value", label: "G-spread", num: 1, fmt: (v) => f.bp(v, 1, false) }], sec, { sortable: true }),
  });
  const worst = card({ title: "Worst-performing bonds per scenario", note: "Lowest scenario P&L per bond (CUSIP); in rally scenarios these are the smallest gains",
    body: table([{ key: "scenario", label: "Scenario" }, { key: "bonds", label: "Bonds", fmt: (v) => v.map(([id, x]) => `<div><code>${esc(id)}</code> <span class="${cls(x)}">${f.usd(x)}</span></div>`).join("") }],
      sc.map((x) => ({ scenario: x.scenario, bonds: Object.entries(x.worst_bonds) }))) });
  el.innerHTML = `<div class="grid g-2">${scen}${krd}</div><div class="grid g-12" style="margin-top:16px"><div class="grid" style="align-content:start">${hedge}${worst}</div>${spreads}</div>`;
};

// ---------------------------------------------------------------- day-over-day view
VIEWS.changes = async (el, day) => {
  const ch = day && day.changes;
  if (!ch) { el.innerHTML = empty("No changes report for this date (needs a previous snapshot)."); return; }
  const p = ch.portfolio, cs = ch.corp_spread_change_bp, cc = ch.curve_change;
  let h = `<p class="lede">Full-revaluation attribution from ${esc(ch.from)} to ${esc(ch.to)}, positions fixed at day-0 face. Corporate spread moves are shown net of the Treasury basis (how GOVT's own bonds moved versus the CMT curve), so a curve-vs-cash difference isn't reported as a credit move.</p>
  <div class="kpis">
    ${kpi("Total P&L", `<span class="${cls(p.total)}">${f.mm(p.total, 3, true)}</span>`, `${f.num(p.n_bonds, 0)} bonds`)}
    ${kpi("Curve", f.mm(p.curve, 3, true), `roll ${f.mm(p.roll, 3, true)}`)}
    ${kpi("Treasury basis", f.mm(p.basis, 3, true), "cash vs CMT, by maturity bucket")}
    ${kpi("Corp spreads, net of basis", f.bp(cs.ex_treasury_basis_mv_weighted, 1), `vs CMT ${f.bp(cs.raw_vs_cmt_mv_weighted, 1)} · P&L ${f.mm(p.spread, 3, true)}`)}
    ${kpi("2s10s", f.num(cc["2s10s"].day1_bp, 0) + " bp", `${f.sgn(cc["2s10s"].change_bp, 0)} bp · 5s30s ${f.num(cc["5s30s"].day1_bp, 0)} bp (${f.sgn(cc["5s30s"].change_bp, 0)})`)}
    ${kpi("Holdings changes", `${ch.added.n} / ${ch.removed.n}`, `added / removed · ${f.usd(ch.added.market_value)} added MV`)}
  </div>`;
  const tb = Object.entries(ch.treasury_basis_bp).map(([m, v]) => ({ label: `${f.num(+m, 1)}y`, value: v }));
  const basis = card({
    title: "Treasury basis by maturity", note: "Median change in Treasury z-spread vs CMT, by maturity bucket (positive = cash cheapened)",
    chart: (w) => vbars(tb, { fmt: (v) => f.sgn(v, 1), yfmt: (v) => f.num(v, 1), color: "var(--series-2)", width: w }),
    tableHTML: table([{ key: "label", label: "Bucket (median maturity)" }, { key: "value", label: "Basis change", num: 1, fmt: (v) => f.bp(v, 2) }], tb),
  });
  const comp = ["total", "roll", "curve", "basis", "spread"];
  const secRows = Object.entries(ch.by_sector).map(([sector, v]) => ({ sector, ...v }));
  const sectors = card({
    title: "Attribution by sector", note: "$ thousands; click a column to sort",
    body: table([{ key: "sector", label: "Sector" }, { key: "mv0", label: "MV day 0", num: 1, fmt: (v) => f.mm(v, 1) },
      ...comp.map((k) => ({ key: k, label: k[0].toUpperCase() + k.slice(1), num: 1, fmt: (v) => `<span class="${cls(v)}">${f.k(v, 1)}</span>` }))], secRows, { sortable: true, sort: { key: "mv0", dir: "desc" } }),
  });
  h += `<div class="grid g-12">${basis}${sectors}</div>`;

  // movers
  const moverCols = (by) => [{ key: by, label: by === "issuer" ? "Issuer" : "Sector" },
    { key: "change_bp", label: "Δ net of basis", num: 1, fmt: (v) => `<span class="${cls(-v)}">${f.bp(v, 1)}</span>`, title: "Change in z-spread net of the Treasury basis" },
    { key: "z1_bp", label: "z-spread (raw)", num: 1, fmt: (v, r) => `${f.num(r.z0_bp, 1)} → ${f.num(v, 1)}`, title: "Raw z-spread levels vs CMT, day 0 → day 1" },
    { key: "spread_pnl", label: "Spread P&L", num: 1, fmt: (v) => f.k(v, 1) }, { key: "n_bonds", label: "Bonds", num: 1 }];
  const movers = (by) => {
    const m = ch.spread_movers[by];
    return `<div class="grid g-2"><div><h3 class="note" style="margin:4px 0">Widest</h3>${table(moverCols(by), m.widest)}</div><div><h3 class="note" style="margin:4px 0">Tightest</h3>${table(moverCols(by), m.tightest)}</div></div>`;
  };
  const rvCols = [{ key: "name", label: "Bond", fmt: (v, r) => `${esc(v)}<div class="sub">${esc(r.id)} · ${esc(r.peer_group)}</div>` },
    { key: "duration", label: "Dur", num: 1, fmt: (v) => f.num(v, 2) }, { key: "spread_bp", label: "Spread", num: 1, fmt: (v) => f.num(v, 1) },
    { key: "fitted_bp", label: "Fitted", num: 1, fmt: (v) => f.num(v, 1) }, { key: "residual_bp", label: "Residual", num: 1, fmt: (v) => f.bp(v, 1) }, { key: "z", label: "z", num: 1, fmt: (v) => f.num(v, 1) }];
  const rv = (by) => {
    const m = ch.relative_value[by];
    return `<p class="note">${f.num(m.n_bonds, 0)} bonds fitted (spread vs ln duration, robust σ floored at 5 bp) · ${m.n_cheap} cheap / ${m.n_rich} rich · ${m.n_excluded_unexplained} unexplained-validation bonds excluded · ${esc(m.caveat)}</p>
      <div class="grid g-2"><div><h3 class="note" style="margin:4px 0">Cheapest</h3>${table(rvCols, m.cheapest)}</div><div><h3 class="note" style="margin:4px 0">Richest</h3>${table(rvCols, m.richest)}</div></div>`;
  };
  const seg = (name, opts) => `<div class="seg" role="group">${opts.map(([v, l], i) => `<button aria-pressed="${i === 0}" data-${name}="${v}">${l}</button>`).join("")}</div>`;
  h += `<div class="section-title">Spread movers</div>${card({ title: "Largest spread moves", note: "Δ is net of the Treasury basis; z-spread levels are raw vs CMT, so Δ ≠ day1 − day0. Issuer grouping is approximate (holding names).", extra: seg("mv", [["issuer", "By issuer"], ["sector", "By sector"]]), body: `<div id="movers">${movers("issuer")}</div>` })}`;
  h += `<div class="section-title">Relative value</div>${card({ title: "Cheap / rich vs fitted curve", note: "Prompts to look, not trade signals.", extra: seg("rv", [["issuer", "Vs issuer curve"], ["sector", "Vs sector"]]), body: `<div id="rv">${rv("issuer")}</div>` })}`;
  const tcCols = [{ key: "name", label: "Bond", fmt: (v, r) => `${esc(v)}<div class="sub">${esc(r.id)} · ${esc(r.sector)}</div>` }, { key: "total", label: "Total", num: 1, fmt: (v) => f.k(v, 1) },
    { key: "curve", label: "Curve", num: 1, fmt: (v) => f.k(v, 1) }, { key: "basis", label: "Basis", num: 1, fmt: (v) => f.k(v, 1) }, { key: "spread", label: "Spread", num: 1, fmt: (v) => f.k(v, 1) }];
  h += `<div class="section-title">Top contributors</div><div class="grid g-2">${card({ title: "Gainers", body: table(tcCols, ch.top_contributors.gainers) })}${card({ title: "Losers", body: table(tcCols, ch.top_contributors.losers) })}</div>`;
  el.innerHTML = h;
  el.onclick = (e) => {
    const b = e.target.closest("[data-mv],[data-rv]");
    if (!b) return;
    const kind = b.dataset.mv ? "mv" : "rv";
    $$(`[data-${kind}]`, el).forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    if (kind === "mv") $("#movers").innerHTML = movers(b.dataset.mv); else $("#rv").innerHTML = rv(b.dataset.rv);
  };
};

// ---------------------------------------------------------------- credit view
const METRICS = [["total_debt", "Total debt", "usd"], ["cash", "Cash", "usd"], ["net_debt", "Net debt", "usd"], ["ebit", "EBIT", "usd"],
  ["d_and_a", "D&A", "usd"], ["ebitda", "EBITDA", "usd"], ["interest_expense", "Interest", "usd"], ["debt_to_ebitda", "Debt / EBITDA", "x"], ["interest_coverage", "EBIT / interest", "x"]];
const bn = (v) => (isNum(v) ? (v < 0 ? MINUS : "") + "$" + fixed(v / 1e9, 2) + "bn" : "–");
function fundamentalsHTML(i) {
  const fu = i.fundamentals || {};
  if (!fu.metrics) return `<p class="note" style="margin:4px 0">${esc(fu.status || (i.flags && i.flags.status) || "No fundamentals")}</p>`;
  const rows = METRICS.map(([k, label, kind]) => {
    const m = fu.metrics[k] || {}, pm = (fu.prior_metrics || {})[k] || {};
    const fmtv = (v) => (kind === "x" ? f.x(v, 2) : bn(v));
    const acc = m.accession, link = acc && fu.cik ? `https://www.sec.gov/Archives/edgar/data/${fu.cik}/${acc.replace(/-/g, "")}/` : null;
    return { label, cur: fmtv(m.value), prior: fmtv(pm.value), tag: m.tag_used || m.note || "not available", filed: m.filed, link, acc };
  });
  const chg = fu.changes || {};
  return `<p class="prov">${esc(fu.entity)} · CIK ${esc(fu.cik)} · FY ending ${esc(fu.fiscal_year_end)} (prior ${esc(fu.prior_fiscal_year_end)}) · ${esc(fu.source)}</p>
    ${table([{ key: "label", label: "Metric" }, { key: "cur", label: "Latest FY", num: 1, fmt: (v) => v }, { key: "prior", label: "Prior FY", num: 1, fmt: (v) => v },
      { key: "tag", label: "XBRL tag / derivation", fmt: (v) => `<span class="prov"><code>${esc(v)}</code></span>` },
      { key: "filed", label: "Filed", fmt: (v, r) => (r.link ? `<a href="${esc(r.link)}" target="_blank" rel="noopener noreferrer" title="${esc(r.acc)}">${esc(v)}</a>` : esc(v || "–")) }], rows)}
    <p class="prov">YoY: debt/EBITDA ${f.sgn(chg.debt_to_ebitda_change?.value, 2)}× · total debt ${f.pct(chg.total_debt_change_pct?.value, 1, true)} · EBITDA ${f.pct(chg.ebitda_change_pct?.value, 1, true)} · coverage ${f.sgn(chg.interest_coverage_change?.value, 2)}×</p>`;
}
VIEWS.credit = async (el, day) => {
  const cr = day && day.credit;
  if (!cr) { el.innerHTML = empty("No credit report for this date. Run: python -m fimon.cli credit"); return; }
  const mc = cr.mapping_coverage, sm = cr.summary;
  const methods = [["override", "Hand-checked", "var(--series-1)"], ["auto-exact", "Exact title match", "var(--series-3)"], ["auto-fuzzy", "Fuzzy ≥ 0.92", "var(--series-2)"], ["unmapped", "Unmapped", "var(--neutral)"]];
  const total = methods.reduce((a, [k]) => a + (mc.weight_pct_by_method[k] || 0), 0);
  let x = 0;
  const bar = (W) => {
  x = 0;
  let svg = `<svg viewBox="0 0 ${W} 26" width="${W}" height="26" role="img">`;
  methods.forEach(([k, label, color]) => {
    const v = mc.weight_pct_by_method[k] || 0, w = (v / total) * W;
    svg += `<g data-tip="${esc(`${label}: ${f.pct(v, 2)} of LQD weight`)}"><rect x="${x + 1}" y="4" width="${Math.max(0, w - 2)}" height="18" rx="3" fill="${color}"/></g>`;
    x += w;
  });
  return svg + `</svg>`;
  };
  let h = `<div class="kpis">
    ${kpi("Issuers in LQD", f.num(mc.n_issuers, 0), `top ${cr.top_n} analysed`)}
    ${kpi("Weight mapped to SEC", f.pct(mc.weight_pct_mapped, 1), `of ${f.pct(mc.weight_pct_total, 2)} in bonds`)}
    ${kpi("Non-financial (top " + cr.top_n + ")", f.num(sm.n_non_financial, 0), "leverage ratios apply")}
    ${kpi("Fundamentals OK", f.num(sm.n_fundamentals_ok, 0), `top 20 non-financial: ${sm.top20_non_financial_ok}/20`)}
    ${kpi("Watchlist", f.num(sm.watchlist.length, 0), "issuers flagged")}
    ${kpi("Not available", f.num(Object.keys(sm.not_available).length, 0), "reported, never estimated")}
  </div>`;
  h += `<div class="grid g-2">${card({ title: "Issuer → SEC filer mapping", note: "Share of LQD weight by mapping method",
    legend: legendHTML(methods.map(([k, l, c]) => [`${l} ${f.pct(mc.weight_pct_by_method[k], 1)}`, c])), chart: bar,
    body: mc.unmapped_top_n.length ? `<p class="note" style="margin-top:10px">Unmapped in top ${cr.top_n}: ${mc.unmapped_top_n.map((u) => `${esc(u.issuer)} (${f.pct(u.weight_pct, 2)}): ${esc(u.note)}`).join("; ")}</p>` : "" })}
    ${card({ title: "Rules", body: `<dl class="kv"><dt>Watchlist</dt><dd>${esc(cr.rules.watchlist)} <span class="sub">(L · C · ΔL)</span></dd><dt>Financials</dt><dd>${esc(cr.rules.financials)}</dd>
      <dt>Not available</dt><dd>${Object.entries(sm.not_available).map(([k, v]) => `${esc(k)}: <span class="sub">${esc(v)}</span>`).join("<br>")}</dd></dl>` })}</div>`;

  const rows = cr.issuers.map((i) => ({ ...i, de: i.fundamentals?.metrics?.debt_to_ebitda?.value ?? null, cov: i.fundamentals?.metrics?.interest_coverage?.value ?? null,
    dl: i.fundamentals?.changes?.debt_to_ebitda_change?.value ?? null, wl: i.flags?.watchlist ? 1 : 0 }));
  let open = null;
  const cols = [{ key: "issuer", label: "Issuer", fmt: (v, r) => `<b>${esc(r.ticker || "–")}</b> ${esc(v)}<div class="sub">${esc(r.sec_title || "not mapped")}${r.relationship && r.relationship !== "same entity" ? ` (${esc(r.relationship)})` : ""}</div>` },
    { key: "weight_pct", label: "LQD wt", num: 1, fmt: (v) => f.pct(v, 2) }, { key: "n_bonds", label: "Bonds", num: 1 }, { key: "sector", label: "Sector" },
    { key: "z_spread_bp", label: "z-spread", num: 1, fmt: (v) => f.num(v, 1) }, { key: "de", label: "Debt/EBITDA", num: 1, fmt: (v) => f.x(v, 2) },
    { key: "cov", label: "EBIT/int", num: 1, fmt: (v) => f.x(v, 2) }, { key: "dl", label: "ΔL YoY", num: 1, fmt: (v) => (isNum(v) ? f.sgn(v, 2) + "×" : "–") },
    { key: "wl", label: "Flags", fmt: (v, r) => (r.financial ? `<span class="sub">financial</span>` : ruleFlags(r.flags)) }, { key: "mapping", label: "Mapping", fmt: (v) => `<span class="sub">${esc(v)}</span>` }];
  const opts = { sortable: true, sort: { key: "weight_pct", dir: "desc" },
    rowAttrs: (r) => `class="clickable ${open === r.issuer ? "selected" : ""}" data-issuer="${esc(r.issuer)}" tabindex="0"`,
    after: (r) => (open === r.issuer ? `<tr class="drawer-row"><td colspan="${cols.length}">${fundamentalsHTML(r)}</td></tr>` : "") };
  h += `<div class="section-title">Top ${cr.top_n} issuers by LQD weight</div>${card({ title: "Issuers", note: "Click a row for 10-K fundamentals with the XBRL tag, filing date and accession behind every number.", body: table(cols, rows, opts) })}`;
  el.innerHTML = h;
  const wrap = $$("[data-tid]", el).pop();
  const toggle = (tr) => { open = open === tr.dataset.issuer ? null : tr.dataset.issuer; wrap.innerHTML = renderTable(wrap.dataset.tid); };
  el.onclick = (e) => { const tr = e.target.closest("tr[data-issuer]"); if (tr && !e.target.closest("a")) toggle(tr); };
  el.onkeydown = (e) => { const tr = e.target.closest("tr[data-issuer]"); if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggle(tr); } };
};

// ---------------------------------------------------------------- validation view
VIEWS.validation = async (el, day) => {
  const v = day && day.validation;
  if (!v) { el.innerHTML = empty("No validation for this date."); return; }
  let h = `<p class="lede">The engine recomputes yield-to-maturity and modified duration for every holding from its published price, coupon and maturity, and compares them with iShares' own published analytics. A mismatch counts as <i>explained</i> only if a specific, testable structure reproduces iShares' number; otherwise it stays <i>unexplained</i>.</p>
  <div class="kpis">
    ${kpi("Bullet model matches", f.pct(v.match_rate_pct, 1), `Treasuries ${f.pct(v.by_asset_type_match_pct.treasury, 1)} · corporates ${f.pct(v.by_asset_type_match_pct.corporate, 1)}`, "YTM within ±2bp and modified duration within ±0.05y")}
    ${kpi("YTM error (matched)", f.num(v.matched_ytm_mae_bp, 2) + " bp", "mean absolute")}
    ${kpi("Duration error (matched)", f.num(v.matched_dur_mae_y, 4) + "y", "mean absolute")}
    ${kpi("Explained by structure", f.pct(v.explained_structure_pct, 1), "calls, stale prices, long coupons")}
    ${kpi("Unexplained", f.pct(v.unexplained_pct, 1), `${v.by_explanation.unexplained || 0} bonds, kept as unexplained`)}
    ${kpi("Bonds priced", f.num(v.n_bonds - v.n_unpriced, 0), `of ${f.num(v.n_bonds, 0)} · stale check vs ${esc(v.prior_snapshot_for_stale_check || "–")}`)}
  </div>`;
  const ex = Object.entries(v.by_explanation).sort((a, b) => b[1] - a[1]).map(([label, n]) => ({ label, n, share: (100 * n) / v.n_bonds }));
  const cl = card({ title: "Classification", note: "Every bond lands in exactly one class",
    chart: (w) => hbars(ex.map((e) => ({ label: e.label.startsWith("explained") ? e.label.replace(/^explained: /, "").replace(/ \(.*\)$/, "") : e.label.replace("(zero: vs effective dur)", "(STRIPS, vs eff. duration)"), value: e.n, tip: `${e.label}: ${e.n} bonds (${f.pct(e.share, 1)})`,
      color: e.label === "unexplained" ? "var(--neg)" : e.label.startsWith("match") ? "var(--pos)" : "var(--series-2)" })), { fmt: (x) => f.num(x, 0), labelW: 250, rowH: 26, width: w }),
    legend: legendHTML([["match", "var(--pos)"], ["explained", "var(--series-2)"], ["unexplained", "var(--neg)"]]),
    tableHTML: table([{ key: "label", label: "Class" }, { key: "n", label: "Bonds", num: 1 }, { key: "share", label: "Share", num: 1, fmt: (x) => f.pct(x, 1) }], ex) });

  let fc = "";
  const fl = day.fund_check;
  if (fl) {
    const ed = fl.effective_duration, br = ed.bridge, sp = fl.spread_bp;
    const steps = [["Our bullet modified duration", ed.ours_bullet_mod_duration, true], ["Call modelling (fix-to-float to call)", br.call_modelling], ["Engine vs iShares bond-level mod. duration", br.engine_vs_ishares_bond_mod],
      ["Option adjustment (mod → eff)", br.option_adjustment_mod_to_eff], ["Cash drag", br.cash_drag], ["Residual", br.residual], ["Reconstructed fund effective duration", ed.reconstructed_fund_effective_duration, true], ["Published (iShares)", ed.published, true]];
    const maxStep = Math.max(...steps.filter((s) => !s[2]).map((s) => Math.abs(s[1])), 0.001);
    const rows = steps.map(([label, value, level]) => ({ label, value, level }));
    fc = card({ title: `LQD fund-level check (${esc(fl.as_of)})`, note: `${f.num(fl.n_bonds, 0)} bonds · ${fl.n_modelled_to_call} modelled to call · cash ${f.pct(fl.cash_weight_pct, 1)} · iShares fund analytics are dated one business day behind holdings`,
      body: table([{ key: "label", label: "Duration bridge", fmt: (x, r) => (r.level ? `<b>${esc(x)}</b>` : `&nbsp;&nbsp;${esc(x)}`) },
        { key: "value", label: "Years", num: 1, fmt: (x, r) => (r.level ? `<b>${f.num(x, 3)}</b>` : f.sgn(x, 3)) },
        { key: "bar", label: "", fmt: (x, r) => r.level ? "" : `<svg viewBox="0 0 120 12" width="120" height="12"><line x1="60" x2="60" y1="0" y2="12" stroke="var(--text-muted)"/><path d="${barPathH(60, 60 + (r.value / maxStep) * 56, 2, 8)}" fill="${r.value < 0 ? "var(--neg)" : "var(--pos)"}"/></svg>` }], rows)
        + `<h3 class="note" style="margin:14px 0 4px">Spread</h3>` + table([{ key: "k", label: "Measure" }, { key: "v", label: "bp", num: 1, fmt: (x) => f.num(x, 2) }],
          [{ k: "Our z-spread, call-adjusted", v: sp.ours_z_spread_call_adjusted }, { k: "Published OAS", v: sp.published_oas }, { k: "Our z-spread, bullet", v: sp.ours_z_spread_bullet }, { k: "Our G-spread, bullet", v: sp.ours_g_spread_bullet }])
        + `<p class="note" style="margin-top:8px">${esc(sp.why)}</p>` });
  }
  h += `<div class="grid g-2">${cl}${fc || empty("No fund-level check on or before this date.")}</div>`;
  if (day.unexplained.length) {
    h += `<div class="section-title">Unexplained bonds</div>` + card({ title: `${day.unexplained.length} bonds no tested structure reproduces`, note: "Diagnostic notes are observations, not explanations.",
      body: table([{ key: "cusip", label: "CUSIP" }, { key: "maturity", label: "Maturity" }, { key: "ytm_err_bp", label: "YTM err (bp)", num: 1, fmt: (x) => f.sgn(+x, 1) },
        { key: "dur_err_y", label: "Dur err (y)", num: 1, fmt: (x) => f.sgn(+x, 3) }, { key: "ytm_ours_pct", label: "YTM ours / iShares", num: 1, fmt: (x, r) => `${f.num(+x, 3)} / ${f.num(+r.ytm_ishares_pct, 3)}` },
        { key: "note", label: "Note", fmt: (x) => `<span class="sub">${esc(x || "")}</span>` }], day.unexplained, { sortable: true }) });
  }
  el.innerHTML = h;
};

// ---------------------------------------------------------------- evaluation & runs view
VIEWS.evals = async (el) => {
  const [ev, rl] = await Promise.all([api("/api/evals"), api("/api/runs")]);
  const R = ev.results || {};
  let h = `<p class="lede">How the AI layer is checked: injected errors the verifier must catch, clean drafts it must not flag, a tool-use gold set, and a causal judge scored against reference labels. Saved results; no model calls. Judge and writer labels come from LLM reviewers (Claude, Codex), not a human.</p>`;
  h += card({ title: "Evaluation summary", note: "Same rows as <code>python -m evals.run_all</code>",
    body: table([{ key: "name", label: "Evaluation", fmt: (v, r) => (r.indent ? `<span style="padding-left:16px" class="sub">${esc(v)}</span>` : esc(v)) }, { key: "value", label: "Result" }, { key: "detail", label: "Detail", fmt: (v) => `<span class="sub">${esc(v || "")}</span>` }], ev.table) });
  const v2 = R.verifier_v2_seed11, v1 = R.verifier_v1_seed7;
  const byType = (r) => Object.entries(r.by_type).map(([k, x]) => ({ label: k.replace(/_/g, " "), value: 100 * x.catch_rate, tip: `${k.replace(/_/g, " ")}: ${x.caught}/${x.n} caught` }));
  const charts = [];
  if (v2) charts.push(card({ title: "Verifier catch rate by error type", note: `Held-out seed ${v2.seed}: ${v2.errors_caught}/${v2.errors_injected} caught · false alarms on clean drafts ${v2.clean.flagged}/${v2.clean.claims} claims`,
    chart: (w) => hbars(byType(v2), { fmt: (x) => f.num(x, 0) + "%", color: "var(--series-1)", labelW: 130, width: w }),
    tableHTML: table([{ key: "type", label: "Error type" }, { key: "s11", label: `Seed ${v2.seed} (held out)`, num: 1 }, { key: "s7", label: v1 ? `Seed ${v1.seed} (dev)` : "", num: 1 }],
      Object.keys(v2.by_type).map((k) => ({ type: k.replace(/_/g, " "), s11: `${v2.by_type[k].caught}/${v2.by_type[k].n}`, s7: v1 && v1.by_type[k] ? `${v1.by_type[k].caught}/${v1.by_type[k].n}` : "" }))) }));
  const j = R.judge;
  if (j) {
    const c = j.confusion;
    charts.push(card({ title: "Causal judge vs reference labels", note: `n=${j.labeled} · agreement ${f.pct(100 * j.agreement, 0)} · Cohen's κ ${f.num(j.cohen_kappa, 2)} · labels: ${esc(j.labeler)}`,
      body: table([{ key: "row", label: "" }, { key: "a", label: "Judge: supported", num: 1 }, { key: "b", label: "Judge: unsupported", num: 1 }],
        [{ row: "Label: supported", a: c.label_sup__judge_sup, b: c.label_sup__judge_unsup }, { row: "Label: unsupported", a: c.label_unsup__judge_sup, b: c.label_unsup__judge_unsup }])
        + `<p class="note" style="margin-top:8px">All misses are the judge passing claims the labels reject, which is why wording checks (superlatives, mixed basis) run in code.</p>` }));
  }
  h += `<div class="grid g-2" style="margin-top:16px">${charts.join("")}</div>`;

  // run log
  const s = rl.summary, rows = rl.rows;
  h += `<div class="section-title">Run log (reports/runs.sqlite)</div>`;
  if (!rows.length) { el.innerHTML = h + empty("No runs logged yet. Run: python -m fimon.cli runlog"); return; }
  h += `<div class="kpis">
    ${kpi("Runs", f.num(s.runs, 0), `${s.published} published · ${s.blocked} blocked`)}
    ${kpi("Cost p50", "$" + f.num(s.cost_usd_p50, 2), `p95 $${f.num(s.cost_usd_p95, 2)}`)}
    ${kpi("Latency p50", f.num(s.latency_s_p50, 0) + " s", `p95 ${f.num(s.latency_s_p95, 0)} s`)}
    ${kpi("Total spend", "$" + f.num(s.cost_usd_total, 2), "all logged runs")}
    ${kpi("Verifier pass rate", f.pct(100 * s.verifier_pass_rate, 1), "claims verified / extracted")}
    ${kpi("Tool failures", f.num(s.failures, 0), "across all runs")}
  </div>`;
  const statusColor = (st) => (st === "published" ? "var(--good)" : st === "blocked" ? "var(--critical)" : "var(--neutral)");
  const runBars = rows.map((r, i) => ({ label: String(i + 1), value: r.cost_usd || 0, color: statusColor(r.status),
    tip: `Run ${i + 1} · ${r.run_id}\n${(r.run_at || "").replace("T", " ").slice(0, 16)} UTC · brief for ${r.date}\n${r.status} · $${f.num(r.cost_usd, 2)} · ${f.num(r.latency_s, 0)} s\nclaims ${r.claims_verified}/${r.claims_total} · revisions ${r.revisions}` }));
  const lat = rows.map((r, i) => ({ label: String(i + 1), value: r.latency_s || 0, color: statusColor(r.status), tip: runBars[i].tip }));
  const leg = legendHTML([["✓ published", "var(--good)"], ["✕ blocked", "var(--critical)"]]);
  h += `<div class="grid g-2">${card({ title: "Cost per run", note: "USD, in run order", legend: leg, chart: (w) => vbars(runBars, { fmt: (x) => "$" + f.num(x, 2), labels: "none", width: w }) })}
    ${card({ title: "Latency per run", note: "Seconds, in run order", legend: leg, chart: (w) => vbars(lat, { fmt: (x) => f.num(x, 0) + " s", labels: "none", width: w }) })}</div>`;
  h += `<div style="margin-top:16px">${card({ title: "All runs", body: table([{ key: "i", label: "#", num: 1 }, { key: "run_at", label: "Run at (UTC)", fmt: (v) => esc((v || "").replace("T", " ").slice(0, 16)) },
    { key: "date", label: "Brief for" }, { key: "status", label: "Status", fmt: (v) => (v === "published" ? chip("good", "✓ published") : v === "blocked" ? chip("bad", "✕ blocked") : chip("muted", v)) },
    { key: "cost_usd", label: "Cost", num: 1, fmt: (v) => "$" + f.num(v, 2) }, { key: "latency_s", label: "Latency", num: 1, fmt: (v) => f.num(v, 0) + " s" },
    { key: "n_tool_calls", label: "Tools", num: 1 }, { key: "revisions", label: "Revisions", num: 1 },
    { key: "claims_verified", label: "Claims", num: 1, fmt: (v, r) => `${v ?? "–"}/${r.claims_total ?? "–"}` }, { key: "run_id", label: "Run id", fmt: (v) => `<code>${esc(v)}</code>` }],
    rows.map((r, i) => ({ ...r, i: i + 1 })), { sortable: true }) })}</div>`;
  el.innerHTML = h;
};

// ---------------------------------------------------------------- boot
document.addEventListener("click", (e) => {
  const t = e.target.closest(".tab,[data-goto]");
  if (!t) return;
  e.preventDefault();
  state.tab = t.dataset.tab || t.dataset.goto;
  render();
});
$("#date-select").addEventListener("change", (e) => { state.date = e.target.value; render(); });
$("#theme-btn").addEventListener("click", () => {
  const root = document.documentElement;
  const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  root.dataset.theme = dark ? "light" : "dark";
  localStorage.setItem("fimon-theme", root.dataset.theme);
});
window.addEventListener("hashchange", () => { readHash(); $("#date-select").value = state.date; render(); });

(async function boot() {
  const saved = localStorage.getItem("fimon-theme");
  if (saved) document.documentElement.dataset.theme = saved;
  try { state.dates = await api("/api/dates"); } catch (err) { $("#view-overview").innerHTML = empty(err.message); return; }
  const withRisk = state.dates.filter((d) => d.has.risk);
  state.date = (withRisk[0] || state.dates[0] || {}).date || null;
  readHash();
  $("#date-select").innerHTML = state.dates.map((d) => `<option value="${d.date}">${d.date}${d.has.risk ? "" : " (validation only)"}</option>`).join("");
  if (state.date) $("#date-select").value = state.date;
  render();
})();
