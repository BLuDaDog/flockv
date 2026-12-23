// SPDX-License-Identifier: Apache-2.0
// FlockV Unified Workspace Manager
// - Draggable Dock Splitters (Left <-> Center, Center <-> Right, Top <-> Bottom)
// - Floating Window Resize Persistence (never loses resized w/h on drag)
// - Tracker ID #1 Fix (Wide Frame button preserved) & Tracker ID #3 Fix (DOM reparenting)

import { escapeHtml, hasCapability, getClientErrorBuffer } from "./crypto_edge.js?v=1796500059";
import { uiPrompt } from "./ui_chrome.js?v=1796500059";

export class EventBus {
  constructor() {
    this.listeners = new Map();
    this.sharedState = {};
  }
  on(event, fn) {
    if (!this.listeners.has(event)) this.listeners.set(event, new Set());
    this.listeners.get(event).add(fn);
    return () => this.off(event, fn);
  }
  off(event, fn) {
    if (this.listeners.has(event)) this.listeners.get(event).delete(fn);
  }
  emit(event, payload) {
    if (this.listeners.has(event)) {
      for (const fn of Array.from(this.listeners.get(event))) {
        try { fn(payload); } catch (e) { console.error(`[EventBus] Error in ${event}:`, e); }
      }
    }
  }
  setState(key, val) {
    this.sharedState[key] = val;
    this.emit(`state:${key}`, val);
  }
  getState(key, fallback = null) {
    return this.sharedState[key] !== undefined ? this.sharedState[key] : fallback;
  }
}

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

