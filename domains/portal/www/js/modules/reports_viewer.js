// SPDX-License-Identifier: Apache-2.0
// Core Declarative Reports Viewer (ui.system.reports)
// 100% Pure DOM + Pure createElementNS SVG charts (strict CSP, Light/Dark tokens, air-gap safe).
// Zero innerHTML/outerHTML, zero inline handlers, zero native dialogs, zero external chart libraries.

import { showPortalToast, unwrapClientOrThrow } from "../crypto_edge.js?v=1796500048";
import { createSvgIcon } from "../svg_icons.js?v=1796500048";

const SVG_NS = "http://www.w3.org/2000/svg";
export const CHART_PALETTE = [
  "var(--accent)",
  "var(--status-info)",
  "var(--status-success)",
  "var(--status-warn)",
  "var(--status-danger)",
  "var(--status-purple)",
  "var(--muted)"
];
const _NUMERIC_LITERAL_RE = /^-?\d+(?:\.\d+)?$/;
const _FORMULA_PREFIX_RE = /^[=+\-@\t\r]/;

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function _svgEl(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) node.setAttribute(k, String(v));
  }
  return node;
}

function _iconBtn(iconName, label, { className = "btn btn-sm btn-ghost", style = "", title = "", disabled = false, handleClick = null } = {}) {
  const btn = _el("button", className);
  btn.type = "button";
  btn.disabled = Boolean(disabled);
  btn.style.cssText = `display:inline-flex;align-items:center;gap:5px;white-space:nowrap;flex-shrink:0;${style}`;
  if (title) btn.title = title;
  if (iconName) {
    const ico = createSvgIcon(iconName, { size: 13 });
    if (ico) btn.appendChild(ico);
  }
  if (label) btn.appendChild(_el("span", "", label));
  if (typeof handleClick === "function") btn.addEventListener("click", handleClick);
  return btn;
}

function _pill(label, { bg = "var(--bg-subtle)", color = "var(--muted)", border = "var(--border)", icon = "", title = "" } = {}) {
  const span = _el("span", "mod-badge");
  span.style.cssText = `display:inline-flex;align-items:center;gap:4px;background:${bg};color:${color};border:1px solid ${border};white-space:nowrap;`;
  if (title) span.title = title;
  if (icon) {
    const ico = createSvgIcon(icon, { size: 11 });
    if (ico) span.appendChild(ico);
  }
  span.appendChild(document.createTextNode(String(label || "")));
  return span;
}

