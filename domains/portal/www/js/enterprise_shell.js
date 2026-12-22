// SPDX-License-Identifier: Apache-2.0
// FlockV Enterprise Business Portal Shell & Catalog-Driven Capability Router
// Pure DOM element construction with createElementNS SVGs.

import { hasCapability, getClientErrorBuffer } from "./crypto_edge.js?v=1796500057";
import { createSvgIcon } from "./svg_icons.js?v=1796500057";

export const PAGE_DESCRIPTIONS = Object.freeze({
  rooms: "Real-time rooms, direct messages, persona turns, and collaborative artifacts.",
  files: "Personal storage and shared room artifact repositories.",
  tracker: "Bug reports (INC) and feature requests (FEAT) with diagnosis context and build links.",
  approvals: "Human-in-the-loop (HITL) approval gates waiting for administrator decision.",
  workflows: "Visual DAG editor for composing, validating, and testing declarative workflows.",
  runs: "Execution audit log, step traces, and status history for workflow runs.",
  sdlc: "Autonomous workflow synthesis jobs, spec drafts, and verifier reports.",
  data_explorer: "Query entity schemas, structured records, semantic vectors, and graph edges.",
  reports: "Declarative operational reports, pure-SVG charts, and CSV/JSON/print exports across Core and installed packs.",
  class_explorer: "Inspect and manage catalog nodes, classes, settings, modes, and inheritance.",
  personas: "Human users, AI personas, roles, external IDs, and persona cadence traits.",
  workpools: "Named routing pools that group text-generation engines with failover policies.",
  profiles: "Reusable model parameters, prompt budgets, and sampling presets bound to engines.",
  engines: "Local GPU/CPU and external Cloud API inference engine deployments.",
  skills: "Reusable system instructions attached to personas, rooms, or workflows.",
  simulator: "Dry-run prompt assembly, token budget breakdown, and CBAC tool visibility.",
  roles: "Role definitions, capability stems, token quotas, and HITL approval rules.",
  packages: "Export, preview, import, and manage deterministic v2 bundles and sealed packs.",
  ui_modules: "Globally enable or disable Portal UI modules regardless of role capabilities.",
  topology: "Live 3-tier swimlane view of core substrates, gateways, and active workers.",
  hosts: "Hypervisor container lifecycle controls (start, stop, restart, spawn, destroy).",
  logs: "Live DCG workflow execution stream and container runtime stdout/stderr logs."
});

export function resolvePageDescription(page) {
  if (!page || typeof page !== "object") return "";
  const id = String(page.id || "").trim();
  const labelLow = String(page.label || "").trim().toLowerCase();
  const candidates = [];
  if (typeof page.description === "string") candidates.push(page.description);
  if (Array.isArray(page.modules)) {
    const primary = page.modules.find((m) => m && m.role === "primary") || page.modules[0];
    if (primary && typeof primary.description === "string") candidates.push(primary.description);
  }
  for (const raw of candidates) {
    const clean = raw.replace(/\s+/g, " ").trim();
    if (!clean) continue;
    if (clean.toLowerCase() === labelLow) continue;
    if (clean.length <= 160) return clean;
  }
  return PAGE_DESCRIPTIONS[id] || "";
}

const PACK_SCRIPT_URL_RE = /^\/packs\/[a-z0-9][a-z0-9._-]{1,63}\/[a-zA-Z0-9._/-]+\.js(?:[?]v=[a-zA-Z0-9._-]+)?$/;

/**
 * Strictly validates that an extension pack UI script URL is a same-origin `.js`
 * asset under `/packs/<pack_id>/` without path traversal or external origins.
 */
export function validatePackScriptUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s || !PACK_SCRIPT_URL_RE.test(s)) return null;
  if (s.includes("..") || s.includes("//") || s.includes("\\")) return null;
  return s;
}

const COLLAPSED_SECTIONS_STORAGE_KEY = "flock_ent_collapsed_sections";

const STICKY_SCALAR_KEYS = [
  "activeRoomId",
  "activeWorkflowClassPath",
  "activeStepId",
  "wfExpandedFolders",
  "activeIdentityId",
  "activeRoleId",
  "activeCognitiveProfileId",
  "activeWorkpoolId",
  "activeSkillId",
  "activeClassPath",
  "classExplorerMode",
  "classExplorerExpanded",
  "classExplorerExpandedKinds",
  "activeArtifactId",
  "feActiveScope",
  "activeArtifactScope",
  "feExpandedFolders",
  "activeRoomArtifactId",
  "wingmanActiveSanctuaryId",
  "wfInspectorTab",
  "wfDirScope",
  "runMonWindowMins",
  "runMonStatusFilter",
  "runMonHidePolling",
  "roleEditorTab",
  "systemLogsTab",
  "activeTrackerTicket"
];

function parseNavMeta(rawNav) {
  if (!rawNav) return null;
  if (typeof rawNav === "string") {
    try {
      const parsed = JSON.parse(rawNav);
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
    } catch (_) {
      return null;
    }
  }
  return typeof rawNav === "object" && !Array.isArray(rawNav) ? rawNav : null;
}

function titleCaseWord(slug) {
  const clean = String(slug || "").trim().replace(/[_-]+/g, " ");
  if (!clean) return "Applications";
  return clean.replace(/\b\w/g, (c) => c.toUpperCase());
}

/**
 * Pure catalog-driven RBAC navigation builder.
 * Groups enabled, capability-authorized `ui_modules` by `data.nav`, prunes empty pages/sections,
 * and auto-registers extension/commercial-pack modules without `data.nav` under Apps / Domain.
 */
const _SAFE_PORTAL_HOST_RE = /^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*|\[[0-9a-fA-F:]+\])$/;
const _SAFE_ICON_NAME_RE = /^[a-z0-9][a-z0-9-]{0,31}$/;

