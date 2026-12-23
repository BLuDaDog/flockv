// SPDX-License-Identifier: Apache-2.0
// ui.system.class_explorer — Interactive Graph & LCA Navigator + Virtual-Schema Query Builder + Cytoscape Visualizer
//   🌳 Graph Hierarchy : instance -> domain -> class/portal -> leaf nodes (parent_class_path), with semantic
//                        (LCA) edges such as `household --[chore]--> household.laundry` badged under their source.
//   🗂️ By Kind & Schema : catalog_nodes virtual schemas (kind / entity domain) + ⚡ physical runtime tables.
//   🕸️ Cytoscape Graph  : Interactive 2D topological graph viewport with dynamic kind chips, domain filter, 2-hop ego, and layouts.
//   Inspector drawer    : lineage, in/out catalog_edges, live data fields (server-redacted for non-admins),
//                         🔒 Lock/Unlock toggle, ✏️ Edit modal with ⤢ Expand JSON, 🗑️ Delete with guards,
//                         📋 Copy SQL SELECT / 📋 Copy SQL Upsert / 📋 Copy Graph Call.
// Backed by declarative workflows: system.class.explore, system.database.schema, system.graph.get, system.class.save, system.class.delete, system.class.edge_save, system.class.edge_delete.

import {
  escapeHtml,
  showPortalToast,
  unwrapClientOrThrow,
  unwrapEdgeMutation,
  unwrapEdgeResult
} from "../crypto_edge.js?v=1796500060";
import {
  buildGraphCallStep,
  buildRuntimeTableSelectSql,
  buildSelectSql,
  buildUpsertSql,
  jsonTypeOf,
  schemaFromNode,
  schemaKey,
  schemaLabel
} from "../graph_sql_snippets.js?v=1796500060";
import { openLargeTextEditorModal } from "./wf_inspector_monitors.js?v=1796500060";
import {
  buildInferenceTargetGroups,
  buildInferenceTargetOptionsHtml,
  isInferenceRoutingSetting
} from "./cognition_workpools.js?v=1796500060";
import {
  attachUniversalExpandButton,
  createPackSealBadgeEl,
  isPackNodeSealed,
  uiConfirm,
  uiToast
} from "../ui_chrome.js?v=1796500060";
import { createSvgIcon, hydrateSvgIcons, iconSpanHtml, SVG_ICON_PATHS } from "../svg_icons.js?v=1796500060";

export { unwrapEdgeMutation, unwrapEdgeResult };

const KIND_ICONS = {
  instance: "🦅", domain: "🌐", class: "📁", portal: "🚪", workflow: "⚙️", entity: "📦", setting: "🎚️", mode: "🎛️", persona: "🤖",
  user: "🧑", role: "🛡️", cognitive_engine: "⚡", cognitive_profile: "🧠", workpool: "🔀", skill: "🛠️", room: "💬", artifact: "🗂️", context_anchor: "📌",
  ui_module: "🧩", surface: "🔌", substrate: "🧱", worker: "🔧", endpoint: "🔌", report: "📊"
};
const KIND_SVG_ICONS = {
  instance: "network",
  domain: "globe",
  class: "folder",
  portal: "external-link",
  workflow: "git-branch",
  entity: "box",
  setting: "sliders",
  mode: "activity",
  persona: "sparkles",
  user: "user",
  role: "shield",
  cognitive_engine: "zap",
  cognitive_profile: "cpu",
  workpool: "shuffle",
  skill: "wrench",
  room: "message-square",
  artifact: "layers",
  context_anchor: "pin",
  ui_module: "layout-grid",
  surface: "plug",
  substrate: "database",
  worker: "server",
  endpoint: "plug",
  report: "bar-chart-2"
};
function kindIconHtml(kind, size = 12) {
  return iconSpanHtml(KIND_SVG_ICONS[kind] || "box", { size });
}
function isRegisteredSvgIconName(raw) {
  const name = String(raw ?? "").trim();
  return Boolean(name) && Object.prototype.hasOwnProperty.call(SVG_ICON_PATHS, name);
}
// Renders `data.icon`: registered monochrome SVG names hydrate to inline SVG, anything else (emoji) stays text.
function customIconHtml(rawIcon, size = 12) {
  const name = String(rawIcon ?? "").trim();
  if (isRegisteredSvgIconName(name)) return iconSpanHtml(name, { size });
  return `<span>${escapeHtml(name)}</span>`;
}
function readCssToken(name, fallbackHex) {
  try {
    if (typeof document !== "undefined" && typeof getComputedStyle === "function" && document.documentElement) {
      const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
      if (val) return val;
    }
  } catch { /* SSR / headless mock fallback */ }
  return fallbackHex;
}
const KIND_ORDER = ["domain", "class", "portal", "workflow", "report", "entity", "setting", "mode", "persona", "user", "role", "cognitive_engine", "cognitive_profile", "workpool", "skill", "room", "artifact", "context_anchor", "ui_module", "surface", "substrate", "worker", "endpoint"];

export function getStarterDataTemplate(kind, nodesSource = null) {
  const k = String(kind || "").trim().toLowerCase();
  const key = `system.default.${k}`;
  let node = null;
  if (nodesSource instanceof Map) {
    node = nodesSource.get(key) || null;
  } else if (Array.isArray(nodesSource)) {
    node = nodesSource.find(n => n?.class_path === key) || null;
  }
  const tpl = node && node.data && typeof node.data === "object" && !Array.isArray(node.data)
    ? node.data
    : (k === "setting"
        ? { value_type: "string", value: "example_value", description: "Human-readable explanation of this domain setting." }
        : (k === "mode"
            ? { label: "Custom Mode", icon: "🎛️", is_baseline: false, description: "Holistic operating mode with relational overrides.", auto_schedule: null }
            : {}));
  return JSON.stringify(tpl, null, 2);
}

export function coerceSettingInputValue(row, rawValue) {
  const vtype = String(row?.value_type || row?.data?.value_type || "string").toLowerCase();
  const allowed = Array.isArray(row?.allowed_values) ? row.allowed_values : (Array.isArray(row?.data?.allowed_values) ? row.data.allowed_values : null);
  const cp = String(row?.class_path || "");
  if (allowed && allowed.length > 0 && typeof rawValue === "number") {
    return allowed[rawValue];
  }
  if (vtype === "boolean") {
    if (typeof rawValue === "boolean") return rawValue;
    const s = String(rawValue ?? "").trim().toLowerCase();
    if (s === "true") return true;
    if (s === "false") return false;
    throw new Error(`${cp}: Expected boolean true/false.`);
  }
  if (vtype === "integer") {
    const s = String(rawValue ?? "").trim();
    if (!/^-?\d+$/.test(s)) throw new Error(`${cp}: Expected integer value.`);
    const n = Number.parseInt(s, 10);
    if (row?.min !== undefined && row?.min !== null && n < Number(row.min)) throw new Error(`${cp}: Must be >= ${row.min}.`);
    if (row?.max !== undefined && row?.max !== null && n > Number(row.max)) throw new Error(`${cp}: Must be <= ${row.max}.`);
    return n;
  }
  if (vtype === "number") {
    const s = String(rawValue ?? "").trim();
    if (!s || Number.isNaN(Number(s))) throw new Error(`${cp}: Expected numeric value.`);
    const n = Number(s);
    if (row?.min !== undefined && row?.min !== null && n < Number(row.min)) throw new Error(`${cp}: Must be >= ${row.min}.`);
    if (row?.max !== undefined && row?.max !== null && n > Number(row.max)) throw new Error(`${cp}: Must be <= ${row.max}.`);
    return n;
  }
  if (vtype === "json") {
    let parsed = rawValue;
    if (typeof rawValue === "string") {
      try { parsed = JSON.parse(rawValue); } catch (e) { throw new Error(`${cp}: Invalid JSON (${e.message}).`); }
    }
    if (!parsed || typeof parsed !== "object") throw new Error(`${cp}: Expected JSON object or array.`);
    return parsed;
  }
  const sVal = String(rawValue ?? "");
  if (!sVal.trim()) throw new Error(`${cp}: Setting value must be non-empty.`);
  return sVal;
}

export function buildBulkSettingsDiff(settingRows = [], editedValues = {}) {
  const updates = [];
  const errors = [];
  for (const row of settingRows) {
    if (!row || row.is_locked || !row.class_path) continue;
    if (!Object.prototype.hasOwnProperty.call(editedValues, row.class_path)) continue;
    try {
      const nextVal = coerceSettingInputValue(row, editedValues[row.class_path]);
      if (JSON.stringify(nextVal) !== JSON.stringify(row.value)) {
        updates.push({ class_path: row.class_path, value: nextVal });
      }
    } catch (err) {
      errors.push(err?.message || String(err));
    }
  }
  return { updates, errors };
}

const MODE_SLUG_RE = /^[a-z][a-z0-9_]{1,47}$/;

export function buildHolisticModeSavePayload({
  slug,
  label,
  icon,
  description,
  enabled,
  is_baseline = false,
  auto_schedule_enabled = false,
  start_hour,
  end_hour,
  priority,
  yield_on_interactive,
  overrides = []
} = {}) {
  const rawSlug = String(slug ?? "").trim().toLowerCase();
  const normSlug = rawSlug.startsWith("system.mode.") ? rawSlug.slice(12) : rawSlug;
  if (!normSlug || !MODE_SLUG_RE.test(normSlug) || normSlug === "default" || normSlug === "mode") {
    throw new Error("Mode slug must match ^[a-z][a-z0-9_]{1,47}$ and cannot be 'default' or 'mode'.");
  }
  const cleanLabel = String(label ?? "").trim();
  const cleanIcon = String(icon ?? "").trim();
  const cleanDesc = String(description ?? "").trim();
  if (!cleanLabel) throw new Error("Mode label is required.");
  if (!cleanIcon) throw new Error("Mode icon is required.");
  if (typeof enabled !== "boolean") throw new Error("Explicit boolean enabled flag is required.");

  let autoSchedule = null;
  if (!is_baseline && auto_schedule_enabled) {
    const parseIntStrict = (val, name, lo, hi) => {
      if (val === "" || val === null || val === undefined || typeof val === "boolean") {
        throw new Error(`auto_schedule.${name} integer (${lo}..${hi}) is required.`);
      }
      const n = typeof val === "number" ? val : (Number.isInteger(Number(val)) && /^-?\d+$/.test(String(val).trim()) ? Number.parseInt(String(val).trim(), 10) : NaN);
      if (!Number.isInteger(n) || n < lo || n > hi) {
        throw new Error(`auto_schedule.${name} must be an integer between ${lo} and ${hi}.`);
      }
      return n;
    };
    if (typeof yield_on_interactive !== "boolean") {
      throw new Error("auto_schedule.yield_on_interactive explicit boolean is required.");
    }
    autoSchedule = {
      start_hour: parseIntStrict(start_hour, "start_hour", 0, 23),
      end_hour: parseIntStrict(end_hour, "end_hour", 0, 23),
      priority: parseIntStrict(priority, "priority", -1000, 1000),
      yield_on_interactive
    };
  }

  if (!Array.isArray(overrides)) throw new Error("overrides must be an array.");
  const seenPairs = new Set();
  const cleanedOverrides = [];
  for (const ov of overrides) {
    if (!ov || typeof ov !== "object" || Array.isArray(ov)) {
      throw new Error("Each override entry must be a JSON object.");
    }
    const targetCp = String(ov.target_class_path ?? "").trim();
    const fieldName = String(ov.field_name ?? "").trim().toLowerCase();
    if (!targetCp) throw new Error("Override target_class_path is required.");
    if (!fieldName) throw new Error(`Override on '${targetCp}' requires field_name.`);
    if (ov.override_value === undefined) {
      throw new Error(`Override '${targetCp}.${fieldName}' requires explicit override_value.`);
    }
    const pairKey = `${targetCp}|${fieldName}`;
    if (seenPairs.has(pairKey)) {
      throw new Error(`Duplicate override for '${targetCp}.${fieldName}'.`);
    }
    seenPairs.add(pairKey);
    cleanedOverrides.push({
      target_class_path: targetCp,
      field_name: fieldName,
      override_value: ov.override_value
    });
  }

  return {
    slug: normSlug,
    label: cleanLabel,
    icon: cleanIcon,
    description: cleanDesc,
    enabled,
    auto_schedule: autoSchedule,
    overrides: cleanedOverrides
  };
}

function appendInferenceTargetOptgroupsDom(selectEl, workpools, profiles, selectedValue) {
  const groups = buildInferenceTargetGroups(workpools, profiles, selectedValue);
  if (groups.emptyOption) {
    const opt = document.createElement("option");
    opt.value = groups.emptyOption.value;
    opt.textContent = groups.emptyOption.label;
    opt.selected = Boolean(groups.emptyOption.selected);
    selectEl.appendChild(opt);
  }
  if (groups.workpoolOptions.length > 0) {
    const og = document.createElement("optgroup");
    og.label = "🔀 Cognitive Workpools";
    for (const o of groups.workpoolOptions) {
      const opt = document.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label;
      opt.selected = Boolean(o.selected);
      og.appendChild(opt);
    }
    selectEl.appendChild(og);
  }
  if (groups.profileOptions.length > 0) {
    const og = document.createElement("optgroup");
    og.label = "🧠 Direct Cognitive Profiles (Pinned)";
    for (const o of groups.profileOptions) {
      const opt = document.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label;
      opt.selected = Boolean(o.selected);
      og.appendChild(opt);
    }
    selectEl.appendChild(og);
  }
  if (groups.fallbackOption) {
    const og = document.createElement("optgroup");
    og.label = "⚠️ Current / Custom Value";
    const opt = document.createElement("option");
    opt.value = groups.fallbackOption.value;
    opt.textContent = groups.fallbackOption.label;
    opt.selected = true;
    og.appendChild(opt);
    selectEl.appendChild(og);
  }
}