export function sanitizeCsvCell(val) {
  if (val === null || val === undefined) return "";
  if (typeof val === "number") return Number.isFinite(val) ? String(val) : "";
  if (typeof val === "boolean") return val ? "true" : "false";
  let s = String(typeof val === "object" ? JSON.stringify(val) : val);
  if (!_NUMERIC_LITERAL_RE.test(s) && _FORMULA_PREFIX_RE.test(s)) {
    s = "'" + s;
  }
  if (/[",\r\n]/.test(s)) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

export function buildCsvText(columns, rows) {
  const cols = Array.isArray(columns) ? columns : [];
  const data = Array.isArray(rows) ? rows : [];
  const header = cols.map((c) => sanitizeCsvCell(c.label || c.key || "")).join(",");
  const lines = data.map((row) =>
    cols.map((c) => sanitizeCsvCell(row && typeof row === "object" ? row[c.key] : "")).join(",")
  );
  return [header, ...lines].join("\r\n");
}

export function formatSmartPercent(val) {
  if (val === null || val === undefined || val === "") return "—";
  const n = Number(val);
  if (!Number.isFinite(n)) return String(val);
  if (n <= 0) return "0.0%";
  if (n < 0.1) return "<0.1%";
  if (n >= 100) return "100.0%";
  if (n > 99.9) return `${Math.min(99.99, Math.floor(n * 100) / 100).toFixed(2)}%`;
  return `${n.toFixed(1)}%`;
}

export function formatMetricValue(val, fmt = "string") {
  if (val === null || val === undefined || val === "") return "—";
  const kind = String(fmt || "string").toLowerCase();
  if (kind === "integer") {
    const n = Number(val);
    return Number.isFinite(n) ? Math.round(n).toLocaleString("en-US") : String(val);
  }
  if (kind === "number") {
    const n = Number(val);
    return Number.isFinite(n) ? n.toLocaleString("en-US", { maximumFractionDigits: 2 }) : String(val);
  }
  if (kind === "percent") {
    return formatSmartPercent(val);
  }
  if (kind === "duration_ms") {
    const n = Number(val);
    if (!Number.isFinite(n)) return String(val);
    if (n >= 1000) return `${(n / 1000).toFixed(2)} s`;
    return `${n.toFixed(1)} ms`;
  }
  if (kind === "boolean") {
    return val ? "Yes" : "No";
  }
  return String(val);
}

export function sortReportRows(rows, colKey, colType = "string", dir = "asc") {
  const copy = Array.isArray(rows) ? [...rows] : [];
  if (!colKey) return copy;
  const numeric = ["integer", "number", "percent", "duration_ms"].includes(String(colType || "").toLowerCase());
  const mult = dir === "desc" ? -1 : 1;
  copy.sort((a, b) => {
    const va = a ? a[colKey] : null;
    const vb = b ? b[colKey] : null;
    const aEmpty = va === null || va === undefined || va === "";
    const bEmpty = vb === null || vb === undefined || vb === "";
    if (aEmpty && bEmpty) return 0;
    if (aEmpty) return 1;
    if (bEmpty) return -1;
    if (numeric) {
      const na = Number(va);
      const nb = Number(vb);
      if (Number.isFinite(na) && Number.isFinite(nb)) {
        return na === nb ? 0 : (na > nb ? mult : -mult);
      }
    }
    return String(va).localeCompare(String(vb)) * mult;
  });
  return copy;
}

function _emptyChartSvg(width, height, message) {
  const svg = _svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": message,
    class: "rep-chart-svg"
  });
  svg.style.cssText = "width:100%;height:auto;display:block;";
  svg.appendChild(_svgEl("rect", {
    x: 1, y: 1, width: width - 2, height: height - 2, rx: 6,
    fill: "var(--bg-canvas)", stroke: "var(--border)", "stroke-dasharray": "4 4"
  }));
  const txt = _svgEl("text", {
    x: width / 2, y: height / 2, "text-anchor": "middle", "dominant-baseline": "middle",
    fill: "var(--muted)", "font-size": 12
  });
  txt.textContent = message;
  svg.appendChild(txt);
  return svg;
}

function _shortLabel(s, maxLen = 18) {
  const str = String(s ?? "");
  return str.length > maxLen ? str.slice(0, maxLen - 1) + "…" : str;
}

function _bindTooltip(el, text, handleTip) {
  if (typeof handleTip !== "function") return;
  el.addEventListener("mouseenter", (e) => handleTip(text, e));
  el.addEventListener("mousemove", (e) => handleTip(text, e));
  el.addEventListener("mouseleave", () => handleTip("", null));
}

export function renderSvgBarChart(data, { xKey = "label", yKey = "value", title = "", format = "integer", handleTip = null } = {}) {
  const rows = Array.isArray(data) ? data : [];
  const W = 520;
  const H = 220;
  if (rows.length === 0) return _emptyChartSvg(W, H, "No data for this window");

  const formattedVals = rows.map((r) => {
    const rawVal = Number(r?.[yKey] ?? 0);
    const val = Number.isFinite(rawVal) ? Math.max(0, rawVal) : 0;
    return formatMetricValue(val, format);
  });
  const maxValChars = Math.max(0, ...formattedVals.map((s) => s.length));
  const padL = 148;
  const padR = Math.max(62, Math.min(104, maxValChars * 7 + 16));
  const padT = 16;
  const padB = 16;
  const plotW = W - padL - padR;
  const maxVal = Math.max(...rows.map((r) => Math.max(0, Number(r?.[yKey] ?? 0))), 1);
  const slotH = Math.max(18, Math.min(28, Math.floor((H - padT - padB) / Math.max(rows.length, 1))));
  const effH = Math.max(H, padT + padB + rows.length * slotH);

  const svg = _svgEl("svg", {
    viewBox: `0 0 ${W} ${effH}`,
    role: "img",
    "aria-label": title || "Bar chart",
    class: "rep-chart-svg"
  });
  svg.style.cssText = "width:100%;height:auto;display:block;";

  rows.forEach((r, idx) => {
    const label = String(r?.[xKey] ?? "");
    const rawVal = Number(r?.[yKey] ?? 0);
    const val = Number.isFinite(rawVal) ? Math.max(0, rawVal) : 0;
    const y = padT + idx * slotH;
    const barH = Math.max(10, slotH - 7);
    const barW = Math.max(val > 0 ? 3 : 0, (val / maxVal) * plotW);

    const g = _svgEl("g");
    const tNode = _svgEl("title");
    const tipText = `${label}: ${formatMetricValue(val, format)}`;
    tNode.textContent = tipText;
    g.appendChild(tNode);

    const lbl = _svgEl("text", {
      x: padL - 8, y: y + barH / 2 + 1,
      "text-anchor": "end", "dominant-baseline": "middle",
      fill: "var(--muted)", "font-size": 10.5
    });
    lbl.textContent = _shortLabel(label, 24);
    g.appendChild(lbl);

    g.appendChild(_svgEl("rect", {
      x: padL, y, width: plotW, height: barH, rx: 3,
      fill: "var(--bg-subtle)"
    }));
    const rect = _svgEl("rect", {
      x: padL, y, width: barW.toFixed(1), height: barH, rx: 3,
      fill: CHART_PALETTE[idx % CHART_PALETTE.length]
    });
    g.appendChild(rect);

    const valTxt = _svgEl("text", {
      x: padL + plotW + 6, y: y + barH / 2 + 1,
      "text-anchor": "start", "dominant-baseline": "middle",
      fill: "var(--text)", "font-size": 10.5, "font-weight": 600
    });
    valTxt.textContent = formatMetricValue(val, format);
    g.appendChild(valTxt);

    _bindTooltip(g, tipText, handleTip);
    svg.appendChild(g);
  });
  return svg;
}

export function renderSvgLineChart(data, { xKey = "day", yKey = "total", title = "", format = "integer", handleTip = null } = {}) {
  const rows = Array.isArray(data) ? data : [];
  const W = 520;
  const H = 220;
  if (rows.length === 0) return _emptyChartSvg(W, H, "No trend points for this window");

  const padL = 52;
  const padR = 24;
  const padT = 18;
  const padB = 36;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const vals = rows.map((r) => {
    const n = Number(r?.[yKey] ?? 0);
    return Number.isFinite(n) ? Math.max(0, n) : 0;
  });
  const maxVal = Math.max(...vals, 1);

  const svg = _svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    role: "img",
    "aria-label": title || "Line chart",
    class: "rep-chart-svg"
  });
  svg.style.cssText = "width:100%;height:auto;display:block;";

  // Horizontal grid lines
  for (let i = 0; i <= 3; i += 1) {
    const y = padT + (plotH * i) / 3;
    const tickVal = maxVal * (1 - i / 3);
    svg.appendChild(_svgEl("line", {
      x1: padL, y1: y.toFixed(1), x2: W - padR, y2: y.toFixed(1),
      stroke: "var(--border)", "stroke-width": 1, "stroke-dasharray": i === 3 ? "" : "3 3"
    }));
    const t = _svgEl("text", {
      x: padL - 6, y: y.toFixed(1),
      "text-anchor": "end", "dominant-baseline": "middle",
      fill: "var(--muted)", "font-size": 10
    });
    t.textContent = formatMetricValue(Math.round(tickVal), format === "duration_ms" ? "duration_ms" : "integer");
    svg.appendChild(t);
  }

  const pts = rows.map((r, i) => {
    const x = rows.length === 1 ? padL + plotW / 2 : padL + (plotW * i) / (rows.length - 1);
    const y = padT + plotH - (vals[i] / maxVal) * plotH;
    return { x, y, label: String(r?.[xKey] ?? ""), val: vals[i] };
  });

  if (pts.length > 1) {
    const linePts = pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
    const areaPts = `${pts[0].x.toFixed(1)},${(padT + plotH).toFixed(1)} ${linePts} ${pts[pts.length - 1].x.toFixed(1)},${(padT + plotH).toFixed(1)}`;
    svg.appendChild(_svgEl("polygon", {
      points: areaPts, fill: "var(--accent)", opacity: "0.14"
    }));
    svg.appendChild(_svgEl("polyline", {
      points: linePts, fill: "none", stroke: "var(--accent)",
      "stroke-width": 2.2, "stroke-linejoin": "round", "stroke-linecap": "round"
    }));
  }

  const labelStep = Math.max(1, Math.ceil(pts.length / 6));
  pts.forEach((p, idx) => {
    const g = _svgEl("g");
    const tipText = `${p.label}: ${formatMetricValue(p.val, format)}`;
    const tNode = _svgEl("title");
    tNode.textContent = tipText;
    g.appendChild(tNode);
    g.appendChild(_svgEl("circle", {
      cx: p.x.toFixed(1), cy: p.y.toFixed(1), r: pts.length > 24 ? 3 : 4.2,
      fill: "var(--accent)", stroke: "var(--bg-surface)", "stroke-width": 1.5
    }));
    _bindTooltip(g, tipText, handleTip);
    svg.appendChild(g);

    const isFirst = idx === 0;
    const isLast = idx === pts.length - 1;
    const showInterior = !isFirst && !isLast && (idx % labelStep === 0)
      && (pts[pts.length - 1].x - p.x) >= 80
      && (p.x - pts[0].x) >= 80;
    if (isFirst || isLast || showInterior) {
      const anchor = pts.length === 1 ? "middle" : (isFirst ? "start" : (isLast ? "end" : "middle"));
      const xl = _svgEl("text", {
        x: p.x.toFixed(1), y: H - 12,
        "text-anchor": anchor, fill: "var(--muted)", "font-size": 9.5
      });
      xl.textContent = _shortLabel(p.label, 12);
      svg.appendChild(xl);
    }
  });
  return svg;
}

