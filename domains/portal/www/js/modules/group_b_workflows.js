// SPDX-License-Identifier: Apache-2.0
import { escapeHtml, showPortalToast, unwrapClientOrThrow } from "../crypto_edge.js?v=1796500044";
import { createPackSealBadgeEl, isPackNodeSealed, uiAlert, uiConfirm, uiPrompt, uiToast } from "../ui_chrome.js?v=1796500044";
import { createSvgIcon, iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500044";
import {
  getStepMeta,
  getDraftStorageKey,
  cloneWorkflowSnapshot,
  isUserWorkflowNamespace,
  isPersonalWorkflow,
  isForeignPersonalWorkflow,
  getPersonalWorkflowOwner,
  markWorkflowDirty,
  loadWorkflowWithDraft,
  validateWorkflowStep,
  validateWorkflowSteps,
  computeWorkflowDiff,
  deriveWorkflowTier,
  openLargeTextEditorModal,
  GATEWAY_WORKFLOW_TARGETS,
  resolveGatewayWorkersFromBus,
  renderGatewayWorkerPickerHtml,
  SUBSTRATE_ACTIONS,
  SUBSTRATE_ACTION_SCHEMAS,
  syncSubstrateActionsFromCatalog,
  createWorkflowStepInspectorModule,
  createWorkflowRunMonitorModule,
  createWorkflowApprovalsModule,
  isJsonSchemaObject,
  unwrapSchemaProperties,
  wrapSchemaProperties,
  resolveWorkflowCallTarget,
  resolveWorkflowCallInputs,
  findWorkflowByTarget,
  matchesRunToWorkflow
} from "./wf_inspector_monitors.js?v=1796500044";

export {
  cloneWorkflowSnapshot,
  isUserWorkflowNamespace,
  validateWorkflowStep,
  validateWorkflowSteps,
  computeWorkflowDiff,
  deriveWorkflowTier,
  openLargeTextEditorModal,
  GATEWAY_WORKFLOW_TARGETS,
  resolveGatewayWorkersFromBus,
  renderGatewayWorkerPickerHtml,
  SUBSTRATE_ACTIONS,
  SUBSTRATE_ACTION_SCHEMAS,
  syncSubstrateActionsFromCatalog,
  createWorkflowStepInspectorModule,
  createWorkflowRunMonitorModule,
  createWorkflowApprovalsModule,
  isJsonSchemaObject,
  unwrapSchemaProperties,
  wrapSchemaProperties,
  resolveWorkflowCallTarget,
  resolveWorkflowCallInputs,
  findWorkflowByTarget,
  matchesRunToWorkflow
};

function normalizePendingWorkflowSelect(raw) {
  if (!raw) return null;
  if (typeof raw === "object" && raw !== null) {
    const id = String(raw.workflowIdOrPath || raw.id || "").trim();
    return id ? { workflowIdOrPath: id, preserveTrace: Boolean(raw.preserveTrace) } : null;
  }
  const id = String(raw).trim();
  return id ? { workflowIdOrPath: id, preserveTrace: false } : null;
}

if (typeof document !== "undefined" && !document.getElementById("flock-wf-studio-css")) {
  const st = document.createElement("style");
  st.id = "flock-wf-studio-css";
  st.textContent = [
    ".si-wrap{display:flex;flex-direction:column;height:100%;",
    "padding:0;gap:9px;overflow-y:auto;}",
    ".si-wrap > :not(.si-hdr){margin-left:11px;margin-right:11px;}",
    ".si-wrap > :last-child{margin-bottom:11px;}",
    ".si-hdr{position:sticky;top:0;z-index:20;background:var(--bg-panel);",
    "margin:0;padding:9px 11px;display:flex;",
    "justify-content:space-between;align-items:center;",
    "border-bottom:1px solid var(--border);font-weight:700;font-size:0.79rem;",
    "box-shadow:var(--shadow-sm);}",
    ".si-lbl{font-size:0.69rem;color:var(--muted);display:block;",
    "margin-bottom:3px;font-weight:600;}",
    ".si-inp{width:100%;box-sizing:border-box;background:var(--bg-card);",
    "border:1px solid var(--border);color:var(--text);padding:5px 7px;",
    "border-radius:5px;font-family:monospace;font-size:0.74rem;",
    "outline:none;}",
    ".si-inp:focus{border-color:var(--accent);}",
    ".si-grid2{display:grid;grid-template-columns:1fr 1fr;gap:6px;}",
    ".si-box{padding:8px;background:var(--bg-code);",
    "border:1px solid var(--border);border-radius:6px;",
    "display:flex;flex-direction:column;gap:6px;}",
    ".si-pre{margin:3px 0 0;padding:8px;background:var(--bg-code);",
    "border:1px solid var(--border);border-radius:6px;",
    "font-size:0.72rem;overflow:auto;white-space:pre-wrap;",
    "font-family:monospace;}",
    ".wf-card{width:240px;padding:10px 16px 10px 14px;",
    "border-radius:10px;background:var(--bg-card);",
    "border:2px solid var(--border);cursor:pointer;display:flex;",
    "flex-direction:column;gap:5px;position:relative;",
    "box-shadow:0 6px 16px rgba(0,0,0,0.38);user-select:none;",
    "transition:transform 0.1s,border-color 0.12s;}",
    ".wf-card.is-drop-target{border-color:var(--status-info)!important;",
    "box-shadow:0 0 0 3px var(--status-info-border)!important;",
    "transform:scale(1.02);}",
    ".wf-card.is-dragging{opacity:0.45;}",
    ".wf-step-grip{cursor:grab;color:var(--muted);font-size:0.85rem;",
    "padding-right:3px;touch-action:none;}",
    ".wf-step-grip:active{cursor:grabbing;}",
    ".wf-port{width:18px;height:18px;border-radius:50%;",
    "font-size:0.61rem;display:flex;align-items:center;",
    "justify-content:center;font-family:monospace;cursor:crosshair;",
    "z-index:5;touch-action:none;transition:transform 0.12s;}",
    ".wf-port:hover{transform:scale(1.22);}",
    ".wf-in-port{width:12px;height:12px;border-radius:50%;",
    "position:absolute;left:-7px;top:calc(50% - 6px);",
    "background:var(--bg-panel);border:2px solid #3b82f6;z-index:4;",
    "pointer-events:auto;}",
    ".wf-wire-hit{fill:none;stroke:transparent;stroke-width:14px;",
    "cursor:pointer;pointer-events:stroke;}",
    ".wf-wire-vis{fill:none;pointer-events:none;",
    "transition:stroke-width 0.12s;}",
    ".wf-edge-group:hover .wf-wire-vis,",
    ".wf-edge-group.is-selected .wf-wire-vis{",
    "stroke-width:3.5px!important;",
    "filter:drop-shadow(0 0 6px rgba(99,102,241,0.8));}",
    ".wf-edge-group.is-splice-target .wf-wire-vis{",
    "stroke:var(--status-info)!important;stroke-width:4px!important;}",
    "#wf-canvas-backdrop{cursor:grab;}",
    "#wf-canvas-backdrop.is-panning{cursor:grabbing;user-select:none;}",
    ".wf-ctx-menu{position:fixed;z-index:9999;min-width:215px;",
    "background:var(--bg-panel);border:1px solid var(--accent);",
    "border-radius:8px;padding:5px;",
    "box-shadow:0 16px 38px rgba(0,0,0,0.8);display:flex;",
    "flex-direction:column;gap:2px;}",
    ".wf-ctx-item{display:flex;justify-content:space-between;",
    "align-items:center;background:transparent;border:none;",
    "color:var(--text);padding:6px 9px;border-radius:5px;",
    "font-size:0.76rem;cursor:pointer;text-align:left;}",
    ".wf-ctx-item:hover:not(:disabled){",
    "background:var(--accent-soft);}",
    ".wf-ctx-item:disabled{opacity:0.4;cursor:not-allowed;}",
    ".wf-ctx-sep{height:1px;background:var(--border);margin:3px 0;}"
  ].join("");
  document.head.appendChild(st);
}

export function createWorkflowDirectoryModule({ client, bus }) {
  let container = null;
  let workflows = [];
  const serverWorkflowsByPath = new Map();
  const VALID_SCOPES = new Set(["building", "system", "all"]);
  function normalizeScope(val) {
    if (val === "ui_app") return "system";
    if (val === "system_all") return "all";
    return VALID_SCOPES.has(val) ? val : "building";
  }
  let scopeTab = normalizeScope(bus.getState("wfDirScope"));
  let selectedTags = new Set();
  let selectedTier = "all";
  let selectedSurfaces = new Set();
  let selectedStatuses = new Set();
  let filterPopoverOpen = false;
  let searchQuery = "";
  let savedScrollTop = 0;
  let dirCtxMenu = null;
  const savedFoldersInit = bus.getState("wfExpandedFolders");
  const expandedFolders = new Set(Array.isArray(savedFoldersInit) ? savedFoldersInit : []);
  const virtualFoldersKey = "flock_wf_virtual_folders_v1";
  const RUN_WINDOW_LABELS = { 5: "5m", 15: "15m", 60: "1h", 360: "6h", 1440: "24h", 10080: "7d", 0: "All" };

  function getActiveRunWindowMins() {
    const raw = bus.getState("runMonWindowMins", 60);
    if (raw === null || raw === undefined || raw === "") return 60;
    const n = Number(raw);
    return Number.isFinite(n) && Object.prototype.hasOwnProperty.call(RUN_WINDOW_LABELS, n) ? n : 60;
  }

  function getActiveRunWindowLabel() {
    return RUN_WINDOW_LABELS[getActiveRunWindowMins()] || "1h";
  }

  function persistExpandedFolders() {
    bus.setState("wfExpandedFolders", Array.from(expandedFolders));
  }

  function setScopeTab(nextScope, emitRender = true) {
    const norm = normalizeScope(nextScope);
    scopeTab = norm;
    if (bus.getState("wfDirScope") !== norm) {
      bus.setState("wfDirScope", norm);
    }
    if (emitRender) {
      savedScrollTop = 0;
      render();
    }
  }

  function hasActivePopoverFilter() {
    return (
      selectedTags.size > 0 ||
      selectedTier !== "all" ||
      selectedSurfaces.size > 0 ||
      selectedStatuses.size > 0
    );
  }

  function resetPopoverFilters() {
    selectedTags.clear();
    selectedTier = "all";
    selectedSurfaces.clear();
    selectedStatuses.clear();
  }

  function getWfTags(w) {
    return Array.isArray(w?.tags) ? w.tags.map(t => String(t).toLowerCase()) : [];
  }

  function matchesScopeTab(w, scope) {
    if (scope === "all") return true;
    const wTags = getWfTags(w);
    if (scope === "building") {
      return (
        wTags.includes("component") ||
        wTags.includes("command") ||
        /^identity\.user\.[^.]+\./.test(String(w?.class_path || "")) ||
        isPersonalWorkflow(w) ||
        Boolean(w?.is_template) ||
        (Array.isArray(w?.aliases) && w.aliases.length > 0)
      );
    }
    if (scope === "system") {
      return wTags.includes("system");
    }
    return true;
  }

  function getVirtualFolders() {
    try {
      const raw = localStorage.getItem(virtualFoldersKey) || "[]";
      return JSON.parse(raw);
    } catch (_) {
      return [];
    }
  }

  function saveVirtualFolders(list) {
    const uniq = Array.from(new Set(list)).sort();
    localStorage.setItem(virtualFoldersKey, JSON.stringify(uniq));
  }

  function closeDirMenu() {
    if (dirCtxMenu) {
      dirCtxMenu.remove();
      dirCtxMenu = null;
    }
  }

  function hasLocalDraft(cp) {
    return Boolean(localStorage.getItem(getDraftStorageKey(cp)));
  }

  function countAllDrafts() {
    return workflows.filter(w => hasLocalDraft(w.class_path)).length;
  }

  let recentFailedCounts = new Map();
  let errorLoadSeq = 0;

  function getWorkflowErrorCount(wf) {
    if (!wf) return 0;
    return Math.max(
      wf.class_path ? (recentFailedCounts.get(wf.class_path) || 0) : 0,
      wf.workflow_id ? (recentFailedCounts.get(wf.workflow_id) || 0) : 0,
      wf.node_id ? (recentFailedCounts.get(wf.node_id) || 0) : 0
    );
  }

  function isWorkflowRecentlyErrored(wf) {
    return getWorkflowErrorCount(wf) > 0;
  }

  function canReuseRunMonSnapshot(snap, windowMins) {
    return Boolean(
      snap &&
      Array.isArray(snap.runs) &&
      snap.wfFilter === "" &&
      snap.hidePolling === false &&
      Number(snap.windowMins) === windowMins &&
      (snap.statusFilter === "" || snap.statusFilter === "failed")
    );
  }

  async function loadRecentErrors() {
    const seq = ++errorLoadSeq;
    const windowMins = getActiveRunWindowMins();
    const snap = bus.getState("runMonSnapshot", null);
    if (canReuseRunMonSnapshot(snap, windowMins) && (Date.now() - Number(snap.ts || 0)) < 5000) {
      recentFailedCounts = computeFailedCountsFromRuns(snap.runs);
      render();
      return;
    }
    try {
      const resp = await client.call("workflow/studio/list_runs", {
        workflow_filter: "",
        window_minutes: windowMins,
        status_filter: "failed",
        hide_polling: "false"
      });
      if (!container || seq !== errorLoadSeq) return;
      const data = client.unwrapResult(resp) || {};
      const runsList = Array.isArray(data.runs) ? data.runs : [];
      recentFailedCounts = computeFailedCountsFromRuns(runsList);
      render();
    } catch (_) {}
  }

  function expandWorkflowFolders(classPath) {
    if (!classPath) return;
    const parts = String(classPath).split(".");
    let changed = false;
    for (let i = 1; i < parts.length; i++) {
      const seg = parts.slice(0, i).join(".");
      if (!expandedFolders.has(seg)) {
        expandedFolders.add(seg);
        changed = true;
      }
    }
    if (changed) persistExpandedFolders();
  }

  async function loadCatalog() {
    if (!container) return;
    const scrollEl = container.querySelector(".wf-dir-scroll");
    if (scrollEl) savedScrollTop = scrollEl.scrollTop;

    loadRecentErrors();
    const resp = await client.call("workflow/studio/list", {});
    const data = client.unwrapResult(resp) || {};
    workflows = Array.isArray(data.workflows) ? data.workflows : [];
    serverWorkflowsByPath.clear();
    const serverMap = {};
    for (const w of workflows) {
      const cleanSnap = cloneWorkflowSnapshot(w, null, { authoritativeSnapshot: true });
      w.tier = cleanSnap.tier;
      w._cleanSnapshot = cleanSnap;
      w._original_class_path = cleanSnap.class_path;
      w._server_class_path = cleanSnap.class_path;
      const storedClean = cloneWorkflowSnapshot(cleanSnap, null, { authoritativeSnapshot: true });
      serverWorkflowsByPath.set(cleanSnap.class_path, storedClean);
      serverMap[cleanSnap.class_path] = cloneWorkflowSnapshot(cleanSnap, null, { authoritativeSnapshot: true });
    }
    if (!bus.sharedState) bus.sharedState = {};
    bus.sharedState.workflowServerSnapshots = serverMap;
    bus.setState("workflowCatalog", workflows);
    if (Array.isArray(data.personas)) bus.setState("studioPersonas", data.personas);
    if (Array.isArray(data.cognitive_profiles)) bus.setState("studioCognitiveProfiles", data.cognitive_profiles);
    if (Array.isArray(data.gateway_workers)) bus.setState("studioGatewayWorkers", data.gateway_workers);
    if (Array.isArray(data.substrates)) {
      bus.setState("studioSubstrates", data.substrates);
      syncSubstrateActionsFromCatalog(data.substrates);
      bus.setState("substrateActions", { ...SUBSTRATE_ACTIONS });
    }

    const pendingObj = normalizePendingWorkflowSelect(bus.getState("pendingWorkflowSelect"));
    if (pendingObj && workflows.length > 0) {
      const match = findWorkflowByTarget(workflows, pendingObj.workflowIdOrPath);
      if (match) {
        bus.setState("pendingWorkflowSelect", null);
        expandWorkflowFolders(match.class_path);
        if (!matchesScopeTab(match, scopeTab) || hasActivePopoverFilter()) {
          resetPopoverFilters();
          setScopeTab("all", false);
        }
        searchQuery = "";
        selectWorkflow(match, true, false, { preserveTrace: pendingObj.preserveTrace });
        render();
        updateSelectionHighlight(match.class_path);
        return;
      }
    }

    const activeTrace = bus.getState("activeRunTrace");
    const activeWf = bus.getState("activeWorkflow");
    if (activeTrace && workflows.length > 0) {
      const traceMatch = workflows.find(w => matchesRunToWorkflow(activeTrace, w));
      if (traceMatch && (!activeWf || !matchesRunToWorkflow(activeTrace, activeWf))) {
        expandWorkflowFolders(traceMatch.class_path);
        if (!matchesScopeTab(traceMatch, scopeTab) || hasActivePopoverFilter()) {
          resetPopoverFilters();
          setScopeTab("all", false);
        }
        searchQuery = "";
        selectWorkflow(traceMatch, true, false, { preserveTrace: true });
        render();
        updateSelectionHighlight(traceMatch.class_path);
        return;
      }
    }

    if (!activeWf && workflows.length > 0) {
      const stickyCp = bus.getState("activeWorkflowClassPath");
      const restoredWf = stickyCp
        ? findWorkflowByTarget(workflows, stickyCp)
        : null;
      const defWf = restoredWf
        || workflows.find(w => w.class_path === "room.orchestration.turn")
        || workflows[0];
      if (restoredWf) expandWorkflowFolders(restoredWf.class_path);
      const hasStickyStep = Boolean(restoredWf && bus.getState("activeStepId"));
      selectWorkflow(defWf, !hasStickyStep, hasStickyStep);
    } else if (activeWf) {
      const activeCp = activeWf._original_class_path || activeWf._server_class_path || activeWf.class_path;
      const srv = workflows.find(
        w => w.class_path === activeCp || w.class_path === activeWf.class_path
      );
      if (srv) {
        const cleanSnap = cloneWorkflowSnapshot(srv, null, { authoritativeSnapshot: true });
        if (activeWf._isHistoricalPreview && activeWf._viewingVersion) {
          activeWf.is_locked = srv.is_locked;
          activeWf._server_class_path = cleanSnap.class_path;
          activeWf._original_class_path = cleanSnap.class_path;
          activeWf._cleanSnapshot = cleanSnap;
          activeWf._original = cloneWorkflowSnapshot(cleanSnap, null, { authoritativeSnapshot: true });
          activeWf._liveSteps = JSON.parse(JSON.stringify(cleanSnap.steps_json || []));
        } else {
          const liveBaseline = JSON.parse(JSON.stringify(cleanSnap.steps_json || []));
          const hydrated = loadWorkflowWithDraft(srv);
          hydrated.is_locked = srv.is_locked;
          hydrated._server_class_path = cleanSnap.class_path;
          hydrated._original_class_path = cleanSnap.class_path;
          hydrated._cleanSnapshot = cleanSnap;
          hydrated._original = cloneWorkflowSnapshot(cleanSnap, null, { authoritativeSnapshot: true });
          hydrated._liveSteps = liveBaseline;
          bus.setState("activeWorkflow", hydrated);
        }
      }
    }
    render();
  }

  function selectWorkflow(rawWf, resetToIngress = true, preserveStep = false, opts = {}) {
    if (!rawWf) return;
    const scrollEl = container?.querySelector(".wf-dir-scroll");
    if (scrollEl) savedScrollTop = scrollEl.scrollTop;

    const baseSrc = rawWf._cleanSnapshot || serverWorkflowsByPath.get(rawWf._original_class_path || rawWf.class_path) || rawWf;
    const cleanSnap = cloneWorkflowSnapshot(baseSrc, null, { authoritativeSnapshot: true });
    const origCp = rawWf._original_class_path || rawWf._server_class_path || cleanSnap.class_path;
    const liveBaseline = JSON.parse(JSON.stringify(cleanSnap.steps_json || []));
    const wfCopy = loadWorkflowWithDraft(rawWf);
    wfCopy._original_class_path = origCp;
    wfCopy._server_class_path = rawWf._server_class_path || origCp;
    wfCopy._cleanSnapshot = cleanSnap;
    wfCopy._original = cloneWorkflowSnapshot(cleanSnap, null, { authoritativeSnapshot: true });
    wfCopy._liveSteps = liveBaseline;
    const prevWf = bus.getState("activeWorkflow");
    const isDiff = !prevWf || prevWf.class_path !== wfCopy.class_path;

    const trace = bus.getState("activeRunTrace");
    if (trace && !opts.preserveTrace && !matchesRunToWorkflow(trace, wfCopy)) {
      bus.setState("activeRunTrace", null);
    }

    bus.setState("activeWorkflowClassPath", origCp || wfCopy.class_path);
    bus.setState("activeWorkflow", wfCopy);
    if (!preserveStep && (resetToIngress || isDiff)) {
      bus.setState("activeStepId", "__ingress__");
    }
    updateSelectionHighlight(wfCopy.class_path);
  }

  function updateSelectionHighlight(activeCp) {
    if (!container) return;
    container.querySelectorAll(".wf-dir-item").forEach(el => {
      const cp = el.dataset.classpath;
      el.classList.toggle("active", cp === activeCp);
      const dotEl = el.querySelector(".wf-draft-dot");
      if (dotEl) {
        dotEl.style.display = hasLocalDraft(cp)
          ? "inline-block"
          : "none";
      }
    });
    const draftChip = container.querySelector('[data-filter-status="drafts"]');
    if (draftChip) {
      draftChip.textContent = `● Drafts (${countAllDrafts()})`;
    }
  }

  function buildClassTree(list) {
    const root = { children: {}, leaves: [], count: 0 };
    if (scopeTab === "all" && !hasActivePopoverFilter() && !searchQuery) {
      for (const vf of getVirtualFolders()) {
        const parts = vf.split(".").filter(Boolean);
        let curr = root;
        for (const seg of parts) {
          if (!curr.children[seg]) {
            curr.children[seg] = { children: {}, leaves: [], count: 0 };
          }
          curr = curr.children[seg];
        }
      }
    }
    for (const wf of list) {
      const parts = String(wf.class_path || "").split(".");
      let curr = root;
      curr.count++;
      for (let i = 0; i < parts.length - 1; i++) {
        const seg = parts[i];
        if (!curr.children[seg]) {
          curr.children[seg] = { children: {}, leaves: [], count: 0 };
        }
        curr = curr.children[seg];
        curr.count++;
      }
      curr.leaves.push(wf);
    }
    return root;
  }

  function collectAllFolderPaths(node, prefix = "", out = []) {
    for (const seg of Object.keys(node.children)) {
      const fullSeg = prefix ? `${prefix}.${seg}` : seg;
      out.push(fullSeg);
      collectAllFolderPaths(node.children[seg], fullSeg, out);
    }
    return out;
  }

  function hasUnresolvedStep(stepList, wfCat, subCat) {
    if (!Array.isArray(stepList)) return false;
    for (const s of stepList) {
      if (!validateWorkflowStep(s, wfCat, subCat).valid) return true;
      if (Array.isArray(s.steps) && hasUnresolvedStep(s.steps, wfCat, subCat)) return true;
    }
    return false;
  }

  function renderTreeBranch(node, activeCp, prefix = "", depth = 0) {
    const padLeft = depth * 10;
    const foldersHtml = Object.keys(node.children).sort().map(seg => {
      const fullSeg = prefix ? `${prefix}.${seg}` : seg;
      const childNode = node.children[seg];
      const isOpen =
        Boolean(searchQuery) ||
        selectedStatuses.has("drafts") ||
        expandedFolders.has(fullSeg);
      const sumStyle = [
        "cursor:pointer;font-size:0.74rem;font-weight:600;",
        "color:var(--text-secondary);border-radius:4px;user-select:none;",
        "display:flex;align-items:center;",
        "justify-content:space-between;",
        `padding:3px 6px 3px ${padLeft + 4}px;`
      ].join("");
      const inner = renderTreeBranch(
        childNode,
        activeCp,
        fullSeg,
        depth + 1
      );
      return `
        <details class="wf-dir-folder"
          data-path="${escapeHtml(fullSeg)}"
          ${isOpen ? "open" : ""} style="margin-top:2px;">
          <summary class="wf-folder-sum"
            data-folder-path="${escapeHtml(fullSeg)}"
            style="${sumStyle}">
            <span style="display:inline-flex;align-items:center;gap:5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
              ${iconSpanHtml("folder", { size: 12 })} <span style="font-family:monospace;">${escapeHtml(seg)}</span>
            </span>
            <span style="font-size:0.62rem;color:var(--muted);font-family:monospace;">
              ${childNode.count}
            </span>
          </summary>
          ${inner}
        </details>
      `;
    }).join("");

    const leavesHtml = node.leaves.map(wf => {
      const isSelected = Boolean(activeCp && wf.class_path === activeCp);
      const leafSeg = wf.class_path.split(".").pop();
      const tierInfo = deriveWorkflowTier(wf.steps_json || wf.steps, wf.class_path);
      const tierBadge = tierInfo.label === "T2 Composite" ? "T2" : "T1";
      const tierColor = tierInfo.tier === "primitive" ? "var(--accent-text)" : "var(--status-success)";
      const isDirty = hasLocalDraft(wf.class_path);
      const valErrors = validateWorkflowSteps(wf, workflows, SUBSTRATE_ACTIONS);
      const hasUnresolved = valErrors.length > 0;
      const warnBadge = hasUnresolved ? `<span title="${escapeHtml(valErrors.join("; "))}" style="color:var(--status-danger);font-size:0.72rem;margin-left:3px;font-weight:700;">⚠️</span>` : "";
      const failCount = getWorkflowErrorCount(wf);
      const hasError = failCount > 0;
      const winLbl = getActiveRunWindowLabel();
      const failNoun = failCount === 1 ? "failed run" : "failed runs";
      const errTitle = winLbl === "All" ? `${failCount} ${failNoun} (all time)` : `${failCount} ${failNoun} (last ${winLbl})`;
      const errBadge = hasError ? `<span title="${escapeHtml(errTitle)}" style="color:var(--status-danger);font-size:0.72rem;margin-left:3px;font-weight:700;">🔴</span>` : "";
      const rowStyle = [
        "width:100%;box-sizing:border-box;",
        `padding:4px 8px 4px ${padLeft + 14}px;`,
        "flex-direction:column;align-items:flex-start;",
        "gap:1px;overflow:hidden;"
      ].join("");
      const dotStyle = [
        `display:${isDirty ? "inline-block" : "none"};`,
        "color:var(--status-warn);margin-right:3px;"
      ].join("");
      return `
        <div class="room-btn wf-dir-item ${isSelected ? "active" : ""}"
          draggable="true"
          data-classpath="${escapeHtml(wf.class_path)}"
          data-wfname="${escapeHtml(wf.name || leafSeg)}"
          style="${rowStyle}">
          <div style="display:flex;width:100%;justify-content:space-between;align-items:center;gap:4px;min-width:0;">
            <span style="font-family:monospace;font-size:0.74rem;color:${isSelected ? "var(--accent-text)" : tierColor};overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;min-width:0;">
              ${wf.is_locked ? iconSpanHtml("lock", { size: 11 }) + " " : ""}<span class="wf-draft-dot" style="${dotStyle}">●</span>${escapeHtml(leafSeg)}${warnBadge}${errBadge}<span class="wf-pack-icon-slot" data-pack-slot="${escapeHtml(wf.class_path)}"></span>
            </span>
            <span style="font-size:0.61rem;padding:0 4px;border-radius:3px;background:var(--bg-subtle);color:${tierColor};font-family:monospace;flex-shrink:0;" title="${escapeHtml(tierInfo.reason)}">
              ${tierBadge}
            </span>
          </div>
          <div style="font-size:0.67rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;width:100%;">
            ${escapeHtml(wf.name || wf.class_path)}
          </div>
        </div>
      `;
    }).join("");

    return foldersHtml + leavesHtml;
  }

  function openNewWorkflowModal(prefilledPrefix = "") {
    const isAdmin = client.role === "admin";
    const personalOwnerId = client?.principalId || "me";
    const personalBase = `identity.user.${personalOwnerId}`;
    const personalPrefix = `${personalBase}.`;
    let startSlug = "";
    if (prefilledPrefix) {
      if (!isAdmin && (prefilledPrefix === personalBase || prefilledPrefix.startsWith(personalPrefix))) {
        startSlug = prefilledPrefix === personalBase
          ? ""
          : prefilledPrefix.slice(personalPrefix.length) + ".";
      } else if (!isAdmin) {
        startSlug = prefilledPrefix.split(".").pop() + ".";
      } else {
        startSlug = prefilledPrefix + ".";
      }
    }

    const modal = document.createElement("div");
    modal.className = "modal-backdrop";
    modal.style.display = "flex";
    modal.innerHTML = `
      <div class="modal" style="width:490px;">
        <div style="font-weight:700;font-size:0.9rem;">
          ⚡ Create New Workflow
        </div>
        <div style="margin-top:8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;gap:6px;flex-wrap:wrap;">
            <label class="si-lbl" style="margin:0;">Class Path</label>
            <div style="display:flex;align-items:center;gap:6px;">
              <span id="nw-domain-badge" style="font-family:monospace;font-size:0.66rem;padding:1px 6px;border-radius:4px;background:var(--accent-soft);border:1px solid var(--accent-border);color:var(--accent-text);">domain: ${escapeHtml(((!isAdmin || startSlug.startsWith(personalPrefix)) ? "identity" : (startSlug.split(".")[0] || "identity")))}</span>
              <button type="button" id="nw-macro-prefix-btn" class="pnl-btn"
                style="font-size:0.65rem;padding:1px 7px;color:var(--status-info);border-color:var(--status-info-border);"
                title="Fill your personal workflow namespace (${escapeHtml(personalPrefix)})">
                👤 identity.user.${escapeHtml(personalOwnerId)}.*
              </button>
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:4px;">
            ${!isAdmin ? `
            <span id="nw-prefix-pill" style="display:inline-block;padding:5px 7px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-family:monospace;font-size:0.73rem;color:var(--status-success);white-space:nowrap;">
              ${escapeHtml(personalPrefix)}
            </span>` : ""}
            <input id="nw-cp" class="si-inp" type="text" value="${escapeHtml(startSlug)}" placeholder="${isAdmin ? "domain.category.action" : "my_workflow"}" />
          </div>
          <div style="font-size:0.68rem;color:var(--muted);margin-top:4px;">
            ${isAdmin ? "Namespace determines tier: identity.user.* is strictly T2 Composite (for all users); all domain/system namespaces are T1 Primitive." : "Personal workflows are stored privately in your identity.user.<id> namespace (T2 Composite)."}
          </div>
        </div>
        <div style="margin-top:8px;">
          <label class="si-lbl">Display Title</label>
          <input id="nw-name" class="si-inp" style="font-family:inherit;" type="text" placeholder="e.g. Weekly Quiz Generator" />
        </div>
        <div id="nw-tpl-wrap" style="display:flex;align-items:center;gap:6px;margin-top:8px;">
          <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;margin:0;color:var(--text);font-size:0.74rem;">
            <input id="nw-tpl" type="checkbox" style="width:auto;" />
            <span>Share as Template</span>
          </label>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px;">
          <button id="nw-cancel" class="btn btn-ghost btn-sm" type="button">Cancel</button>
          <button id="nw-create" class="btn btn-sm" type="button">Create & Open</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);

    const cpInput = modal.querySelector("#nw-cp");
    const nameInput = modal.querySelector("#nw-name");
    const domBadge = modal.querySelector("#nw-domain-badge");
    let modalDomain = (!isAdmin || startSlug.startsWith(personalPrefix)) ? "identity" : (startSlug.split(".")[0] || "");
    let modalCategory = (!isAdmin || startSlug.startsWith(personalPrefix)) ? "user" : (startSlug.split(".")[1] || "general");
    let modalParentCp = (!isAdmin || startSlug.startsWith(personalPrefix)) ? personalBase : "";
    let modalTags = (!isAdmin || startSlug.startsWith(personalPrefix)) ? ["command"] : ["component"];

    const syncModalDomain = () => {
      const raw = cpInput.value.trim().toLowerCase();
      if (!isAdmin || raw.startsWith(personalPrefix)) {
        modalDomain = "identity";
        modalCategory = "user";
        modalParentCp = personalBase;
        modalTags = ["command"];
      } else {
        const parts = raw.split(".").filter(Boolean);
        modalDomain = parts[0] || "";
        modalCategory = parts[1] || "general";
        modalParentCp = parts.length > 1 ? parts.slice(0, -1).join(".") : "";
        modalTags = ["component"];
      }
      if (domBadge) {
        domBadge.textContent = `domain: ${modalDomain || "(unset)"}`;
      }
    };

    cpInput.addEventListener("input", syncModalDomain);

    modal.querySelector("#nw-macro-prefix-btn")?.addEventListener("click", () => {
      const titleSlug = String(nameInput.value || "")
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9_]+/g, "_")
        .replace(/^_+|_+$/g, "");
      const rawCp = cpInput.value.trim().toLowerCase().replace(/^\/+/, "");
      let slugPart = titleSlug;
      if (rawCp) {
        slugPart = rawCp.startsWith(personalPrefix)
          ? rawCp.slice(personalPrefix.length)
          : rawCp.split(".").pop();
      }
      if (isAdmin) {
        cpInput.value = `${personalPrefix}${slugPart}`;
      } else {
        cpInput.value = slugPart || "";
      }
      modalDomain = "identity";
      modalCategory = "user";
      modalParentCp = personalBase;
      modalTags = ["command"];
      syncModalDomain();
      cpInput.focus();
      cpInput.setSelectionRange(cpInput.value.length, cpInput.value.length);
    });

    modal.querySelector("#nw-cancel").addEventListener("click", () => {
      modal.remove();
    });

    modal.querySelector("#nw-create").addEventListener("click", async () => {
      const rawSlug = cpInput.value.trim().toLowerCase().replace(/\.+$/, "");
      if (!rawSlug) {
        uiToast("Enter a name/slug for the workflow.", "error");
        return;
      }
      let class_path = rawSlug;
      if (!isAdmin) {
        class_path = rawSlug.startsWith(personalPrefix)
          ? rawSlug
          : `${personalPrefix}${rawSlug.split(".").pop()}`;
      }
      const tier = isUserWorkflowNamespace(class_path) ? "composite" : "primitive";
      const cpParts = class_path.split(".").filter(Boolean);
      const isPersonalWf = /^identity\.user\.[^.]+\./.test(class_path);
      const resolvedDomain = isPersonalWf ? "identity" : (cpParts[0] || modalDomain || "identity");
      const resolvedCategory = isPersonalWf ? "user" : (cpParts[1] || modalCategory || "general");
      const resolvedParentCp = isPersonalWf
        ? personalBase
        : (cpParts.length > 1 ? cpParts.slice(0, -1).join(".") : modalParentCp);
      const resolvedTags = isPersonalWf ? ["command"] : (modalTags.length ? modalTags : ["component"]);
      const name =
        nameInput.value.trim() ||
        cpParts[cpParts.length - 1] ||
        class_path;
      const starterSteps = [{
        id: "step_start",
        type: "transform",
        depends_on: [],
        mapping: { status: "initialized" },
        output_key: "result"
      }];
      const isTemplate = Boolean(modal.querySelector("#nw-tpl")?.checked);
      try {
        const resp = await client.call("workflow/studio/save", {
          workflow_id: `wf_${class_path.replace(/\./g, "_")}`,
          old_class_path: class_path,
          class_path,
          parent_class_path: resolvedParentCp,
          domain: resolvedDomain,
          category: resolvedCategory,
          tier,
          name,
          description: "",
          steps_json_str: JSON.stringify(starterSteps),
          allowed_surfaces: ["edge", "http", "uds"],
          event_channel: "",
          cron_expression: "",
          input_schema_str: "{}",
          enabled: "true",
          ai_invokable: "true",
          is_locked: "false",
          aliases: [],
          tags: resolvedTags,
          is_template: String(isTemplate)
        });
        unwrapClientOrThrow(client, resp);
        modal.remove();
        expandWorkflowFolders(class_path);
        await loadCatalog();
        const created = workflows.find(w => w.class_path === class_path);
        if (created) selectWorkflow(created, true);
        showPortalToast(`Created workflow '${class_path}'.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed creating workflow", true);
      }
    });
  }

  async function moveOrRenameWorkflow(wf, newClassPath) {
    const cleanNew = (newClassPath || "").trim().toLowerCase();
    if (!cleanNew || cleanNew === wf.class_path) return;
    try {
      const resp = await client.call("workflow/studio/save", {
        workflow_id: wf.workflow_id,
        old_class_path: wf.class_path,
        class_path: cleanNew,
        tier: wf.tier,
        name: wf.name,
        description: wf.description || "",
        steps_json_str: JSON.stringify(wf.steps_json || []),
        allowed_surfaces: wf.allowed_surfaces || ["edge", "http", "uds"],
        event_channel: wf.event_channel || "",
        cron_expression: wf.cron_expression || "",
        input_schema_str: JSON.stringify(wf.input_schema || {}),
        output_schema_str: JSON.stringify(wf.output_schema || {}),
        enabled: String(wf.enabled !== false),
        ai_invokable: String(wf.ai_invokable !== false),
        is_locked: String(Boolean(wf.is_locked)),
        aliases: wf.aliases || [],
        tags: Array.isArray(wf.tags) ? wf.tags : [],
        is_template:
          (deriveWorkflowTier(wf.steps_json || wf.steps, cleanNew).tier === "composite" || client.role === "admin")
            ? String(Boolean(wf.is_template))
            : "false",
        ...(wf.default_role ? { default_role: wf.default_role } : {})
      });
      unwrapClientOrThrow(client, resp);
      expandWorkflowFolders(cleanNew);
      await loadCatalog();
      const updated = workflows.find(w => w.class_path === cleanNew);
      if (updated) selectWorkflow(updated, false);
      showPortalToast(`Renamed workflow to '${cleanNew}'.`);
    } catch (err) {
      showPortalToast(err?.message || "Rename failed (unlock workflow first).", true);
    }
  }

  function showFolderContextMenu(x, y, folderPath) {
    closeDirMenu();
    const menu = document.createElement("div");
    menu.className = "wf-ctx-menu";
    menu.style.left = `${Math.min(x, window.innerWidth - 230)}px`;
    menu.style.top = `${Math.min(y, window.innerHeight - 220)}px`;
    const isVirtual = getVirtualFolders().includes(folderPath);

    menu.innerHTML = `
      <div style="display:flex;align-items:center;gap:5px;font-size:0.68rem;color:var(--status-success);padding:4px 8px;font-family:monospace;border-bottom:1px solid var(--border);">
        ${iconSpanHtml("folder", { size: 12 })} ${escapeHtml(folderPath)}
      </div>
      <button type="button" class="wf-ctx-item" data-act="new_wf">
        <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("zap", { size: 12 })} New Workflow Here...</span>
      </button>
      <button type="button" class="wf-ctx-item" data-act="new_sub">
        <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("plus", { size: 12 })} New Subfolder...</span>
      </button>
      <button type="button" class="wf-ctx-item" data-act="rename_branch">
        <span>✏️ Rename / Move Branch...</span>
      </button>
      <div class="wf-ctx-sep"></div>
      <button type="button" class="wf-ctx-item" data-act="expand_branch">
        <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("maximize-2", { size: 12 })} Expand Branch</span>
      </button>
      <button type="button" class="wf-ctx-item" data-act="collapse_branch">
        <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("minimize-2", { size: 12 })} Collapse Branch</span>
      </button>
      ${isVirtual ? `<div class="wf-ctx-sep"></div><button type="button" class="wf-ctx-item" data-act="del_vfolder" style="color:var(--status-danger);"><span>🗑️ Remove Empty Folder</span></button>` : ""}
    `;
    document.body.appendChild(menu);
    hydrateSvgIcons(menu);
    dirCtxMenu = menu;

    menu.querySelectorAll(".wf-ctx-item").forEach(btn => {
      btn.addEventListener("click", async () => {
        const act = btn.dataset.act;
        closeDirMenu();
        if (act === "new_wf") {
          openNewWorkflowModal(folderPath);
        } else if (act === "new_sub") {
          const sub = await uiPrompt({
            title: "New Subfolder",
            message: `New subfolder under "${folderPath}":`,
            placeholder: "e.g. helpers",
            confirmLabel: "Create"
          });
          if (!sub || !sub.trim()) return;
          const slug = sub.trim().toLowerCase().replace(/[^a-z0-9_\.]/g, "_");
          const cleanSub = `${folderPath}.${slug}`;
          saveVirtualFolders([...getVirtualFolders(), cleanSub]);
          expandedFolders.add(folderPath);
          expandedFolders.add(cleanSub);
          persistExpandedFolders();
          render();
        } else if (act === "rename_branch") {
          const nextP = await uiPrompt({
            title: "Move Branch Prefix",
            message: `Move branch "${folderPath}.*" to new prefix:`,
            defaultValue: folderPath,
            confirmLabel: "Move Branch"
          });
          if (!nextP || !nextP.trim() || nextP.trim() === folderPath) return;
          const cleanNext = nextP.trim().toLowerCase();
          try {
            const resp = await client.call("workflow/studio/rename_branch", {
              old_prefix: folderPath,
              new_prefix: cleanNext
            });
            unwrapClientOrThrow(client, resp);
            const vf = getVirtualFolders().map(f =>
              f === folderPath
                ? cleanNext
                : f.startsWith(folderPath + ".")
                ? cleanNext + f.slice(folderPath.length)
                : f
            );
            saveVirtualFolders(vf);
            expandedFolders.add(cleanNext);
            persistExpandedFolders();
            await loadCatalog();
            showPortalToast(`Moved branch '${folderPath}' → '${cleanNext}'.`);
          } catch (err) {
            showPortalToast(err?.message || "Branch move failed.", true);
          }
        } else if (act === "expand_branch") {
          expandedFolders.add(folderPath);
          workflows.forEach(w => {
            if (w.class_path.startsWith(folderPath + ".")) {
              const parts = w.class_path.split(".");
              for (let i = 1; i < parts.length; i++) {
                expandedFolders.add(parts.slice(0, i).join("."));
              }
            }
          });
          persistExpandedFolders();
          render();
        } else if (act === "collapse_branch") {
          for (const p of Array.from(expandedFolders)) {
            if (p === folderPath || p.startsWith(folderPath + ".")) {
              expandedFolders.delete(p);
            }
          }
          persistExpandedFolders();
          render();
        } else if (act === "del_vfolder") {
          saveVirtualFolders(
            getVirtualFolders().filter(f => f !== folderPath)
          );
          render();
        }
      });
    });
  }

  function showItemContextMenu(x, y, wf) {
    closeDirMenu();
    const isAdmin = client.role === "admin";
    const isSealed = isPackNodeSealed(wf);
    const canModify =
      !wf.is_locked &&
      !isSealed &&
      (isAdmin || wf.owner_principal_id === client.principalId);
    const isDirty = hasLocalDraft(wf.class_path);

    const menu = document.createElement("div");
    menu.className = "wf-ctx-menu";
    menu.style.left = `${Math.min(x, window.innerWidth - 235)}px`;
    menu.style.top = `${Math.min(y, window.innerHeight - 260)}px`;

    menu.innerHTML = `
      <div style="font-size:0.68rem;color:var(--accent-text);padding:4px 8px;font-family:monospace;border-bottom:1px solid var(--border);">
        ${escapeHtml(wf.class_path)}
      </div>
      <button type="button" class="wf-ctx-item" data-act="open">
        <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("folder", { size: 12 })} Open in Designer</span>
      </button>
      <button type="button" class="wf-ctx-item" data-act="dup">
        <span>📋 Duplicate / Clone...</span>
      </button>
      <button type="button" class="wf-ctx-item" data-act="rename" ${canModify ? "" : "disabled"}>
        <span>✏️ Rename / Move Class Path...</span>
      </button>
      ${isAdmin ? `<button type="button" class="wf-ctx-item" data-act="lock"><span>${wf.is_locked ? "🔓 Unlock Workflow" : "🔒 Lock Workflow"}</span></button>` : ""}
      ${isDirty ? `<button type="button" class="wf-ctx-item" data-act="discard" style="color:var(--status-warn);"><span>✕ Discard Local Draft</span></button>` : ""}
      <div class="wf-ctx-sep"></div>
      <button type="button" class="wf-ctx-item" data-act="del" ${canModify ? "" : "disabled"} style="color:var(--status-danger);">
        <span>🗑️ Delete Workflow</span>
      </button>
    `;
    if (isSealed) {
      for (const act of ["dup", "rename", "lock", "del"]) {
        const b = menu.querySelector(`.wf-ctx-item[data-act="${act}"]`);
        if (b) {
          b.disabled = true;
          b.style.opacity = "0.45";
          b.style.cursor = "not-allowed";
          b.title = "Sealed commercial pack node is read-only protected.";
        }
      }
    }
    document.body.appendChild(menu);
    if (typeof hydrateSvgIcons === "function") hydrateSvgIcons(menu);
    dirCtxMenu = menu;

    menu.querySelectorAll(".wf-ctx-item").forEach(btn => {
      btn.addEventListener("click", async () => {
        if (btn.disabled) return;
        const act = btn.dataset.act;
        closeDirMenu();
        if (isSealed && ["dup", "rename", "lock", "del"].includes(act)) {
          showPortalToast("[1005] Sealed commercial pack workflow is read-only.", true);
          return;
        }
        if (act === "open") {
          selectWorkflow(wf, true);
        } else if (act === "dup") {
          const sug =
            (isAdmin && !String(wf.class_path || "").startsWith("identity.user."))
              ? `${wf.class_path}_copy`
              : `identity.user.${client.principalId}.${wf.class_path.split(".").pop()}_copy`;
          const nextCp = await uiPrompt({
            title: "Duplicate Workflow",
            message: `Duplicate "${wf.class_path}" to new class_path:`,
            defaultValue: sug,
            confirmLabel: "Clone"
          });
          if (!nextCp || !nextCp.trim()) return;
          const targetCp = nextCp.trim().toLowerCase();
          try {
            const resp = await client.call("workflow/studio/clone_template", {
              source_class_path: wf.class_path,
              new_class_path: targetCp,
              new_name: `${wf.name || wf.class_path} (Copy)`
            });
            unwrapClientOrThrow(client, resp);
            await loadCatalog();
            showPortalToast(`Cloned workflow to '${targetCp}'.`);
          } catch (err) {
            showPortalToast(err?.message || "Duplicate failed", true);
          }
        } else if (act === "rename") {
          const nextCp = await uiPrompt({
            title: "Move / Rename Workflow",
            message: `Move / Rename "${wf.class_path}" to new class_path:`,
            defaultValue: wf.class_path,
            confirmLabel: "Rename"
          });
          if (nextCp && nextCp.trim()) {
            await moveOrRenameWorkflow(wf, nextCp);
          }
        } else if (act === "lock") {
          try {
            const resp = await client.call("workflow/studio/set_lock", {
              class_path: wf.class_path,
              is_locked: String(!wf.is_locked)
            });
            unwrapClientOrThrow(client, resp);
            await loadCatalog();
            showPortalToast(`Workflow '${wf.class_path}' ${!wf.is_locked ? "locked" : "unlocked"}.`);
          } catch (err) {
            showPortalToast(err?.message || "Failed toggling lock state", true);
          }
        } else if (act === "discard") {
          const canonicalCp = wf._original_class_path || wf._server_class_path || wf.class_path;
          if (!(await uiConfirm({
            title: "Discard Local Draft",
            message: `Discard unsaved local draft changes to "${canonicalCp}"?`,
            confirmLabel: "Discard Draft",
            danger: true
          }))) return;
          localStorage.removeItem(getDraftStorageKey(canonicalCp));
          localStorage.removeItem(getDraftStorageKey(wf.class_path));
          if (wf._server_class_path) localStorage.removeItem(getDraftStorageKey(wf._server_class_path));
          const activeWf = bus.getState("activeWorkflow");
          if (activeWf && (activeWf.class_path === wf.class_path || activeWf._original_class_path === canonicalCp || activeWf.class_path === canonicalCp)) {
            const cleanBase = serverWorkflowsByPath.get(canonicalCp) || bus.sharedState?.workflowServerSnapshots?.[canonicalCp] || activeWf._cleanSnapshot || activeWf._original;
            if (cleanBase) {
              const clean = cloneWorkflowSnapshot(cleanBase, null, { authoritativeSnapshot: true });
              clean._cleanSnapshot = cloneWorkflowSnapshot(clean, null, { authoritativeSnapshot: true });
              clean._original = cloneWorkflowSnapshot(clean, null, { authoritativeSnapshot: true });
              clean._original_class_path = clean.class_path;
              clean._server_class_path = clean.class_path;
              clean._liveSteps = JSON.parse(JSON.stringify(clean.steps_json || []));
              clean._hasDraft = false;
              clean._isHistoricalPreview = false;
              clean._viewingVersion = null;
              bus.setState("activeWorkflow", clean);
              bus.emit("workflow:dirty_changed", clean);
            }
          }
          await loadCatalog();
        } else if (act === "del") {
          if (!(await uiConfirm({
            title: "Delete Workflow",
            message: `Delete "${wf.class_path}" permanently?`,
            confirmLabel: "Delete Workflow",
            danger: true
          }))) return;
          try {
            const resp = await client.call("workflow/studio/delete", {
              class_path: wf.class_path
            });
            unwrapClientOrThrow(client, resp);
            localStorage.removeItem(getDraftStorageKey(wf.class_path));
            if (bus.getState("activeWorkflow")?.class_path === wf.class_path) {
              bus.setState("activeWorkflow", null);
            }
            await loadCatalog();
            showPortalToast(`Deleted workflow '${wf.class_path}'.`);
          } catch (err) {
            showPortalToast(err?.message || "Delete failed", true);
          }
        }
      });
    });
  }

  function render() {
    closeDirMenu();
    if (!container) return;
    const prevScrollEl = container.querySelector(".wf-dir-scroll");
    if (prevScrollEl) savedScrollTop = prevScrollEl.scrollTop;

    const activeWf = bus.getState("activeWorkflow");
    const activeCp = activeWf ? activeWf.class_path : "";
    const draftCount = countAllDrafts();
    const invalidCount = workflows.filter(w => validateWorkflowSteps(w, workflows, SUBSTRATE_ACTIONS).length > 0).length;
    const erroredCount = workflows.filter(w => isWorkflowRecentlyErrored(w)).length;

    const tagSet = new Set(["component", "command", "system"]);
    for (const w of workflows) {
      for (const tg of getWfTags(w)) tagSet.add(tg);
    }
    const allTagNames = Array.from(tagSet);

    const activeFilterCount =
      selectedTags.size +
      (selectedTier !== "all" ? 1 : 0) +
      selectedSurfaces.size +
      selectedStatuses.size;

    const searchActive = Boolean(searchQuery.trim());
    const useGlobalSearch = searchActive || activeFilterCount > 0;

    const filtered = workflows.filter(w => {
      if (!useGlobalSearch && !matchesScopeTab(w, scopeTab)) return false;

      if (selectedTags.size > 0) {
        const wTags = getWfTags(w);
        const matchesAnyTag = Array.from(selectedTags).some(tg => wTags.includes(tg));
        if (!matchesAnyTag) return false;
      }
      if (selectedTier !== "all" && w.tier !== selectedTier) return false;
      if (selectedSurfaces.size > 0) {
        const wSurfs = Array.isArray(w.allowed_surfaces) ? w.allowed_surfaces : [];
        const matchesSurf = Array.from(selectedSurfaces).some(sf => wSurfs.includes(sf));
        if (!matchesSurf) return false;
      }
      if (selectedStatuses.has("macros") && !(w.owner_principal_id === client.principalId || String(w.class_path || "").startsWith(`identity.user.${client.principalId}.`))) {
        return false;
      }
      if (selectedStatuses.has("templates") && !w.is_template) return false;
      if (selectedStatuses.has("drafts") && !hasLocalDraft(w.class_path)) return false;
      if (selectedStatuses.has("invalid") && validateWorkflowSteps(w, workflows, SUBSTRATE_ACTIONS).length === 0) {
        return false;
      }
      if (selectedStatuses.has("errored") && !isWorkflowRecentlyErrored(w)) {
        return false;
      }
      if (!searchActive) return true;
      const q = searchQuery.toLowerCase();
      return (
        w.class_path.toLowerCase().includes(q) ||
        (w.name || "").toLowerCase().includes(q) ||
        (w.description || "").toLowerCase().includes(q) ||
        getWfTags(w).some(tg => tg.includes(q)) ||
        (Array.isArray(w.aliases) && w.aliases.some(al => String(al).toLowerCase().includes(q)))
      );
    });

    const buildingCount = workflows.filter(w => matchesScopeTab(w, "building")).length;
    const systemCount = workflows.filter(w => matchesScopeTab(w, "system")).length;

    const tree = buildClassTree(filtered);
    const treeHtml = renderTreeBranch(tree, activeCp, "", 0);
    const clearBtnHtml = searchQuery
      ? `<button type="button" id="wf-dir-search-clear" title="Clear" style="position:absolute;right:5px;background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:0.85rem;padding:0 3px;">×</button>`
      : "";

    const activePills = [];
    for (const tg of selectedTags) {
      activePills.push(`<button type="button" class="pnl-btn wf-active-pill" data-rm-tag="${escapeHtml(tg)}" style="font-size:0.68rem;padding:1px 6px;border-color:var(--status-info);color:var(--status-info);">tag:${escapeHtml(tg)} ×</button>`);
    }
    if (selectedTier !== "all") {
      activePills.push(`<button type="button" class="pnl-btn wf-active-pill" data-rm-tier="1" style="font-size:0.68rem;padding:1px 6px;border-color:var(--accent);color:var(--accent-text);">tier:${selectedTier === "primitive" ? "T1" : "T2"} ×</button>`);
    }
    for (const sf of selectedSurfaces) {
      activePills.push(`<button type="button" class="pnl-btn wf-active-pill" data-rm-surf="${escapeHtml(sf)}" style="font-size:0.68rem;padding:1px 6px;border-color:var(--status-success);color:var(--status-success);">surface:${escapeHtml(sf)} ×</button>`);
    }
    for (const st of selectedStatuses) {
      activePills.push(`<button type="button" class="pnl-btn wf-active-pill" data-rm-status="${escapeHtml(st)}" style="font-size:0.68rem;padding:1px 6px;border-color:var(--status-warn);color:var(--status-warn);">status:${escapeHtml(st)} ×</button>`);
    }
    if (activePills.length > 0) {
      activePills.push(`<button type="button" id="wf-clear-all-filters" class="pnl-btn" style="font-size:0.68rem;padding:1px 6px;color:var(--status-danger);border-color:var(--status-danger-border);">Clear</button>`);
    }
    if (selectedStatuses.has("drafts") && draftCount > 0) {
      activePills.push(`<button id="wf-discard-all-drafts" class="pnl-btn" type="button" style="color:var(--status-danger);border-color:var(--status-danger);margin-left:auto;font-size:0.68rem;padding:1px 6px;">${iconSpanHtml("trash", { size: 11 })} Discard All Drafts</button>`);
    }

    const popoverHtml = filterPopoverOpen ? `
      <div id="wf-filter-popover" style="position:fixed;top:120px;left:12px;width:292px;max-width:calc(100vw - 16px);max-height:calc(100vh - 24px);overflow-y:auto;z-index:9500;background:var(--bg-panel);border:1px solid var(--accent);border-radius:8px;padding:10px;box-shadow:var(--shadow-lg);display:flex;flex-direction:column;gap:9px;font-size:0.72rem;">
        <div style="display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border);padding-bottom:5px;">
          <span style="font-weight:700;color:var(--text);display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("filter", { size: 12 })} Directory Filters</span>
          <button type="button" id="wf-popover-clear" class="pnl-btn" style="font-size:0.66rem;padding:1px 6px;color:var(--status-danger);">Reset All</button>
        </div>
        <div>
          <div style="font-size:0.66rem;font-weight:700;color:var(--muted);margin-bottom:4px;">TAGS</div>
          <div style="display:flex;flex-wrap:wrap;gap:4px;">
            ${allTagNames.map(tg => `
              <button type="button" class="pnl-btn ${selectedTags.has(tg) ? "active" : ""}" data-filter-tag="${escapeHtml(tg)}" style="font-size:0.68rem;padding:2px 7px;">${escapeHtml(tg)}</button>
            `).join("")}
          </div>
        </div>
        <div>
          <div style="font-size:0.66rem;font-weight:700;color:var(--muted);margin-bottom:4px;">TIER</div>
          <div style="display:flex;gap:4px;">
            <button type="button" class="pnl-btn ${selectedTier === "all" ? "active" : ""}" data-filter-tier="all" style="font-size:0.68rem;padding:2px 7px;">All</button>
            <button type="button" class="pnl-btn ${selectedTier === "primitive" ? "active" : ""}" data-filter-tier="primitive" style="font-size:0.68rem;padding:2px 7px;">T1 Primitive</button>
            <button type="button" class="pnl-btn ${selectedTier === "composite" ? "active" : ""}" data-filter-tier="composite" style="font-size:0.68rem;padding:2px 7px;">T2 Composite</button>
          </div>
        </div>
        <div>
          <div style="font-size:0.66rem;font-weight:700;color:var(--muted);margin-bottom:4px;">ALLOWED SURFACES</div>
          <div style="display:flex;flex-wrap:wrap;gap:4px;">
            ${["boot", "cron", "bus", "uds", "http", "edge"].map(sf => `
              <button type="button" class="pnl-btn ${selectedSurfaces.has(sf) ? "active" : ""}" data-filter-surface="${sf}" style="font-size:0.68rem;padding:2px 7px;">${sf}</button>
            `).join("")}
          </div>
        </div>
        <div>
          <div style="font-size:0.66rem;font-weight:700;color:var(--muted);margin-bottom:4px;">STATUS &amp; SCOPE</div>
          <div style="display:flex;flex-wrap:wrap;gap:4px;">
            <button type="button" class="pnl-btn ${selectedStatuses.has("macros") ? "active" : ""}" data-filter-status="macros" style="font-size:0.68rem;padding:2px 7px;">${iconSpanHtml("user", { size: 11 })} My Workflows</button>
            <button type="button" class="pnl-btn ${selectedStatuses.has("templates") ? "active" : ""}" data-filter-status="templates" style="font-size:0.68rem;padding:2px 7px;">${iconSpanHtml("copy", { size: 11 })} Templates</button>
            <button type="button" class="pnl-btn ${selectedStatuses.has("drafts") ? "active" : ""}" data-filter-status="drafts" style="font-size:0.68rem;padding:2px 7px;${draftCount > 0 ? "color:var(--status-warn);border-color:var(--status-warn);" : ""}">● Drafts (${draftCount})</button>
            <button type="button" class="pnl-btn ${selectedStatuses.has("invalid") ? "active" : ""}" data-filter-status="invalid" style="font-size:0.68rem;padding:2px 7px;${invalidCount > 0 ? "color:var(--status-danger);border-color:var(--status-danger);" : ""}">${iconSpanHtml("alert-triangle", { size: 11 })} Invalid (${invalidCount})</button>
            <button type="button" class="pnl-btn ${selectedStatuses.has("errored") ? "active" : ""}" data-filter-status="errored" style="font-size:0.68rem;padding:2px 7px;${erroredCount > 0 ? "color:var(--status-danger);border-color:var(--status-danger);" : ""}">${iconSpanHtml("alert-circle", { size: 11 })} Errored (${erroredCount}) · ${escapeHtml(getActiveRunWindowLabel())}</button>
          </div>
        </div>
      </div>
    ` : "";

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;overflow:hidden;">
        <div class="flock-pane-hdr--rail" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px;padding:6px 8px;">
          <button type="button" class="pnl-btn wf-scope-tab ${scopeTab === "building" ? "active" : ""}" data-scope="building" style="font-size:0.69rem;padding:4px 5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="Reusable components, macros &amp; slash commands (${buildingCount})">${iconSpanHtml("box", { size: 12 })} Components</button>
          <button type="button" class="pnl-btn wf-scope-tab ${scopeTab === "system" ? "active" : ""}" data-scope="system" style="font-size:0.69rem;padding:4px 5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="UI backends &amp; system maintenance workflows (${systemCount})">${iconSpanHtml("settings", { size: 12 })} System</button>
          <button type="button" class="pnl-btn wf-scope-tab ${scopeTab === "all" ? "active" : ""}" data-scope="all" style="font-size:0.69rem;padding:4px 5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="All workflows (${workflows.length})">${iconSpanHtml("layers", { size: 12 })} All (${workflows.length})</button>
        </div>
        <div style="flex:1;min-height:0;display:flex;flex-direction:column;padding:8px;gap:6px;overflow:hidden;">
          <div style="position:relative;display:flex;align-items:center;width:100%;">
            <input id="wf-dir-search" class="si-inp" style="font-family:inherit;width:100%;padding-right:22px;" type="text" value="${escapeHtml(searchQuery)}" placeholder="Search class, tag, alias, desc..." />
            ${clearBtnHtml}
          </div>
          <div style="position:relative;display:flex;gap:4px;align-items:center;flex-wrap:wrap;">
            <button id="wf-filter-popover-btn" class="pnl-btn ${activeFilterCount > 0 || filterPopoverOpen ? "active" : ""}" type="button" title="Filter by tag, tier, surface, or status" style="white-space:nowrap;">${iconSpanHtml("filter", { size: 12 })} Filter${activeFilterCount > 0 ? ` (${activeFilterCount})` : ""} ▾</button>
            <button id="wf-dir-expand-all" class="pnl-btn" type="button" title="Expand All" style="display:inline-flex;align-items:center;justify-content:center;padding:3px 6px;">${iconSpanHtml("maximize-2", { size: 13 })}</button>
            <button id="wf-dir-collapse-all" class="pnl-btn" type="button" title="Collapse All" style="display:inline-flex;align-items:center;justify-content:center;padding:3px 6px;">${iconSpanHtml("minimize-2", { size: 13 })}</button>
            <button id="wf-dir-new-btn" class="btn btn-sm" type="button" style="margin-left:auto;">+ New</button>
            ${popoverHtml}
          </div>
          ${activePills.length > 0 ? `<div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;">${activePills.join("")}</div>` : ""}
          <div class="wf-dir-scroll" style="flex:1;overflow-y:auto;overflow-x:hidden;padding-right:2px;">
            ${treeHtml || `<div style="color:var(--muted);font-size:0.75rem;padding:10px;">No workflows match filter.</div>`}
          </div>
        </div>
      </div>
    `;

    hydrateSvgIcons(container);

    const renderedPopEl = container.querySelector("#wf-filter-popover");
    const renderedPopBtn = container.querySelector("#wf-filter-popover-btn");
    if (renderedPopEl && renderedPopBtn && typeof renderedPopBtn.getBoundingClientRect === "function" && typeof window !== "undefined") {
      const rect = renderedPopBtn.getBoundingClientRect();
      const vw = window.innerWidth || 1280;
      const vh = window.innerHeight || 800;
      const popW = Math.min(296, vw - 16);
      const popH = Math.min(renderedPopEl.offsetHeight || 350, vh - 24);
      const left = Math.max(8, Math.min(rect.left || 8, vw - popW - 8));
      let top = (rect.bottom || 120) + 4;
      if (top + popH > vh - 8 && (rect.top || 0) > popH + 12) {
        top = Math.max(8, rect.top - popH - 4);
      }
      top = Math.max(8, Math.min(top, vh - popH - 8));
      renderedPopEl.style.left = `${Math.round(left)}px`;
      renderedPopEl.style.top = `${Math.round(top)}px`;
      renderedPopEl.style.width = `${Math.round(popW)}px`;
    }

    const newScrollEl = container.querySelector(".wf-dir-scroll");
    if (newScrollEl) newScrollEl.scrollTop = savedScrollTop;

    const wfByCp = new Map(workflows.map(w => [w.class_path, w]));
    const tamperedDirMap = bus.getState?.("tamperedPackNodes", {}) || {};
    container.querySelectorAll(".wf-pack-icon-slot[data-pack-slot]").forEach(slot => {
      const slotCp = slot.dataset.packSlot;
      const item = wfByCp.get(slotCp);
      const isTampered = Boolean(tamperedDirMap[slotCp]);
      if (!isTampered && !isPackNodeSealed(item)) return;
      const iconEl = document.createElement("span");
      iconEl.className = "flock-ico";
      iconEl.style.marginLeft = "3px";
      iconEl.style.color = isTampered ? "var(--status-danger)" : "var(--accent-text)";
      const svgEl = createSvgIcon(isTampered ? "alert-triangle" : "shield", { size: 11 });
      if (svgEl) iconEl.appendChild(svgEl);
      else iconEl.textContent = isTampered ? "!" : "S";
      iconEl.title = isTampered
        ? `[1005] Sealed pack integrity check failed (${tamperedDirMap[slotCp]?.reason || "tampered"})`
        : `Sealed pack (${item?.pack_seal?.pack_id || "verified"})`;
      slot.appendChild(iconEl);
    });

    container.querySelectorAll(".wf-dir-folder").forEach(det => {
      det.addEventListener("toggle", () => {
        const p = det.dataset.path;
        if (det.open) expandedFolders.add(p);
        else expandedFolders.delete(p);
        persistExpandedFolders();
      });
    });

    container.querySelectorAll(".wf-folder-sum").forEach(sumEl => {
      const folderPath = sumEl.dataset.folderPath;
      sumEl.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        e.stopPropagation();
        showFolderContextMenu(e.clientX, e.clientY, folderPath);
      });
      sumEl.addEventListener("dragover", (e) => {
        e.preventDefault();
        sumEl.style.background = "var(--status-info-bg)";
      });
      sumEl.addEventListener("dragleave", () => {
        sumEl.style.background = "";
      });
      sumEl.addEventListener("drop", async (e) => {
        e.preventDefault();
        e.stopPropagation();
        sumEl.style.background = "";
        const raw = e.dataTransfer.getData("application/flock-workflow");
        if (!raw) return;
        try {
          const d = JSON.parse(raw);
          const wf = workflows.find(w => w.class_path === d.class_path);
          if (!wf) return;
          const leafSlug = wf.class_path.split(".").pop();
          const targetCp = `${folderPath}.${leafSlug}`;
          if (
            targetCp !== wf.class_path &&
            (await uiConfirm({
              title: "Move Workflow",
              message: `Move "${wf.class_path}" to "${targetCp}"?`,
              confirmLabel: "Move"
            }))
          ) {
            await moveOrRenameWorkflow(wf, targetCp);
          }
        } catch (_) {}
      });
    });

    container.querySelector("#wf-dir-expand-all")?.addEventListener("click", () => {
      for (const p of collectAllFolderPaths(tree)) expandedFolders.add(p);
      persistExpandedFolders();
      render();
    });

    container.querySelector("#wf-dir-collapse-all")?.addEventListener("click", () => {
      expandedFolders.clear();
      persistExpandedFolders();
      render();
    });

    container.querySelector("#wf-dir-search-clear")?.addEventListener("click", () => {
      searchQuery = "";
      render();
    });

    container.querySelector("#wf-discard-all-drafts")?.addEventListener("click", async () => {
      if (!(await uiConfirm({
        title: "Discard All Drafts",
        message: `Discard all ${draftCount} local workflow drafts?`,
        confirmLabel: "Discard All",
        danger: true
      }))) return;
      workflows.forEach(w => localStorage.removeItem(getDraftStorageKey(w.class_path)));
      const activeWf = bus.getState("activeWorkflow");
      if (activeWf) {
        const origCp = activeWf._original_class_path || activeWf._server_class_path || activeWf.class_path;
        localStorage.removeItem(getDraftStorageKey(origCp));
        localStorage.removeItem(getDraftStorageKey(activeWf.class_path));
        const cleanBase = serverWorkflowsByPath.get(origCp) || bus.sharedState?.workflowServerSnapshots?.[origCp] || activeWf._cleanSnapshot || activeWf._original;
        if (cleanBase) {
          const clean = cloneWorkflowSnapshot(cleanBase, null, { authoritativeSnapshot: true });
          clean._cleanSnapshot = cloneWorkflowSnapshot(clean, null, { authoritativeSnapshot: true });
          clean._original = cloneWorkflowSnapshot(clean, null, { authoritativeSnapshot: true });
          clean._original_class_path = clean.class_path;
          clean._server_class_path = clean.class_path;
          clean._liveSteps = JSON.parse(JSON.stringify(clean.steps_json || []));
          clean._hasDraft = false;
          clean._isHistoricalPreview = false;
          clean._viewingVersion = null;
          bus.setState("activeWorkflow", clean);
          bus.emit("workflow:dirty_changed", clean);
        }
      }
      loadCatalog();
    });

    container.querySelectorAll(".wf-scope-tab").forEach(btn => {
      btn.addEventListener("click", () => {
        setScopeTab(btn.dataset.scope, true);
      });
    });

    const popBtn = container.querySelector("#wf-filter-popover-btn");
    popBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      filterPopoverOpen = !filterPopoverOpen;
      render();
    });

    const popEl = container.querySelector("#wf-filter-popover");
    popEl?.addEventListener("click", (e) => {
      e.stopPropagation();
    });

    container.querySelector("#wf-popover-clear")?.addEventListener("click", (e) => {
      e.stopPropagation();
      resetPopoverFilters();
      render();
    });

    container.querySelectorAll("[data-filter-tag]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const tg = btn.dataset.filterTag;
        if (selectedTags.has(tg)) selectedTags.delete(tg);
        else selectedTags.add(tg);
        savedScrollTop = 0;
        render();
      });
    });

    container.querySelectorAll("[data-filter-tier]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const tr = btn.dataset.filterTier || "all";
        selectedTier = (selectedTier === tr && tr !== "all") ? "all" : tr;
        savedScrollTop = 0;
        render();
      });
    });

    container.querySelectorAll("[data-filter-surface]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const sf = btn.dataset.filterSurface;
        if (selectedSurfaces.has(sf)) selectedSurfaces.delete(sf);
        else selectedSurfaces.add(sf);
        savedScrollTop = 0;
        render();
      });
    });

    container.querySelectorAll("[data-filter-status]").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const st = btn.dataset.filterStatus;
        if (selectedStatuses.has(st)) selectedStatuses.delete(st);
        else selectedStatuses.add(st);
        savedScrollTop = 0;
        render();
      });
    });

    container.querySelectorAll(".wf-active-pill").forEach(btn => {
      btn.addEventListener("click", () => {
        if (btn.dataset.rmTag) selectedTags.delete(btn.dataset.rmTag);
        if (btn.dataset.rmTier) selectedTier = "all";
        if (btn.dataset.rmSurf) selectedSurfaces.delete(btn.dataset.rmSurf);
        if (btn.dataset.rmStatus) selectedStatuses.delete(btn.dataset.rmStatus);
        savedScrollTop = 0;
        render();
      });
    });

    container.querySelector("#wf-clear-all-filters")?.addEventListener("click", () => {
      resetPopoverFilters();
      savedScrollTop = 0;
      render();
    });

    const sInput = container.querySelector("#wf-dir-search");
    sInput.addEventListener("input", () => {
      searchQuery = sInput.value;
      render();
      const next = container.querySelector("#wf-dir-search");
      if (next) {
        next.focus();
        next.setSelectionRange(next.value.length, next.value.length);
      }
    });

    container.querySelector("#wf-dir-new-btn").addEventListener("click", () => {
      openNewWorkflowModal("");
    });

    container.querySelectorAll(".wf-dir-item").forEach(item => {
      item.addEventListener("click", () => {
        const found = workflows.find(
          w => w.class_path === item.dataset.classpath
        );
        if (found) selectWorkflow(found, true);
      });
      item.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        e.stopPropagation();
        const found = workflows.find(
          w => w.class_path === item.dataset.classpath
        );
        if (found) showItemContextMenu(e.clientX, e.clientY, found);
      });
      item.addEventListener("dragstart", (e) => {
        e.dataTransfer.setData(
          "application/flock-workflow",
          JSON.stringify({
            class_path: item.dataset.classpath,
            name: item.dataset.wfname
          })
        );
      });
    });
  }

  let dirWindowClickHandler = null;
  const dirBusUnsubs = [];

  return {
    mount(el) {
      container = el;
      dirWindowClickHandler = () => {
        closeDirMenu();
        if (filterPopoverOpen) {
          filterPopoverOpen = false;
          render();
        }
      };
      window.addEventListener("click", dirWindowClickHandler);
      dirBusUnsubs.push(bus.on("workflow:catalog:refresh", loadCatalog));
      dirBusUnsubs.push(bus.on("runs:refresh", loadRecentErrors));
      dirBusUnsubs.push(bus.on("state:runMonWindowMins", loadRecentErrors));
      dirBusUnsubs.push(bus.on("state:runMonSnapshot", (snap) => {
        const windowMins = getActiveRunWindowMins();
        if (canReuseRunMonSnapshot(snap, windowMins)) {
          errorLoadSeq++;
          recentFailedCounts = computeFailedCountsFromRuns(snap.runs);
          render();
        }
      }));
      dirBusUnsubs.push(bus.on("state:wfDirScope", (nextScope) => {
        const norm = normalizeScope(nextScope);
        if (scopeTab !== norm) {
          scopeTab = norm;
          render();
        }
      }));
      dirBusUnsubs.push(bus.on("workflow:filter", (mode) => {
        resetPopoverFilters();
        if (mode === "all") {
          setScopeTab("all", false);
        } else if (mode === "t1" || mode === "primitive") {
          setScopeTab("all", false);
          selectedTier = "primitive";
        } else if (mode === "t2" || mode === "composite") {
          setScopeTab("all", false);
          selectedTier = "composite";
        } else if (mode === "mine") {
          setScopeTab("all", false);
          selectedStatuses.add("macros");
        } else if (mode === "templates" || mode === "drafts" || mode === "invalid" || mode === "errored") {
          setScopeTab("all", false);
          selectedStatuses.add(mode);
        } else {
          setScopeTab("all", false);
        }
        savedScrollTop = 0;
        render();
      }));
      dirBusUnsubs.push(bus.on("workflow:dirty_changed", (wf) => {
        updateSelectionHighlight(wf?.class_path);
      }));
      dirBusUnsubs.push(bus.on("pack:tampered", () => {
        if (container) render();
      }));
      dirBusUnsubs.push(bus.on("workflow:select_by_id", (payload) => {
        const targetId = String((typeof payload === "object" && payload !== null) ? (payload.workflowIdOrPath || payload.id || "") : (payload || "")).trim();
        if (!targetId) return;
        const preserveTrace = (typeof payload === "object" && payload !== null) ? Boolean(payload.preserveTrace) : false;

        const match = findWorkflowByTarget(workflows, targetId);
        if (match) {
          bus.setState("pendingWorkflowSelect", null);
          expandWorkflowFolders(match.class_path);
          if (!matchesScopeTab(match, scopeTab) || hasActivePopoverFilter()) {
            resetPopoverFilters();
            setScopeTab("all", false);
          }
          searchQuery = "";
          selectWorkflow(match, true, false, { preserveTrace });
          render();
          updateSelectionHighlight(match.class_path);
        } else {
          bus.setState("pendingWorkflowSelect", { workflowIdOrPath: targetId, preserveTrace });
          bus.setState("activeWorkflowClassPath", targetId);
        }
      }));
      loadCatalog();
    },
    unmount() {
      closeDirMenu();
      if (dirWindowClickHandler) {
        window.removeEventListener("click", dirWindowClickHandler);
        dirWindowClickHandler = null;
      }
      while (dirBusUnsubs.length) {
        try { dirBusUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}

export function createWorkflowDagCanvasModule({ client, bus }) {
  let container = null;
  let lastRenderedClassPath = null;
  let savedScrollLeft = 0;
  let savedScrollTop = 0;
  let stepClipboard = null;
  let activeCtxMenu = null;
  let activeMoreMenuEl = null;
  let activeMoreMenuCleanup = null;
  let selectedEdge = null;
  const undoStacks = new Map();
  const redoStacks = new Map();
  const revisionsCache = new Map();
  let loadingRevisionsFor = null;
  let loadingTraceTarget = "";
  let canvasBusUnsubs = [];
  let canvasWindowKeyHandler = null;

  async function ensureTraceWorkflowLoaded(trace) {
    const wfTag = String(trace?.workflow_tag || "").trim();
    const targetId = String(
      trace?.class_path ||
        trace?.workflow_id ||
        (wfTag.includes(".") ? wfTag : "") ||
        trace?.tag ||
        ""
    ).trim();
    if (!targetId || loadingTraceTarget === targetId) return;
    loadingTraceTarget = targetId;
    try {
      const catalog = bus.getState("workflowCatalog");
      let match = Array.isArray(catalog)
        ? (findWorkflowByTarget(catalog, targetId) || catalog.find(w => matchesRunToWorkflow(trace, w)))
        : null;
      if (!match && client && typeof client.call === "function") {
        const resp = await client.call("workflow/studio/list", {});
        const data = client.unwrapResult(resp) || {};
        const list = Array.isArray(data.workflows) ? data.workflows : [];
        match = findWorkflowByTarget(list, targetId) || list.find(w => matchesRunToWorkflow(trace, w)) || null;
      }
      if (match && container) {
        const curTrace = bus.getState("activeRunTrace");
        if (curTrace && matchesRunToWorkflow(curTrace, match)) {
          const curWf = bus.getState("activeWorkflow");
          if (!curWf || !matchesRunToWorkflow(curTrace, curWf)) {
            const cleanSnap = cloneWorkflowSnapshot(match, null, { authoritativeSnapshot: true });
            const liveBaseline = JSON.parse(JSON.stringify(cleanSnap.steps_json || []));
            const wfCopy = loadWorkflowWithDraft(match);
            wfCopy._original_class_path = cleanSnap.class_path;
            wfCopy._server_class_path = cleanSnap.class_path;
            wfCopy._cleanSnapshot = cleanSnap;
            wfCopy._original = cloneWorkflowSnapshot(cleanSnap, null, { authoritativeSnapshot: true });
            wfCopy._liveSteps = liveBaseline;
            bus.setState("pendingWorkflowSelect", { workflowIdOrPath: match.class_path, preserveTrace: true });
            bus.setState("activeWorkflowClassPath", match.class_path);
            bus.setState("activeWorkflow", wfCopy);
            bus.emit("workflow:select_by_id", { workflowIdOrPath: match.class_path, preserveTrace: true });
          }
        }
      }
    } catch (_) {
    } finally {
      loadingTraceTarget = "";
    }
  }

  async function ensureRevisionsLoaded(wf) {
    if (!wf || !wf.class_path) return;
    const key = wf.workflow_id || wf._server_class_path || wf.class_path;
    if (revisionsCache.has(key) || loadingRevisionsFor === key) return;
    loadingRevisionsFor = key;
    try {
      const resp = await client.call("workflow/studio/list_revisions", { target_id: key });
      const data = client.unwrapResult(resp) || {};
      if (Array.isArray(data.revisions)) {
        revisionsCache.set(key, data.revisions);
        if (data.revisions.length > 0 && !wf.version_num) {
          wf.version_num = data.revisions[0].version_num;
        }
        render();
      }
    } catch (_) {
    } finally {
      if (loadingRevisionsFor === key) loadingRevisionsFor = null;
    }
  }

  function closeContextMenu() {
    if (activeCtxMenu) {
      activeCtxMenu.remove();
      activeCtxMenu = null;
    }
  }

  function closeMoreMenu() {
    if (typeof activeMoreMenuCleanup === "function") {
      try { activeMoreMenuCleanup(); } catch (_) {}
      activeMoreMenuCleanup = null;
    }
    if (activeMoreMenuEl) {
      try { activeMoreMenuEl.remove(); } catch (_) {}
      activeMoreMenuEl = null;
    }
    const trigger = container?.querySelector?.("#wf-more-menu-btn");
    if (trigger) trigger.setAttribute("aria-expanded", "false");
  }

  function getUndoStack(cp) {
    if (!undoStacks.has(cp)) undoStacks.set(cp, []);
    return undoStacks.get(cp);
  }

  function getRedoStack(cp) {
    if (!redoStacks.has(cp)) redoStacks.set(cp, []);
    return redoStacks.get(cp);
  }

  function pushUndoSnapshot(wf) {
    if (!wf || !wf.class_path) return;
    const u = getUndoStack(wf.class_path);
    u.push(JSON.stringify(wf.steps_json || []));
    if (u.length > 30) u.shift();
    getRedoStack(wf.class_path).length = 0;
  }

  function performUndo(wf) {
    if (!wf || wf.is_locked) return;
    const u = getUndoStack(wf.class_path);
    if (!u.length) return;
    getRedoStack(wf.class_path).push(JSON.stringify(wf.steps_json || []));
    wf.steps_json = JSON.parse(u.pop());
    markWorkflowDirty(wf, bus);
    bus.setState("activeWorkflow", { ...wf });
  }

  function performRedo(wf) {
    if (!wf || wf.is_locked) return;
    const r = getRedoStack(wf.class_path);
    if (!r.length) return;
    getUndoStack(wf.class_path).push(JSON.stringify(wf.steps_json || []));
    wf.steps_json = JSON.parse(r.pop());
    markWorkflowDirty(wf, bus);
    bus.setState("activeWorkflow", { ...wf });
  }

  function connectNodes(wf, sourceId, portKey, targetId) {
    if (
      !wf ||
      wf.is_locked ||
      !sourceId ||
      !targetId ||
      sourceId === targetId ||
      targetId === "__ingress__"
    ) {
      return;
    }
    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    const srcStep = steps.find(s => s.id === sourceId);
    const dstStep = steps.find(s => s.id === targetId);
    if (!dstStep) return;

    pushUndoSnapshot(wf);
    if (sourceId === "__ingress__") {
      dstStep.depends_on = [];
    } else if (
      srcStep &&
      srcStep.type === "condition" &&
      (portKey === "true" || portKey === "false")
    ) {
      if (portKey === "true") srcStep.on_true = targetId;
      else srcStep.on_false = targetId;
    } else if (
      srcStep &&
      srcStep.type === "switch" &&
      portKey.startsWith("case_")
    ) {
      const idx = Number(portKey.replace("case_", ""));
      if (Array.isArray(srcStep.cases) && srcStep.cases[idx]) {
        srcStep.cases[idx].target = targetId;
      }
    } else if (
      srcStep &&
      srcStep.type === "switch" &&
      portKey === "default"
    ) {
      srcStep.default = targetId;
    } else {
      const deps = Array.isArray(dstStep.depends_on)
        ? dstStep.depends_on
        : [];
      if (!deps.includes(sourceId)) {
        dstStep.depends_on = [...deps, sourceId];
      }
    }

    markWorkflowDirty(wf, bus);
    bus.setState("activeWorkflow", { ...wf });
  }

  function disconnectEdge(wf, edge) {
    if (!wf || wf.is_locked || !edge) return;
    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    const srcStep = steps.find(s => s.id === edge.from);
    const dstStep = steps.find(s => s.id === edge.to);
    pushUndoSnapshot(wf);

    if (dstStep && Array.isArray(dstStep.depends_on)) {
      dstStep.depends_on = dstStep.depends_on.filter(
        d => d !== edge.from
      );
    }
    if (srcStep) {
      if (edge.portKey === "true" || srcStep.on_true === edge.to) {
        srcStep.on_true = "";
      }
      if (edge.portKey === "false" || srcStep.on_false === edge.to) {
        srcStep.on_false = "";
      }
      if (edge.portKey === "default" || srcStep.default === edge.to) {
        srcStep.default = "";
      }
      if (Array.isArray(srcStep.cases)) {
        srcStep.cases.forEach(c => {
          if (c.target === edge.to) c.target = "";
        });
      }
    }
    selectedEdge = null;
    markWorkflowDirty(wf, bus);
    bus.setState("activeWorkflow", { ...wf });
  }

  function chainStepAfter(wf, draggedId, targetId) {
    if (
      !wf ||
      wf.is_locked ||
      !draggedId ||
      !targetId ||
      draggedId === targetId
    ) {
      return;
    }
    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    const dragged = steps.find(s => s.id === draggedId);
    if (!dragged) return;
    pushUndoSnapshot(wf);

    const oldPreds = Array.isArray(dragged.depends_on)
      ? dragged.depends_on
      : [];
    for (const s of steps) {
      if (s.id === draggedId) continue;
      if (Array.isArray(s.depends_on) && s.depends_on.includes(draggedId)) {
        const rest = s.depends_on.filter(d => d !== draggedId);
        s.depends_on = Array.from(new Set([...rest, ...oldPreds]));
      }
    }
    dragged.depends_on = targetId === "__ingress__" ? [] : [targetId];
    markWorkflowDirty(wf, bus);
    bus.setState("activeStepId", draggedId);
    bus.setState("activeWorkflow", { ...wf });
  }

  function spliceStepOntoEdge(wf, draggedId, edge) {
    if (
      !wf ||
      wf.is_locked ||
      !draggedId ||
      !edge ||
      draggedId === edge.from ||
      draggedId === edge.to
    ) {
      return;
    }
    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    const dragged = steps.find(s => s.id === draggedId);
    const srcStep = steps.find(s => s.id === edge.from);
    const dstStep = steps.find(s => s.id === edge.to);
    if (!dragged || !dstStep) return;

    pushUndoSnapshot(wf);
    dragged.depends_on = edge.from === "__ingress__" ? [] : [edge.from];
    if (Array.isArray(dstStep.depends_on)) {
      const rest = dstStep.depends_on.filter(d => d !== edge.from);
      dstStep.depends_on = Array.from(new Set([...rest, draggedId]));
    } else {
      dstStep.depends_on = [draggedId];
    }
    if (srcStep) {
      if (edge.portKey === "true") srcStep.on_true = draggedId;
      else if (edge.portKey === "false") srcStep.on_false = draggedId;
      else if (edge.portKey === "default") srcStep.default = draggedId;
      else if (edge.portKey?.startsWith("case_")) {
        const idx = Number(edge.portKey.replace("case_", ""));
        if (srcStep.cases?.[idx]) srcStep.cases[idx].target = draggedId;
      }
    }
    markWorkflowDirty(wf, bus);
    bus.setState("activeStepId", draggedId);
    bus.setState("activeWorkflow", { ...wf });
  }

  function insertStepAfter(wf, anchorStepId, templateStep = null) {
    if (!wf || wf.is_locked) return;
    pushUndoSnapshot(wf);
    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    let idx = steps.length + 1;
    let newId = templateStep ? `${templateStep.id}_copy` : `step_${idx}`;
    while (steps.some(s => s.id === newId)) {
      idx++;
      newId = templateStep ? `${templateStep.id}_${idx}` : `step_${idx}`;
    }
    const base = templateStep
      ? JSON.parse(JSON.stringify(templateStep))
      : {
          id: newId,
          type: "transform",
          depends_on: [],
          mapping: {},
          output_key: `${newId}_out`
        };
    base.id = newId;
    base.depends_on =
      anchorStepId && anchorStepId !== "__ingress__"
        ? [anchorStepId]
        : [];
    wf.steps_json = [...steps, base];
    markWorkflowDirty(wf, bus);
    bus.setState("activeStepId", newId);
    bus.setState("activeWorkflow", { ...wf });
  }

  function deleteStepById(wf, stepId) {
    if (!wf || wf.is_locked || !stepId || stepId === "__ingress__") return;
    const step = (wf.steps_json || []).find(s => s.id === stepId);
    if (!step) return;
    pushUndoSnapshot(wf);
    const preds = Array.isArray(step.depends_on) ? step.depends_on : [];
    wf.steps_json = (wf.steps_json || []).filter(s => s.id !== stepId);
    for (const s of wf.steps_json) {
      if (Array.isArray(s.depends_on) && s.depends_on.includes(stepId)) {
        const rest = s.depends_on.filter(d => d !== stepId);
        s.depends_on = Array.from(new Set([...rest, ...preds]));
      }
      if (s.on_true === stepId) s.on_true = "";
      if (s.on_false === stepId) s.on_false = "";
      if (s.default === stepId) s.default = "";
      if (Array.isArray(s.cases)) {
        s.cases.forEach(c => {
          if (c.target === stepId) c.target = "";
        });
      }
    }
    markWorkflowDirty(wf, bus);
    bus.setState("activeStepId", "__ingress__");
    bus.setState("activeWorkflow", { ...wf });
  }

  function exportWorkflowJson(wf) {
    if (!wf) return;
    const payload = {
      workflow_id: wf.workflow_id,
      class_path: wf.class_path,
      domain: wf.domain,
      category: wf.category,
      tag: wf.tag,
      tier: wf.tier,
      name: wf.name,
      description: wf.description || "",
      allowed_surfaces: wf.allowed_surfaces || ["edge", "http", "uds"],
      event_channel: wf.event_channel || "",
      cron_expression: wf.cron_expression || "",
      input_schema: wf.input_schema || {},
      output_schema: wf.output_schema || {},
      ai_invokable: wf.ai_invokable !== false,
      is_template: Boolean(wf.is_template),
      aliases: Array.isArray(wf.aliases) ? wf.aliases : [],
      tags: Array.isArray(wf.tags) ? wf.tags : [],
      steps_json: wf.steps_json || []
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: "application/json"
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `workflow_${wf.class_path}.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function importWorkflowJsonObject(wf, imported) {
    if (!wf || !imported) return;
    pushUndoSnapshot(wf);
    const steps =
      imported.steps_json ||
      imported.steps ||
      (Array.isArray(imported) ? imported : null);
    if (!Array.isArray(steps)) {
      uiToast("Invalid workflow JSON: missing steps_json array.", "error");
      return;
    }
    if (imported.name) wf.name = imported.name;
    if (imported.description !== undefined) {
      wf.description = imported.description;
    }
    if (Array.isArray(imported.allowed_surfaces)) {
      wf.allowed_surfaces = imported.allowed_surfaces;
    }
    if (imported.event_channel !== undefined) {
      wf.event_channel = imported.event_channel;
    }
    if (imported.cron_expression !== undefined) {
      wf.cron_expression = imported.cron_expression;
    }
    if (
      imported.input_schema &&
      typeof imported.input_schema === "object"
    ) {
      wf.input_schema = imported.input_schema;
    }
    if (
      imported.output_schema &&
      typeof imported.output_schema === "object"
    ) {
      wf.output_schema = imported.output_schema;
    }
    if (Array.isArray(imported.aliases)) {
      wf.aliases = imported.aliases;
    }
    if (Array.isArray(imported.tags)) {
      wf.tags = imported.tags;
    }
    wf.steps_json = steps;
    markWorkflowDirty(wf, bus);
    bus.setState("activeStepId", "__ingress__");
    bus.setState("activeWorkflow", { ...wf });
  }

  function buildGraphTopology(steps) {
    const byId = new Map(steps.map(s => [s.id, s]));
    const adj = new Map();
    const inDeps = new Map();
    const rawEdges = [];

    for (const s of steps) {
      adj.set(s.id, new Set());
      inDeps.set(s.id, new Set());
    }

    const addEdge = (fromId, toId, kind, label = "", portKey = "out") => {
      if (!byId.has(fromId) || !byId.has(toId) || fromId === toId) return;
      rawEdges.push({ from: fromId, to: toId, kind, label, portKey });
    };

    for (const s of steps) {
      if (Array.isArray(s.depends_on)) {
        for (const dep of s.depends_on) addEdge(dep, s.id, "dep", "", "out");
      }
      if (s.type === "condition") {
        if (s.on_true) addEdge(s.id, s.on_true, "true", "✓ True", "true");
        if (s.on_false) {
          addEdge(s.id, s.on_false, "false", "✕ False", "false");
        }
      } else if (s.type === "switch") {
        const cases = Array.isArray(s.cases) ? s.cases : [];
        cases.forEach((c, idx) => {
          if (c && c.target) {
            const lbl =
              c.id || c.expression || c.match || `Case ${idx + 1}`;
            addEdge(s.id, c.target, "case", lbl, `case_${idx}`);
          }
        });
        if (s.default) {
          addEdge(s.id, s.default, "default", "Default", "default");
        }
      }
    }

    const edgeMap = new Map();
    for (const e of rawEdges) {
      const key = `${e.from}->${e.to}`;
      if (!edgeMap.has(key) || e.kind !== "dep") edgeMap.set(key, e);
    }
    const edges = Array.from(edgeMap.values());

    const state = new Map();
    const backEdgeKeys = new Set();
    for (const e of edges) adj.get(e.from)?.add(e.to);

    function dfs(u) {
      state.set(u, 1);
      for (const v of (adj.get(u) || [])) {
        const st = state.get(v) || 0;
        if (st === 1) backEdgeKeys.add(`${u}->${v}`);
        else if (st === 0) dfs(v);
      }
      state.set(u, 2);
    }
    for (const s of steps) {
      if (!state.get(s.id)) dfs(s.id);
    }

    for (const e of edges) {
      if (!backEdgeKeys.has(`${e.from}->${e.to}`)) {
        inDeps.get(e.to)?.add(e.from);
      }
    }

    const rankMemo = new Map();
    const visitingRank = new Set();
    function getRank(id) {
      if (rankMemo.has(id)) return rankMemo.get(id);
      if (visitingRank.has(id)) return 1;
      visitingRank.add(id);
      let maxParent = 0;
      for (const p of (inDeps.get(id) || [])) {
        maxParent = Math.max(maxParent, getRank(p));
      }
      visitingRank.delete(id);
      const r = maxParent + 1;
      rankMemo.set(id, r);
      return r;
    }

    const columns = [];
    for (const s of steps) {
      const r = getRank(s.id);
      if (!columns[r]) columns[r] = [];
      columns[r].push(s);
    }

    for (const e of edges) {
      const rFrom = rankMemo.get(e.from) || 1;
      const rTo = rankMemo.get(e.to) || 1;
      e.isLoopBack =
        backEdgeKeys.has(`${e.from}->${e.to}`) || rTo <= rFrom;
    }

    const rootSteps = steps.filter(
      s => (inDeps.get(s.id)?.size || 0) === 0
    );
    return { columns: columns.filter(Boolean), edges, rootSteps, rankMemo };
  }

  function getStepSummaryLine(step) {
    if (step.type === "service_dispatch") {
      return `⚡ ${step.substrate || ""}.${step.action || ""}`;
    }
    if (step.type === "workflow_call") {
      const tid = resolveWorkflowCallTarget(step).target;
      return `🔄 @${tid}`;
    }
    if (step.type === "ephemeral_state") {
      return `💾 ${(step.op || "get").toUpperCase()} ${step.key || ""}`;
    }
    if (step.type === "switch") {
      const cLen = Array.isArray(step.cases) ? step.cases.length : 0;
      return `🧭 ${cLen} case${cLen === 1 ? "" : "s"}${step.default ? " + default" : ""}`;
    }
    if (step.type === "condition") {
      return `🔀 ${step.expression || step.condition || "Condition"}`;
    }
    if (step.type === "bus_publish") return `📡 ${step.channel || ""}`;
    if (step.type === "fail") {
      return `⛔ ${step.error_message || step.message || "Error"}`;
    }
    if (step.output_key) return `➔ out: ${step.output_key}`;
    return step.type || "step";
  }

  function drawSvgWires(canvasEl, topo, wf, canEdit) {
    const svgEl = canvasEl.querySelector("#wf-wires-svg");
    const stageWrap = canvasEl.querySelector("#wf-stages-row");
    if (!svgEl || !stageWrap) return;

    const wrapRect = stageWrap.getBoundingClientRect();
    const w = Math.max(stageWrap.scrollWidth + 60, wrapRect.width);
    const h = Math.max(stageWrap.scrollHeight + 90, wrapRect.height);
    svgEl.setAttribute("width", String(w));
    svgEl.setAttribute("height", String(h));

    const cardRects = new Map();
    const portCenters = new Map();

    stageWrap.querySelectorAll("[data-node-id]").forEach(el => {
      const nid = el.dataset.nodeId;
      const r = el.getBoundingClientRect();
      cardRects.set(nid, {
        left: r.left - wrapRect.left,
        right: r.right - wrapRect.left,
        top: r.top - wrapRect.top,
        bottom: r.bottom - wrapRect.top,
        midY: r.top - wrapRect.top + r.height / 2
      });
      el.querySelectorAll(".wf-port[data-port-key]").forEach(pEl => {
        const pr = pEl.getBoundingClientRect();
        portCenters.set(`${nid}:${pEl.dataset.portKey}`, {
          x: pr.left - wrapRect.left + pr.width / 2,
          y: pr.top - wrapRect.top + pr.height / 2
        });
      });
    });

    let maxBottomY = 0;
    for (const r of cardRects.values()) {
      if (r.bottom > maxBottomY) maxBottomY = r.bottom;
    }

    const groups = [];
    const ingCard = cardRects.get("__ingress__");
    const ingPort =
      portCenters.get("__ingress__:out") ||
      (ingCard ? { x: ingCard.right, y: ingCard.midY } : null);

    if (ingPort) {
      for (const rootStep of topo.rootSteps) {
        const tr = cardRects.get(rootStep.id);
        if (!tr) continue;
        const x1 = ingPort.x;
        const y1 = ingPort.y;
        const x2 = tr.left;
        const y2 = tr.midY;
        const cx = (x1 + x2) / 2;
        groups.push(
          `<path d="M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}" fill="none" stroke="var(--status-success)" stroke-width="2" stroke-dasharray="4 3" opacity="0.78" />`
        );
      }
    }

    let loopIdx = 0;
    topo.edges.forEach((e, eIdx) => {
      const sr = cardRects.get(e.from);
      const tr = cardRects.get(e.to);
      if (!sr || !tr) return;

      const exactPort =
        portCenters.get(`${e.from}:${e.portKey}`) ||
        portCenters.get(`${e.from}:out`) || {
          x: sr.right,
          y: sr.midY
        };

      let stroke = "#3b82f6";
      let dash = "";
      if (e.kind === "true") stroke = "var(--status-success)";
      else if (e.kind === "false") stroke = "var(--status-danger)";
      else if (e.kind === "case") stroke = "var(--status-warn)";
      else if (e.kind === "default") {
        stroke = "var(--muted)";
        dash = 'stroke-dasharray="5 4"';
      }

      const isSel =
        selectedEdge &&
        selectedEdge.from === e.from &&
        selectedEdge.to === e.to;
      let pathD = "";
      let extraSvg = "";

      if (e.isLoopBack) {
        loopIdx++;
        const loopY = maxBottomY + 28 + loopIdx * 18;
        const x1 = exactPort.x;
        const y1 = exactPort.y;
        const x2 = tr.left;
        const y2 = tr.midY + 8;
        const midX = (x1 + x2) / 2;
        stroke = "var(--status-purple)";
        dash = 'stroke-dasharray="6 4"';
        pathD = [
          `M ${x1} ${y1}`,
          `C ${x1 + 28} ${y1}, ${x1 + 28} ${loopY}, ${x1 - 10} ${loopY}`,
          `L ${x2 + 10} ${loopY}`,
          `C ${x2 - 28} ${loopY}, ${x2 - 28} ${y2}, ${x2} ${y2}`
        ].join(" ");
        const lTxt = escapeHtml(String(e.label || "loop").slice(0, 14));
        const maxIterNum = Number(e.max_iterations || wf?.steps_json?.find?.(s => s.id === e.from || s.id === e.to)?.max_iterations || wf?.max_iterations || 0);
        const loopTip = escapeHtml(`Loopback: ${e.from} → ${e.to} (${e.label || "loop"})${maxIterNum > 0 ? ` • max_iterations: ${maxIterNum}` : ""}`);
        extraSvg = `
          <title>${loopTip}</title>
          <rect x="${midX - 55}" y="${loopY - 10}" width="110" height="18" rx="9" fill="var(--bg-panel)" stroke="var(--status-purple)" stroke-width="1" style="cursor:help;" />
          <text x="${midX}" y="${loopY + 3}" fill="var(--status-purple)" font-size="10" font-family="monospace" text-anchor="middle" style="cursor:help;">⟲ ${lTxt}</text>
        `;
      } else {
        const x1 = exactPort.x;
        const y1 = exactPort.y;
        const x2 = tr.left;
        const y2 = tr.midY;
        const dx = Math.max(38, Math.abs(x2 - x1) * 0.46);
        pathD = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
        extraSvg = `<circle cx="${x2}" cy="${y2}" r="3.4" fill="${stroke}" />`;
      }

      groups.push(`
        <g class="wf-edge-group ${isSel ? "is-selected" : ""}" data-edge-idx="${eIdx}" style="pointer-events:auto;">
          <path class="wf-wire-hit" d="${pathD}" />
          <path class="wf-wire-vis" d="${pathD}" stroke="${stroke}" stroke-width="${isSel ? "3.5" : "2"}" ${dash} opacity="0.92" />
          ${extraSvg}
        </g>
      `);
    });

    groups.push(
      `<path id="wf-temp-wire" d="" fill="none" stroke="var(--status-info)" stroke-width="2.5" stroke-dasharray="6 4" style="display:none;pointer-events:none;" />`
    );
    svgEl.innerHTML = groups.join("");

    svgEl.querySelectorAll(".wf-edge-group").forEach(gEl => {
      gEl.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (!canEdit) return;
        const edge = topo.edges[Number(gEl.dataset.edgeIdx)];
        if (!edge) return;
        selectedEdge = edge;
        showEdgeDisconnectChip(ev.clientX, ev.clientY, wf, edge);
        drawSvgWires(canvasEl, topo, wf, canEdit);
      });
    });
  }

  function showEdgeDisconnectChip(x, y, wf, edge) {
    closeContextMenu();
    const chip = document.createElement("div");
    chip.className = "wf-ctx-menu";
    chip.style.minWidth = "150px";
    chip.style.left = `${Math.min(x, window.innerWidth - 170)}px`;
    chip.style.top = `${Math.min(y, window.innerHeight - 80)}px`;
    chip.innerHTML = `
      <div style="font-size:0.68rem;color:var(--muted);padding:3px 7px;font-family:monospace;">
        ${escapeHtml(edge.from)} ➔ ${escapeHtml(edge.to)}
      </div>
      <button type="button" id="wf-disc-edge-btn" class="wf-ctx-item" style="color:var(--status-danger);">
        ✕ Disconnect Wire
      </button>
    `;
    document.body.appendChild(chip);
    activeCtxMenu = chip;
    chip.querySelector("#wf-disc-edge-btn").addEventListener("click", () => {
      closeContextMenu();
      disconnectEdge(wf, edge);
    });
  }

  function showContextMenu(x, y, wf, canEdit, targetNodeId = null) {
    closeContextMenu();
    const menu = document.createElement("div");
    menu.className = "wf-ctx-menu";
    menu.style.left = `${Math.min(x, window.innerWidth - 230)}px`;
    menu.style.top = `${Math.min(y, window.innerHeight - 260)}px`;

    const isStepNode = Boolean(
      targetNodeId && targetNodeId !== "__ingress__"
    );
    const activeStepId = bus.getState("activeStepId") || "__ingress__";
    const addAnchor = isStepNode ? targetNodeId : activeStepId;
    const addLabel =
      addAnchor && addAnchor !== "__ingress__"
        ? `➕ Add Step After "${addAnchor}"`
        : "➕ Add Root Step";
    const uLen = getUndoStack(wf.class_path).length;
    const rLen = getRedoStack(wf.class_path).length;

    menu.innerHTML = `
      <button type="button" class="wf-ctx-item" data-act="add" ${canEdit ? "" : "disabled"}>
        <span>${escapeHtml(addLabel)}</span>
      </button>
      ${isStepNode ? `
        <div class="wf-ctx-sep"></div>
        <button type="button" class="wf-ctx-item" data-act="copy"><span>📋 Copy Step</span></button>
        <button type="button" class="wf-ctx-item" data-act="cut" ${canEdit ? "" : "disabled"}><span>✂️ Cut Step</span></button>
        <button type="button" class="wf-ctx-item" data-act="dup" ${canEdit ? "" : "disabled"}><span>📑 Duplicate Step</span></button>
      ` : ""}
      <button type="button" class="wf-ctx-item" data-act="paste" ${(canEdit && stepClipboard) ? "" : "disabled"}>
        <span>📄 Paste Step</span>
      </button>
      <div class="wf-ctx-sep"></div>
      <button type="button" class="wf-ctx-item" data-act="undo" ${(canEdit && uLen > 0) ? "" : "disabled"}><span>↩️ Undo</span></button>
      <button type="button" class="wf-ctx-item" data-act="redo" ${(canEdit && rLen > 0) ? "" : "disabled"}><span>↪️ Redo</span></button>
      <div class="wf-ctx-sep"></div>
      <button type="button" class="wf-ctx-item" data-act="export"><span>⤓ Export Workflow</span></button>
      ${isStepNode ? `
        <div class="wf-ctx-sep"></div>
        <button type="button" class="wf-ctx-item" data-act="del" ${canEdit ? "" : "disabled"} style="color:var(--status-danger);">
          <span>🗑️ Delete "${escapeHtml(targetNodeId)}"</span>
        </button>
      ` : ""}
    `;

    document.body.appendChild(menu);
    if (typeof hydrateSvgIcons === "function") hydrateSvgIcons(menu);
    activeCtxMenu = menu;

    menu.querySelectorAll(".wf-ctx-item").forEach(btn => {
      btn.addEventListener("click", () => {
        const act = btn.dataset.act;
        closeContextMenu();
        const stepObj = (wf.steps_json || []).find(
          s => s.id === targetNodeId
        );
        if (act === "add") insertStepAfter(wf, addAnchor, null);
        else if (act === "copy" && stepObj) {
          stepClipboard = JSON.parse(JSON.stringify(stepObj));
        } else if (act === "cut" && stepObj) {
          stepClipboard = JSON.parse(JSON.stringify(stepObj));
          deleteStepById(wf, targetNodeId);
        } else if (act === "dup" && stepObj) {
          insertStepAfter(wf, targetNodeId, stepObj);
        } else if (act === "paste" && stepClipboard) {
          insertStepAfter(wf, addAnchor, stepClipboard);
        } else if (act === "undo") performUndo(wf);
        else if (act === "redo") performRedo(wf);
        else if (act === "export") exportWorkflowJson(wf);
        else if (act === "del" && isStepNode) {
          deleteStepById(wf, targetNodeId);
        }
      });
    });
  }

  function render() {
    closeContextMenu();
    closeMoreMenu();
    if (!container) return;
    const wf = bus.getState("activeWorkflow");
    const activeStepId = bus.getState("activeStepId") || "__ingress__";
    const activeRunTrace = bus.getState("activeRunTrace");

    const prevBackdrop = container.querySelector("#wf-canvas-backdrop");
    if (prevBackdrop && wf && lastRenderedClassPath === wf.class_path) {
      savedScrollLeft = prevBackdrop.scrollLeft;
      savedScrollTop = prevBackdrop.scrollTop;
    } else if (wf && lastRenderedClassPath !== wf.class_path) {
      savedScrollLeft = 0;
      savedScrollTop = 0;
      lastRenderedClassPath = wf.class_path;
    }

    if (activeRunTrace && (!wf || !matchesRunToWorkflow(activeRunTrace, wf))) {
      const traceWfTag = String(activeRunTrace.workflow_tag || "").trim();
      const traceTarget = String(
        activeRunTrace.class_path ||
          activeRunTrace.workflow_id ||
          (traceWfTag.includes(".") ? traceWfTag : "") ||
          activeRunTrace.tag ||
          ""
      ).trim();
      container.innerHTML = `<div style="padding:20px;color:var(--muted);font-size:0.82rem;display:flex;align-items:center;gap:8px;">${iconSpanHtml("activity", { size: 15 })} Loading telemetry trace for <b style="color:var(--text);font-family:monospace;">${escapeHtml(traceTarget || activeRunTrace.run_id || "workflow")}</b>…</div>`;
      hydrateSvgIcons(container);
      if (traceTarget) {
        bus.emit("workflow:select_by_id", { workflowIdOrPath: traceTarget, preserveTrace: true });
        void ensureTraceWorkflowLoaded(activeRunTrace);
      }
      return;
    }

    if (!wf) {
      container.innerHTML = `<div style="padding:20px;color:var(--muted);font-size:0.82rem;">Select a workflow from the <b>Workflow Directory</b>.</div>`;
      return;
    }

    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    const topo = buildGraphTopology(steps);
    const isLocked = Boolean(wf.is_locked);
    const isSealed = isPackNodeSealed(wf);
    const tamperedCanvasMap = bus.getState?.("tamperedPackNodes", {}) || {};
    const isTampered = Boolean(tamperedCanvasMap[wf.class_path]);
    const isAdmin = client.role === "admin";
    const canEdit =
      !isLocked &&
      !isSealed &&
      !activeRunTrace &&
      (isAdmin || wf.owner_principal_id === client.principalId);
    const rawTraceSteps =
      (activeRunTrace &&
        (activeRunTrace.steps_data ||
          activeRunTrace.context_json?.steps ||
          activeRunTrace.output?.steps ||
          activeRunTrace.step_outputs)) ||
      {};
    const traceSteps = {};
    if (activeRunTrace) {
      for (const [k, v] of Object.entries(rawTraceSteps)) {
        if (!v || typeof v !== "object") {
          traceSteps[k] = { status: "completed", output: v };
        } else {
          const st = String(v.status || "").toLowerCase();
          traceSteps[k] = {
            ...v,
            status: (st === "skipped" || st === "failed") ? st : (v.error ? "failed" : "completed")
          };
        }
      }
      const stepLog = Array.isArray(activeRunTrace.step_log)
        ? activeRunTrace.step_log
        : Array.isArray(activeRunTrace.context_json?.step_log)
          ? activeRunTrace.context_json.step_log
          : [];
      for (const entry of stepLog) {
        if (entry && entry.step_id) {
          const existing = traceSteps[entry.step_id];
          traceSteps[entry.step_id] = {
            ...(existing && typeof existing === "object" ? existing : {}),
            status: entry.status || existing?.status || "completed",
            output: existing?.output !== undefined ? existing.output : entry.output,
            error: entry.error || existing?.error || null,
            reason: entry.reason || existing?.reason || null
          };
        }
      }
    }

    const diff = !activeRunTrace ? computeWorkflowDiff(wf, { steps_json: wf._liveSteps || wf._original?.steps_json }) : null;

    const isIngressSel = activeStepId === "__ingress__";
    const surfaces = Array.isArray(wf.allowed_surfaces)
      ? wf.allowed_surfaces
      : ["uds"];
    const ingressSub = wf.event_channel
      ? `📡 ${wf.event_channel}`
      : wf.cron_expression
      ? `⏰ ${wf.cron_expression}`
      : `Surfaces: ${surfaces.join(", ")}`;

    const ingressColHtml = `
      <div style="display:flex;flex-direction:column;gap:14px;align-items:center;min-width:235px;z-index:2;">
        <div style="font-size:0.65rem;color:var(--status-success);font-family:monospace;font-weight:700;">RANK 0 (INGRESS)</div>
        <div class="wf-card" data-node-id="__ingress__" style="background:${isIngressSel ? "var(--dag-ingress-selected-bg)" : "var(--bg-card)"};border-color:${isIngressSel ? "var(--status-success)" : "var(--status-success)"};">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <span style="font-size:0.61rem;font-weight:700;padding:1px 6px;border-radius:4px;background:var(--status-success-bg);color:var(--status-success);border:1px solid var(--status-success);font-family:monospace;">${iconSpanHtml("zap", { size: 11 })} INGRESS TRIGGER</span>
            <span style="font-size:0.63rem;color:var(--muted);font-family:monospace;">ENTRY</span>
          </div>
          <div style="font-weight:700;font-size:0.8rem;font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(wf.class_path)}</div>
          <div style="font-size:0.7rem;color:var(--status-success);font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(ingressSub)}</div>
          <div style="font-size:0.65rem;color:var(--muted);">Click to edit workflow metadata</div>
          <div class="wf-port" data-port-key="out" style="position:absolute;right:-10px;top:calc(50% - 9px);background:var(--status-success-bg);border:1.5px solid var(--status-success);color:var(--status-success);" title="Click to add root step, or drag wire">+</div>
        </div>
      </div>
    `;

    const columnsHtml = topo.columns.map((col, colIdx) => {
      const rankNum = colIdx + 1;
      const cardsHtml = col.map(step => {
        const meta = getStepMeta(step.type);
        const isSel = step.id === activeStepId;
        const stepEntry = traceSteps[step.id];
        const stepStatus = String(stepEntry?.status || (stepEntry ? "completed" : "skipped")).toLowerCase();
        const wasExecuted = Boolean(stepEntry) && stepStatus !== "skipped";
        const isStepFailed = stepStatus === "failed" || stepStatus === "error" || Boolean(stepEntry?.error);

        let borderColor = isSel ? "var(--accent)" : "var(--border)";
        let statusChip = "";
        let isAdded = false;
        let isModified = false;

        if (activeRunTrace) {
          if (isStepFailed) {
            borderColor = "var(--status-danger)";
            statusChip = `<span style="font-size:0.59rem;padding:1px 5px;border-radius:3px;background:var(--status-danger-bg);color:var(--status-danger);font-family:monospace;border:1px solid var(--status-danger);">✕ FAILED</span>`;
          } else if (wasExecuted) {
            borderColor = isSel ? "var(--status-info)" : "var(--status-success)";
            statusChip = `<span style="font-size:0.59rem;padding:1px 5px;border-radius:3px;background:var(--status-success-bg);color:var(--status-success);font-family:monospace;border:1px solid var(--status-success);">✓ COMPLETED</span>`;
          } else {
            borderColor = isSel ? "var(--accent)" : "var(--border)";
            statusChip = `<span style="font-size:0.59rem;padding:1px 5px;border-radius:3px;background:var(--bg-subtle);color:var(--muted);font-family:monospace;border:1px solid var(--border);">SKIPPED</span>`;
          }
        } else if (diff) {
          isAdded = Boolean(diff.addedStepIds?.has(step.id));
          isModified = Boolean(diff.modifiedStepIds?.has(step.id));
        }

        let portsHtml = "";
        if (step.type === "condition") {
          const condExpr = step.expression || step.condition || "true";
          const trueTip = `On true: ${condExpr} → ${step.on_true || "end"}`;
          const falseTip = `On false: NOT (${condExpr}) → ${step.on_false || "end"}`;
          portsHtml = `
            <div class="wf-port" data-port-key="true" style="position:absolute;right:-10px;top:24%;background:var(--status-success-bg);border:1.5px solid var(--status-success);color:var(--status-success);" title="${escapeHtml(trueTip)}">✓</div>
            <div class="wf-port" data-port-key="false" style="position:absolute;right:-10px;top:62%;background:var(--status-danger-bg);border:1.5px solid var(--status-danger);color:var(--status-danger);" title="${escapeHtml(falseTip)}">✕</div>
          `;
        } else if (step.type === "switch") {
          const cases = Array.isArray(step.cases) ? step.cases : [];
          const casePills = cases.map((c, idx) => {
            const cExpr = c.expression || c.match || c.condition || "true";
            const cTip = `Case ${c.id || String(idx + 1)}: ${cExpr} → ${c.target || "end"}`;
            return `<div class="wf-port" data-port-key="case_${idx}" style="background:var(--status-warn-bg);border:1.5px solid var(--status-warn);color:var(--status-warn);" title="${escapeHtml(cTip)}">${idx + 1}</div>`;
          }).join("");
          const defTip = `Default → ${step.default || "end"}`;
          portsHtml = `
            <div style="position:absolute;right:-10px;top:50%;transform:translateY(-50%);display:flex;flex-direction:column;gap:4px;">
              ${casePills}
              ${step.default ? `<div class="wf-port" data-port-key="default" style="background:var(--bg-elevated);border:1.5px solid var(--muted);color:var(--text-secondary);" title="${escapeHtml(defTip)}">D</div>` : ""}
            </div>
          `;
        } else if (step.type !== "fail") {
          portsHtml = `<div class="wf-port" data-port-key="out" style="position:absolute;right:-10px;top:calc(50% - 9px);background:var(--bg-panel);border:1.5px solid #3b82f6;color:var(--status-info);" title="Click to add step, or drag wire">+</div>`;
        }

        const drillBtnHtml =
          step.type === "workflow_call" && resolveWorkflowCallTarget(step).target
            ? `<button type="button" class="pnl-btn wf-drill-btn" data-target="${escapeHtml(resolveWorkflowCallTarget(step).target)}" style="margin-top:3px;width:100%;font-size:0.67rem;color:var(--status-info);">Drill Down ↗</button>`
            : "";

        const cat = bus.getState("workflowCatalog", []) || workflows;
        const stepVal = validateWorkflowStep(step, cat, SUBSTRATE_ACTIONS, wf.class_path || "");
        let nestedUnresolved = false;
        let nestedTarget = "";
        let nestedReason = "";
        if (stepVal.valid && Array.isArray(step.steps)) {
          const findUnresolved = (sl) => {
            for (const ns of sl) {
              const v = validateWorkflowStep(ns, cat, SUBSTRATE_ACTIONS, wf.class_path || "");
              if (!v.valid) { nestedUnresolved = true; nestedTarget = v.target; nestedReason = v.reason || ""; return; }
              if (Array.isArray(ns.steps)) findUnresolved(ns.steps);
            }
          };
          findUnresolved(step.steps);
        }
        const isStepUnresolved = !stepVal.valid || nestedUnresolved;
        const unresolvedReason = !stepVal.valid ? (stepVal.reason || "") : nestedReason;
        const unresolvedTarget = !stepVal.valid ? stepVal.target : nestedTarget;

        let cardBorderCss = `border-color:${borderColor};`;
        if (isStepUnresolved) {
          cardBorderCss = "border: 1.5px solid var(--status-danger); box-shadow: 0 0 10px var(--status-danger-border);";
        } else if (!activeRunTrace && (isAdded || isModified)) {
          cardBorderCss = "border: 1.5px solid var(--status-warn); box-shadow: 0 0 8px var(--status-warn-border);";
        }

        const unresolvedBadgeHtml = isStepUnresolved
          ? `<div style="font-size:0.65rem;color:var(--status-danger);font-weight:600;display:flex;align-items:center;gap:3px;margin-top:2px;">⚠️ ${unresolvedReason === "tier_violation" ? `Forbidden T1: ${escapeHtml(unresolvedTarget || "")}` : `Unresolved: ${escapeHtml(unresolvedTarget || "")}`}</div>`
          : "";

        const diffBadgeHtml = isAdded
          ? `<span style="font-size:0.58rem;padding:1px 5px;border-radius:3px;background:var(--status-warn-bg);color:var(--status-warn);border:1px solid var(--status-warn);font-family:monospace;font-weight:700;">+ NEW</span>`
          : isModified
            ? `<span style="font-size:0.58rem;padding:1px 5px;border-radius:3px;background:var(--status-warn-bg);color:var(--status-warn);border:1px solid var(--status-warn);font-family:monospace;font-weight:700;">Δ MODIFIED</span>`
            : "";

        return `
          <div class="wf-card" data-node-id="${escapeHtml(step.id)}" style="background:${isSel ? "var(--dag-card-selected-bg)" : "var(--bg-card)"};${cardBorderCss}opacity:${(activeRunTrace && !wasExecuted) ? "0.38" : "1"};">
            <div class="wf-in-port" title="Input port"></div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;">
              <div style="display:flex;align-items:center;gap:3px;">
                <span class="wf-step-grip" title="Drag to reorder or splice">⠿</span>
                <span style="font-size:0.61rem;font-weight:700;padding:1px 6px;border-radius:4px;background:${meta.color}24;color:${meta.color};border:1px solid ${meta.color}66;font-family:monospace;">${escapeHtml(meta.badge)}</span>
                ${diffBadgeHtml}
              </div>
              ${statusChip || `<span style="font-size:0.63rem;color:var(--muted);font-family:monospace;">R${rankNum}</span>`}
            </div>
            <div style="font-weight:700;font-size:0.8rem;font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${step.condition ? "⚡ " : ""}${escapeHtml(step.id)}</div>
            <div style="font-size:0.7rem;color:var(--muted);font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(getStepSummaryLine(step))}</div>
            ${unresolvedBadgeHtml}
            ${drillBtnHtml}
            ${portsHtml}
          </div>
        `;
      }).join("");

      return `
        <div style="display:flex;flex-direction:column;gap:16px;align-items:center;min-width:255px;z-index:2;">
          <div style="font-size:0.65rem;color:var(--muted);font-family:monospace;font-weight:700;">RANK ${rankNum}</div>
          ${cardsHtml}
        </div>
      `;
    }).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;overflow:hidden;">
        <div style="padding:6px 12px;background:var(--bg-card);border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:nowrap;overflow-x:auto;">
          <div style="display:flex;align-items:center;gap:7px;white-space:nowrap;">
            <button id="wf-focus-ingress-btn" class="pnl-btn ${isIngressSel ? "active" : ""}" type="button">⚙️ Ingress</button>
            <span style="font-family:monospace;font-weight:700;font-size:0.82rem;color:var(--accent-text);">${escapeHtml(wf.class_path)}</span>
            ${(() => {
              const tierInfo = deriveWorkflowTier(wf.steps_json || wf.steps, wf.class_path);
              wf.tier = tierInfo.tier;
              return `<span class="mod-badge ${wf.tier === "primitive" ? "stub" : "live"}" title="${escapeHtml(tierInfo.reason)}">${escapeHtml(tierInfo.label)}</span>`;
            })()}
            <span style="font-size:0.68rem;color:var(--muted);font-family:monospace;">${steps.length} steps</span>
            ${(() => {
              ensureRevisionsLoaded(wf);
              const revKey = wf.workflow_id || wf._server_class_path || wf.class_path;
              const revs = revisionsCache.get(revKey) || [];
              const headVer = revs.length ? revs[0].version_num : (wf.version_num || 1);
              const draftRaw = localStorage.getItem(getDraftStorageKey(wf._server_class_path || wf.class_path)) || localStorage.getItem(getDraftStorageKey(wf.class_path));
              let draftObj = null;
              if (draftRaw) {
                try { draftObj = JSON.parse(draftRaw); } catch (_) {}
              }
              const hasStoredDraft = Boolean(draftObj || wf._hasDraft);
              const draftBaseVer = (draftObj && draftObj.base_version) || wf._draftBaseVersion || headVer;
              const verList = revs.length ? revs : [{ version_num: headVer }];
              const isViewingDraft = Boolean(wf._hasDraft && !wf._isHistoricalPreview);
              const activeVerNum = wf._viewingVersion || headVer;

              const opts = [];
              if (hasStoredDraft) {
                opts.push(`<option style="background:var(--bg-panel);color:var(--status-warn);font-weight:700;" value="draft" ${isViewingDraft ? "selected" : ""}>● Unsaved (from v${draftBaseVer})</option>`);
              }
              for (let idx = 0; idx < verList.length; idx++) {
                const rv = verList[idx];
                const vNum = rv.version_num;
                const isLatest = idx === 0;
                const sel = (!isViewingDraft && Number(activeVerNum) === Number(vNum)) ? "selected" : "";
                opts.push(`<option style="background:var(--bg-panel);color:var(--text);" value="ver:${vNum}" ${sel}>v${vNum}${isLatest ? " (Latest)" : ""}</option>`);
              }
              const selectHtml = `<select id="wf-version-select" style="width:auto;padding:2px 10px;font-size:0.72rem;height:24px;font-family:monospace;font-weight:700;border-radius:999px;cursor:pointer;outline:none;background:${isViewingDraft ? "var(--status-warn-bg)" : "var(--accent-soft)"};border:1px solid ${isViewingDraft ? "var(--status-warn)" : "var(--accent)"};color:${isViewingDraft ? "var(--status-warn)" : "var(--accent-text)"};" title="Switch between your active local Unsaved edits and saved Workflow Versions">${opts.join("")}</select>`;
              const cachedChipHtml = (!isViewingDraft && hasStoredDraft)
                ? `<button id="wf-cached-draft-chip" type="button" class="status-pill waiting" style="cursor:pointer;border:1px solid var(--status-warn);background:var(--status-warn-bg);color:var(--status-warn);" title="Click to switch back to your unsaved local edits (from v${draftBaseVer})">● Unsaved (v${draftBaseVer}) cached ↩</button>`
                : "";
              return selectHtml + cachedChipHtml;
            })()}
            ${wf.enabled === false ? `<span id="wf-draft-disabled-badge" class="status-pill waiting" style="border-color:var(--status-warn);color:var(--status-warn);background:var(--status-warn-bg);" title="Workflow is disabled. Click Enable before invoking.">⏸ Disabled</span>` : ""}
            ${isLocked ? `<span class="status-pill waiting">🔒 Locked</span>` : ""}
            <span id="wf-pack-seal-slot" style="display:inline-flex;align-items:center;"></span>
          </div>
          <div style="display:flex;align-items:center;gap:5px;white-space:nowrap;">
            ${(isAdmin || canEdit) ? `<button id="wf-toggle-enabled-btn" class="btn btn-sm btn-ghost" type="button" style="${wf.enabled === false ? "border-color:var(--status-success);color:var(--status-success);" : "border-color:var(--status-warn);color:var(--status-warn);"}" title="${wf.enabled === false ? "Enable workflow for execution" : "Disable workflow (pause execution)"}">${wf.enabled === false ? "Enable" : "Disable"}</button>` : ""}
            ${(isAdmin && isLocked) ? `<button id="wf-toggle-lock-btn" class="btn btn-sm btn-ghost" type="button" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("unlock", { size: 12 })} Unlock</button>` : ""}
            ${wf._hasDraft ? `<button id="wf-discard-draft-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);border-color:var(--status-danger);">Discard</button>` : ""}
            <input type="file" id="wf-import-file" accept=".json" style="display:none;" />
            <div id="wf-more-menu-wrap" style="position:relative;display:inline-flex;">
              <button id="wf-more-menu-btn" class="btn btn-sm btn-ghost" type="button" aria-expanded="false" aria-haspopup="menu" title="More workflow actions" style="padding:3px 8px;font-weight:700;">⋯</button>
            </div>
            ${(() => {
              const isForeign = isForeignPersonalWorkflow(wf, client?.principalId);
              const surfCheck = canInvokeWorkflowOnSurface(wf, client?.surface || "edge");
              if (isForeign) {
                return `<button id="wf-run-now-btn" class="btn btn-sm btn-ghost" type="button" disabled style="opacity:0.45;cursor:not-allowed;border-color:var(--muted);color:var(--muted);" title="Personal workflow belongs to another user. Save a copy to your personal workflows to invoke it.">▶ Test Run</button>`;
              }
              if (!surfCheck.allowed) {
                return `<button id="wf-run-now-btn" class="btn btn-sm btn-ghost" type="button" disabled style="opacity:0.45;cursor:not-allowed;border-color:var(--muted);color:var(--muted);" title="${escapeHtml(surfCheck.reason)}">▶ Test Run</button>`;
              }
              return `<button id="wf-run-now-btn" class="btn btn-sm btn-ghost" type="button" style="border-color:var(--status-success);color:var(--status-success);">▶ Test Run</button>`;
            })()}
            <button id="wf-save-btn" class="btn btn-sm" type="button" ${canEdit ? "" : "disabled"} style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("save", { size: 13 })} Save</button>
          </div>
        </div>
        ${!isAdmin ? `
          <div id="wf-member-sandbox-banner" style="padding:5px 12px;background:var(--status-info-bg);border-bottom:1px solid var(--status-info-border);color:var(--status-info);font-size:0.72rem;display:flex;align-items:center;gap:6px;">
            ${iconSpanHtml("shield", { size: 12 })}
            <span><b>Member Sandbox (Tier 2):</b> You can author and run personal composite workflows strictly inside <code>identity.user.${escapeHtml(client?.principalId || "<principal_id>")}.*</code>. System workflows are read-only.</span>
          </div>
        ` : ""}
        ${(() => {
          const canonicalCp = wf._original_class_path || wf._server_class_path || wf.class_path;
          const revKey = wf._original_class_path || wf._server_class_path || wf.workflow_id || wf.class_path;
          const revs = revisionsCache.get(revKey) || [];
          const headVer = revs.length ? revs[0].version_num : (wf.version_num || 1);
          const draftRaw = localStorage.getItem(getDraftStorageKey(canonicalCp)) || (wf.class_path !== canonicalCp ? localStorage.getItem(getDraftStorageKey(wf.class_path)) : null);
          let draftObj = null;
          if (draftRaw) {
            try { draftObj = JSON.parse(draftRaw); } catch (_) {}
          }
          const hasStoredDraft = Boolean(draftObj);
          const draftBaseVer = (draftObj && draftObj.base_version) || wf._draftBaseVersion || headVer;
          const viewVer = wf._viewingVersion || headVer;
          if (!wf._isHistoricalPreview && !(hasStoredDraft && !wf._hasDraft)) return "";
          return `
            <div style="padding:6px 12px;background:var(--status-info-bg);border-bottom:1px solid var(--status-info);display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:0.74rem;flex-wrap:wrap;">
              <span>👁️ <b>Reference Preview: v${viewVer}${Number(viewVer) === Number(headVer) ? " (Latest Saved)" : ""}</b> ${hasStoredDraft ? `— Your unsaved <b>📝 Unsaved (from v${draftBaseVer})</b> edits are safely preserved.` : ""}</span>
              <div style="display:flex;align-items:center;gap:6px;">
                ${hasStoredDraft ? `<button id="wf-return-draft-btn" class="btn btn-sm" type="button" style="padding:2px 8px;font-size:0.7rem;background:var(--status-warn);color:var(--bg-panel);font-weight:700;">↩ Return to Unsaved (v${draftBaseVer})</button>` : ""}
                <button id="wf-branch-draft-btn" class="btn btn-sm btn-ghost" type="button" style="padding:2px 8px;font-size:0.7rem;border-color:var(--status-info);color:var(--status-info);">🌿 Start Unsaved Copy from v${viewVer}</button>
                ${(Number(viewVer) !== Number(headVer) && isAdmin) ? `<button id="wf-restore-ver-btn" class="btn btn-sm btn-ghost" type="button" style="padding:2px 8px;font-size:0.7rem;border-color:var(--status-success);color:var(--status-success);">⏪ Restore v${viewVer} as Latest</button>` : ""}
              </div>
            </div>
          `;
        })()}
        ${activeRunTrace ? `
          <div style="padding:5px 12px;background:var(--status-success-bg);border-bottom:1px solid var(--status-success);display:flex;justify-content:space-between;align-items:center;font-size:0.74rem;">
            <span>${iconSpanHtml("activity", { size: 13 })} <b>Telemetry Playback Mode</b> — Run <code>${escapeHtml(activeRunTrace.run_id || "")}</code></span>
            <button id="wf-clear-trace-btn" class="pnl-btn" type="button">Exit Trace ×</button>
          </div>
        ` : ""}
        <div id="wf-canvas-backdrop" style="flex:1;overflow:auto;position:relative;background-color:var(--dag-canvas-bg);background-image:radial-gradient(var(--dag-grid-dot) 1px, transparent 1px);background-size:20px 20px;">
          <div id="wf-stages-row" style="position:relative;display:inline-flex;align-items:flex-start;gap:46px;padding:28px 40px 90px 28px;min-width:100%;min-height:100%;">
            <svg id="wf-wires-svg" style="position:absolute;left:0;top:0;pointer-events:none;z-index:1;overflow:visible;"></svg>
            ${ingressColHtml}
            ${columnsHtml}
          </div>
        </div>
      </div>
    `;

    hydrateSvgIcons(container);

    const backdrop = container.querySelector("#wf-canvas-backdrop");
    const stageWrap = container.querySelector("#wf-stages-row");

    const sealSlot = container.querySelector("#wf-pack-seal-slot");
    if (sealSlot) {
      const sealBadge = createPackSealBadgeEl(wf.pack_seal, isTampered);
      if (sealBadge) sealSlot.appendChild(sealBadge);
    }
    if (isSealed) {
      for (const sel of [
        "#wf-toggle-lock-btn",
        "#wf-clone-tpl-btn",
        "#wf-save-copy-btn",
        "#wf-import-btn",
        "#wf-save-btn",
        "#wf-restore-ver-btn"
      ]) {
        const btn = container.querySelector(sel);
        if (btn) {
          btn.disabled = true;
          btn.style.opacity = "0.45";
          btn.style.cursor = "not-allowed";
          btn.title = "Sealed commercial pack workflows cannot be unlocked, cloned, modified, or overwritten.";
        }
      }
    }

    if (backdrop) {
      backdrop.scrollLeft = savedScrollLeft;
      backdrop.scrollTop = savedScrollTop;

      backdrop.addEventListener("mousedown", (e) => {
        if (
          e.button !== 0 ||
          e.target.closest(".wf-card") ||
          e.target.closest(".wf-edge-group") ||
          e.target.closest("button")
        ) {
          return;
        }
        closeContextMenu();
        selectedEdge = null;
        backdrop.classList.add("is-panning");
        const startX = e.clientX;
        const startY = e.clientY;
        const startLeft = backdrop.scrollLeft;
        const startTop = backdrop.scrollTop;

        const onMove = (me) => {
          backdrop.scrollLeft = startLeft - (me.clientX - startX);
          backdrop.scrollTop = startTop - (me.clientY - startY);
          savedScrollLeft = backdrop.scrollLeft;
          savedScrollTop = backdrop.scrollTop;
        };
        const onUp = () => {
          backdrop.classList.remove("is-panning");
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });

      backdrop.addEventListener("dragover", (e) => e.preventDefault());
      backdrop.addEventListener("drop", (e) => {
        e.preventDefault();
        if (!canEdit) return;
        const raw = e.dataTransfer.getData("application/flock-workflow");
        if (!raw) return;
        try {
          const d = JSON.parse(raw);
          if (d && d.class_path) {
            const targetCard = e.target.closest("[data-node-id]");
            const anchorId = targetCard
              ? targetCard.dataset.nodeId
              : activeStepId;
            const slug = d.class_path.split(".").pop();
            insertStepAfter(wf, anchorId, {
              id: `call_${slug}`,
              type: "workflow_call",
              tag_or_id: d.class_path,
              params: {},
              output_key: `${slug}_out`
            });
          }
        } catch (_) {}
      });

      backdrop.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        const card = e.target.closest("[data-node-id]");
        const nodeId = card ? card.dataset.nodeId : null;
        if (nodeId) bus.setState("activeStepId", nodeId);
        showContextMenu(e.clientX, e.clientY, wf, canEdit, nodeId);
      });
    }

    requestAnimationFrame(() => {
      if (container) drawSvgWires(container, topo, wf, canEdit);
    });

    container.querySelectorAll(".wf-port[data-port-key]").forEach(port => {
      port.addEventListener("pointerdown", (e) => {
        if (e.button !== 0 || !canEdit) return;
        e.stopPropagation();
        e.preventDefault();
        const srcCard = port.closest("[data-node-id]");
        if (!srcCard) return;
        const sourceId = srcCard.dataset.nodeId;
        const portKey = port.dataset.portKey;

        const wrapRect = stageWrap.getBoundingClientRect();
        const pr = port.getBoundingClientRect();
        const x1 = pr.left - wrapRect.left + pr.width / 2;
        const y1 = pr.top - wrapRect.top + pr.height / 2;
        const tempWire = container.querySelector("#wf-temp-wire");
        let dragged = false;
        let hoveredCard = null;

        const onMove = (me) => {
          const x2 = me.clientX - wrapRect.left;
          const y2 = me.clientY - wrapRect.top;
          if (Math.hypot(x2 - x1, y2 - y1) > 6) {
            dragged = true;
            if (tempWire) {
              tempWire.style.display = "block";
              const dx = Math.max(35, Math.abs(x2 - x1) * 0.45);
              tempWire.setAttribute(
                "d",
                `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`
              );
            }
            const elUnder = document.elementFromPoint(
              me.clientX,
              me.clientY
            );
            const cand = elUnder?.closest("[data-node-id]");
            if (hoveredCard && hoveredCard !== cand) {
              hoveredCard.classList.remove("is-drop-target");
            }
            if (
              cand &&
              cand.dataset.nodeId !== sourceId &&
              cand.dataset.nodeId !== "__ingress__"
            ) {
              hoveredCard = cand;
              hoveredCard.classList.add("is-drop-target");
            } else {
              hoveredCard = null;
            }
          }
        };

        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          if (tempWire) tempWire.style.display = "none";
          if (hoveredCard) {
            const targetId = hoveredCard.dataset.nodeId;
            hoveredCard.classList.remove("is-drop-target");
            connectNodes(wf, sourceId, portKey, targetId);
          } else if (!dragged && portKey === "out") {
            insertStepAfter(wf, sourceId, null);
          }
        };

        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      });
    });

    container.querySelectorAll(".wf-step-grip").forEach(grip => {
      grip.addEventListener("pointerdown", (e) => {
        if (e.button !== 0 || !canEdit) return;
        e.stopPropagation();
        e.preventDefault();
        const srcCard = grip.closest("[data-node-id]");
        if (!srcCard) return;
        const draggedId = srcCard.dataset.nodeId;
        srcCard.classList.add("is-dragging");

        let hoveredTargetCard = null;
        let hoveredEdgeGroup = null;

        const onMove = (me) => {
          const elUnder = document.elementFromPoint(
            me.clientX,
            me.clientY
          );
          const candCard = elUnder?.closest("[data-node-id]");
          const candEdge = elUnder?.closest(".wf-edge-group");

          if (hoveredTargetCard && hoveredTargetCard !== candCard) {
            hoveredTargetCard.classList.remove("is-drop-target");
          }
          if (hoveredEdgeGroup && hoveredEdgeGroup !== candEdge) {
            hoveredEdgeGroup.classList.remove("is-splice-target");
          }

          if (candCard && candCard.dataset.nodeId !== draggedId) {
            hoveredTargetCard = candCard;
            hoveredTargetCard.classList.add("is-drop-target");
            hoveredEdgeGroup = null;
          } else if (candEdge) {
            hoveredEdgeGroup = candEdge;
            hoveredEdgeGroup.classList.add("is-splice-target");
            hoveredTargetCard = null;
          } else {
            hoveredTargetCard = null;
            hoveredEdgeGroup = null;
          }
        };

        const onUp = () => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          srcCard.classList.remove("is-dragging");
          if (hoveredTargetCard) {
            const targetId = hoveredTargetCard.dataset.nodeId;
            hoveredTargetCard.classList.remove("is-drop-target");
            chainStepAfter(wf, draggedId, targetId);
          } else if (hoveredEdgeGroup) {
            const edgeIdx = Number(hoveredEdgeGroup.dataset.edgeIdx);
            hoveredEdgeGroup.classList.remove("is-splice-target");
            const edge = topo.edges[edgeIdx];
            if (edge) spliceStepOntoEdge(wf, draggedId, edge);
          }
        };

        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
      });
    });

    container.querySelector("#wf-focus-ingress-btn")?.addEventListener("click", () => {
      bus.setState("activeStepId", "__ingress__");
    });

    container.querySelectorAll("[data-node-id]").forEach(card => {
      card.addEventListener("click", (e) => {
        if (
          e.target.closest(".wf-drill-btn") ||
          e.target.closest(".wf-port") ||
          e.target.closest(".wf-step-grip")
        ) {
          return;
        }
        e.stopPropagation();
        closeContextMenu();
        selectedEdge = null;
        bus.setState("activeStepId", card.dataset.nodeId);
      });
    });

    container.querySelectorAll(".wf-drill-btn").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (btn.dataset.target) {
          bus.emit("workflow:select_by_id", {
            workflowIdOrPath: btn.dataset.target,
            preserveTrace: false
          });
        }
      });
    });

    container.querySelector("#wf-clear-trace-btn")?.addEventListener("click", () => {
      bus.setState("activeRunTrace", null);
    });

    container.querySelector("#wf-toggle-enabled-btn")?.addEventListener("click", async () => {
      const nextEnabled = wf.enabled === false;
      const oldCp = wf._original_class_path || wf._server_class_path || wf.class_path;
      const effTier = deriveWorkflowTier(wf.steps_json || wf.steps, wf.class_path).tier;
      try {
        const resp = await client.call("workflow/studio/save", {
          workflow_id: wf.workflow_id || `wf_${wf.class_path.replace(/\./g, "_")}`,
          old_class_path: oldCp,
          class_path: wf.class_path,
          tier: effTier,
          name: wf.name || wf.class_path,
          description: wf.description || "",
          steps_json_str: JSON.stringify(wf.steps_json || []),
          allowed_surfaces: wf.allowed_surfaces || ["edge", "http", "uds"],
          event_channel: wf.event_channel || "",
          cron_expression: wf.cron_expression || "",
          input_schema_str: JSON.stringify(wf.input_schema || {}),
          output_schema_str: JSON.stringify(wf.output_schema || {}),
          enabled: String(nextEnabled),
          ai_invokable: String(wf.ai_invokable !== false),
          is_locked: String(Boolean(wf.is_locked)),
          aliases: wf.aliases || [],
          tags: Array.isArray(wf.tags) ? wf.tags : [],
          is_template:
            (effTier === "composite" || client.role === "admin") ? String(Boolean(wf.is_template)) : "false",
          ...(wf.default_role ? { default_role: wf.default_role } : {})
        });
        unwrapClientOrThrow(client, resp);
        wf.enabled = nextEnabled;
        if (wf._cleanSnapshot) wf._cleanSnapshot.enabled = nextEnabled;
        if (wf._original) wf._original.enabled = nextEnabled;
        const cat = bus.getState("workflowCatalog", []) || [];
        const match = cat.find(w => w.class_path === wf.class_path || w.class_path === oldCp);
        if (match) match.enabled = nextEnabled;
        bus.setState("activeWorkflow", { ...wf });
        bus.emit("workflow:catalog:refresh");
        showPortalToast(`Workflow '${wf.class_path}' ${nextEnabled ? "enabled" : "disabled (draft)"}.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed toggling workflow enabled state.", true);
      }
    });

    const toggleWorkflowLock = async () => {
      if (isPackNodeSealed(wf)) {
        showPortalToast("[1005] Sealed commercial pack workflows cannot be unlocked or modified.", true);
        return;
      }
      const nextLock = !wf.is_locked;
      const targetCp = wf._server_class_path || wf.class_path;
      try {
        const resp = await client.call("workflow/studio/set_lock", {
          class_path: targetCp,
          is_locked: String(nextLock)
        });
        unwrapClientOrThrow(client, resp);
        wf.is_locked = nextLock;
        const cat = bus.getState("workflowCatalog", []) || [];
        const match = cat.find(w => w.class_path === targetCp);
        if (match) match.is_locked = nextLock;
        bus.setState("activeWorkflow", { ...wf });
        showPortalToast(`Workflow '${targetCp}' ${nextLock ? "locked" : "unlocked"}.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed toggling lock state", true);
      }
    };

    container.querySelector("#wf-toggle-lock-btn")?.addEventListener("click", toggleWorkflowLock);

    const cloneToPersonalWorkflow = async () => {
      if (isPackNodeSealed(wf)) {
        showPortalToast("[1005] Sealed commercial pack workflows cannot be cloned.", true);
        return;
      }
      const slug = wf.tag || wf.class_path.split(".").pop() || "custom";
      const defaultCp = `identity.user.${client.principalId}.${slug}`;
      const newCp = await uiPrompt({
        title: "Save Copy to Personal Workflow",
        message: "Save copy to personal workflow class_path:",
        defaultValue: defaultCp,
        confirmLabel: "Save Copy"
      });
      if (!newCp || !newCp.trim()) return;
      const cleanTargetCp = newCp.trim().toLowerCase();
      try {
        const resp = await client.call("workflow/studio/clone_template", {
          source_class_path: wf.class_path,
          new_class_path: cleanTargetCp,
          new_name: `${wf.name} (${client.displayName || client.principalId})`
        });
        unwrapClientOrThrow(client, resp);
        bus.setState("pendingWorkflowSelect", cleanTargetCp);
        bus.emit("workflow:catalog:refresh");
        showPortalToast(`Saved copy to ${cleanTargetCp}.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed saving personal workflow copy", true);
      }
    };

    const fileInput = container.querySelector("#wf-import-file");
    const buildMenuItem = ({ id, icon, label, disabled, title, onClick }) => {
      const btn = document.createElement("button");
      btn.id = id;
      btn.className = "wf-ctx-item";
      btn.type = "button";
      btn.setAttribute("role", "menuitem");
      if (disabled) {
        btn.disabled = true;
        btn.style.opacity = "0.45";
        btn.style.cursor = "not-allowed";
      }
      if (title) btn.title = title;
      const inner = document.createElement("span");
      inner.style.cssText = "display:inline-flex;align-items:center;gap:6px;";
      const svgEl = createSvgIcon(icon, { size: 12 });
      if (svgEl) inner.appendChild(svgEl);
      inner.appendChild(document.createTextNode(label));
      btn.appendChild(inner);
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        closeMoreMenu();
        if (!btn.disabled && typeof onClick === "function") onClick();
      });
      return btn;
    };

    const moreBtn = container.querySelector("#wf-more-menu-btn");
    if (moreBtn) {
      moreBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (activeMoreMenuEl) {
          closeMoreMenu();
          return;
        }
        if (typeof document === "undefined" || !document.body) return;
        const sealedTitle = "Sealed commercial pack workflows cannot be unlocked, cloned, modified, or overwritten.";
        const menu = document.createElement("div");
        menu.id = "wf-more-menu";
        menu.setAttribute("role", "menu");
        menu.style.cssText = "position:fixed;z-index:9500;min-width:196px;display:flex;flex-direction:column;gap:2px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:8px;padding:4px;box-shadow:0 8px 24px rgba(0,0,0,0.28);box-sizing:border-box;";
        if (isAdmin && !isLocked) {
          menu.appendChild(buildMenuItem({
            id: "wf-toggle-lock-btn",
            icon: "lock",
            label: "Lock Workflow",
            disabled: isSealed,
            title: isSealed ? sealedTitle : "Lock workflow against edits",
            onClick: () => { void toggleWorkflowLock(); }
          }));
        }
        menu.appendChild(buildMenuItem({
          id: "wf-import-btn",
          icon: "upload",
          label: "Import JSON",
          disabled: !canEdit || isSealed,
          title: isSealed ? sealedTitle : (!canEdit ? "Unlock or switch to an editable workflow to import JSON." : "Import workflow JSON"),
          onClick: () => { fileInput?.click(); }
        }));
        menu.appendChild(buildMenuItem({
          id: "wf-export-btn",
          icon: "download",
          label: "Export JSON",
          disabled: false,
          title: "Export workflow JSON",
          onClick: () => { exportWorkflowJson(wf); }
        }));
        if (wf.is_template) {
          menu.appendChild(buildMenuItem({
            id: "wf-clone-tpl-btn",
            icon: "copy",
            label: "Clone Template",
            disabled: isSealed,
            title: isSealed ? sealedTitle : "Clone template to personal workflows",
            onClick: () => { void cloneToPersonalWorkflow(); }
          }));
        }
        if (isForeignPersonalWorkflow(wf, client?.principalId)) {
          menu.appendChild(buildMenuItem({
            id: "wf-save-copy-btn",
            icon: "copy",
            label: "Save Copy to My Workflows",
            disabled: isSealed,
            title: isSealed ? sealedTitle : "Save a personal copy of this workflow",
            onClick: () => { void cloneToPersonalWorkflow(); }
          }));
        }
        document.body.appendChild(menu);
        activeMoreMenuEl = menu;
        moreBtn.setAttribute("aria-expanded", "true");

        const rect = typeof moreBtn.getBoundingClientRect === "function"
          ? moreBtn.getBoundingClientRect()
          : { left: 100, right: 132, top: 60, bottom: 88 };
        const vw = (typeof window !== "undefined" && window.innerWidth) || 1280;
        const vh = (typeof window !== "undefined" && window.innerHeight) || 800;
        const menuW = Math.min(Math.max(menu.offsetWidth || 200, 196), vw - 16);
        const menuH = Math.min(menu.offsetHeight || 160, vh - 16);
        const left = Math.max(8, Math.min((rect.right || rect.left) - menuW, vw - menuW - 8));
        let top = (rect.bottom || 88) + 4;
        if (top + menuH > vh - 8 && (rect.top || 0) > menuH + 12) {
          top = Math.max(8, rect.top - menuH - 4);
        }
        top = Math.max(8, Math.min(top, vh - menuH - 8));
        menu.style.left = `${Math.round(left)}px`;
        menu.style.top = `${Math.round(top)}px`;

        const onDocClick = (clickEv) => {
          const t = clickEv?.target;
          if (t && (menu.contains(t) || moreBtn.contains(t))) return;
          closeMoreMenu();
        };
        const onDocKey = (keyEv) => {
          if (keyEv?.key === "Escape") closeMoreMenu();
        };
        const onWinResize = () => closeMoreMenu();
        const onWinScroll = (scrollEv) => {
          const t = scrollEv?.target;
          if (t && menu.contains && menu.contains(t)) return;
          closeMoreMenu();
        };
        document.addEventListener("click", onDocClick);
        document.addEventListener("keydown", onDocKey);
        if (typeof window !== "undefined") {
          window.addEventListener("resize", onWinResize);
          window.addEventListener("scroll", onWinScroll, true);
        }
        activeMoreMenuCleanup = () => {
          document.removeEventListener("click", onDocClick);
          document.removeEventListener("keydown", onDocKey);
          if (typeof window !== "undefined") {
            window.removeEventListener("resize", onWinResize);
            window.removeEventListener("scroll", onWinScroll, true);
          }
        };
      });
    }

    fileInput?.addEventListener("change", () => {
      const f = fileInput.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          importWorkflowJsonObject(
            wf,
            JSON.parse(String(reader.result || "{}"))
          );
        } catch (err) {
          uiToast("Failed parsing JSON file: " + err.message, "error");
        }
      };
      reader.readAsText(f);
    });

    const resolveCleanBaseline = () => {
      const origCp = wf._original_class_path || wf._server_class_path || wf.class_path;
      const srv = bus.sharedState?.workflowServerSnapshots?.[origCp] || wf._cleanSnapshot || wf._original || wf;
      return cloneWorkflowSnapshot(srv, null, { authoritativeSnapshot: true });
    };

    const switchToSavedDraft = () => {
      const baseClean = resolveCleanBaseline();
      const origCp = baseClean.class_path || wf._original_class_path || wf._server_class_path || wf.class_path;
      const dKey = getDraftStorageKey(origCp);
      const raw = localStorage.getItem(dKey) || (wf.class_path !== origCp ? localStorage.getItem(getDraftStorageKey(wf.class_path)) : null);
      if (!raw) return;
      try {
        const d = JSON.parse(raw);
        const nextWf = cloneWorkflowSnapshot(d, baseClean);
        nextWf._original_class_path = origCp;
        nextWf._server_class_path = origCp;
        nextWf._cleanSnapshot = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        nextWf._original = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        nextWf._liveSteps = JSON.parse(JSON.stringify(baseClean.steps_json || []));
        nextWf._draftBaseVersion = d.base_version || wf.version_num || 1;
        nextWf._hasDraft = true;
        nextWf._isHistoricalPreview = false;
        nextWf._viewingVersion = null;
        bus.emit("workflow:dirty_changed", nextWf);
        bus.setState("activeWorkflow", nextWf);
      } catch (_) {}
    };

    container.querySelector("#wf-cached-draft-chip")?.addEventListener("click", () => {
      switchToSavedDraft();
    });

    container.querySelector("#wf-version-select")?.addEventListener("change", async (e) => {
      const val = e.target.value;
      if (val === "draft") {
        switchToSavedDraft();
        return;
      }
      if (val.startsWith("ver:")) {
        const verNum = Number(val.slice(4));
        const baseClean = resolveCleanBaseline();
        const origCp = baseClean.class_path || wf._original_class_path || wf._server_class_path || wf.class_path;
        const revKey = origCp || wf.workflow_id || wf.class_path;
        const revs = revisionsCache.get(revKey) || [];
        const headVer = revs.length ? revs[0].version_num : (wf.version_num || 1);

        let snap = null;
        try {
          const resp = await client.call("workflow/studio/get_revision", {
            target_id: revKey,
            version_num: String(verNum)
          });
          const data = client.unwrapResult(resp) || {};
          const revList = Array.isArray(data.revisions) ? data.revisions : [];
          const rev = revList[0] || data.revision || null;
          if (rev && rev.snapshot_json) {
            snap = (typeof rev.snapshot_json === "string") ? JSON.parse(rev.snapshot_json) : rev.snapshot_json;
          }
        } catch (_) {}

        const isHead = Number(verNum) === Number(headVer);
        if (isHead && (!snap || (!snap.workflow_id && !snap.node_id && !snap.class_path))) {
          snap = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        }

        if (!snap || (!snap.workflow_id && !snap.node_id && !snap.class_path)) {
          uiToast("Could not load revision v" + verNum, "error");
          render();
          return;
        }

        const nextWf = isHead
          ? cloneWorkflowSnapshot(baseClean, snap, { authoritativeSnapshot: true })
          : cloneWorkflowSnapshot(snap, baseClean, { authoritativeSnapshot: true });
        nextWf.version_num = verNum;
        nextWf._original_class_path = origCp;
        nextWf._server_class_path = origCp;
        nextWf._cleanSnapshot = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        nextWf._original = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        nextWf._liveSteps = JSON.parse(JSON.stringify(baseClean.steps_json || []));
        const hasStoredDraft = Boolean(localStorage.getItem(getDraftStorageKey(origCp)));
        nextWf._viewingVersion = isHead ? null : verNum;
        nextWf._isHistoricalPreview = !isHead || hasStoredDraft;
        nextWf._hasDraft = false;
        bus.setState("activeWorkflow", nextWf);
        bus.emit("workflow:version_switched", nextWf);
      }
    });

    container.querySelector("#wf-return-draft-btn")?.addEventListener("click", () => {
      switchToSavedDraft();
    });

    container.querySelector("#wf-branch-draft-btn")?.addEventListener("click", async () => {
      const viewVer = wf._viewingVersion || wf.version_num || 1;
      const dKey = getDraftStorageKey(wf._original_class_path || wf._server_class_path || wf.class_path);
      const existingRaw = localStorage.getItem(dKey);
      if (existingRaw) {
        let oldBase = 1;
        try { oldBase = JSON.parse(existingRaw).base_version || 1; } catch (_) {}
        if (!(await uiConfirm({
          title: "Replace Existing Unsaved Draft?",
          message: `Start a new draft from v${viewVer}? This will replace your existing unsaved draft from v${oldBase}.`,
          confirmLabel: "Replace Draft",
          danger: true
        }))) {
          return;
        }
      }
      wf._draftBaseVersion = viewVer;
      wf._isHistoricalPreview = false;
      wf._viewingVersion = null;
      markWorkflowDirty(wf, bus);
      bus.setState("activeWorkflow", { ...wf });
    });

    container.querySelector("#wf-restore-ver-btn")?.addEventListener("click", async () => {
      const viewVer = wf._viewingVersion;
      if (!viewVer) return;
      if (!(await uiConfirm({
        title: "Restore Revision as Latest",
        message: `Restore ${wf.class_path} to v${viewVer} as the new Latest version in PostgreSQL?`,
        confirmLabel: "Restore Revision"
      }))) return;
      const origCp = wf._original_class_path || wf._server_class_path || wf.class_path;
      const revKey = wf._original_class_path || wf._server_class_path || wf.workflow_id || wf.class_path;
      try {
        const resp = await client.call("workflow/studio/restore_revision", {
          target_id: revKey,
          version_num: String(viewVer)
        });
        const out = unwrapClientOrThrow(client, resp);
        const restoredRow = (Array.isArray(out.restored_rows) && out.restored_rows[0]) || out.restored || {};
        if (!restoredRow || !restoredRow.version_num) {
          throw new Error("Restore revision returned no restored row.");
        }
        revisionsCache.delete(revKey);
        localStorage.removeItem(getDraftStorageKey(origCp));
        localStorage.removeItem(getDraftStorageKey(wf.class_path));
        if (wf._server_class_path) localStorage.removeItem(getDraftStorageKey(wf._server_class_path));
        const baseClean = cloneWorkflowSnapshot(restoredRow, resolveCleanBaseline(), { authoritativeSnapshot: true });
        baseClean._original_class_path = baseClean.class_path || origCp;
        baseClean._server_class_path = baseClean.class_path || origCp;
        baseClean._cleanSnapshot = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        baseClean._original = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        baseClean._liveSteps = JSON.parse(JSON.stringify(baseClean.steps_json || []));
        baseClean._hasDraft = false;
        baseClean._isHistoricalPreview = false;
        baseClean._viewingVersion = null;
        if (!bus.sharedState) bus.sharedState = {};
        if (!bus.sharedState.workflowServerSnapshots) bus.sharedState.workflowServerSnapshots = {};
        bus.sharedState.workflowServerSnapshots[baseClean.class_path] = cloneWorkflowSnapshot(baseClean, null, { authoritativeSnapshot: true });
        await ensureRevisionsLoaded(baseClean);
        bus.emit("workflow:dirty_changed", baseClean);
        bus.setState("activeWorkflow", baseClean);
        bus.emit("workflow:catalog:refresh");
        showPortalToast(`Restored ${wf.class_path} to v${viewVer}.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed to restore revision", true);
      }
    });

    container.querySelector("#wf-discard-draft-btn")?.addEventListener("click", async () => {
      const origCp = wf._original_class_path || wf._server_class_path || wf.class_path;
      if (!(await uiConfirm({
        title: "Discard Draft Changes",
        message: `Discard unsaved draft changes to ${origCp}?`,
        confirmLabel: "Discard",
        danger: true
      }))) {
        return;
      }
      localStorage.removeItem(getDraftStorageKey(origCp));
      localStorage.removeItem(getDraftStorageKey(wf.class_path));
      if (wf._server_class_path) {
        localStorage.removeItem(getDraftStorageKey(wf._server_class_path));
      }
      const cleanBase = resolveCleanBaseline();
      const nextWf = cloneWorkflowSnapshot(cleanBase, null, { authoritativeSnapshot: true });
      nextWf._original_class_path = origCp;
      nextWf._server_class_path = origCp;
      nextWf._cleanSnapshot = cloneWorkflowSnapshot(cleanBase, null, { authoritativeSnapshot: true });
      nextWf._original = cloneWorkflowSnapshot(cleanBase, null, { authoritativeSnapshot: true });
      nextWf._liveSteps = JSON.parse(JSON.stringify(cleanBase.steps_json || []));
      nextWf._hasDraft = false;
      nextWf._isHistoricalPreview = false;
      nextWf._viewingVersion = null;
      bus.emit("workflow:dirty_changed", nextWf);
      bus.setState("activeWorkflow", nextWf);
    });

    container.querySelector("#wf-run-now-btn")?.addEventListener("click", async () => {
      const surfCheck = canInvokeWorkflowOnSurface(wf, client?.surface || "edge");
      if (!surfCheck.allowed) {
        showPortalToast(surfCheck.reason, true);
        return;
      }
      const defaultCtx = buildTestRunDefaultContext(wf.input_schema);
      const rawPayload = await uiPrompt({
        title: `Run Workflow: ${wf.class_path}`,
        message: "JSON context payload:",
        defaultValue: JSON.stringify(defaultCtx, null, 2),
        multiline: true,
        rows: 7,
        confirmLabel: "▶ Execute"
      });
      if (rawPayload === null) return;
      let parsed = {};
      try {
        parsed = JSON.parse(rawPayload || "{}");
      } catch (e) {
        uiToast("Invalid JSON: " + e.message, "error");
        return;
      }
      const resp = await client.call(
        wf.class_path.replace(/\./g, "/"),
        parsed
      );
      bus.emit("runs:refresh");
      const outStr = JSON.stringify(resp?.result || resp, null, 2).slice(
        0,
        2400
      );
      await uiAlert({
        title: `Execution Result (${resp?.status || "unknown"})`,
        message: outStr,
        copyValue: outStr
      });
    });

    container.querySelector("#wf-save-btn")?.addEventListener("click", async () => {
      const oldCp = wf._original_class_path || wf._server_class_path || wf.class_path;
      const effTier = deriveWorkflowTier(wf.steps_json || wf.steps, wf.class_path).tier;
      wf.tier = effTier;
      try {
        const resp = await client.call("workflow/studio/save", {
          workflow_id:
            wf.workflow_id || `wf_${wf.class_path.replace(/\./g, "_")}`,
          old_class_path: oldCp,
          class_path: wf.class_path,
          tier: effTier,
          name: wf.name || wf.class_path,
          description: wf.description || "",
          steps_json_str: JSON.stringify(wf.steps_json || []),
          allowed_surfaces: wf.allowed_surfaces || ["edge", "http", "uds"],
          event_channel: wf.event_channel || "",
          cron_expression: wf.cron_expression || "",
          input_schema_str: JSON.stringify(wf.input_schema || {}),
          output_schema_str: JSON.stringify(wf.output_schema || {}),
          enabled: String(wf.enabled !== false),
          ai_invokable: String(wf.ai_invokable !== false),
          is_locked: String(Boolean(wf.is_locked)),
          aliases: wf.aliases || [],
          tags: Array.isArray(wf.tags) ? wf.tags : [],
          is_template:
            (effTier === "composite" || client.role === "admin") ? String(Boolean(wf.is_template)) : "false",
          ...(wf.default_role ? { default_role: wf.default_role } : {})
        });
        const savedOut = unwrapClientOrThrow(client, resp);
        localStorage.removeItem(getDraftStorageKey(oldCp));
        localStorage.removeItem(getDraftStorageKey(wf.class_path));
        if (wf._server_class_path) {
          localStorage.removeItem(getDraftStorageKey(wf._server_class_path));
        }
        if (wf._original_class_path) {
          localStorage.removeItem(getDraftStorageKey(wf._original_class_path));
        }
        if (savedOut && savedOut.workflow && savedOut.workflow.version_num) {
          wf.version_num = savedOut.workflow.version_num;
        }
        revisionsCache.delete(wf.workflow_id || oldCp);
        revisionsCache.delete(wf.workflow_id || wf.class_path);
        wf._server_class_path = wf.class_path;
        wf._original_class_path = wf.class_path;
        const freshClean = cloneWorkflowSnapshot(wf);
        wf._cleanSnapshot = cloneWorkflowSnapshot(freshClean);
        wf._original = cloneWorkflowSnapshot(freshClean);
        if (!bus.sharedState) bus.sharedState = {};
        if (!bus.sharedState.workflowServerSnapshots) bus.sharedState.workflowServerSnapshots = {};
        if (oldCp && oldCp !== wf.class_path) delete bus.sharedState.workflowServerSnapshots[oldCp];
        bus.sharedState.workflowServerSnapshots[wf.class_path] = cloneWorkflowSnapshot(freshClean);
        wf._hasDraft = false;
        wf._isHistoricalPreview = false;
        wf._viewingVersion = null;
        wf._draftBaseVersion = wf.version_num || 1;
        wf._liveSteps = JSON.parse(JSON.stringify(freshClean.steps_json || []));
        bus.emit("workflow:dirty_changed", wf);
        bus.emit("workflow:catalog:refresh");
        showPortalToast(`Saved workflow '${wf.class_path}'.`);
        render();
      } catch (err) {
        showPortalToast(err?.message || "Failed saving workflow", true);
      }
    });
  }

  return {
    mount(el) {
      container = el;
      canvasBusUnsubs = [
        bus.on("state:activeWorkflow", render),
        bus.on("state:activeStepId", render),
        bus.on("state:activeRunTrace", render),
        bus.on("workflow:dirty_changed", () => {
          if (bus.getState("activeWorkflow")) render();
        }),
        bus.on("pack:tampered", () => {
          if (container && bus.getState("activeWorkflow")) render();
        }),
        bus.on("workflow:delete_step", (stepId) => {
          const wf = bus.getState("activeWorkflow");
          if (wf) deleteStepById(wf, stepId);
        })
      ];
      canvasWindowKeyHandler = (e) => {
        const tag = document.activeElement?.tagName;
        if (!container || ["INPUT", "TEXTAREA", "SELECT"].includes(tag)) {
          return;
        }
        const wf = bus.getState("activeWorkflow");
        if (!wf || wf.is_locked || isPackNodeSealed(wf)) return;
        if (e.key === "Delete" && selectedEdge) {
          e.preventDefault();
          disconnectEdge(wf, selectedEdge);
        } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
          e.preventDefault();
          if (e.shiftKey) performRedo(wf);
          else performUndo(wf);
        } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") {
          e.preventDefault();
          performRedo(wf);
        }
      };
      window.addEventListener("click", closeContextMenu);
      window.addEventListener("keydown", canvasWindowKeyHandler);
      render();
    },
    unmount() {
      closeContextMenu();
      closeMoreMenu();
      while (canvasBusUnsubs.length) {
        try { canvasBusUnsubs.pop()(); } catch (_) {}
      }
      if (typeof window !== "undefined") {
        window.removeEventListener("click", closeContextMenu);
        if (canvasWindowKeyHandler) {
          window.removeEventListener("keydown", canvasWindowKeyHandler);
          canvasWindowKeyHandler = null;
        }
      }
      container = null;
    }
  };
}

export function canInvokeWorkflowOnSurface(wf, activeSurface) {
  const rawAllowed = Array.isArray(wf?.allowed_surfaces)
    ? wf.allowed_surfaces
    : (typeof wf?.allowed_surfaces === "string"
      ? wf.allowed_surfaces.split(",")
      : []);
  const allowedSurfaces = rawAllowed
    .map(s => String(s || "").trim().toLowerCase())
    .filter(Boolean);
  const effSurface = String(activeSurface || "").trim().toLowerCase();
  if (!effSurface || allowedSurfaces.length === 0) {
    return {
      allowed: false,
      allowedSurfaces,
      reason: allowedSurfaces.length
        ? `Not callable from unknown surface (allowed: ${allowedSurfaces.join(", ")}). Internal, bus, and cron workflows cannot be invoked directly from the browser.`
        : "No allowed surfaces declared on this workflow. Internal, bus, and cron workflows cannot be invoked directly from the browser."
    };
  }
  const allowed = allowedSurfaces.includes(effSurface);
  return {
    allowed,
    allowedSurfaces,
    reason: allowed
      ? ""
      : `Not callable from this surface (allowed: ${allowedSurfaces.join(", ")}). Internal, bus, and cron workflows cannot be invoked directly from the browser.`
  };
}

export function buildTestRunDefaultContext(inputSchema) {
  const { properties } = unwrapSchemaProperties(inputSchema);
  const defaultCtx = {};
  for (const k of Object.keys(properties || {})) defaultCtx[k] = "";
  return defaultCtx;
}

export function computeFailedCountsFromRuns(runsList) {
  const counts = new Map();
  if (!Array.isArray(runsList)) return counts;
  for (const r of runsList) {
    if (!r || typeof r !== "object") continue;
    const row = r.run_data || r;
    if (row.status === "failed" || row.status === "error" || Boolean(row.error_message)) {
      const cp = String(row.class_path || "").trim();
      const wfId = String(row.workflow_id || "").trim();
      if (cp) counts.set(cp, (counts.get(cp) || 0) + 1);
      if (wfId && wfId !== cp) counts.set(wfId, (counts.get(wfId) || 0) + 1);
    }
  }
  return counts;
}