export function mountHolisticModeEditor(hostEl, {
  node,
  data = {},
  modeStatus = null,
  modeLoadError = "",
  isAdmin = false,
  cxWorkpools = [],
  cxProfiles = [],
  client,
  onSaved,
  onToast
} = {}) {
  if (!hostEl || typeof document === "undefined") return;
  hostEl.replaceChildren();

  const mkEl = (tag, styleText, text) => {
    const el = document.createElement(tag);
    if (styleText) el.style.cssText = styleText;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  };
  const inputStyle = "width:100%;padding:4px 6px;font-size:0.71rem;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;";
  const monoInputStyle = "width:100%;padding:4px 6px;font-family:monospace;font-size:0.71rem;background:var(--bg-input);color:var(--status-success);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;";

  const canEditMode = Boolean(isAdmin && node && !node.is_locked);
  const isBaseline = Boolean(data.is_baseline);
  const sched = data.auto_schedule && typeof data.auto_schedule === "object" && !Array.isArray(data.auto_schedule)
    ? data.auto_schedule
    : null;

  const hdr = mkEl("div", "margin:0;top:0;padding:8px 12px;background:var(--bg-panel);", "");
  hdr.className = "cx-sec flock-sticky-hdr";
  const hdrTitle = mkEl("span", "display:inline-flex;align-items:center;gap:5px;");
  hdrTitle.appendChild(createSvgIcon("sliders", { size: 12 }));
  hdrTitle.appendChild(document.createTextNode(`HOLISTIC OPERATING MODE${isBaseline ? " (BASELINE)" : ""}`));
  hdr.appendChild(hdrTitle);
  if (canEditMode) {
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "cx-hm-save";
    saveBtn.className = "pnl-btn";
    saveBtn.style.cssText = "font-size:0.68rem;padding:2px 10px;background:var(--accent);border-color:var(--accent-border);color:var(--text-inverse);font-weight:700;display:inline-flex;align-items:center;gap:4px;";
    saveBtn.appendChild(createSvgIcon("save", { size: 11 }));
    saveBtn.appendChild(document.createTextNode("Save Mode"));
    hdr.appendChild(saveBtn);
  } else {
    const roSpan = mkEl("span", "color:var(--muted);font-size:0.68rem;display:inline-flex;align-items:center;gap:4px;");
    if (node?.is_locked) {
      roSpan.appendChild(createSvgIcon("lock", { size: 11 }));
      roSpan.appendChild(document.createTextNode("Locked"));
    } else {
      roSpan.textContent = "Read-only";
    }
    hdr.appendChild(roSpan);
  }
  hostEl.appendChild(hdr);

  if (modeLoadError) {
    const errDiv = mkEl("div", "margin:6px 0;display:flex;align-items:center;gap:5px;");
    errDiv.className = "cx-err";
    errDiv.appendChild(createSvgIcon("alert-triangle", { size: 12 }));
    errDiv.appendChild(document.createTextNode(`Failed loading mode overrides: ${modeLoadError}`));
    hostEl.appendChild(errDiv);
  }

  const card = mkEl("div", "background:var(--accent-soft);border:1px solid var(--accent-border);border-radius:6px;padding:8px;margin-bottom:8px;display:flex;flex-direction:column;gap:8px;");

  // Metadata row
  const metaRow = mkEl("div", "display:grid;grid-template-columns:1fr 90px auto;gap:8px;align-items:end;");
  const lblWrap = mkEl("label", "font-size:0.71rem;display:flex;flex-direction:column;gap:2px;");
  lblWrap.appendChild(mkEl("b", "", "label"));
  const labelInp = document.createElement("input");
  labelInp.id = "cx-hm-label";
  labelInp.type = "text";
  labelInp.value = String(data.label || node?.title || "");
  labelInp.style.cssText = inputStyle;
  labelInp.disabled = !canEditMode;
  lblWrap.appendChild(labelInp);

  const iconWrap = mkEl("label", "font-size:0.71rem;display:flex;flex-direction:column;gap:2px;");
  iconWrap.appendChild(mkEl("b", "", "icon"));
  const iconInp = document.createElement("input");
  iconInp.id = "cx-hm-icon";
  iconInp.type = "text";
  iconInp.value = String(data.icon || "🎛️");
  iconInp.style.cssText = inputStyle;
  iconInp.disabled = !canEditMode;
  iconWrap.appendChild(iconInp);

  const enWrap = mkEl("label", "font-size:0.71rem;display:flex;align-items:center;gap:4px;padding-bottom:4px;");
  const enabledChk = document.createElement("input");
  enabledChk.id = "cx-hm-enabled";
  enabledChk.type = "checkbox";
  enabledChk.checked = node?.enabled !== false;
  enabledChk.disabled = !canEditMode || isBaseline;
  if (isBaseline) enabledChk.title = "Baseline mode must stay enabled";
  enWrap.appendChild(enabledChk);
  enWrap.appendChild(document.createTextNode("Enabled"));

  metaRow.append(lblWrap, iconWrap, enWrap);
  card.appendChild(metaRow);

  const descWrap = mkEl("label", "font-size:0.71rem;display:flex;flex-direction:column;gap:2px;");
  descWrap.appendChild(mkEl("b", "", "description"));
  const descInp = document.createElement("input");
  descInp.id = "cx-hm-desc";
  descInp.type = "text";
  descInp.value = String(data.description || node?.description || "");
  descInp.style.cssText = inputStyle;
  descInp.disabled = !canEditMode;
  descWrap.appendChild(descInp);
  card.appendChild(descWrap);

  // Auto-schedule controls
  const schedCard = mkEl("div", "border:1px solid var(--border);border-radius:5px;padding:6px 8px;background:var(--bg-panel);display:flex;flex-direction:column;gap:6px;");
  let schedEnChk = null;
  let startHourInp = null;
  let endHourInp = null;
  let prioInp = null;
  let yieldChk = null;
  if (isBaseline) {
    schedCard.appendChild(mkEl("div", "font-size:0.7rem;color:var(--muted);", "Baseline fallback mode (auto_schedule: null when active outside scheduled windows)."));
  } else {
    const schedHdr = mkEl("div", "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;");
    const schedLbl = mkEl("label", "font-size:0.71rem;font-weight:700;display:flex;align-items:center;gap:5px;");
    schedEnChk = document.createElement("input");
    schedEnChk.id = "cx-hm-sched-enabled";
    schedEnChk.type = "checkbox";
    schedEnChk.checked = Boolean(sched);
    schedEnChk.disabled = !canEditMode;
    schedLbl.appendChild(schedEnChk);
    schedLbl.appendChild(document.createTextNode("Auto Schedule"));
    schedHdr.appendChild(schedLbl);
    schedCard.appendChild(schedHdr);

    const schedGrid = mkEl("div", "display:grid;grid-template-columns:repeat(3,1fr) auto;gap:6px;align-items:end;");
    const mkNumField = (id, lblText, val, min, max) => {
      const wrap = mkEl("label", "font-size:0.68rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);");
      wrap.appendChild(mkEl("span", "", lblText));
      const inp = document.createElement("input");
      inp.id = id;
      inp.type = "number";
      inp.step = "1";
      inp.min = String(min);
      inp.max = String(max);
      inp.value = String(val);
      inp.style.cssText = monoInputStyle;
      wrap.appendChild(inp);
      return { wrap, inp };
    };
    const fStart = mkNumField("cx-hm-start-hour", "Start Hour (0-23)", sched ? Number(sched.start_hour ?? 0) : 0, 0, 23);
    const fEnd = mkNumField("cx-hm-end-hour", "End Hour (0-23)", sched ? Number(sched.end_hour ?? 6) : 6, 0, 23);
    const fPrio = mkNumField("cx-hm-priority", "Priority", sched ? Number(sched.priority ?? 10) : 10, -1000, 1000);
    startHourInp = fStart.inp;
    endHourInp = fEnd.inp;
    prioInp = fPrio.inp;

    const yWrap = mkEl("label", "font-size:0.68rem;display:flex;align-items:center;gap:4px;padding-bottom:4px;");
    yieldChk = document.createElement("input");
    yieldChk.id = "cx-hm-yield";
    yieldChk.type = "checkbox";
    yieldChk.checked = Boolean(sched?.yield_on_interactive);
    yWrap.appendChild(yieldChk);
    yWrap.appendChild(document.createTextNode("Yield Interactive"));

    const syncSchedInputs = () => {
      const dis = !canEditMode || !schedEnChk.checked;
      startHourInp.disabled = dis;
      endHourInp.disabled = dis;
      prioInp.disabled = dis;
      yieldChk.disabled = dis;
    };
    schedEnChk.addEventListener("change", syncSchedInputs);
    syncSchedInputs();
    schedGrid.append(fStart.wrap, fEnd.wrap, fPrio.wrap, yWrap);
    schedCard.appendChild(schedGrid);
  }
  card.appendChild(schedCard);

  // Sparse Relational Overrides Catalog & State
  const tgtCatalog = modeStatus?.override_targets && typeof modeStatus.override_targets === "object"
    ? modeStatus.override_targets
    : {};
  const settingsList = Array.isArray(tgtCatalog.settings) ? tgtCatalog.settings : [];
  const workflowsList = Array.isArray(tgtCatalog.workflows) ? tgtCatalog.workflows : [];
  const workpoolsList = Array.isArray(tgtCatalog.workpools) ? tgtCatalog.workpools : [];
  const personasList = Array.isArray(tgtCatalog.personas) ? tgtCatalog.personas : [];
  const enginesList = Array.isArray(tgtCatalog.cognitive_engines) ? tgtCatalog.cognitive_engines : [];
  const profilesList = Array.isArray(tgtCatalog.profiles) ? tgtCatalog.profiles : cxProfiles;

  const targetIndex = new Map();
  for (const s of settingsList) targetIndex.set(`setting|${s.class_path}`, s);
  for (const w of workflowsList) targetIndex.set(`workflow|${w.class_path}`, w);
  for (const wp of workpoolsList) targetIndex.set(`workpool|${wp.class_path}`, wp);
  for (const p of personasList) targetIndex.set(`persona|${p.class_path}`, p);
  for (const e of enginesList) targetIndex.set(`cognitive_engine|${e.class_path}`, e);

  const availMode = Array.isArray(modeStatus?.available_modes)
    ? modeStatus.available_modes.find(m => m && m.class_path === node?.class_path)
    : null;
  const rawInitialOvs = Array.isArray(availMode?.overrides)
    ? availMode.overrides
    : (Array.isArray(modeStatus?.overrides)
        ? modeStatus.overrides.filter(o => o && o.mode_class_path === node?.class_path)
        : []);

  const draftOverrides = rawInitialOvs.map(o => ({
    target_class_path: String(o.target_class_path || ""),
    target_kind: String(o.target_kind || ""),
    field_name: String(o.field_name || ""),
    override_value: o.override_value,
    baseline_value: o.baseline_value
  }));

  const ovHdrRow = mkEl("div", "display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;");
  const ovTitle = mkEl("span", "font-size:0.71rem;font-weight:700;color:var(--text-secondary);", `Relational Overrides (${draftOverrides.length})`);
  ovHdrRow.appendChild(ovTitle);
  card.appendChild(ovHdrRow);

  const ovTable = document.createElement("table");
  ovTable.className = "cx-tbl";
  ovTable.id = "cx-hm-ov-tbl";
  ovTable.style.width = "100%";
  card.appendChild(ovTable);

  const buildOverrideValueControl = (ov) => {
    const kind = ov.target_kind;
    const field = ov.field_name;
    const meta = targetIndex.get(`${kind}|${ov.target_class_path}`) || {};
    const dis = !canEditMode;

    if (kind === "setting" && field === "value") {
      const vtype = String(meta.value_type || "string").toLowerCase();
      const allowed = Array.isArray(meta.allowed_values) ? meta.allowed_values : null;
      if (allowed && allowed.length > 0) {
        const sel = document.createElement("select");
        sel.style.cssText = monoInputStyle;
        sel.disabled = dis;
        allowed.forEach((av, idx) => {
          const opt = document.createElement("option");
          opt.value = String(idx);
          opt.textContent = typeof av === "string" ? av : JSON.stringify(av);
          if (JSON.stringify(av) === JSON.stringify(ov.override_value)) opt.selected = true;
          sel.appendChild(opt);
        });
        sel.addEventListener("change", () => {
          ov.override_value = allowed[Number(sel.value)];
        });
        return sel;
      }
      if (vtype === "boolean") {
        const sel = document.createElement("select");
        sel.style.cssText = monoInputStyle;
        sel.disabled = dis;
        const curB = ov.override_value === true || String(ov.override_value).toLowerCase() === "true";
        for (const bv of ["true", "false"]) {
          const opt = document.createElement("option");
          opt.value = bv;
          opt.textContent = bv;
          if ((bv === "true") === curB) opt.selected = true;
          sel.appendChild(opt);
        }
        sel.addEventListener("change", () => { ov.override_value = sel.value === "true"; });
        return sel;
      }
      if (vtype === "integer" || vtype === "number") {
        const inp = document.createElement("input");
        inp.type = "number";
        inp.step = vtype === "integer" ? "1" : "any";
        if (meta.min !== undefined && meta.min !== null) inp.min = String(meta.min);
        if (meta.max !== undefined && meta.max !== null) inp.max = String(meta.max);
        inp.value = ov.override_value !== undefined && ov.override_value !== null ? String(ov.override_value) : "";
        inp.style.cssText = monoInputStyle;
        inp.disabled = dis;
        inp.addEventListener("input", () => {
          ov._rawInput = inp.value;
          ov._vtype = vtype;
          ov._min = meta.min;
          ov._max = meta.max;
        });
        return inp;
      }
      if (vtype === "json") {
        const ta = document.createElement("textarea");
        ta.rows = 2;
        ta.style.cssText = monoInputStyle + "resize:vertical;";
        ta.value = typeof ov.override_value === "string" ? ov.override_value : JSON.stringify(ov.override_value ?? {});
        ta.disabled = dis;
        ta.addEventListener("input", () => {
          ov._rawJson = ta.value;
          ov._expectJson = true;
        });
        return ta;
      }
      if (vtype === "string" && isInferenceRoutingSetting(ov.target_class_path) && (workpoolsList.length > 0 || cxWorkpools.length > 0 || profilesList.length > 0)) {
        const sel = document.createElement("select");
        sel.style.cssText = monoInputStyle;
        sel.disabled = dis;
        const wpSrc = workpoolsList.length > 0 ? workpoolsList : cxWorkpools;
        const profSrc = profilesList.length > 0 ? profilesList.map(p => ({ ...p, profile_id: p.node_id || p.profile_id, task: "text_to_text", enabled: true })) : cxProfiles;
        appendInferenceTargetOptgroupsDom(sel, wpSrc, profSrc, String(ov.override_value ?? ""));
        sel.addEventListener("change", () => { ov.override_value = sel.value; });
        return sel;
      }
      const inp = document.createElement("input");
      inp.type = "text";
      inp.value = ov.override_value !== undefined && ov.override_value !== null ? String(ov.override_value) : "";
      inp.style.cssText = monoInputStyle;
      inp.disabled = dis;
      inp.addEventListener("input", () => { ov.override_value = inp.value; });
      return inp;
    }

    if ((kind === "workflow" || kind === "persona") && field === "enabled") {
      const sel = document.createElement("select");
      sel.style.cssText = monoInputStyle;
      sel.disabled = dis;
      const curB = ov.override_value === true || String(ov.override_value).toLowerCase() === "true";
      for (const bv of ["true", "false"]) {
        const opt = document.createElement("option");
        opt.value = bv;
        opt.textContent = bv;
        if ((bv === "true") === curB) opt.selected = true;
        sel.appendChild(opt);
      }
      sel.addEventListener("change", () => { ov.override_value = sel.value === "true"; });
      return sel;
    }

    if (kind === "workflow" && field === "cron_expression") {
      const inp = document.createElement("input");
      inp.type = "text";
      inp.placeholder = "paused or 5-field cron (e.g. */10 * * * *)";
      inp.value = String(ov.override_value ?? "");
      inp.style.cssText = monoInputStyle;
      inp.disabled = dis;
      inp.addEventListener("input", () => { ov.override_value = inp.value.trim(); });
      return inp;
    }

    if (kind === "workpool" && field === "strategy") {
      const sel = document.createElement("select");
      sel.style.cssText = monoInputStyle;
      sel.disabled = dis;
      const curS = String(ov.override_value || "priority_fallback");
      for (const stVal of ["priority_fallback", "round_robin", "least_busy"]) {
        const opt = document.createElement("option");
        opt.value = stVal;
        opt.textContent = stVal;
        if (curS === stVal) opt.selected = true;
        sel.appendChild(opt);
      }
      sel.addEventListener("change", () => { ov.override_value = sel.value; });
      return sel;
    }

    if (kind === "workpool" && field === "members") {
      const ta = document.createElement("textarea");
      ta.rows = 2;
      ta.placeholder = '["profile_a", "profile_b"]';
      ta.value = Array.isArray(ov.override_value) ? JSON.stringify(ov.override_value) : String(ov.override_value ?? "[]");
      ta.style.cssText = monoInputStyle + "resize:vertical;";
      ta.disabled = dis;
      ta.addEventListener("input", () => {
        ov._rawJson = ta.value;
        ov._expectJsonArray = true;
      });
      return ta;
    }

    if (kind === "persona" && field === "cognitive_profile_id") {
      const sel = document.createElement("select");
      sel.style.cssText = monoInputStyle;
      sel.disabled = dis;
      const curVal = String(ov.override_value ?? "").trim();
      const opts = [];
      for (const wp of workpoolsList) {
        const pid = String(wp.pool_id || "").trim();
        if (pid) opts.push({ value: `workpool:${pid}`, label: `🔀 workpool:${pid} (${wp.title || pid})` });
      }
      for (const pr of profilesList) {
        const nid = String(pr.node_id || pr.profile_id || "").trim();
        if (nid) opts.push({ value: nid, label: `🧠 ${nid}${pr.model_name ? ` — ${pr.model_name}` : ""}` });
      }
      if (curVal && !opts.some(o => o.value === curVal)) {
        opts.unshift({ value: curVal, label: `${curVal} (current)` });
      }
      for (const o of opts) {
        const opt = document.createElement("option");
        opt.value = o.value;
        opt.textContent = o.label;
        if (o.value === curVal) opt.selected = true;
        sel.appendChild(opt);
      }
      sel.addEventListener("change", () => { ov.override_value = sel.value; });
      return sel;
    }

    if (kind === "cognitive_engine" && field === "desired_state") {
      const sel = document.createElement("select");
      sel.style.cssText = monoInputStyle;
      sel.disabled = dis;
      const curS = String(ov.override_value || "loaded").toLowerCase();
      for (const ds of ["loaded", "unloaded"]) {
        const opt = document.createElement("option");
        opt.value = ds;
        opt.textContent = ds;
        if (curS === ds) opt.selected = true;
        sel.appendChild(opt);
      }
      sel.addEventListener("change", () => { ov.override_value = sel.value; });
      return sel;
    }

    const inp = document.createElement("input");
    inp.type = "text";
    inp.value = typeof ov.override_value === "string" ? ov.override_value : JSON.stringify(ov.override_value ?? "");
    inp.style.cssText = monoInputStyle;
    inp.disabled = dis;
    inp.addEventListener("input", () => { ov.override_value = inp.value; });
    return inp;
  };

  const renderOverridesTable = () => {
    ovTitle.textContent = `Relational Overrides (${draftOverrides.length})`;
    ovTable.replaceChildren();
    const hdrRow = document.createElement("tr");
    for (const h of ["Kind", "Target", "Field", "Baseline", "Override Value", ""]) {
      hdrRow.appendChild(mkEl("th", "text-align:left;", h));
    }
    ovTable.appendChild(hdrRow);

    if (draftOverrides.length === 0) {
      const emptyTr = document.createElement("tr");
      const td = mkEl("td", "padding:6px;", "No relational overrides defined for this mode yet.");
      td.colSpan = 6;
      td.className = "cx-muted";
      emptyTr.appendChild(td);
      ovTable.appendChild(emptyTr);
      return;
    }

    draftOverrides.forEach((ov, idx) => {
      const tr = document.createElement("tr");
      tr.className = "cx-hm-ov-row";
      const kTd = mkEl("td", "padding:4px;");
      const kBadge = mkEl("span", "", ov.target_kind);
      kBadge.className = "cx-badge";
      kTd.appendChild(kBadge);

      const tTd = mkEl("td", "font-family:monospace;padding:4px;", ov.target_class_path);
      const fTd = mkEl("td", "font-family:monospace;padding:4px;color:var(--accent-text);", ov.field_name);
      const bTd = mkEl("td", "font-family:monospace;padding:4px;color:var(--muted);", JSON.stringify(ov.baseline_value));
      const vTd = mkEl("td", "padding:4px;min-width:170px;");
      vTd.appendChild(buildOverrideValueControl(ov));

      const actTd = mkEl("td", "padding:4px;text-align:right;");
      if (canEditMode) {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "pnl-btn cx-hm-ov-del";
        delBtn.style.cssText = "padding:1px 6px;color:var(--status-danger);border-color:var(--status-danger-border);display:inline-flex;align-items:center;";
        delBtn.appendChild(createSvgIcon("x", { size: 11 }));
        delBtn.title = "Remove override";
        delBtn.addEventListener("click", () => {
          draftOverrides.splice(idx, 1);
          renderOverridesTable();
        });
        actTd.appendChild(delBtn);
      }
      tr.append(kTd, tTd, fTd, bTd, vTd, actTd);
      ovTable.appendChild(tr);
    });
  };
  renderOverridesTable();

  // Pure-DOM + Add Override Picker
  if (canEditMode) {
    const addBar = mkEl("div", "display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding-top:4px;border-top:1px solid var(--border);");
    const kindSel = document.createElement("select");
    kindSel.id = "cx-hm-add-kind";
    kindSel.style.cssText = "padding:3px 6px;font-family:monospace;font-size:0.7rem;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;";
    for (const [kVal, kLbl] of [
      ["setting", "🎚️ setting"],
      ["workflow", "⚙️ workflow"],
      ["workpool", "🔀 workpool"],
      ["persona", "🤖 persona"],
      ["cognitive_engine", "⚡ cognitive_engine"]
    ]) {
      const opt = document.createElement("option");
      opt.value = kVal;
      opt.textContent = kLbl;
      kindSel.appendChild(opt);
    }
    kindSel.value = "setting";

    const targetSel = document.createElement("select");
    targetSel.id = "cx-hm-add-target";
    targetSel.style.cssText = "flex:1;min-width:160px;padding:3px 6px;font-family:monospace;font-size:0.7rem;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;";

    const fieldSel = document.createElement("select");
    fieldSel.id = "cx-hm-add-field";
    fieldSel.style.cssText = "padding:3px 6px;font-family:monospace;font-size:0.7rem;background:var(--bg-input);color:var(--accent-text);border:1px solid var(--border-strong);border-radius:4px;";

    const addBtn = document.createElement("button");
    addBtn.type = "button";
    addBtn.id = "cx-hm-add-btn";
    addBtn.className = "pnl-btn";
    addBtn.style.cssText = "padding:3px 9px;font-size:0.7rem;color:var(--status-success);border-color:var(--status-success-border);";
    addBtn.textContent = "+ Add Override";

    const getTargetsForKind = (k) => {
      if (k === "setting") return settingsList;
      if (k === "workflow") return workflowsList;
      if (k === "workpool") return workpoolsList;
      if (k === "persona") return personasList;
      if (k === "cognitive_engine") return enginesList;
      return [];
    };

    const getFieldsForTarget = (k, targetObj) => {
      if (!targetObj) return [];
      if (k === "setting") return ["value"];
      if (k === "workflow") {
        const fs = [];
        if (targetObj.is_cron) fs.push("cron_expression");
        if (targetObj.can_toggle_enabled) fs.push("enabled");
        return fs;
      }
      if (k === "workpool") return ["strategy", "members"];
      if (k === "persona") return targetObj.is_locked ? ["cognitive_profile_id"] : ["cognitive_profile_id", "enabled"];
      if (k === "cognitive_engine") return ["desired_state"];
      return [];
    };

    const refreshFieldPicker = () => {
      const k = kindSel.value;
      const tcp = targetSel.value;
      const tObj = targetIndex.get(`${k}|${tcp}`);
      const fields = getFieldsForTarget(k, tObj);
      fieldSel.replaceChildren();
      for (const f of fields) {
        const opt = document.createElement("option");
        opt.value = f;
        opt.textContent = f;
        fieldSel.appendChild(opt);
      }
      fieldSel.value = fields.length > 0 ? String(fields[0]) : "";
      addBtn.disabled = !tObj || fields.length === 0;
    };

    const refreshTargetPicker = () => {
      const k = kindSel.value;
      const list = getTargetsForKind(k);
      targetSel.replaceChildren();
      for (const t of list) {
        const opt = document.createElement("option");
        opt.value = t.class_path;
        opt.textContent = `${t.class_path}${t.title ? ` (${t.title})` : ""}`;
        targetSel.appendChild(opt);
      }
      targetSel.value = list.length > 0 ? String(list[0].class_path || "") : "";
      refreshFieldPicker();
    };

    kindSel.addEventListener("change", refreshTargetPicker);
    targetSel.addEventListener("change", refreshFieldPicker);
    refreshTargetPicker();

    addBtn.addEventListener("click", () => {
      const k = kindSel.value;
      const tcp = targetSel.value;
      const field = fieldSel.value;
      if (!k || !tcp || !field) return;
      if (draftOverrides.some(o => o.target_class_path === tcp && o.field_name === field)) {
        if (typeof onToast === "function") onToast(`Override '${tcp}.${field}' already exists.`, true);
        return;
      }
      const tObj = targetIndex.get(`${k}|${tcp}`) || {};
      let baselineVal;
      if (k === "setting") baselineVal = tObj.baseline_value;
      else if (k === "workflow" && field === "cron_expression") baselineVal = tObj.cron_expression || "paused";
      else if ((k === "workflow" || k === "persona") && field === "enabled") baselineVal = tObj.enabled !== false;
      else if (k === "workpool" && field === "strategy") baselineVal = tObj.strategy || "priority_fallback";
      else if (k === "workpool" && field === "members") baselineVal = Array.isArray(tObj.members) ? [...tObj.members] : [];
      else if (k === "persona" && field === "cognitive_profile_id") baselineVal = tObj.cognitive_profile_id || "";
      else if (k === "cognitive_engine" && field === "desired_state") baselineVal = tObj.desired_state || "loaded";
      draftOverrides.push({
        target_class_path: tcp,
        target_kind: k,
        field_name: field,
        baseline_value: baselineVal,
        override_value: Array.isArray(baselineVal) ? [...baselineVal] : baselineVal
      });
      renderOverridesTable();
    });

    addBar.append(kindSel, targetSel, fieldSel, addBtn);
    card.appendChild(addBar);
  }

  hostEl.appendChild(card);

  const saveBtnEl = hostEl.querySelector("#cx-hm-save");
  if (saveBtnEl) {
    saveBtnEl.addEventListener("click", async () => {
      let finalizedOvs;
      try {
        finalizedOvs = draftOverrides.map(ov => {
          let val = ov.override_value;
          if (ov._rawInput !== undefined) {
            val = coerceSettingInputValue(
              { class_path: ov.target_class_path, value_type: ov._vtype || "string", min: ov._min, max: ov._max },
              ov._rawInput
            );
          } else if (ov._expectJsonArray) {
            const parsed = JSON.parse(String(ov._rawJson ?? "[]"));
            if (!Array.isArray(parsed) || parsed.length === 0 || parsed.some(m => typeof m !== "string" || !m.trim())) {
              throw new Error(`${ov.target_class_path}.members must be a non-empty JSON array of profile IDs.`);
            }
            val = parsed.map(m => m.trim());
          } else if (ov._expectJson) {
            const parsed = JSON.parse(String(ov._rawJson ?? "{}"));
            if (!parsed || typeof parsed !== "object") {
              throw new Error(`${ov.target_class_path}: Expected JSON object or array.`);
            }
            val = parsed;
          }
          return {
            target_class_path: ov.target_class_path,
            field_name: ov.field_name,
            override_value: val
          };
        });
      } catch (convErr) {
        if (typeof onToast === "function") onToast(convErr?.message || "Invalid override value.", true);
        return;
      }

      let payload;
      try {
        payload = buildHolisticModeSavePayload({
          slug: node?.class_path || "",
          label: labelInp.value,
          icon: iconInp.value,
          description: descInp.value,
          enabled: Boolean(enabledChk.checked),
          is_baseline: isBaseline,
          auto_schedule_enabled: Boolean(schedEnChk?.checked),
          start_hour: startHourInp?.value,
          end_hour: endHourInp?.value,
          priority: prioInp?.value,
          yield_on_interactive: Boolean(yieldChk?.checked),
          overrides: finalizedOvs
        });
      } catch (valErr) {
        if (typeof onToast === "function") onToast(valErr?.message || "Invalid mode fields.", true);
        return;
      }

      saveBtnEl.disabled = true;
      try {
        const resp = await client.call("system/mode/save", payload);
        unwrapClientOrThrow(client, resp);
        if (typeof onToast === "function") onToast(`Saved operating mode '${node.class_path}'.`);
        if (typeof onSaved === "function") await onSaved();
      } catch (err) {
        if (typeof onToast === "function") onToast(`Save mode failed: ${err?.message || String(err)}`, true);
      } finally {
        if (saveBtnEl.isConnected) saveBtnEl.disabled = false;
      }
    });
  }
}

const KIND_PLURALS = {
  workflow: "Workflows",
  room: "Rooms",
  artifact: "Artifacts",
  ui_module: "UI Modules",
  context_anchor: "Context Anchors",
  substrate: "Substrates",
  worker: "Workers",
  endpoint: "Endpoints",
  setting: "Settings",
  mode: "Modes",
  persona: "Personas",
  user: "Users",
  role: "Roles",
  cognitive_engine: "Inference Engines",
  cognitive_profile: "Cognitive Profiles",
  workpool: "Cognitive Workpools",
  skill: "Skills",
  entity: "Entities",
  surface: "Surfaces",
  portal: "Portals",
  class: "Classes",
  domain: "Domains",
  report: "Reports"
};

function renderTypedSettingControlHtml(row, currentVal, cls, cp, disabled = false, inferenceCatalog = null) {
  const vtype = String(row?.value_type || row?.data?.value_type || "string").toLowerCase();
  const allowed = Array.isArray(row?.allowed_values) ? row.allowed_values : (Array.isArray(row?.data?.allowed_values) ? row.data.allowed_values : null);
  const disAttr = disabled ? " disabled" : "";
  const baseStyle = "width:100%;padding:4px 6px;font-family:monospace;font-size:0.71rem;background:var(--bg-input);color:var(--status-success);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;";
  if (allowed && allowed.length > 0) {
    const opts = allowed.map((av, idx) => {
      const match = JSON.stringify(av) === JSON.stringify(currentVal);
      return `<option value="${idx}" ${match ? "selected" : ""}>${escapeHtml(typeof av === "string" ? av : JSON.stringify(av))}</option>`;
    }).join("");
    return `<select class="${escapeHtml(cls)}" data-cp="${escapeHtml(cp)}" data-mode="enum" style="${baseStyle}"${disAttr}>${opts}</select>`;
  }
  if (vtype === "boolean") {
    const bVal = currentVal === true || String(currentVal).toLowerCase() === "true";
    return `<select class="${escapeHtml(cls)}" data-cp="${escapeHtml(cp)}" data-mode="boolean" style="${baseStyle}"${disAttr}><option value="true" ${bVal ? "selected" : ""}>true</option><option value="false" ${!bVal ? "selected" : ""}>false</option></select>`;
  }
  if (vtype === "integer" || vtype === "number") {
    const minVal = row?.min !== undefined && row?.min !== null ? row.min : row?.data?.min;
    const maxVal = row?.max !== undefined && row?.max !== null ? row.max : row?.data?.max;
    const minAttr = minVal !== undefined && minVal !== null ? ` min="${escapeHtml(String(minVal))}"` : "";
    const maxAttr = maxVal !== undefined && maxVal !== null ? ` max="${escapeHtml(String(maxVal))}"` : "";
    const stepAttr = vtype === "integer" ? ' step="1"' : ' step="any"';
    const nVal = currentVal !== undefined && currentVal !== null ? String(currentVal) : "";
    return `<input class="${escapeHtml(cls)}" data-cp="${escapeHtml(cp)}" data-mode="${escapeHtml(vtype)}" type="number"${minAttr}${maxAttr}${stepAttr} value="${escapeHtml(nVal)}" style="${baseStyle}"${disAttr} />`;
  }
  if (vtype === "json") {
    const jStr = currentVal !== undefined ? (typeof currentVal === "string" ? currentVal : JSON.stringify(currentVal)) : "{}";
    return `<textarea class="${escapeHtml(cls)}" data-cp="${escapeHtml(cp)}" data-mode="json" rows="2" style="${baseStyle}resize:vertical;"${disAttr}>${escapeHtml(jStr)}</textarea>`;
  }
  const sVal = currentVal !== undefined && currentVal !== null ? String(currentVal) : "";
  const hasInfTargets = inferenceCatalog && ((inferenceCatalog.workpools?.length || 0) > 0 || (inferenceCatalog.profiles?.length || 0) > 0);
  if (vtype === "string" && isInferenceRoutingSetting(cp) && hasInfTargets) {
    const infOpts = buildInferenceTargetOptionsHtml(
      inferenceCatalog.workpools || [],
      inferenceCatalog.profiles || [],
      sVal
    );
    return `<select class="${escapeHtml(cls)}" data-cp="${escapeHtml(cp)}" data-mode="string" style="${baseStyle}"${disAttr}>${infOpts}</select>`;
  }
  return `<input class="${escapeHtml(cls)}" data-cp="${escapeHtml(cp)}" data-mode="string" type="text" value="${escapeHtml(sVal)}" style="${baseStyle}"${disAttr} />`;
}

function readTypedSettingControlRaw(ctrl, row) {
  const mode = String(ctrl?.dataset?.mode || "string");
  if (mode === "enum") {
    const allowed = Array.isArray(row?.allowed_values) ? row.allowed_values : (Array.isArray(row?.data?.allowed_values) ? row.data.allowed_values : []);
    return Number(ctrl.value);
  }
  if (mode === "boolean") return ctrl.value === "true";
  return ctrl.value;
}

const DOMAIN_COLORS = {
  system: "#6366f1",
  workflow: "#818cf8",
  database: "#10b981",
  hypervisor: "#f59e0b",
  inference: "#ec4899",
  edge: "#06b6d4",
  identity: "#8b5cf6",
  gameserver: "#f97316",
  cognition: "#14b8a6",
  room: "#3b82f6",
  portal: "#38bdf8",
  default: "#64748b"
};