export function renderSvgDonutChart(data, { labelKey = "label", valueKey = "value", title = "", handleTip = null } = {}) {
  const rows = (Array.isArray(data) ? data : []).filter((r) => Number(r?.[valueKey] ?? 0) > 0);
  const W = 460;
  const H = 200;
  if (rows.length === 0) return _emptyChartSvg(W, H, "No distribution data");

  const total = rows.reduce((acc, r) => acc + Math.max(0, Number(r?.[valueKey] ?? 0)), 0);
  const cx = 96;
  const cy = 100;
  const radius = 64;
  const strokeW = 24;
  const circumference = 2 * Math.PI * radius;

  const svg = _svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    role: "img",
    "aria-label": title || "Donut chart",
    class: "rep-chart-svg"
  });
  svg.style.cssText = "width:100%;height:auto;display:block;";

  // Base ring
  svg.appendChild(_svgEl("circle", {
    cx, cy, r: radius, fill: "none", stroke: "var(--bg-subtle)", "stroke-width": strokeW
  }));

  let offset = 0;
  rows.forEach((r, idx) => {
    const val = Math.max(0, Number(r?.[valueKey] ?? 0));
    const frac = total > 0 ? val / total : 0;
    const segLen = frac * circumference;
    const label = String(r?.[labelKey] ?? "");
    const pctStr = formatSmartPercent(frac * 100);
    const tipText = `${label}: ${formatMetricValue(val, "integer")} (${pctStr})`;
    const color = CHART_PALETTE[idx % CHART_PALETTE.length];

    const g = _svgEl("g");
    const tNode = _svgEl("title");
    tNode.textContent = tipText;
    g.appendChild(tNode);
    g.appendChild(_svgEl("circle", {
      cx, cy, r: radius, fill: "none",
      stroke: color, "stroke-width": strokeW,
      "stroke-dasharray": `${segLen.toFixed(2)} ${circumference.toFixed(2)}`,
      "stroke-dashoffset": (-offset).toFixed(2),
      transform: `rotate(-90 ${cx} ${cy})`
    }));
    _bindTooltip(g, tipText, handleTip);
    svg.appendChild(g);
    offset += segLen;
  });

  // Center total label
  const totalTxt = _svgEl("text", {
    x: cx, y: cy - 4, "text-anchor": "middle", "dominant-baseline": "middle",
    fill: "var(--text)", "font-size": 16, "font-weight": 700
  });
  totalTxt.textContent = formatMetricValue(total, "integer");
  svg.appendChild(totalTxt);
  const subTxt = _svgEl("text", {
    x: cx, y: cy + 14, "text-anchor": "middle", "dominant-baseline": "middle",
    fill: "var(--muted)", "font-size": 9.5
  });
  subTxt.textContent = "TOTAL";
  svg.appendChild(subTxt);

  // Legend on right (includes raw formatted count + smart percent)
  rows.slice(0, 7).forEach((r, idx) => {
    const val = Math.max(0, Number(r?.[valueKey] ?? 0));
    const frac = total > 0 ? val / total : 0;
    const pctStr = formatSmartPercent(frac * 100);
    const ly = 30 + idx * 22;
    const color = CHART_PALETTE[idx % CHART_PALETTE.length];
    svg.appendChild(_svgEl("rect", {
      x: 186, y: ly - 5, width: 10, height: 10, rx: 2, fill: color
    }));
    const lTxt = _svgEl("text", {
      x: 202, y: ly + 1, "dominant-baseline": "middle", fill: "var(--text)", "font-size": 10.5
    });
    lTxt.textContent = `${_shortLabel(r?.[labelKey] ?? "", 14)} — ${formatMetricValue(val, "integer")} (${pctStr})`;
    svg.appendChild(lTxt);
  });
  return svg;
}