export class WorkspaceManager {
  constructor({ client, bus, rootEl, tabBarEl, moduleMenuEl, mobileNavEl }) {
    this.client = client;
    this.bus = bus;
    this.rootEl = rootEl;
    this.tabBarEl = tabBarEl;
    this.moduleMenuEl = moduleMenuEl;
    this.mobileNavEl = mobileNavEl;

    this.registry = new Map();
    this.livePanels = new Map();
    this.workspaces = [];
    this.activeWorkspaceId = null;
    this.activeMobilePanelId = null;
    this.zIndexCounter = 40;
    this._hydratingSticky = false;
    this._stickyBound = false;
    this._audioCtx = null;
    this._titleFlashTimer = null;
    this.baseDocumentTitle = (typeof document !== "undefined" && document.title) ? document.title : "FlockV // Unified Workspace";

    if (this.bus) {
      this.bus.getWorkspaceContext = () => this.getWorkspaceContext();
      this.bus.isModuleVisibleInActiveWorkspace = (cp) => this.hasVisibleModule(cp);
      this.bus.switchToModuleTab = (cp, fallbackPreset = null) => this.switchToModuleTab(cp, fallbackPreset);
      this.bus.openTrackerTicket = (ticketKey) => {
        const key = String(ticketKey || "").trim().toUpperCase();
        if (!key) return false;
        this.bus.setState("activeTrackerTicket", key);
        const switched =
          this.switchToModuleTab("ui.tracker.detail", "tracker") ||
          this.switchToModuleTab("ui.tracker.list", "tracker");
        const activeWs = this.getActiveWorkspace();
        if (activeWs && Array.isArray(activeWs.panels)) {
          let changed = false;
          if (!activeWs.panels.some(p => p.class_path === "ui.tracker.list")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.tracker.list", mode: "docked", slot: "left", wide: false });
            changed = true;
          }
          if (!activeWs.panels.some(p => p.class_path === "ui.tracker.detail")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.tracker.detail", mode: "docked", slot: "center", wide: false });
            changed = true;
          }
          const detailPnl = activeWs.panels.find(p => p.class_path === "ui.tracker.detail");
          const listPnl = activeWs.panels.find(p => p.class_path === "ui.tracker.list");
          if (listPnl?.minimized) { listPnl.minimized = false; changed = true; }
          if (detailPnl) {
            if (detailPnl.minimized) { detailPnl.minimized = false; changed = true; }
            if (this.activeMobilePanelId !== detailPnl.id) {
              this.activeMobilePanelId = detailPnl.id;
              changed = true;
            }
          }
          if (changed) {
            this.saveWorkspaces();
            this.renderActiveWorkspace();
          }
        }
        this.bus.emit("tracker:select", { ticket_key: key });
        return switched;
      };
      this.bus.openSdlcJob = (jobId) => {
        const key = String(jobId || "").trim().toUpperCase();
        if (!key) return false;
        this.bus.setState("activeSdlcJobId", key);
        const switched =
          this.switchToModuleTab("ui.sdlc.detail", "sdlc_builder") ||
          this.switchToModuleTab("ui.sdlc.jobs", "sdlc_builder");
        const activeWs = this.getActiveWorkspace();
        if (activeWs && Array.isArray(activeWs.panels)) {
          let changed = false;
          if (!activeWs.panels.some(p => p.class_path === "ui.sdlc.jobs")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.sdlc.jobs", mode: "docked", slot: "left", wide: false });
            changed = true;
          }
          if (!activeWs.panels.some(p => p.class_path === "ui.sdlc.detail")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.sdlc.detail", mode: "docked", slot: "center", wide: false });
            changed = true;
          }
          const detailPnl = activeWs.panels.find(p => p.class_path === "ui.sdlc.detail");
          const jobsPnl = activeWs.panels.find(p => p.class_path === "ui.sdlc.jobs");
          if (jobsPnl?.minimized) { jobsPnl.minimized = false; changed = true; }
          if (detailPnl) {
            if (detailPnl.minimized) { detailPnl.minimized = false; changed = true; }
            if (this.activeMobilePanelId !== detailPnl.id) {
              this.activeMobilePanelId = detailPnl.id;
              changed = true;
            }
          }
          if (changed) {
            this.saveWorkspaces();
            this.renderActiveWorkspace();
          }
        }
        this.bus.emit("sdlc:selected", { job_id: key });
        return switched;
      };
      this.bus.focusEngineEditor = (engineId = null) => {
        const cleanId = engineId ? String(engineId).trim().toLowerCase() : null;
        if (cleanId) {
          this.bus.setState("activeCognitiveEngineId", cleanId);
          const allEngines = this.bus.getState("allCognitiveEngines");
          if (Array.isArray(allEngines)) {
            const matched = allEngines.find(e => e.engine_id === cleanId);
            if (matched) {
              this.bus.setState("activeCognitiveEngine", matched);
              this.bus.emit("cognition:engine:selected", matched);
            }
          }
        }
        const switched =
          this.switchToModuleTab("ui.cognition.engine_editor", "cognition_studio") ||
          this.switchToModuleTab("ui.cognition.engine_list", "cognition_studio");
        const activeWs = this.getActiveWorkspace();
        if (activeWs && Array.isArray(activeWs.panels)) {
          let changed = false;
          if (!activeWs.panels.some(p => p.class_path === "ui.cognition.engine_list")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.cognition.engine_list", mode: "docked", slot: "left", wide: false });
            changed = true;
          }
          if (this.client?.role === "admin" && !activeWs.panels.some(p => p.class_path === "ui.cognition.engine_editor")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.cognition.engine_editor", mode: "docked", slot: "center", wide: false });
            changed = true;
          }
          const edPnl = activeWs.panels.find(p => p.class_path === "ui.cognition.engine_editor");
          if (edPnl) {
            if (edPnl.minimized) { edPnl.minimized = false; changed = true; }
            if (this.activeMobilePanelId !== edPnl.id) {
              this.activeMobilePanelId = edPnl.id;
              changed = true;
            }
          }
          if (changed) {
            this.saveWorkspaces();
            this.renderActiveWorkspace();
          }
          const liveEd = edPnl ? this.livePanels.get(edPnl.id) : null;
          if (liveEd?.el?.scrollIntoView) {
            liveEd.el.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        }
        return switched;
      };
      this.bus.focusWorkpoolEditor = () => {
        const switched =
          this.switchToModuleTab("ui.cognition.workpool_editor", "cognition_studio") ||
          this.switchToModuleTab("ui.cognition.workpool_list", "cognition_studio");
        const activeWs = this.getActiveWorkspace();
        if (activeWs && Array.isArray(activeWs.panels)) {
          let changed = false;
          if (!activeWs.panels.some(p => p.class_path === "ui.cognition.workpool_list")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.cognition.workpool_list", mode: "docked", slot: "left", wide: false });
            changed = true;
          }
          if (this.client?.role === "admin" && !activeWs.panels.some(p => p.class_path === "ui.cognition.workpool_editor")) {
            activeWs.panels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.cognition.workpool_editor", mode: "docked", slot: "center", wide: false });
            changed = true;
          }
          const edPnl = activeWs.panels.find(p => p.class_path === "ui.cognition.workpool_editor");
          if (edPnl) {
            if (edPnl.minimized) { edPnl.minimized = false; changed = true; }
            if (this.activeMobilePanelId !== edPnl.id) {
              this.activeMobilePanelId = edPnl.id;
              changed = true;
            }
          }
          if (changed) {
            this.saveWorkspaces();
            this.renderActiveWorkspace();
          }
          const liveEd = edPnl ? this.livePanels.get(edPnl.id) : null;
          if (liveEd?.el?.scrollIntoView) {
            liveEd.el.scrollIntoView({ block: "nearest", behavior: "smooth" });
          }
        }
        return switched;
      };
      this.bus.notifyAttentionEvent = (opts) => this.handleAttentionEvent(opts);
      this.bus.clearTitleAlert = () => this.stopTitleFlash();
      if (!this.bus.sharedState.chatMessagesByRoom) this.bus.sharedState.chatMessagesByRoom = {};
      if (!this.bus.sharedState.chatDraftsByRoom) this.bus.sharedState.chatDraftsByRoom = {};
      if (!this.bus.sharedState.wingmanMessagesByRoom) this.bus.sharedState.wingmanMessagesByRoom = {};
      if (!this.bus.sharedState.wingmanDraftsByRoom) this.bus.sharedState.wingmanDraftsByRoom = {};
    }

    window.addEventListener("resize", () => this.applyResponsiveMode());
    this._initAlertLifecycleListeners();
  }

  _initAlertLifecycleListeners() {
    if (typeof window === "undefined") return;
    const unlock = () => this._unlockAudio();
    window.addEventListener("pointerdown", unlock, { passive: true });
    window.addEventListener("keydown", unlock, { passive: true });
    const onFocusOrVisible = () => {
      if (typeof document !== "undefined" && document.visibilityState === "visible" && document.hasFocus()) {
        this.stopTitleFlash();
        this.bus?.emit("shell:focus_restored");
        this.refreshAlertIndicators();
      }
    };
    window.addEventListener("focus", onFocusOrVisible);
    document.addEventListener("visibilitychange", onFocusOrVisible);
  }

  _unlockAudio() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!this._audioCtx) this._audioCtx = new Ctx();
      if (this._audioCtx.state === "suspended") this._audioCtx.resume().catch(() => {});
    } catch (_) {}
  }

  playAttentionChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!this._audioCtx) this._audioCtx = new Ctx();
      if (this._audioCtx.state === "suspended") this._audioCtx.resume().catch(() => {});
      const ctx = this._audioCtx;
      const now = ctx.currentTime;
      const notes = [660, 880];
      notes.forEach((freq, idx) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + idx * 0.09);
        gain.gain.setValueAtTime(0.001, now + idx * 0.09);
        gain.gain.exponentialRampToValueAtTime(0.075, now + idx * 0.09 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0008, now + idx * 0.09 + 0.16);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + idx * 0.09);
        osc.stop(now + idx * 0.09 + 0.17);
      });
    } catch (_) {}
  }

  startTitleFlash(label = "🔔 Attention") {
    if (typeof document === "undefined") return;
    if (document.hasFocus() && document.visibilityState === "visible") return;
    const alertTitle = `${label} — ${this.baseDocumentTitle}`;
    if (this._titleFlashTimer) return;
    let showAlert = true;
    document.title = alertTitle;
    this._titleFlashTimer = setInterval(() => {
      if (document.hasFocus() && document.visibilityState === "visible") {
        this.stopTitleFlash();
        return;
      }
      showAlert = !showAlert;
      document.title = showAlert ? alertTitle : this.baseDocumentTitle;
    }, 1200);
  }

  stopTitleFlash() {
    if (this._titleFlashTimer) {
      clearInterval(this._titleFlashTimer);
      this._titleFlashTimer = null;
    }
    if (typeof document !== "undefined" && this.baseDocumentTitle) {
      document.title = this.baseDocumentTitle;
    }
  }

  handleAttentionEvent({ reason = "alert", priority = false } = {}) {
    this.refreshAlertIndicators();
    const isHiddenOrUnfocused = typeof document !== "undefined" && (!document.hasFocus() || document.hidden || document.visibilityState !== "visible");
    if (isHiddenOrUnfocused && priority) {
      const tag = reason === "approval" ? "🛑 Approval Needed" : (reason === "whisper" ? "🦉 New Whisper" : "🔔 Mentioned");
      this.startTitleFlash(tag);
      this.playAttentionChime();
    }
  }

  getSelectionStorageKey() {
    return `flock_shell_selection_v1_${this.client.principalId || "guest"}`;
  }

  _persistStickySelections() {
    if (this._hydratingSticky || !this.bus) return;
    const snapshot = {};
    for (const k of STICKY_SCALAR_KEYS) {
      const v = this.bus.getState(k, undefined);
      if (v !== undefined && v !== null && v !== "") snapshot[k] = v;
    }
    try {
      localStorage.setItem(this.getSelectionStorageKey(), JSON.stringify(snapshot));
    } catch (_) {}
  }

  switchToModuleTab(classPath, fallbackPreset = null) {
    const activeWs = this.getActiveWorkspace();
    if (activeWs && Array.isArray(activeWs.panels) && activeWs.panels.some(p => p.class_path === classPath)) {
      return true;
    }
    const targetWs = (this.workspaces || []).find(
      w => Array.isArray(w.panels) && w.panels.some(p => p.class_path === classPath)
    );
    if (targetWs) {
      const prevWs = activeWs;
      if (prevWs && targetWs) {
        const globalPanels = prevWs.panels.filter(p => p.pinnedGlobal);
        for (const gp of globalPanels) {
          const alreadyInNext = targetWs.panels.find(p => p.class_path === gp.class_path);
          if (!alreadyInNext) targetWs.panels.push({ ...gp });
          else Object.assign(alreadyInNext, { ...gp, pinnedGlobal: true });
        }
      }
      this.activeWorkspaceId = targetWs.id;
      this.activeMobilePanelId = null;
      this.saveWorkspaces();
      this.renderAll();
      this.bus?.emit("workspace:switched", this.getWorkspaceContext());
      return true;
    }
    if (fallbackPreset && typeof this.createWorkspaceFromPreset === "function") {
      this.createWorkspaceFromPreset(fallbackPreset);
      return true;
    }
    return false;
  }

  loadStickySelections() {
    if (!this.bus) return;
    this._hydratingSticky = true;
    try {
      const prevPid = this._lastStickyPrincipalId || null;
      const curPid = this.client?.principalId || "guest";
      if (prevPid && prevPid !== curPid) {
        this.bus.sharedState.chatMessagesByRoom = {};
        this.bus.sharedState.wingmanMessagesByRoom = {};
        this.bus.emit("principal:changed", { prevPid, curPid });
      }
      this._lastStickyPrincipalId = curPid;
      if (!this.bus.sharedState.chatMessagesByRoom) this.bus.sharedState.chatMessagesByRoom = {};
      if (!this.bus.sharedState.wingmanMessagesByRoom) this.bus.sharedState.wingmanMessagesByRoom = {};
      try {
        const savedChatDrafts = localStorage.getItem(`flock_chat_drafts_v1_${curPid}`);
        this.bus.sharedState.chatDraftsByRoom = savedChatDrafts ? JSON.parse(savedChatDrafts) : {};
      } catch (_) {
        this.bus.sharedState.chatDraftsByRoom = {};
      }
      try {
        const savedWmDrafts = localStorage.getItem(`flock_wingman_drafts_v1_${curPid}`);
        this.bus.sharedState.wingmanDraftsByRoom = savedWmDrafts ? JSON.parse(savedWmDrafts) : {};
      } catch (_) {
        this.bus.sharedState.wingmanDraftsByRoom = {};
      }
      // Clear previous principal's in-memory selection objects before hydrating new IDs
      for (const objKey of ["activeRoom", "activeWorkflow", "activeIdentity", "activeRole", "activeCognitiveProfile", "activeWorkpool", "activeSkill"]) {
        this.bus.setState(objKey, null);
      }
      for (const k of STICKY_SCALAR_KEYS) {
        this.bus.setState(k, null);
      }
      const raw = localStorage.getItem(this.getSelectionStorageKey());
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          for (const k of STICKY_SCALAR_KEYS) {
            if (parsed[k] !== undefined && parsed[k] !== null && parsed[k] !== "") {
              this.bus.setState(k, parsed[k]);
            }
          }
          if (!this.bus.getState("activeTrackerTicket") && parsed.activeTrackerTicketKey) {
            this.bus.setState("activeTrackerTicket", String(parsed.activeTrackerTicketKey));
          }
        }
      }
    } catch (_) {
    } finally {
      this._hydratingSticky = false;
    }
    this._bindStickySelectionListeners();
  }

  _bindStickySelectionListeners() {
    if (this._stickyBound || !this.bus) return;
    this._stickyBound = true;
    for (const k of STICKY_SCALAR_KEYS) {
      this.bus.on(`state:${k}`, () => this._persistStickySelections());
    }
    const objIdExtractors = [
      ["activeWorkflow", "activeWorkflowClassPath", (v) => v?._original_class_path || v?._server_class_path || v?.class_path || null],
      ["activeIdentity", "activeIdentityId", (v) => v?.principal_id || null],
      ["activeRole", "activeRoleId", (v) => v?.role_id || null],
      ["activeCognitiveProfile", "activeCognitiveProfileId", (v) => v?.profile_id || null],
      ["activeWorkpool", "activeWorkpoolId", (v) => (v && !v.__isNew ? (v.pool_id || null) : null)],
      ["activeSkill", "activeSkillId", (v) => v?.skill_id || null]
    ];
    for (const [objKey, idKey, extract] of objIdExtractors) {
      this.bus.on(`state:${objKey}`, (val) => {
        if (this._hydratingSticky) return;
        const nextId = val ? extract(val) : null;
        if (nextId !== this.bus.getState(idKey, null)) {
          this.bus.setState(idKey, nextId);
        }
      });
    }
    this.bus.on("state:unreadRooms", () => this.refreshAlertIndicators());
    this.bus.on("state:pendingApprovalCount", () => this.refreshAlertIndicators());
  }

  registerModule(classPath, legacyId, factory) {
    this.registry.set(classPath, factory);
    if (legacyId) this.registry.set(legacyId, factory);
  }

  getStorageKey() {
    return `flock_pub_ws_v1_${this.client.principalId || "guest"}`;
  }

  getAuthorizedModules() {
    return (this.client.uiModules || []).filter(m => {
      if (!m.enabled) return false;
      return hasCapability(this.client.capabilities, m.required_cap);
    });
  }

  loadWorkspaces() {
    this.loadStickySelections();
    const raw = localStorage.getItem(this.getStorageKey());
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed.workspaces) && parsed.workspaces.length > 0) {
          this.workspaces = parsed.workspaces;
          for (const ws of this.workspaces) {
            if (!ws.slotWidths) ws.slotWidths = { left: 275, right: 340, bottom: 230 };
            if (Array.isArray(ws.panels)) {
              const nextPanels = [];
              let hadLegacyBoard = false;
              let hadLegacyWorkpools = false;
              for (const p of ws.panels) {
                if (p.class_path === "ui.room.copilot") p.class_path = "ui.room.wingman";
                if (p.class_path === "ui.tracker.board") {
                  hadLegacyBoard = true;
                  continue;
                }
                if (p.class_path === "ui.cognition.workpools") {
                  hadLegacyWorkpools = true;
                  continue;
                }
                nextPanels.push(p);
              }
              if (hadLegacyBoard) {
                if (!nextPanels.some(p => p.class_path === "ui.tracker.list")) {
                  nextPanels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.tracker.list", mode: "docked", slot: "left", wide: false });
                }
                if (!nextPanels.some(p => p.class_path === "ui.tracker.detail")) {
                  nextPanels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.tracker.detail", mode: "docked", slot: "center", wide: false });
                }
              }
              if (hadLegacyWorkpools) {
                if (!nextPanels.some(p => p.class_path === "ui.cognition.workpool_list")) {
                  nextPanels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.cognition.workpool_list", mode: "docked", slot: "left", wide: false });
                }
                if (!nextPanels.some(p => p.class_path === "ui.cognition.workpool_editor")) {
                  nextPanels.push({ id: "pnl_" + Math.random().toString(36).slice(2, 9), class_path: "ui.cognition.workpool_editor", mode: "docked", slot: "center", wide: false });
                }
              }
              ws.panels = nextPanels;
            }
          }
          this.activeWorkspaceId = parsed.activeWorkspaceId || this.workspaces[0].id;
          this.activeMobilePanelId = parsed.activeMobilePanelId || null;
          return;
        }
      } catch (_) {}
    }
    this.workspaces = this.buildDefaultWorkspaces();
    this.activeWorkspaceId = this.workspaces[0].id;
    this.activeMobilePanelId = null;
    this.saveWorkspaces();
  }

  buildDefaultWorkspaces() {
    const tabs = [
      {
        id: "ws_rooms",
        name: "💬 Rooms & Chat",
        slotWidths: { left: 275, right: 340, bottom: 230 },
        panels: [
          { id: "pnl_room_list", class_path: "ui.room.list", mode: "docked", slot: "left", wide: false },
          { id: "pnl_room_chat", class_path: "ui.room.chat", mode: "docked", slot: "center", wide: false }
        ]
      }
    ];
    if (this.client.role === "admin") {
      tabs.push({
        id: "ws_arch",
        name: "🌳 Class & UI Studio",
        slotWidths: { left: 310, right: 340, bottom: 230 },
        panels: [
          { id: "pnl_class_exp", class_path: "ui.system.class_explorer", mode: "docked", slot: "left", wide: false },
          { id: "pnl_ui_ctrl", class_path: "ui.system.ui_control_panel", mode: "docked", slot: "center", wide: false }
        ]
      });
    }
    return tabs;
  }

  saveWorkspaces() {
    localStorage.setItem(this.getStorageKey(), JSON.stringify({
      activeWorkspaceId: this.activeWorkspaceId,
      activeMobilePanelId: this.activeMobilePanelId,
      workspaces: this.workspaces
    }));
  }

  getWorkspaceContext() {
    const ws = this.getActiveWorkspace();
    const activeRoom = this.bus.getState("activeRoom");
    const activeWf = this.bus.getState("activeWorkflow");
    const activeStepId = this.bus.getState("activeStepId") || this.bus.getState("selectedStepId");
    const activeIdent = this.bus.getState("activeIdentity");
    const activeRole = this.bus.getState("activeRole");
    const activeEng = this.bus.getState("activeCognitiveEngine");
    const activeProf = this.bus.getState("activeCognitiveProfile");
    const activeClassPath = this.bus.getState("activeClassPath");
    const userRole = (this.client && (this.client.role || this.client.roleId)) || this.bus.getState("selfRole") || null;
    return {
      workspace_tab: ws ? ws.name : "",
      open_modules: ws ? ws.panels.map(p => ({ class_path: p.class_path, slot: p.slot, mode: p.mode })) : [],
      active_room: activeRoom ? { room_id: activeRoom.room_id, name: activeRoom.name, type: activeRoom.type } : null,
      active_workflow: activeWf ? {
        class_path: activeWf.class_path,
        name: activeWf.name,
        tier: activeWf.tier,
        selected_step_id: activeStepId || null,
        step_ids: Array.isArray(activeWf.steps_json) ? activeWf.steps_json.map(s => s.id) : []
      } : null,
      active_identity: activeIdent ? { principal_id: activeIdent.principal_id, display_name: activeIdent.display_name, role: activeIdent.role, type: activeIdent.type } : null,
      active_role: activeRole ? { role_id: activeRole.role_id, display_name: activeRole.display_name } : null,
      active_cognitive_engine: activeEng ? { engine_id: activeEng.engine_id, name: activeEng.name, backend: activeEng.backend, model_name: activeEng.model_name } : null,
      active_cognitive_profile: activeProf ? { profile_id: activeProf.profile_id, name: activeProf.name, engine_id: activeProf.engine_id, model_name: activeProf.model_name } : null,
      active_class_path: activeClassPath || null,
      user_role: userRole,
      recent_errors: getClientErrorBuffer(10)
    };
  }

  getWorkspacePresets() {
    return [
      {
        id: "blank",
        title: "✨ Blank Custom Workspace",
        subtitle: "Empty canvas — double-click tab to rename",
        tabName: null,
        panels: []
      },
      {
        id: "rooms_collab",
        title: "💬 Rooms & Collaboration",
        subtitle: "Rooms List, Chat Stream, Artifacts, Controls & Anchors",
        tabName: "💬 Rooms & Chat",
        panels: [
          { class_path: "ui.room.list", slot: "left" },
          { class_path: "ui.room.chat", slot: "center" },
          { class_path: "ui.room.artifacts", slot: "right" },
          { class_path: "ui.room.moderation", slot: "right" },
          { class_path: "ui.room.anchors", slot: "right" }
        ]
      },
      {
        id: "workflow_studio",
        title: "🕸️ Workflow & Macro Studio",
        subtitle: "Directory, DAG Canvas, Step Inspector, Run Monitor & Wingman",
        tabName: "🕸️ Workflow Studio",
        panels: [
          { class_path: "ui.workflow.directory", slot: "left" },
          { class_path: "ui.workflow.dag_canvas", slot: "center" },
          { class_path: "ui.workflow.step_inspector", slot: "right" },
          { class_path: "ui.room.wingman", slot: "right" },
          { class_path: "ui.workflow.run_monitor", slot: "bottom" }
        ]
      },
      {
        id: "identity_cbac",
        title: "👥 Identity, Role & Skills Studio",
        subtitle: "Identities, Visual Card, 7-Axis Mechanics, Roles & Skills",
        tabName: "👥 Identity & Roles",
        panels: [
          { class_path: "ui.identity.directory", slot: "left" },
          { class_path: "ui.identity.role_list", slot: "left" },
          { class_path: "ui.identity.visual_card", slot: "center" },
          { class_path: "ui.identity.role_editor", slot: "center" },
          { class_path: "ui.identity.mechanics", slot: "right" }
        ]
      },
      {
        id: "cognition_studio",
        title: "🧠 Cognition & Skills Studio",
        subtitle: "Cognitive Profiles, Named Workpools, Hardware Profile Editor & Skills Studio",
        tabName: "🧠 Cognition & Skills",
        panels: [
          { class_path: "ui.cognition.engine_list", slot: "left" },
          { class_path: "ui.cognition.profile_list", slot: "left" },
          { class_path: "ui.cognition.workpool_list", slot: "left" },
          { class_path: "ui.cognition.skill_list", slot: "left" },
          { class_path: "ui.cognition.engine_editor", slot: "center" },
          { class_path: "ui.cognition.profile_editor", slot: "center" },
          { class_path: "ui.cognition.workpool_editor", slot: "center" },
          { class_path: "ui.cognition.prompt_simulator", slot: "center" },
          { class_path: "ui.cognition.skill_editor", slot: "right" }
        ]
      },
      {
        id: "system_ops",
        title: "🦅 System Operations & Topology",
        subtitle: "Flock-V Traffic Topology, Containers, Class Explorer & Logs",
        tabName: "🦅 System & Topology",
        panels: [
          { class_path: "ui.system.class_explorer", slot: "left" },
          { class_path: "ui.system.topology_rings", slot: "center" },
          { class_path: "ui.data.explorer", slot: "center" },
          { class_path: "ui.system.hypervisor", slot: "right" },
          { class_path: "ui.system.logs", slot: "bottom" }
        ]
      },
      {
        id: "tracker",
        title: "🐞 Issue & Feature Tracker",
        subtitle: "Report bugs (INC), request features (FEAT) & triage with Wingman",
        tabName: "🐞 Tracker",
        panels: [
          { class_path: "ui.tracker.list", slot: "left" },
          { class_path: "ui.tracker.detail", slot: "center" },
          { class_path: "ui.room.wingman", slot: "right" }
        ]
      },
      {
        id: "sdlc_builder",
        title: "🛠️ SDLC Workflow Builder",
        subtitle: "Autonomous Architect -> Developer -> Verifier -> Tester DAG Synthesis & Approvals (Admin)",
        tabName: "🛠️ SDLC Builder",
        panels: [
          { class_path: "ui.sdlc.jobs", slot: "left" },
          { class_path: "ui.sdlc.detail", slot: "center" },
          { class_path: "ui.workflow.approvals", slot: "right" }
        ]
      }
    ];
  }

  createWorkspaceFromPreset(presetId = "blank") {
    const presets = this.getWorkspacePresets();
    const preset = presets.find(p => p.id === presetId) || presets[0];
    const authSet = new Set(this.getAuthorizedModules().map(m => m.class_path));

    // Next sequential default name ("Workspace N") if blank/custom
    let nextNum = this.workspaces.length + 1;
    while (this.workspaces.some(w => w.name === `Workspace ${nextNum}`)) {
      nextNum++;
    }
    const tabName = preset.tabName || `Workspace ${nextNum}`;
    const panels = (preset.panels || [])
      .filter(p => authSet.has(p.class_path))
      .map(p => ({
        id: "pnl_" + Math.random().toString(36).slice(2, 9),
        class_path: p.class_path,
        mode: "docked",
        slot: p.slot || "center",
        wide: false,
        x: 120,
        y: 90,
        w: 580,
        h: 460
      }));

    const newWs = {
      id: "ws_" + Math.random().toString(36).slice(2, 9),
      name: tabName,
      slotWidths: { left: 280, right: 360, bottom: 230 },
      panels
    };
    const prevWs = this.getActiveWorkspace();
    if (prevWs) {
      for (const gp of prevWs.panels.filter(p => p.pinnedGlobal)) {
        if (!newWs.panels.some(p => p.class_path === gp.class_path)) {
          newWs.panels.push({ ...gp });
        }
      }
    }
    this.workspaces.push(newWs);
    this.activeWorkspaceId = newWs.id;
    this.saveWorkspaces();
    this.renderAll();
  }

  hasWorkspaceModule(ws, classPath) {
    return Boolean(ws && Array.isArray(ws.panels) && ws.panels.some(p => p.class_path === classPath));
  }

  hasAnyWorkspaceWithModule(classPath) {
    return (this.workspaces || []).some(ws => this.hasWorkspaceModule(ws, classPath));
  }

  hasVisibleModule(classPath) {
    const ws = this.getActiveWorkspace();
    if (!ws || !Array.isArray(ws.panels)) return false;
    const panel = ws.panels.find(p => p.class_path === classPath);
    if (!panel) return false;
    if (this.rootEl && this.rootEl.classList.contains("is-mobile")) {
      return panel.id === this.activeMobilePanelId;
    }
    return true;
  }

  getAlertFlags() {
    const unreadMap = this.bus?.getState("unreadRooms", {}) || {};
    const unreadEntries = Object.values(unreadMap);
    const hasUnreadChat = unreadEntries.some(e => Number(e?.count || 0) > 0);
    const hasUnreadPriority = unreadEntries.some(e => Number(e?.count || 0) > 0 && Boolean(e?.priority));
    const canViewApprovals = hasCapability(this.client.capabilities, "ui.workflow.approvals");
    const pendingApprovalCount = canViewApprovals ? Number(this.bus?.getState("pendingApprovalCount", 0) || 0) : 0;
    const hasApprovals = pendingApprovalCount > 0;
    return { hasUnreadChat, hasUnreadPriority, hasApprovals };
  }

  refreshAlertIndicators() {
    const { hasUnreadChat, hasUnreadPriority, hasApprovals } = this.getAlertFlags();
    const approvalsPresentAnywhere = this.hasAnyWorkspaceWithModule("ui.workflow.approvals");

    if (this.tabBarEl) {
      this.tabBarEl.querySelectorAll(".ws-tab").forEach(tabEl => {
        const ws = (this.workspaces || []).find(w => w.id === tabEl.dataset.wsId);
        const hasChatMod = this.hasWorkspaceModule(ws, "ui.room.chat");
        const hasApprMod = this.hasWorkspaceModule(ws, "ui.workflow.approvals");
        const showAttention = (hasChatMod && hasUnreadPriority) || (hasApprMod && hasApprovals);
        const showChatGlow = !showAttention && hasChatMod && hasUnreadChat;
        tabEl.classList.toggle("alert-attention", showAttention);
        tabEl.classList.toggle("alert-chat", showChatGlow);
      });
    }

    const addBtn = typeof document !== "undefined" ? document.getElementById("add-module-btn") : null;
    if (addBtn) {
      addBtn.classList.toggle("alert-attention", Boolean(hasApprovals && !approvalsPresentAnywhere));
    }
    if (this.moduleMenuEl) {
      this.moduleMenuEl.querySelectorAll('.mod-menu-item[data-classpath="ui.workflow.approvals"]').forEach(el => {
        el.classList.toggle("alert-attention", Boolean(hasApprovals && !approvalsPresentAnywhere));
      });
    }

    if (this.mobileNavEl) {
      const ws = this.getActiveWorkspace();
      this.mobileNavEl.querySelectorAll(".mob-nav-btn").forEach(btn => {
        const pnl = ws?.panels?.find(p => p.id === btn.dataset.pid);
        const isChat = pnl?.class_path === "ui.room.chat";
        const isAppr = pnl?.class_path === "ui.workflow.approvals";
        const attn = (isChat && hasUnreadPriority) || (isAppr && hasApprovals);
        btn.classList.toggle("alert-attention", attn);
        btn.classList.toggle("alert-chat", !attn && isChat && hasUnreadChat);
      });
    }
  }

  getActiveWorkspace() {
    return this.workspaces.find(w => w.id === this.activeWorkspaceId) || this.workspaces[0];
  }

  renderAll() {
    this.renderTabs();
    this.renderAddModuleMenu();
    this.renderActiveWorkspace();
    this.refreshAlertIndicators();
  }

  renderTabs() {
    if (!this.tabBarEl) return;
    const html = this.workspaces.map(ws => {
      const isAct = ws.id === this.activeWorkspaceId;
      return `
        <div class="ws-tab ${isAct ? "active" : ""}" data-ws-id="${ws.id}">
          <span class="ws-tab-title" title="Double-click to rename">${escapeHtml(ws.name)}</span>
          ${this.workspaces.length > 1 ? `<button class="ws-tab-close" data-close-id="${ws.id}" title="Close Workspace">×</button>` : ""}
        </div>
      `;
    }).join("") + `
      <button id="ws-new-tab-btn" class="ws-tab-add" type="button" title="Add Blank or Preset Workspace Tab">+ Workspace ▾</button>
    `;

    this.tabBarEl.innerHTML = html;

    this.tabBarEl.querySelectorAll(".ws-tab").forEach(tabEl => {
      const wsId = tabEl.dataset.wsId;
      tabEl.addEventListener("click", (e) => {
        if (e.target.closest(".ws-tab-close")) return;
        if (this.activeWorkspaceId !== wsId) {
          const prevWs = this.getActiveWorkspace();
          const nextWs = this.workspaces.find(w => w.id === wsId);
          if (prevWs && nextWs) {
            const globalPanels = prevWs.panels.filter(p => p.pinnedGlobal);
            for (const gp of globalPanels) {
              const alreadyInNext = nextWs.panels.find(p => p.class_path === gp.class_path);
              if (!alreadyInNext) {
                nextWs.panels.push({ ...gp });
              } else {
                Object.assign(alreadyInNext, {
                  id: gp.id,
                  mode: gp.mode,
                  slot: gp.slot,
                  wide: gp.wide,
                  x: gp.x,
                  y: gp.y,
                  w: gp.w,
                  h: gp.h,
                  normalW: gp.normalW,
                  pinnedGlobal: true
                });
              }
            }
          }
          this.activeWorkspaceId = wsId;
          this.activeMobilePanelId = null;
          this.saveWorkspaces();
          this.renderAll();
          this.bus.emit("workspace:switched", this.getWorkspaceContext());
        }
      });
      tabEl.addEventListener("dblclick", async () => {
        const ws = this.workspaces.find(w => w.id === wsId);
        if (!ws) return;
        const nextName = await uiPrompt({
          title: "Rename Workspace Tab",
          message: "Workspace tab name:",
          defaultValue: ws.name,
          confirmLabel: "Rename"
        });
        if (nextName && nextName.trim()) {
          ws.name = nextName.trim();
          this.saveWorkspaces();
          this.renderTabs();
        }
      });
    });

    this.tabBarEl.querySelectorAll(".ws-tab-close").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const closeId = btn.dataset.closeId;
        if (this.workspaces.length <= 1) return;
        this.workspaces = this.workspaces.filter(w => w.id !== closeId);
        if (this.activeWorkspaceId === closeId) {
          this.activeWorkspaceId = this.workspaces[0].id;
        }
        this.saveWorkspaces();
        this.renderAll();
      });
    });

    const newBtn = this.tabBarEl.querySelector("#ws-new-tab-btn");
    if (newBtn) {
      let presetMenu = document.getElementById("ws-preset-floating-menu");
      if (!presetMenu) {
        presetMenu = document.createElement("div");
        presetMenu.id = "ws-preset-floating-menu";
        presetMenu.style.cssText = "display:none;position:fixed;width:315px;background:#0f1629;border:1px solid var(--border);border-radius:10px;padding:8px;z-index:9999;box-shadow:0 18px 42px rgba(0,0,0,0.82);flex-direction:column;gap:5px;";
        document.body.appendChild(presetMenu);
      }

      const authSet = new Set(this.getAuthorizedModules().map(m => m.class_path));
      const presets = this.getWorkspacePresets().filter(p => p.id === "blank" || p.panels.some(pnl => authSet.has(pnl.class_path)));
      presetMenu.innerHTML = presets.map((p, idx) => `
        <button type="button" class="ws-preset-item" data-preset-id="${escapeHtml(p.id)}" style="display:flex;flex-direction:column;align-items:flex-start;gap:2px;width:100%;padding:8px 10px;border-radius:7px;background:${idx === 0 ? "rgba(99,102,241,0.16)" : "rgba(255,255,255,0.03)"};border:1px solid ${idx === 0 ? "rgba(99,102,241,0.45)" : "var(--border)"};color:var(--text);cursor:pointer;text-align:left;">
          <span style="font-size:0.79rem;font-weight:700;">${escapeHtml(p.title)}</span>
          <span style="font-size:0.68rem;color:var(--muted);">${escapeHtml(p.subtitle)}</span>
        </button>
      `).join("");

      presetMenu.querySelectorAll(".ws-preset-item").forEach(itemBtn => {
        itemBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          presetMenu.style.display = "none";
          this.createWorkspaceFromPreset(itemBtn.dataset.presetId);
        });
      });

      newBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        const isOpen = presetMenu.style.display === "flex";
        if (isOpen) {
          presetMenu.style.display = "none";
          return;
        }
        const rect = newBtn.getBoundingClientRect();
        const leftPos = Math.min(window.innerWidth - 330, Math.max(8, rect.left));
        presetMenu.style.left = `${leftPos}px`;
        presetMenu.style.top = `${rect.bottom + 6}px`;
        presetMenu.style.display = "flex";
      });

      if (!this._boundPresetOutsideClick) {
        this._boundPresetOutsideClick = true;
        document.addEventListener("click", (e) => {
          const menu = document.getElementById("ws-preset-floating-menu");
          if (menu && !e.target.closest("#ws-preset-floating-menu") && !e.target.closest("#ws-new-tab-btn")) {
            menu.style.display = "none";
          }
        });
      }
    }
  }

  renderAddModuleMenu() {
    if (!this.moduleMenuEl) return;
    const authMods = this.getAuthorizedModules();
    const byCat = {};
    for (const m of authMods) {
      const cat = m.category || "General";
      if (!byCat[cat]) byCat[cat] = [];
      byCat[cat].push(m);
    }

    const catEntries = Object.entries(byCat);
    const groupsHtml = catEntries.map(([cat, list], idx) => {
      const items = list.map(m => {
        const isImpl = this.registry.has(m.class_path);
        return `
          <button type="button" class="mod-menu-item" data-classpath="${escapeHtml(m.class_path)}" data-slot="${escapeHtml(m.default_slot || "center")}" style="display:flex;align-items:center;justify-content:space-between;gap:10px;width:100%;padding:8px 10px;border-radius:7px;background:rgba(255,255,255,0.03);border:1px solid var(--border);cursor:pointer;text-align:left;box-sizing:border-box;">
            <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1;">
              <span style="font-size:1.05rem;width:22px;text-align:center;flex-shrink:0;">${escapeHtml(m.icon || "🧩")}</span>
              <div style="display:flex;flex-direction:column;min-width:0;gap:2px;">
                <span class="mod-item-title" style="font-size:0.8rem;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(m.title)}</span>
                <span class="mod-item-cp" style="font-size:0.68rem;color:var(--muted);font-family:monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(m.class_path)}</span>
              </div>
            </div>
            <span class="mod-badge ${isImpl ? "live" : "stub"}" style="white-space:nowrap;flex-shrink:0;padding:3px 9px;font-size:0.71rem;font-weight:600;">${isImpl ? "+ Add" : "Preview"}</span>
          </button>
        `;
      }).join("");
      return `
        <div class="mod-cat-group" data-cat="${escapeHtml(cat)}" style="display:flex;flex-direction:column;gap:5px;${idx > 0 ? "margin-top:10px;padding-top:10px;border-top:1px solid rgba(148,163,184,0.16);" : ""}">
          <div class="mod-cat-hdr" style="font-size:0.7rem;font-weight:800;text-transform:uppercase;letter-spacing:0.06em;color:#60a5fa;padding:2px 4px 4px 4px;">
            ${escapeHtml(cat)}
          </div>
          ${items}
        </div>
      `;
    }).join("");

    this.moduleMenuEl.innerHTML = `
      <div class="mod-search-bar" style="position:sticky;top:0;background:#0f1629;z-index:10;padding:4px 0 8px 0;margin-bottom:6px;border-bottom:1px solid rgba(148,163,184,0.16);">
        <input type="text" id="ws-mod-search" placeholder="🔍 Search modules by name, class, or domain..." autocomplete="off" style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;padding:6px 9px;color:var(--text);font-size:0.78rem;outline:none;" />
      </div>
      <div class="mod-menu-list">
        ${groupsHtml || `<div style="padding:10px;color:var(--muted);font-size:0.78rem;">No modules enabled for your role.</div>`}
      </div>
      <div id="ws-mod-empty" style="display:none;padding:16px;text-align:center;color:var(--muted);font-size:0.78rem;">No matching modules found.</div>
    `;

    const searchInp = this.moduleMenuEl.querySelector("#ws-mod-search");
    const emptyEl = this.moduleMenuEl.querySelector("#ws-mod-empty");
    if (searchInp) {
      searchInp.addEventListener("click", (e) => e.stopPropagation());
      searchInp.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          this.moduleMenuEl.classList.remove("open");
        }
      });
      searchInp.addEventListener("input", () => {
        const query = searchInp.value.trim().toLowerCase();
        let totalVisible = 0;
        this.moduleMenuEl.querySelectorAll(".mod-cat-group").forEach(groupEl => {
          let groupVisible = 0;
          const catName = (groupEl.dataset.cat || "").toLowerCase();
          groupEl.querySelectorAll(".mod-menu-item").forEach(itemEl => {
            const title = (itemEl.querySelector(".mod-item-title")?.textContent || "").toLowerCase();
            const cp = (itemEl.dataset.classpath || "").toLowerCase();
            const textMatch = !query || title.includes(query) || cp.includes(query) || catName.includes(query);
            itemEl.style.display = textMatch ? "flex" : "none";
            if (textMatch) groupVisible++;
          });
          groupEl.style.display = groupVisible > 0 ? "flex" : "none";
          totalVisible += groupVisible;
        });
        if (emptyEl) {
          emptyEl.style.display = totalVisible === 0 ? "block" : "none";
        }
      });
    }

    this.moduleMenuEl.querySelectorAll(".mod-menu-item").forEach(btn => {
      btn.addEventListener("click", () => {
        const classPath = btn.dataset.classpath;
        const slot = btn.dataset.slot || "center";
        this.addPanelToActiveWorkspace(classPath, slot);
        this.moduleMenuEl.classList.remove("open");
      });
    });
    this.refreshAlertIndicators();
  }

  toggleFloatingWingman() {
    const ws = this.getActiveWorkspace();
    if (!ws) return;
    let existing = ws.panels.find(p => p.class_path === "ui.room.wingman");
    if (existing) {
      existing.mode = "floating";
      existing.x = existing.x || Math.max(40, window.innerWidth - 450);
      existing.y = existing.y || 68;
      existing.w = existing.w || 410;
      existing.h = existing.h || 540;
      this.activeMobilePanelId = existing.id;
      this.saveWorkspaces();
      this.reparentPanelsInActiveWorkspace();
      const live = this.livePanels.get(existing.id);
      if (live && live.el) {
        live.el.style.zIndex = String(++this.zIndexCounter);
        const inp = live.el.querySelector("#cp-input");
        if (inp) inp.focus();
      }
      return;
    }
    const newPanel = {
      id: "pnl_" + Math.random().toString(36).slice(2, 9),
      class_path: "ui.room.wingman",
      mode: "floating",
      slot: "right",
      wide: false,
      pinnedGlobal: true,
      x: Math.max(40, window.innerWidth - 450),
      y: 68,
      w: 410,
      h: 540,
      normalW: 410
    };
    ws.panels.push(newPanel);
    this.activeMobilePanelId = newPanel.id;
    this.saveWorkspaces();
    this.renderActiveWorkspace();
    const live = this.livePanels.get(newPanel.id);
    if (live && live.el) {
      const inp = live.el.querySelector("#cp-input");
      if (inp) inp.focus();
    }
  }

  addPanelToActiveWorkspace(classPath, slot = "center") {
    const ws = this.getActiveWorkspace();
    if (!ws) return;
    const existing = ws.panels.find(p => p.class_path === classPath);
    if (existing) {
      this.activeMobilePanelId = existing.id;
      this.renderActiveWorkspace();
      return;
    }
    const newPanel = {
      id: "pnl_" + Math.random().toString(36).slice(2, 9),
      class_path: classPath,
      mode: "docked",
      slot: slot,
      wide: false,
      x: 120,
      y: 90,
      w: 580,
      h: 460
    };
    ws.panels.push(newPanel);
    this.activeMobilePanelId = newPanel.id;
    this.saveWorkspaces();
    this.renderActiveWorkspace();
    this.refreshAlertIndicators();
    this.bus?.emit("workspace:panels_changed", this.getWorkspaceContext());
  }

  removePanel(panelId) {
    const ws = this.getActiveWorkspace();
    if (!ws) return;
    const targetPnl = ws.panels.find(p => p.id === panelId);
    for (const w of this.workspaces) {
      w.panels = w.panels.filter(p => p.id !== panelId && !(targetPnl && targetPnl.pinnedGlobal && p.class_path === targetPnl.class_path));
    }
    const live = this.livePanels.get(panelId);
    if (live) {
      if (live.ro) live.ro.disconnect();
      if (live.instance && typeof live.instance.unmount === "function") {
        try { live.instance.unmount(); } catch (_) {}
      }
      live.el.remove();
      this.livePanels.delete(panelId);
    }
    this.saveWorkspaces();
    this.renderActiveWorkspace();
    this.refreshAlertIndicators();
    this.bus?.emit("workspace:panels_changed", this.getWorkspaceContext());
  }

  getDockedPanelsInSlot(ws, slotName) {
    if (!ws || !Array.isArray(ws.panels)) return [];
    const target = slotName || "center";
    return ws.panels.filter(p => p.mode !== "floating" && (p.slot || "center") === target);
  }

  movePanelToSlot(panelId, targetSlot, insertBeforePanelId = null) {
    const ws = this.getActiveWorkspace();
    if (!ws || !Array.isArray(ws.panels)) return false;
    const idx = ws.panels.findIndex(p => p.id === panelId);
    if (idx === -1) return false;
    const [panelCfg] = ws.panels.splice(idx, 1);
    const nextSlot = targetSlot || panelCfg.slot || "center";
    panelCfg.mode = "docked";
    panelCfg.slot = nextSlot;

    if (insertBeforePanelId && insertBeforePanelId !== panelId) {
      const targetIdx = ws.panels.findIndex(
        p => p.id === insertBeforePanelId && p.mode !== "floating" && (p.slot || "center") === nextSlot
      );
      if (targetIdx !== -1) {
        ws.panels.splice(targetIdx, 0, panelCfg);
      } else {
        ws.panels.push(panelCfg);
      }
    } else {
      ws.panels.push(panelCfg);
    }

    const live = this.livePanels.get(panelId);
    if (live && live.el && typeof live.el.querySelector === "function") {
      const slotSelEl = live.el.querySelector(".pnl-slot-select");
      if (slotSelEl) slotSelEl.value = nextSlot;
    }

    this.saveWorkspaces();
    this.reparentPanelsInActiveWorkspace();
    if (this.bus && typeof this.bus.emit === "function" && typeof this.bus.getState === "function") {
      this.bus.emit("workspace:panels_changed", this.getWorkspaceContext());
    }
    return true;
  }

  movePanelInSlot(panelId, delta) {
    const ws = this.getActiveWorkspace();
    if (!ws || !Array.isArray(ws.panels)) return false;
    const panelCfg = ws.panels.find(p => p.id === panelId);
    if (!panelCfg || panelCfg.mode === "floating") return false;
    const slotPanels = this.getDockedPanelsInSlot(ws, panelCfg.slot || "center");
    const pos = slotPanels.findIndex(p => p.id === panelId);
    const step = Number(delta) < 0 ? -1 : 1;
    const targetPos = pos + step;
    if (pos === -1 || targetPos < 0 || targetPos >= slotPanels.length) return false;
    const idxA = ws.panels.findIndex(p => p.id === slotPanels[pos].id);
    const idxB = ws.panels.findIndex(p => p.id === slotPanels[targetPos].id);
    if (idxA === -1 || idxB === -1) return false;
    [ws.panels[idxA], ws.panels[idxB]] = [ws.panels[idxB], ws.panels[idxA]];
    this.saveWorkspaces();
    this.reparentPanelsInActiveWorkspace();
    if (this.bus && typeof this.bus.emit === "function" && typeof this.bus.getState === "function") {
      this.bus.emit("workspace:panels_changed", this.getWorkspaceContext());
    }
    return true;
  }

  syncPanelHeaderButtons(panelEl, panelCfg) {
    const dockBtn = panelEl.querySelector(".pnl-btn-dock");
    const wideBtn = panelEl.querySelector(".pnl-btn-wide");
    const pinGlobalBtn = panelEl.querySelector(".pnl-btn-global");
    const upBtn = panelEl.querySelector(".pnl-btn-up");
    const downBtn = panelEl.querySelector(".pnl-btn-down");
    const slotSelEl = panelEl.querySelector(".pnl-slot-select");
    if (slotSelEl) {
      slotSelEl.value = panelCfg.slot || "center";
    }
    if (upBtn && downBtn) {
      if (panelCfg.mode === "floating") {
        upBtn.style.display = "none";
        downBtn.style.display = "none";
      } else {
        const ws = this.getActiveWorkspace();
        const slotPanels = this.getDockedPanelsInSlot(ws, panelCfg.slot || "center");
        const pos = slotPanels.findIndex(p => p.id === panelCfg.id);
        const showReorder = slotPanels.length > 1 && pos !== -1;
        upBtn.style.display = showReorder ? "inline-flex" : "none";
        downBtn.style.display = showReorder ? "inline-flex" : "none";
        upBtn.disabled = pos <= 0;
        downBtn.disabled = pos === -1 || pos >= slotPanels.length - 1;
        upBtn.style.opacity = upBtn.disabled ? "0.35" : "";
        downBtn.style.opacity = downBtn.disabled ? "0.35" : "";
      }
    }
    if (dockBtn) {
      dockBtn.textContent = panelCfg.mode === "floating" ? "📌 Dock" : "❐ Float";
      dockBtn.title = panelCfg.mode === "floating" ? "Snap panel back into workspace dock" : "Tear off into floating window";
    }
    if (wideBtn) {
      wideBtn.style.display = "inline-flex";
      wideBtn.classList.toggle("active", Boolean(panelCfg.wide));
      wideBtn.textContent = "↔ Wide";
      if (panelCfg.slot === "bottom") {
        wideBtn.title = panelCfg.wide
          ? "Constrain Bottom Dock to center column between left & right sidebars"
          : "Expand Bottom Dock to full screen width across left & right sidebars";
      } else {
        wideBtn.title = "Toggle Wide / Normal Frame";
      }
    }
    if (pinGlobalBtn) {
      const isGlobal = Boolean(panelCfg.pinnedGlobal);
      pinGlobalBtn.classList.toggle("active", isGlobal);
      pinGlobalBtn.textContent = isGlobal ? "🌐 Follow Tabs" : "⚓ Tab Only";
      pinGlobalBtn.title = isGlobal
        ? "Wingman follows you across all Workspace Tabs (click to anchor to this tab only)"
        : "Wingman is anchored to this Workspace Tab only (click to follow across all tabs)";
      pinGlobalBtn.style.borderColor = isGlobal ? "rgba(56,189,248,0.55)" : "";
      pinGlobalBtn.style.color = isGlobal ? "#7dd3fc" : "";
    }
    panelEl.classList.toggle("is-wide", Boolean(panelCfg.wide));
    panelEl.classList.toggle("is-floating", panelCfg.mode === "floating");
    panelEl.classList.toggle("is-docked", panelCfg.mode !== "floating");

    if (panelCfg.mode === "floating") {
      const baseW = panelCfg.normalW || panelCfg.w || 580;
      const targetW = panelCfg.wide ? Math.max(baseW, 880) : baseW;
      const targetH = panelCfg.h || 460;
      panelEl.style.left = `${panelCfg.x ?? 120}px`;
      panelEl.style.top = `${panelCfg.y ?? 80}px`;
      panelEl.style.width = `${targetW}px`;
      panelEl.style.height = `${targetH}px`;
      panelEl.style.zIndex = String(++this.zIndexCounter);
    } else {
      panelEl.style.left = "";
      panelEl.style.top = "";
      panelEl.style.width = "";
      panelEl.style.height = "";
    }
  }

  getOrCreatePanelElement(panelCfg) {
    if (this.livePanels.has(panelCfg.id)) {
      const entry = this.livePanels.get(panelCfg.id);
      this.syncPanelHeaderButtons(entry.el, panelCfg);
      return entry.el;
    }

    const modMeta = (this.client.uiModules || []).find(m => m.class_path === panelCfg.class_path) || {
      class_path: panelCfg.class_path,
      title: panelCfg.class_path,
      icon: "🧩"
    };

    const panelEl = document.createElement("section");
    panelEl.className = "ws-panel";
    panelEl.dataset.panelId = panelCfg.id;
    panelEl.dataset.classpath = panelCfg.class_path;

    panelEl.innerHTML = `
      <div class="ws-panel-hdr">
        <div class="ws-panel-grip" title="Drag to tear off or reposition">
          <span class="grip-dots">⠿</span>
          <span>${escapeHtml(modMeta.icon || "🧩")}</span>
          <span class="ws-panel-title">${escapeHtml(modMeta.title)}</span>
          <span class="ws-panel-cp">${escapeHtml(panelCfg.class_path)}</span>
        </div>
        <div class="ws-panel-actions">
          <button type="button" class="pnl-btn pnl-btn-up" title="Move Panel Up in Slot">▲</button>
          <button type="button" class="pnl-btn pnl-btn-down" title="Move Panel Down in Slot">▼</button>
          <select class="pnl-slot-select" title="Dock Slot">
            <option value="left" ${panelCfg.slot === "left" ? "selected" : ""}>Left</option>
            <option value="center" ${panelCfg.slot === "center" ? "selected" : ""}>Center</option>
            <option value="right" ${panelCfg.slot === "right" ? "selected" : ""}>Right</option>
            <option value="bottom" ${panelCfg.slot === "bottom" ? "selected" : ""}>Bottom</option>
          </select>
          ${panelCfg.class_path === "ui.room.wingman" ? `<button type="button" class="pnl-btn pnl-btn-global" title="Toggle Follow Tabs vs Tab Only">🌐 Follow Tabs</button>` : ""}
          <button type="button" class="pnl-btn pnl-btn-wide" title="Toggle Wide Frame">↔ Wide</button>
          <button type="button" class="pnl-btn pnl-btn-dock" title="Dock / Float">❐ Float</button>
          <button type="button" class="pnl-btn pnl-btn-close" title="Close Module">×</button>
        </div>
      </div>
      <div class="ws-panel-body"></div>
    `;

    const bodyEl = panelEl.querySelector(".ws-panel-body");
    const factory = this.registry.get(panelCfg.class_path);
    let instance = null;
    if (factory) {
      instance = factory({ client: this.client, bus: this.bus, panelCfg });
    } else {
      bodyEl.innerHTML = `<div style="padding:20px;color:var(--muted);font-size:0.84rem;"><b>${escapeHtml(modMeta.title)}</b> (<code>${escapeHtml(panelCfg.class_path)}</code>) is registered and queued for next module migration pass.</div>`;
    }

    // Track manual user resize on floating panels without overwriting normalW during wide mode
    const ro = new ResizeObserver(() => {
      if (panelCfg.mode === "floating" && panelEl.offsetWidth > 120 && panelEl.offsetHeight > 100) {
        panelCfg.h = panelEl.offsetHeight;
        if (!panelCfg.wide) {
          panelCfg.w = panelEl.offsetWidth;
          panelCfg.normalW = panelEl.offsetWidth;
        }
      }
    });
    ro.observe(panelEl);

    panelEl.addEventListener("mousedown", () => {
      if (panelCfg.mode === "floating") {
        panelEl.style.zIndex = String(++this.zIndexCounter);
      }
    });

    panelEl.addEventListener("mouseup", () => {
      if (panelCfg.mode === "floating" && panelEl.offsetWidth > 120 && panelEl.offsetHeight > 100) {
        panelCfg.h = panelEl.offsetHeight;
        if (!panelCfg.wide) {
          panelCfg.w = panelEl.offsetWidth;
          panelCfg.normalW = panelEl.offsetWidth;
        }
        this.saveWorkspaces();
      }
    });

    const upBtn = panelEl.querySelector(".pnl-btn-up");
    if (upBtn) {
      upBtn.addEventListener("click", () => {
        this.movePanelInSlot(panelCfg.id, -1);
      });
    }
    const downBtn = panelEl.querySelector(".pnl-btn-down");
    if (downBtn) {
      downBtn.addEventListener("click", () => {
        this.movePanelInSlot(panelCfg.id, 1);
      });
    }

    const slotSel = panelEl.querySelector(".pnl-slot-select");
    slotSel.addEventListener("change", () => {
      this.movePanelToSlot(panelCfg.id, slotSel.value, null);
    });

    const pinGlobalBtn = panelEl.querySelector(".pnl-btn-global");
    if (pinGlobalBtn) {
      pinGlobalBtn.addEventListener("click", () => {
        panelCfg.pinnedGlobal = !panelCfg.pinnedGlobal;
        if (!panelCfg.pinnedGlobal) {
          // Remove from other tabs when anchored to current tab only
          const curWsId = this.activeWorkspaceId;
          for (const w of this.workspaces) {
            if (w.id !== curWsId) {
              w.panels = w.panels.filter(p => p.id !== panelCfg.id && p.class_path !== "ui.room.wingman");
            }
          }
        }
        this.saveWorkspaces();
        this.syncPanelHeaderButtons(panelEl, panelCfg);
      });
    }

    const wideBtn = panelEl.querySelector(".pnl-btn-wide");
    wideBtn.addEventListener("click", () => {
      const nextWide = !panelCfg.wide;
      if (nextWide) {
        panelCfg.normalW = panelCfg.w || panelEl.offsetWidth || 520;
        panelCfg.wide = true;
      } else {
        panelCfg.wide = false;
        panelCfg.w = panelCfg.normalW || 520;
      }

      // Guard 2: If panel is in bottom slot, sync wide boolean across all bottom-slot panels in active workspace
      if (panelCfg.slot === "bottom") {
        const ws = this.getActiveWorkspace();
        if (ws && Array.isArray(ws.panels)) {
          ws.panels.forEach(p => {
            if (p.mode !== "floating" && p.slot === "bottom") {
              p.wide = nextWide;
              const live = this.livePanels.get(p.id);
              if (live && live.el) this.syncPanelHeaderButtons(live.el, p);
            }
          });
        }
      }

      this.saveWorkspaces();
      this.syncPanelHeaderButtons(panelEl, panelCfg);
      this.reparentPanelsInActiveWorkspace();
    });

    const dockBtn = panelEl.querySelector(".pnl-btn-dock");
    dockBtn.addEventListener("click", () => {
      panelCfg.mode = panelCfg.mode === "floating" ? "docked" : "floating";
      this.saveWorkspaces();
      this.reparentPanelsInActiveWorkspace();
    });

    panelEl.querySelector(".pnl-btn-close").addEventListener("click", () => {
      this.removePanel(panelCfg.id);
    });

    // Grip drag: supports tear-off to float AND drag-to-edge snap docking (Left / Right / Bottom / Center)
    const grip = panelEl.querySelector(".ws-panel-grip");
    grip.addEventListener("mousedown", (e) => {
      if (window.innerWidth < 1024) return;
      if (e.target.closest("button") || e.target.closest("select")) return;
      e.preventDefault();
      const startX = e.clientX;
      const startY = e.clientY;
      const rect = panelEl.getBoundingClientRect();
      if (panelCfg.mode === "floating") {
        panelCfg.w = rect.width;
        panelCfg.h = rect.height;
      }
      let moved = false;
      let pendingDockSlot = null;
      let pendingInsertBeforeId = null;
      let dockPreviewEl = null;

      const ensureDockPreview = () => {
        if (!dockPreviewEl) {
          dockPreviewEl = document.createElement("div");
          dockPreviewEl.style.cssText = "position:fixed;z-index:9999;pointer-events:none;background:rgba(56,189,248,0.16);border:2px dashed #38bdf8;border-radius:10px;display:none;align-items:center;justify-content:center;color:#e0f2fe;font-weight:800;font-size:0.88rem;font-family:monospace;backdrop-filter:blur(4px);transition:all 0.08s ease;";
          document.body.appendChild(dockPreviewEl);
        }
        return dockPreviewEl;
      };

      const findIntraSlotInsertTarget = (slotName, clientY) => {
        const slotEl = this.rootEl?.querySelector?.(`.ws-slot[data-slot="${slotName}"]`);
        if (!slotEl || typeof slotEl.getBoundingClientRect !== "function") {
          return { insertBeforeId: null, previewBox: null, posLabel: "" };
        }
        const dockedEls = Array.from(slotEl.children || []).filter(el => {
          const isPanel = el.classList ? (el.classList.contains("ws-panel") && el.classList.contains("is-docked")) : Boolean(el.dataset?.panelId);
          return isPanel && el.dataset?.panelId !== panelCfg.id && typeof el.getBoundingClientRect === "function";
        });
        if (dockedEls.length === 0) {
          return { insertBeforeId: null, previewBox: null, posLabel: "" };
        }
        for (let i = 0; i < dockedEls.length; i++) {
          const r = dockedEls[i].getBoundingClientRect();
          const midY = r.top + (r.height / 2);
          if (clientY < midY) {
            return {
              insertBeforeId: dockedEls[i].dataset.panelId,
              previewBox: { left: r.left + 4, top: r.top + 4, width: Math.max(120, r.width - 8), height: Math.max(44, Math.min(r.height * 0.48, 140)) },
              posLabel: ` (Position ${i + 1})`,
            };
          }
        }
        const lastR = dockedEls[dockedEls.length - 1].getBoundingClientRect();
        const stripH = Math.max(44, Math.min(lastR.height * 0.48, 140));
        return {
          insertBeforeId: null,
          previewBox: { left: lastR.left + 4, top: lastR.bottom - stripH - 4, width: Math.max(120, lastR.width - 8), height: stripH },
          posLabel: ` (Position ${dockedEls.length + 1})`,
        };
      };

      const updateDockCandidate = (clientX, clientY) => {
        if (typeof this.rootEl?.getBoundingClientRect !== "function") return;
        const rootRect = this.rootEl.getBoundingClientRect();
        const relX = clientX - rootRect.left;
        const relY = clientY - rootRect.top;
        const w = rootRect.width;
        const h = rootRect.height;
        const edgeThreshold = 68;

        let slot = null;
        let box = null;
        const slotElByName = (name) => this.rootEl.querySelector(`.ws-slot[data-slot="${name}"]`);
        const isVisibleSlotHit = (name) => {
          const el = slotElByName(name);
          if (!el || el.style?.display === "none" || typeof el.getBoundingClientRect !== "function") return null;
          const sr = el.getBoundingClientRect();
          if (sr.width <= 0 || sr.height <= 0) return null;
          if (clientX < sr.left || clientX > sr.right || clientY < sr.top || clientY > sr.bottom) return null;
          return { el, sr };
        };

        const visibleBottomHit = isVisibleSlotHit("bottom");
        if (visibleBottomHit) {
          const sr = visibleBottomHit.sr;
          slot = "bottom";
          box = { left: sr.left + 4, top: sr.top + 4, width: Math.max(120, sr.width - 8), height: Math.max(60, sr.height - 8), label: "📌 Dock to BOTTOM Slot" };
        } else if (relX >= 0 && relX <= edgeThreshold && relY > 0 && relY < h) {
          slot = "left";
          box = { left: rootRect.left + 6, top: rootRect.top + 6, width: 280, height: h - 12, label: "📌 Dock to LEFT Slot" };
        } else if (relX >= w - edgeThreshold && relX <= w && relY > 0 && relY < h) {
          slot = "right";
          box = { left: rootRect.right - 326, top: rootRect.top + 6, width: 320, height: h - 12, label: "📌 Dock to RIGHT Slot" };
        } else if (relY >= 0 && relY <= 44 && relX > w * 0.25 && relX < w * 0.75) {
          slot = "center";
          box = { left: rootRect.left + w * 0.2, top: rootRect.top + 6, width: w * 0.6, height: h - 12, label: "📌 Dock to CENTER Slot" };
        } else {
          // Intra-slot drop detection over visible dock slots so panels can be reordered inside a stack
          for (const candidateSlot of ["left", "right", "center"]) {
            const hit = isVisibleSlotHit(candidateSlot);
            if (!hit) continue;
            const { el: slotEl, sr } = hit;
            if ((candidateSlot === "left" || candidateSlot === "right") && clientY > rootRect.bottom - 24) {
              continue;
            }
            if (candidateSlot === "center") {
              // Require proximity to a panel header/seam or slot bottom edge in center so free-floating drops remain floating
              const panelsInCenter = Array.from(slotEl.children || []).filter(el => {
                const isPanel = el.classList ? (el.classList.contains("ws-panel") && el.classList.contains("is-docked")) : Boolean(el.dataset?.panelId);
                return isPanel && el.dataset?.panelId !== panelCfg.id && typeof el.getBoundingClientRect === "function";
              });
              const nearEdgeOrSeam = panelsInCenter.some(el => {
                const pr = el.getBoundingClientRect();
                return Math.abs(clientY - pr.top) <= 36 || Math.abs(clientY - pr.bottom) <= 28;
              }) || (clientY >= sr.bottom - 28);
              if (!nearEdgeOrSeam) continue;
            }
            slot = candidateSlot;
            box = { left: sr.left + 4, top: sr.top + 4, width: Math.max(120, sr.width - 8), height: Math.max(60, sr.height - 8), label: `📌 Dock to ${candidateSlot.toUpperCase()} Slot` };
            break;
          }
          if (!slot && relY >= h - edgeThreshold && relY <= h && relX > 0 && relX < w) {
            slot = "bottom";
            box = { left: rootRect.left + 6, top: rootRect.bottom - 236, width: w - 12, height: 230, label: "📌 Dock to BOTTOM Slot" };
          }
        }

        let insertBeforeId = null;
        if (slot) {
          const target = findIntraSlotInsertTarget(slot, clientY);
          insertBeforeId = target.insertBeforeId;
          if (target.previewBox && box) {
            box = { ...target.previewBox, label: `📌 Dock to ${slot.toUpperCase()} Slot${target.posLabel}` };
          }
        }

        pendingDockSlot = slot;
        pendingInsertBeforeId = insertBeforeId;
        const prev = ensureDockPreview();
        if (slot && box) {
          prev.style.display = "flex";
          prev.style.left = `${box.left}px`;
          prev.style.top = `${box.top}px`;
          prev.style.width = `${box.width}px`;
          prev.style.height = `${box.height}px`;
          prev.textContent = box.label;
        } else {
          prev.style.display = "none";
        }
      };

      const onMove = (me) => {
        const dx = me.clientX - startX;
        const dy = me.clientY - startY;
        if (!moved && Math.hypot(dx, dy) > 8) {
          moved = true;
          if (panelCfg.mode !== "floating") {
            panelCfg.mode = "floating";
            panelCfg.x = Math.max(20, me.clientX - Math.min(180, rect.width / 2));
            panelCfg.y = Math.max(56, me.clientY - 18);
            panelCfg.w = Math.max(360, rect.width);
            panelCfg.h = Math.max(280, rect.height);
            this.reparentPanelsInActiveWorkspace();
          }
        }
        if (moved && panelCfg.mode === "floating") {
          panelCfg.x = Math.max(8, (panelCfg.x || 80) + me.movementX);
          panelCfg.y = Math.max(48, (panelCfg.y || 60) + me.movementY);
          panelEl.style.left = `${panelCfg.x}px`;
          panelEl.style.top = `${panelCfg.y}px`;
          updateDockCandidate(me.clientX, me.clientY);
        }
      };

      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
        if (dockPreviewEl) {
          dockPreviewEl.remove();
          dockPreviewEl = null;
        }
        if (moved) {
          if (pendingDockSlot) {
            this.movePanelToSlot(panelCfg.id, pendingDockSlot, pendingInsertBeforeId);
          } else {
            this.saveWorkspaces();
          }
        }
      };

      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    this.livePanels.set(panelCfg.id, { el: panelEl, bodyEl, instance, mounted: false, ro });
    this.syncPanelHeaderButtons(panelEl, panelCfg);
    return panelEl;
  }

  renderActiveWorkspace() {
    if (!this.rootEl) return;
    if (!this.rootEl.querySelector(".ws-dock-grid")) {
      this.rootEl.innerHTML = `
        <div class="ws-dock-grid">
          <div class="ws-slot ws-slot-left" data-slot="left"></div>
          <div class="ws-splitter-v" id="split-left" title="Drag to resize Left Dock"></div>
          <div class="ws-col-center">
            <div class="ws-slot ws-slot-center" data-slot="center"></div>
          </div>
          <div class="ws-splitter-v" id="split-right" title="Drag to resize Right Dock"></div>
          <div class="ws-slot ws-slot-right" data-slot="right"></div>
        </div>
        <div class="ws-splitter-h" id="split-bottom" title="Drag to resize Bottom Dock"></div>
        <div class="ws-slot ws-slot-bottom" data-slot="bottom"></div>
        <div class="ws-float-layer"></div>
      `;
      this.bindDockSplitters();
    }
    this.reparentPanelsInActiveWorkspace();
  }

  bindDockSplitters() {
    const splitLeft = this.rootEl.querySelector("#split-left");
    const splitRight = this.rootEl.querySelector("#split-right");
    const splitBottom = this.rootEl.querySelector("#split-bottom");

    const attachDrag = (el, onDelta) => {
      if (!el) return;
      el.addEventListener("mousedown", (e) => {
        e.preventDefault();
        el.classList.add("dragging");
        const onMove = (me) => onDelta(me.movementX, me.movementY);
        const onUp = () => {
          el.classList.remove("dragging");
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          this.saveWorkspaces();
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });
    };

    attachDrag(splitLeft, (dx) => {
      const ws = this.getActiveWorkspace();
      if (!ws) return;
      ws.slotWidths.left = Math.max(180, Math.min(750, (ws.slotWidths.left || 275) + dx));
      this.applySlotVisibility();
    });

    attachDrag(splitRight, (dx) => {
      const ws = this.getActiveWorkspace();
      if (!ws) return;
      ws.slotWidths.right = Math.max(200, Math.min(780, (ws.slotWidths.right || 340) - dx));
      this.applySlotVisibility();
    });

    if (splitBottom) {
      splitBottom.addEventListener("mousedown", (e) => {
        e.preventDefault();
        splitBottom.classList.add("dragging");
        const onMove = (me) => {
          const ws = this.getActiveWorkspace();
          if (!ws) return;
          const slotBottom = this.rootEl.querySelector('.ws-slot[data-slot="bottom"]');
          const parentEl = slotBottom?.parentElement || this.rootEl;
          const parentRect = parentEl.getBoundingClientRect();
          const newH = Math.round(parentRect.bottom - me.clientY);
          const maxH = Math.max(80, Math.floor(parentRect.height - 120));
          ws.slotWidths.bottom = Math.max(80, Math.min(maxH, newH));
          this.applySlotVisibility();
        };
        const onUp = () => {
          splitBottom.classList.remove("dragging");
          window.removeEventListener("mousemove", onMove);
          window.removeEventListener("mouseup", onUp);
          this.saveWorkspaces();
        };
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
      });
    }
  }

  injectVerticalStackSplitters(ws, slots) {
    ["left", "center", "right", "bottom"].forEach(slotName => {
      const slotEl = slots[slotName];
      if (!slotEl) return;
      if (typeof slotEl.querySelectorAll === "function") {
        slotEl.querySelectorAll(".ws-v-splitter").forEach(s => s.remove());
      }
      const dockedPanels = Array.from(slotEl.children || []).filter(el => {
        if (el.classList && typeof el.classList.contains === "function") {
          return el.classList.contains("ws-panel") && el.classList.contains("is-docked");
        }
        return Boolean(el.dataset?.panelId);
      });
      dockedPanels.forEach(pEl => {
        const cfg = ws.panels.find(p => p.id === pEl.dataset.panelId);
        if (cfg && cfg.flexGrow) {
          pEl.style.flex = `${cfg.flexGrow} 1 0px`;
        } else {
          pEl.style.flex = "1 1 0px";
        }
      });
      if (dockedPanels.length < 2) return;

      for (let i = 0; i < dockedPanels.length - 1; i++) {
        const topEl = dockedPanels[i];
        const botEl = dockedPanels[i + 1];
        const topCfg = ws.panels.find(p => p.id === topEl.dataset.panelId);
        const botCfg = ws.panels.find(p => p.id === botEl.dataset.panelId);
        const splitter = document.createElement("div");
        splitter.className = "ws-v-splitter";
        splitter.title = "Drag to resize stacked panels vertically";
        splitter.style.cssText = "height:6px;margin:-4px 0;cursor:row-resize;background:transparent;border-radius:3px;z-index:15;flex-shrink:0;transition:background 0.12s;";
        splitter.addEventListener("mouseenter", () => { splitter.style.background = "rgba(56,189,248,0.45)"; });
        splitter.addEventListener("mouseleave", () => { splitter.style.background = "transparent"; });

        splitter.addEventListener("mousedown", (e) => {
          e.preventDefault();
          const startY = e.clientY;
          const startTopH = topEl.getBoundingClientRect().height;
          const startBotH = botEl.getBoundingClientRect().height;
          const totalPairH = Math.max(120, startTopH + startBotH);
          const startTopGrow = Number(topCfg?.flexGrow || 1);
          const startBotGrow = Number(botCfg?.flexGrow || 1);
          const totalGrow = startTopGrow + startBotGrow;

          const onMove = (me) => {
            const dy = me.clientY - startY;
            const nextTopH = Math.max(90, Math.min(totalPairH - 90, startTopH + dy));
            const nextTopRatio = nextTopH / totalPairH;
            const nextTopGrow = Number((totalGrow * nextTopRatio).toFixed(3));
            const nextBotGrow = Number((totalGrow * (1 - nextTopRatio)).toFixed(3));
            if (topCfg) topCfg.flexGrow = nextTopGrow;
            if (botCfg) botCfg.flexGrow = nextBotGrow;
            topEl.style.flex = `${nextTopGrow} 1 0px`;
            botEl.style.flex = `${nextBotGrow} 1 0px`;
          };

          const onUp = () => {
            window.removeEventListener("mousemove", onMove);
            window.removeEventListener("mouseup", onUp);
            this.saveWorkspaces();
          };

          window.addEventListener("mousemove", onMove);
          window.addEventListener("mouseup", onUp);
        });

        slotEl.insertBefore(splitter, botEl);
      }
    });
  }

  reparentPanelsInActiveWorkspace() {
    const ws = this.getActiveWorkspace();
    if (!ws) return;

    const colCenter = this.rootEl.querySelector(".ws-col-center");
    const splitBottom = this.rootEl.querySelector("#split-bottom");
    const slotBottom = this.rootEl.querySelector('.ws-slot[data-slot="bottom"]');
    const floatLayer = this.rootEl.querySelector(".ws-float-layer");

    const isBottomWide = ws.panels.some(p => p.mode !== "floating" && p.slot === "bottom" && p.wide);

    if (isBottomWide) {
      if (splitBottom && splitBottom.parentElement !== this.rootEl) {
        this.rootEl.insertBefore(splitBottom, floatLayer);
      }
      if (slotBottom && slotBottom.parentElement !== this.rootEl) {
        this.rootEl.insertBefore(slotBottom, floatLayer);
      }
    } else {
      if (colCenter) {
        if (splitBottom && splitBottom.parentElement !== colCenter) {
          colCenter.appendChild(splitBottom);
        }
        if (slotBottom && slotBottom.parentElement !== colCenter) {
          colCenter.appendChild(slotBottom);
        }
      }
    }

    const slots = {
      left: this.rootEl.querySelector('.ws-slot[data-slot="left"]'),
      center: this.rootEl.querySelector('.ws-slot[data-slot="center"]'),
      right: this.rootEl.querySelector('.ws-slot[data-slot="right"]'),
      bottom: this.rootEl.querySelector('.ws-slot[data-slot="bottom"]')
    };
    const activeIds = new Set(ws.panels.map(p => p.id));
    for (const [id, entry] of Array.from(this.livePanels.entries())) {
      if (!activeIds.has(id)) {
        if (entry.ro) entry.ro.disconnect();
        if (entry.instance && typeof entry.instance.unmount === "function") {
          try { entry.instance.unmount(); } catch (_) {}
        }
        if (entry.el && entry.el.parentElement) entry.el.remove();
        this.livePanels.delete(id);
      }
    }

    const pendingMounts = [];
    const desiredBySlot = new Map([
      ["left", []],
      ["center", []],
      ["right", []],
      ["bottom", []],
    ]);

    for (const panelCfg of ws.panels) {
      const panelEl = this.getOrCreatePanelElement(panelCfg);
      this.syncPanelHeaderButtons(panelEl, panelCfg);
      if (panelCfg.mode === "floating") {
        if (floatLayer && panelEl.parentElement !== floatLayer) {
          floatLayer.appendChild(panelEl);
        }
      } else {
        const slotKey = slots[panelCfg.slot] ? panelCfg.slot : "center";
        const list = desiredBySlot.get(slotKey);
        if (list) list.push(panelEl);
      }
      const entry = this.livePanels.get(panelCfg.id);
      if (entry && entry.instance && !entry.mounted) {
        pendingMounts.push(entry);
      }
    }

    for (const [slotKey, desiredPanels] of desiredBySlot.entries()) {
      const slotEl = slots[slotKey];
      if (!slotEl) continue;
      if (typeof slotEl.querySelectorAll === "function") {
        slotEl.querySelectorAll(".ws-v-splitter").forEach(s => {
          if (typeof s.remove === "function") s.remove();
        });
      }
      for (let i = 0; i < desiredPanels.length; i++) {
        const wantedEl = desiredPanels[i];
        const currentAtIdx = slotEl.children ? slotEl.children[i] : null;
        if (currentAtIdx === wantedEl) continue;
        if (currentAtIdx && typeof slotEl.insertBefore === "function") {
          slotEl.insertBefore(wantedEl, currentAtIdx);
        } else if (typeof slotEl.appendChild === "function") {
          slotEl.appendChild(wantedEl);
        }
      }
    }

    this.injectVerticalStackSplitters(ws, slots);
    this.applySlotVisibility();
    this.applyResponsiveMode();

    for (const entry of pendingMounts) {
      entry.mounted = true;
      try { entry.instance.mount(entry.bodyEl); } catch (e) { console.error(`[WorkspaceManager] Mount error in ${entry.el?.dataset?.classpath || "panel"}:`, e); }
    }
  }

  applySlotVisibility() {
    const ws = this.getActiveWorkspace();
    if (!ws) return;
    if (!ws.slotWidths) ws.slotWidths = { left: 275, right: 340, bottom: 230 };
    if (Array.isArray(ws.panels)) {
      ws.panels.forEach(p => { if (p.class_path === "ui.room.copilot") p.class_path = "ui.room.wingman"; });
    }

    const isBottomWide = ws.panels.some(p => p.mode !== "floating" && p.slot === "bottom" && p.wide);
    const hasDockedCenter = ws.panels.some(p => p.mode !== "floating" && p.slot === "center");
    const hasDockedBottom = ws.panels.some(p => p.mode !== "floating" && p.slot === "bottom");

    const colCenter = this.rootEl.querySelector(".ws-col-center");
    if (colCenter) {
      // Guard 2: Ensure .ws-col-center remains visible (display: flex) whenever .ws-slot-center has panels OR (!isBottomWide and .ws-slot-bottom has panels)
      const showColCenter = hasDockedCenter || (!isBottomWide && hasDockedBottom);
      colCenter.style.display = showColCenter ? "flex" : "none";
    }

    const slotVisibility = {};
    ["left", "center", "right", "bottom"].forEach(slotName => {
      const slotEl = this.rootEl.querySelector(`.ws-slot[data-slot="${slotName}"]`);
      if (!slotEl) return;
      const hasDocked = ws.panels.some(p => p.mode !== "floating" && p.slot === slotName);
      slotVisibility[slotName] = hasDocked;
      slotEl.style.display = hasDocked ? "flex" : "none";
      const hasWide = ws.panels.some(p => p.mode !== "floating" && p.slot === slotName && p.wide);
      slotEl.classList.toggle("slot-wide", hasWide);

      if (slotName === "left" && hasDocked) {
        slotEl.style.width = `${hasWide ? Math.max(ws.slotWidths.left, 520) : ws.slotWidths.left}px`;
      } else if (slotName === "right" && hasDocked) {
        slotEl.style.width = `${hasWide ? Math.max(ws.slotWidths.right, 520) : ws.slotWidths.right}px`;
      } else if (slotName === "bottom" && hasDocked) {
        // Guard 2: When .ws-slot-center is empty but .ws-slot-bottom is inside .ws-col-center, .ws-slot-bottom expands cleanly (flex: 1)
        if (!isBottomWide && !hasDockedCenter) {
          slotEl.style.height = "100%";
          slotEl.style.flex = "1 1 0px";
        } else {
          slotEl.style.flex = "none";
          slotEl.style.height = `${ws.slotWidths.bottom || 230}px`;
        }
      }
    });

    const splitLeft = this.rootEl.querySelector("#split-left");
    const splitRight = this.rootEl.querySelector("#split-right");
    const splitBottom = this.rootEl.querySelector("#split-bottom");
    if (splitLeft) splitLeft.style.display = slotVisibility.left ? "block" : "none";
    if (splitRight) splitRight.style.display = slotVisibility.right ? "block" : "none";
    if (splitBottom) {
      const showSplitBottom = hasDockedBottom && (isBottomWide || hasDockedCenter);
      splitBottom.style.display = showSplitBottom ? "block" : "none";
    }
  }

  applyResponsiveMode() {
    const ws = this.getActiveWorkspace();
    if (!ws || !this.mobileNavEl) return;
    const isMobile = window.innerWidth < 1024;
    this.rootEl.classList.toggle("is-mobile", isMobile);

    if (!isMobile) {
      this.mobileNavEl.style.display = "none";
      ws.panels.forEach(p => {
        const entry = this.livePanels.get(p.id);
        if (entry) entry.el.classList.remove("mobile-hidden");
      });
      this.applySlotVisibility();
      return;
    }

    this.mobileNavEl.style.display = "flex";
    if (!this.activeMobilePanelId || !ws.panels.some(p => p.id === this.activeMobilePanelId)) {
      const centerPnl = ws.panels.find(p => p.slot === "center") || ws.panels[0];
      this.activeMobilePanelId = centerPnl ? centerPnl.id : null;
    }

    const activePanel = ws.panels.find(p => p.id === this.activeMobilePanelId) || null;

    const colCenter = this.rootEl.querySelector(".ws-col-center");
    if (colCenter) {
      const isCenterOrBottom = activePanel && activePanel.mode !== "floating" && (activePanel.slot === "center" || activePanel.slot === "bottom");
      colCenter.style.display = isCenterOrBottom ? "flex" : "none";
      if (isCenterOrBottom) {
        colCenter.style.width = "100%";
        colCenter.style.height = "100%";
        colCenter.style.flex = "1 1 auto";
      }
    }

    // Hide all dock slots that do NOT hold the active mobile panel so no empty slot takes up the top half of the screen!
    ["left", "center", "right", "bottom"].forEach(slotName => {
      const slotEl = this.rootEl.querySelector(`.ws-slot[data-slot="${slotName}"]`);
      if (!slotEl) return;
      const isActSlot = activePanel && activePanel.mode !== "floating" && activePanel.slot === slotName;
      slotEl.style.display = isActSlot ? "flex" : "none";
      if (isActSlot) {
        slotEl.style.width = "100%";
        slotEl.style.height = "100%";
        slotEl.style.flex = "1 1 auto";
      }
    });

    ["#split-left", "#split-right", "#split-bottom"].forEach(sel => {
      const sp = this.rootEl.querySelector(sel);
      if (sp) sp.style.display = "none";
    });

    this.mobileNavEl.innerHTML = ws.panels.map(p => {
      const meta = (this.client.uiModules || []).find(m => m.class_path === p.class_path) || { title: p.class_path, icon: "🧩" };
      const act = p.id === this.activeMobilePanelId;
      return `<button type="button" class="mob-nav-btn ${act ? "active" : ""}" data-pid="${escapeHtml(p.id)}">${escapeHtml(meta.icon || "🧩")} ${escapeHtml(meta.title)}</button>`;
    }).join("");

    this.mobileNavEl.querySelectorAll(".mob-nav-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        this.activeMobilePanelId = btn.dataset.pid;
        this.saveWorkspaces();
        this.applyResponsiveMode();
        this.bus?.emit("workspace:panels_changed", this.getWorkspaceContext());
      });
    });

    ws.panels.forEach(p => {
      const entry = this.livePanels.get(p.id);
      if (entry) {
        const isCurrent = p.id === this.activeMobilePanelId;
        entry.el.classList.toggle("mobile-hidden", !isCurrent);
      }
    });
    this.refreshAlertIndicators();
  }
}