function getNodeColor(node) {
  if (node.kind === "instance") return "#38bdf8";
  return DOMAIN_COLORS[node.domain] || DOMAIN_COLORS.default;
}

const getCytoscape = () =>
  (typeof window !== "undefined" && window.cytoscape) ||
  (typeof globalThis !== "undefined" && globalThis.cytoscape) ||
  null;

function kindIcon(kind) {
  return KIND_ICONS[kind] || "▫️";
}

function kindRank(kind) {
  const i = KIND_ORDER.indexOf(kind);
  return i === -1 ? KIND_ORDER.length : i;
}

async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_) { /* fall through to legacy path */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:-1000px;left:-1000px;opacity:0;";
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
  ta.remove();
  return ok;
}

const toast = showPortalToast;

function shortValue(v) {
  if (v === null || v === undefined) return "null";
  if (typeof v === "string") return v.length > 90 ? `${v.slice(0, 88)}…` : v;
  const s = JSON.stringify(v);
  return s.length > 90 ? `${s.slice(0, 88)}…` : s;
}

function loadCyPrefs() {
  if (typeof localStorage === "undefined") return null;
  try {
    const raw = localStorage.getItem("flock_cx_cy_prefs");
    return raw ? JSON.parse(raw) : null;
  } catch (_) {
    return null;
  }
}

function saveCyPrefs(prefs) {
  if (typeof localStorage === "undefined") return;
  try {
    localStorage.setItem("flock_cx_cy_prefs", JSON.stringify(prefs));
  } catch (_) {}
}