function _downloadBlob(filename, content, mimeType) {
  if (typeof Blob === "undefined" || typeof URL === "undefined" || typeof document === "undefined") return;
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = _el("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function createReportsViewerModule({ client, bus }) {
  let container = null;
  let reports = [];
  let searchText = "";
  let selectedClassPath = "";
  let paramValues = {};
  let reportResult = null;
  let loadingList = false;
  let loadingRun = false;
  let listError = "";
  let runError = "";
  let sortState = { key: "", type: "string", dir: "asc" };
  let runSeq = 0;
  let tooltipEl = null;
  let mobilePane = "master";

  function syncMobilePaneAttr() {
    const splitEl = container?.querySelector(".rep-split");
    if (splitEl) splitEl.dataset.mobilePane = mobilePane;
  }

  function getSelectedReport() {
    return reports.find((r) => r.class_path === selectedClassPath) || null;
  }

  function initParamsForReport(rep) {
    const next = {};
    const defs = Array.isArray(rep?.data?.parameters) ? rep.data.parameters : [];
    for (const p of defs) {
      if (!p || !p.name) continue;
      if (p.default !== undefined && p.default !== null) {
        next[p.name] = p.default;
      } else if (Array.isArray(p.options) && p.options.length > 0) {
        next[p.name] = p.options[0].value;
      } else if (p.type === "boolean") {
        next[p.name] = false;
      } else {
        next[p.name] = "";
      }
    }
    paramValues = next;
  }

  function handleTooltip(text, evt) {
    if (!tooltipEl) return;
    if (!text || !evt) {
      tooltipEl.style.display = "none";
      tooltipEl.textContent = "";
      return;
    }
    tooltipEl.textContent = text;
    tooltipEl.style.display = "block";
    tooltipEl.style.left = `${Math.max(8, (evt.clientX || 0) + 12)}px`;
    tooltipEl.style.top = `${Math.max(8, (evt.clientY || 0) - 28)}px`;
  }

  function renderRailList() {
    const listHost = container?.querySelector("#rep-rail-list");
    if (!listHost) return;
    const frag = document.createDocumentFragment();

    if (listError) {
      const err = _el("div", "", listError);
      err.style.cssText = "padding:10px;margin:8px;background:var(--status-danger-bg);border:1px solid var(--status-danger);border-radius:6px;color:var(--status-danger);font-size:0.73rem;";
      frag.appendChild(err);
      listHost.replaceChildren(frag);
      return;
    }
    if (loadingList && reports.length === 0) {
      const l = _el("div", "", "Loading reports...");
      l.style.cssText = "padding:14px;color:var(--muted);font-size:0.75rem;";
      frag.appendChild(l);
      listHost.replaceChildren(frag);
      return;
    }
    const q = searchText.trim().toLowerCase();
    const filtered = reports.filter((r) => {
      if (!q) return true;
      return `${r.title || ""} ${r.class_path || ""} ${r.domain || ""} ${r.description || ""}`.toLowerCase().includes(q);
    });
    if (filtered.length === 0) {
      const empty = _el("div", "", reports.length === 0 ? "No authorized reports available." : "No reports match filter.");
      empty.style.cssText = "padding:14px;color:var(--muted);font-size:0.75rem;";
      frag.appendChild(empty);
      listHost.replaceChildren(frag);
      return;
    }

    const grouped = new Map();
    for (const r of filtered) {
      const dom = String(r.domain || "other");
      if (!grouped.has(dom)) grouped.set(dom, []);
      grouped.get(dom).push(r);
    }

    for (const [dom, items] of grouped.entries()) {
      const grpHdr = _el("div", "sec-hdr", dom.toUpperCase());
      grpHdr.style.cssText = "padding:8px 10px 4px;font-size:0.65rem;font-weight:700;color:var(--muted);letter-spacing:0.05em;";
      frag.appendChild(grpHdr);

      for (const rep of items) {
        const active = rep.class_path === selectedClassPath;
        const row = _el("button", "rep-rail-item");
        row.type = "button";
        row.dataset.classPath = rep.class_path;
        row.style.cssText = `width:calc(100% - 12px);margin:2px 6px;padding:8px 10px;border-radius:6px;border:1px solid ${active ? "var(--accent)" : "transparent"};background:${active ? "var(--accent-subtle)" : "transparent"};color:var(--text);text-align:left;cursor:pointer;display:flex;flex-direction:column;gap:3px;`;

        const top = _el("div");
        top.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:6px;";
        const titleSpan = _el("span", "", rep.title || rep.class_path);
        titleSpan.style.cssText = `font-size:0.77rem;font-weight:${active ? "700" : "600"};color:${active ? "var(--accent)" : "var(--text)"};`;
        top.appendChild(titleSpan);
        if (rep.is_sealed === true) {
          top.appendChild(_pill("Sealed", { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "lock", title: rep.pack_id ? `Pack: ${rep.pack_id}` : "Sealed Pack Report" }));
        }
        row.appendChild(top);

        const cp = _el("code", "", rep.class_path);
        cp.style.cssText = "font-size:0.66rem;color:var(--muted);";
        row.appendChild(cp);

        row.addEventListener("click", () => {
          mobilePane = "detail";
          syncMobilePaneAttr();
          if (selectedClassPath === rep.class_path) return;
          selectedClassPath = rep.class_path;
          sortState = { key: "", type: "string", dir: "asc" };
          reportResult = null;
          runError = "";
          initParamsForReport(rep);
          renderRailList();
          renderMainPane();
          runSelectedReport();
        });
        frag.appendChild(row);
      }
    }
    listHost.replaceChildren(frag);
  }

  function renderMainPane() {
    const main = container?.querySelector("#rep-main-pane");
    if (!main) return;
    const frag = document.createDocumentFragment();
    const rep = getSelectedReport();

    if (!rep) {
      const hdr = _el("div", "flock-sticky-hdr flock-pane-hdr--detail");
      hdr.appendChild(_el("span", "flock-pane-hdr-label", "Select a report"));
      frag.appendChild(hdr);
      const empty = _el("div", "", loadingList ? "Loading authorized reports..." : "Choose a report from the left rail to run and inspect metrics.");
      empty.style.cssText = "padding:24px;color:var(--muted);font-size:0.8rem;";
      frag.appendChild(empty);
      main.replaceChildren(frag);
      return;
    }

    const layout = rep.data?.layout || {};
    const exportFormats = Array.isArray(rep.data?.export_formats) ? rep.data.export_formats : ["csv", "json"];
    const tableDef = layout.table || { rows_key: "rows", columns: [] };
    const rawRows = reportResult && tableDef.rows_key ? (reportResult[tableDef.rows_key] || []) : [];

    // Detail Header
    const hdr = _el("div", "flock-sticky-hdr flock-pane-hdr--detail");
    hdr.style.cssText = "margin:0;padding:8px 14px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;border-bottom:1px solid var(--border);background:var(--bg-panel);";
    const hLeft = _el("div");
    hLeft.style.cssText = "display:flex;flex-direction:column;gap:2px;flex:1 1 220px;min-width:0;";
    const tRow = _el("div");
    tRow.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
    tRow.appendChild(_iconBtn("arrow-left", "Reports", {
      className: "btn btn-sm btn-ghost rep-mobile-back-btn",
      title: "Back to reports list",
      handleClick: () => {
        mobilePane = "master";
        syncMobilePaneAttr();
      }
    }));
    const hIco = createSvgIcon("bar-chart-2", { size: 15 });
    if (hIco) tRow.appendChild(hIco);
    const repTitleEl = _el("span", "", rep.title || rep.class_path);
    repTitleEl.style.cssText = "font-size:0.88rem;font-weight:700;color:var(--text);";
    tRow.appendChild(repTitleEl);
    tRow.appendChild(_pill(rep.domain || "core", { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
    if (rep.is_sealed === true) {
      tRow.appendChild(_pill(rep.pack_id ? `Sealed: ${rep.pack_id}` : "Sealed", { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "lock" }));
    }
    hLeft.appendChild(tRow);
    if (rep.description) {
      const desc = _el("div", "", rep.description);
      desc.style.cssText = "font-size:0.72rem;color:var(--muted);word-break:break-word;";
      hLeft.appendChild(desc);
    }
    hdr.appendChild(hLeft);

    const actions = _el("div", "rep-actions");
    actions.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;flex-shrink:0;max-width:100%;";
    if (exportFormats.includes("csv")) {
      actions.appendChild(_iconBtn("download", "Export CSV", {
        className: "btn btn-sm btn-ghost rep-export-csv-btn",
        disabled: !reportResult || rawRows.length === 0,
        handleClick: () => {
          const csv = buildCsvText(tableDef.columns || [], rawRows);
          _downloadBlob(`${rep.class_path}.csv`, csv, "text/csv;charset=utf-8");
          showPortalToast(`Exported ${rep.class_path}.csv`);
        }
      }));
    }
    if (exportFormats.includes("json")) {
      actions.appendChild(_iconBtn("download", "Export JSON", {
        className: "btn btn-sm btn-ghost rep-export-json-btn",
        disabled: !reportResult,
        handleClick: () => {
          _downloadBlob(`${rep.class_path}.json`, JSON.stringify(reportResult, null, 2), "application/json");
          showPortalToast(`Exported ${rep.class_path}.json`);
        }
      }));
    }
    actions.appendChild(_iconBtn("printer", "Print", {
      className: "btn btn-sm btn-ghost rep-print-btn",
      disabled: !reportResult,
      handleClick: () => {
        if (typeof window !== "undefined" && typeof window.print === "function") window.print();
      }
    }));
    actions.appendChild(_iconBtn("refresh-cw", loadingRun ? "Running..." : "Run", {
      className: "btn btn-sm rep-run-btn",
      disabled: loadingRun,
      handleClick: () => runSelectedReport()
    }));
    hdr.appendChild(actions);
    frag.appendChild(hdr);

    // Body
    const body = _el("div", "rep-body");
    body.style.cssText = "display:flex;flex-direction:column;gap:12px;padding:12px 14px;overflow-y:auto;flex:1 1 auto;min-height:0;";

    // Filter Bar
    const paramDefs = Array.isArray(rep.data?.parameters) ? rep.data.parameters : [];
    if (paramDefs.length > 0) {
      const fBar = _el("div", "rep-filter-bar");
      fBar.style.cssText = "display:flex;align-items:flex-end;gap:10px;flex-wrap:wrap;padding:10px 12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;";
      for (const p of paramDefs) {
        if (!p || !p.name) continue;
        const field = _el("label");
        field.style.cssText = "display:flex;flex-direction:column;gap:4px;font-size:0.71rem;color:var(--muted);font-weight:600;";
        field.appendChild(_el("span", "", p.label || p.name));
        if (p.type === "select" || p.type === "time_range") {
          const sel = _el("select", "inp rep-param-input");
          sel.dataset.param = p.name;
          sel.style.cssText = "min-height:30px;height:auto;padding:4px 8px;line-height:1.35;font-size:0.75rem;min-width:140px;";
          for (const opt of Array.isArray(p.options) ? p.options : []) {
            const o = _el("option", "", opt.label ?? opt.value);
            o.value = String(opt.value ?? "");
            o.selected = String(paramValues[p.name] ?? "") === o.value;
            sel.appendChild(o);
          }
          sel.addEventListener("change", (e) => {
            paramValues[p.name] = e.target.value;
            runSelectedReport();
          });
          field.appendChild(sel);
        } else if (p.type === "boolean") {
          const chk = _el("input");
          chk.type = "checkbox";
          chk.dataset.param = p.name;
          chk.checked = Boolean(paramValues[p.name]);
          chk.addEventListener("change", (e) => {
            paramValues[p.name] = Boolean(e.target.checked);
            runSelectedReport();
          });
          field.appendChild(chk);
        } else {
          const inp = _el("input", "inp rep-param-input");
          inp.type = "text";
          inp.dataset.param = p.name;
          inp.value = String(paramValues[p.name] ?? "");
          inp.style.cssText = "min-height:30px;height:auto;padding:4px 8px;line-height:1.35;font-size:0.75rem;min-width:160px;";
          inp.addEventListener("input", (e) => {
            paramValues[p.name] = e.target.value;
          });
          inp.addEventListener("keydown", (e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              runSelectedReport();
            }
          });
          field.appendChild(inp);
        }
        fBar.appendChild(field);
      }
      if (reportResult?.generated_at) {
        const gen = _el("div", "", `Generated: ${reportResult.generated_at}`);
        gen.style.cssText = "margin-left:auto;font-size:0.69rem;color:var(--muted);";
        fBar.appendChild(gen);
      }
      body.appendChild(fBar);
    }

    if (runError) {
      const err = _el("div", "rep-error-banner");
      err.style.cssText = "display:flex;align-items:center;gap:8px;padding:9px 12px;background:var(--status-danger-bg);border:1px solid var(--status-danger);border-radius:7px;color:var(--status-danger);font-size:0.75rem;";
      err.appendChild(createSvgIcon("alert-triangle", { size: 14 }));
      err.appendChild(_el("span", "", runError));
      body.appendChild(err);
    }

    if (loadingRun && !reportResult) {
      const msg = _el("div", "", "Executing report query...");
      msg.style.cssText = "padding:24px;color:var(--muted);font-size:0.78rem;text-align:center;";
      body.appendChild(msg);
      frag.appendChild(body);
      main.replaceChildren(frag);
      return;
    }

    if (reportResult) {
      // KPI Strip
      const kpiDefs = Array.isArray(layout.kpis) ? layout.kpis : [];
      const kpisObj = reportResult.kpis || {};
      if (kpiDefs.length > 0) {
        const kpiGrid = _el("div", "rep-kpi-grid");
        for (const kd of kpiDefs) {
          const card = _el("div", "rep-kpi-card");
          card.style.cssText = "padding:10px 12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:3px;";
          const lbl = _el("div", "", kd.label || kd.key);
          lbl.style.cssText = "font-size:0.69rem;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:0.03em;";
          const val = _el("div", "", formatMetricValue(kpisObj[kd.key], kd.format));
          val.style.cssText = "font-size:1.2rem;font-weight:700;color:var(--text);font-variant-numeric:tabular-nums;";
          card.appendChild(lbl);
          card.appendChild(val);
          kpiGrid.appendChild(card);
        }
        body.appendChild(kpiGrid);
      }

      // Charts Grid
      const chartDefs = Array.isArray(layout.charts) ? layout.charts : [];
      const seriesObj = reportResult.series || {};
      if (chartDefs.length > 0) {
        const chartGrid = _el("div", "rep-chart-grid");
        for (const cd of chartDefs) {
          const card = _el("div", "rep-chart-card");
          card.style.cssText = "padding:12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:8px;";
          const ct = _el("div", "", cd.title || cd.id);
          ct.style.cssText = "font-size:0.79rem;font-weight:700;color:var(--text);";
          card.appendChild(ct);

          const cRows = seriesObj[cd.series_key] || [];
          let svgNode = null;
          if (cd.type === "bar") {
            svgNode = renderSvgBarChart(cRows, { xKey: cd.x_key || "label", yKey: cd.y_key || "value", title: cd.title, format: cd.format || "integer", handleTip: handleTooltip });
          } else if (cd.type === "donut") {
            svgNode = renderSvgDonutChart(cRows, { labelKey: cd.label_key || "label", valueKey: cd.value_key || "value", title: cd.title, handleTip: handleTooltip });
          } else {
            svgNode = renderSvgLineChart(cRows, { xKey: cd.x_key || "day", yKey: cd.y_key || "value", title: cd.title, format: cd.format || "integer", handleTip: handleTooltip });
          }
          if (svgNode) card.appendChild(svgNode);
          chartGrid.appendChild(card);
        }
        body.appendChild(chartGrid);
      }

      // Sortable Data Table
      const cols = Array.isArray(tableDef.columns) ? tableDef.columns : [];
      if (cols.length > 0) {
        const tblCard = _el("div", "rep-table-card");
        tblCard.style.cssText = "padding:12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:8px;";
        const tHdr = _el("div");
        tHdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;";
        const tTitle = _el("div", "", tableDef.title || "Report Details");
        tTitle.style.cssText = "font-size:0.79rem;font-weight:700;color:var(--text);";
        tHdr.appendChild(tTitle);
        tHdr.appendChild(_pill(`${rawRows.length} rows`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
        tblCard.appendChild(tHdr);

        const sortedRows = sortState.key ? sortReportRows(rawRows, sortState.key, sortState.type, sortState.dir) : rawRows;
        const tblWrap = _el("div", "rep-table-wrap");
        const tbl = _el("table", "data-table");
        const thead = _el("thead");
        const htr = _el("tr");
        for (const col of cols) {
          const th = _el("th");
          th.style.cssText = "cursor:pointer;user-select:none;white-space:nowrap;";
          const indicator = sortState.key === col.key ? (sortState.dir === "asc" ? " ▲" : " ▼") : "";
          th.textContent = `${col.label || col.key}${indicator}`;
          th.addEventListener("click", () => {
            if (sortState.key === col.key) {
              sortState = { key: col.key, type: col.type || "string", dir: sortState.dir === "asc" ? "desc" : "asc" };
            } else {
              sortState = { key: col.key, type: col.type || "string", dir: "asc" };
            }
            renderMainPane();
          });
          htr.appendChild(th);
        }
        thead.appendChild(htr);
        tbl.appendChild(thead);

        const tbody = _el("tbody");
        if (sortedRows.length === 0) {
          const tr = _el("tr");
          const td = _el("td", "", "No rows returned for the selected filters.");
          td.colSpan = cols.length;
          td.style.cssText = "text-align:center;color:var(--muted);padding:16px;";
          tr.appendChild(td);
          tbody.appendChild(tr);
        } else {
          for (const row of sortedRows) {
            const tr = _el("tr");
            for (const col of cols) {
              const td = _el("td", "", formatMetricValue(row?.[col.key], col.type));
              if (["integer", "number", "percent", "duration_ms"].includes(String(col.type || "").toLowerCase())) {
                td.style.fontVariantNumeric = "tabular-nums";
              }
              tr.appendChild(td);
            }
            tbody.appendChild(tr);
          }
        }
        tbl.appendChild(tbody);
        tblWrap.appendChild(tbl);
        tblCard.appendChild(tblWrap);
        body.appendChild(tblCard);
      }
    }

    frag.appendChild(body);
    main.replaceChildren(frag);
  }

  async function runSelectedReport() {
    const rep = getSelectedReport();
    if (!rep) return;
    const wfPath = String(rep.data?.data_workflow || "").trim();
    if (!wfPath) {
      runError = "Report is missing required data_workflow definition.";
      renderMainPane();
      return;
    }
    const seq = ++runSeq;
    loadingRun = true;
    runError = "";
    renderMainPane();
    try {
      const route = wfPath.replaceAll(".", "/");
      const resp = await client.call(route, { ...paramValues });
      const out = unwrapClientOrThrow(client, resp);
      if (seq !== runSeq) return;
      reportResult = out || {};
    } catch (err) {
      if (seq !== runSeq) return;
      runError = err?.message || `Failed executing report workflow ${wfPath}.`;
      showPortalToast(runError, true);
    } finally {
      if (seq === runSeq) {
        loadingRun = false;
        renderMainPane();
      }
    }
  }

  async function loadReportList() {
    if (loadingList) return;
    loadingList = true;
    listError = "";
    renderRailList();
    try {
      const resp = await client.call("system/report/list", {});
      const out = unwrapClientOrThrow(client, resp) || {};
      reports = Array.isArray(out.reports) ? out.reports : [];
      if (!selectedClassPath || !reports.some((r) => r.class_path === selectedClassPath)) {
        const first = reports[0] || null;
        selectedClassPath = first ? first.class_path : "";
        mobilePane = first ? "detail" : "master";
        reportResult = null;
        if (first) initParamsForReport(first);
      }
      syncMobilePaneAttr();
    } catch (err) {
      listError = err?.message || "Failed loading available reports.";
      showPortalToast(listError, true);
    } finally {
      loadingList = false;
      renderRailList();
      renderMainPane();
      if (selectedClassPath && !reportResult && !runError) {
        runSelectedReport();
      }
    }
  }

  function renderShell() {
    if (!container) return;
    const root = _el("div", "rep-shell");
    root.style.cssText = "display:flex;flex-direction:column;height:100%;min-height:0;overflow:hidden;";

    const wsHdr = _el("div", "flock-sticky-hdr flock-ws-only-hdr");
    wsHdr.style.cssText = "margin:0;top:0;padding:10px 14px;background:var(--bg-panel);";
    const t = _el("div");
    t.style.cssText = "font-size:0.88rem;font-weight:700;display:flex;align-items:center;gap:6px;";
    t.appendChild(createSvgIcon("bar-chart-2", { size: 15 }));
    t.appendChild(_el("span", "", "Reports"));
    wsHdr.appendChild(t);
    root.appendChild(wsHdr);

    const split = _el("div", "rep-split");
    split.dataset.mobilePane = mobilePane;

    // Left Rail
    const rail = _el("aside", "rep-rail");
    const railHdr = _el("div", "flock-sticky-hdr flock-pane-hdr--rail");
    railHdr.style.cssText = "margin:0;padding:8px 10px;display:flex;align-items:center;justify-content:space-between;gap:6px;border-bottom:1px solid var(--border);";
    const railLbl = _el("span", "flock-pane-hdr-label");
    railLbl.style.cssText = "display:inline-flex;align-items:center;gap:5px;";
    railLbl.appendChild(createSvgIcon("bar-chart-2", { size: 13 }));
    railLbl.appendChild(_el("span", "", "REPORTS"));
    railHdr.appendChild(railLbl);
    railHdr.appendChild(_iconBtn("refresh-cw", "", {
      className: "btn btn-sm btn-ghost rep-refresh-list-btn",
      title: "Refresh reports list",
      handleClick: () => loadReportList()
    }));
    rail.appendChild(railHdr);

    const searchWrap = _el("div");
    searchWrap.style.cssText = "padding:8px;border-bottom:1px solid var(--border-subtle);";
    const searchInp = _el("input", "inp rep-rail-search");
    searchInp.type = "search";
    searchInp.placeholder = "Filter reports...";
    searchInp.style.cssText = "width:100%;height:27px;font-size:0.74rem;";
    searchInp.addEventListener("input", (e) => {
      searchText = e.target.value;
      renderRailList();
    });
    searchWrap.appendChild(searchInp);
    rail.appendChild(searchWrap);

    const railList = _el("div");
    railList.id = "rep-rail-list";
    railList.style.cssText = "flex:1 1 auto;overflow-y:auto;padding:4px 0;";
    rail.appendChild(railList);

    // Main Pane
    const main = _el("section", "rep-main");
    main.id = "rep-main-pane";

    // Tooltip
    tooltipEl = _el("div", "rep-svg-tooltip");
    tooltipEl.style.cssText = "display:none;position:fixed;z-index:10050;pointer-events:none;padding:4px 8px;border-radius:5px;background:var(--bg-panel);border:1px solid var(--border-strong);color:var(--text);font-size:0.71rem;font-weight:600;box-shadow:var(--shadow-md);white-space:nowrap;";

    split.appendChild(rail);
    split.appendChild(main);
    root.appendChild(split);
    root.appendChild(tooltipEl);
    container.replaceChildren(root);
  }

  let catalogRefreshOff = null;
  return {
    mount(el) {
      container = el;
      renderShell();
      renderRailList();
      renderMainPane();
      if (bus && typeof bus.on === "function") {
        catalogRefreshOff = bus.on("workflow:catalog:refresh", () => loadReportList());
      }
      loadReportList();
    },
    unmount() {
      runSeq += 1;
      if (typeof catalogRefreshOff === "function") {
        try { catalogRefreshOff(); } catch (_) {}
      }
      catalogRefreshOff = null;
      tooltipEl = null;
      container = null;
    }
  };
}