export function isLocalOrPrivateHostname(hostname) {
  let h = String(hostname || "").trim().toLowerCase();
  if (!h) return false;
  if (h.startsWith("[") && h.endsWith("]")) {
    h = h.slice(1, -1);
  }
  const zoneIdx = h.indexOf("%");
  if (zoneIdx !== -1) {
    h = h.slice(0, zoneIdx);
  }
  if (!h) return false;

  if (h === "localhost") return true;
  if (h.endsWith(".local") && h.length > 6 && !h.startsWith(".")) return true;

  if (/^(?:\d{1,3}\.){3}\d{1,3}$/.test(h)) {
    const octs = h.split(".").map((part) => Number(part));
    if (octs.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return false;
    if (octs[0] === 127) return true;
    if (octs[0] === 10) return true;
    if (octs[0] === 192 && octs[1] === 168) return true;
    if (octs[0] === 172 && octs[1] >= 16 && octs[1] <= 31) return true;
    return false;
  }

  if (h.includes(":") && /^[0-9a-f:]+$/.test(h)) {
    if (h === "::1") return true;
    const expandedCheck = h.split(":");
    if (expandedCheck.length === 8 && expandedCheck.slice(0, 7).every((g) => /^0{1,4}$/.test(g)) && /^0{0,3}1$/.test(expandedCheck[7])) {
      return true;
    }
    if (/^f[cd][0-9a-f]{2}:/.test(h)) return true;
    if (/^fe[89ab][0-9a-f]:/.test(h)) return true;
    return false;
  }

  return false;
}

export function resolveAccessiblePortals(workerPortals = [], capabilities = [], locationObj = null) {
  const rows = Array.isArray(workerPortals) ? workerPortals : [];
  const caps = Array.isArray(capabilities) ? capabilities : [];
  const hasWildcard = caps.includes("*");
  const curHostRaw = String(locationObj?.hostname || "").trim();
  const curHost = curHostRaw && _SAFE_PORTAL_HOST_RE.test(curHostRaw) ? curHostRaw : "localhost";
  const hostIsLocal = isLocalOrPrivateHostname(curHost);

  const out = [];
  for (const w of rows) {
    if (!w || typeof w !== "object") continue;
    const cp = String(w.class_path || "").trim();
    if (!cp || cp === "http.portal") continue;
    const domain = String(w.domain || cp.split(".")[0] || "").trim().toLowerCase();
    const allowed = Array.isArray(w.allowed_class_paths)
      ? w.allowed_class_paths.map((x) => String(x || "").trim()).filter(Boolean)
      : [];

    let visible = hasWildcard;
    if (!visible && allowed.length > 0) {
      for (const pat of allowed) {
        if (pat === "*" || hasCapability(caps, pat) || hasCapability(caps, `workflow.${pat}`)) {
          visible = true;
          break;
        }
      }
      if (!visible && domain && hasCapability(caps, `${domain}.*`)) {
        visible = true;
      }
    }
    if (!visible) continue;

    const zone = String(w.zone || "wan").trim().toLowerCase() === "lan" ? "lan" : "wan";
    if (zone === "lan" && !hostIsLocal) continue;
    const pubHostRaw = String(w.public_host || "").trim();
    if (pubHostRaw && (/\s|[@/?#\\]/.test(pubHostRaw) || !_SAFE_PORTAL_HOST_RE.test(pubHostRaw))) {
      continue;
    }
    const tlsEnabled = w.tls_enabled === true;
    const caddyEnabled = w.caddy_enabled === true;
    const portOffset = Number.isFinite(Number(w.port_offset)) ? Number(w.port_offset) : 0;
    const baseHttpPort = Number.isFinite(Number(w.port)) ? Number(w.port) : 0;
    const baseTlsPort = Number.isFinite(Number(w.tls_port)) ? Number(w.tls_port) : 0;
    const caddyHttpsPort = Number.isFinite(Number(w.caddy_https_port)) && Number(w.caddy_https_port) > 0
      ? Number(w.caddy_https_port)
      : 443;

    let scheme = "https";
    let host = curHost;
    let effPort = 0;

    if (zone === "wan" && caddyEnabled && pubHostRaw) {
      scheme = "https";
      host = pubHostRaw;
      effPort = caddyHttpsPort + portOffset;
    } else {
      scheme = tlsEnabled ? "https" : "http";
      const basePort = tlsEnabled ? baseTlsPort : baseHttpPort;
      if (basePort <= 0) continue;
      host = pubHostRaw || curHost;
      effPort = basePort + portOffset;
    }

    if (!Number.isInteger(effPort) || effPort < 1 || effPort > 65535) continue;
    const defaultPort = scheme === "https" ? 443 : 80;
    const candidate = effPort === defaultPort
      ? `${scheme}://${host}`
      : `${scheme}://${host}:${effPort}`;

    let safeUrl = "";
    try {
      const parsed = new URL(candidate);
      if (parsed.protocol !== "https:" && parsed.protocol !== "http:") continue;
      if (parsed.username || parsed.password) continue;
      safeUrl = parsed.origin;
    } catch (_) {
      continue;
    }

    const explicitIcon = String(w.portal_icon || "").trim().toLowerCase();
    let icon = "globe";
    if (explicitIcon && _SAFE_ICON_NAME_RE.test(explicitIcon)) {
      icon = explicitIcon;
    } else if (domain === "household") {
      icon = "home";
    } else if (domain === "legislation") {
      icon = "landmark";
    } else if (domain === "news") {
      icon = "newspaper";
    }

    const fullTitle = String(w.title || cp);
    const explicitLabel = String(w.portal_label || "").trim();
    const derivedLabel = fullTitle
      .replace(/^FlockV\s+/i, "")
      .replace(/\s+(?:Micro-UI\s+Gateway|Public\s+Portal|Reader|Gateway)$/i, "")
      .trim();

    out.push({
      class_path: cp,
      domain,
      title: fullTitle,
      label: explicitLabel || derivedLabel || fullTitle,
      description: String(w.description || ""),
      zone,
      icon,
      url: safeUrl,
    });
  }
  return out;
}

export function buildNavigationTree(uiModules = [], capabilities = [], domains = []) {
  const mods = Array.isArray(uiModules) ? uiModules : [];
  const caps = Array.isArray(capabilities) ? capabilities : [];
  const domMap = new Map();
  if (Array.isArray(domains)) {
    for (const d of domains) {
      if (d && (d.domain || d.class_path)) {
        const key = String(d.domain || d.class_path).trim().toLowerCase();
        domMap.set(key, d);
      }
    }
  }

  const sectionsMap = new Map();
  const pageMap = new Map();
  const globalDrawers = [];

  for (const mod of mods) {
    if (!mod || mod.enabled === false) continue;
    if (!hasCapability(caps, mod.required_cap)) continue;

    const cp = String(mod.class_path || "").trim();
    if (!cp) continue;
    const nav = parseNavMeta(mod.nav);
    const modDomain = String(mod.domain || cp.split(".")[1] || "apps").trim().toLowerCase();
    const domMeta = domMap.get(modDomain);

    let sectionId;
    let sectionLabel;
    let sectionOrder;
    let pageId;
    let pageLabel;
    let pageIcon;
    let pageOrder;
    let layout;
    let role;
    let drawerLabel;
    let drawerIcon;

    if (nav && nav.section && nav.page) {
      sectionId = String(nav.section).trim();
      sectionLabel = String(nav.section_label || titleCaseWord(sectionId)).trim();
      sectionOrder = Number.isFinite(Number(nav.section_order)) ? Number(nav.section_order) : 45;
      pageId = String(nav.page).trim();
      pageLabel = String(nav.page_label || mod.title || titleCaseWord(pageId)).trim();
      pageIcon = String(nav.page_icon || "box").trim();
      pageOrder = Number.isFinite(Number(nav.page_order))
        ? Number(nav.page_order)
        : (Number.isFinite(Number(mod.order_idx)) ? Number(mod.order_idx) : 500);
      layout = String(nav.layout || "single").trim();
      role = String(nav.role || "primary").trim();
      drawerLabel = String(nav.drawer_label || mod.title || cp).trim();
      drawerIcon = String(nav.drawer_icon || pageIcon || "box").trim();
    } else {
      sectionId = modDomain && domMeta ? `domain_${modDomain}` : "apps";
      sectionLabel = modDomain && domMeta && domMeta.title
        ? String(domMeta.title)
        : "Applications";
      sectionOrder = 45;
      pageId = `auto_${cp.replace(/[^a-zA-Z0-9]+/g, "_").replace(/^_+|_+$/g, "").toLowerCase()}`;
      pageLabel = String(mod.title || cp).trim();
      pageIcon = "box";
      pageOrder = Number.isFinite(Number(mod.order_idx)) ? Number(mod.order_idx) : 500;
      layout = "single";
      role = "primary";
      drawerLabel = pageLabel;
      drawerIcon = "box";
    }

    const modEntry = {
      ...mod,
      class_path: cp,
      order_idx: Number.isFinite(Number(mod.order_idx)) ? Number(mod.order_idx) : 500,
      role,
      drawerLabel,
      drawerIcon
    };

    if (role === "global_drawer" || cp === "ui.room.wingman") {
      globalDrawers.push(modEntry);
      continue;
    }

    if (!sectionsMap.has(sectionId)) {
      sectionsMap.set(sectionId, {
        id: sectionId,
        label: sectionLabel,
        order: sectionOrder,
        pages: []
      });
    }
    const sec = sectionsMap.get(sectionId);
    if (!pageMap.has(pageId)) {
      const pageObj = {
        id: pageId,
        sectionId,
        sectionLabel,
        label: pageLabel,
        icon: pageIcon,
        order: pageOrder,
        layout,
        modules: [],
        drawers: []
      };
      pageMap.set(pageId, pageObj);
      sec.pages.push(pageObj);
    }

    const page = pageMap.get(pageId);
    if (role === "drawer") {
      page.drawers.push(modEntry);
    } else {
      page.modules.push(modEntry);
    }
  }

  const sections = [];
  for (const sec of sectionsMap.values()) {
    const validPages = [];
    for (const p of sec.pages) {
      p.modules.sort((a, b) => (a.order_idx - b.order_idx) || a.class_path.localeCompare(b.class_path));
      p.drawers.sort((a, b) => (a.order_idx - b.order_idx) || a.class_path.localeCompare(b.class_path));
      if (p.modules.length === 0 && p.drawers.length > 0) {
        p.modules.push(p.drawers.shift());
      }
      if (p.modules.length > 0) {
        validPages.push(p);
      } else {
        pageMap.delete(p.id);
      }
    }
    if (validPages.length > 0) {
      validPages.sort((a, b) => (a.order - b.order) || a.label.localeCompare(b.label));
      sec.pages = validPages;
      sections.push(sec);
    }
  }

  sections.sort((a, b) => (a.order - b.order) || a.label.localeCompare(b.label));
  globalDrawers.sort((a, b) => (a.order_idx - b.order_idx) || a.class_path.localeCompare(b.class_path));
  return { sections, pageMap, globalDrawers };
}

export class EnterpriseShellManager {
  constructor({
    client,
    bus,
    shellEl,
    navEl,
    stageEl,
    pageTitleEl,
    pageSectionEl,
    pageActionsEl,
    drawerBackdropEl,
    drawerEl,
    drawerTitleEl,
    drawerBodyEl,
    drawerCloseBtn,
    wingmanBtnEl = null,
    wingmanDrawerEl = null,
    wingmanTitleEl = null,
    wingmanBodyEl = null,
    wingmanCloseBtn = null,
    mobileMenuBtnEl = null,
    sidebarBackdropEl = null,
    mobileApprovalsBtnEl = null,
    packImporter = null
  }) {
    this.client = client;
    this.bus = bus;
    this.shellEl = shellEl;
    this.navEl = navEl;
    this.stageEl = stageEl;
    this.pageTitleEl = pageTitleEl;
    this.pageSectionEl = pageSectionEl;
    this.pageActionsEl = pageActionsEl;
    this.pageInfoEl = (typeof document !== "undefined" && typeof document.getElementById === "function")
      ? document.getElementById("ent-page-info")
      : null;
    this.pageInfoIconEl = (typeof document !== "undefined" && typeof document.getElementById === "function")
      ? document.getElementById("ent-page-info-icon")
      : null;
    this.pageInfoTipEl = (typeof document !== "undefined" && typeof document.getElementById === "function")
      ? document.getElementById("ent-page-info-tip")
      : null;
    if (this.pageInfoIconEl && typeof createSvgIcon === "function") {
      const infoSvg = createSvgIcon("info", { size: 14 });
      if (infoSvg) this.pageInfoIconEl.replaceChildren(infoSvg);
    }
    this.drawerBackdropEl = drawerBackdropEl;
    this.drawerEl = drawerEl;
    this.drawerTitleEl = drawerTitleEl;
    this.drawerBodyEl = drawerBodyEl;
    this.drawerCloseBtn = drawerCloseBtn;
    this.wingmanBtnEl = wingmanBtnEl;
    this.wingmanDrawerEl = wingmanDrawerEl;
    this.wingmanTitleEl = wingmanTitleEl;
    this.wingmanBodyEl = wingmanBodyEl;
    this.wingmanCloseBtn = wingmanCloseBtn;
    const getById = (id) => (typeof document !== "undefined" && typeof document.getElementById === "function") ? document.getElementById(id) : null;
    this.mobileMenuBtnEl = mobileMenuBtnEl || getById("ent-mobile-menu-btn");
    this.sidebarBackdropEl = sidebarBackdropEl || getById("ent-sidebar-backdrop");
    this.mobileApprovalsBtnEl = mobileApprovalsBtnEl || getById("ent-mobile-approvals-btn");
    this.mobileSearchBtnEl = getById("ent-mobile-search-btn");

    this.registry = new Map();
    this.sections = [];
    this.pageMap = new Map();
    this.globalDrawers = [];
    this.wingmanModEntry = null;
    this.activePageId = null;
    this.openDrawerCp = null;
    this.mountedInstances = new Map();
    this.drawerInstance = null;
    this.wingmanInstance = null;
    this.wingmanOpen = false;
    this.mobileSidebarOpen = false;
    this.mobilePaneMode = "detail";
    this.mobileDetailPane = "primary";
    this._activeLayoutWrap = null;
    this._mobileDetailTabsEl = null;
    this._mobilePaneUnsubs = [];
    this._escapeKeyHandler = null;
    this._mobileBackdropHandler = null;
    this._mobileApprClickHandler = null;
    this.unreadCounts = {};
    this.pendingApprovalsCount = 0;
    this._hydratingSticky = false;
    this._stickyBound = false;
    this._titleFlashTimer = null;
    this._navSeq = 0;
    this._drawerSeq = 0;
    this._packModulePromises = new Map();
    this._packImporter = typeof packImporter === "function" ? packImporter : (u) => import(u);
    this.collapsedSections = this._loadCollapsedSections();
    this.baseDocumentTitle = (typeof document !== "undefined" && document.title) ? document.title : "FlockV";

    this._bindBusHelpers();
    this._bindDrawerChrome();
    this._initStickySync();
    this._initAlertLifecycleListeners();
  }

  _initAlertLifecycleListeners() {
    this._alertUnsubs = [];
    if (typeof window === "undefined" && typeof document === "undefined") return;
    const clearIfVisible = () => {
      if (typeof document !== "undefined" && !document.hidden) {
        this.stopTitleFlash();
      }
    };
    this._clearTitleOnActiveHandler = clearIfVisible;
    if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
      window.addEventListener("focus", clearIfVisible);
      window.addEventListener("pointerdown", clearIfVisible, { passive: true });
      window.addEventListener("keydown", clearIfVisible, { passive: true });
    }
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      document.addEventListener("visibilitychange", clearIfVisible);
    }
  }

  destroy() {
    this.stopTitleFlash();
    const fn = this._clearTitleOnActiveHandler;
    this._clearTitleOnActiveHandler = null;
    if (fn) {
      if (typeof window !== "undefined" && typeof window.removeEventListener === "function") {
        window.removeEventListener("focus", fn);
        window.removeEventListener("pointerdown", fn);
        window.removeEventListener("keydown", fn);
      }
      if (typeof document !== "undefined" && typeof document.removeEventListener === "function") {
        document.removeEventListener("visibilitychange", fn);
      }
    }
    while (this._alertUnsubs && this._alertUnsubs.length) {
      try { this._alertUnsubs.pop()(); } catch (_) {}
    }
    this._clearMobilePaneUnsubs();
    if (this._escapeKeyHandler && typeof document !== "undefined" && typeof document.removeEventListener === "function") {
      document.removeEventListener("keydown", this._escapeKeyHandler);
    }
    this._escapeKeyHandler = null;
    if (this._mobileBackdropHandler && this.sidebarBackdropEl && typeof this.sidebarBackdropEl.removeEventListener === "function") {
      this.sidebarBackdropEl.removeEventListener("click", this._mobileBackdropHandler);
    }
    this._mobileBackdropHandler = null;
    if (this._mobileApprClickHandler && this.mobileApprovalsBtnEl && typeof this.mobileApprovalsBtnEl.removeEventListener === "function") {
      this.mobileApprovalsBtnEl.removeEventListener("click", this._mobileApprClickHandler);
    }
    this._mobileApprClickHandler = null;
  }

  _clearMobilePaneUnsubs() {
    while (this._mobilePaneUnsubs && this._mobilePaneUnsubs.length) {
      try { this._mobilePaneUnsubs.pop()(); } catch (_) {}
    }
    this._activeLayoutWrap = null;
    this._mobileDetailTabsEl = null;
  }

  setMobileSidebarOpen(open) {
    this.mobileSidebarOpen = Boolean(open);
    if (this.shellEl && this.shellEl.classList && typeof this.shellEl.classList.toggle === "function") {
      this.shellEl.classList.toggle("mobile-sidebar-open", this.mobileSidebarOpen);
    }
    if (this.mobileMenuBtnEl && typeof this.mobileMenuBtnEl.setAttribute === "function") {
      this.mobileMenuBtnEl.setAttribute("aria-expanded", this.mobileSidebarOpen ? "true" : "false");
    }
    return this.mobileSidebarOpen;
  }

  toggleMobileSidebar() {
    return this.setMobileSidebarOpen(!this.mobileSidebarOpen);
  }

  setMobilePaneMode(mode) {
    const clean = mode === "master" ? "master" : "detail";
    this.mobilePaneMode = clean;
    if (this._activeLayoutWrap) {
      if (this._activeLayoutWrap.dataset) {
        this._activeLayoutWrap.dataset.mobilePane = clean;
      }
      if (typeof this._activeLayoutWrap.setAttribute === "function") {
        this._activeLayoutWrap.setAttribute("data-mobile-pane", clean);
      }
    }
    const backBtn = (typeof document !== "undefined" && typeof document.getElementById === "function")
      ? document.getElementById("ent-mobile-back-btn")
      : (this.pageActionsEl?.querySelector?.("#ent-mobile-back-btn") || null);
    if (backBtn) {
      if (backBtn.style) backBtn.style.display = clean === "detail" ? "" : "none";
      if (typeof backBtn.setAttribute === "function") {
        backBtn.setAttribute("aria-hidden", clean === "detail" ? "false" : "true");
      }
    }
    return clean;
  }

  toggleMobilePaneMode() {
    return this.setMobilePaneMode(this.mobilePaneMode === "master" ? "detail" : "master");
  }

  setMobileDetailPane(paneRole) {
    const clean = paneRole === "detail" ? "detail" : "primary";
    this.mobileDetailPane = clean;
    if (this._activeLayoutWrap) {
      if (this._activeLayoutWrap.dataset) {
        this._activeLayoutWrap.dataset.mobileDetailPane = clean;
      }
      if (typeof this._activeLayoutWrap.setAttribute === "function") {
        this._activeLayoutWrap.setAttribute("data-mobile-detail-pane", clean);
      }
    }
    if (this._mobileDetailTabsEl) {
      const tabBtns = Array.from(this._mobileDetailTabsEl.querySelectorAll?.(".ent-mobile-detail-tab") || []);
      for (const btn of tabBtns) {
        const isActive = btn.dataset?.detailPane === clean;
        btn.classList?.toggle?.("active", isActive);
        if (typeof btn.setAttribute === "function") {
          btn.setAttribute("aria-selected", isActive ? "true" : "false");
        }
      }
    }
    return clean;
  }

  syncMobileApprovalsButton() {
    const btn = this.mobileApprovalsBtnEl;
    if (!btn) return;
    const count = Number(this.pendingApprovalsCount) || 0;
    const canSee = count > 0 && this.pageMap.has("approvals") && this.client?.authMode !== "unauthenticated";
    if (btn.classList && typeof btn.classList.toggle === "function") {
      btn.classList.toggle("has-pending", canSee);
    }
    if (btn.style) btn.style.display = canSee ? "" : "none";
    if (canSee) {
      const ico = createSvgIcon("shield-check", { size: 14 });
      const badge = document.createElement("span");
      badge.className = "ent-mobile-appr-count";
      badge.textContent = String(count > 99 ? "99+" : count);
      btn.replaceChildren(...(ico ? [ico, badge] : [badge]));
      btn.title = `${count} pending approval${count === 1 ? "" : "s"}`;
      if (typeof btn.setAttribute === "function") {
        btn.setAttribute("aria-label", btn.title);
      }
    } else if (typeof btn.replaceChildren === "function") {
      btn.replaceChildren();
    }
  }

  registerModule(classPath, legacyId, factory) {
    this.registry.set(classPath, { classPath, legacyId, factory });
  }

  _renderModuleStatusBox(mountHost, msg, isError = false) {
    if (!mountHost) return;
    const box = document.createElement("div");
    box.style.cssText = isError
      ? "padding:16px;color:var(--status-danger);font-size:0.82rem;"
      : "padding:16px;color:var(--text-muted);font-size:0.82rem;";
    box.textContent = msg;
    mountHost.replaceChildren(box);
  }

  async _ensureModuleRegistered(modEntry) {
    const cp = String(modEntry?.class_path || "").trim();
    if (!cp) throw new Error("Missing module class_path.");
    const existing = this.registry.get(cp);
    if (existing && typeof existing.factory === "function") return existing;

    const rawScript = String(modEntry?.script_url || "").trim();
    if (!rawScript) {
      throw new Error(`No registered handler or script_url for module '${cp}'.`);
    }
    const safeUrl = validatePackScriptUrl(rawScript);
    if (!safeUrl) {
      throw new Error(`Rejected unsafe or invalid pack script_url for '${cp}'.`);
    }

    let loadPromise = this._packModulePromises.get(safeUrl);
    if (!loadPromise) {
      loadPromise = Promise.resolve(this._packImporter(safeUrl)).catch((err) => {
        this._packModulePromises.delete(safeUrl);
        throw err;
      });
      this._packModulePromises.set(safeUrl, loadPromise);
    }

    const ns = await loadPromise;
    const factory = (ns && ns.PORTAL_PACK_MODULES && typeof ns.PORTAL_PACK_MODULES[cp] === "function")
      ? ns.PORTAL_PACK_MODULES[cp]
      : (typeof ns?.createModule === "function"
        ? ns.createModule
        : (typeof ns?.default === "function" ? ns.default : null));
    if (typeof factory !== "function") {
      throw new Error(`Pack script '${safeUrl}' did not export a valid module factory for '${cp}'.`);
    }
    this.registerModule(cp, cp, factory);
    return this.registry.get(cp);
  }

  _mountRegisteredFactory(reg, modEntry, mountHost, panelCfg, isDrawer = false) {
    mountHost.replaceChildren();
    const inst = reg.factory({
      client: this.client,
      bus: this.bus,
      panelCfg
    });
    if (isDrawer) {
      this.drawerInstance = inst;
    } else {
      this.mountedInstances.set(modEntry.class_path, inst);
    }
    if (inst && typeof inst.mount === "function") inst.mount(mountHost);
    return inst;
  }

  _bindDrawerChrome() {
    if (this.drawerCloseBtn) {
      this.drawerCloseBtn.addEventListener("click", () => this.closeDrawer());
    }
    if (this.drawerBackdropEl) {
      this.drawerBackdropEl.addEventListener("click", () => this.closeDrawer());
    }
    if (this.wingmanCloseBtn) {
      this.wingmanCloseBtn.addEventListener("click", () => this.closeWingmanDrawer());
    }
    if (this.sidebarBackdropEl && typeof this.sidebarBackdropEl.addEventListener === "function") {
      this._mobileBackdropHandler = () => this.setMobileSidebarOpen(false);
      this.sidebarBackdropEl.addEventListener("click", this._mobileBackdropHandler);
    }
    if (this.mobileApprovalsBtnEl && typeof this.mobileApprovalsBtnEl.addEventListener === "function") {
      this._mobileApprClickHandler = () => {
        if (this.pageMap.has("approvals")) this.navigateToPage("approvals");
      };
      this.mobileApprovalsBtnEl.addEventListener("click", this._mobileApprClickHandler);
    }
    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
      this._escapeKeyHandler = (e) => {
        if (!e || e.key !== "Escape") return;
        if (this.mobileSidebarOpen) {
          this.setMobileSidebarOpen(false);
        } else if (this.shellEl?.classList?.contains?.("mobile-search-open")) {
          this.shellEl.classList.remove("mobile-search-open");
          if (this.mobileSearchBtnEl && typeof this.mobileSearchBtnEl.setAttribute === "function") {
            this.mobileSearchBtnEl.setAttribute("aria-expanded", "false");
          }
        } else if (this.openDrawerCp) {
          this.closeDrawer();
        } else if (this.wingmanOpen) {
          this.closeWingmanDrawer();
        }
      };
      document.addEventListener("keydown", this._escapeKeyHandler);
    }
  }

  _stickyStorageKey() {
    return `flock_ent_sticky_v1_${this.client?.principalId || "guest"}`;
  }

  _loadCollapsedSections() {
    if (typeof localStorage === "undefined") return new Set();
    try {
      const raw = localStorage.getItem(COLLAPSED_SECTIONS_STORAGE_KEY);
      if (!raw) return new Set();
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        return new Set(parsed.map((s) => String(s || "").trim()).filter(Boolean));
      }
    } catch (_) {}
    return new Set();
  }

  _saveCollapsedSections() {
    if (typeof localStorage === "undefined") return;
    try {
      localStorage.setItem(
        COLLAPSED_SECTIONS_STORAGE_KEY,
        JSON.stringify(Array.from(this.collapsedSections || []))
      );
    } catch (_) {}
  }

  toggleSectionCollapsed(sectionId) {
    const sid = String(sectionId || "").trim();
    if (!sid) return false;
    if (this.collapsedSections.has(sid)) {
      this.collapsedSections.delete(sid);
    } else {
      this.collapsedSections.add(sid);
    }
    this._saveCollapsedSections();
    this.renderSidebar();
    return this.collapsedSections.has(sid);
  }

  expandSection(sectionId) {
    const sid = String(sectionId || "").trim();
    if (!sid || !this.collapsedSections.has(sid)) return false;
    this.collapsedSections.delete(sid);
    this._saveCollapsedSections();
    return true;
  }

  loadStickySelections() {
    if (!this.bus || typeof localStorage === "undefined") return;
    this._hydratingSticky = true;
    try {
      const raw = localStorage.getItem(this._stickyStorageKey());
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          for (const k of STICKY_SCALAR_KEYS) {
            if (parsed[k] !== undefined && parsed[k] !== null) {
              this.bus.setState(k, parsed[k]);
            }
          }
        }
      }
    } catch (_) {
    } finally {
      this._hydratingSticky = false;
    }
  }

  saveStickySelections() {
    if (this._hydratingSticky || !this.bus || typeof localStorage === "undefined") return;
    try {
      const snap = {};
      for (const k of STICKY_SCALAR_KEYS) {
        const val = this.bus.getState(k);
        if (val !== undefined && val !== null) snap[k] = val;
      }
      localStorage.setItem(this._stickyStorageKey(), JSON.stringify(snap));
    } catch (_) {}
  }

  _initStickySync() {
    if (this._stickyBound || !this.bus) return;
    this._stickyBound = true;
    for (const k of STICKY_SCALAR_KEYS) {
      this.bus.on(`state:${k}`, () => this.saveStickySelections());
    }
    this.bus.on("state:roomsUnread", (mapVal) => {
      if (mapVal && typeof mapVal === "object") {
        this.unreadCounts = mapVal;
        this.renderSidebar();
      }
    });
    this.bus.on("approvals:count", (cnt) => {
      this.pendingApprovalsCount = Number(cnt) || 0;
      this.renderSidebar();
    });
  }

  _bindBusHelpers() {
    if (!this.bus) return;
    this.bus.getWorkspaceContext = () => this.getWorkspaceContext();
    this.bus.isModuleVisibleInActiveWorkspace = (cp) => (
      this.mountedInstances.has(cp) || (cp === "ui.room.wingman" && this.wingmanOpen)
    );
    this.bus.switchToModuleTab = (cp) => this.switchToModuleTab(cp);
    this.bus.openTrackerTicket = (ticketKey) => {
      const key = String(ticketKey || "").trim().toUpperCase();
      if (!key) return false;
      this.bus.setState("activeTrackerTicket", key);
      const switched = this.switchToModuleTab("ui.tracker.detail") || this.switchToModuleTab("ui.tracker.list");
      setTimeout(() => this.bus.emit("tracker:select", { ticket_key: key }), 80);
      return switched;
    };
    this.bus.openSdlcJob = (jobId) => {
      const key = String(jobId || "").trim().toUpperCase();
      if (!key) return false;
      this.bus.setState("activeSdlcJobId", key);
      const switched = this.switchToModuleTab("ui.sdlc.detail") || this.switchToModuleTab("ui.sdlc.jobs");
      setTimeout(() => this.bus.emit("sdlc:selected", { job_id: key }), 80);
      return switched;
    };
    this.bus.focusEngineEditor = (engineId = null) => {
      const cleanId = engineId ? String(engineId).trim().toLowerCase() : null;
      if (cleanId) {
        this.bus.setState("activeCognitiveEngineId", cleanId);
        const allEngines = this.bus.getState("allCognitiveEngines");
        if (Array.isArray(allEngines)) {
          const matched = allEngines.find((e) => e.engine_id === cleanId);
          if (matched) {
            this.bus.setState("activeCognitiveEngine", matched);
            this.bus.emit("cognition:engine:selected", matched);
          }
        }
      }
      return this.switchToModuleTab("ui.cognition.engine_editor") || this.switchToModuleTab("ui.cognition.engine_list");
    };
    this.bus.focusWorkpoolEditor = () => {
      return this.switchToModuleTab("ui.cognition.workpool_editor") || this.switchToModuleTab("ui.cognition.workpool_list");
    };
    this.bus.notifyAttentionEvent = (opts) => this.handleAttentionEvent(opts);
    this.bus.clearTitleAlert = () => this.stopTitleFlash();
    if (this.bus && typeof this.bus.on === "function") {
      const clearRead = () => {
        if (typeof document !== "undefined" && !document.hidden) this.stopTitleFlash();
      };
      for (const evt of ["state:activeRoomId", "rooms:read"]) {
        const off = this.bus.on(evt, clearRead);
        if (typeof off === "function" && Array.isArray(this._alertUnsubs)) this._alertUnsubs.push(off);
      }
    }

    if (!this.bus.sharedState.chatMessagesByRoom) this.bus.sharedState.chatMessagesByRoom = {};
    if (!this.bus.sharedState.chatDraftsByRoom) this.bus.sharedState.chatDraftsByRoom = {};
    if (!this.bus.sharedState.wingmanMessagesByRoom) this.bus.sharedState.wingmanMessagesByRoom = {};
    if (!this.bus.sharedState.wingmanDraftsByRoom) this.bus.sharedState.wingmanDraftsByRoom = {};
  }

  _emitWorkspaceSwitched() {
    if (!this.bus || typeof this.bus.emit !== "function") return;
    try {
      this.bus.emit("workspace:switched", this.getWorkspaceContext());
    } catch (err) {
      console.warn("[EnterpriseShell] workspace:switched emit failed:", err);
    }
  }

  getWorkspaceContext() {
    const page = this.pageMap.get(this.activePageId) || null;
    const errorBuf = getClientErrorBuffer(10);
    const activePanels = page
      ? page.modules.map((m) => ({
          class_path: m.class_path,
          title: m.title || m.class_path,
          mode: "enterprise",
          slot: m.role || "primary"
        }))
      : [];
    if (page && this.openDrawerCp) {
      const drw = (page.drawers || []).find((d) => d.class_path === this.openDrawerCp);
      activePanels.push({
        class_path: this.openDrawerCp,
        title: (drw && (drw.title || drw.drawerLabel)) || this.openDrawerCp,
        mode: "drawer",
        slot: "right"
      });
    }
    if (this.wingmanOpen && this.wingmanModEntry) {
      activePanels.push({
        class_path: this.wingmanModEntry.class_path,
        title: this.wingmanModEntry.title || "Wingman",
        mode: "drawer",
        slot: "right"
      });
    }

    const getSt = (key) => (this.bus && typeof this.bus.getState === "function" ? this.bus.getState(key) : null);
    const activeRoom = getSt("activeRoom");
    const activeWf = getSt("activeWorkflow");
    const activeStepId = getSt("activeStepId") || getSt("selectedStepId");
    const activeIdent = getSt("activeIdentity");
    const activeRole = getSt("activeRole");
    const activeEng = getSt("activeCognitiveEngine");
    const activeProf = getSt("activeCognitiveProfile");
    const activeClassPath = getSt("activeClassPath");
    const activeTicket = getSt("activeTrackerTicketKey") || getSt("activeTrackerTicket");
    const userRole = (this.client && (this.client.role || this.client.roleId)) || getSt("selfRole") || null;
    const pageLabel = page ? page.label : "Enterprise Portal";

    return {
      shell: "enterprise",
      activeWorkspaceId: page ? page.id : "enterprise",
      activeWorkspaceName: pageLabel,
      activePanels,
      // createSanctuaryWingmanModule / screen-guide shape (matches WorkspaceManager.getWorkspaceContext)
      workspace_tab: pageLabel,
      active_tab_name: pageLabel,
      page_label: pageLabel,
      section_label: page ? (page.sectionLabel || "") : "",
      open_modules: activePanels.map((p) => ({ class_path: p.class_path, slot: p.slot, mode: p.mode })),
      open_panels: activePanels.map((p) => p.class_path),
      active_room: activeRoom ? { room_id: activeRoom.room_id, name: activeRoom.name, type: activeRoom.type } : null,
      active_workflow: activeWf ? {
        class_path: activeWf.class_path,
        name: activeWf.name,
        tier: activeWf.tier,
        selected_step_id: activeStepId || null,
        step_ids: Array.isArray(activeWf.steps_json) ? activeWf.steps_json.map((s) => s.id) : []
      } : null,
      active_identity: activeIdent ? { principal_id: activeIdent.principal_id, display_name: activeIdent.display_name, role: activeIdent.role, type: activeIdent.type } : null,
      active_role: activeRole ? { role_id: activeRole.role_id, display_name: activeRole.display_name } : null,
      active_cognitive_engine: activeEng ? { engine_id: activeEng.engine_id, name: activeEng.name, backend: activeEng.backend, model_name: activeEng.model_name } : null,
      active_cognitive_profile: activeProf ? { profile_id: activeProf.profile_id, name: activeProf.name, engine_id: activeProf.engine_id, model_name: activeProf.model_name } : null,
      active_class_path: activeClassPath || null,
      active_tracker_ticket_key: activeTicket ? String(typeof activeTicket === "object" ? (activeTicket.ticket_key || activeTicket.key || "") : activeTicket) : null,
      user_role: userRole,
      sticky: {
        activeRoomId: getSt("activeRoomId") || null,
        activeTrackerTicket: getSt("activeTrackerTicket") || null,
        activeWorkflowClassPath: getSt("activeWorkflowClassPath") || null
      },
      recent_errors: Array.isArray(errorBuf) ? errorBuf.slice(-10) : [],
      recentErrors: Array.isArray(errorBuf) ? errorBuf.slice(-5) : []
    };
  }

  handleAttentionEvent(opts = {}) {
    if (typeof document === "undefined") return;
    const isUnfocused = Boolean(document.hidden || (typeof document.hasFocus === "function" && !document.hasFocus()));
    if (!isUnfocused) return;
    const reason = String(opts?.reason || opts?.type || "").trim().toLowerCase();
    const label = reason === "approval"
      ? "Approval Needed"
      : (reason === "whisper" ? "New Whisper" : "New Activity");
    if (this._titleFlashTimer) return;
    let toggle = false;
    this._titleFlashTimer = setInterval(() => {
      if (!document.hidden && (typeof document.hasFocus !== "function" || document.hasFocus())) {
        this.stopTitleFlash();
        return;
      }
      toggle = !toggle;
      document.title = toggle ? `[${label}] ${this.baseDocumentTitle}` : this.baseDocumentTitle;
    }, 1100);
  }

  stopTitleFlash() {
    if (this._titleFlashTimer) {
      clearInterval(this._titleFlashTimer);
      this._titleFlashTimer = null;
    }
    if (typeof document !== "undefined") {
      document.title = this.baseDocumentTitle;
    }
  }

  rebuildNavigation() {
    const built = buildNavigationTree(
      this.client?.uiModules || [],
      this.client?.capabilities || [],
      this.client?.domains || []
    );
    this.sections = built.sections;
    this.pageMap = built.pageMap;
    this.globalDrawers = built.globalDrawers || [];
    this.wingmanModEntry = this.globalDrawers.find((m) => m.class_path === "ui.room.wingman") || this.globalDrawers[0] || null;
    this.syncGlobalWingmanButton();

    const hashPage = this._readHashPage();
    let storedPage = "";
    try {
      storedPage = localStorage.getItem(`flock_ent_page_${this.client?.principalId || "guest"}`) || "";
    } catch (_) {}

    let targetPageId = "";
    if (hashPage && this.pageMap.has(hashPage)) {
      targetPageId = hashPage;
    } else if (this.activePageId && this.pageMap.has(this.activePageId)) {
      targetPageId = this.activePageId;
    } else if (storedPage && this.pageMap.has(storedPage)) {
      targetPageId = storedPage;
    } else if (this.pageMap.has("rooms")) {
      targetPageId = "rooms";
    } else {
      targetPageId = this.sections[0]?.pages[0]?.id || "";
    }

    this.renderSidebar();
    if (targetPageId) {
      this.navigateToPage(targetPageId);
    } else if (this.stageEl) {
      this.unmountAll();
      this.stageEl.replaceChildren();
      const empty = document.createElement("div");
      empty.className = "ent-pane";
      empty.style.padding = "24px";
      empty.textContent = "No authorized modules are enabled for your role.";
      this.stageEl.appendChild(empty);
    }
  }

  _readHashPage() {
    if (typeof window === "undefined") return "";
    const h = String(window.location.hash || "");
    const m = h.match(/page=([a-zA-Z0-9_.:-]+)/);
    return m ? m[1] : "";
  }

  renderSidebar() {
    if (!this.navEl) return;
    const frag = document.createDocumentFragment();
    const unreadTotal = Object.values(this.unreadCounts || {}).reduce((acc, v) => {
      if (typeof v === "number") return acc + (v > 0 ? 1 : 0);
      if (v && (v.unread || v.priority)) return acc + 1;
      return acc;
    }, 0);
    const isRailCollapsed = Boolean(this.shellEl && this.shellEl.classList.contains("sidebar-collapsed"));

    for (const sec of this.sections) {
      const isSecCollapsed = !isRailCollapsed && Boolean(this.collapsedSections && this.collapsedSections.has(sec.id));
      const secEl = document.createElement("div");
      secEl.className = `ent-nav-section${isSecCollapsed ? " is-collapsed" : ""}`;
      secEl.dataset.section = sec.id;

      const hdr = document.createElement("button");
      hdr.type = "button";
      hdr.className = "ent-nav-section-hdr";
      hdr.dataset.section = sec.id;
      hdr.setAttribute("aria-expanded", isSecCollapsed ? "false" : "true");

      const hdrTitle = document.createElement("span");
      hdrTitle.className = "ent-nav-section-title";
      hdrTitle.textContent = sec.label;
      hdr.appendChild(hdrTitle);

      const chev = createSvgIcon(isSecCollapsed ? "chevron-right" : "chevron-down", {
        size: 12,
        className: "ent-nav-section-chev"
      });
      if (chev) hdr.appendChild(chev);

      hdr.addEventListener("click", () => {
        this.toggleSectionCollapsed(sec.id);
      });
      secEl.appendChild(hdr);

      const itemsWrap = document.createElement("div");
      itemsWrap.className = "ent-nav-section-items";
      if (isSecCollapsed) {
        itemsWrap.style.display = "none";
      }

      for (const page of sec.pages) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `ent-nav-item${page.id === this.activePageId ? " active" : ""}`;
        btn.dataset.page = page.id;
        btn.title = page.label;
        btn.setAttribute("aria-current", page.id === this.activePageId ? "page" : "false");

        const ico = createSvgIcon(page.icon || "box", { size: 16 });
        if (ico) btn.appendChild(ico);

        const lbl = document.createElement("span");
        lbl.className = "ent-nav-label";
        lbl.textContent = page.label;
        btn.appendChild(lbl);

        if (page.id === "rooms" && unreadTotal > 0) {
          const b = document.createElement("span");
          b.className = "ent-nav-badge";
          b.textContent = String(unreadTotal);
          btn.appendChild(b);
        } else if (page.id === "approvals" && this.pendingApprovalsCount > 0) {
          const b = document.createElement("span");
          b.className = "ent-nav-badge is-warn";
          b.textContent = String(this.pendingApprovalsCount);
          btn.appendChild(b);
        }

        btn.addEventListener("click", () => {
          this.navigateToPage(page.id);
          this.setMobileSidebarOpen(false);
        });
        itemsWrap.appendChild(btn);
      }

      secEl.appendChild(itemsWrap);
      frag.appendChild(secEl);
    }

    const locObj = (typeof window !== "undefined" && window.location) ? window.location : null;
    const portals = resolveAccessiblePortals(this.client?.workerPortals, this.client?.capabilities, locObj);
    if (portals.length > 0) {
      const pSecId = "portals";
      const isPCollapsed = Boolean(this.collapsedSections && this.collapsedSections.has(pSecId));
      const pSecEl = document.createElement("div");
      pSecEl.className = `ent-nav-section ent-portals-section${isPCollapsed ? " is-collapsed" : ""}`;
      pSecEl.dataset.section = pSecId;

      const pHdr = document.createElement("button");
      pHdr.type = "button";
      pHdr.className = "ent-nav-section-hdr";
      pHdr.setAttribute("aria-expanded", isPCollapsed ? "false" : "true");
      const pTitle = document.createElement("span");
      pTitle.textContent = "Portals";
      pHdr.appendChild(pTitle);
      const pChev = createSvgIcon(isPCollapsed ? "chevron-right" : "chevron-down", { size: 12 });
      if (pChev) {
        pChev.classList.add("ent-nav-section-chev");
        pHdr.appendChild(pChev);
      }
      pHdr.addEventListener("click", () => {
        this.toggleSectionCollapsed(pSecId);
      });
      pSecEl.appendChild(pHdr);

      const pWrap = document.createElement("div");
      pWrap.className = "ent-nav-section-items";
      if (isPCollapsed) pWrap.style.display = "none";

      for (const portal of portals) {
        const a = document.createElement("a");
        a.className = "ent-nav-item ent-portal-link";
        a.href = portal.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.dataset.portalClass = portal.class_path;
        a.title = `${portal.title} (${portal.url})`;

        const ico = createSvgIcon(portal.icon || "globe", { size: 16 });
        if (ico) a.appendChild(ico);

        const lbl = document.createElement("span");
        lbl.className = "ent-nav-label";
        lbl.textContent = portal.label || portal.title;
        a.appendChild(lbl);

        const extIco = createSvgIcon("external-link", { size: 12 });
        if (extIco) {
          extIco.classList.add("ent-portal-ext-ico");
          a.appendChild(extIco);
        }
        pWrap.appendChild(a);
      }

      pSecEl.appendChild(pWrap);
      frag.appendChild(pSecEl);
    }

    this.navEl.replaceChildren(frag);
    this.syncMobileApprovalsButton();
  }

  unmountAll() {
    this._clearMobilePaneUnsubs();
    this.closeDrawer(true);
    for (const inst of this.mountedInstances.values()) {
      try {
        if (inst && typeof inst.unmount === "function") inst.unmount();
      } catch (e) {
        console.warn("[EnterpriseShell] unmount warning:", e);
      }
    }
    this.mountedInstances.clear();
  }

  closeDrawer(silent = false) {
    const wasOpen = Boolean(this.openDrawerCp);
    this._drawerSeq = (this._drawerSeq || 0) + 1;
    if (this.drawerInstance && typeof this.drawerInstance.unmount === "function") {
      try { this.drawerInstance.unmount(); } catch (_) {}
    }
    this.drawerInstance = null;
    this.openDrawerCp = null;
    if (this.drawerEl) this.drawerEl.classList.remove("open");
    if (this.drawerBackdropEl) this.drawerBackdropEl.classList.remove("open");
    if (this.drawerBodyEl) this.drawerBodyEl.replaceChildren();
    if (this.pageActionsEl) {
      this.pageActionsEl.querySelectorAll(".ent-drawer-toggle-btn").forEach((b) => {
        b.classList.remove("active");
        b.style.borderColor = "";
        b.style.color = "";
        b.style.background = "";
      });
    }
    if (wasOpen && silent !== true) this._emitWorkspaceSwitched();
  }

  openDrawer(modEntry) {
    if (!modEntry || !this.drawerEl || !this.drawerBodyEl) return;
    if (this.openDrawerCp === modEntry.class_path) {
      this.closeDrawer();
      return;
    }
    this.closeWingmanDrawer(true);
    this.closeDrawer(true);
    const reg = this.registry.get(modEntry.class_path);
    const hasScript = Boolean(String(modEntry.script_url || "").trim());
    if ((!reg || typeof reg.factory !== "function") && !hasScript) return;

    this.openDrawerCp = modEntry.class_path;
    if (this.drawerTitleEl) {
      this.drawerTitleEl.replaceChildren();
      const ico = createSvgIcon(modEntry.drawerIcon || "box", { size: 15 });
      if (ico) this.drawerTitleEl.appendChild(ico);
      const t = document.createElement("span");
      t.textContent = modEntry.drawerLabel || modEntry.title || modEntry.class_path;
      this.drawerTitleEl.appendChild(t);
    }

    const mountHost = document.createElement("div");
    mountHost.className = "ent-pane-mount";
    this.drawerBodyEl.replaceChildren(mountHost);

    const panelCfg = { id: `ent_drawer_${modEntry.class_path}`, class_path: modEntry.class_path, mode: "drawer" };
    if (reg && typeof reg.factory === "function") {
      try {
        this._mountRegisteredFactory(reg, modEntry, mountHost, panelCfg, true);
      } catch (e) {
        console.error("[EnterpriseShell] Drawer mount failed:", modEntry.class_path, e);
        this._renderModuleStatusBox(mountHost, e?.message || "Failed loading module drawer.", true);
      }
    } else {
      this._renderModuleStatusBox(mountHost, `Loading ${modEntry.title || modEntry.class_path}...`, false);
      const requestedCp = modEntry.class_path;
      const drawerSeq = ++this._drawerSeq;
      this._ensureModuleRegistered(modEntry)
        .then((loadedReg) => {
          if (drawerSeq !== this._drawerSeq || this.openDrawerCp !== requestedCp) return;
          this._mountRegisteredFactory(loadedReg, modEntry, mountHost, panelCfg, true);
        })
        .catch((e) => {
          if (drawerSeq !== this._drawerSeq || this.openDrawerCp !== requestedCp) return;
          console.error("[EnterpriseShell] Dynamic drawer load failed:", requestedCp, e);
          this._renderModuleStatusBox(mountHost, e?.message || `Failed loading ${requestedCp}`, true);
        });
    }

    this.drawerEl.classList.add("open");
    if (this.drawerBackdropEl) this.drawerBackdropEl.classList.add("open");
    if (this.pageActionsEl) {
      this.pageActionsEl.querySelectorAll(".ent-drawer-toggle-btn").forEach((b) => {
        if (b.dataset.cp === modEntry.class_path) {
          b.style.borderColor = "var(--accent-border)";
          b.style.color = "var(--accent-text)";
          b.style.background = "var(--accent-soft)";
        }
      });
    }
    this._emitWorkspaceSwitched();
  }

  syncGlobalWingmanButton() {
    const canWingman = Boolean(this.wingmanModEntry && this.client?.authMode !== "unauthenticated");
    if (!canWingman) {
      this.destroyWingmanDrawer();
    }
    if (this.wingmanBtnEl) {
      this.wingmanBtnEl.style.display = canWingman ? "inline-flex" : "none";
      this.wingmanBtnEl.classList.toggle("active", Boolean(canWingman && this.wingmanOpen));
      this.wingmanBtnEl.setAttribute("aria-expanded", canWingman && this.wingmanOpen ? "true" : "false");
    }
  }

  openWingmanDrawer() {
    if (!this.wingmanModEntry || !this.wingmanDrawerEl || !this.wingmanBodyEl) return false;
    this.closeDrawer(true);
    if (!this.wingmanInstance) {
      const reg = this.registry.get(this.wingmanModEntry.class_path);
      if (!reg || typeof reg.factory !== "function") return false;
      if (this.wingmanTitleEl) {
        this.wingmanTitleEl.replaceChildren();
        const ico = createSvgIcon(this.wingmanModEntry.drawerIcon || "wingman", { size: 15 });
        if (ico) this.wingmanTitleEl.appendChild(ico);
        const t = document.createElement("span");
        t.textContent = this.wingmanModEntry.drawerLabel || this.wingmanModEntry.title || "Wingman";
        this.wingmanTitleEl.appendChild(t);
      }
      const mountHost = document.createElement("div");
      mountHost.className = "ent-pane-mount";
      this.wingmanBodyEl.replaceChildren(mountHost);
      try {
        const inst = reg.factory({
          client: this.client,
          bus: this.bus,
          panelCfg: { id: "ent_global_wingman", class_path: this.wingmanModEntry.class_path, mode: "drawer" }
        });
        this.wingmanInstance = inst;
        if (inst && typeof inst.mount === "function") inst.mount(mountHost);
      } catch (e) {
        console.error("[EnterpriseShell] Global Wingman mount failed:", e);
        mountHost.textContent = e?.message || "Failed loading Wingman.";
      }
    }
    this.wingmanOpen = true;
    this.wingmanDrawerEl.classList.add("open");
    this.syncGlobalWingmanButton();
    this._emitWorkspaceSwitched();
    return true;
  }

  closeWingmanDrawer(silent = false) {
    const wasOpen = Boolean(this.wingmanOpen);
    this.wingmanOpen = false;
    if (this.wingmanDrawerEl) this.wingmanDrawerEl.classList.remove("open");
    this.syncGlobalWingmanButton();
    if (wasOpen && silent !== true) this._emitWorkspaceSwitched();
  }

  toggleWingmanDrawer() {
    if (this.wingmanOpen) {
      this.closeWingmanDrawer();
      return false;
    }
    return this.openWingmanDrawer();
  }

  destroyWingmanDrawer() {
    this.wingmanOpen = false;
    if (this.wingmanInstance && typeof this.wingmanInstance.unmount === "function") {
      try { this.wingmanInstance.unmount(); } catch (_) {}
    }
    this.wingmanInstance = null;
    if (this.wingmanDrawerEl) this.wingmanDrawerEl.classList.remove("open");
    if (this.wingmanBodyEl) this.wingmanBodyEl.replaceChildren();
    if (this.wingmanBtnEl) {
      this.wingmanBtnEl.classList.remove("active");
      this.wingmanBtnEl.setAttribute("aria-expanded", "false");
    }
  }

  navigateToPage(pageId) {
    const page = this.pageMap.get(pageId);
    if (!page || !this.stageEl) return false;
    this.setMobileSidebarOpen(false);
    if (this.activePageId === page.id && this.mountedInstances.size > 0) {
      if (page.sectionId && this.expandSection(page.sectionId)) {
        this.renderSidebar();
      }
      return true;
    }

    this.unmountAll();
    if (typeof this._personasLayoutUnsub === "function") {
      try { this._personasLayoutUnsub(); } catch (_) {}
      this._personasLayoutUnsub = null;
    }
    this.activePageId = page.id;

    try {
      localStorage.setItem(`flock_ent_page_${this.client?.principalId || "guest"}`, page.id);
    } catch (_) {}
    if (typeof window !== "undefined" && window.location) {
      const targetHash = `#page=${encodeURIComponent(page.id)}`;
      if (window.location.hash !== targetHash && typeof window.history?.replaceState === "function") {
        window.history.replaceState(null, "", targetHash);
      }
    }

    if (page.sectionId) {
      this.expandSection(page.sectionId);
    }
    this.stopTitleFlash();
    this.renderSidebar();

    if (this.pageSectionEl) this.pageSectionEl.textContent = page.sectionLabel;
    if (this.pageTitleEl) this.pageTitleEl.textContent = page.label;
    if (this.pageInfoEl && this.pageInfoTipEl) {
      const desc = resolvePageDescription(page);
      this.pageInfoTipEl.textContent = desc;
      this.pageInfoEl.setAttribute("aria-label", desc);
      this.pageInfoEl.removeAttribute?.("title");
      this.pageInfoEl.style.display = desc ? "inline-flex" : "none";
    }

    if (this.pageActionsEl) {
      const actionFrag = document.createDocumentFragment();
      for (const drw of page.drawers) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-sm btn-ghost ent-drawer-toggle-btn";
        btn.dataset.cp = drw.class_path;
        const ico = createSvgIcon(drw.drawerIcon || "box", { size: 14 });
        if (ico) btn.appendChild(ico);
        const span = document.createElement("span");
        span.textContent = drw.drawerLabel || drw.title || drw.class_path;
        btn.appendChild(span);
        btn.addEventListener("click", () => this.openDrawer(drw));
        actionFrag.appendChild(btn);
      }
      this.pageActionsEl.replaceChildren(actionFrag);
    }

    const layoutWrap = document.createElement("div");
    layoutWrap.dataset.page = page.id;
    let layoutClass = "ent-layout-single";
    if (page.id === "personas" && page.modules.length >= 3) {
      layoutClass = "ent-layout-personas-3pane";
    } else if (page.modules.length >= 3 && page.layout === "studio_3pane") {
      layoutClass = "ent-layout-studio-3pane";
    } else if (page.modules.length >= 2 && (page.layout === "master_detail" || page.layout === "studio_3pane")) {
      layoutClass = "ent-layout-master-detail";
    } else if (page.modules.length >= 2 && page.layout === "split_2col") {
      layoutClass = "ent-layout-split-2col";
    }
    layoutWrap.className = layoutClass;

    // Order modules cleanly by role: master -> primary -> detail/secondary
    const roleRank = { master: 0, primary: 1, secondary: 2, detail: 3 };
    const orderedMods = [...page.modules].sort((a, b) => {
      const ra = roleRank[a.role] ?? 5;
      const rb = roleRank[b.role] ?? 5;
      return ra - rb || a.order_idx - b.order_idx;
    });

    const navSeq = ++this._navSeq;
    const pendingDynamic = [];
    let masterPaneEl = null;
    orderedMods.forEach((modEntry, idx) => {
      const pane = document.createElement("section");
      pane.className = "ent-pane";
      pane.dataset.classpath = modEntry.class_path;
      const effRole = modEntry.role || (idx === 0 ? "master" : "detail");
      pane.dataset.role = effRole;
      if (typeof pane.setAttribute === "function") pane.setAttribute("data-role", effRole);
      if (idx === 0 || effRole === "master") masterPaneEl = pane;
      const mountHost = document.createElement("div");
      mountHost.className = "ent-pane-mount";
      pane.appendChild(mountHost);
      layoutWrap.appendChild(pane);

      const panelCfg = { id: `ent_${page.id}_${modEntry.class_path}`, class_path: modEntry.class_path, mode: "enterprise" };
      const reg = this.registry.get(modEntry.class_path);
      if (reg && typeof reg.factory === "function") {
        try {
          this._mountRegisteredFactory(reg, modEntry, mountHost, panelCfg, false);
        } catch (err) {
          console.error(`[EnterpriseShell] Failed mounting ${modEntry.class_path}:`, err);
          this._renderModuleStatusBox(mountHost, err?.message || `Failed loading ${modEntry.class_path}`, true);
        }
      } else if (String(modEntry.script_url || "").trim()) {
        this._renderModuleStatusBox(mountHost, `Loading ${modEntry.title || modEntry.class_path}...`, false);
        pendingDynamic.push({ modEntry, mountHost, panelCfg });
      }
    });

    this.stageEl.replaceChildren(layoutWrap);
    const isDrilldownLayout = (
      layoutClass === "ent-layout-master-detail" ||
      layoutClass === "ent-layout-personas-3pane" ||
      layoutClass === "ent-layout-personas-2pane" ||
      layoutClass === "ent-layout-studio-3pane"
    );
    if (isDrilldownLayout) {
      this._activeLayoutWrap = layoutWrap;
      const MOBILE_MD_CONFIG = {
        rooms: { backLabel: "Rooms", stateKey: "activeRoomId", events: ["state:activeRoomId"] },
        tracker: { backLabel: "Tickets", stateKey: "activeTrackerTicket", events: ["state:activeTrackerTicket", "tracker:select"] },
        sdlc: { backLabel: "Jobs", stateKey: "activeSdlcJobId", events: ["state:activeSdlcJobId"] },
        roles: { backLabel: "Roles", stateKey: "activeRole", events: ["state:activeRole"] },
        engines: { backLabel: "Engines", stateKey: "activeCognitiveEngine", events: ["state:activeCognitiveEngine"] },
        profiles: { backLabel: "Profiles", stateKey: "activeCognitiveProfile", events: ["state:activeCognitiveProfile"] },
        skills: { backLabel: "Skills", stateKey: "activeSkill", events: ["state:activeSkill"] },
        workpools: { backLabel: "Workpools", stateKey: "activeWorkpool", events: ["state:activeWorkpool"] },
        personas: {
          backLabel: "Identities",
          stateKey: "activeIdentity",
          events: ["state:activeIdentity"],
          detailTabs: [
            { role: "primary", label: "Visual Card", icon: "user" },
            { role: "detail", label: "Mechanics", icon: "sliders" }
          ]
        },
        workflows: {
          backLabel: "Workflows",
          stateKey: "activeWorkflow",
          events: ["state:activeWorkflow", "workflow:select_by_id"],
          detailTabs: [
            { role: "primary", label: "DAG Canvas", icon: "git-branch" },
            { role: "detail", label: "Step Inspector", icon: "sliders" }
          ]
        }
      };
      const pageCfg = MOBILE_MD_CONFIG[page.id] || { backLabel: "List", stateKey: "", events: ["class_explorer:select"] };
      if (Array.isArray(pageCfg.detailTabs) && pageCfg.detailTabs.length >= 2) {
        const tabsEl = document.createElement("div");
        tabsEl.className = "ent-mobile-detail-tabs";
        tabsEl.setAttribute("role", "tablist");
        tabsEl.setAttribute("aria-label", "Detail View");
        for (const tab of pageCfg.detailTabs) {
          const tBtn = document.createElement("button");
          tBtn.type = "button";
          tBtn.className = "ent-mobile-detail-tab";
          tBtn.setAttribute("role", "tab");
          tBtn.dataset.detailPane = tab.role;
          tBtn.setAttribute("data-detail-pane", tab.role);
          const tIco = createSvgIcon(tab.icon || "layers", { size: 13 });
          if (tIco) tBtn.appendChild(tIco);
          const tLbl = document.createElement("span");
          tLbl.textContent = tab.label;
          tBtn.appendChild(tLbl);
          tBtn.addEventListener("click", () => this.setMobileDetailPane(tab.role));
          tabsEl.appendChild(tBtn);
        }
        if (typeof layoutWrap.prepend === "function") {
          layoutWrap.prepend(tabsEl);
        } else if (layoutWrap.firstChild && typeof layoutWrap.insertBefore === "function") {
          layoutWrap.insertBefore(tabsEl, layoutWrap.firstChild);
        } else if (Array.isArray(layoutWrap.children)) {
          layoutWrap.children.unshift(tabsEl);
          tabsEl.parentNode = layoutWrap;
        } else if (typeof layoutWrap.appendChild === "function") {
          layoutWrap.appendChild(tabsEl);
        }
        this._mobileDetailTabsEl = tabsEl;
        this.setMobileDetailPane("primary");
      }
      const initialPane = (page.id === "rooms" || page.id === "tracker")
        ? (Boolean(this.bus?.getState?.(pageCfg.stateKey)) ? "detail" : "master")
        : "master";
      if (this.pageActionsEl) {
        const backBtn = document.createElement("button");
        backBtn.id = "ent-mobile-back-btn";
        backBtn.type = "button";
        backBtn.className = "btn btn-sm btn-ghost ent-mobile-back-btn";
        const backIco = createSvgIcon("arrow-left", { size: 13 });
        if (backIco) backBtn.appendChild(backIco);
        const backLbl = document.createElement("span");
        backLbl.textContent = pageCfg.backLabel;
        backBtn.appendChild(backLbl);
        backBtn.addEventListener("click", () => this.setMobilePaneMode("master"));
        if (typeof this.pageActionsEl.prepend === "function") {
          this.pageActionsEl.prepend(backBtn);
        } else if (this.pageActionsEl.firstChild && typeof this.pageActionsEl.insertBefore === "function") {
          this.pageActionsEl.insertBefore(backBtn, this.pageActionsEl.firstChild);
        } else if (typeof this.pageActionsEl.appendChild === "function") {
          this.pageActionsEl.appendChild(backBtn);
        }
      }
      this.setMobilePaneMode(initialPane);
      if (this.bus && typeof this.bus.on === "function") {
        for (const evName of pageCfg.events) {
          const off = this.bus.on(evName, (payload) => {
            if (payload) this.setMobilePaneMode("detail");
          });
          if (typeof off === "function") this._mobilePaneUnsubs.push(off);
        }
      }
      if (masterPaneEl && typeof masterPaneEl.addEventListener === "function") {
        const onMasterClick = (e) => {
          if (e?.target?.closest?.(".room-star-btn, .room-leave-btn, .btn-danger, [data-no-drilldown]")) return;
          const hit = e?.target?.closest?.(".room-btn, .wf-dir-item, .tb-ticket-row, [data-ticket-key], .sdlc-job-row, [data-job-id], .tree-node-row, [data-engine-id], [data-wp-id], [data-rid], [data-skid], [data-pid]");
          if (hit) {
            if (this._mobileDetailTabsEl) this.setMobileDetailPane("primary");
            this.setMobilePaneMode("detail");
          }
        };
        masterPaneEl.addEventListener("click", onMasterClick);
        this._mobilePaneUnsubs.push(() => masterPaneEl.removeEventListener("click", onMasterClick));
      }
    }
    if (page.id === "personas" && page.modules.length >= 3) {
      const mechanicsPane = Array.from(layoutWrap.children || []).find((el) => el?.dataset?.classpath === "ui.identity.mechanics") || null;
      const syncPersonasLayout = (ident) => {
        const isPersona = Boolean(ident && ident.type === "persona");
        layoutWrap.className = isPersona ? "ent-layout-personas-3pane" : "ent-layout-personas-2pane";
        if (mechanicsPane) mechanicsPane.style.display = isPersona ? "" : "none";
        if (this._mobileDetailTabsEl) {
          this._mobileDetailTabsEl.classList?.toggle?.("is-hidden", !isPersona);
          if (!isPersona) this.setMobileDetailPane("primary");
        }
      };
      syncPersonasLayout(this.bus?.getState?.("activeIdentity") || null);
      if (this.bus && typeof this.bus.on === "function") {
        const off = this.bus.on("state:activeIdentity", syncPersonasLayout);
        if (typeof off === "function") this._personasLayoutUnsub = off;
      }
    }
    for (const item of pendingDynamic) {
      this._ensureModuleRegistered(item.modEntry)
        .then((loadedReg) => {
          if (navSeq !== this._navSeq || this.activePageId !== page.id) return;
          this._mountRegisteredFactory(loadedReg, item.modEntry, item.mountHost, item.panelCfg, false);
        })
        .catch((err) => {
          if (navSeq !== this._navSeq || this.activePageId !== page.id) return;
          console.error(`[EnterpriseShell] Failed loading dynamic module ${item.modEntry.class_path}:`, err);
          this._renderModuleStatusBox(item.mountHost, err?.message || `Failed loading ${item.modEntry.class_path}`, true);
        });
    }
    this.bus?.emit("enterprise:page:changed", { pageId: page.id, page });
    this._emitWorkspaceSwitched();
    return true;
  }

  switchToModuleTab(classPath) {
    const targetCp = String(classPath || "").trim();
    if (!targetCp) return false;
    if (this.wingmanModEntry && targetCp === this.wingmanModEntry.class_path) {
      return this.openWingmanDrawer();
    }
    for (const page of this.pageMap.values()) {
      const inlineMod = page.modules.find((m) => m.class_path === targetCp);
      if (inlineMod) {
        this.navigateToPage(page.id);
        return true;
      }
      const drawerMod = page.drawers.find((m) => m.class_path === targetCp);
      if (drawerMod) {
        this.navigateToPage(page.id);
        setTimeout(() => this.openDrawer(drawerMod), 20);
        return true;
      }
    }
    return false;
  }

  navigateToSearchMatch(match) {
    if (!match) return;
    const kind = String(match.kind || match.entity_type || match.scope || "").toLowerCase();
    const targetId = match.class_path || match.identifier || match.node_id || "";
    const roomId = match.identifier || match.node_id || match.room_id || match.class_path || "";

    if (kind.includes("workflow")) {
      const wfTarget = String(match.class_path || match.identifier || match.node_id || "").trim();
      this.switchToModuleTab("ui.workflow.dag_canvas") || this.switchToModuleTab("ui.workflow.directory");
      this.bus?.setState("pendingWorkflowSelect", { workflowIdOrPath: wfTarget, preserveTrace: false });
      const dispatchSelect = () => {
        this.bus?.emit("workflow:select_by_id", { workflowIdOrPath: wfTarget, preserveTrace: false });
      };
      dispatchSelect();
      setTimeout(dispatchSelect, 150);
      return;
    }

    if (kind.includes("room")) {
      this.switchToModuleTab("ui.room.chat") || this.switchToModuleTab("ui.room.list");
      const dispatchRoom = () => {
        this.bus?.setState("activeRoomId", roomId);
        this.bus?.emit("state:activeRoomId", roomId);
      };
      dispatchRoom();
      setTimeout(dispatchRoom, 150);
      return;
    }

    if (kind.includes("artifact")) {
      const scopeStr = String(match.scope || "");
      const artifactId = match.identifier || match.node_id || "";
      if (scopeStr.startsWith("room:")) {
        const targetRoomId = scopeStr.slice(5);
        this.switchToModuleTab("ui.room.artifacts") || this.switchToModuleTab("ui.room.chat");
        this.bus?.setState("activeRoomId", targetRoomId);
        this.bus?.emit("state:activeRoomId", targetRoomId);
        this.bus?.setState("pendingArtifactSelect", { artifactId, roomId: targetRoomId });
        const dispatchArt = () => this.bus?.emit("artifact:select_by_id", { artifactId, roomId: targetRoomId });
        dispatchArt();
        setTimeout(dispatchArt, 150);
        return;
      }
      if (scopeStr.startsWith("user:") || scopeStr.startsWith("principal:")) {
        this.switchToModuleTab("ui.system.file_explorer");
        this.bus?.setState("pendingArtifactSelect", { artifactId, scope: scopeStr });
        const dispatchPersonal = () => this.bus?.emit("artifact:select_by_id", { artifactId, scope: scopeStr });
        dispatchPersonal();
        setTimeout(dispatchPersonal, 150);
        return;
      }
      this.switchToModuleTab("ui.room.artifacts") || this.switchToModuleTab("ui.room.chat");
      this.bus?.setState("pendingArtifactSelect", { artifactId });
      const dispatchGeneric = () => this.bus?.emit("artifact:select_by_id", { artifactId });
      dispatchGeneric();
      setTimeout(dispatchGeneric, 150);
      return;
    }

    if (kind.includes("ident") || kind.includes("persona") || kind.includes("user")) {
      this.switchToModuleTab("ui.identity.visual_card") || this.switchToModuleTab("ui.identity.directory");
      const principalId = match.identifier || String(match.class_path || "").split(".").pop() || "";
      this.bus?.setState("pendingIdentitySelect", principalId);
      const dispatchIdent = () => this.bus?.emit("identity:select_by_id", principalId);
      dispatchIdent();
      setTimeout(dispatchIdent, 150);
      return;
    }

    this.switchToModuleTab("ui.system.class_explorer");
    const classTarget = match.class_path || match.identifier || targetId;
    this.bus?.setState("pendingClassSelect", classTarget);
    const dispatchClass = () => {
      this.bus?.emit("class_explorer:select", classTarget);
      this.bus?.emit("class_node:selected", match);
    };
    dispatchClass();
    setTimeout(dispatchClass, 150);
  }
}