export function createClassExplorerModule({ client, bus }) {
  let container = null;
  let loading = false;
  let loadError = null;
  let mode = bus.getState("classExplorerMode") || "tree"; // "tree" | "kind" | "graph"
  let search = "";
  let kindPrefixFilter = "";
  let instanceRoot = null;
  let classes = [];
  let byPath = new Map();
  let childrenOf = new Map();
  let semEdgesBySource = new Map();
  let allEdges = [];
  let virtualSchemas = [];
  let physColumns = [];
  let cxWorkpools = [];
  let cxProfiles = [];
  const savedExpanded = bus.getState("classExplorerExpanded");
  const savedExpandedKinds = bus.getState("classExplorerExpandedKinds");
  let expanded = new Set(Array.isArray(savedExpanded) ? savedExpanded : []);
  let expandedKinds = new Set(Array.isArray(savedExpandedKinds) ? savedExpandedKinds : []);
  let selection = null; // { type: "node", class_path } | { type: "kind", key } | { type: "table", name }
  const nodeCache = new Map();
  let inspectorHeight = 250;
  let treeScrollTop = 0;
  const unsubs = [];

  function persistExpandedState() {
    bus.setState("classExplorerExpanded", Array.from(expanded));
  }

  function persistExpandedKindsState() {
    bus.setState("classExplorerExpandedKinds", Array.from(expandedKinds));
  }

  // Cytoscape state & persistent preferences
  const savedPrefs = loadCyPrefs() || {};
  let isMounted = false;
  let mountGen = 0;
  let cyRafId = null;
  let activeLayout = null;
  let cyInstance = null;
  let currentLayout = savedPrefs.currentLayout || "cose";
  let showHierarchyEdges = savedPrefs.showHierarchyEdges !== undefined ? savedPrefs.showHierarchyEdges : true;
  let showSemanticEdges = savedPrefs.showSemanticEdges !== undefined ? savedPrefs.showSemanticEdges : true;
  let selectedDomain = savedPrefs.selectedDomain || "all";
  let egoFilterActive = Boolean(savedPrefs.egoFilterActive);
  let activeKinds = savedPrefs.activeKinds ? new Set(savedPrefs.activeKinds) : null; // dynamically initialized on data load

  function isCyAlive() {
    return Boolean(
      isMounted &&
      cyInstance &&
      (typeof cyInstance.destroyed !== "function" || !cyInstance.destroyed())
    );
  }

  function hasFiniteCyViewport() {
    if (!isCyAlive()) return false;
    const c = typeof cyInstance.container === "function" ? cyInstance.container() : null;
    if (c && typeof c.isConnected === "boolean" && !c.isConnected) return false;
    const w = Number(typeof cyInstance.width === "function" ? cyInstance.width() : NaN);
    const h = Number(typeof cyInstance.height === "function" ? cyInstance.height() : NaN);
    return Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0;
  }

  function destroyCytoscape() {
    if (cyRafId !== null && typeof cancelAnimationFrame === "function") {
      try { cancelAnimationFrame(cyRafId); } catch (_) {}
      cyRafId = null;
    }
    if (activeLayout) {
      try { activeLayout.stop(); } catch (_) {}
      activeLayout = null;
    }
    if (cyInstance) {
      try {
        if (typeof cyInstance.destroyed !== "function" || !cyInstance.destroyed()) {
          cyInstance.destroy();
        }
      } catch (_) {}
      cyInstance = null;
    }
  }

  function safeCyFit(padding = 25) {
    if (!hasFiniteCyViewport()) return;
    try {
      const eles = typeof cyInstance.elements === "function" ? cyInstance.elements() : null;
      if (!eles || eles.length === 0) return;
      cyInstance.resize();
      cyInstance.fit(undefined, padding);
    } catch (_) {}
  }

  function closeOpenModals() {
    if (typeof document === "undefined" || typeof document.getElementById !== "function") return;
    document.getElementById("cx-node-modal")?.remove?.();
    document.getElementById("cx-edge-modal")?.remove?.();
  }

  function persistCurrentPrefs() {
    saveCyPrefs({
      currentLayout,
      showHierarchyEdges,
      showSemanticEdges,
      selectedDomain,
      egoFilterActive,
      activeKinds: activeKinds ? Array.from(activeKinds) : []
    });
  }

  function indexGraph() {
    byPath = new Map(classes.map(c => [c.class_path, c]));
    childrenOf = new Map();
    for (const c of classes) {
      if (!c.parent_class_path) continue;
      if (!childrenOf.has(c.parent_class_path)) childrenOf.set(c.parent_class_path, []);
      childrenOf.get(c.parent_class_path).push(c);
    }
    for (const list of childrenOf.values()) {
      list.sort((a, b) => (kindRank(a.kind) - kindRank(b.kind)) || a.class_path.localeCompare(b.class_path));
    }

    // Discover all kinds dynamically (Refinement 1)
    const discoveredKinds = Array.from(new Set(classes.map(c => c.kind).filter(Boolean))).sort();
    if (!activeKinds) {
      // Default: enable all kinds except workflow and context_anchor
      activeKinds = new Set(discoveredKinds.filter(k => k !== "workflow" && k !== "context_anchor"));
    }
  }

  function syncFallbackInferenceFromClasses() {
    if (cxWorkpools.length === 0) {
      cxWorkpools = classes
        .filter(c => c.kind === "workpool" && c.enabled !== false)
        .map(c => ({
          pool_id: c.data?.pool_id || String(c.node_id || "").replace(/^workpool_/, ""),
          title: c.title || c.node_id,
          strategy: c.data?.strategy || "priority_fallback",
          members: Array.isArray(c.data?.members) ? c.data.members : [],
          enabled: c.enabled !== false
        }))
        .filter(w => w.pool_id);
    }
    if (cxProfiles.length === 0) {
      cxProfiles = classes
        .filter(c => c.kind === "cognitive_profile" && c.enabled !== false && c.class_path !== "system.default.cognitive_profile")
        .map(c => ({
          profile_id: c.node_id,
          name: c.title || c.node_id,
          backend: c.data?.backend || "",
          task: c.data?.task || "",
          model_name: c.data?.model_name || "",
          enabled: c.enabled !== false
        }))
        .filter(p => p.profile_id);
    }
  }

  async function loadInferenceCatalog() {
    try {
      const [wpResp, profResp] = await Promise.all([
        client.call("cognition/workpool/list", {}).catch(() => null),
        client.call("cognition/profile/list", {}).catch(() => null)
      ]);
      const wpData = wpResp ? (client.unwrapResult(wpResp) || {}) : {};
      const profData = profResp ? (client.unwrapResult(profResp) || {}) : {};
      const rawWps = wpData.workpools?.workpools || wpData.workpools || [];
      const rawProfs = profData.profiles?.profiles || profData.profiles || [];
      if (Array.isArray(rawWps) && rawWps.length > 0) cxWorkpools = rawWps;
      if (Array.isArray(rawProfs) && rawProfs.length > 0) cxProfiles = rawProfs;
    } catch (_) {
      // ignore unavailable workpool/profile routes
    }
    syncFallbackInferenceFromClasses();
  }

  async function refresh() {
    if (loading) return;
    const gen = mountGen;
    loading = true;
    try {
      const [exResp, schResp] = await Promise.all([
        client.call("system/class/explore", {}),
        client.call("system/database/schema", {}),
        loadInferenceCatalog()
      ]);
      if (!isMounted || !container || gen !== mountGen) return;
      const ex = client.unwrapResult(exResp);
      const sch = client.unwrapResult(schResp);
      if (!ex || !Array.isArray(ex.classes)) throw new Error((exResp && exResp.error) || "system.class.explore returned no classes");
      if (!sch || !Array.isArray(sch.virtual_schemas)) throw new Error((schResp && schResp.error) || "system.database.schema returned no virtual_schemas");
      instanceRoot = ex.instance || null;
      if (!instanceRoot) throw new Error("catalog_nodes has no instance root (kind = 'instance')");
      classes = ex.classes;
      allEdges = Array.isArray(ex.edges) ? ex.edges : [];
      syncFallbackInferenceFromClasses();
      indexGraph();
      semEdgesBySource = new Map();
      for (const e of allEdges) {
        const targetNode = byPath.get(e.target_class_path);
        if (targetNode && targetNode.parent_class_path === e.source_class_path && (e.rel_type === targetNode.kind || e.rel_type === "substrate_container")) {
          continue;
        }
        if (!semEdgesBySource.has(e.source_class_path)) semEdgesBySource.set(e.source_class_path, []);
        semEdgesBySource.get(e.source_class_path).push(e);
      }
      virtualSchemas = sch.virtual_schemas;
      physColumns = Array.isArray(sch.columns) ? sch.columns : [];
      bus.setState("graphSchema", sch);
      bus.setState("dbSchemaColumns", physColumns);
      if (expanded.size === 0 && !Array.isArray(bus.getState("classExplorerExpanded"))) {
        expanded.add(instanceRoot);
        persistExpandedState();
      }
      nodeCache.clear();
      loadError = null;
    } catch (err) {
      if (isMounted && gen === mountGen) {
        loadError = err.message || String(err);
      }
    } finally {
      if (gen === mountGen) loading = false;
      if (!isMounted || !container || gen !== mountGen) return;
      const pendingCp = bus.getState("pendingClassSelect");
      if (pendingCp) {
        const found = byPath.get(pendingCp) || classes.find(c => c.node_id === pendingCp || c.class_path === pendingCp);
        if (found) {
          bus.setState("pendingClassSelect", null);
          navigateTo(found.class_path);
        } else {
          render();
        }
      } else {
        const stickyCp = !selection ? bus.getState("activeClassPath") : null;
        if (stickyCp && byPath.has(stickyCp)) {
          navigateTo(stickyCp);
        } else {
          render();
        }
      }
    }
  }

  // ── Tree helpers ───────────────────────────────────────────────────────────
  function matchesSearch(c) {
    if (!search) return true;
    const q = search.toLowerCase();
    return c.class_path.toLowerCase().includes(q)
      || String(c.title || "").toLowerCase().includes(q)
      || String(c.node_id || "").toLowerCase().includes(q);
  }

  function visibleSetForSearch() {
    if (!search) return null;
    const vis = new Set();
    for (const c of classes) {
      if (!matchesSearch(c)) continue;
      let cur = c;
      while (cur) {
        vis.add(cur.class_path);
        cur = cur.parent_class_path ? byPath.get(cur.parent_class_path) : null;
      }
    }
    return vis;
  }

  function getDescendantSettings(rootCp) {
    const out = [];
    const seen = new Set();
    const queue = [...(childrenOf.get(rootCp) || [])];
    while (queue.length) {
      const cur = queue.shift();
      if (!cur || seen.has(cur.class_path)) continue;
      seen.add(cur.class_path);
      if (cur.kind === "setting" && cur.enabled !== false && cur.class_path !== "system.default.setting") {
        out.push(cur);
      }
      const kids = childrenOf.get(cur.class_path) || [];
      for (const kid of kids) queue.push(kid);
    }
    return out.sort((a, b) =>
      String(a.parent_class_path || "").localeCompare(String(b.parent_class_path || ""))
      || a.class_path.localeCompare(b.class_path)
    );
  }

  function nodeRowHtml(c, depth) {
    const kids = childrenOf.get(c.class_path) || [];
    const edges = semEdgesBySource.get(c.class_path) || [];
    const hasMore = kids.length > 0 || edges.length > 0;
    const isOpen = search ? true : expanded.has(c.class_path);
    const isSel = selection && selection.type === "node" && selection.class_path === c.class_path;
    const label = c.kind === "instance" ? c.class_path : c.class_path.split(".").pop();
    const tierBadge = c.kind === "workflow" ? `<span class="cx-badge" style="border-color:var(--accent-border);color:var(--accent-text);">${c.tier === "primitive" ? "T1" : "T2"}</span>` : "";
    const kindBadge = !["class", "domain", "instance", "workflow"].includes(c.kind) ? `<span class="cx-badge">${escapeHtml(c.kind)}</span>` : "";
    const settingValBadge = (c.kind === "setting" && c.data && c.data.value !== undefined)
      ? `<span class="cx-badge cx-setting-val" style="border-color:var(--status-success-border);color:var(--status-success);font-family:monospace;">= ${escapeHtml(shortValue(c.data.value))}</span>`
      : "";
    const isContainer = c.kind === "domain" || c.kind === "class" || c.kind === "portal" || c.kind === "instance";
    const descCount = isContainer ? getDescendantSettings(c.class_path).length : 0;
    const bulkBtn = (isContainer && descCount > 0)
      ? `<button type="button" class="pnl-btn cx-desc-bulk-btn" data-bulk-parent="${escapeHtml(c.class_path)}" style="margin-left:8px;flex:none;font-size:0.61rem;padding:0 5px;color:var(--status-success);border-color:var(--status-success-border);display:inline-flex;align-items:center;gap:3px;" title="Edit all ${descCount} settings under ${escapeHtml(c.class_path)}">${iconSpanHtml("sliders", { size: 10 })} Settings (${descCount})</button>`
      : "";
    const lock = c.is_locked ? `<span title="locked" style="opacity:0.7;color:var(--muted);display:inline-flex;align-items:center;">${iconSpanHtml("lock", { size: 11 })}</span>` : "";
    const off = c.enabled === false ? `<span class="cx-badge" style="border-color:var(--status-danger-border);color:var(--status-danger);">off</span>` : "";
    const customNodeIcon = c.icon || (c.data && c.data.icon) || "";
    const nodeIconEl = customNodeIcon
      ? customIconHtml(customNodeIcon, 12)
      : `<span style="display:inline-flex;align-items:center;color:var(--muted);">${kindIconHtml(c.kind, 12)}</span>`;
    return `
      <div class="cx-row ${isSel ? "sel" : ""}" data-cp="${escapeHtml(c.class_path)}" style="padding-left:${6 + depth * 13}px;">
        <span class="cx-caret" data-toggle="${escapeHtml(c.class_path)}">${hasMore ? (isOpen ? "▾" : "▸") : "·"}</span>
        ${nodeIconEl}
        <span class="cx-label">${escapeHtml(label)}</span>
        ${c.title && c.title !== label ? `<span class="cx-sub">${escapeHtml(c.title)}</span>` : ""}
        ${settingValBadge}${tierBadge}${kindBadge}<span class="cx-pack-slot" data-pack-cp="${escapeHtml(c.class_path)}"></span>${off}${lock}${bulkBtn}
      </div>`;
  }

  function edgeRowHtml(e, depth) {
    const isAdmin = client.role === "admin";
    const srcNode = byPath.get(e.source_class_path);
    const tgtNode = byPath.get(e.target_class_path);
    const srcLocked = srcNode ? !!srcNode.is_locked : false;
    const edgeSealed = isPackNodeSealed(srcNode) || isPackNodeSealed(tgtNode);
    const edgeBlocked = srcLocked || edgeSealed;
    const blockReason = edgeSealed
      ? "Sealed commercial pack edges cannot be deleted"
      : `Unlock source node (${e.source_class_path}) first to delete this edge`;
    const delBtn = isAdmin ? `
      <button type="button" class="pnl-btn cx-del-edge" data-src="${escapeHtml(e.source_class_path)}" data-tgt="${escapeHtml(e.target_class_path)}" data-rel="${escapeHtml(e.rel_type)}"
        ${edgeBlocked ? `disabled title="${escapeHtml(blockReason)}" style="font-size:0.65rem;padding:0 5px;margin-left:auto;opacity:0.4;cursor:not-allowed;color:var(--muted);border-color:var(--border);display:inline-flex;align-items:center;"` : `style="font-size:0.65rem;padding:0 5px;margin-left:auto;color:var(--status-danger);border-color:var(--status-danger-border);display:inline-flex;align-items:center;" title="Delete semantic edge"`}
      >${iconSpanHtml("x", { size: 10 })}</button>` : "";
    return `
      <div class="cx-row cx-edge" data-cp="${escapeHtml(e.target_class_path)}" data-src="${escapeHtml(e.source_class_path)}" data-rel="${escapeHtml(e.rel_type)}" style="padding-left:${6 + depth * 13}px;display:flex;align-items:center;" title="${escapeHtml(`${e.source_class_path} --[${e.rel_type}]--> ${e.target_class_path}`)}">
        <span class="cx-caret">↳</span>
        <span class="cx-badge" style="border-color:var(--status-warn-border);color:var(--status-warn);display:inline-flex;align-items:center;gap:3px;">${iconSpanHtml("external-link", { size: 10 })} ${escapeHtml(e.rel_type)}</span>
        <span class="cx-label" style="color:var(--text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(e.target_class_path)}</span>
        ${delBtn}
      </div>`;
  }

  function renderTreeHtml() {
    const root = byPath.get(instanceRoot);
    if (!root) return `<div class="cx-err">Instance root '${escapeHtml(instanceRoot)}' not visible in class explorer output.</div>`;
    const vis = visibleSetForSearch();
    const out = [];
    const walk = (c, depth) => {
      if (vis && !vis.has(c.class_path)) return;
      out.push(nodeRowHtml(c, depth));
      const isOpen = search ? true : expanded.has(c.class_path);
      if (!isOpen) return;
      for (const e of semEdgesBySource.get(c.class_path) || []) {
        if (!vis || vis.has(e.target_class_path) || vis.has(c.class_path)) out.push(edgeRowHtml(e, depth + 1));
      }
      const allKids = childrenOf.get(c.class_path) || [];
      const folderKids = allKids.filter(k => k.kind === "class" || k.kind === "portal");
      const leafKids = allKids.filter(k => k.kind !== "class" && k.kind !== "portal");

      for (const k of folderKids) walk(k, depth + 1);

      if (leafKids.length > 0) {
        const byKindMap = new Map();
        for (const k of leafKids) {
          if (!byKindMap.has(k.kind)) byKindMap.set(k.kind, []);
          byKindMap.get(k.kind).push(k);
        }
        const sortedKinds = Array.from(byKindMap.keys()).sort((a, b) => (kindRank(a) - kindRank(b)) || a.localeCompare(b));
        for (const kKind of sortedKinds) {
          const groupKids = byKindMap.get(kKind) || [];
          const visibleGroupKids = vis ? groupKids.filter(k => vis.has(k.class_path)) : groupKids;
          if (visibleGroupKids.length === 0) continue;

          const groupId = `${c.class_path}::__group__:${kKind}`;
          const isGroupOpen = search ? true : expanded.has(groupId);
          const groupPlural = KIND_PLURALS[kKind] || (kKind.charAt(0).toUpperCase() + kKind.slice(1) + "s");
          const isBulkSel = Boolean(kKind === "setting" && selection && selection.type === "settings_bulk" && selection.parent_cp === c.class_path);

          out.push(`
            <div class="cx-row cx-group-row ${isBulkSel ? "sel" : ""}" data-group="${escapeHtml(groupId)}" style="padding-left:${6 + (depth + 1) * 13}px;cursor:pointer;user-select:none;color:var(--muted);font-weight:600;display:flex;align-items:center;gap:4px;">
              <span class="cx-caret" data-group-toggle="${escapeHtml(groupId)}">${isGroupOpen ? "▾" : "▸"}</span>
              <span style="display:inline-flex;align-items:center;">${kindIconHtml(kKind, 12)}</span>
              <span class="cx-label" style="font-weight:600;color:var(--text-secondary);">${escapeHtml(groupPlural)} (${groupKids.length})</span>
              ${kKind === "setting" ? `<span class="cx-sub" style="margin-left:auto;color:var(--status-success);font-size:0.64rem;">Settings</span>` : ""}
            </div>
          `);

          if (isGroupOpen) {
            for (const k of groupKids) walk(k, depth + 2);
          }
        }
      }
    };
    walk(root, 0);
    if (out.length === 0) return `<div class="cx-muted">No nodes match "${escapeHtml(search)}".</div>`;
    return out.join("");
  }

  // ── Kind view ──────────────────────────────────────────────────────────────
  function nodesForSchema(s) {
    return classes.filter(c => c.kind === s.kind && (s.kind !== "entity" || c.domain === s.sub_domain));
  }

  function matchesKindPrefix(c) {
    const p = String(kindPrefixFilter || "").trim().toLowerCase();
    if (!p) return true;
    const cp = String(c.class_path || "").toLowerCase();
    const par = String(c.parent_class_path || "").toLowerCase();
    const dom = String(c.domain || "").toLowerCase();
    return cp.startsWith(p) || par === p || par.startsWith(`${p}.`) || dom === p;
  }

  function renderKindHtml() {
    const q = search.toLowerCase();
    const prefixChoices = Array.from(new Set(
      classes
        .filter(c => c.kind === "domain" || c.kind === "class" || (c.kind === "setting" && c.parent_class_path))
        .flatMap(c => [c.domain, c.parent_class_path, c.kind === "class" ? c.class_path : ""])
        .filter(Boolean)
    )).sort();
    const filterBarHtml = `
      <div class="cx-kind-filter-bar">
        <span style="font-size:0.68rem;color:var(--muted);font-weight:600;">Class Prefix:</span>
        <input id="cx-kind-prefix-filter" list="cx-kind-prefix-list" type="text" placeholder="Filter by class prefix (e.g. news, cognition.workpool)..." value="${escapeHtml(kindPrefixFilter)}" style="flex:1;min-width:160px;font-size:0.71rem;padding:3px 7px;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;" />
        <datalist id="cx-kind-prefix-list">${prefixChoices.map(p => `<option value="${escapeHtml(p)}"></option>`).join("")}</datalist>
        ${kindPrefixFilter ? `<button id="cx-kind-prefix-clear" type="button" class="pnl-btn" style="font-size:0.66rem;padding:2px 7px;">Clear</button>` : ""}
      </div>`;

    const schemas = virtualSchemas
      .filter(s => !["instance"].includes(s.kind))
      .slice()
      .sort((a, b) => (kindRank(a.kind) - kindRank(b.kind)) || String(a.sub_domain || "").localeCompare(String(b.sub_domain || "")));
    const blocks = schemas.map(s => {
      const key = schemaKey(s);
      const nodes = nodesForSchema(s);
      const shownNodes = nodes.filter(c => (!q || matchesSearch(c)) && matchesKindPrefix(c));
      const fieldHit = q && (s.fields || []).some(f => f.key.toLowerCase().includes(q));
      if ((q || kindPrefixFilter) && !shownNodes.length && !(fieldHit && !kindPrefixFilter) && !(schemaLabel(s).includes(q) && !kindPrefixFilter)) return "";
      const isOpen = expandedKinds.has(key) || Boolean(q || kindPrefixFilter);
      const isSel = selection && selection.type === "kind" && selection.key === key;
      const bulkKindBtn = (s.kind === "setting" && shownNodes.length > 0)
        ? `<button type="button" class="pnl-btn cx-kind-bulk-btn" style="margin-left:auto;font-size:0.65rem;padding:1px 7px;color:var(--status-success);border-color:var(--status-success-border);">Edit Settings (${shownNodes.length})</button>`
        : "";
      return `
        <div class="cx-kind">
          <div class="cx-row cx-kind-hdr ${isSel ? "sel" : ""}" data-kind="${escapeHtml(key)}">
            <span class="cx-caret">${isOpen ? "▾" : "▸"}</span>
            <span style="display:inline-flex;align-items:center;color:var(--muted);">${kindIconHtml(s.kind, 12)}</span>
            <span class="cx-label">${escapeHtml(schemaLabel(s))}</span>
            <span class="cx-sub">${shownNodes.length}${shownNodes.length !== s.node_count ? `/${s.node_count}` : ""} nodes • ${(s.fields || []).length} fields</span>
            ${bulkKindBtn}
          </div>
          ${isOpen ? `
            <div class="cx-chips">
              ${(s.fields || []).map(f => `<span class="cx-chip" title="present in ${f.present_in}/${s.node_count} nodes">${escapeHtml(f.key)} <small>${escapeHtml((f.types || []).join("|"))}</small></span>`).join("") || `<span class="cx-muted">no data keys</span>`}
            </div>
            ${shownNodes.slice(0, 200).map(c => `
              <div class="cx-row ${selection && selection.type === "node" && selection.class_path === c.class_path ? "sel" : ""}" data-cp="${escapeHtml(c.class_path)}" style="padding-left:26px;">
                <span style="display:inline-flex;align-items:center;color:var(--muted);">${kindIconHtml(c.kind, 12)}</span>
                <span class="cx-label">${escapeHtml(c.node_id)}</span>
                <span class="cx-pack-slot" data-pack-cp="${escapeHtml(c.class_path)}"></span>
                <span class="cx-sub">${escapeHtml(c.title || "")}</span>
              </div>`).join("")}
            ${shownNodes.length > 200 ? `<div class="cx-muted" style="padding-left:26px;">… ${shownNodes.length - 200} more (refine search)</div>` : ""}
          ` : ""}
        </div>`;
    }).join("");

    const tables = {};
    for (const c of physColumns) {
      if (c.table_role !== "runtime") continue;
      (tables[c.table_name] = tables[c.table_name] || []).push(c);
    }
    const tableRows = kindPrefixFilter ? "" : Object.keys(tables).sort()
      .filter(t => !q || t.includes(q) || tables[t].some(c => c.column_name.includes(q)))
      .map(t => {
        const isSel = selection && selection.type === "table" && selection.name === t;
        return `
          <div class="cx-row ${isSel ? "sel" : ""}" data-table="${escapeHtml(t)}">
            <span style="display:inline-flex;align-items:center;color:var(--muted);">${iconSpanHtml("table", { size: 12 })}</span><span class="cx-label">${escapeHtml(t)}</span>
            <span class="cx-sub">${tables[t].length} cols</span>
          </div>`;
      }).join("");
    return `
      ${filterBarHtml}
      <div class="cx-sec" style="display:flex;align-items:center;gap:5px;">${iconSpanHtml("layers", { size: 11 })} DECLARATIVE GRAPH — catalog_nodes VIRTUAL SCHEMAS</div>
      ${blocks || `<div class="cx-muted">No kinds match.</div>`}
      ${kindPrefixFilter ? "" : `<div class="cx-sec" style="margin-top:8px;display:flex;align-items:center;gap:5px;">${iconSpanHtml("database", { size: 11 })} PHYSICAL RUNTIME TABLES</div>${tableRows || `<div class="cx-muted">No tables match.</div>`}`}`;
  }

  // ── Cytoscape 2-Hop Ego & Filtering ────────────────────────────────────────
  function computeTwoHopEgoSet(centerCp) {
    const ego = new Set([centerCp]);
    const adj = new Map();

    const addEdge = (u, v) => {
      if (!adj.has(u)) adj.set(u, new Set());
      if (!adj.has(v)) adj.set(v, new Set());
      adj.get(u).add(v);
      adj.get(v).add(u);
    };

    for (const c of classes) {
      if (c.parent_class_path) addEdge(c.parent_class_path, c.class_path);
    }
    for (const e of allEdges) {
      if (e.source_class_path && e.target_class_path) addEdge(e.source_class_path, e.target_class_path);
    }

    // Hop 1
    const hop1 = adj.get(centerCp) || new Set();
    for (const n1 of hop1) ego.add(n1);

    // Hop 2
    for (const n1 of hop1) {
      const hop2 = adj.get(n1) || new Set();
      for (const n2 of hop2) ego.add(n2);
    }
    return ego;
  }

  // ── Cytoscape Graph View ───────────────────────────────────────────────────
  function renderGraphModeHtml() {
    const distinctDomains = Array.from(new Set(classes.map(c => c.domain).filter(Boolean))).sort();
    const domainClasses = classes.filter(c => selectedDomain === "all" || c.domain === selectedDomain);
    const domainKindCounts = new Map();
    for (const c of domainClasses) {
      domainKindCounts.set(c.kind, (domainKindCounts.get(c.kind) || 0) + 1);
    }

    const discoveredKinds = Array.from(new Set(classes.map(c => c.kind).filter(Boolean))).sort();

    const kindPillsHtml = discoveredKinds.map(k => {
      const count = domainKindCounts.get(k) || 0;
      const isActive = activeKinds ? activeKinds.has(k) : true;
      return `
        <button type="button" class="cx-kind-chip ${isActive ? "active" : ""}" data-kind-chip="${escapeHtml(k)}" style="display:inline-flex;align-items:center;gap:3px;padding:2px 7px;font-size:0.66rem;font-family:monospace;border-radius:999px;border:1px solid ${isActive ? "var(--accent-border)" : "var(--border)"};background:${isActive ? "var(--accent-soft)" : "var(--bg-panel)"};color:${isActive ? "var(--text)" : "var(--muted)"};cursor:pointer;user-select:none;">
          <span style="display:inline-flex;align-items:center;">${kindIconHtml(k, 11)}</span>
          <span>${escapeHtml(k)}</span>
          <span style="opacity:0.75;font-size:0.6rem;">(${count})</span>
        </button>`;
    }).join("");

    return `
      <div style="display:flex;flex-direction:column;width:100%;height:100%;gap:4px;">
        <div style="display:flex;align-items:center;gap:6px;padding:4px 6px;background:var(--bg-elevated);border-radius:4px;flex-wrap:wrap;border:1px solid var(--border);">
          <span style="font-weight:600;color:var(--muted);font-size:0.68rem;">Layout:</span>
          <select id="cx-cy-layout" style="font-size:0.7rem;padding:2px 6px;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;">
            <option value="cose" ${currentLayout === "cose" ? "selected" : ""}>Force-Directed (cose)</option>
            <option value="breadthfirst" ${currentLayout === "breadthfirst" ? "selected" : ""}>Hierarchy (breadthfirst)</option>
            <option value="concentric" ${currentLayout === "concentric" ? "selected" : ""}>Concentric (concentric)</option>
            <option value="circle" ${currentLayout === "circle" ? "selected" : ""}>Circle (circle)</option>
            <option value="grid" ${currentLayout === "grid" ? "selected" : ""}>Grid (grid)</option>
          </select>
          <span style="color:var(--border);">|</span>
          <label style="display:flex;align-items:center;gap:3px;font-size:0.68rem;color:var(--text-secondary);cursor:pointer;">
            <input type="checkbox" id="cx-cy-hier" ${showHierarchyEdges ? "checked" : ""} /> Hierarchy
          </label>
          <label style="display:flex;align-items:center;gap:3px;font-size:0.68rem;color:var(--text-secondary);cursor:pointer;">
            <input type="checkbox" id="cx-cy-sem" ${showSemanticEdges ? "checked" : ""} /> Semantic
          </label>
          <span style="color:var(--border);">|</span>
          <button type="button" id="cx-cy-ego" class="pnl-btn ${egoFilterActive ? "active" : ""}" style="font-size:0.68rem;padding:2px 8px;display:inline-flex;align-items:center;gap:4px;${egoFilterActive ? "color:var(--status-warn);border-color:var(--status-warn-border);background:var(--status-warn-bg);" : "color:var(--text-secondary);"}" title="Isolate 2-hop neighborhood of selected node">${iconSpanHtml("crosshair", { size: 11 })} 2-Hop Ego</button>
          <span style="flex:1;"></span>
          <button type="button" id="cx-cy-zoom-in" class="pnl-btn" style="padding:2px 7px;" title="Zoom In">+</button>
          <button type="button" id="cx-cy-zoom-out" class="pnl-btn" style="padding:2px 7px;" title="Zoom Out">−</button>
          <button type="button" id="cx-cy-fit" class="pnl-btn" style="padding:2px 7px;display:inline-flex;align-items:center;gap:3px;" title="Fit Graph">${iconSpanHtml("maximize-2", { size: 11 })} Fit</button>
        </div>

        <div style="display:flex;align-items:center;gap:6px;padding:3px 6px;background:var(--bg-subtle);border-radius:4px;flex-wrap:wrap;border:1px solid var(--border-subtle);">
          <span style="font-weight:600;color:var(--muted);font-size:0.68rem;">Domain:</span>
          <select id="cx-cy-domain" style="font-size:0.7rem;padding:2px 6px;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;">
            <option value="all" ${selectedDomain === "all" ? "selected" : ""}>All Domains (${classes.length})</option>
            ${distinctDomains.map(d => `<option value="${d}" ${selectedDomain === d ? "selected" : ""}>${d} (${classes.filter(c => c.domain === d).length})</option>`).join("")}
          </select>
          <span style="color:var(--border);">|</span>
          <span style="font-weight:600;color:var(--muted);font-size:0.68rem;">Kinds:</span>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;flex:1;">
            ${kindPillsHtml}
          </div>
          <button type="button" id="cx-cy-struct-only" class="pnl-btn" style="font-size:0.64rem;padding:1px 6px;color:var(--accent-text);border-color:var(--accent-border);" title="Show core structural kinds only">Structural Only</button>
          <button type="button" id="cx-cy-all-kinds" class="pnl-btn" style="font-size:0.64rem;padding:1px 6px;color:var(--status-success);border-color:var(--status-success-border);" title="Show all kinds">All Kinds</button>
        </div>

        <div id="cx-cy-canvas" style="width: 100%; min-height: 340px; flex: 1; position: relative; background: var(--dag-canvas-bg); border-radius: 6px; border: 1px solid var(--border); overflow: hidden;"></div>
      </div>`;
  }

  function runLayout(layoutName = currentLayout) {
    if (!isCyAlive()) return;
    if (activeLayout) {
      try { activeLayout.stop(); } catch (_) {}
      activeLayout = null;
    }
    const eles = typeof cyInstance.elements === "function" ? cyInstance.elements() : null;
    if (!eles || eles.length === 0) return;
    const options = {
      name: layoutName,
      animate: true,
      animationDuration: 350,
      fit: true,
      padding: 30
    };
    const w = Number(typeof cyInstance.width === "function" ? cyInstance.width() : NaN);
    const h = Number(typeof cyInstance.height === "function" ? cyInstance.height() : NaN);
    if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) {
      options.boundingBox = { x1: 0, y1: 0, w: 640, h: 360 };
    }
    if (layoutName === "breadthfirst") {
      options.directed = true;
      options.roots = instanceRoot ? [instanceRoot] : undefined;
      options.spacingFactor = 0.55;
      options.nodeDimensionsIncludeLabels = true;
    } else if (layoutName === "cose") {
      options.randomize = false;
      options.nodeRepulsion = 8000;
      options.idealEdgeLength = 60;
      options.edgeElasticity = 100;
      options.gravity = 80;
    } else if (layoutName === "concentric") {
      options.minNodeSpacing = 45;
    }
    try {
      activeLayout = cyInstance.layout(options);
      activeLayout.run();
    } catch (err) {
      activeLayout = null;
      console.warn("[ClassExplorer] Cytoscape layout skipped:", err?.message || err);
    }
  }

  function buildCytoscapeStylesheet() {
    const borderStrong = readCssToken("--border-strong", "#475569");
    const textColor = readCssToken("--text", "#f8fafc");
    const canvasBg = readCssToken("--dag-canvas-bg", readCssToken("--bg-canvas", "#111827"));
    const accentColor = readCssToken("--accent", "#38bdf8");
    const hierColor = readCssToken("--muted", "#64748b");
    const warnColor = readCssToken("--status-warn", "#eab308");
    const infoColor = readCssToken("--status-info", "#38bdf8");
    return [
      {
        selector: "node",
        style: {
          "shape": "round-rectangle",
          "width": "label",
          "height": 34,
          "padding": "6px",
          "background-color": "data(color)",
          "border-width": 1.5,
          "border-color": borderStrong,
          "label": "data(label)",
          "color": textColor,
          "font-size": "11px",
          "font-family": "monospace",
          "min-zoomed-font-size": 6,
          "text-valign": "center",
          "text-halign": "center",
          "text-background-opacity": 0.85,
          "text-background-color": canvasBg,
          "text-background-padding": "2px",
          "text-outline-width": 1.5,
          "text-outline-color": canvasBg,
          "text-max-width": "160px",
          "text-wrap": "ellipsis"
        }
      },
      {
        selector: "node:selected, node.selected",
        style: {
          "border-width": 3,
          "border-color": accentColor,
          "border-opacity": 1,
          "underlay-color": accentColor,
          "underlay-padding": "4px",
          "underlay-opacity": 0.25
        }
      },
      {
        selector: "edge",
        style: {
          "curve-style": "bezier",
          "target-arrow-shape": "triangle",
          "width": 1.5,
          "line-color": borderStrong,
          "target-arrow-color": borderStrong,
          "arrow-scale": 0.8
        }
      },
      {
        selector: "edge[type = 'hierarchy']",
        style: {
          "line-color": borderStrong,
          "target-arrow-color": hierColor,
          "line-style": "solid",
          "width": 1.5
        }
      },
      {
        selector: "edge[type = 'semantic']",
        style: {
          "line-color": warnColor,
          "target-arrow-color": warnColor,
          "line-style": "dashed",
          "width": 2
        }
      },
      {
        selector: "edge:selected, edge.selected, edge[type = 'semantic']:selected",
        style: {
          "label": "data(label)",
          "font-size": "9px",
          "font-family": "monospace",
          "color": warnColor,
          "text-background-opacity": 0.85,
          "text-background-color": canvasBg,
          "text-background-padding": "2px",
          "text-rotation": "autorotate",
          "line-color": infoColor,
          "target-arrow-color": infoColor,
          "width": 3
        }
      }
    ];
  }

  function mountCytoscape() {
    destroyCytoscape();
    if (!isMounted || !container) return;
    const cyEl = container?.querySelector("#cx-cy-canvas");
    if (!cyEl) return;
    if (typeof cyEl.isConnected === "boolean" && !cyEl.isConnected) {
      const gen = mountGen;
      if (typeof requestAnimationFrame === "function") {
        cyRafId = requestAnimationFrame(() => {
          cyRafId = null;
          if (isMounted && gen === mountGen && container && mode === "graph") {
            mountCytoscape();
          }
        });
      }
      return;
    }
    const cytoscape = getCytoscape();
    if (!cytoscape) {
      cyEl.innerHTML = `<div class="cx-err" style="margin:20px;">Cytoscape.js library is not loaded. Ensure /js/vendor/cytoscape.min.js is included.</div>`;
      return;
    }

    let egoSet = null;
    if (egoFilterActive && selection && selection.type === "node") {
      egoSet = computeTwoHopEgoSet(selection.class_path);
    }

    const filteredNodes = classes.filter(c => {
      if (c.kind === "context_anchor" && !search) return false;
      if (selectedDomain !== "all" && c.domain !== selectedDomain) return false;
      if (activeKinds && !activeKinds.has(c.kind)) return false;
      if (egoSet && !egoSet.has(c.class_path)) return false;
      return matchesSearch(c);
    });
    const nodeIds = new Set(filteredNodes.map(n => n.class_path));

    const elements = [];
    for (const c of filteredNodes) {
      let shortLabel = c.kind === "instance" ? c.class_path : c.class_path.split(".").pop();
      if (c.kind === "workflow" && c.parent_class_path && !nodeIds.has(c.parent_class_path)) {
        // Direct parent class is hidden: strip leading domain prefix to show contextual path e.g. memory.sift
        const parts = c.class_path.split(".");
        shortLabel = parts.length > 2 ? parts.slice(1).join(".") : parts.pop();
      }
      const rawNodeIcon = c.icon || (c.data && c.data.icon) || "";
      const icon = rawNodeIcon && !isRegisteredSvgIconName(rawNodeIcon) ? rawNodeIcon : kindIcon(c.kind);
      elements.push({
        group: "nodes",
        data: {
          id: c.class_path,
          label: `${icon} ${shortLabel}`,
          color: getNodeColor(c),
          kind: c.kind,
          title: c.title || shortLabel
        }
      });
    }

    if (showHierarchyEdges) {
      for (const c of filteredNodes) {
        let ancestor = c.parent_class_path;
        const seenAncestors = new Set();
        while (ancestor && !nodeIds.has(ancestor) && !seenAncestors.has(ancestor)) {
          seenAncestors.add(ancestor);
          const aNode = byPath.get(ancestor);
          ancestor = aNode ? aNode.parent_class_path : null;
        }
        if (ancestor && nodeIds.has(ancestor)) {
          elements.push({
            group: "edges",
            data: {
              id: `h_${ancestor}__${c.class_path}`,
              source: ancestor,
              target: c.class_path,
              type: "hierarchy"
            }
          });
        }
      }
    }

    if (showSemanticEdges) {
      for (const [src, edges] of semEdgesBySource.entries()) {
        if (!nodeIds.has(src)) continue;
        for (const e of edges) {
          if (nodeIds.has(e.target_class_path)) {
            elements.push({
              group: "edges",
              data: {
                id: `s_${src}__${e.rel_type}__${e.target_class_path}`,
                source: src,
                target: e.target_class_path,
                rel_type: e.rel_type,
                label: e.rel_type,
                type: "semantic"
              }
            });
          }
        }
      }
    }

    try {
      cyInstance = cytoscape({
        container: cyEl,
        elements,
        style: buildCytoscapeStylesheet(),
        layout: { name: "null" }
      });
    } catch (err) {
      cyInstance = null;
      cyEl.textContent = `Graph view could not initialize: ${err?.message || String(err)}`;
      return;
    }

    cyInstance.on("tap", "node", (evt) => {
      if (!isCyAlive()) return;
      const cp = evt.target.id();
      selection = { type: "node", class_path: cp };
      cyInstance.elements().removeClass("selected");
      evt.target.addClass("selected");
      renderInspector();
      if (egoFilterActive) {
        mountCytoscape();
      }
    });

    cyInstance.on("tap", "edge", (evt) => {
      if (!isCyAlive()) return;
      const ed = evt.target.data();
      selection = { type: "edge", data: ed };
      cyInstance.elements().removeClass("selected");
      evt.target.addClass("selected");
      renderInspector();
    });

    if (selection && selection.type === "node") {
      const selNode = cyInstance.$id(selection.class_path);
      if (selNode.length) selNode.addClass("selected");
    } else if (selection && selection.type === "edge" && selection.data?.id) {
      const selEdge = cyInstance.$id(selection.data.id);
      if (selEdge.length) selEdge.addClass("selected");
    }

    if (elements.length > 0) {
      runLayout(currentLayout);
    }

    if (typeof requestAnimationFrame === "function") {
      const gen = mountGen;
      cyRafId = requestAnimationFrame(() => {
        cyRafId = null;
        if (!isMounted || gen !== mountGen || !isCyAlive()) return;
        safeCyFit(25);
      });
    }
  }

  // ── Inspector ──────────────────────────────────────────────────────────────
  async function loadNode(cp) {
    if (nodeCache.has(cp)) return nodeCache.get(cp);
    const resp = await client.call("system/graph/get", { class_path: cp });
    const out = client.unwrapResult(resp);
    if (!out || !out.node) throw new Error((resp && resp.error) || `Node '${cp}' not found`);
    nodeCache.set(cp, out);
    return out;
  }

  function schemaForNodeKind(node) {
    return virtualSchemas.find(s => s.kind === node.kind && (node.kind !== "entity" || s.sub_domain === node.domain)) || null;
  }

  function copyButtonsHtml() {
    return `
      <div style="display:flex;gap:5px;flex-wrap:wrap;">
        <button type="button" class="pnl-btn cx-copy" data-copy="select" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("copy", { size: 11 })} Copy SQL SELECT</button>
        <button type="button" class="pnl-btn cx-copy" data-copy="upsert" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("copy", { size: 11 })} Copy SQL Upsert</button>
        <button type="button" class="pnl-btn cx-copy" data-copy="graph" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("copy", { size: 11 })} Copy Graph Call</button>
      </div>`;
  }

  let currentSnippets = null;

  async function handleDeleteEdge(src, tgt, rel) {
    const sNode = byPath.get(src);
    const tNode = byPath.get(tgt);
    if (isPackNodeSealed(sNode) || isPackNodeSealed(tNode)) {
      toast("Sealed commercial pack edges cannot be deleted.", true);
      return;
    }
    const confirmed = await uiConfirm({
      title: "Delete Semantic Edge",
      message: `Delete semantic edge?\n\n${src} --[${rel}]--> ${tgt}`,
      confirmLabel: "Delete Edge",
      danger: true
    });
    if (!confirmed) return;
    try {
      const resp = await client.call("system/class/edge_delete", {
        source_class_path: src,
        target_class_path: tgt,
        rel_type: rel
      });
      unwrapClientOrThrow(client, resp);
      toast(`Deleted edge ${src} → ${tgt}`);
      nodeCache.delete(src);
      nodeCache.delete(tgt);
      if (selection?.type === "edge" && selection.data?.source === src && selection.data?.target === tgt) {
        selection = null;
      }
      await refresh();
      if (mode === "graph" && isCyAlive()) {
        mountCytoscape();
      }
      renderInspector();
    } catch (err) {
      toast(`Failed to delete edge: ${err.message || String(err)}`, true);
    }
  }

  function openAddEdgeModal(srcNode) {
    if (typeof document === "undefined") return;
    const existing = document.getElementById("cx-edge-modal");
    if (existing) existing.remove();

    const targetOptions = classes
      .filter(c => c.class_path !== srcNode.class_path)
      .map(c => `<option value="${escapeHtml(c.class_path)}">${escapeHtml(c.class_path)} (${escapeHtml(c.kind)})</option>`)
      .join("");

    const backdrop = document.createElement("div");
    backdrop.id = "cx-edge-modal";
    backdrop.style.cssText = "position:fixed;inset:0;background:var(--bg-backdrop);backdrop-filter:blur(2px);z-index:10000;display:flex;align-items:center;justify-content:center;padding:16px;";
    backdrop.innerHTML = `
      <div style="background:var(--bg-panel);border:1px solid var(--border);border-radius:8px;width:100%;max-width:440px;box-shadow:var(--shadow-lg);display:flex;flex-direction:column;font-family:system-ui,-apple-system,sans-serif;color:var(--text);">
        <div style="display:flex;align-items:center;justify-content:space-between;padding:12px 16px;border-bottom:1px solid var(--border);background:var(--bg-elevated);border-radius:8px 8px 0 0;">
          <h3 style="margin:0;font-size:0.95rem;font-weight:600;display:flex;align-items:center;gap:6px;">
            ${iconSpanHtml("plus", { size: 13 })} Add Semantic Edge from <code style="color:var(--accent-text);">${escapeHtml(srcNode.class_path)}</code>
          </h3>
          <button type="button" id="cx-edge-modal-close" style="background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:1.1rem;padding:0 4px;display:inline-flex;align-items:center;">${iconSpanHtml("x", { size: 14 })}</button>
        </div>
        <form id="cx-edge-form" style="padding:16px;display:flex;flex-direction:column;gap:12px;margin:0;">
          <div>
            <label style="display:block;font-size:0.75rem;color:var(--text-secondary);margin-bottom:4px;">Relationship Type (rel_type) *</label>
            <input type="text" id="cx-edge-rel" required placeholder="e.g. chore, attaches_skill, semantic..." list="cx-edge-rel-list" style="width:100%;box-sizing:border-box;background:var(--bg-input);border:1px solid var(--border-strong);border-radius:4px;padding:6px 10px;color:var(--text);font-size:0.85rem;" />
            <datalist id="cx-edge-rel-list">
              <option value="inherits_from">
              <option value="chore">
              <option value="attaches_skill">
              <option value="calls_workflow">
              <option value="dispatches_substrate">
              <option value="semantic">
            </datalist>
          </div>
          <div>
            <label style="display:block;font-size:0.75rem;color:var(--text-secondary);margin-bottom:4px;">Target Class Path *</label>
            <input type="text" id="cx-edge-tgt" required placeholder="Search or select target node..." list="cx-edge-tgt-list" style="width:100%;box-sizing:border-box;background:var(--bg-input);border:1px solid var(--border-strong);border-radius:4px;padding:6px 10px;color:var(--text);font-size:0.85rem;" />
            <datalist id="cx-edge-tgt-list">
              ${targetOptions}
            </datalist>
          </div>
          <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:8px;">
            <button type="button" id="cx-edge-btn-cancel" class="pnl-btn" style="padding:6px 14px;">Cancel</button>
            <button type="submit" class="pnl-btn" style="padding:6px 14px;background:var(--accent);border-color:var(--accent-border);color:var(--text-inverse);font-weight:700;">Save Edge</button>
          </div>
        </form>
      </div>
    `;

    document.body.appendChild(backdrop);
    hydrateSvgIcons(backdrop);

    const close = () => backdrop.remove();
    backdrop.querySelector("#cx-edge-modal-close").addEventListener("click", close);
    backdrop.querySelector("#cx-edge-btn-cancel").addEventListener("click", close);
    backdrop.addEventListener("click", (e) => { if (e.target === backdrop) close(); });

    backdrop.querySelector("#cx-edge-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const rel = backdrop.querySelector("#cx-edge-rel").value.trim();
      const tgt = backdrop.querySelector("#cx-edge-tgt").value.trim();
      if (!rel || !tgt) return;
      try {
        const resp = await client.call("system/class/edge_save", {
          source_class_path: srcNode.class_path,
          target_class_path: tgt,
          rel_type: rel
        });
        unwrapClientOrThrow(client, resp);
        toast(`Added edge ${srcNode.class_path} --[${rel}]--> ${tgt}`);
        close();
        nodeCache.delete(srcNode.class_path);
        nodeCache.delete(tgt);
        await refresh();
        if (mode === "graph" && isCyAlive()) {
          mountCytoscape();
        }
        renderInspector();
      } catch (err) {
        toast(`Failed to save edge: ${err.message || String(err)}`, true);
      }
    });
  }

  async function renderInspector() {
    const gen = mountGen;
    if (!isMounted || !container) return;
    const el = container?.querySelector("#cx-inspector-body");
    if (!el) return;
    currentSnippets = null;
    if (!selection) {
      el.innerHTML = `<div class="cx-muted">Select a node, kind or runtime table to inspect lineage, edges, live data fields and generate ready-to-run SQL / workflow steps.</div>`;
      return;
    }
    if (selection.type === "table") {
      const cols = physColumns.filter(c => c.table_name === selection.name).sort((a, b) => a.ordinal_position - b.ordinal_position);
      currentSnippets = { select: buildRuntimeTableSelectSql(selection.name, cols) };
      el.innerHTML = `
        <div class="cx-ihdr"><span style="display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("table", { size: 13 })} ${escapeHtml(selection.name)}</span><span class="cx-badge">runtime table</span></div>
        <div style="display:flex;gap:5px;"><button type="button" class="pnl-btn cx-copy" data-copy="select" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("copy", { size: 11 })} Copy SQL SELECT</button></div>
        <table class="cx-tbl">${cols.map(c => `<tr><td>${escapeHtml(c.column_name)}</td><td>${escapeHtml(c.udt_name || c.data_type)}</td><td>${c.is_nullable ? "" : "NOT NULL"}</td></tr>`).join("")}</table>`;
      hydrateSvgIcons(el);
      bindCopy(el);
      return;
    }
    if (selection.type === "kind") {
      const s = virtualSchemas.find(x => schemaKey(x) === selection.key);
      if (!s) { el.innerHTML = `<div class="cx-err">Kind not found.</div>`; return; }
      currentSnippets = {
        select: buildSelectSql(s, { byNode: false }),
        upsert: buildUpsertSql(s),
        graph: JSON.stringify(buildGraphCallStep(s), null, 2)
      };
      el.innerHTML = `
        <div class="cx-ihdr"><span style="display:inline-flex;align-items:center;gap:5px;">${kindIconHtml(s.kind, 13)} ${escapeHtml(schemaLabel(s))}</span><span class="cx-badge">${s.node_count} nodes</span></div>
        ${copyButtonsHtml()}
        <table class="cx-tbl">
          <tr><th>data key</th><th>json type</th><th>present</th></tr>
          ${(s.fields || []).map(f => `<tr><td>${escapeHtml(f.key)}</td><td>${escapeHtml((f.types || []).join(" | "))}</td><td>${f.present_in}/${s.node_count}</td></tr>`).join("")}
        </table>`;
      hydrateSvgIcons(el);
      bindCopy(el);
      return;
    }

    if (selection.type === "edge") {
      const ed = selection.data || {};
      const src = ed.source || "";
      const tgt = ed.target || "";
      const rel = ed.rel_type || ed.label || "";
      const edgeType = ed.type || "semantic";
      const srcNode = byPath.get(src);
      const tgtNode = byPath.get(tgt);
      const srcLocked = srcNode ? !!srcNode.is_locked : false;
      const srcSealed = isPackNodeSealed(srcNode);
      const edgeSealed = srcSealed || isPackNodeSealed(tgtNode);
      const isAdmin = client.role === "admin";

      const lockBtnHtml = isAdmin && srcNode ? `
        <button type="button" class="pnl-btn cx-edge-toggle-src-lock" data-src="${escapeHtml(src)}" style="font-size:0.68rem;padding:2px 8px;display:inline-flex;align-items:center;gap:4px;color:${srcLocked ? "var(--status-danger);border-color:var(--status-danger-border)" : "var(--status-success);border-color:var(--status-success-border)"};" title="${srcLocked ? `Click to unlock source node (${src})` : `Click to lock source node (${src})`}">
          ${srcLocked ? `${iconSpanHtml("lock", { size: 11 })} Source Locked (${escapeHtml(src)})` : `${iconSpanHtml("unlock", { size: 11 })} Source Unlocked (${escapeHtml(src)})`}
        </button>` : (srcLocked ? `<span title="Source node locked" style="opacity:0.7;display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("lock", { size: 11 })} Source Locked</span>` : "");

      const deleteBtnHtml = (isAdmin && edgeType === "semantic") ? `
        <button type="button" class="pnl-btn cx-edge-delete" data-src="${escapeHtml(src)}" data-tgt="${escapeHtml(tgt)}" data-rel="${escapeHtml(rel)}"
          ${srcLocked ? `disabled title="Unlock source node (${escapeHtml(src)}) first to delete this edge" style="font-size:0.68rem;padding:2px 8px;opacity:0.4;cursor:not-allowed;color:var(--muted);border-color:var(--border);display:inline-flex;align-items:center;gap:4px;"` : `style="font-size:0.68rem;padding:2px 8px;color:var(--status-danger);border-color:var(--status-danger-border);display:inline-flex;align-items:center;gap:4px;" title="Delete semantic edge"`}
        >${iconSpanHtml("trash", { size: 11 })} Delete Edge</button>` : "";

      el.innerHTML = `
        <div class="cx-ihdr">
          <span style="display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("external-link", { size: 12 })} Edge: ${escapeHtml(src)} → ${escapeHtml(tgt)}</span>
          <span class="cx-badge" style="border-color:var(--status-warn-border);color:var(--status-warn);">${escapeHtml(rel || edgeType)}</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:4px 0 8px 0;">
          ${lockBtnHtml}
          ${deleteBtnHtml}
        </div>
        <div class="cx-kv">
          <div><b>relationship</b> <span class="cx-badge" style="border-color:var(--status-warn-border);color:var(--status-warn);">${escapeHtml(rel)}</span> • <b>category</b> ${escapeHtml(edgeType)}</div>
          <div><b>source node</b> ${srcNode ? `<a href="#" class="cx-nav" data-cp="${escapeHtml(src)}">${escapeHtml(src)}</a> (${escapeHtml(srcNode.kind)})` : escapeHtml(src)}${srcLocked ? " • locked" : " • unlocked"}</div>
          <div><b>target node</b> ${tgtNode ? `<a href="#" class="cx-nav" data-cp="${escapeHtml(tgt)}">${escapeHtml(tgt)}</a> (${escapeHtml(tgtNode.kind)})` : escapeHtml(tgt)}</div>
        </div>
        ${edgeType === "hierarchy" ? `<div class="cx-muted" style="margin-top:8px;">This is a structural hierarchy edge (derived from <code>parent_class_path</code>). To reparent, edit the target node.</div>` : ""}
      `;
      hydrateSvgIcons(el);

      el.querySelectorAll(".cx-nav").forEach(a => a.addEventListener("click", (ev) => {
        ev.preventDefault();
        navigateTo(a.dataset.cp);
      }));

      if (srcSealed) {
        const srcLockBtn = el.querySelector(".cx-edge-toggle-src-lock");
        if (srcLockBtn) {
          srcLockBtn.disabled = true;
          srcLockBtn.style.opacity = "0.4";
          srcLockBtn.style.cursor = "not-allowed";
          srcLockBtn.style.color = "var(--muted)";
          srcLockBtn.style.borderColor = "var(--border)";
          srcLockBtn.title = `Source node (${src}) is sealed by a commercial pack and cannot be unlocked.`;
        }
      }
      if (edgeSealed) {
        const edgeDelBtn = el.querySelector(".cx-edge-delete");
        if (edgeDelBtn) {
          edgeDelBtn.disabled = true;
          edgeDelBtn.style.opacity = "0.4";
          edgeDelBtn.style.cursor = "not-allowed";
          edgeDelBtn.style.color = "var(--muted)";
          edgeDelBtn.style.borderColor = "var(--border)";
          edgeDelBtn.title = "Edges involving sealed commercial pack nodes cannot be deleted.";
        }
      }

      el.querySelector(".cx-edge-toggle-src-lock")?.addEventListener("click", async () => {
        if (!srcNode) return;
        if (srcSealed) {
          toast("[1005] Sealed commercial pack source node cannot be unlocked.", true);
          return;
        }
        try {
          const resp = await client.call("system/class/save", {
            class_path: srcNode.class_path,
            parent_class_path: srcNode.parent_class_path || null,
            node_id: srcNode.node_id,
            kind: srcNode.kind,
            domain: srcNode.domain,
            tier: srcNode.tier,
            title: srcNode.title,
            description: srcNode.description,
            enabled: srcNode.enabled,
            allowed_surfaces: srcNode.allowed_surfaces,
            input_schema: srcNode.input_schema,
            output_schema: srcNode.output_schema,
            data: srcNode.data || {},
            is_locked: !srcNode.is_locked
          });
          unwrapClientOrThrow(client, resp);
          srcNode.is_locked = !srcNode.is_locked;
          toast(`Source node '${srcNode.class_path}' ${srcNode.is_locked ? "locked" : "unlocked"}`);
          nodeCache.delete(srcNode.class_path);
          renderInspector();
        } catch (err) {
          toast(`Failed to toggle source lock: ${err.message || String(err)}`, true);
        }
      });

      el.querySelector(".cx-edge-delete")?.addEventListener("click", async () => {
        await handleDeleteEdge(src, tgt, rel);
      });

      return;
    }

    if (selection.type === "settings_bulk") {
      const isAdmin = client.role === "admin";
      const parentCp = selection.parent_cp || selection.domain;
      const domSlug = selection.domain || (parentCp === instanceRoot ? "all" : parentCp.split(".")[0]);
      const filterSet = Array.isArray(selection.filter_class_paths) ? new Set(selection.filter_class_paths) : null;
      const bulkTitle = selection.title || parentCp || domSlug;
      el.innerHTML = `<div class="cx-muted">Loading settings for ${escapeHtml(bulkTitle)}…</div>`;
      const descNodes = filterSet
        ? classes.filter(c => c.kind === "setting" && c.enabled !== false && filterSet.has(c.class_path))
        : getDescendantSettings(parentCp);
      const descSet = new Set(descNodes.map(c => c.class_path));
      const targetDomains = Array.from(new Set(
        descNodes.map(c => c.domain || c.class_path.split(".")[0]).filter(Boolean)
      ));
      if (!targetDomains.length && domSlug && domSlug !== "all") {
        targetDomains.push(domSlug);
      }

      let rows = [];
      let activeMode = "";
      try {
        if (isAdmin) {
          const domainResps = await Promise.all(targetDomains.map(d => client.call("system/settings/list", { domain: d })));
          const allSettings = [];
          for (const resp of domainResps) {
            const out = unwrapClientOrThrow(client, resp);
            if (Array.isArray(out?.settings)) allSettings.push(...out.settings);
          }
          rows = allSettings.filter(s => {
            if (!s || !s.class_path || s.class_path === "system.default.setting") return false;
            if (filterSet) return filterSet.has(s.class_path);
            if (parentCp === instanceRoot || parentCp === "all") return true;
            if (descSet.has(s.class_path)) return true;
            return !parentCp || parentCp === domSlug || s.parent_class_path === parentCp || s.class_path.startsWith(`${parentCp}.`);
          });
          activeMode = String(rows.find(r => r.active_mode)?.active_mode || "");
        } else {
          const fallbackList = descNodes.length
            ? descNodes
            : classes.filter(c => c.kind === "setting" && c.enabled !== false && c.class_path !== "system.default.setting" && (c.parent_class_path === parentCp || (parentCp === domSlug && c.domain === domSlug)));
          rows = fallbackList.map(c => ({
            class_path: c.class_path,
            parent_class_path: c.parent_class_path,
            domain: c.domain || c.class_path.split(".")[0],
            title: c.title,
            description: c.description || c.data?.description || "",
            value_type: c.data?.value_type || "string",
            value: c.data?.value,
            effective_value: c.data?.value,
            effective_source: "base",
            allowed_values: c.data?.allowed_values,
            min: c.data?.min,
            max: c.data?.max,
            is_locked: Boolean(c.is_locked)
          }));
        }
      } catch (err) {
        if (isMounted && gen === mountGen && selection?.type === "settings_bulk" && selection.parent_cp === parentCp) {
          el.innerHTML = `<div class="cx-err">${escapeHtml(err.message || String(err))}</div>`;
        }
        return;
      }
      if (!isMounted || !container || gen !== mountGen || !selection || selection.type !== "settings_bulk" || selection.parent_cp !== parentCp) return;

      rows = rows.slice().sort((a, b) =>
        String(a.parent_class_path || a.domain || "").localeCompare(String(b.parent_class_path || b.domain || ""))
        || a.class_path.localeCompare(b.class_path)
      );

      const groupsMap = new Map();
      for (const r of rows) {
        const gKey = String(r.parent_class_path || r.domain || "other");
        if (!groupsMap.has(gKey)) groupsMap.set(gKey, []);
        groupsMap.get(gKey).push(r);
      }

      const rowsHtml = rows.length
        ? Array.from(groupsMap.entries()).map(([gKey, gRows]) => {
            const groupHdr = `
              <tr class="cx-bulk-group-hdr" data-group-key="${escapeHtml(gKey)}">
                <td colspan="3"><span style="display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("folder", { size: 11 })} ${escapeHtml(gKey)} (${gRows.length})</span></td>
              </tr>`;
            const itemRows = gRows.map(r => {
              const shortKey = r.class_path.split(".").pop();
              const isOverridden = r.effective_source && r.effective_source !== "base";
              const ovBadge = isOverridden
                ? `<span class="cx-badge" style="border-color:var(--accent-border);color:var(--accent-text);display:inline-flex;align-items:center;gap:3px;" title="${escapeHtml(r.effective_source)}">${iconSpanHtml("zap", { size: 10 })} ${escapeHtml(activeMode || "mode")}: ${escapeHtml(JSON.stringify(r.effective_value))}</span>`
                : "";
              const lockBadge = r.is_locked ? `<span title="Locked setting" style="color:var(--muted);display:inline-flex;align-items:center;">${iconSpanHtml("lock", { size: 11 })}</span>` : "";
              const rangeHint = (r.min !== undefined && r.min !== null) || (r.max !== undefined && r.max !== null)
                ? ` (${r.min !== undefined && r.min !== null ? `min ${r.min}` : ""}${r.max !== undefined && r.max !== null ? `, max ${r.max}` : ""})`
                : "";
              const searchBlob = `${r.class_path} ${r.title || ""} ${r.description || ""} ${gKey}`.toLowerCase();
              return `
                <tr class="cx-bulk-row" data-cp="${escapeHtml(r.class_path)}" data-group-key="${escapeHtml(gKey)}" data-locked="${r.is_locked ? "1" : "0"}" data-search="${escapeHtml(searchBlob)}">
                  <td style="vertical-align:top;padding:6px;">
                    <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
                      <a href="#" class="cx-nav" data-cp="${escapeHtml(r.class_path)}" style="font-family:monospace;font-weight:700;">${escapeHtml(shortKey)}</a>
                      ${lockBadge}${ovBadge}
                    </div>
                    <div style="font-size:0.68rem;color:var(--muted);margin-top:2px;">${escapeHtml(r.description || r.title || "")}</div>
                  </td>
                  <td style="vertical-align:top;padding:6px;white-space:nowrap;font-family:monospace;font-size:0.69rem;color:var(--accent-text);">
                    ${escapeHtml(String(r.value_type || "string"))}${escapeHtml(rangeHint)}
                  </td>
                  <td style="vertical-align:top;padding:6px;min-width:190px;">
                    ${renderTypedSettingControlHtml(r, r.value, "cx-bulk-inp", r.class_path, !isAdmin || Boolean(r.is_locked), { workpools: cxWorkpools, profiles: cxProfiles })}
                  </td>
                </tr>`;
            }).join("");
            return `${groupHdr}${itemRows}`;
          }).join("")
        : `<tr><td colspan="3" class="cx-muted">No settings found under ${escapeHtml(bulkTitle)}.</td></tr>`;

      el.innerHTML = `
        <div class="cx-bulk-sticky-bar">
          <div class="cx-ihdr" style="width:100%;">
            <span style="display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("sliders", { size: 13 })} Settings Editor — ${escapeHtml(bulkTitle)}</span>
            <span id="cx-bulk-match-count" class="cx-badge">${rows.length} / ${rows.length} settings</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;width:100%;">
            <input id="cx-bulk-search" type="search" placeholder="Filter settings by key, title, or subclass..." style="flex:1 1 200px;min-width:170px;height:28px;box-sizing:border-box;padding:4px 8px;font-size:0.72rem;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:5px;" />
            <label style="display:inline-flex;align-items:center;gap:4px;font-size:0.71rem;color:var(--text-secondary);cursor:pointer;white-space:nowrap;">
              <input id="cx-bulk-only-modified" type="checkbox" style="width:auto;margin:0;" /> Modified
            </label>
            <label style="display:inline-flex;align-items:center;gap:4px;font-size:0.71rem;color:var(--text-secondary);cursor:pointer;white-space:nowrap;">
              <input id="cx-bulk-only-unlocked" type="checkbox" style="width:auto;margin:0;" /> Unlocked
            </label>
            <span id="cx-bulk-dirty" style="font-size:0.71rem;color:var(--muted);margin-left:auto;white-space:nowrap;">${isAdmin ? "Edit values below, then save." : "Read-only (admin role required)."}</span>
            ${isAdmin ? `<button id="cx-bulk-save" type="button" class="pnl-btn" disabled style="padding:4px 12px;height:28px;background:var(--accent);border-color:var(--accent-border);color:var(--text-inverse);font-weight:700;opacity:0.45;display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${iconSpanHtml("save", { size: 11 })} Save Changes</button>` : ""}
          </div>
        </div>
        <div style="padding:8px 10px 14px 10px;">
        <table class="cx-tbl" style="width:100%;">
          <tr><th style="text-align:left;">Setting</th><th style="text-align:left;">Type</th><th style="text-align:left;">Base Value</th></tr>
          ${rowsHtml}
        </table>
        </div>`;
      hydrateSvgIcons(el);

      el.querySelectorAll(".cx-nav").forEach(a => a.addEventListener("click", (ev) => {
        ev.preventDefault();
        navigateTo(a.dataset.cp);
      }));

      const rowByCp = new Map(rows.map(r => [r.class_path, r]));
      const saveBtn = el.querySelector("#cx-bulk-save");
      const dirtyEl = el.querySelector("#cx-bulk-dirty");
      const bulkSearchInp = el.querySelector("#cx-bulk-search");
      const onlyModCb = el.querySelector("#cx-bulk-only-modified");
      const onlyUnlockedCb = el.querySelector("#cx-bulk-only-unlocked");
      const matchCountEl = el.querySelector("#cx-bulk-match-count");
      const editedRawByCp = new Map();

      el.querySelectorAll(".cx-bulk-inp").forEach(ctrl => {
        const rcp = ctrl.dataset?.cp;
        const r = rowByCp.get(rcp);
        if (r && !r.is_locked) {
          editedRawByCp.set(rcp, readTypedSettingControlRaw(ctrl, r));
        }
        if (ctrl.tagName === "TEXTAREA" && ctrl.parentElement && typeof document !== "undefined" && typeof document.createDocumentFragment === "function") {
          attachUniversalExpandButton(ctrl, { title: `Edit ${rcp || "Setting"}`, language: "json" });
        }
      });

      const collectBulkState = () => {
        const edited = {};
        el.querySelectorAll(".cx-bulk-inp").forEach(ctrl => {
          const rcp = ctrl.dataset?.cp;
          const r = rowByCp.get(rcp);
          if (r && !r.is_locked) {
            editedRawByCp.set(rcp, readTypedSettingControlRaw(ctrl, r));
          }
        });
        for (const r of rows) {
          if (!r || r.is_locked || !r.class_path) continue;
          if (editedRawByCp.has(r.class_path)) {
            edited[r.class_path] = editedRawByCp.get(r.class_path);
          }
        }
        return buildBulkSettingsDiff(rows, edited);
      };

      const applyBulkFilter = () => {
        const qBulk = String(bulkSearchInp?.value || "").trim().toLowerCase();
        const wantMod = Boolean(onlyModCb?.checked);
        const wantUnlocked = Boolean(onlyUnlockedCb?.checked);
        const { updates } = collectBulkState();
        const dirtySet = new Set(updates.map(u => u.class_path));
        const visibleGroups = new Set();
        let visCount = 0;

        el.querySelectorAll(".cx-bulk-row").forEach(tr => {
          const cpRow = tr.dataset?.cp || "";
          const grpKey = tr.dataset?.groupKey || "";
          const isLockedRow = tr.dataset?.locked === "1";
          const hay = tr.dataset?.search || cpRow.toLowerCase();
          const show = (!qBulk || hay.includes(qBulk))
            && (!wantMod || dirtySet.has(cpRow))
            && (!wantUnlocked || !isLockedRow);
          if (tr.style) tr.style.display = show ? "" : "none";
          if (show) {
            visCount++;
            if (grpKey) visibleGroups.add(grpKey);
          }
        });
        el.querySelectorAll(".cx-bulk-group-hdr").forEach(gh => {
          const gKey = gh.dataset?.groupKey || "";
          if (gh.style) gh.style.display = visibleGroups.has(gKey) ? "" : "none";
        });
        if (matchCountEl) {
          matchCountEl.textContent = `${visCount} / ${rows.length} settings`;
        }
      };

      const updateDirtyUi = () => {
        const { updates, errors } = collectBulkState();
        if (saveBtn) {
          const canSave = updates.length > 0 && errors.length === 0;
          saveBtn.disabled = !canSave;
          saveBtn.style.opacity = canSave ? "1" : "0.45";
        }
        if (dirtyEl) {
          if (errors.length > 0) {
            dirtyEl.style.color = "var(--status-danger)";
            dirtyEl.textContent = errors[0];
          } else if (updates.length > 0) {
            dirtyEl.style.color = "var(--status-success)";
            dirtyEl.textContent = `${updates.length} setting(s) modified`;
          } else {
            dirtyEl.style.color = "var(--muted)";
            dirtyEl.textContent = isAdmin ? "No pending changes." : "Read-only view.";
          }
        }
        applyBulkFilter();
      };

      el.querySelectorAll(".cx-bulk-inp").forEach(ctrl => {
        const syncCtrl = () => {
          const rcp = ctrl.dataset?.cp;
          const r = rowByCp.get(rcp);
          if (r && !r.is_locked) {
            editedRawByCp.set(rcp, readTypedSettingControlRaw(ctrl, r));
          }
          updateDirtyUi();
        };
        ctrl.addEventListener("input", syncCtrl);
        ctrl.addEventListener("change", syncCtrl);
      });

      bulkSearchInp?.addEventListener("input", applyBulkFilter);
      onlyModCb?.addEventListener("change", applyBulkFilter);
      onlyUnlockedCb?.addEventListener("change", applyBulkFilter);

      if (saveBtn) {
        saveBtn.addEventListener("click", async () => {
          const { updates, errors } = collectBulkState();
          if (errors.length > 0) {
            uiToast(errors[0], "error");
            return;
          }
          if (updates.length === 0) return;
          saveBtn.disabled = true;
          try {
            const byDomain = new Map();
            for (const u of updates) {
              const r = rowByCp.get(u.class_path);
              const d = r?.domain || u.class_path.split(".")[0];
              if (!byDomain.has(d)) byDomain.set(d, []);
              byDomain.get(d).push(u);
            }
            for (const [grpDom, grpUpdates] of byDomain.entries()) {
              const resp = await client.call("system/settings/bulk_update", { domain: grpDom, updates: grpUpdates });
              unwrapClientOrThrow(client, resp);
            }
            const domList = Array.from(byDomain.keys());
            uiToast(`Updated ${updates.length} setting(s) across ${domList.join(", ")}.`, "success");
            nodeCache.clear();
            await refresh();
            if (byDomain.has("system")) bus.emit("system:mode:updated");
          } catch (err) {
            uiToast(`Bulk update failed: ${err.message || String(err)}`, "error");
          } finally {
            updateDirtyUi();
          }
        });
      }
      return;
    }

    const cp = selection.class_path;
    el.innerHTML = `<div class="cx-muted">Loading ${escapeHtml(cp)}…</div>`;
    let got;
    try {
      got = await loadNode(cp);
    } catch (err) {
      if (isMounted && gen === mountGen && selection && selection.class_path === cp) el.innerHTML = `<div class="cx-err">${escapeHtml(err.message)}</div>`;
      return;
    }
    if (!isMounted || !container || gen !== mountGen || !selection || selection.type !== "node" || selection.class_path !== cp) return;
    const node = got.node;
    const cachedNode = byPath.get(node.class_path);
    const effectivePackSeal = node.pack_seal || (cachedNode ? cachedNode.pack_seal : null);
    if (!node.pack_seal && effectivePackSeal) {
      node.pack_seal = effectivePackSeal;
    }
    const nodeSealed = isPackNodeSealed(node);
    const tamperedMap = bus.getState?.("tamperedPackNodes", {}) || {};
    const nodeTampered = Boolean(tamperedMap[node.class_path]);
    const data = node.data && typeof node.data === "object" && !Array.isArray(node.data) ? node.data : {};
    const kindSchema = schemaForNodeKind(node);
    const selSchema = kindSchema || schemaFromNode(node);
    currentSnippets = {
      select: buildSelectSql(selSchema, { byNode: true }),
      upsert: buildUpsertSql(selSchema),
      graph: JSON.stringify(buildGraphCallStep(node), null, 2)
    };
    const edges = Array.isArray(got.edges) ? got.edges : [];
    const outgoing = edges.filter(e => e.source_class_path === node.class_path);
    const incoming = edges.filter(e => e.target_class_path === node.class_path);
    const edgeList = (list, dir) => list.length ? list.map(e => {
      const other = dir === "out" ? e.target_class_path : e.source_class_path;
      const known = byPath.has(other);
      const srcNode = byPath.get(e.source_class_path);
      const tgtNode = byPath.get(e.target_class_path);
      const srcLocked = srcNode ? !!srcNode.is_locked : false;
      const edgeSealed = isPackNodeSealed(srcNode) || isPackNodeSealed(tgtNode);
      const edgeBlocked = srcLocked || edgeSealed;
      const blockTitle = edgeSealed
        ? "Sealed commercial pack edges cannot be deleted"
        : `Unlock source node (${e.source_class_path}) first to delete this edge`;
      const delBtn = isAdmin ? `
        <button type="button" class="pnl-btn cx-del-edge" data-src="${escapeHtml(e.source_class_path)}" data-tgt="${escapeHtml(e.target_class_path)}" data-rel="${escapeHtml(e.rel_type)}"
          ${edgeBlocked ? `disabled title="${escapeHtml(blockTitle)}" style="font-size:0.65rem;padding:0 5px;margin-left:auto;opacity:0.4;cursor:not-allowed;color:var(--muted);border-color:var(--border);display:inline-flex;align-items:center;"` : `style="font-size:0.65rem;padding:0 5px;margin-left:auto;color:var(--status-danger);border-color:var(--status-danger-border);display:inline-flex;align-items:center;" title="Delete edge"`}
        >${iconSpanHtml("x", { size: 10 })}</button>` : "";
      return `<div class="cx-erow" style="display:flex;align-items:center;gap:6px;">
        <span class="cx-badge" style="border-color:var(--status-warn-border);color:var(--status-warn);">${escapeHtml(e.rel_type)}</span>
        <span>${dir === "out" ? "→" : "←"}</span>
        ${known ? `<a href="#" class="cx-nav" data-cp="${escapeHtml(other)}">${escapeHtml(other)}</a>` : `<span style="color:var(--muted);">${escapeHtml(other)}</span>`}
        ${delBtn}
      </div>`;
    }).join("") : `<div class="cx-muted">none</div>`;
    const isAdmin = client.role === "admin";
    const redacted = Boolean(got.data_redacted);

    // Guard 2: Disable both Edit and Delete when is_locked = true
    const lockBtnHtml = isAdmin ? `
      <button type="button" class="pnl-btn cx-toggle-lock" style="font-size:0.68rem;padding:2px 8px;display:inline-flex;align-items:center;gap:4px;color:${node.is_locked ? "var(--status-danger);border-color:var(--status-danger-border)" : "var(--status-success);border-color:var(--status-success-border)"};" title="${node.is_locked ? "Click to unlock node" : "Click to lock node"}">
        ${node.is_locked ? `${iconSpanHtml("lock", { size: 11 })} Locked` : `${iconSpanHtml("unlock", { size: 11 })} Unlocked`}
      </button>` : (node.is_locked ? `<span title="Locked" style="opacity:0.7;display:inline-flex;align-items:center;">${iconSpanHtml("lock", { size: 11 })}</span>` : "");

    const editBtnHtml = isAdmin ? `
      <button type="button" class="pnl-btn cx-node-edit" ${node.is_locked ? 'disabled title="Unlock this node first to edit or delete" style="font-size:0.68rem;padding:2px 8px;opacity:0.4;cursor:not-allowed;color:var(--muted);border-color:var(--border);display:inline-flex;align-items:center;gap:4px;"' : 'style="font-size:0.68rem;padding:2px 8px;color:var(--accent-text);border-color:var(--accent-border);display:inline-flex;align-items:center;gap:4px;" title="Edit catalog node"'} >${iconSpanHtml("edit", { size: 11 })} Edit</button>` : "";

    const deleteBtnHtml = isAdmin ? `
      <button type="button" class="pnl-btn cx-node-delete" ${node.is_locked ? 'disabled title="Unlock this node first to edit or delete" style="font-size:0.68rem;padding:2px 8px;opacity:0.4;cursor:not-allowed;color:var(--muted);border-color:var(--border);display:inline-flex;align-items:center;gap:4px;"' : 'style="font-size:0.68rem;padding:2px 8px;color:var(--status-danger);border-color:var(--status-danger-border);display:inline-flex;align-items:center;gap:4px;" title="Delete catalog node"'} >${iconSpanHtml("trash", { size: 11 })} Delete</button>` : "";

    const canTuneSetting = node.kind === "setting" && !node.is_locked && !nodeSealed && (
      isAdmin || (client.principalId && node.class_path.startsWith(`identity.user.${client.principalId}.`))
    );
    const settingInspectorHtml = node.kind === "setting" ? `
      <div class="cx-sec" style="display:flex;align-items:center;justify-content:space-between;">
        <span style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("sliders", { size: 11 })} SETTING CONFIGURATION</span>
        ${canTuneSetting ? `<button type="button" class="pnl-btn cx-setting-tune" style="font-size:0.66rem;padding:1px 8px;color:var(--status-success);border-color:var(--status-success-border);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("sliders", { size: 11 })} Edit Value</button>` : ""}
      </div>
      <div class="cx-kv" style="background:var(--status-success-bg);border:1px solid var(--status-success-border);border-radius:6px;padding:6px 8px;margin-bottom:6px;">
        <div><b>value_type</b> <span style="font-family:monospace;color:var(--accent-text);">${escapeHtml(String(data.value_type || "string"))}</span></div>
        <div><b>value</b> <span style="font-family:monospace;color:var(--status-success);font-weight:700;">${escapeHtml(JSON.stringify(data.value))}</span></div>
        ${data.min !== undefined || data.max !== undefined ? `<div><b>range</b> <span style="font-family:monospace;">${data.min !== undefined ? `min=${escapeHtml(String(data.min))}` : ""} ${data.max !== undefined ? `max=${escapeHtml(String(data.max))}` : ""}</span></div>` : ""}
        ${Array.isArray(data.allowed_values) && data.allowed_values.length > 0 ? `<div><b>allowed_values</b> <span style="font-family:monospace;">${escapeHtml(JSON.stringify(data.allowed_values))}</span></div>` : ""}
        ${data.description ? `<div style="color:var(--muted);">${escapeHtml(String(data.description))}</div>` : ""}
      </div>` : "";

    const isBaseSystemMode = node.kind === "mode" && node.class_path.startsWith("system.mode.");
    let modeStatus = null;
    let modeLoadError = "";
    if (isBaseSystemMode) {
      try {
        const msResp = await client.call("system/mode/status", {});
        const msOut = unwrapClientOrThrow(client, msResp);
        modeStatus = msOut?.result || msOut || null;
      } catch (msErr) {
        modeLoadError = msErr?.message || String(msErr);
      }
      if (!isMounted || !container || gen !== mountGen || !selection || selection.type !== "node" || selection.class_path !== cp) return;
    }
    const modeInspectorHtml = isBaseSystemMode ? `<div id="cx-holistic-mode-host"></div>` : "";

    const customHdrIcon = node.icon || (node.data && node.data.icon) || "";
    const hdrIconHtml = customHdrIcon
      ? customIconHtml(customHdrIcon, 13)
      : kindIconHtml(node.kind, 13);
    el.innerHTML = `
      <div class="flock-sticky-hdr" style="margin:-8px -10px 4px -10px;padding:7px 10px;flex-direction:column;align-items:stretch;gap:5px;">
        <div class="cx-ihdr">
          <span style="display:inline-flex;align-items:center;gap:5px;">${hdrIconHtml} ${escapeHtml(node.class_path)}</span>
          <span style="display:inline-flex;align-items:center;gap:5px;">
            <span id="cx-pack-seal-slot" style="display:inline-flex;align-items:center;"></span>
            <span class="cx-badge">${escapeHtml(node.kind)}${node.kind === "workflow" ? ` • ${escapeHtml(node.tier)}` : ""}</span>
          </span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          ${lockBtnHtml}
          ${editBtnHtml}
          ${deleteBtnHtml}
          ${node.kind === "workflow" ? `<button type="button" class="pnl-btn" id="cx-open-studio" style="font-size:0.68rem;padding:2px 8px;color:var(--accent-text);border-color:var(--accent-border);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("edit", { size: 11 })} Open in Workflow Studio</button>` : ""}
          ${copyButtonsHtml()}
        </div>
      </div>
      <div class="cx-kv">
        <div><b>parent</b> ${node.parent_class_path ? `<a href="#" class="cx-nav" data-cp="${escapeHtml(node.parent_class_path)}">${escapeHtml(node.parent_class_path)}</a>` : "<i>(root)</i>"}</div>
        <div><b>node_id</b> ${escapeHtml(node.node_id)}</div>
        <div>${node.kind === "workflow" ? `<b>tier</b> ${escapeHtml(node.tier)} • ` : ""}<b>v</b>${escapeHtml(String(node.version_num))} • ${node.enabled ? "enabled" : "disabled"}${node.is_locked ? " • locked" : ""}</div>
        <div><b>owner</b> ${escapeHtml(node.owner_principal_id || "")}${node.kind === "workflow" ? ` • <b>surfaces</b> ${escapeHtml((node.allowed_surfaces || []).join(", "))}` : ""}</div>
      </div>
      ${settingInspectorHtml}
      ${modeInspectorHtml}
      <div class="cx-sec" style="display:flex;align-items:center;justify-content:space-between;">
        <span>OUTGOING EDGES (${outgoing.length})</span>
        ${isAdmin ? `<button type="button" class="pnl-btn cx-add-edge" ${node.is_locked ? 'disabled title="Unlock node first to add edges" style="font-size:0.65rem;padding:1px 6px;opacity:0.4;cursor:not-allowed;color:var(--muted);border-color:var(--border);"' : 'style="font-size:0.65rem;padding:1px 6px;color:var(--status-success);border-color:var(--status-success-border);" title="Add outgoing semantic edge"'} >+ Add Edge</button>` : ""}
      </div>
      ${edgeList(outgoing, "out")}
      <div class="cx-sec">INCOMING EDGES (${incoming.length})</div>${edgeList(incoming, "in")}
      <div class="cx-sec">DATA FIELDS (${Object.keys(data).length})</div>
      ${redacted ? `<div class="cx-muted" style="color:var(--status-warn);display:flex;align-items:center;gap:4px;">${iconSpanHtml("lock", { size: 11 })} Sensitive fields of another principal's ${escapeHtml(node.kind)} node are hidden${isAdmin ? "" : " for non-admins"}; only public profile fields are shown.</div>` : ""}
      <table class="cx-tbl">
        ${Object.keys(data).sort().map(k => {
          const v = data[k];
          const full = typeof v === "string" ? v : JSON.stringify(v, null, 2);
          const short = shortValue(v);
          const long = full.length > short.length;
          return `<tr><td>${escapeHtml(k)}</td><td>${escapeHtml(jsonTypeOf(v))}</td><td>${long ? `<details><summary>${escapeHtml(short)}</summary><pre class="cx-pre">${escapeHtml(full)}</pre></details>` : escapeHtml(short)}</td></tr>`;
        }).join("")}
      </table>`;
    hydrateSvgIcons(el);

    bindCopy(el);
    const sealSlot = el.querySelector("#cx-pack-seal-slot");
    if (sealSlot) {
      const badge = createPackSealBadgeEl(effectivePackSeal, nodeTampered);
      if (badge) sealSlot.appendChild(badge);
    }
    if (nodeSealed) {
      for (const sel of [".cx-toggle-lock", ".cx-node-edit", ".cx-node-delete", ".cx-add-edge", ".cx-setting-tune"]) {
        const btn = el.querySelector(sel);
        if (btn) {
          btn.disabled = true;
          btn.style.opacity = "0.4";
          btn.style.cursor = "not-allowed";
          btn.style.color = "var(--muted)";
          btn.style.borderColor = "var(--border)";
          btn.title = "Sealed commercial pack node is read-only protected.";
        }
      }
    }
    el.querySelectorAll(".cx-nav").forEach(a => a.addEventListener("click", (ev) => {
      ev.preventDefault();
      navigateTo(a.dataset.cp);
    }));
    el.querySelector("#cx-open-studio")?.addEventListener("click", () => openInStudio(node.class_path));

    el.querySelectorAll(".cx-del-edge").forEach(btn => btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const { src, tgt, rel } = btn.dataset;
      handleDeleteEdge(src, tgt, rel);
    }));

    el.querySelector(".cx-add-edge")?.addEventListener("click", () => {
      if (nodeSealed) {
        toast("[1005] Sealed commercial pack node cannot have edges modified.", true);
        return;
      }
      if (node.is_locked) {
        toast("Node is locked. Unlock node first to add edges.", true);
        return;
      }
      openAddEdgeModal(node);
    });

    el.querySelector(".cx-toggle-lock")?.addEventListener("click", async () => {
      if (nodeSealed) {
        toast("[1005] Sealed commercial pack node cannot be unlocked.", true);
        return;
      }
      try {
        // Pass full node state to protect against partial attribute loss
        const resp = await client.call("system/class/save", {
          class_path: node.class_path,
          parent_class_path: node.parent_class_path || null,
          node_id: node.node_id,
          kind: node.kind,
          domain: node.domain,
          tier: node.tier,
          title: node.title,
          description: node.description,
          enabled: node.enabled,
          allowed_surfaces: node.allowed_surfaces,
          input_schema: node.input_schema,
          output_schema: node.output_schema,
          data: node.data,
          is_locked: !node.is_locked
        });
        unwrapClientOrThrow(client, resp);
        toast(`Node '${node.class_path}' ${!node.is_locked ? "locked" : "unlocked"}`);
        nodeCache.delete(node.class_path);
        await refresh();
        selection = { type: "node", class_path: node.class_path };
        render();
      } catch (err) {
        toast(`Failed to update lock: ${err.message || String(err)}`, true);
      }
    });

    el.querySelector(".cx-node-edit")?.addEventListener("click", () => {
      if (nodeSealed) {
        toast("[1005] Sealed commercial pack node cannot be edited.", true);
        return;
      }
      if (node.is_locked) {
        toast("Node is locked. Unlock the node first before editing.", true);
        return;
      }
      openNodeEditorModal({ isNew: false, node });
    });

    el.querySelector(".cx-setting-tune")?.addEventListener("click", () => {
      if (nodeSealed) {
        toast("[1005] Sealed commercial pack setting cannot be edited.", true);
        return;
      }
      if (node.is_locked) {
        toast("Setting is locked. Unlock the node first before editing.", true);
        return;
      }
      openNodeEditorModal({ isNew: false, node });
    });

    if (isBaseSystemMode) {
      const modeHost = el.querySelector("#cx-holistic-mode-host");
      if (modeHost) {
        mountHolisticModeEditor(modeHost, {
          node,
          data,
          modeStatus,
          modeLoadError,
          isAdmin,
          cxWorkpools,
          cxProfiles,
          client,
          onToast: toast,
          onSaved: async () => {
            nodeCache.clear();
            await refresh();
            selection = { type: "node", class_path: node.class_path };
            render();
            bus.emit("system:mode:updated");
          }
        });
      }
    }

    el.querySelector(".cx-node-delete")?.addEventListener("click", async () => {
      if (nodeSealed) {
        toast("[1005] Sealed commercial pack node cannot be deleted.", true);
        return;
      }
      if (node.is_locked) {
        toast("Node is locked (is_locked = true). Unlock the node first before deleting.", true);
        return;
      }
      const confirmed = await uiConfirm({
        title: "Delete Catalog Node",
        message: `Are you sure you want to permanently delete class node '${node.class_path}'?`,
        confirmLabel: "Delete Node",
        danger: true
      });
      if (!confirmed) return;
      try {
        const resp = await client.call("system/class/delete", { class_path: node.class_path });
        unwrapClientOrThrow(client, resp);
        toast(`Deleted node '${node.class_path}'`);
        selection = null;
        bus.setState("activeClassPath", null);
        nodeCache.clear();
        await refresh();
      } catch (err) {
        toast(`Delete failed: ${err.message || String(err)}`, true);
      }
    });
  }

  function bindCopy(el) {
    el.querySelectorAll(".cx-copy").forEach(btn => btn.addEventListener("click", async () => {
      const kind = btn.dataset.copy;
      const text = currentSnippets && currentSnippets[kind];
      if (!text) return;
      const ok = await copyText(text);
      toast(ok ? `Copied ${kind === "graph" ? "Graph Call step" : `SQL ${kind.toUpperCase()}`} to clipboard` : "Clipboard unavailable", !ok);
    }));
  }

  // ── Node CRUD Modal ────────────────────────────────────────────────────────
  function openNodeEditorModal({ isNew = true, node = null, parentPath = "" } = {}) {
    if (typeof document === "undefined") return;
    const existingModal = document.getElementById("cx-node-modal");
    if (existingModal) existingModal.remove();

    const initialClassPath = node ? node.class_path : "";
    const initialParent = node ? (node.parent_class_path || "") : (parentPath || (instanceRoot || ""));
    const initialNodeId = node ? node.node_id : "";
    const initialKind = node ? node.kind : "class";
    const initialDomain = node ? node.domain : (initialClassPath.split(".")[0] || (initialParent !== instanceRoot ? initialParent.split(".")[0] : "") || "");
    const initialTier = node ? node.tier : (initialKind === "workflow" ? "primitive" : "system");
    const initialSlug = initialClassPath ? (initialClassPath.includes(".") ? initialClassPath.split(".").pop() : initialClassPath) : "";
    const needsParentPicker = Boolean(isNew && (!initialParent || initialParent === (instanceRoot || "")));
    const parentCandidatePaths = classes
      .filter(c => c && (c.kind === "domain" || c.kind === "class") && c.class_path && c.class_path !== instanceRoot)
      .map(c => c.class_path)
      .sort((a, b) => a.localeCompare(b));
    const defaultPickedParent = needsParentPicker
      ? (parentCandidatePaths.includes("system") ? "system" : (parentCandidatePaths[0] || ""))
      : initialParent;
    const initResolved = resolveClassNodePath({
      isNew,
      kind: initialKind,
      parentPath: defaultPickedParent,
      slug: initialSlug,
      instanceRoot: instanceRoot || "",
      byPath,
      initialClassPath
    });
    const initialTitle = node ? (node.title || "") : "";
    const initialDesc = node ? (node.description || "") : "";
    const initialEnabled = node ? Boolean(node.enabled) : true;
    const initialSurfaces = node
      ? (node.allowed_surfaces || (initialKind === "workflow" ? ["edge", "http", "uds"] : ["uds", "http", "edge"])).join(", ")
      : (initialKind === "workflow" ? "edge, http, uds" : "uds, http, edge");
    const starterTpl = getStarterDataTemplate(initialKind, byPath);
    const initialData = (node && node.data && Object.keys(node.data).length > 0)
      ? JSON.stringify(node.data, null, 2)
      : (isNew ? starterTpl : "{}");

    const modal = document.createElement("div");
    modal.id = "cx-node-modal";
    // Set z-index: 10000 so openLargeTextEditorModal (z-index: 100050) renders in front
    modal.style.cssText = "position:fixed;top:0;left:0;right:0;bottom:0;background:var(--bg-backdrop);backdrop-filter:blur(3px);z-index:10000;display:flex;align-items:center;justify-content:center;padding:16px;";

    const discoveredKinds = Array.from(new Set([
      ...KIND_ORDER,
      ...classes.map(c => c.kind).filter(Boolean)
    ])).sort();
    const kindOptions = discoveredKinds.map(k => `<option value="${k}" ${k === initialKind ? "selected" : ""}>${kindIcon(k)} ${k}</option>`).join("");

    const tierOptions = ["user", "primitive", "composite", "system"]
      .map(t => `<option value="${t}" ${t === initialTier ? "selected" : ""}>${t}</option>`).join("");

    const isWorkflowInit = initialKind === "workflow";

    const parentPickerOptionsHtml = parentCandidatePaths
      .map(p => `<option value="${escapeHtml(p)}" ${p === defaultPickedParent ? "selected" : ""}>${escapeHtml(p)}</option>`)
      .join("");
    const roStyle = "width:100%;padding:5px 8px;font-family:monospace;font-size:0.72rem;background:var(--bg-elevated);color:var(--muted);border:1px solid var(--border);border-radius:4px;box-sizing:border-box;cursor:not-allowed;opacity:0.85;";
    const fldStyle = "width:100%;padding:5px 8px;font-family:monospace;font-size:0.72rem;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;";
    const fldPlainStyle = "width:100%;padding:5px 8px;font-size:0.72rem;background:var(--bg-input);color:var(--text);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;";

    modal.innerHTML = `
      <div style="background:var(--bg-panel);border:1px solid var(--border);border-radius:10px;width:100%;max-width:680px;max-height:92vh;display:flex;flex-direction:column;box-shadow:var(--shadow-lg);font-size:0.75rem;color:var(--text);overflow:hidden;">
        <div style="display:flex;justify-content:space-between;align-items:center;padding:12px 16px;border-bottom:1px solid var(--border);background:var(--bg-elevated);">
          <span style="font-weight:700;font-size:0.85rem;color:var(--accent-text);display:inline-flex;align-items:center;gap:6px;">${isNew ? `${iconSpanHtml("sparkles", { size: 14 })} New Catalog Node` : `${iconSpanHtml("edit", { size: 14 })} Edit Node: ${escapeHtml(initialClassPath)}`}</span>
          <button type="button" id="cx-modal-close" style="background:none;border:none;color:var(--muted);font-size:1.1rem;cursor:pointer;display:inline-flex;align-items:center;">${iconSpanHtml("x", { size: 14 })}</button>
        </div>
        <form id="cx-node-form" style="display:flex;flex-direction:column;gap:10px;padding:16px;overflow-y:auto;flex:1;">
          ${needsParentPicker ? `
          <div id="cx-f-parent-sel-wrap" style="display:${(initialKind === "domain" || initialKind === "surface") ? "none" : ""};">
            <label style="font-weight:600;color:var(--text-secondary);">Parent Context *</label>
            <select id="cx-f-parent-sel" style="${fldStyle}">
              ${parentPickerOptionsHtml || `<option value="">-- No domain/class parents available --</option>`}
            </select>
          </div>` : ""}
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <div>
              <label style="font-weight:600;color:var(--text-secondary);">Slug * <span style="font-weight:400;color:var(--muted);">(a-z, 0-9, _, -)</span></label>
              <input id="cx-f-slug" type="text" ${isNew ? "required" : "readonly disabled"} value="${escapeHtml(initialSlug)}" placeholder="e.g. my_node" style="${isNew ? fldStyle : roStyle}" />
              <div id="cx-f-slug-err" style="min-height:14px;font-size:0.65rem;color:var(--status-danger);margin-top:2px;"></div>
            </div>
            <div>
              <label style="font-weight:600;color:var(--text-secondary);">Parent Class Path <span style="font-weight:400;color:var(--muted);">(read-only)</span></label>
              <input id="cx-f-parent" type="text" readonly value="${escapeHtml(initResolved.parentClassPath || "")}" placeholder="(root)" style="${roStyle}" />
            </div>
          </div>
          <div>
            <label style="font-weight:600;color:var(--text-secondary);">Resolved Class Path * <span style="font-weight:400;color:var(--muted);">(auto-derived)</span></label>
            <input id="cx-f-cp" type="text" required readonly value="${escapeHtml(initResolved.classPath || initialClassPath)}" placeholder="Derived from parent + slug" style="${roStyle}color:var(--accent-text);" />
          </div>

          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;">
            <div>
              <label style="font-weight:600;color:var(--text-secondary);">Node ID</label>
              <input id="cx-f-nid" type="text" value="${escapeHtml(initialNodeId)}" placeholder="Auto if blank" style="${fldStyle}" />
            </div>
            <div>
              <label style="font-weight:600;color:var(--text-secondary);">Kind *</label>
              <select id="cx-f-kind" style="${fldPlainStyle}">${kindOptions}</select>
            </div>
            <div id="cx-f-tier-wrap" style="display:${isWorkflowInit ? "" : "none"};">
              <label style="font-weight:600;color:var(--text-secondary);">Tier *</label>
              <select id="cx-f-tier" style="${fldPlainStyle}">${tierOptions}</select>
            </div>
          </div>

          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;">
            <div>
              <label style="font-weight:600;color:var(--text-secondary);">Domain <span style="font-weight:400;color:var(--muted);">(read-only)</span></label>
              <input id="cx-f-dom" type="text" readonly value="${escapeHtml(initResolved.domain || initialDomain)}" placeholder="Auto from parent" style="${roStyle}" />
            </div>
            <div id="cx-f-surfs-wrap" style="display:${isWorkflowInit ? "" : "none"};">
              <label style="font-weight:600;color:var(--text-secondary);">Allowed Surfaces</label>
              <input id="cx-f-surfs" type="text" value="${escapeHtml(initialSurfaces)}" placeholder="edge, http, uds" style="${fldStyle}" />
            </div>
          </div>

          <div>
            <label style="font-weight:600;color:var(--text-secondary);">Title</label>
            <input id="cx-f-ttl" type="text" value="${escapeHtml(initialTitle)}" placeholder="Human readable title" style="${fldPlainStyle}" />
          </div>

          <div>
            <label style="font-weight:600;color:var(--text-secondary);">Description</label>
            <textarea id="cx-f-dsc" rows="2" placeholder="Description of this node..." style="${fldPlainStyle}resize:vertical;">${escapeHtml(initialDesc)}</textarea>
          </div>

          <div style="display:flex;align-items:center;gap:16px;">
            <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
              <input id="cx-f-en" type="checkbox" ${initialEnabled ? "checked" : ""} /> Enabled
            </label>
          </div>

          <div id="cx-setting-editor-wrap" style="display:${initialKind === "setting" ? "flex" : "none"};flex-direction:column;gap:8px;padding:10px;border-radius:6px;background:var(--status-success-bg);border:1px solid var(--status-success-border);">
            <div style="font-weight:700;color:var(--status-success);font-size:0.74rem;display:flex;align-items:center;gap:5px;">${iconSpanHtml("sliders", { size: 12 })} Setting Value Editor</div>
            <div style="display:grid;grid-template-columns:150px 1fr;gap:10px;align-items:start;">
              <div>
                <label style="font-weight:600;color:var(--text-secondary);">Value Type *</label>
                <select id="cx-f-set-vtype" style="${fldStyle}">
                  <option value="string">string</option>
                  <option value="integer">integer</option>
                  <option value="number">number</option>
                  <option value="boolean">boolean</option>
                  <option value="json">json</option>
                </select>
              </div>
              <div>
                <label style="font-weight:600;color:var(--text-secondary);">Typed Value * <span id="cx-f-set-constraints" style="font-weight:400;color:var(--muted);font-family:monospace;"></span></label>
                <div id="cx-f-set-val-box"></div>
              </div>
            </div>
          </div>

          <div style="display:flex;flex-direction:column;gap:4px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <label style="font-weight:600;color:var(--text-secondary);">Data JSON</label>
              <div style="display:flex;align-items:center;gap:6px;">
                <button type="button" id="cx-reset-template" class="pnl-btn" style="padding:1px 6px;font-size:0.65rem;color:var(--status-warn);border-color:var(--status-warn-border);display:inline-flex;align-items:center;gap:3px;" title="Reload starter JSON template from catalog node system.default.&lt;kind&gt;">${iconSpanHtml("rotate-ccw", { size: 10 })} Reset to Default</button>
                <button type="button" id="cx-expand-json" class="pnl-btn" style="padding:1px 6px;font-size:0.65rem;color:var(--accent-text);border-color:var(--accent-border);display:inline-flex;align-items:center;gap:3px;">${iconSpanHtml("maximize-2", { size: 10 })} Expand JSON</button>
              </div>
            </div>
            <textarea id="cx-f-data" rows="7" style="width:100%;padding:6px 8px;font-family:monospace;font-size:0.68rem;background:var(--bg-code);color:var(--code-text);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;resize:vertical;">${escapeHtml(initialData)}</textarea>
          </div>
        </form>
        <div style="display:flex;justify-content:flex-end;gap:8px;padding:12px 16px;border-top:1px solid var(--border);background:var(--bg-elevated);">
          <button type="button" id="cx-modal-cancel" class="pnl-btn" style="padding:5px 12px;">Cancel</button>
          <button type="button" id="cx-modal-save" class="pnl-btn" style="padding:5px 14px;background:var(--accent);border-color:var(--accent-border);color:var(--text-inverse);font-weight:700;">Save Node</button>
        </div>
      </div>`;

    document.body.appendChild(modal);
    hydrateSvgIcons(modal);

    const closeModal = () => modal.remove();
    modal.querySelector("#cx-modal-close").addEventListener("click", closeModal);
    modal.querySelector("#cx-modal-cancel").addEventListener("click", closeModal);

    const dataTa = modal.querySelector("#cx-f-data");
    const kindSel = modal.querySelector("#cx-f-kind");
    const parentInp = modal.querySelector("#cx-f-parent");
    const cpInp = modal.querySelector("#cx-f-cp");
    const domInp = modal.querySelector("#cx-f-dom");
    const slugInp = modal.querySelector("#cx-f-slug");
    const slugErrEl = modal.querySelector("#cx-f-slug-err");
    const parentSel = modal.querySelector("#cx-f-parent-sel");
    const parentSelWrap = modal.querySelector("#cx-f-parent-sel-wrap");
    const tierWrap = modal.querySelector("#cx-f-tier-wrap");
    const surfsWrap = modal.querySelector("#cx-f-surfs-wrap");
    const settingWrap = modal.querySelector("#cx-setting-editor-wrap");
    const setVtypeSel = modal.querySelector("#cx-f-set-vtype");
    const setValBox = modal.querySelector("#cx-f-set-val-box");
    const setConstraintsEl = modal.querySelector("#cx-f-set-constraints");
    let lastAutoTemplate = isNew ? initialData : "";

    const parseDataSafe = () => {
      try {
        const obj = JSON.parse(dataTa.value.trim() || "{}");
        return (obj && typeof obj === "object" && !Array.isArray(obj)) ? obj : {};
      } catch (_) {
        return null;
      }
    };

    const syncSettingEditorFromJson = () => {
      if (!settingWrap || kindSel.value !== "setting") return;
      const obj = parseDataSafe();
      if (!obj) return;
      const vtype = ["string", "integer", "number", "boolean", "json"].includes(String(obj.value_type || "").toLowerCase())
        ? String(obj.value_type).toLowerCase()
        : "string";
      if (setVtypeSel) setVtypeSel.value = vtype;
      const constraints = [];
      if (obj.min !== undefined && obj.min !== null) constraints.push(`min=${obj.min}`);
      if (obj.max !== undefined && obj.max !== null) constraints.push(`max=${obj.max}`);
      if (Array.isArray(obj.allowed_values) && obj.allowed_values.length > 0) constraints.push(`enum(${obj.allowed_values.length})`);
      if (setConstraintsEl) setConstraintsEl.textContent = constraints.length ? `(${constraints.join(", ")})` : "";
      if (!setValBox) return;

      const curVal = obj.value;
      const inpStyle = "width:100%;padding:5px 8px;font-family:monospace;font-size:0.72rem;background:var(--bg-input);color:var(--status-success);border:1px solid var(--border-strong);border-radius:4px;box-sizing:border-box;";
      if (Array.isArray(obj.allowed_values) && obj.allowed_values.length > 0) {
        const opts = obj.allowed_values.map((av, idx) => {
          const isMatch = JSON.stringify(av) === JSON.stringify(curVal);
          return `<option value="${idx}" ${isMatch ? "selected" : ""}>${escapeHtml(typeof av === "string" ? av : JSON.stringify(av))}</option>`;
        }).join("");
        setValBox.innerHTML = `<select id="cx-f-set-val" data-mode="enum" style="${inpStyle}">${opts}</select>`;
      } else if (vtype === "boolean") {
        const bVal = curVal === true || String(curVal).toLowerCase() === "true";
        setValBox.innerHTML = `
          <select id="cx-f-set-val" data-mode="boolean" style="${inpStyle}">
            <option value="true" ${bVal ? "selected" : ""}>true</option>
            <option value="false" ${!bVal ? "selected" : ""}>false</option>
          </select>`;
      } else if (vtype === "integer" || vtype === "number") {
        const minAttr = obj.min !== undefined && obj.min !== null ? `min="${escapeHtml(String(obj.min))}"` : "";
        const maxAttr = obj.max !== undefined && obj.max !== null ? `max="${escapeHtml(String(obj.max))}"` : "";
        const stepAttr = vtype === "integer" ? 'step="1"' : 'step="any"';
        const nVal = (typeof curVal === "number" && !Number.isNaN(curVal)) ? String(curVal) : (obj.min !== undefined ? String(obj.min) : "0");
        setValBox.innerHTML = `<input id="cx-f-set-val" data-mode="${vtype}" type="number" ${minAttr} ${maxAttr} ${stepAttr} value="${escapeHtml(nVal)}" style="${inpStyle}" />`;
      } else if (vtype === "json") {
        const jStr = (curVal !== undefined && typeof curVal === "object" && curVal !== null) ? JSON.stringify(curVal) : "{}";
        setValBox.innerHTML = `<textarea id="cx-f-set-val" data-mode="json" rows="2" style="${inpStyle}resize:vertical;">${escapeHtml(jStr)}</textarea>`;
      } else {
        const sVal = curVal !== undefined && curVal !== null ? String(curVal) : "";
        const activeSettingCp = String(cpInp?.value || node?.class_path || "").trim();
        if (isInferenceRoutingSetting(activeSettingCp) && (cxWorkpools.length > 0 || cxProfiles.length > 0)) {
          const infOpts = buildInferenceTargetOptionsHtml(cxWorkpools, cxProfiles, sVal);
          setValBox.innerHTML = `<select id="cx-f-set-val" data-mode="string" style="${inpStyle}">${infOpts}</select>`;
        } else {
          setValBox.innerHTML = `<input id="cx-f-set-val" data-mode="string" type="text" value="${escapeHtml(sVal)}" style="${inpStyle}" />`;
        }
      }

      const valEl = setValBox.querySelector("#cx-f-set-val");
      if (valEl) {
        const pushTypedToJson = () => {
          const curObj = parseDataSafe() || {};
          const activeType = setVtypeSel ? setVtypeSel.value : vtype;
          curObj.value_type = activeType;
          const mode = valEl.dataset.mode;
          if (mode === "enum" && Array.isArray(curObj.allowed_values)) {
            const idx = Number(valEl.value);
            if (!Number.isNaN(idx) && idx >= 0 && idx < curObj.allowed_values.length) {
              curObj.value = curObj.allowed_values[idx];
            }
          } else if (mode === "boolean") {
            curObj.value = valEl.value === "true";
          } else if (mode === "integer") {
            const parsed = Number.parseInt(valEl.value, 10);
            if (!Number.isNaN(parsed)) curObj.value = parsed;
          } else if (mode === "number") {
            const parsed = Number.parseFloat(valEl.value);
            if (!Number.isNaN(parsed)) curObj.value = parsed;
          } else if (mode === "json") {
            try {
              curObj.value = JSON.parse(valEl.value);
            } catch (_) {
              return;
            }
          } else {
            curObj.value = valEl.value;
          }
          dataTa.value = JSON.stringify(curObj, null, 2);
        };
        valEl.addEventListener("input", pushTypedToJson);
        valEl.addEventListener("change", pushTypedToJson);
      }
    };

    if (setVtypeSel) {
      setVtypeSel.addEventListener("change", () => {
        const curObj = parseDataSafe() || {};
        const nextType = setVtypeSel.value;
        curObj.value_type = nextType;
        if (nextType === "boolean" && typeof curObj.value !== "boolean") curObj.value = false;
        else if (nextType === "integer" && !Number.isInteger(curObj.value)) curObj.value = typeof curObj.min === "number" ? Math.trunc(curObj.min) : 1;
        else if (nextType === "number" && typeof curObj.value !== "number") curObj.value = typeof curObj.min === "number" ? curObj.min : 0;
        else if (nextType === "json" && (typeof curObj.value !== "object" || curObj.value === null)) curObj.value = {};
        else if (nextType === "string" && (typeof curObj.value !== "string" || !curObj.value.trim())) curObj.value = "example_value";
        dataTa.value = JSON.stringify(curObj, null, 2);
        syncSettingEditorFromJson();
      });
    }
    dataTa.addEventListener("input", syncSettingEditorFromJson);

    const syncKindWorkflowFields = () => {
      const isWf = kindSel.value === "workflow";
      const isSet = kindSel.value === "setting";
      if (tierWrap) tierWrap.style.display = isWf ? "" : "none";
      if (surfsWrap) surfsWrap.style.display = isWf ? "" : "none";
      if (settingWrap) settingWrap.style.display = isSet ? "flex" : "none";
      if (isSet) syncSettingEditorFromJson();
      if (isWf && isNew) {
        const tierEl = modal.querySelector("#cx-f-tier");
        if (tierEl && (tierEl.value === "system" || tierEl.value === "user")) {
          tierEl.value = "primitive";
        }
        const surfsEl = modal.querySelector("#cx-f-surfs");
        if (surfsEl && !surfsEl.value.trim()) surfsEl.value = "edge, http, uds";
      }
      if (parentSelWrap) {
        const hideSel = kindSel.value === "domain" || kindSel.value === "surface";
        parentSelWrap.style.display = hideSel ? "none" : "";
      }
    };

    const syncResolvedPaths = () => {
      if (!isNew) return;
      const baseParent = parentSel ? (parentSel.value || "") : initialParent;
      const resolved = resolveClassNodePath({
        isNew: true,
        kind: kindSel.value,
        parentPath: baseParent,
        slug: slugInp ? slugInp.value : "",
        instanceRoot: instanceRoot || "",
        byPath,
        initialClassPath
      });
      parentInp.value = resolved.parentClassPath || "";
      domInp.value = resolved.domain || "";
      cpInp.value = resolved.classPath || "";
      if (slugErrEl) {
        slugErrEl.textContent = (slugInp && slugInp.value.trim()) ? (resolved.error || "") : "";
      }
    };

    const maybeAutoPopulateTemplate = () => {
      if (!isNew) return;
      const cur = dataTa.value.trim();
      if (cur === "" || cur === "{}" || cur === lastAutoTemplate.trim()) {
        const nextTpl = getStarterDataTemplate(kindSel.value, byPath);
        dataTa.value = nextTpl;
        lastAutoTemplate = nextTpl;
        if (kindSel.value === "setting") syncSettingEditorFromJson();
      }
    };

    syncKindWorkflowFields();
    syncResolvedPaths();
    kindSel.addEventListener("change", () => {
      syncKindWorkflowFields();
      syncResolvedPaths();
      maybeAutoPopulateTemplate();
    });
    if (parentSel) {
      parentSel.addEventListener("change", () => {
        syncResolvedPaths();
        maybeAutoPopulateTemplate();
      });
    }
    if (slugInp) {
      slugInp.addEventListener("input", () => {
        syncResolvedPaths();
        maybeAutoPopulateTemplate();
        if (kindSel.value === "setting") syncSettingEditorFromJson();
      });
    }
    parentInp.addEventListener("input", maybeAutoPopulateTemplate);
    parentInp.addEventListener("change", maybeAutoPopulateTemplate);
    cpInp.addEventListener("input", maybeAutoPopulateTemplate);
    cpInp.addEventListener("change", maybeAutoPopulateTemplate);

    modal.querySelector("#cx-reset-template")?.addEventListener("click", async () => {
      const nextTpl = getStarterDataTemplate(kindSel.value, byPath);
      const cur = dataTa.value.trim();
      const hasCustom = cur && cur !== "{}" && cur !== lastAutoTemplate.trim() && cur !== nextTpl.trim();
      if (hasCustom) {
        const okReset = await uiConfirm({
          title: "Reset Data JSON",
          message: "Reset Data JSON to starter template for this kind?",
          confirmLabel: "Reset"
        });
        if (!okReset) return;
      }
      dataTa.value = nextTpl;
      lastAutoTemplate = nextTpl;
    });

    modal.querySelector("#cx-expand-json").addEventListener("click", () => {
      const cp = modal.querySelector("#cx-f-cp").value.trim() || "Node";
      openLargeTextEditorModal({
        title: `Edit Data JSON — ${cp}`,
        value: dataTa.value,
        language: "json",
        onSave: (newVal) => {
          dataTa.value = newVal;
          dataTa.dispatchEvent(new Event("input", { bubbles: true }));
        },
        client
      });
    });

    modal.querySelector("#cx-modal-save").addEventListener("click", async () => {
      const selectedKind = modal.querySelector("#cx-f-kind").value;
      if (isNew) {
        syncResolvedPaths();
        const baseParent = parentSel ? (parentSel.value || "") : initialParent;
        const resolvedCheck = resolveClassNodePath({
          isNew: true,
          kind: selectedKind,
          parentPath: baseParent,
          slug: slugInp ? slugInp.value : "",
          instanceRoot: instanceRoot || "",
          byPath,
          initialClassPath
        });
        if (!resolvedCheck.slugValid || !resolvedCheck.classPath) {
          if (slugErrEl) slugErrEl.textContent = resolvedCheck.error || "Invalid slug";
          toast(resolvedCheck.error || "Invalid slug or parent context", true);
          return;
        }
      }
      const cp = modal.querySelector("#cx-f-cp").value.trim();
      if (!cp) {
        toast("Class Path is required", true);
        return;
      }
      let parsedData = {};
      const rawData = dataTa.value.trim();
      if (rawData) {
        try {
          parsedData = JSON.parse(rawData);
        } catch (err) {
          toast(`Invalid JSON in Data field: ${err.message}`, true);
          return;
        }
      }

      const isWfKind = selectedKind === "workflow";

      const payload = {
        class_path: cp,
        parent_class_path: modal.querySelector("#cx-f-parent").value.trim() || null,
        node_id: modal.querySelector("#cx-f-nid").value.trim() || undefined,
        kind: selectedKind,
        domain: modal.querySelector("#cx-f-dom").value.trim() || cp.split(".")[0],
        tier: isWfKind ? modal.querySelector("#cx-f-tier").value : "system",
        title: modal.querySelector("#cx-f-ttl").value.trim() || cp,
        description: modal.querySelector("#cx-f-dsc").value.trim(),
        enabled: modal.querySelector("#cx-f-en").checked,
        is_locked: node ? Boolean(node.is_locked) : false,
        allowed_surfaces: isWfKind
          ? modal.querySelector("#cx-f-surfs").value.split(",").map(s => s.trim()).filter(Boolean)
          : ["uds", "http", "edge"],
        input_schema: node ? node.input_schema : {},
        output_schema: node ? node.output_schema : {},
        data: parsedData
      };

      if (!isNew && initialClassPath && initialClassPath !== cp) {
        payload.original_class_path = initialClassPath;
      }

      try {
        const oldData = (node && node.data && typeof node.data === "object") ? node.data : {};
        const stripVal = (d) => {
          const copy = { ...(d || {}) };
          delete copy.value;
          return JSON.stringify(copy, Object.keys(copy).sort());
        };
        const isValueOnlySettingUpdate = (
          !isNew &&
          node &&
          node.kind === "setting" &&
          selectedKind === "setting" &&
          cp === initialClassPath &&
          payload.title === (node.title || cp) &&
          payload.description === (node.description || "") &&
          payload.enabled === Boolean(node.enabled) &&
          stripVal(parsedData) === stripVal(oldData)
        );
        if (isValueOnlySettingUpdate) {
          const resp = await client.call("system/settings/set", {
            class_path: cp,
            value: parsedData.value
          });
          unwrapClientOrThrow(client, resp);
          toast(`Setting '${cp}' updated to ${JSON.stringify(parsedData.value)}`);
        } else {
          const resp = await client.call("system/class/save", payload);
          unwrapClientOrThrow(client, resp);
          toast(`Node '${cp}' saved successfully`);
        }
        closeModal();
        nodeCache.clear();
        await refresh();
        navigateTo(cp);
      } catch (err) {
        toast(`Save failed: ${err.message || String(err)}`, true);
      }
    });
  }

  async function openInStudio(cp) {
    let catalog = bus.getState("workflowCatalog");
    if (!Array.isArray(catalog) || !catalog.length) {
      const resp = await client.call("workflow/studio/list", {});
      const data = client.unwrapResult(resp) || {};
      catalog = Array.isArray(data.workflows) ? data.workflows : [];
      bus.setState("workflowCatalog", catalog);
    }
    const wf = catalog.find(w => w.class_path === cp);
    if (!wf) {
      toast(`Workflow '${cp}' is not in your Workflow Studio catalog`, true);
      return;
    }
    bus.setState("activeWorkflow", { ...wf, _server_class_path: wf.class_path });
    bus.setState("activeStepId", "__ingress__");
    toast(`Opened ${cp} in Workflow Studio`);
  }

  function navigateTo(cp) {
    if (!byPath.has(cp)) {
      toast(`'${cp}' is not a visible catalog node`, true);
      return;
    }
    let cur = byPath.get(cp);
    while (cur && cur.parent_class_path) {
      expanded.add(cur.parent_class_path);
      if (cur.kind && cur.kind !== "class" && cur.kind !== "portal") {
        expanded.add(`${cur.parent_class_path}::__group__:${cur.kind}`);
      }
      cur = byPath.get(cur.parent_class_path);
    }
    persistExpandedState();
    search = "";
    selection = { type: "node", class_path: cp };
    bus.setState("activeClassPath", cp);
    render();
    if (mode === "tree") {
      const row = container ? Array.from(container.querySelectorAll("#cx-tree .cx-row:not(.cx-edge)")).find(r => r.dataset.cp === cp) : null;
      row?.scrollIntoView({ block: "center" });
    } else if (mode === "graph" && isCyAlive() && hasFiniteCyViewport()) {
      try {
        const cyNode = cyInstance.$id(cp);
        if (cyNode.length) {
          cyInstance.nodes().removeClass("selected");
          cyNode.addClass("selected");
          cyInstance.center(cyNode);
        }
      } catch (_) {}
    }
  }

  // ── Shell ──────────────────────────────────────────────────────────────────
  function render() {
    if (!container) return;
    const prevTree = container.querySelector("#cx-tree");
    if (prevTree && mode !== "graph") treeScrollTop = prevTree.scrollTop;
    const focusSearch = document.activeElement && document.activeElement.id === "cx-search";
    const focusKindPrefix = document.activeElement && document.activeElement.id === "cx-kind-prefix-filter";
    const caret = focusSearch
      ? document.activeElement.selectionStart
      : (focusKindPrefix ? document.activeElement.selectionStart : null);

    container.innerHTML = `
      <style>
        .cx-wrap{display:flex;flex-direction:column;flex:1 1 auto;width:100%;height:100%;min-height:0;min-width:0;padding:0;gap:0;overflow:hidden;font-size:0.74rem;box-sizing:border-box;}
        .cx-row{display:flex;align-items:center;gap:5px;padding:2px 6px;border-radius:4px;cursor:pointer;white-space:nowrap;border:1px solid transparent;}
        .cx-row:hover{background:var(--bg-hover);}
        .cx-row.sel{background:var(--accent-soft);border-color:var(--accent-border);}
        .cx-caret{width:12px;color:var(--muted);flex:none;text-align:center;}
        .cx-label{font-family:monospace;color:var(--text);}
        .cx-sub{color:var(--muted);font-size:0.68rem;overflow:hidden;text-overflow:ellipsis;}
        .cx-badge{font-size:0.62rem;font-family:monospace;padding:0 5px;border-radius:999px;border:1px solid var(--border-strong);color:var(--text-secondary);flex:none;}
        .cx-sec{font-size:0.64rem;font-weight:800;color:var(--muted);letter-spacing:0.04em;margin-top:4px;}
        .cx-muted{color:var(--muted);font-size:0.7rem;padding:2px 6px;}
        .cx-err{color:var(--status-danger);background:var(--status-danger-bg);font-size:0.72rem;padding:6px;border:1px solid var(--status-danger-border);border-radius:6px;}
        .cx-chips{display:flex;flex-wrap:wrap;gap:3px;padding:3px 6px 5px 26px;}
        .cx-chip{font-family:monospace;font-size:0.63rem;padding:0 5px;border-radius:3px;background:var(--bg-elevated);border:1px solid var(--border);color:var(--text-secondary);}
        .cx-chip small{color:var(--muted);}
        .cx-tbl{width:100%;border-collapse:collapse;font-family:monospace;font-size:0.66rem;}
        .cx-tbl td,.cx-tbl th{border-bottom:1px solid var(--border-subtle);padding:2px 4px;vertical-align:top;text-align:left;word-break:break-word;}
        .cx-tbl th{color:var(--muted);font-weight:700;}
        .cx-pre{white-space:pre-wrap;max-height:220px;overflow:auto;margin:3px 0;color:var(--text-secondary);}
        .cx-ihdr{display:flex;justify-content:space-between;align-items:center;gap:6px;font-family:monospace;font-weight:700;color:var(--accent-text);}
        .cx-kv{display:flex;flex-direction:column;gap:1px;font-size:0.68rem;color:var(--text-secondary);}
        .cx-kv b{color:var(--muted);font-weight:600;}
        .cx-erow{font-family:monospace;font-size:0.67rem;padding:1px 0;}
        .cx-nav{color:var(--accent-text);}
      </style>
      <div class="cx-wrap">
        <div class="flock-page-toolbar" style="gap:5px;">
          <button type="button" class="pnl-btn cx-mode ${mode === "tree" ? "active" : ""}" data-mode="tree" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("git-branch", { size: 12 })} Graph Hierarchy</button>
          <button type="button" class="pnl-btn cx-mode ${mode === "kind" ? "active" : ""}" data-mode="kind" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("layers", { size: 12 })} By Kind &amp; Schema</button>
          <button type="button" class="pnl-btn cx-mode ${mode === "graph" ? "active" : ""}" data-mode="graph" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("network", { size: 12 })} Cytoscape Graph</button>
          <span style="flex:1;"></span>
          <button type="button" id="cx-new-node" class="pnl-btn" style="color:var(--status-success);border-color:var(--status-success-border);font-weight:600;display:inline-flex;align-items:center;gap:4px;" title="Create new catalog node">${iconSpanHtml("plus", { size: 12 })} New Node</button>
          <button type="button" id="cx-refresh" class="pnl-btn" title="Refresh" style="display:inline-flex;align-items:center;">${iconSpanHtml("refresh-cw", { size: 12 })}</button>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;padding:8px 10px;flex:1 1 auto;min-height:0;overflow:hidden;">
        <input id="cx-search" type="text" placeholder="Search class_path, node_id, title${mode === "kind" ? ", data key" : ""}…" value="${escapeHtml(search)}" style="font-size:0.72rem;padding:4px 7px;" />
        <div id="cx-tree" style="flex:1;min-height:60px;overflow:auto;border:1px solid var(--border);border-radius:6px;padding:3px;display:flex;flex-direction:column;">
          ${loadError ? `<div class="cx-err">${escapeHtml(loadError)}</div>` : (loading && !classes.length ? `<div class="cx-muted">Loading graph…</div>` : (mode === "tree" ? renderTreeHtml() : (mode === "kind" ? renderKindHtml() : renderGraphModeHtml())))}
        </div>
        <div id="cx-divider" title="Drag to resize" style="height:6px;cursor:row-resize;border-radius:3px;background:var(--border);flex:none;"></div>
        <div id="cx-inspector" style="height:${inspectorHeight}px;flex:none;overflow:auto;padding:0;background:var(--bg-elevated);border:1px solid var(--border);border-radius:6px;">
          <div id="cx-inspector-body" style="display:flex;flex-direction:column;gap:5px;padding:8px 10px;"></div>
        </div>
        </div>
      </div>`;
    hydrateSvgIcons(container);

    const treeEl = container.querySelector("#cx-tree");
    if (mode !== "graph") {
      treeEl.scrollTop = treeScrollTop;
    }
    if (treeEl) {
      const tamperedTreeMap = bus.getState?.("tamperedPackNodes", {}) || {};
      treeEl.querySelectorAll(".cx-pack-slot[data-pack-cp]").forEach(slot => {
        const slotCp = slot.dataset.packCp;
        const n = byPath.get(slotCp);
        const t = Boolean(tamperedTreeMap[slotCp]);
        if (!t && !isPackNodeSealed(n)) return;
        const b = document.createElement("span");
        b.style.cssText = `margin-left:3px;display:inline-flex;align-items:center;color:${t ? "var(--status-warn)" : "var(--status-success)"};`;
        b.appendChild(createSvgIcon(t ? "alert-triangle" : "shield", { size: 12 }));
        b.title = t
          ? `[1005] Sealed pack integrity violation on ${slotCp}`
          : `Sealed pack (${n?.pack_seal?.pack_id || "verified"})`;
        slot.appendChild(b);
      });
    }

    container.querySelectorAll(".cx-mode").forEach(b => b.addEventListener("click", () => {
      mode = b.dataset.mode;
      bus.setState("classExplorerMode", mode);
      render();
    }));
    container.querySelector("#cx-new-node")?.addEventListener("click", () => {
      openNodeEditorModal({
        isNew: true,
        parentPath: (selection && selection.type === "node" ? selection.class_path : "")
      });
    });
    container.querySelector("#cx-refresh").addEventListener("click", () => refresh());
    const searchEl = container.querySelector("#cx-search");
    searchEl.addEventListener("input", () => {
      search = searchEl.value.trim();
      render();
    });
    if (focusSearch) {
      searchEl.focus();
      if (caret !== null) searchEl.setSelectionRange(caret, caret);
    }
    const kindPrefixEl = container.querySelector("#cx-kind-prefix-filter");
    if (kindPrefixEl) {
      kindPrefixEl.addEventListener("input", () => {
        kindPrefixFilter = kindPrefixEl.value;
        render();
      });
      if (focusKindPrefix) {
        kindPrefixEl.focus();
        if (caret !== null) kindPrefixEl.setSelectionRange(caret, caret);
      }
    }
    container.querySelector("#cx-kind-prefix-clear")?.addEventListener("click", () => {
      kindPrefixFilter = "";
      render();
    });

    if (mode === "graph") {
      mountCytoscape();
      const cyLayoutSelect = container.querySelector("#cx-cy-layout");
      cyLayoutSelect?.addEventListener("change", (e) => {
        currentLayout = e.target.value;
        persistCurrentPrefs();
        runLayout(currentLayout);
      });
      container.querySelector("#cx-cy-hier")?.addEventListener("change", (e) => {
        showHierarchyEdges = e.target.checked;
        persistCurrentPrefs();
        mountCytoscape();
      });
      container.querySelector("#cx-cy-sem")?.addEventListener("change", (e) => {
        showSemanticEdges = e.target.checked;
        persistCurrentPrefs();
        mountCytoscape();
      });
      container.querySelector("#cx-cy-ego")?.addEventListener("click", () => {
        if (!selection || selection.type !== "node") {
          toast("Select a node first to isolate its 2-hop neighborhood", true);
          return;
        }
        egoFilterActive = !egoFilterActive;
        persistCurrentPrefs();
        render();
      });
      container.querySelector("#cx-cy-zoom-in")?.addEventListener("click", () => {
        if (hasFiniteCyViewport()) {
          try { cyInstance.zoom({ level: cyInstance.zoom() * 1.25, renderedPosition: { x: cyInstance.width() / 2, y: cyInstance.height() / 2 } }); } catch (_) {}
        }
      });
      container.querySelector("#cx-cy-zoom-out")?.addEventListener("click", () => {
        if (hasFiniteCyViewport()) {
          try { cyInstance.zoom({ level: cyInstance.zoom() * 0.8, renderedPosition: { x: cyInstance.width() / 2, y: cyInstance.height() / 2 } }); } catch (_) {}
        }
      });
      container.querySelector("#cx-cy-fit")?.addEventListener("click", () => {
        safeCyFit(25);
      });

      // Domain Filter handler (auto-enables workflow when specific domain is chosen)
      container.querySelector("#cx-cy-domain")?.addEventListener("change", (e) => {
        selectedDomain = e.target.value;
        if (selectedDomain !== "all") {
          if (!activeKinds) activeKinds = new Set();
          activeKinds.add("workflow");
        }
        persistCurrentPrefs();
        render();
      });

      // Kind chips toggle handler
      container.querySelectorAll("[data-kind-chip]").forEach(chip => {
        chip.addEventListener("click", () => {
          const k = chip.dataset.kindChip;
          if (!activeKinds) activeKinds = new Set();
          if (activeKinds.has(k)) {
            activeKinds.delete(k);
          } else {
            activeKinds.add(k);
          }
          persistCurrentPrefs();
          render();
        });
      });

      // Quick buttons: Structural Only & All Kinds
      container.querySelector("#cx-cy-struct-only")?.addEventListener("click", () => {
        activeKinds = new Set(["domain", "class", "substrate", "worker"]);
        persistCurrentPrefs();
        render();
      });

      container.querySelector("#cx-cy-all-kinds")?.addEventListener("click", () => {
        const discoveredKinds = Array.from(new Set(classes.map(c => c.kind).filter(Boolean)));
        activeKinds = new Set(discoveredKinds);
        persistCurrentPrefs();
        render();
      });

    } else {
      destroyCytoscape();
      treeEl.addEventListener("click", (ev) => {
        const descBulkBtn = ev.target.closest(".cx-desc-bulk-btn");
        if (descBulkBtn) {
          ev.stopPropagation();
          const parentCp = descBulkBtn.dataset.bulkParent;
          const pNode = byPath.get(parentCp);
          const domSlug = pNode?.domain || (parentCp === instanceRoot ? "all" : parentCp.split(".")[0]);
          selection = { type: "settings_bulk", parent_cp: parentCp, domain: domSlug };
          render();
          return;
        }
        const kindBulkBtn = ev.target.closest(".cx-kind-bulk-btn");
        if (kindBulkBtn) {
          ev.stopPropagation();
          const prefix = kindPrefixFilter.trim();
          const settingNodes = classes.filter(c =>
            c.kind === "setting"
            && c.enabled !== false
            && c.class_path !== "system.default.setting"
            && (!search || matchesSearch(c))
            && matchesKindPrefix(c)
          );
          const targetCps = settingNodes.map(n => n.class_path);
          selection = {
            type: "settings_bulk",
            parent_cp: prefix || instanceRoot || "all",
            domain: prefix ? (byPath.get(prefix)?.domain || prefix.split(".")[0]) : "all",
            filter_class_paths: targetCps,
            title: prefix ? `Filtered Settings (${prefix})` : "Filtered Settings"
          };
          render();
          return;
        }
        const toggle = ev.target.closest("[data-toggle]");
        if (toggle && !search) {
          const cp = toggle.dataset.toggle;
          if (expanded.has(cp)) expanded.delete(cp); else expanded.add(cp);
          persistExpandedState();
          render();
          return;
        }
        const groupToggle = ev.target.closest("[data-group-toggle]");
        if (groupToggle && !search) {
          const gid = groupToggle.dataset.groupToggle;
          if (expanded.has(gid)) expanded.delete(gid); else expanded.add(gid);
          persistExpandedState();
          render();
          return;
        }
        const groupRow = ev.target.closest("[data-group]");
        if (groupRow) {
          const gid = groupRow.dataset.group;
          if (gid && gid.endsWith("::__group__:setting")) {
            const parentCp = gid.slice(0, -"::__group__:setting".length);
            const pNode = byPath.get(parentCp);
            const domSlug = pNode?.domain || parentCp.split(".")[0];
            if (!search) expanded.add(gid);
            persistExpandedState();
            selection = { type: "settings_bulk", parent_cp: parentCp, domain: domSlug };
            render();
            return;
          }
          if (!search) {
            if (expanded.has(gid)) expanded.delete(gid); else expanded.add(gid);
            persistExpandedState();
            render();
          }
          return;
        }
        const kindHdr = ev.target.closest("[data-kind]");
        if (kindHdr) {
          const key = kindHdr.dataset.kind;
          if (expandedKinds.has(key) && selection && selection.type === "kind" && selection.key === key) expandedKinds.delete(key);
          else expandedKinds.add(key);
          persistExpandedKindsState();
          selection = { type: "kind", key };
          render();
          return;
        }
        const tbl = ev.target.closest("[data-table]");
        if (tbl) {
          selection = { type: "table", name: tbl.dataset.table };
          render();
          return;
        }
        const delBtn = ev.target.closest(".cx-del-edge");
        if (delBtn) {
          ev.preventDefault();
          ev.stopPropagation();
          const { src, tgt, rel } = delBtn.dataset;
          handleDeleteEdge(src, tgt, rel);
          return;
        }
        const row = ev.target.closest(".cx-row[data-cp]");
        if (row) {
          if (row.classList.contains("cx-edge")) {
            if (row.dataset.src && row.dataset.rel) {
              selection = {
                type: "edge",
                data: {
                  source: row.dataset.src,
                  target: row.dataset.cp,
                  rel_type: row.dataset.rel,
                  label: row.dataset.rel,
                  type: "semantic"
                }
              };
              renderInspector();
              return;
            }
            navigateTo(row.dataset.cp);
            return;
          }
          selection = { type: "node", class_path: row.dataset.cp };
          bus.setState("activeClassPath", row.dataset.cp);
          render();
        }
      });
    }

    const divider = container.querySelector("#cx-divider");
    divider.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      const startY = ev.clientY;
      const startH = inspectorHeight;
      const insp = container.querySelector("#cx-inspector");
      const onMove = (e) => {
        inspectorHeight = Math.max(90, Math.min(window.innerHeight * 0.8, startH - (e.clientY - startY)));
        if (insp) insp.style.height = `${inspectorHeight}px`;
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    renderInspector();
  }

  return {
    mount(el) {
      closeOpenModals();
      destroyCytoscape();
      isMounted = true;
      mountGen += 1;
      container = el;
      refresh();
      render();
      unsubs.push(bus.on("workflow:catalog:refresh", () => { if (isMounted && container) refresh(); }));
      unsubs.push(bus.on("identity:updated", () => { if (isMounted && container) refresh(); }));
      unsubs.push(bus.on("ui_modules:updated", () => { if (isMounted && container) refresh(); }));
      unsubs.push(bus.on("cognition:workpools:updated", () => {
        loadInferenceCatalog().then(() => { if (isMounted && container && selection) renderInspector(); });
      }));
      unsubs.push(bus.on("cognition:profiles:updated", () => {
        loadInferenceCatalog().then(() => { if (isMounted && container && selection) renderInspector(); });
      }));
      unsubs.push(bus.on("cognition:engines:updated", () => { if (isMounted && container) refresh(); }));
      unsubs.push(bus.on("pack:tampered", () => { if (isMounted && container) render(); }));
      unsubs.push(bus.on("portal:theme:changed", () => {
        if (isCyAlive()) {
          try { cyInstance.style(buildCytoscapeStylesheet()).update(); } catch (_) {}
        }
      }));
      unsubs.push(bus.on("class_explorer:select", (targetCp) => {
        if (!targetCp || !isMounted || !container) return;
        const cleanCp = String(targetCp).trim();
        const found = byPath.get(cleanCp) || classes.find(c => c.node_id === cleanCp || c.class_path === cleanCp);
        if (loading || !found) {
          bus.setState("pendingClassSelect", cleanCp);
          if (!loading && classes.length === 0) refresh();
        } else {
          bus.setState("pendingClassSelect", null);
          navigateTo(found.class_path);
        }
      }));
    },
    unmount() {
      isMounted = false;
      mountGen += 1;
      while (unsubs.length) {
        const u = unsubs.pop();
        try { u(); } catch (_) { /* listener already gone */ }
      }
      destroyCytoscape();
      closeOpenModals();
      loading = false;
      selection = null;
      currentSnippets = null;
      container = null;
    }
  };
}

const CLASS_SLUG_RE = /^[a-z0-9][a-z0-9_-]*$/;

export function resolveClassNodePath({
  isNew = true,
  kind = "class",
  parentPath = "",
  slug = "",
  instanceRoot = "",
  byPath = null,
  initialClassPath = ""
} = {}) {
  const cleanKind = String(kind || "class").trim() || "class";
  const cleanInst = String(instanceRoot || "").trim();
  const cleanParent = String(parentPath || "").trim();
  const getFromByPath = (cp) => {
    if (!cp || !byPath) return null;
    return typeof byPath.get === "function" ? byPath.get(cp) : (byPath[cp] || null);
  };

  if (!isNew) {
    const existingCp = String(initialClassPath || "").trim();
    const existingNode = getFromByPath(existingCp);
    const derivedDom = existingNode?.domain || (existingCp.includes(".") ? existingCp.split(".")[0] : existingCp);
    return {
      classPath: existingCp,
      parentClassPath: cleanParent || existingNode?.parent_class_path || null,
      domain: derivedDom,
      slugValid: true,
      error: null
    };
  }

  const rawSlug = String(slug || "").trim();
  const slugValid = CLASS_SLUG_RE.test(rawSlug);
  const slugError = !rawSlug
    ? "Slug is required"
    : (!slugValid ? "Slug must match ^[a-z0-9][a-z0-9_-]*$ (no dots, spaces, or uppercase)" : null);

  const parentNode = getFromByPath(cleanParent);
  const nonRootParent = (cleanParent && cleanParent !== cleanInst) ? cleanParent : "";
  const parentDom = (parentNode && parentNode.domain && parentNode.kind !== "instance")
    ? String(parentNode.domain).trim()
    : (nonRootParent ? nonRootParent.split(".")[0] : "");

  if (cleanKind === "domain") {
    return {
      classPath: rawSlug,
      parentClassPath: cleanInst || null,
      domain: rawSlug,
      slugValid,
      error: slugError
    };
  }

  if (cleanKind === "surface") {
    return {
      classPath: rawSlug ? `surface.${rawSlug}` : "",
      parentClassPath: "system",
      domain: "system",
      slugValid,
      error: slugError
    };
  }

  if (cleanKind === "substrate") {
    const effectiveParent = nonRootParent || rawSlug;
    const domain = parentDom || rawSlug;
    return {
      classPath: rawSlug ? `substrate.${rawSlug}` : "",
      parentClassPath: effectiveParent || null,
      domain,
      slugValid,
      error: slugError
    };
  }

  if (cleanKind === "ui_module") {
    const domain = parentDom || "";
    const cp = (rawSlug && domain) ? (domain === "ui" ? `ui.${rawSlug}` : `ui.${domain}.${rawSlug}`) : "";
    let err = slugError;
    if (!err && !nonRootParent) err = "Select a non-root parent class or domain";
    return {
      classPath: cp,
      parentClassPath: nonRootParent || null,
      domain,
      slugValid: Boolean(slugValid && nonRootParent),
      error: err
    };
  }

  if (cleanKind === "setting") {
    const domain = parentDom || (nonRootParent ? nonRootParent.split(".")[0] : "");
    let err = slugError;
    if (!nonRootParent) {
      if (!err) err = "Select a Parent Domain, Class, or User first";
    } else if (/(^|\.)settings(\.|$)/.test(nonRootParent)) {
      err = "Do not place settings under a .settings grouping folder; place directly under a domain, class, or identity.user.<pid>";
    } else if (nonRootParent === "identity.user") {
      err = "Personal settings must be placed under an identity.user.<pid> user node";
    } else if (!err && rawSlug === "settings") {
      err = "Slug 'settings' is reserved; place settings directly under their owning domain or class";
    } else if (!err && rawSlug && !/^[a-z0-9][a-z0-9_]*$/.test(rawSlug)) {
      err = "Setting key must match ^[a-z0-9][a-z0-9_]*$ (lowercase letters, digits, underscores)";
    }
    const cp = (rawSlug && nonRootParent && !err) ? `${nonRootParent}.${rawSlug}` : "";
    if (!err && cp && (/(^|\.)settings(\.|$)/.test(cp) || ["system.settings.get", "system.settings.list", "system.settings.set"].includes(cp))) {
      err = `Reserved or disallowed setting path: ${cp}`;
    } else if (!err && cp && cp.startsWith("identity.user.") && !/^identity\.user\.[A-Za-z0-9_-]+\.[a-z0-9][a-z0-9_]*$/.test(cp)) {
      err = "Personal settings must match identity.user.<pid>.<key>";
    } else if (!err && cp && cp.startsWith("system.default.")) {
      err = "Settings cannot be placed under system.default.*";
    }
    return {
      classPath: cp,
      parentClassPath: nonRootParent || null,
      domain,
      slugValid: Boolean(slugValid && nonRootParent && !err),
      error: err
    };
  }

  if (cleanKind === "mode") {
    let err = slugError;
    if (!err && nonRootParent !== "system.mode") {
      err = "Operating modes must be created under parent system.mode";
    }
    const cp = (!rawSlug || err) ? "" : `system.mode.${rawSlug}`;
    return {
      classPath: cp,
      parentClassPath: "system.mode",
      domain: "system",
      slugValid: Boolean(slugValid && nonRootParent === "system.mode" && !err),
      error: err
    };
  }

  const domain = parentDom || (nonRootParent ? nonRootParent.split(".")[0] : "");
  const cp = (rawSlug && nonRootParent) ? `${nonRootParent}.${rawSlug}` : "";
  let err = slugError;
  if (!err && !nonRootParent) err = "Select a Parent Class / Domain first";
  return {
    classPath: cp,
    parentClassPath: nonRootParent || null,
    domain,
    slugValid: Boolean(slugValid && nonRootParent),
    error: err
  };
}
