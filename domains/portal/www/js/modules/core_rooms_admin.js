// SPDX-License-Identifier: Apache-2.0
// Core Public Workspace Modules:
// 1. ui.room.list (Rooms Directory + Room Creation)
// 2. ui.room.chat (Chat Stream + Inline HITL Approval Gate + Tracker ID #6 & ID #11 fixes)
// 3. ui.system.ui_control_panel (Admin UI Module Global Visibility Control Panel)
// 4. ui.system.class_explorer (re-exported from ./class_explorer.js — Graph & LCA Navigator + Query Builder)

import {
  escapeHtml,
  formatDateTime,
  hasCapability,
  recordClientError,
  showPortalToast,
  unwrapAvatarIcon,
  unwrapClientOrThrow
} from "../crypto_edge.js?v=1796500060";
import { createTreeNavigator } from "../tree_navigator.js?v=1796500060";
import {
  attachFileDropZone,
  formatByteSize,
  readDroppedFile,
  saveStagedToRoom,
  showUploadToast
} from "./file_drop_utils.js?v=1796500060";
import {
  clearArtifactCaches,
  fetchArtifact,
  fetchImageUrl,
  getCachedImageUrl,
  markArtifactDeleted,
  primeImageUrl,
  toRenderableMediaUrl
} from "./artifact_cache.js?v=1796500060";
import { formatTrackerTicketCardHtml } from "./tracker_board.js?v=1796500060";
import { openLicenseActivateModal, openUninstallDomainModal, renderInstalledTrustTab, renderRegistryTab } from "./package_manager_tabs.js?v=1796500060";
import { createSvgIcon, iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500060";
import {
  renderChatMarkdownToFragment,
  uiConfirm,
  uiPrompt,
  uiToast
} from "../ui_chrome.js?v=1796500060";

const _seenWsMessageIds = new Set();

let activeWs = null;
let wsReconnectTimer = null;
let _wsClientRef = null;
let _wsSeenHooksBound = false;

export function isRoomMessageSeenNow(bus, roomId) {
  if (!bus || !roomId || typeof document === "undefined") return false;
  if (!document.hasFocus() || document.visibilityState !== "visible") return false;
  if (typeof bus.isModuleVisibleInActiveWorkspace === "function" && !bus.isModuleVisibleInActiveWorkspace("ui.room.chat")) {
    return false;
  }
  if (bus.getState("activeRoomId") !== roomId) return false;
  return bus.getState("chatAtBottom") === true;
}

export function markRoomSeen(bus, roomId) {
  if (!bus || !roomId) return;
  const unread = bus.getState("unreadRooms", {});
  if (unread && unread[roomId]) {
    const next = { ...unread };
    delete next[roomId];
    bus.setState("unreadRooms", next);
  }
}

export async function refreshPendingApprovals(client, bus) {
  if (!client || !bus || !hasCapability(client.capabilities, "ui.workflow.approvals")) return;
  try {
    const resp = await client.call("workflow/studio/list_approvals", {});
    const data = client.unwrapResult(resp) || {};
    const list = (Array.isArray(data.approvals) ? data.approvals : []).map(a => a.approval_data || a);
    const pendingCount = list.filter(a => {
      const st = String(a?.status || "pending").toLowerCase();
      return st === "pending" || st === "waiting" || st === "waiting_approval";
    }).length;
    bus.setState("pendingApprovalCount", pendingCount);
  } catch (_) {}
}

function isMessageMentioningMe(client, content, roomType = "", roomMentions = null) {
  if (!client || !content) return false;
  const isNonSanctuary = roomType !== "sanctuary";
  if (isNonSanctuary) {
    if (Array.isArray(roomMentions)) {
      if (roomMentions.includes("here") || roomMentions.includes("all")) return true;
    } else {
      const stripped = String(content).replace(/```[\s\S]*?```/g, " ").replace(/`[^`]*`/g, " ");
      if (/(^|[^A-Za-z0-9_.-])@here(?![A-Za-z0-9_-])/i.test(stripped)) return true;
    }
  }
  const low = String(content).toLowerCase();
  const dn = String(client.displayName || "").trim().toLowerCase();
  const dnCompact = dn.replace(/\s+/g, "");
  const pid = String(client.principalId || "").trim().toLowerCase();
  return Boolean(
    (dn && low.includes(`@${dn}`))
    || (dnCompact && low.includes(`@${dnCompact}`))
    || (pid && low.includes(`@${pid}`))
  );
}

function copyTextViaTextarea(val) {
  return new Promise((resolve, reject) => {
    try {
      const ta = document.createElement("textarea");
      ta.value = val;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      ta.style.top = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, val.length);
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) resolve();
      else reject(new Error("execCommand copy failed"));
    } catch (err) {
      reject(err);
    }
  });
}

function copyTextToClipboard(text) {
  const val = String(text ?? "");
  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    return navigator.clipboard.writeText(val).catch(() => copyTextViaTextarea(val));
  }
  return copyTextViaTextarea(val);
}

export function dispatchPortalWsEvent(ev, bus, clientRef = _wsClientRef) {
  if (!ev || typeof ev !== "object" || !bus || typeof bus.emit !== "function") return { handled: false };
  const evType = ev.event || ev.event_type || ev.type || "";
  if (evType === "auth_ok" || evType === "resync_ok") {
    bus.setState?.("wsConnected", true);
    bus.emit(`ws:${evType}`, ev);
    return { handled: true, authenticated: true };
  }
  if (evType === "auth_error") {
    bus.setState?.("wsConnected", false);
    bus.emit("ws:auth_error", ev);
    return { handled: true, authenticated: false };
  }
  if (evType === "session_revoked") {
    bus.setState?.("wsConnected", false);
    bus.emit("auth:session_revoked", ev);
    return { handled: true, authenticated: false };
  }
  if (evType === "pong") return { handled: true };
  const payload = ev.payload && typeof ev.payload === "object" ? ev.payload : {};
  const roomId = ev.room_id || ev.roomId || payload.room_id || (ev.data && ev.data.room_id) || (ev.message && ev.message.room_id) || "";
  if (evType === "ROOM_MESSAGE") {
    const msgObj = (ev.message && typeof ev.message === "object")
      ? ev.message
      : ((ev.data && typeof ev.data === "object") ? ev.data : ev);
    const mid = String(msgObj.message_id || ev.message_id || "").trim();
    if (mid) {
      if (_seenWsMessageIds.has(mid)) {
        ev._duplicate = true;
        return { handled: true, duplicate: true };
      }
      _seenWsMessageIds.add(mid);
      if (_seenWsMessageIds.size > 400) {
        const oldest = _seenWsMessageIds.values().next().value;
        if (oldest !== undefined) _seenWsMessageIds.delete(oldest);
      }
    }
  }
  if (evType) {
    if (!ev.room_id && roomId) ev.room_id = roomId;
    bus.emit(evType, ev);
  }
  if (evType === "ROOM_MANIFEST_UPDATED") {
    bus.emit("rooms:refresh");
    bus.emit("artifacts:updated", { room_id: roomId });
    bus.emit("room:manifest_updated", { room_id: roomId });
  } else if (evType === "ROOM_SKILLS_UPDATED") {
    bus.emit("rooms:refresh");
    bus.emit("skills:updated", { room_id: roomId });
    bus.emit("room:skills_updated", { room_id: roomId });
  } else if (evType === "ANCHORS_UPDATED" || evType === "CONTEXT_UPDATED") {
    bus.emit("anchors:updated", { room_id: roomId });
  } else if (evType === "ARTIFACTS_UPDATED") {
    bus.emit("artifacts:updated", {
      room_id: roomId,
      artifact_id: String(ev.artifact_id || payload.artifact_id || "").trim(),
      task_id: String(ev.task_id || payload.task_id || "").trim(),
      status: String(ev.status || payload.status || "").trim()
    });
  } else if (evType === "ROOM_DELETED" && roomId) {
    const prevMap = bus.getState?.("unreadRooms", {}) || {};
    if (prevMap[roomId]) {
      const nextUnread = { ...prevMap };
      delete nextUnread[roomId];
      bus.setState?.("unreadRooms", nextUnread);
    }
    _chatMessagesByRoom.delete(roomId);
    _chatDraftsByRoom.delete(roomId);
    _chatScrollByRoom.delete(roomId);
    _wingmanMessagesByRoom.delete(roomId);
    if (bus.sharedState?.chatMessagesByRoom && typeof bus.sharedState.chatMessagesByRoom === "object") {
      delete bus.sharedState.chatMessagesByRoom[roomId];
    }
    if (bus.getState?.("activeRoomId") === roomId) {
      if (bus.sharedState) bus.sharedState.activeRoom = null;
      bus.setState?.("activeRoomId", null);
      bus.setState?.("activeRoom", null);
    }
    const rLabel = String(ev.room_name || payload.room_name || roomId);
    uiToast(`Room "${rLabel}" was deleted.`, "warn");
    bus.emit("room:deleted", { room_id: roomId, payload: ev });
    bus.emit("rooms:refresh");
    bus.emit("ws:resync");
  } else if (evType === "ROOM_MEMBERSHIP_CHANGED") {
    bus.emit("rooms:refresh");
    bus.emit("ws:resync");
  } else if (evType === "ROOM_MODERATION_UPDATED") {
    const myPid = String(clientRef?.principalId || "").trim();
    const bannedList = Array.isArray(ev.banned) ? ev.banned : (Array.isArray(payload.banned) ? payload.banned : []);
    const evictedSelf = Boolean(
      myPid && (
        ev.kicked_principal_id === myPid
        || payload.kicked_principal_id === myPid
        || ev.banned_principal_id === myPid
        || payload.banned_principal_id === myPid
        || ev.removed_principal_id === myPid
        || payload.removed_principal_id === myPid
        || bannedList.includes(myPid)
      )
    );
    bus.emit("room:moderation_updated", { room_id: roomId, payload: ev });
    bus.emit("rooms:refresh");
    if (evictedSelf) bus.emit("ws:resync");
  } else if (evType === "ROOM_PINS_UPDATED") {
    bus.emit("room:pins_updated", { room_id: roomId, payload: ev });
  } else if (evType === "SDLC_JOB_UPDATED") {
    const sp = { ...payload, ...ev };
    const statusLow = String(sp.status || "").trim().toLowerCase();
    bus.emit("sdlc:updated", {
      job_id: String(sp.job_id || "").trim(),
      status: statusLow,
      current_iteration: sp.current_iteration,
      max_iterations: sp.max_iterations,
      target_class_path: String(sp.target_class_path || "").trim(),
      approval_id: String(sp.approval_id || "").trim(),
      promoted_workflow_class_path: String(sp.promoted_workflow_class_path || "").trim(),
      from_ws: true
    });
    if (statusLow === "promoted") {
      bus.emit("workflow:catalog:refresh");
    }
  } else if (evType === "PACK_TAMPERED") {
    const tamperedCp = String(ev.class_path || payload.class_path || "").trim();
    const tamperedPackId = String(ev.pack_id || payload.pack_id || "").trim();
    const tamperedReason = String(
      ev.reason || payload.reason || "Digest verification failed"
    ).trim();
    const prevMap = bus.getState?.("tamperedPackNodes", {}) || {};
    const nextMap = { ...prevMap };
    if (tamperedCp) {
      nextMap[tamperedCp] = {
        pack_id: tamperedPackId,
        class_path: tamperedCp,
        reason: tamperedReason,
        timestamp: ev.timestamp || payload.timestamp || Date.now()
      };
    }
    bus.setState?.("tamperedPackNodes", nextMap);
    uiToast(
      `[1005] Sealed pack tamper detected${tamperedCp ? ` on ${tamperedCp}` : ""}: ${tamperedReason}`,
      "error"
    );
    bus.emit("pack:tampered", {
      class_path: tamperedCp,
      pack_id: tamperedPackId,
      reason: tamperedReason,
      payload: ev
    });
  } else if (evType === "WORKFLOW_APPROVAL_REQUIRED" || evType === "workflow:approval:pending") {
    const curCount = Number(bus.getState?.("pendingApprovalCount", 0) || 0);
    bus.setState?.("pendingApprovalCount", curCount + 1);
    refreshPendingApprovals(clientRef, bus);
    bus.emit("workflow:approvals:updated", ev);
    bus.emit("sdlc:updated", {
      from_ws: true,
      approval_pending: true,
      run_id: String(payload.run_id || ev.run_id || "").trim(),
      approval_id: String(payload.approval_id || ev.approval_id || "").trim()
    });
    if (clientRef && hasCapability(clientRef.capabilities, "ui.workflow.approvals")) {
      bus.notifyAttentionEvent?.({ reason: "approval", roomId, priority: true });
    }
  } else if (evType === "workflow:approval:resolved" || evType === "APPROVAL_RESOLVED" || payload.event_alias === "APPROVAL_RESOLVED") {
    refreshPendingApprovals(clientRef, bus);
    bus.emit("workflow:approvals:updated", ev);
    bus.emit("sdlc:updated", {
      from_ws: true,
      approval_resolved: true,
      run_id: String(payload.run_id || ev.run_id || "").trim(),
      approval_id: String(payload.approval_id || ev.approval_id || "").trim(),
      decision: String(payload.decision || ev.decision || "").trim()
    });
  } else if (evType === "ROOM_TURN_ERROR") {
    const errMsg = String(payload.error || ev.error || ev.data?.error || "[1002] Inference failed or returned an empty response.").trim();
    uiToast(errMsg, "error");
    bus.emit("ROOM_TURN_ERROR", { room_id: roomId, error: errMsg, payload: ev });
  } else if (evType === "ROOM_MESSAGE" && roomId) {
    const msgObj = (ev.message && typeof ev.message === "object")
      ? ev.message
      : ((ev.data && typeof ev.data === "object") ? ev.data : ev);
    const authorId = msgObj.author_principal_id || ev.author_principal_id || "";
    const isSelf = Boolean(clientRef?.principalId && authorId === clientRef.principalId);
    const rooms = bus.getState?.("rooms", null);
    const hasRoomsList = Array.isArray(rooms);
    const msgRoom = hasRoomsList ? rooms.find(r => r && r.room_id === roomId) : null;
    if (hasRoomsList && !msgRoom) {
      return { handled: true, ignored_unjoined: true };
    }
    if (!isSelf && !isRoomMessageSeenNow(bus, roomId)) {
      const isWhisper = msgRoom?.type === "whisper";
      const msgContent = msgObj.content || ev.content || "";
      const rawMeta = msgObj.metadata && typeof msgObj.metadata === "object" ? msgObj.metadata : {};
      const roomMentions = Array.isArray(rawMeta.room_mentions) ? rawMeta.room_mentions : null;
      const isMention = isMessageMentioningMe(clientRef, msgContent, msgRoom?.type || "", roomMentions);
      const isPriority = Boolean(isWhisper || isMention);
      const prevMap = bus.getState?.("unreadRooms", {}) || {};
      const prevEntry = prevMap[roomId] || { count: 0, priority: false };
      bus.setState?.("unreadRooms", {
        ...prevMap,
        [roomId]: {
          count: Number(prevEntry.count || 0) + 1,
          priority: Boolean(prevEntry.priority || isPriority)
        }
      });
      if (roomId === bus.getState?.("activeRoomId")) {
        bus.emit("chat:unread_in_active_room", { room_id: roomId, priority: isPriority });
      }
      if (isPriority) {
        bus.notifyAttentionEvent?.({
          reason: isWhisper ? "whisper" : "mention",
          roomId,
          priority: true
        });
      }
    }
  }
  return { handled: true };
}

export function initRoomStreamWebSocket(bus, client = null) {
  if (client) _wsClientRef = client;
  let wsAuthenticated = false;
  function canSignerAuthWs(signer) {
    if (!signer) return false;
    if (typeof signer.canAuthenticateWs === "function") return signer.canAuthenticateWs();
    return Boolean(typeof signer.signWsHandshake === "function" && signer.privHex);
  }
  function makeWsFrame(signer, action) {
    if (typeof signer.buildWsAuthFrame === "function") return signer.buildWsAuthFrame(action);
    const frameType = action === "ws.resync" ? "resync" : "auth";
    return { type: frameType, ...signer.signWsHandshake(action) };
  }
  function sendWsResync() {
    if (!activeWs || activeWs.readyState !== WebSocket.OPEN || !wsAuthenticated) return;
    const signer = _wsClientRef;
    if (!canSignerAuthWs(signer)) return;
    try {
      activeWs.send(JSON.stringify(makeWsFrame(signer, "ws.resync")));
    } catch (_) {}
  }
  if (!_wsSeenHooksBound && bus) {
    _wsSeenHooksBound = true;
    const maybeClearActive = () => {
      const rid = bus.getState("activeRoomId");
      if (rid && isRoomMessageSeenNow(bus, rid)) {
        markRoomSeen(bus, rid);
      }
    };
    bus.on("shell:focus_restored", maybeClearActive);
    bus.on("workspace:switched", maybeClearActive);
    bus.on("workspace:panels_changed", maybeClearActive);
    bus.on("state:activeRoomId", maybeClearActive);
    bus.on("principal:changed", () => {
      clearArtifactCaches();
      _chatScrollByRoom.clear();
      _autocompleteCatalog = { workflows: null, identities: null, lastLoaded: 0 };
      sendWsResync();
    });
    bus.on("identity:self:updated", () => {
      _autocompleteCatalog = { workflows: null, identities: null, lastLoaded: 0 };
      sendWsResync();
    });
    bus.on("ws:resync", sendWsResync);
  }
  if (typeof window === "undefined" || !window.WebSocket) return null;
  if (activeWs && (activeWs.readyState === WebSocket.OPEN || activeWs.readyState === WebSocket.CONNECTING)) {
    return activeWs;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${window.location.host}/ws`;

  function connect() {
    try {
      const signer = _wsClientRef;
      if (!canSignerAuthWs(signer)) return;
      const ws = new WebSocket(wsUrl);
      activeWs = ws;
      ws.onopen = () => {
        wsAuthenticated = false;
        const activeSigner = _wsClientRef;
        if (!canSignerAuthWs(activeSigner)) {
          try { ws.close(); } catch (_) {}
          return;
        }
        try {
          ws.send(JSON.stringify(makeWsFrame(activeSigner, "ws.connect")));
        } catch (_) {
          try { ws.close(); } catch (_) {}
        }
      };
      ws.onmessage = (event) => {
        try {
          const ev = JSON.parse(event.data);
          const res = dispatchPortalWsEvent(ev, bus, _wsClientRef);
          if (typeof res.authenticated === "boolean") {
            wsAuthenticated = res.authenticated;
          }
        } catch (_) {}
      };
      ws.onclose = (ev) => {
        wsAuthenticated = false;
        bus?.setState?.("wsConnected", false);
        activeWs = null;
        if (ev && ev.code === 4001 && _wsClientRef?.authMode && _wsClientRef.authMode !== "schnorr") {
          return;
        }
        if (!wsReconnectTimer) {
          wsReconnectTimer = setTimeout(() => {
            wsReconnectTimer = null;
            connect();
          }, 3000);
        }
      };
      ws.onerror = () => {
        try { ws.close(); } catch (_) {}
      };
    } catch (_) {}
  }

  connect();
  return activeWs;
}

const LAST_ROOM_STORAGE_KEY = "flockv_active_room_id";
function readCachedActiveRoomId() {
  try {
    return typeof localStorage !== "undefined" ? String(localStorage.getItem(LAST_ROOM_STORAGE_KEY) || "").trim() : "";
  } catch (_) {
    return "";
  }
}
function writeCachedActiveRoomId(roomId) {
  try {
    if (typeof localStorage === "undefined") return;
    if (roomId) localStorage.setItem(LAST_ROOM_STORAGE_KEY, String(roomId));
    else localStorage.removeItem(LAST_ROOM_STORAGE_KEY);
  } catch (_) {}
}

export function createRoomsListModule({ client, bus }) {
  if (client) _wsClientRef = client;
  let container = null;
  let pollTimer = null;
  let rooms = [];
  let hasLoaded = false;
  let prevRoomIdSig = "";
  let searchQuery = "";
  let prevCanCreate = null;
  let roomsRefreshSeq = 0;
  let userSelectionSeq = 0;
  let retryingStaleSelection = false;
  const busUnsubs = [];
  const lastRoomSnapshot = new Map();

  function selectRoomObject(rObj, { persist = true, userInitiated = false } = {}) {
    if (userInitiated) {
      userSelectionSeq++;
      retryingStaleSelection = false;
    }
    const rid = rObj ? (rObj.room_id || null) : null;
    if (bus.sharedState) bus.sharedState.activeRoom = rObj || null;
    bus.setState("activeRoomId", rid);
    bus.setState("activeRoom", rObj || null);
    if (persist) writeCachedActiveRoomId(rid);
    if (rid && userInitiated && typeof bus.clearTitleAlert === "function") bus.clearTitleAlert();
  }

  async function openBrowseRoomsModal() {
    if (typeof document === "undefined" || typeof document.createElement !== "function") return;
    const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
    if (isGuest) {
      uiToast("Guests cannot browse or join additional rooms.", "warn");
      return;
    }
    const existing = document.getElementById("rooms-browse-modal");
    if (existing) existing.remove();

    const backdrop = document.createElement("div");
    backdrop.id = "rooms-browse-modal";
    backdrop.className = "modal-backdrop";
    backdrop.style.display = "flex";
    backdrop.style.zIndex = "10010";

    const card = document.createElement("div");
    card.style.cssText = "width:540px;max-width:94vw;max-height:80vh;background:var(--bg-panel);border:1px solid var(--border);border-radius:10px;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 60px rgba(0,0,0,0.85);";

    const hdr = document.createElement("div");
    hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;padding:12px 14px;border-bottom:1px solid var(--border);background:var(--bg-panel);";
    const titleEl = document.createElement("div");
    titleEl.style.cssText = "font-size:0.88rem;font-weight:700;color:var(--text);display:inline-flex;align-items:center;gap:6px;";
    const titleIco = createSvgIcon("globe", { size: 15 });
    if (titleIco) titleEl.appendChild(titleIco);
    titleEl.appendChild(document.createTextNode("Browse & Join Rooms"));
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "pnl-btn";
    closeBtn.textContent = "✕";
    closeBtn.addEventListener("click", () => backdrop.remove());
    hdr.append(titleEl, closeBtn);

    const filterWrap = document.createElement("div");
    filterWrap.style.cssText = "padding:10px 14px;border-bottom:1px solid var(--border);";
    const searchInp = document.createElement("input");
    searchInp.id = "rooms-browse-search";
    searchInp.type = "search";
    searchInp.className = "rooms-search-input";
    searchInp.placeholder = "Filter discoverable rooms by name or type...";
    filterWrap.appendChild(searchInp);

    const listEl = document.createElement("div");
    listEl.id = "rooms-browse-list";
    listEl.style.cssText = "flex:1;overflow-y:auto;padding:10px 14px;display:flex;flex-direction:column;gap:8px;";
    const loadingDiv = document.createElement("div");
    loadingDiv.style.cssText = "color:var(--muted);font-size:0.78rem;";
    loadingDiv.textContent = "Discovering accessible rooms...";
    listEl.appendChild(loadingDiv);

    card.append(hdr, filterWrap, listEl);
    backdrop.appendChild(card);
    backdrop.addEventListener("click", (ev) => {
      if (ev.target === backdrop) backdrop.remove();
    });
    document.body.appendChild(backdrop);

    let discoverRooms = [];
    const renderDiscoverRows = () => {
      listEl.replaceChildren();
      const fq = String(searchInp.value || "").trim().toLowerCase();
      const filtered = discoverRooms.filter(r => {
        if (!fq) return true;
        return String(r.name || "").toLowerCase().includes(fq)
          || String(r.type || "").toLowerCase().includes(fq)
          || String(r.description || "").toLowerCase().includes(fq);
      });
      if (!filtered.length) {
        const empty = document.createElement("div");
        empty.style.cssText = "color:var(--muted);font-size:0.78rem;padding:10px 0;";
        empty.textContent = fq ? "No discoverable rooms match that filter." : "No additional rooms available.";
        listEl.appendChild(empty);
        return;
      }
      for (const r of filtered) {
        const row = document.createElement("div");
        row.className = "rooms-browse-row";
        row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:7px;";

        const info = document.createElement("div");
        info.style.cssText = "min-width:0;flex:1;display:flex;flex-direction:column;gap:3px;";
        const topLine = document.createElement("div");
        topLine.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
        const badge = document.createElement("span");
        badge.className = "cx-badge";
        badge.style.cssText = "font-size:0.66rem;display:inline-flex;align-items:center;gap:4px;";
        const bIcoName = r.type === "private" ? "lock" : (r.type === "whisper" ? "message-square" : "globe");
        const bLabel = r.type === "private" ? "Private" : (r.type === "whisper" ? "Whisper" : "Public");
        const bIco = createSvgIcon(bIcoName, { size: 11 });
        if (bIco) badge.appendChild(bIco);
        badge.appendChild(document.createTextNode(bLabel));
        const nameSpan = document.createElement("span");
        nameSpan.style.cssText = "font-weight:700;font-size:0.8rem;color:var(--text);";
        nameSpan.textContent = r.name || r.room_id;
        const cntSpan = document.createElement("span");
        cntSpan.style.cssText = "font-size:0.68rem;color:var(--muted);";
        cntSpan.textContent = `${Number(r.member_count || 0)} members`;
        topLine.append(badge, nameSpan, cntSpan);
        info.appendChild(topLine);
        if (r.description) {
          const desc = document.createElement("div");
          desc.style.cssText = "font-size:0.71rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";
          desc.textContent = r.description;
          info.appendChild(desc);
        }

        const act = document.createElement("div");
        act.style.flexShrink = "0";
        if (r.is_joined) {
          const joinedBtn = document.createElement("button");
          joinedBtn.type = "button";
          joinedBtn.className = "btn btn-sm btn-ghost";
          joinedBtn.textContent = "✓ Joined — Open";
          joinedBtn.addEventListener("click", () => {
            const match = rooms.find(x => x.room_id === r.room_id) || r;
            selectRoomObject(match, { persist: true, userInitiated: true });
            backdrop.remove();
            render();
          });
          act.appendChild(joinedBtn);
        } else {
          const joinBtn = document.createElement("button");
          joinBtn.type = "button";
          joinBtn.className = "btn btn-sm";
          joinBtn.textContent = "Join";
          joinBtn.addEventListener("click", async () => {
            joinBtn.disabled = true;
            joinBtn.textContent = "Joining...";
            try {
              const jResp = await client.call("room/public/join", { room_id: r.room_id });
              unwrapClientOrThrow(client, jResp);
              r.is_joined = true;
              r.member_count = Number(r.member_count || 0) + 1;
              selectRoomObject(r, { persist: true, userInitiated: true });
              bus.emit("ws:resync");
              uiToast(`Joined "${r.name || r.room_id}"`, "success");
              backdrop.remove();
              await refreshRooms();
            } catch (err) {
              joinBtn.disabled = false;
              joinBtn.textContent = "Join";
              uiToast(err?.message || "Failed to join room", "error");
            }
          });
          act.appendChild(joinBtn);
        }
        row.append(info, act);
        listEl.appendChild(row);
      }
    };

    searchInp.addEventListener("input", renderDiscoverRows);
    try {
      const resp = await client.call("room/public/discover", {});
      const data = unwrapClientOrThrow(client, resp) || {};
      discoverRooms = Array.isArray(data.rooms) ? data.rooms : [];
      renderDiscoverRows();
    } catch (err) {
      listEl.replaceChildren();
      const errDiv = document.createElement("div");
      errDiv.style.cssText = "color:var(--status-danger);font-size:0.78rem;";
      errDiv.textContent = err?.message || "Failed to discover rooms";
      listEl.appendChild(errDiv);
    }
  }

  async function leaveRoomById(rid) {
    const rObj = rooms.find(x => x.room_id === rid);
    if (!rObj || rObj.type === "sanctuary") return;
    const ok = await uiConfirm({
      title: "Leave Room",
      message: `Leave "${rObj.name || rid}"? You can re-join later from Browse Rooms.`,
      confirmLabel: "Leave Room",
      danger: false
    });
    if (!ok) return;
    try {
      const resp = await client.call("room/public/leave", { room_id: rid });
      unwrapClientOrThrow(client, resp);
      const prevUnread = bus.getState("unreadRooms", {}) || {};
      if (prevUnread[rid]) {
        const nextUnread = { ...prevUnread };
        delete nextUnread[rid];
        bus.setState("unreadRooms", nextUnread);
      }
      if (readCachedActiveRoomId() === rid) writeCachedActiveRoomId("");
      if (bus.getState("activeRoomId") === rid) {
        if (bus.sharedState) bus.sharedState.activeRoom = null;
        bus.setState("activeRoomId", null);
        bus.setState("activeRoom", null);
      }
      bus.emit("ws:resync");
      uiToast(`Left "${rObj.name || rid}"`, "info");
      await refreshRooms();
    } catch (err) {
      uiToast(err?.message || "Failed to leave room", "error");
    }
  }

  async function refreshRooms() {
    const mySeq = ++roomsRefreshSeq;
    const selSeqAtStart = userSelectionSeq;
    let shouldRetry = false;
    try {
      const resp = await client.call("room/public/list", {});
      if (!container || mySeq !== roomsRefreshSeq) return;
      const data = client.unwrapResult(resp);
      if (!data || !Array.isArray(data.rooms)) return;
      rooms = data.rooms;
      bus.setState("rooms", rooms);
      if (Array.isArray(data.identities)) {
        bus.setState("roomIdentities", data.identities);
      }
      const nextRoomIdSig = rooms.map(r => String(r.room_id || "")).sort().join(",");
      if (prevRoomIdSig && prevRoomIdSig !== nextRoomIdSig) {
        bus.emit("ws:resync");
      }
      prevRoomIdSig = nextRoomIdSig;

      const activeRoomId = bus.getState("activeRoomId");
      let activeFound = activeRoomId ? (rooms.find(r => r.room_id === activeRoomId) || null) : null;
      if (activeFound) {
        retryingStaleSelection = false;
        const prevActive = bus.getState("activeRoom");
        const prevJson = prevActive ? JSON.stringify(prevActive) : "";
        const nextJson = JSON.stringify(activeFound);
        if (prevJson !== nextJson) {
          bus.setState("activeRoom", activeFound);
        }
      } else if (activeRoomId && userSelectionSeq !== selSeqAtStart) {
        // A user click / join / create updated activeRoomId while this older list call was in flight.
        if (!retryingStaleSelection) {
          retryingStaleSelection = true;
          shouldRetry = true;
        }
      } else {
        retryingStaleSelection = false;
        let fallback = null;
        if (!activeRoomId) {
          const cachedId = readCachedActiveRoomId();
          if (cachedId) fallback = rooms.find(r => r.room_id === cachedId) || null;
        }
        if (!fallback) {
          const defRoomId = String(data.default_room_id || "").trim();
          if (defRoomId && defRoomId !== "sanctuary") {
            fallback = rooms.find(r => r.room_id === defRoomId) || null;
          }
        }
        if (!fallback) {
          const myPid = String(client.principalId || "").trim();
          fallback = rooms.find(r => r.type === "sanctuary" && (!myPid || r.owner_principal_id === myPid))
            || rooms.find(r => r.type === "sanctuary")
            || null;
        }
        if (!fallback && rooms.length > 0) {
          fallback = rooms[0];
        }
        selectRoomObject(fallback, { persist: false, userInitiated: false });
      }

      let diffDetected = false;
      for (const r of rooms) {
        const snapKey = `${r.room_id}`;
        const snapVal = JSON.stringify({ arts: r.artifacts, skills: r.skills, meta: r.metadata });
        if (lastRoomSnapshot.has(snapKey) && lastRoomSnapshot.get(snapKey) !== snapVal) {
          if (r.room_id === bus.getState("activeRoomId")) {
            diffDetected = true;
          }
        }
        lastRoomSnapshot.set(snapKey, snapVal);
      }
      if (diffDetected && bus.getState("activeRoomId")) {
        const ridNow = bus.getState("activeRoomId");
        bus.emit("artifacts:updated", { room_id: ridNow });
        bus.emit("skills:updated", { room_id: ridNow });
      }
    } finally {
      if (mySeq === roomsRefreshSeq) {
        hasLoaded = true;
        render();
        if (shouldRetry) refreshRooms();
      }
    }
  }

  function render() {
    if (!container) return;
    const activeRoomId = bus.getState("activeRoomId");
    const unreadMap = bus.getState("unreadRooms", {}) || {};
    const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
    const canCreate = !isGuest;
    const createHost = container.querySelector("#rooms-create-host");
    if (createHost && prevCanCreate !== canCreate) {
      prevCanCreate = canCreate;
      createHost.innerHTML = canCreate
        ? `<div style="display:inline-flex;gap:4px;"><button id="mod-browse-rooms-btn" class="btn btn-sm btn-ghost" type="button" title="Browse & join rooms" style="white-space:nowrap;flex-shrink:0;">Join</button><button id="mod-new-room-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ New Room</button></div>`
        : "";
      const createBtn = createHost.querySelector("#mod-new-room-btn");
      if (createBtn) {
        createBtn.addEventListener("click", () => {
          const modal = document.getElementById("create-room-modal");
          if (modal) modal.style.display = "flex";
        });
      }
      const browseBtn = createHost.querySelector("#mod-browse-rooms-btn");
      if (browseBtn) {
        browseBtn.addEventListener("click", () => {
          openBrowseRoomsModal();
        });
      }
    }

    const q = String(searchQuery || "").trim().toLowerCase();
    const groups = [
      { type: "sanctuary", title: "Sanctuary", icon: iconSpanHtml("shield", { size: 12 }) },
      { type: "public", title: "Public Rooms", icon: iconSpanHtml("globe", { size: 12 }) },
      { type: "private", title: "Private Rooms", icon: iconSpanHtml("lock", { size: 12 }) },
      { type: "whisper", title: "Whispers", icon: iconSpanHtml("message-square", { size: 12 }) }
    ];

    const groupsHtml = groups.map(g => {
      const list = rooms
        .filter(r => {
          if (r.type !== g.type) return false;
          if (!q) return true;
          const rName = String(r.name || "").toLowerCase();
          const rType = String(r.type || "").toLowerCase();
          return rName.includes(q) || rType.includes(q);
        })
        .sort((a, b) => (b.is_starred ? 1 : 0) - (a.is_starred ? 1 : 0));
      if (!list.length) return "";
      const items = list.map(r => {
        const uInfo = unreadMap[r.room_id];
        const hasUnread = Boolean(uInfo && Number(uInfo.count || 0) > 0);
        const unreadCls = hasUnread ? (uInfo.priority ? "has-unread has-unread-priority" : "has-unread") : "";
        const starred = Boolean(r.is_starred);
        const showLeave = !isGuest && r.type !== "sanctuary";
        return `
        <div class="room-row-wrap">
          <button class="room-btn ${r.room_id === activeRoomId ? "active" : ""} ${unreadCls}" data-room-id="${escapeHtml(r.room_id)}" type="button">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${g.type === "public" ? "# " : ""}${escapeHtml(r.name)}</span>
            ${hasUnread ? `<span class="room-unread-dot" title="${uInfo.priority ? "Unread mention or whisper" : "Unread messages"}"></span>` : ""}
          </button>
          ${!isGuest ? `<button class="room-star-btn ${starred ? "starred" : ""}" data-room-id="${escapeHtml(r.room_id)}" aria-pressed="${starred ? "true" : "false"}" title="${starred ? "Unstar room" : "Star room"}" type="button">${starred ? "★" : "☆"}</button>` : ""}
          ${showLeave ? `<button class="room-leave-btn" data-room-id="${escapeHtml(r.room_id)}" title="Leave room" type="button">✕</button>` : ""}
        </div>
      `;
      }).join("");
      return `
        <div class="room-group">
          <div class="sec-hdr"><span>${g.icon} ${g.title}</span><span>${list.length}</span></div>
          <div style="display:flex;flex-direction:column;gap:2px;">${items}</div>
        </div>
      `;
    }).join("");

    const scroller = container.querySelector(".rooms-list-scroller");
    const prevScrollTop = scroller ? scroller.scrollTop : 0;
    const listHost = container.querySelector("#rooms-list-groups");
    const emptyHtml = !hasLoaded
      ? `<div style="color:var(--muted);font-size:0.8rem;">Loading rooms...</div>`
      : (rooms.length === 0
        ? `<div style="display:flex;flex-direction:column;gap:8px;padding:10px 6px;border:1px dashed var(--border);border-radius:8px;color:var(--muted);font-size:0.8rem;">
            <div>No rooms yet</div>
            ${!isGuest ? `<div style="display:flex;gap:6px;flex-wrap:wrap;"><button id="rooms-empty-browse-btn" class="btn btn-sm btn-ghost" type="button">Browse / Join</button><button id="rooms-empty-create-btn" class="btn btn-sm" type="button">Create Room</button></div>` : ""}
          </div>`
        : `<div style="color:var(--muted);font-size:0.8rem;">No matching rooms</div>`);
    const bodyHtml = groupsHtml || emptyHtml;
    if (!listHost) {
      container.innerHTML = `
        <div class="rooms-list-scroller" style="display:flex;flex-direction:column;height:100%;padding:0;gap:0;overflow:hidden;">
          <div class="flock-pane-hdr--rail">
            <span class="flock-pane-hdr-label">${iconSpanHtml("message-square", { size: 14 })} JOINED ROOMS</span>
            <span id="rooms-create-host" style="flex-shrink:0;">${canCreate ? `<div style="display:inline-flex;gap:4px;"><button id="mod-browse-rooms-btn" class="btn btn-sm btn-ghost" type="button" title="Browse & join rooms" style="white-space:nowrap;flex-shrink:0;">Join</button><button id="mod-new-room-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ New Room</button></div>` : ""}</span>
          </div>
          <div class="rooms-list-body" style="flex:1;min-height:0;overflow-y:auto;padding:8px 10px;display:flex;flex-direction:column;gap:8px;">
            <div class="rooms-search-wrap">
              <input id="rooms-search-input" class="rooms-search-input" type="search" placeholder="Filter rooms..." autocomplete="off" />
            </div>
            <div id="rooms-list-groups" style="display:flex;flex-direction:column;gap:8px;">${bodyHtml}</div>
          </div>
        </div>
      `;
      hydrateSvgIcons(container);
      return;
    }
    listHost.innerHTML = bodyHtml;
    if (scroller) scroller.scrollTop = prevScrollTop;
  }

  return {
    mount(el) {
      container = el;
      hasLoaded = false;
      searchQuery = "";
      prevCanCreate = null;
      container.innerHTML = `
        <div class="rooms-list-scroller" style="display:flex;flex-direction:column;height:100%;padding:0;gap:0;overflow:hidden;">
          <div class="flock-pane-hdr--rail">
            <span class="flock-pane-hdr-label">${iconSpanHtml("message-square", { size: 14 })} JOINED ROOMS</span>
            <span id="rooms-create-host" style="flex-shrink:0;"></span>
          </div>
          <div class="rooms-list-body" style="flex:1;min-height:0;overflow-y:auto;padding:8px 10px;display:flex;flex-direction:column;gap:8px;">
            <div class="rooms-search-wrap">
              <input id="rooms-search-input" class="rooms-search-input" type="search" placeholder="Filter rooms..." autocomplete="off" />
            </div>
            <div id="rooms-list-groups" style="display:flex;flex-direction:column;gap:8px;"></div>
          </div>
        </div>
      `;
      hydrateSvgIcons(container);
      const searchInp = container.querySelector("#rooms-search-input");
      if (searchInp) {
        searchInp.addEventListener("input", () => {
          searchQuery = searchInp.value;
          render();
        });
      }
      const listHost = container.querySelector("#rooms-list-groups");
      if (listHost) {
        listHost.addEventListener("click", async (e) => {
          const emptyBrowse = e.target.closest("#rooms-empty-browse-btn");
          if (emptyBrowse) {
            e.preventDefault();
            openBrowseRoomsModal();
            return;
          }
          const emptyCreate = e.target.closest("#rooms-empty-create-btn");
          if (emptyCreate) {
            e.preventDefault();
            const modal = typeof document !== "undefined" ? document.getElementById("create-room-modal") : null;
            if (modal) modal.style.display = "flex";
            return;
          }
          const leaveBtn = e.target.closest(".room-leave-btn");
          if (leaveBtn) {
            e.preventDefault();
            e.stopPropagation();
            const rid = leaveBtn.dataset.roomId;
            if (rid) await leaveRoomById(rid);
            return;
          }
          const starBtn = e.target.closest(".room-star-btn");
          if (starBtn) {
            e.preventDefault();
            e.stopPropagation();
            const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
            if (isGuest) return;
            const rid = starBtn.dataset.roomId;
            const rObj = rooms.find(x => x.room_id === rid);
            if (!rObj) return;
            const prevStarred = Boolean(rObj.is_starred);
            const nextStarred = !prevStarred;
            rObj.is_starred = nextStarred;
            render();
            try {
              const res = await client.call("room/favorite/toggle", { room_id: rid, starred: nextStarred });
              unwrapClientOrThrow(client, res);
            } catch (err) {
              rObj.is_starred = prevStarred;
              render();
              showPortalToast(err?.message || "Failed to update room favorite", true);
            }
            return;
          }
          const btn = e.target.closest(".room-btn");
          if (btn) {
            const rid = btn.dataset.roomId;
            const rObj = rooms.find(x => x.room_id === rid) || null;
            selectRoomObject(rObj || { room_id: rid }, { persist: true, userInitiated: true });
            render();
          }
        });
      }
      render();
      initRoomStreamWebSocket(bus, client);
      busUnsubs.push(bus.on("rooms:refresh", refreshRooms));
      busUnsubs.push(bus.on("identity:self:updated", () => {
        hasLoaded = false;
        refreshRooms();
      }));
      busUnsubs.push(bus.on("state:unreadRooms", render));
      busUnsubs.push(bus.on("state:activeRoomId", (nextRid) => {
        userSelectionSeq++;
        if (nextRid) writeCachedActiveRoomId(nextRid);
        render();
      }));
      refreshRooms();
    },
    unmount() {
      if (pollTimer) clearInterval(pollTimer);
      roomsRefreshSeq++;
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      hasLoaded = false;
      searchQuery = "";
      prevCanCreate = null;
      retryingStaleSelection = false;
      container = null;
    }
  };
}

let _autocompleteCatalog = { workflows: null, identities: null, lastLoaded: 0 };

export function isSlashCommandWorkflow(wf) {
  if (!wf || typeof wf !== "object") return false;
  const nk = String(wf.node_kind || "");
  if (!(nk.startsWith("workflow_") || wf.kind === "workflow") || wf.enabled === false) return false;
  const tags = Array.isArray(wf.data?.tags) ? wf.data.tags : (Array.isArray(wf.tags) ? wf.tags : []);
  return tags.includes("command");
}

export function getSlashAutocompleteSuggestions(workflows, query = "", slashPrefix = "/") {
  const q = String(query || "").trim().toLowerCase();
  const cmdWfs = (Array.isArray(workflows) ? workflows : []).filter(isSlashCommandWorkflow);
  const SYSTEM_PRIORITY = { help: 0, bug: 1, feature: 2 };
  const matched = [];
  for (const w of cmdWfs) {
    const shortTag = String(w.data?.tag || w.tag || "").trim();
    const shortLower = shortTag.toLowerCase();
    const cp = String(w.class_path || "").trim();
    const title = String(w.title || "").trim();
    const icon = w.node_kind === "workflow_primitive" || w.tier === "primitive" ? "⚡" : "🧩";
    const badge = w.node_kind === "workflow_primitive" || w.tier === "primitive" ? "T1" : "T2";
    const isSysCmd = Object.prototype.hasOwnProperty.call(SYSTEM_PRIORITY, shortLower) ? SYSTEM_PRIORITY[shortLower] : 99;
    const rankScore = (q && shortLower === q ? 0 : (q && shortLower.startsWith(q) ? 1 : 2)) * 100 + isSysCmd;
    if (slashPrefix === "//") {
      if (shortTag && (!q || shortLower.includes(q))) {
        matched.push({
          _rank: rankScore,
          icon,
          label: `//${shortTag}`,
          subtitle: title || cp,
          badge,
          insertText: shortTag,
          aliasBadge: cp !== shortTag ? cp : ""
        });
      }
    } else {
      const matchesTag = Boolean(shortTag && shortLower.includes(q));
      const matchesCp = cp.toLowerCase().includes(q);
      const matchesTitle = title.toLowerCase().includes(q);
      if (!q || matchesTag || matchesCp || matchesTitle) {
        const chosen = shortTag || cp;
        matched.push({
          _rank: rankScore,
          icon,
          label: shortTag ? `/${shortTag}` : `/${cp}`,
          subtitle: title || "",
          badge,
          aliasBadge: shortTag && shortTag !== cp ? cp : "",
          insertText: chosen
        });
      }
    }
  }
  matched.sort((a, b) => (a._rank - b._rank) || a.label.localeCompare(b.label));
  return matched.slice(0, 40).map(({ _rank, ...rest }) => rest);
}

async function ensureAutocompleteCatalog(client) {
  if (!client || client.principalId === "guest" || client.role === "guest") {
    return { workflows: [], identities: [], lastLoaded: 0 };
  }
  const now = Date.now();
  if (_autocompleteCatalog.workflows && _autocompleteCatalog.identities && (now - _autocompleteCatalog.lastLoaded) < 30000) {
    return _autocompleteCatalog;
  }
  const [clsResp, idResp] = await Promise.all([
    client.call("system/class/explore", {}),
    client.call("identity/primitive/list_directory", {})
  ]);
  const clsData = client.unwrapResult(clsResp) || {};
  const idData = client.unwrapResult(idResp) || {};
  _autocompleteCatalog.workflows = (Array.isArray(clsData.classes) ? clsData.classes : [])
    .filter(isSlashCommandWorkflow);
  _autocompleteCatalog.identities = Array.isArray(idData.identities) ? idData.identities : [];
  _autocompleteCatalog.lastLoaded = now;
  return _autocompleteCatalog;
}

export function attachChatAutocomplete(inputEl, client, bus = null) {
  const wrap = inputEl.parentElement;
  wrap.style.position = "relative";
  const menuEl = document.createElement("div");
  menuEl.className = "chat-autocomplete-menu";
  menuEl.style.cssText = "display:none;position:absolute;bottom:calc(100% + 6px);left:8px;right:8px;max-height:220px;overflow-y:auto;background:var(--bg-panel);border:1px solid var(--status-info);border-radius:9px;padding:5px;z-index:9600;box-shadow:0 16px 38px rgba(0,0,0,0.85);flex-direction:column;gap:3px;";
  wrap.appendChild(menuEl);

  let suggestions = [];
  let activeIdx = 0;
  let triggerInfo = null; // { mode: "slash" | "mention", startIdx, query }

  function closeMenu() {
    menuEl.style.display = "none";
    suggestions = [];
    triggerInfo = null;
  }

  function applySuggestion(item) {
    if (!triggerInfo) return;
    const val = inputEl.value;
    if (triggerInfo.mode === "slash") {
      const prefix = triggerInfo.prefix || "/";
      inputEl.value = `${prefix}${item.insertText} `;
    } else {
      const before = val.slice(0, triggerInfo.startIdx);
      const after = val.slice(inputEl.selectionStart || val.length);
      inputEl.value = `${before}@${item.insertText} ${after.replace(/^\s+/, "")}`;
    }
    closeMenu();
    inputEl.focus();
  }

  function renderMenu() {
    if (!suggestions.length) {
      closeMenu();
      return;
    }
    menuEl.style.display = "flex";
    menuEl.innerHTML = suggestions.map((s, idx) => `
      <div class="ac-row" data-idx="${idx}" style="display:flex;justify-content:space-between;align-items:center;gap:8px;padding:6px 9px;border-radius:6px;cursor:pointer;background:${idx === activeIdx ? "var(--status-info-bg)" : "transparent"};border:1px solid ${idx === activeIdx ? "var(--status-info-border)" : "transparent"};font-size:0.76rem;">
        <div style="display:flex;align-items:center;gap:7px;min-width:0;">
          <span>${escapeHtml(s.icon)}</span>
          <b style="font-family:monospace;color:var(--status-info);">${escapeHtml(s.label)}</b>
          ${s.aliasBadge ? `<span class="cx-badge" style="border-color:var(--status-info);color:var(--status-info);font-size:0.64rem;">${escapeHtml(s.aliasBadge)}</span>` : ""}
          <span style="color:var(--muted);font-size:0.71rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(s.subtitle)}</span>
        </div>
        <span style="font-size:0.65rem;font-family:monospace;color:var(--accent-text);flex-shrink:0;">${escapeHtml(s.badge)}</span>
      </div>
    `).join("");

    menuEl.querySelectorAll(".ac-row").forEach(row => {
      row.addEventListener("mousedown", (e) => {
        e.preventDefault();
        applySuggestion(suggestions[Number(row.dataset.idx)]);
      });
    });

    const activeRow = menuEl.querySelector(`.ac-row[data-idx="${activeIdx}"]`);
    if (activeRow && typeof activeRow.scrollIntoView === "function") {
      activeRow.scrollIntoView({ block: "nearest" });
    }
  }

  inputEl.addEventListener("input", async () => {
    const val = inputEl.value;
    const caret = inputEl.selectionStart || val.length;
    const upToCaret = val.slice(0, caret);

    // 1. Slash command at start of input: ^(\/\/?)([a-zA-Z0-9_.-]*)$
    const slashMatch = upToCaret.match(/^(\/\/?)([a-zA-Z0-9_.-]*)$/);
    if (slashMatch) {
      const slashPrefix = slashMatch[1]; // "/" or "//"
      const q = slashMatch[2].toLowerCase();
      triggerInfo = { mode: "slash", prefix: slashPrefix, startIdx: 0, query: q };
      const cat = await ensureAutocompleteCatalog(client);
      const allWfs = cat.workflows || [];
      suggestions = getSlashAutocompleteSuggestions(allWfs, q, slashPrefix);
      activeIdx = 0;
      renderMenu();
      return;
    }

    // 2. @mention anywhere before caret: (?:^|\s)@([a-zA-Z0-9_.-]*)$
    const mentionMatch = upToCaret.match(/(?:^|\s)@([a-zA-Z0-9_.-]*)$/);
    if (mentionMatch) {
      const q = mentionMatch[1].toLowerCase();
      const atPos = upToCaret.lastIndexOf("@");
      triggerInfo = { mode: "mention", startIdx: atPos, query: q };
      const cat = await ensureAutocompleteCatalog(client);
      const isGuest = !client?.principalId || client.principalId === "guest" || client.role === "guest";
      const activeRoom = bus?.getState?.("activeRoom") || null;
      const isNonSanctuary = Boolean(activeRoom && activeRoom.type !== "sanctuary");
      const broadcastItems = [];
      if (!isGuest && isNonSanctuary) {
        if ("here".startsWith(q) || !q) {
          broadcastItems.push({
            icon: "📣",
            label: "@here",
            subtitle: "Notify all joined human members in this room",
            badge: "broadcast",
            insertText: "here"
          });
        }
        const myPid = String(client?.principalId || "");
        const roomRoles = activeRoom?.metadata?.room_roles && typeof activeRoom.metadata.room_roles === "object"
          ? activeRoom.metadata.room_roles
          : {};
        const isRoomMod = Boolean(
          client?.role === "admin"
          || (myPid && activeRoom?.owner_principal_id === myPid)
          || (myPid && (roomRoles[myPid] === "owner" || roomRoles[myPid] === "moderator"))
        );
        if (isRoomMod && ("all".startsWith(q) || !q)) {
          broadcastItems.push({
            icon: "🚨",
            label: "@all",
            subtitle: "Room-wide moderator announcement",
            badge: "moderator",
            insertText: "all"
          });
        }
      }
      const identityItems = (cat.identities || [])
        .filter(i => {
          const handle = String(i.display_name || "").toLowerCase();
          const pid = String(i.principal_id || "").toLowerCase().replace(/^ident_/, "");
          return handle.includes(q) || pid.includes(q) || String(i.principal_id || "").toLowerCase().includes(q);
        })
        .slice(0, 10)
        .map(i => {
          const meta = typeof i.metadata === "object" && i.metadata ? i.metadata : {};
          const icon = unwrapAvatarIcon(meta.avatar) || unwrapAvatarIcon(meta.avatar_icon) || unwrapAvatarIcon(i.avatar_icon) || (i.type === "persona" ? "🤖" : "👤");
          const shortHandle = i.type === "persona"
            ? i.principal_id.replace(/^ident_/, "")
            : (String(i.display_name || i.principal_id).replace(/\s+/g, ""));
          return {
            icon,
            label: `@${shortHandle}`,
            subtitle: `${i.display_name} (${i.principal_id})`,
            badge: i.role,
            insertText: shortHandle
          };
        });
      suggestions = [...broadcastItems, ...identityItems].slice(0, 12);
      activeIdx = 0;
      renderMenu();
      return;
    }

    closeMenu();
  });

  inputEl.addEventListener("keydown", (e) => {
    if (menuEl.style.display !== "flex" || !suggestions.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      activeIdx = (activeIdx + 1) % suggestions.length;
      renderMenu();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      activeIdx = (activeIdx - 1 + suggestions.length) % suggestions.length;
      renderMenu();
    } else if (e.key === "Tab" || e.key === "Enter") {
      e.preventDefault();
      applySuggestion(suggestions[activeIdx]);
    } else if (e.key === "Escape") {
      closeMenu();
    }
  });

  inputEl.addEventListener("blur", () => {
    setTimeout(closeMenu, 150);
  });
}

function openImageLightbox(dataUrl, title = "Image Attachment") {
  const safeUrl = toRenderableMediaUrl(dataUrl);
  if (!safeUrl) {
    showPortalToast("Blocked unsafe image URL", true);
    return;
  }
  const existing = document.getElementById("flock-img-lightbox-modal");
  if (existing) existing.remove();

  const modal = document.createElement("div");
  modal.id = "flock-img-lightbox-modal";
  modal.className = "modal-backdrop";
  modal.style.cssText = "display:flex;z-index:9999;background:var(--bg-backdrop);backdrop-filter:blur(6px);";
  modal.innerHTML = `
    <div style="display:flex;flex-direction:column;align-items:center;gap:10px;max-width:92vw;max-height:90vh;padding:14px;background:var(--bg-panel);border:1px solid var(--border);border-radius:12px;box-shadow:0 24px 60px rgba(0,0,0,0.85);">
      <div style="display:flex;justify-content:space-between;align-items:center;width:100%;gap:16px;">
        <span style="font-weight:700;font-size:0.84rem;font-family:monospace;color:var(--text);">🖼️ ${escapeHtml(title)}</span>
        <div style="display:flex;gap:6px;">
          <a href="${escapeHtml(safeUrl)}" download="${escapeHtml(title)}" class="btn btn-sm btn-ghost" style="text-decoration:none;">⬇ Download</a>
          <button type="button" id="lb-close-btn" class="btn btn-sm">✕ Close</button>
        </div>
      </div>
      <img src="${escapeHtml(safeUrl)}" alt="${escapeHtml(title)}" style="max-width:86vw;max-height:78vh;border-radius:8px;object-fit:contain;border:1px solid var(--border);" />
    </div>
  `;
  modal.addEventListener("click", (e) => {
    if (e.target === modal || e.target.closest("#lb-close-btn")) modal.remove();
  });
  document.body.appendChild(modal);
}

const _roomCommandHistory = new Map(); // roomId -> Array<string>
const _globalCommandHistory = []; // fallback if active room is null
const _chatMessagesByRoom = new Map(); // roomId -> Array<message>
const _chatDraftsByRoom = new Map(); // roomId -> string
const _chatScrollByRoom = new Map(); // roomId -> { scrollTop: number, atBottom: boolean }
const _wingmanMessagesByRoom = new Map(); // roomId -> Array<message>
const _wingmanDraftsByRoom = new Map(); // roomId -> string

function _draftStorageKey(prefix, principalId) {
  return `${prefix}_${principalId || "guest"}`;
}

function _loadPersistedDraftMap(prefix, principalId) {
  if (typeof localStorage === "undefined") return {};
  try {
    const raw = localStorage.getItem(_draftStorageKey(prefix, principalId));
    const parsed = raw ? JSON.parse(raw) : null;
    return (parsed && typeof parsed === "object" && !Array.isArray(parsed)) ? parsed : {};
  } catch (_) {
    return {};
  }
}

function _savePersistedDraftMap(prefix, principalId, obj) {
  if (typeof localStorage === "undefined") return;
  try {
    localStorage.setItem(_draftStorageKey(prefix, principalId), JSON.stringify(obj || {}));
  } catch (_) {}
}

function getCachedRoomMessages(storeMap, bus, busKey, roomId) {
  if (!roomId) return null;
  if (storeMap.has(roomId)) return storeMap.get(roomId);
  const shellMap = bus?.getState?.(busKey, null);
  if (shellMap && Array.isArray(shellMap[roomId])) {
    storeMap.set(roomId, shellMap[roomId]);
    return shellMap[roomId];
  }
  return null;
}

function setCachedRoomMessages(storeMap, bus, busKey, roomId, list) {
  if (!roomId || !Array.isArray(list)) return;
  storeMap.set(roomId, list);
  if (bus && bus.sharedState) {
    const prev = (bus.sharedState[busKey] && typeof bus.sharedState[busKey] === "object") ? bus.sharedState[busKey] : {};
    prev[roomId] = list;
    bus.sharedState[busKey] = prev;
  }
}

function getRoomDraft(storeMap, bus, busKey, storagePrefix, principalId, roomId) {
  if (!roomId) return "";
  if (storeMap.has(roomId)) return String(storeMap.get(roomId) || "");
  const shellMap = bus?.getState?.(busKey, null);
  if (shellMap && typeof shellMap[roomId] === "string") {
    storeMap.set(roomId, shellMap[roomId]);
    return shellMap[roomId];
  }
  const persisted = _loadPersistedDraftMap(storagePrefix, principalId);
  if (typeof persisted[roomId] === "string") {
    storeMap.set(roomId, persisted[roomId]);
    if (bus && bus.sharedState) {
      const prev = (bus.sharedState[busKey] && typeof bus.sharedState[busKey] === "object") ? bus.sharedState[busKey] : {};
      prev[roomId] = persisted[roomId];
      bus.sharedState[busKey] = prev;
    }
    return persisted[roomId];
  }
  return "";
}

function setRoomDraft(storeMap, bus, busKey, storagePrefix, principalId, roomId, text) {
  if (!roomId) return;
  const val = String(text ?? "");
  if (val) storeMap.set(roomId, val);
  else storeMap.delete(roomId);
  const shellPrev = (bus?.sharedState?.[busKey] && typeof bus.sharedState[busKey] === "object") ? { ...bus.sharedState[busKey] } : {};
  if (val) shellPrev[roomId] = val;
  else delete shellPrev[roomId];
  if (bus && bus.sharedState) {
    bus.sharedState[busKey] = shellPrev;
  }
  const persisted = _loadPersistedDraftMap(storagePrefix, principalId);
  if (val) persisted[roomId] = val;
  else delete persisted[roomId];
  _savePersistedDraftMap(storagePrefix, principalId, persisted);
}

function recordMessageHistory(roomId, text) {
  const trimmed = String(text || "").trim();
  if (!trimmed) return;
  const list = roomId ? (_roomCommandHistory.get(roomId) || []) : _globalCommandHistory;
  if (list.length === 0 || list[list.length - 1] !== trimmed) {
    list.push(trimmed);
    if (list.length > 50) list.shift();
  }
  if (roomId) _roomCommandHistory.set(roomId, list);
}

function getRoomHistory(roomId) {
  return roomId ? (_roomCommandHistory.get(roomId) || []) : _globalCommandHistory;
}

function autoResizeTextarea(ta) {
  if (!ta) return;
  const minH = 38;
  const maxH = 150;
  ta.style.minHeight = `${minH}px`;
  ta.style.height = "auto";
  const sh = ta.scrollHeight || 0;
  const nextH = Math.max(minH, Math.min(sh > 0 ? sh : minH, maxH));
  ta.style.height = nextH + "px";
  ta.style.overflowY = sh > maxH ? "auto" : "hidden";
}

function attachChatInputEnhancements(ta, formEl, getRoomId, draftHooks = null) {
  let historyCursor = -1;
  let draftBeforeHistory = "";

  function scheduleResize() {
    autoResizeTextarea(ta);
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => autoResizeTextarea(ta));
    }
  }

  scheduleResize();

  ta.addEventListener("input", () => {
    autoResizeTextarea(ta);
    const rid = typeof getRoomId === "function" ? getRoomId() : null;
    if (rid && draftHooks && typeof draftHooks.onDraftChange === "function") {
      draftHooks.onDraftChange(rid, ta.value);
    }
    if (historyCursor !== -1) {
      const hist = getRoomHistory(rid);
      if (ta.value !== (hist[historyCursor] || "")) {
        historyCursor = -1;
        draftBeforeHistory = "";
      }
    }
  });

  ta.addEventListener("keydown", (e) => {
    const menuEl = ta.parentElement ? ta.parentElement.querySelector(".chat-autocomplete-menu") : null;
    const isMenuOpen = menuEl && menuEl.style.display === "flex";
    if (isMenuOpen) return;

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (typeof formEl.requestSubmit === "function") {
        formEl.requestSubmit();
      } else {
        formEl.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
      }
      return;
    }

    if (e.key === "ArrowUp") {
      const isFirstLine = !ta.value.slice(0, ta.selectionStart).includes("\n");
      if (isFirstLine) {
        const hist = getRoomHistory(typeof getRoomId === "function" ? getRoomId() : null);
        if (!hist.length) return;
        if (historyCursor === -1) {
          draftBeforeHistory = ta.value;
          historyCursor = hist.length - 1;
        } else if (historyCursor > 0) {
          historyCursor--;
        }
        ta.value = hist[historyCursor];
        autoResizeTextarea(ta);
        ta.setSelectionRange(0, 0);
        e.preventDefault();
      }
      return;
    }

    if (e.key === "ArrowDown") {
      const isLastLine = !ta.value.slice(ta.selectionEnd).includes("\n");
      if (historyCursor !== -1 && isLastLine) {
        const hist = getRoomHistory(typeof getRoomId === "function" ? getRoomId() : null);
        if (historyCursor < hist.length - 1) {
          historyCursor++;
          ta.value = hist[historyCursor];
        } else {
          historyCursor = -1;
          ta.value = draftBeforeHistory;
        }
        autoResizeTextarea(ta);
        ta.selectionStart = ta.selectionEnd = ta.value.length;
        e.preventDefault();
      }
      return;
    }
  });

  return {
    resetDraft() {
      historyCursor = -1;
      draftBeforeHistory = "";
      ta.value = "";
      ta.style.minHeight = "38px";
      ta.style.height = "38px";
      ta.style.overflowY = "hidden";
      const rid = typeof getRoomId === "function" ? getRoomId() : null;
      if (rid && draftHooks && typeof draftHooks.onDraftClear === "function") {
        draftHooks.onDraftClear(rid);
      }
    },
    setDraftValue(val) {
      historyCursor = -1;
      draftBeforeHistory = "";
      ta.value = String(val ?? "");
      ta.style.minHeight = "38px";
      ta.style.height = "38px";
      if (ta.value) scheduleResize();
      else ta.style.overflowY = "hidden";
    }
  };
}

function formatChatMessageBody(rawText) {
  if (!rawText) return "";
  const str = String(rawText);

  // 1. Extract fenced code blocks first
  const codeBlocks = [];
  // Multi-line fenced blocks: ```lang\ncode``` or ```\ncode```
  let withoutFences = str.replace(/```([a-zA-Z0-9_+-]*)\s*?\r?\n([\s\S]*?)```/g, (_, langTag, codeContent) => {
    const token = `\u0000CB_${codeBlocks.length}\u0000`;
    const lang = (langTag || "CODE").trim().toUpperCase();
    const cleanCode = codeContent.replace(/^\r?\n+|\r?\n+$/g, "");
    const safeCode = escapeHtml(cleanCode);
    const encoded = encodeURIComponent(cleanCode);
    const blockHtml = `<div class="chat-code-block" style="white-space:normal;margin:6px 0;background:var(--bg-code);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-family:monospace;font-size:0.75rem;"><div class="chat-code-hdr" style="white-space:normal;display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);text-transform:uppercase;letter-spacing:0.04em;">${escapeHtml(lang)}</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encoded}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy</button></div><pre style="margin:0;padding:8px 10px;overflow-x:auto;color:var(--text);white-space:pre-wrap;word-break:break-word;font-family:inherit;font-size:0.75rem;line-height:1.45;"><code>${safeCode}</code></pre></div>`;
    codeBlocks.push(blockHtml);
    return token;
  });

  // Single-line fenced blocks: ```code```
  withoutFences = withoutFences.replace(/```([\s\S]*?)```/g, (_, codeContent) => {
    const token = `\u0000CB_${codeBlocks.length}\u0000`;
    const lang = "CODE";
    const cleanCode = codeContent.replace(/^\r?\n+|\r?\n+$/g, "").trim();
    const safeCode = escapeHtml(cleanCode);
    const encoded = encodeURIComponent(cleanCode);
    const blockHtml = `<div class="chat-code-block" style="white-space:normal;margin:6px 0;background:var(--bg-code);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-family:monospace;font-size:0.75rem;"><div class="chat-code-hdr" style="white-space:normal;display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);text-transform:uppercase;letter-spacing:0.04em;">${escapeHtml(lang)}</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encoded}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy</button></div><pre style="margin:0;padding:8px 10px;overflow-x:auto;color:var(--text);white-space:pre-wrap;word-break:break-word;font-family:inherit;font-size:0.75rem;line-height:1.45;"><code>${safeCode}</code></pre></div>`;
    codeBlocks.push(blockHtml);
    return token;
  });

  // 2. Extract inline code `...`
  const inlineCodes = [];
  const withoutInline = withoutFences.replace(/`([^`\r\n]+)`/g, (_, code) => {
    const token = `\u0000IC_${inlineCodes.length}\u0000`;
    const safeInline = escapeHtml(code);
    inlineCodes.push(`<code class="chat-inline-code" style="font-family:monospace;background:var(--bg-subtle);border:1px solid var(--border);padding:1px 5px;border-radius:4px;color:var(--status-info);font-size:0.88em;">${safeInline}</code>`);
    return token;
  });

  // 3. Escape HTML of remaining text
  let escaped = escapeHtml(withoutInline);

  // 4. Highlight @mentions in remaining text
  escaped = escaped.replace(/(^|\s)(@[a-zA-Z0-9_.-]+)/g, (m, pre, tag) => {
    return `${pre}<span class="chat-mention-pill" style="color:var(--status-warn);background:var(--status-warn-bg);border:1px solid var(--status-warn-border);padding:0 5px;border-radius:4px;font-family:monospace;font-weight:700;">${tag}</span>`;
  });

  // 5. Convert newlines in regular text to <br>
  escaped = escaped.replace(/\r?\n/g, "<br>");

  // Clean up adjacent <br> immediately surrounding fenced code blocks
  escaped = escaped.replace(/(?:<br>)?\u0000CB_(\d+)\u0000(?:<br>)?/g, "\u0000CB_$1\u0000");

  // 6. Restore inline code using function replacer (() => html) to prevent $1/$2 corruption (Guard 1)
  let restored = escaped.replace(/\u0000IC_(\d+)\u0000/g, (_, idx) => inlineCodes[Number(idx)] || "");

  // 7. Restore fenced code blocks using function replacer (() => html) to prevent $1/$2 corruption (Guard 1)
  restored = restored.replace(/\u0000CB_(\d+)\u0000/g, (_, idx) => codeBlocks[Number(idx)] || "");

  return restored;
}

function formatTextWithMentionPills(text) {
  return formatChatMessageBody(text);
}

export function renderWorkflowOutputCard(meta, m) {
  if (!meta || typeof meta !== "object") return "";
  let out = meta.command_result !== undefined ? meta.command_result
    : (meta.workflow_output !== undefined ? meta.workflow_output
    : (meta.declarative_output !== undefined ? meta.declarative_output
    : (meta.slash_command ? (meta.output !== undefined ? meta.output : (meta.result !== undefined ? meta.result : null)) : null)));

  if (out === null || out === undefined) return "";

  if (typeof out === "string" && (out.startsWith("[") || out.startsWith("{"))) {
    try { out = JSON.parse(out); } catch (_) {}
  }

  const contentStr = String(m?.content || "").trim();

  // If string, check trivial or duplicate
  if (typeof out === "string") {
    const trimmed = out.trim();
    if (!trimmed || trimmed === contentStr) return "";
    return `<div class="chat-output-card" style="white-space:normal;margin-top:6px;background:var(--bg-code);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-size:0.73rem;"><div style="display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-family:monospace;font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);">📦 WORKFLOW OUTPUT</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encodeURIComponent(trimmed)}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy</button></div><pre style="margin:0;padding:8px 10px;overflow-x:auto;color:var(--text-secondary);font-family:monospace;font-size:0.72rem;white-space:pre-wrap;word-break:break-word;"><code>${escapeHtml(trimmed)}</code></pre></div>`;
  }

  if (typeof out !== "object") {
    const str = String(out);
    if (!str || str === contentStr) return "";
    return `<div class="chat-output-card" style="white-space:normal;margin-top:6px;background:var(--bg-code);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-size:0.73rem;"><div style="display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-family:monospace;font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);">📦 WORKFLOW OUTPUT</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encodeURIComponent(str)}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy</button></div><div style="padding:6px 10px;font-family:monospace;font-size:0.74rem;color:var(--text-secondary);">${escapeHtml(str)}</div></div>`;
  }

  // Handle Array
  if (Array.isArray(out)) {
    if (out.length === 0) return "";
    const jsonStr = JSON.stringify(out, null, 2);
    if (jsonStr === contentStr || JSON.stringify(out) === contentStr) return "";

    const hasObjects = out.some(it => it && typeof it === "object" && !Array.isArray(it));
    if (hasObjects) {
      const allKeys = [];
      for (const row of out.slice(0, 15)) {
        if (row && typeof row === "object" && !Array.isArray(row)) {
          for (const k of Object.keys(row)) {
            if (!allKeys.includes(k)) allKeys.push(k);
          }
        }
      }
      const displayKeys = allKeys.slice(0, 7);
      return `<div class="chat-output-card" style="white-space:normal;margin-top:6px;background:var(--bg-subtle);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-size:0.73rem;"><div style="display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-family:monospace;font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);">📊 WORKFLOW OUTPUT (${out.length} items)</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encodeURIComponent(jsonStr)}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy JSON</button></div><div style="overflow-x:auto;max-height:220px;"><table style="width:100%;border-collapse:collapse;font-family:monospace;font-size:0.71rem;text-align:left;"><thead><tr style="background:var(--bg-subtle);color:var(--status-info);border-bottom:1px solid var(--status-info-bg);">${displayKeys.map(k => `<th style="padding:4px 8px;white-space:nowrap;">${escapeHtml(k)}</th>`).join("")}</tr></thead><tbody>${out.slice(0, 30).map(row => `<tr style="border-bottom:1px solid var(--bg-subtle);">${displayKeys.map(k => {
        const cellVal = (row && typeof row === "object") ? row[k] : "";
        const strVal = (cellVal !== null && typeof cellVal === "object") ? JSON.stringify(cellVal) : String(cellVal ?? "");
        return `<td style="padding:4px 8px;max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-secondary);">${escapeHtml(strVal)}</td>`;
      }).join("")}</tr>`).join("")}</tbody></table></div>${out.length > 30 ? `<div style="padding:3px 8px;font-size:0.65rem;color:var(--muted);background:var(--bg-subtle);border-top:1px solid var(--bg-subtle);font-family:monospace;">Showing 30 of ${out.length} items</div>` : ""}</div>`;
    }

    return `<div class="chat-output-card" style="white-space:normal;margin-top:6px;background:var(--bg-code);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-size:0.73rem;"><div style="display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-family:monospace;font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);">📦 WORKFLOW OUTPUT (${out.length} items)</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encodeURIComponent(jsonStr)}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy JSON</button></div><pre style="margin:0;padding:8px 10px;overflow-x:auto;color:var(--text-secondary);font-family:monospace;font-size:0.72rem;white-space:pre-wrap;word-break:break-word;"><code>${escapeHtml(jsonStr)}</code></pre></div>`;
  }

  if (out && typeof out === "object" && out.kind === "wingman_help_card") {
    const summaryHtml = out.screen_summary
      ? `<div style="color:var(--text);line-height:1.4;">${escapeHtml(out.screen_summary)}</div>`
      : "";
    const guides = Array.isArray(out.matched_guides) ? out.matched_guides.slice(0, 2) : [];
    const guidesHtml = guides.map(g => {
      const facts = Array.isArray(g.facts) ? g.facts.slice(0, 4) : [];
      return `
        <div class="wingman-help-guide">
          <div style="font-weight:700;color:var(--status-info);font-size:0.74rem;">📘 ${escapeHtml(g.title || g.guide_id || "Guide")}</div>
          ${g.summary ? `<div style="color:var(--text-secondary);font-size:0.71rem;margin-top:2px;">${escapeHtml(g.summary)}</div>` : ""}
          ${facts.length ? `<ul style="margin:4px 0 0 16px;padding:0;color:var(--muted);font-size:0.7rem;display:flex;flex-direction:column;gap:2px;">${facts.map(f => `<li>${escapeHtml(f)}</li>`).join("")}</ul>` : ""}
        </div>
      `;
    }).join("");
    const opts = Array.isArray(out.quick_options) ? out.quick_options.slice(0, 3) : [];
    const optsHtml = opts.length ? `
      <div style="display:flex;flex-direction:column;gap:4px;">
        ${opts.map((o, idx) => `
          <button type="button" class="wingman-help-opt-btn" data-help-prompt="${escapeHtml(o.prompt || o.label || "")}" data-help-topic="${escapeHtml(o.topic || "")}">
            ${idx + 1}. ${escapeHtml(o.label || o.prompt || "Ask")}
          </button>
        `).join("")}
      </div>
    ` : "";
    const cmds = Array.isArray(out.available_commands) ? out.available_commands : [];
    const cmdsHtml = cmds.length ? `
      <div class="wingman-help-cmds" style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;">
        <span style="font-size:0.68rem;color:var(--muted);font-family:monospace;">Commands:</span>
        ${cmds.slice(0, 12).map(c => {
          const t = String((c && (c.tag || c.class_path)) || "").trim();
          const title = String((c && (c.title || c.class_path)) || "");
          return t ? `<span class="cx-badge" title="${escapeHtml(title)}" style="font-family:monospace;font-size:0.66rem;border-color:var(--status-info-border);color:var(--status-info);">/${escapeHtml(t)}</span>` : "";
        }).join("")}
      </div>
    ` : "";
    return `
      <div class="wingman-help-card">
        <div style="display:flex;align-items:center;justify-content:space-between;font-family:monospace;font-size:0.67rem;color:var(--status-info);font-weight:700;">
          <span>💡 SCREEN-AWARE HELP</span>
          ${out.role ? `<span style="color:var(--muted);">role: ${escapeHtml(out.role)}</span>` : ""}
        </div>
        ${summaryHtml}
        ${guidesHtml}
        ${cmdsHtml}
        ${optsHtml}
      </div>
    `;
  }

  if (out && typeof out === "object" && out.type === "tracker_ticket_card") {
    return formatTrackerTicketCardHtml(out);
  }

  // Handle Object
  const keys = Object.keys(out);
  if (keys.length === 0) return "";
  if (keys.length === 1 && (keys[0] === "status" || keys[0] === "posted" || keys[0] === "ok")) {
    const v = out[keys[0]];
    if (v === true || v === "ok" || v === "completed") return "";
  }
  if (keys.length === 2 && keys.includes("status") && (keys.includes("posted") || keys.includes("room_id") || keys.includes("message_id"))) {
    return "";
  }

  const jsonStr = JSON.stringify(out, null, 2);
  if (jsonStr === contentStr || JSON.stringify(out) === contentStr) return "";

  const isFlat = keys.length <= 6 && keys.every(k => {
    const v = out[k];
    return v === null || typeof v !== "object";
  });

  if (isFlat) {
    return `<div class="chat-output-card" style="white-space:normal;margin-top:6px;background:var(--bg-subtle);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-size:0.73rem;"><div style="display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-family:monospace;font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);">📦 WORKFLOW RESULT</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encodeURIComponent(jsonStr)}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy JSON</button></div><div style="padding:6px 10px;display:grid;grid-template-columns:repeat(auto-fit, minmax(180px, 1fr));gap:6px;font-family:monospace;font-size:0.71rem;">${keys.map(k => `<div style="background:var(--bg-subtle);padding:4px 7px;border-radius:4px;border:1px solid var(--bg-subtle);overflow:hidden;"><span style="color:var(--muted);font-size:0.67rem;">${escapeHtml(k)}:</span><div style="color:var(--text);font-weight:600;text-overflow:ellipsis;overflow:hidden;white-space:nowrap;">${escapeHtml(String(out[k] ?? ""))}</div></div>`).join("")}</div></div>`;
  }

  return `<div class="chat-output-card" style="white-space:normal;margin-top:6px;background:var(--bg-code);border:1px solid var(--status-info-bg);border-radius:6px;overflow:hidden;font-size:0.73rem;"><div style="display:flex;justify-content:space-between;align-items:center;padding:4px 8px;background:var(--bg-panel);border-bottom:1px solid var(--status-info-bg);font-family:monospace;font-size:0.67rem;color:var(--muted);"><span style="font-weight:700;color:var(--status-info);">📦 WORKFLOW RESULT</span><button type="button" class="btn btn-sm btn-ghost chat-code-copy-btn" data-code="${encodeURIComponent(jsonStr)}" style="padding:1px 6px;font-size:0.66rem;height:auto;line-height:1.4;">📋 Copy JSON</button></div><pre style="margin:0;padding:8px 10px;max-height:220px;overflow:auto;color:var(--text-secondary);font-family:monospace;font-size:0.72rem;white-space:pre-wrap;word-break:break-word;"><code>${escapeHtml(jsonStr)}</code></pre></div>`;
}

function safeRenderWorkflowOutputCard(meta, m) {
  try {
    return renderWorkflowOutputCard(meta, m);
  } catch (err) {
    recordClientError({
      source: "portal",
      endpoint: "renderWorkflowOutputCard",
      message: err?.message || String(err)
    });
    return "";
  }
}

function renderMessageContentWithImages(rawContent) {
  const str = String(rawContent || "").trim();
  const imgTagRegex = /\[(img|file)_artifact:([a-zA-Z0-9_]+):([^:\]]+):(\d+)\]/g;
  let lastIdx = 0;
  let html = "";
  let match;
  while ((match = imgTagRegex.exec(str)) !== null) {
    const before = str.slice(lastIdx, match.index);
    if (before) html += `<span>${formatChatMessageBody(before)}</span>`;
    const tagKind = match[1];
    const artId = match[2];
    const fileName = match[3];
    const sizeKb = Math.max(1, Math.round(Number(match[4] || 0) / 1024));
    if (tagKind === "file") {
      html += `
        <div class="chat-file-tile" data-art-id="${escapeHtml(artId)}" title="Saved in Room Artifacts (${escapeHtml(artId)})" style="display:inline-flex;align-items:center;gap:6px;margin-top:6px;padding:5px 9px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:8px;font-size:0.72rem;font-family:monospace;color:var(--text-secondary);max-width:300px;">
          <span style="font-size:0.95rem;">📎</span>
          <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(fileName)}</span>
          <span style="color:var(--muted);">${sizeKb} KB</span>
        </div>
      `;
      lastIdx = imgTagRegex.lastIndex;
      continue;
    }
    const cachedUrl = getCachedImageUrl(artId);
    if (cachedUrl === "DELETED") {
      html += `
        <div style="display:inline-flex;align-items:center;gap:6px;margin-top:4px;padding:4px 9px;background:var(--status-danger-bg);border:1px dashed var(--status-danger-border);border-radius:6px;font-size:0.72rem;color:var(--status-danger);font-family:monospace;">
          🗑️ [Image artifact removed: ${escapeHtml(fileName)}]
        </div>
      `;
    } else {
      html += `
        <div class="chat-img-tile" data-art-id="${escapeHtml(artId)}" data-art-name="${escapeHtml(fileName)}" style="display:inline-flex;flex-direction:column;gap:4px;margin-top:6px;padding:6px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:8px;cursor:pointer;max-width:260px;">
          ${cachedUrl
            ? `<img src="${escapeHtml(cachedUrl)}" alt="${escapeHtml(fileName)}" style="max-width:240px;max-height:165px;border-radius:6px;object-fit:cover;" />`
            : `<div class="chat-img-placeholder" style="width:210px;height:110px;display:flex;align-items:center;justify-content:center;background:var(--bg-card);border-radius:6px;font-size:0.73rem;color:var(--muted);">🖼️ Loading ${escapeHtml(fileName)}...</div>`
          }
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:0.68rem;font-family:monospace;color:var(--muted);">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(fileName)}</span>
            <span>${sizeKb} KB • 🔍</span>
          </div>
        </div>
      `;
    }
    lastIdx = imgTagRegex.lastIndex;
  }
  const rem = str.slice(lastIdx);
  if (rem) html += `<span>${formatChatMessageBody(rem)}</span>`;
  return html || "";
}

function buildDomArtifactTile(tagKind, artId, fileName, sizeKb) {
  if (tagKind === "file") {
    const tile = document.createElement("div");
    tile.className = "chat-file-tile";
    tile.dataset.artId = artId;
    tile.title = `Saved in Room Artifacts (${artId})`;
    tile.style.cssText = "display:inline-flex;align-items:center;gap:6px;margin-top:6px;padding:5px 9px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:8px;font-size:0.72rem;font-family:monospace;color:var(--text-secondary);max-width:300px;";
    const ico = document.createElement("span");
    ico.style.fontSize = "0.95rem";
    ico.textContent = "📎";
    const nm = document.createElement("span");
    nm.style.cssText = "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";
    nm.textContent = fileName;
    const sz = document.createElement("span");
    sz.style.color = "var(--muted)";
    sz.textContent = `${sizeKb} KB`;
    tile.append(ico, nm, sz);
    return tile;
  }
  const cachedUrl = getCachedImageUrl(artId);
  if (cachedUrl === "DELETED") {
    const rmDiv = document.createElement("div");
    rmDiv.style.cssText = "display:inline-flex;align-items:center;gap:6px;margin-top:4px;padding:4px 9px;background:var(--status-danger-bg);border:1px dashed var(--status-danger-border);border-radius:6px;font-size:0.72rem;color:var(--status-danger);font-family:monospace;";
    rmDiv.textContent = `🗑️ [Image artifact removed: ${fileName}]`;
    return rmDiv;
  }
  const tile = document.createElement("div");
  tile.className = "chat-img-tile";
  tile.dataset.artId = artId;
  tile.dataset.artName = fileName;
  tile.style.cssText = "display:inline-flex;flex-direction:column;gap:4px;margin-top:6px;padding:6px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:8px;cursor:pointer;max-width:260px;";
  if (cachedUrl) {
    const img = document.createElement("img");
    img.src = cachedUrl;
    img.alt = fileName;
    img.style.cssText = "max-width:240px;max-height:165px;border-radius:6px;object-fit:cover;";
    tile.appendChild(img);
  } else {
    const ph = document.createElement("div");
    ph.className = "chat-img-placeholder";
    ph.style.cssText = "width:210px;height:110px;display:flex;align-items:center;justify-content:center;background:var(--bg-card);border-radius:6px;font-size:0.73rem;color:var(--muted);";
    ph.textContent = `🖼️ Loading ${fileName}...`;
    tile.appendChild(ph);
  }
  const metaRow = document.createElement("div");
  metaRow.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:0.68rem;font-family:monospace;color:var(--muted);";
  const fnSpan = document.createElement("span");
  fnSpan.style.cssText = "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;";
  fnSpan.textContent = fileName;
  const infoSpan = document.createElement("span");
  infoSpan.textContent = `${sizeKb} KB • 🔍`;
  metaRow.append(fnSpan, infoSpan);
  tile.appendChild(metaRow);
  return tile;
}

function mountChatMessageBody(bodyEl, rawContent, mdOpts = {}) {
  if (!bodyEl || typeof document === "undefined" || typeof document.createDocumentFragment !== "function") return;
  const str = String(rawContent || "").trim();
  const frag = document.createDocumentFragment();
  const imgTagRegex = /\[(img|file)_artifact:([a-zA-Z0-9_]+):([^:\]]+):(\d+)\]/g;
  let lastIdx = 0;
  let match;
  while ((match = imgTagRegex.exec(str)) !== null) {
    const before = str.slice(lastIdx, match.index);
    if (before) {
      const span = document.createElement("span");
      span.appendChild(renderChatMarkdownToFragment(before, mdOpts));
      frag.appendChild(span);
    }
    const sizeKb = Math.max(1, Math.round(Number(match[4] || 0) / 1024));
    frag.appendChild(buildDomArtifactTile(match[1], match[2], match[3], sizeKb));
    lastIdx = imgTagRegex.lastIndex;
  }
  const rem = str.slice(lastIdx);
  if (rem) {
    const span = document.createElement("span");
    span.appendChild(renderChatMarkdownToFragment(rem, mdOpts));
    frag.appendChild(span);
  }
  bodyEl.replaceChildren(frag);
}

async function hydrateInlineImages(containerEl, client, { onImageLoaded } = {}) {
  if (!containerEl) return;
  if (containerEl._imgObserver) {
    try { containerEl._imgObserver.disconnect(); } catch (_) {}
    containerEl._imgObserver = null;
  }

  const bindTileClick = (tile, url, artName) => {
    if (!tile.dataset.boundClick) {
      tile.dataset.boundClick = "1";
      tile.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        openImageLightbox(url, artName);
      });
    }
  };

  const applyTileUrl = (tile, artName, url) => {
    if (url === "DELETED") {
      const rmDiv = document.createElement("div");
      rmDiv.style.cssText = "display:inline-flex;align-items:center;gap:6px;margin-top:4px;padding:4px 9px;background:var(--status-danger-bg);border:1px dashed var(--status-danger-border);border-radius:6px;font-size:0.72rem;color:var(--status-danger);font-family:monospace;";
      rmDiv.textContent = `🗑️ [Image artifact removed: ${artName}]`;
      tile.replaceWith(rmDiv);
    } else if (url) {
      const ph = tile.querySelector(".chat-img-placeholder");
      if (ph) {
        const img = document.createElement("img");
        img.src = url;
        img.alt = artName;
        img.style.cssText = "max-width:240px;max-height:165px;border-radius:6px;object-fit:cover;";
        if (typeof onImageLoaded === "function") {
          img.addEventListener("load", () => onImageLoaded(), { once: true });
        }
        ph.replaceWith(img);
      }
      bindTileClick(tile, url, artName);
    }
  };

  const tiles = containerEl.querySelectorAll(".chat-img-tile");
  const pendingTiles = [];
  for (const tile of tiles) {
    const artId = tile.dataset.artId;
    const artName = tile.dataset.artName || "image.png";
    if (!artId) continue;
    const warmUrl = getCachedImageUrl(artId);
    if (warmUrl) {
      applyTileUrl(tile, artName, warmUrl);
    } else {
      pendingTiles.push(tile);
    }
  }

  if (!pendingTiles.length) return;

  if (typeof IntersectionObserver === "function") {
    const obs = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const tile = entry.target;
        obs.unobserve(tile);
        const artId = tile.dataset.artId;
        const artName = tile.dataset.artName || "image.png";
        fetchImageUrl(client, artId)
          .then((url) => {
            if (tile.isConnected && url) {
              applyTileUrl(tile, artName, url);
              if (typeof onImageLoaded === "function") onImageLoaded();
            }
          })
          .catch(() => {});
      }
    }, { root: containerEl, rootMargin: "250px 0px", threshold: 0.01 });
    containerEl._imgObserver = obs;
    pendingTiles.forEach(t => obs.observe(t));
  } else {
    for (const tile of pendingTiles) {
      const artId = tile.dataset.artId;
      const artName = tile.dataset.artName || "image.png";
      const url = await fetchImageUrl(client, artId).catch(() => null);
      if (url && tile.isConnected) {
        applyTileUrl(tile, artName, url);
        if (typeof onImageLoaded === "function") onImageLoaded();
      }
    }
  }
}

// Shared staging controller for Chat Stream + Sanctuary Wingman composer attachments.
// Dropped / pasted / picked files are staged in `.chat-staged-images`, then uploaded on submit:
// images -> room.artifact.upload_image ([img_artifact:...]), other files -> room.artifact.save ([file_artifact:...]).
function createStagedAttachments({ client, bus, getBar }) {
  let items = [];

  function render() {
    const bar = getBar();
    if (!bar) return;
    if (!items.length) {
      bar.style.display = "none";
      bar.innerHTML = "";
      return;
    }
    bar.style.display = "flex";
    bar.innerHTML = items.map((it, idx) => `
      <div style="display:inline-flex;align-items:center;gap:6px;padding:4px 8px;background:var(--bg-card);border:1px solid var(--border);border-radius:7px;font-size:0.72rem;">
        ${it.kind === "image"
          ? `<img src="${escapeHtml(it.data_url)}" style="width:28px;height:28px;border-radius:4px;object-fit:cover;" />`
          : `<span style="font-size:1rem;">${it.kind === "text" ? "📄" : "📎"}</span>`}
        <span style="font-family:monospace;max-width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(it.name)}">${escapeHtml(it.name)}</span>
        <span style="font-family:monospace;color:var(--muted);">${escapeHtml(formatByteSize(it.size_bytes))}</span>
        <button type="button" class="btn-rm-staged" data-idx="${idx}" title="Remove attachment" style="background:transparent;border:none;color:var(--status-danger);cursor:pointer;font-size:0.85rem;">×</button>
      </div>
    `).join("");
    bar.querySelectorAll(".btn-rm-staged").forEach(btn => {
      btn.addEventListener("click", () => {
        items.splice(Number(btn.dataset.idx), 1);
        render();
      });
    });
  }

  async function stageFiles(files) {
    for (const file of Array.from(files || [])) {
      if (!file) continue;
      try {
        const staged = await readDroppedFile(file);
        items.push(staged);
        render();
        if (staged.resized) {
          showUploadToast(`🖼️ ${file.name} was downscaled to ${formatByteSize(staged.size_bytes)} to fit the edge upload limit.`);
        }
      } catch (err) {
        showUploadToast(err.message || `Could not attach ${file.name}`, "error");
      }
    }
  }

  async function uploadAll(roomId) {
    const tags = [];
    const errors = [];
    if (!items.length) return { tags, errors };
    const toUpload = items;
    items = [];
    render();
    const failed = [];
    for (const it of toUpload) {
      try {
        const { artifact, tag } = await saveStagedToRoom(client, roomId, it);
        if (it.kind === "image") primeImageUrl(artifact.artifact_id, it.data_url, artifact.updated_at ?? null);
        tags.push(tag);
      } catch (err) {
        failed.push(it);
        errors.push(err.message || `Failed uploading ${it.name}`);
      }
    }
    if (failed.length) {
      items = [...failed, ...items];
      render();
    }
    if (tags.length) {
      bus.emit("artifacts:refresh");
      bus.emit("artifacts:updated");
    }
    return { tags, errors };
  }

  return {
    stageFiles,
    uploadAll,
    render,
    hasItems: () => items.length > 0
  };
}

export function applyCommandStatusToMessages(msgList, ev) {
  if (!Array.isArray(msgList) || !ev) return { matched: false, status: undefined };
  const msgId = ev.message_id || (ev.data && ev.data.message_id);
  const nextStatus = ev.command_status || ev.status || (ev.data && (ev.data.command_status || ev.data.status));
  const nextErr = ev.command_error !== undefined
    ? ev.command_error
    : (ev.error !== undefined ? ev.error : (ev.data && (ev.data.command_error !== undefined ? ev.data.command_error : ev.data.error)));
  if (msgId) {
    const msg = msgList.find(x => x.message_id === msgId);
    if (msg) {
      if (!msg.metadata || typeof msg.metadata !== "object") {
        try { msg.metadata = JSON.parse(msg.metadata || "{}"); } catch (_) { msg.metadata = {}; }
      }
      if (nextStatus) msg.metadata.command_status = nextStatus;
      if (nextStatus === "failed" || nextStatus === "error") {
        msg.metadata.status = nextStatus;
        msg.metadata.command_error = nextErr || msg.metadata.command_error || "Execution failed";
      } else if (nextStatus === "completed" || nextStatus === "executed") {
        msg.metadata.status = nextStatus;
        msg.metadata.command_error = null;
        if (msg.metadata.error) delete msg.metadata.error;
      } else if (nextErr) {
        msg.metadata.command_error = nextErr;
      }
      let res = ev.command_result !== undefined ? ev.command_result : (ev.data && ev.data.command_result);
      if (typeof res === "string") {
        const trimmedRes = res.trim();
        if (trimmedRes.startsWith("{") || trimmedRes.startsWith("[")) {
          try { res = JSON.parse(trimmedRes); } catch (_) {}
        }
      }
      if (res !== undefined && res !== "") msg.metadata.command_result = res;
      msg.metadata.slash_command = true;
      return { matched: true, status: nextStatus };
    }
  }
  return { matched: false, status: nextStatus };
}

function renderStatusBadge(meta) {
  if (!meta || typeof meta !== "object") return "";
  const schedTaskId = String(meta.scheduled_task_id || "").trim();
  const schedTitle = String(meta.scheduled_task_title || meta.scheduled_task_id || "").trim();
  const schedBadge = schedTaskId
    ? `<span class="status-pill sched-status-badge" style="background:var(--bg-subtle);color:var(--text-secondary);border:1px solid var(--border);" title="Scheduled Task (${escapeHtml(schedTaskId)})">🕒 Scheduled: ${escapeHtml(schedTitle)}</span>`
    : "";
  const status = meta.command_status || meta.tool_loop_status || meta.status;
  const errorMsg = meta.command_error || meta.error || meta.error_message;
  let coreBadge = "";
  if (status === "failed" || status === "error" || errorMsg) {
    coreBadge = `<span class="status-pill cmd-status-badge failed" title="${escapeHtml(errorMsg || "Execution failed")}">⚠️ Failed${errorMsg ? ": " + escapeHtml(String(errorMsg).slice(0, 60)) : ""}</span>`;
  } else if (status === "waiting_approval") {
    coreBadge = `<span class="status-pill cmd-status-badge waiting">🛑 Waiting HITL Approval</span>`;
  } else if (status === "pending" || status === "running") {
    coreBadge = `<span class="status-pill cmd-status-badge waiting">⏳ Pending...</span>`;
  } else if ((status === "completed" || status === "executed") && meta.command_status) {
    coreBadge = `<span class="status-pill cmd-status-badge ok">✓ Executed</span>`;
  }
  return [schedBadge, coreBadge].filter(Boolean).join(" ");
}

function upsertApprovalStreamMessage(list, ev, targetRoom) {
  if (!Array.isArray(list) || !ev) return list;
  const evData = (ev.data && typeof ev.data === "object") ? ev.data : ev;
  const evMeta = (evData.metadata && typeof evData.metadata === "object") ? evData.metadata : {};
  const approvalId = evMeta.approval_id || evData.approval_id || ev.approval_id || "";
  const runId = evMeta.run_id || evData.run_id || ev.run_id || "";
  const actionName = evMeta.action || evData.action || ev.action || "Restricted Action";
  const preview = evMeta.preview || evData.preview || "";
  const msgObj = {
    message_id: approvalId ? `hitl_${approvalId}` : `hitl_${Date.now()}`,
    room_id: targetRoom || "",
    role: evData.role || "assistant",
    content: evData.content || `⏸️ Approval Required: ${actionName}`,
    display_name: evData.display_name || evData.author_principal_id || "Assistant",
    author_principal_id: evData.author_principal_id || "",
    approval_id: approvalId,
    run_id: runId,
    metadata: {
      ...evMeta,
      status: evMeta.status || "waiting_approval",
      approval_id: approvalId,
      run_id: runId,
      action: actionName,
      ...(preview ? { preview } : {})
    },
    created_at: evData.created_at || (Date.now() / 1000)
  };
  const next = list.slice();
  const existingIdx = next.findIndex(x => {
    if (!x) return false;
    const xm = (typeof x.metadata === "string") ? (() => { try { return JSON.parse(x.metadata); } catch (_) { return {}; } })() : (x.metadata || {});
    return (approvalId && (xm.approval_id === approvalId || x.approval_id === approvalId)) || x.message_id === msgObj.message_id;
  });
  if (existingIdx >= 0) {
    next[existingIdx] = { ...next[existingIdx], ...msgObj };
  } else {
    next.push(msgObj);
  }
  return next;
}

export function renderApprovalCard(m, meta, client) {
  const approvalId = meta.approval_id || m.approval_id;
  const runId = meta.run_id || m.run_id || "";
  const actionName = meta.action || meta.tool_name || m.action || "Restricted Action";
  const previewText = String(meta.preview || meta.summary || m.preview || "").trim();
  const previewHtml = previewText
    ? `<div class="hitl-preview" style="font-size:0.74rem;color:var(--text-secondary);margin-top:4px;word-break:break-word;">${escapeHtml(previewText)}</div>`
    : "";
  if (!approvalId || meta.approval_resolved) return "";
  if (!client || client.role !== "admin") {
    return `<div class="hitl-card"><div style="font-size:0.78rem;color:var(--status-warn);">🛑 Execution paused awaiting Admin approval for <code>${escapeHtml(actionName)}</code> (Ticket: <code>${escapeHtml(approvalId)}</code>)</div>${previewHtml}</div>`;
  }
  return `
    <div class="hitl-card" data-approval-id="${escapeHtml(approvalId)}" data-run-id="${escapeHtml(runId)}">
      <div style="font-size:0.78rem;font-weight:600;color:var(--status-warn);">🛑 HITL Approval Gate Required: <code>${escapeHtml(actionName)}</code></div>
      ${previewHtml}
      <div style="display:flex;gap:8px;margin-top:6px;">
        <button type="button" class="btn btn-sm hitl-decide-btn" data-decision="approved" style="background:var(--status-success);">✓ Authorize Execution</button>
        <button type="button" class="btn btn-sm btn-ghost hitl-decide-btn" data-decision="rejected" style="border-color:var(--status-danger);color:var(--status-danger);">✕ Reject</button>
      </div>
    </div>
  `;
}

export function resolvePersonaMentionHandle(personaId, identities) {
  if (!personaId || !Array.isArray(identities)) return "";
  const persona = identities.find(i => i && i.type === "persona" && i.principal_id === personaId);
  if (!persona) return "";
  const handleRe = /^[a-zA-Z0-9_.-]+$/;
  const aliases = [
    ...(Array.isArray(persona.aliases) ? persona.aliases : []),
    ...(Array.isArray(persona.metadata?.aliases) ? persona.metadata.aliases : [])
  ];
  const disp = String(persona.display_name || "").trim();
  if (disp && handleRe.test(disp) && disp.toLowerCase() !== "persona") {
    return disp.toLowerCase();
  }
  for (const a of aliases) {
    const cleanA = String(a || "").trim();
    if (cleanA && handleRe.test(cleanA) && cleanA.toLowerCase() !== "persona") {
      return cleanA.toLowerCase();
    }
  }
  const stripped = String(persona.principal_id || "").replace(/^ident_/i, "").trim();
  if (stripped && handleRe.test(stripped) && stripped.toLowerCase() !== "persona") {
    return stripped.toLowerCase();
  }
  const pid = String(persona.principal_id || "").trim();
  return pid && handleRe.test(pid) && pid.toLowerCase() !== "persona" ? pid : "";
}

export function formatHelpQuickOptionContent(rawPrompt, room, identities) {
  const clean = String(rawPrompt || "").replace(/@persona\b/gi, "persona").trim();
  if (!clean) return "";
  if (!room || room.type === "sanctuary" || clean.startsWith("/")) {
    return clean;
  }
  const handle = resolvePersonaMentionHandle(room.default_persona_id, identities);
  if (!handle) return clean;
  if (new RegExp(`(?:^|\\s)@${handle.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\$&")}(?:\\s|$)`, "i").test(clean)) {
    return clean;
  }
  return `@${handle} ${clean}`;
}

export function createChatStreamModule({ client, bus }) {
  if (client) _wsClientRef = client;
  let container = null;
  let pollTimer = null;
  let currentMessages = [];
  let currentPinnedMessages = [];
  let currentCanPin = false;
  let pinDrawerOpen = false;
  const expandedPinIds = new Set();
  let currentLoadedRoomId = null;
  let historyLoadSeq = 0;
  let activeInputEl = null;
  let activeEnhancer = null;
  let detachDropZone = null;
  let rafScrollHandle = null;
  const busUnsubs = [];
  const lastKnownCommands = new Map();
  const staged = createStagedAttachments({
    client,
    bus,
    getBar: () => (container ? container.querySelector(".chat-staged-images") : null)
  });

  function saveChatDraft(roomId, text) {
    setRoomDraft(_chatDraftsByRoom, bus, "chatDraftsByRoom", "flock_chat_drafts_v1", client.principalId, roomId, text);
  }
  function loadChatDraft(roomId) {
    return getRoomDraft(_chatDraftsByRoom, bus, "chatDraftsByRoom", "flock_chat_drafts_v1", client.principalId, roomId);
  }

  function updateNewBelowVisibility(show) {
    const pill = container?.querySelector("#chat-new-below-pill");
    if (pill) pill.style.display = show ? "block" : "none";
  }

  function saveRoomScroll(roomId, explicitLogEl = null) {
    const logEl = explicitLogEl || container?.querySelector(".chat-log-area");
    if (!roomId || !logEl || logEl.clientHeight <= 0) return;
    const atBottom = (logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight) <= 60;
    _chatScrollByRoom.set(roomId, { scrollTop: logEl.scrollTop, atBottom });
  }

  function restoreRoomScroll(roomId, logEl, forceSnapBottom = false) {
    if (!roomId || !logEl) return;
    const saved = _chatScrollByRoom.get(roomId);
    const snapBottom = forceSnapBottom || !saved || saved.atBottom;
    const applyPos = () => {
      if (!container || !logEl.isConnected || bus.getState("activeRoomId") !== roomId) return;
      if (logEl.clientHeight <= 0) return;
      if (snapBottom) {
        logEl.scrollTop = logEl.scrollHeight;
      } else {
        const maxScroll = Math.max(0, logEl.scrollHeight - logEl.clientHeight);
        logEl.scrollTop = Math.min(saved.scrollTop, maxScroll);
      }
      syncBottomAndSeen(logEl, false);
      saveRoomScroll(roomId, logEl);
    };
    applyPos();
    if (typeof requestAnimationFrame === "function") {
      if (rafScrollHandle) {
        try { cancelAnimationFrame(rafScrollHandle); } catch (_) {}
      }
      rafScrollHandle = requestAnimationFrame(() => {
        rafScrollHandle = null;
        applyPos();
      });
    }
  }

  function syncBottomAndSeen(logEl, forceBottom = false) {
    if (!logEl) return;
    if (logEl.clientHeight <= 0) return;
    if (forceBottom) {
      logEl.scrollTop = logEl.scrollHeight;
    }
    const atBottom = (logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight) <= 60;
    bus.setState("chatAtBottom", atBottom);
    const roomId = bus.getState("activeRoomId");
    if (atBottom) {
      updateNewBelowVisibility(false);
      if (roomId && isRoomMessageSeenNow(bus, roomId)) {
        markRoomSeen(bus, roomId);
      }
    }
  }

  async function loadHistory(roomChanged = false) {
    const roomId = bus.getState("activeRoomId");
    if (!container) return;
    if (!roomId) {
      ++historyLoadSeq;
      currentMessages = [];
      currentPinnedMessages = [];
      currentCanPin = false;
      currentLoadedRoomId = null;
      renderPinnedBanner();
      renderMessages();
      return;
    }
    const mySeq = ++historyLoadSeq;
    const prevRoomId = currentLoadedRoomId;
    const isRoomSwitch = Boolean(roomChanged || (prevRoomId && prevRoomId !== roomId));
    if (prevRoomId && prevRoomId !== roomId) {
      saveRoomScroll(prevRoomId);
      if (activeInputEl) saveChatDraft(prevRoomId, activeInputEl.value);
      currentPinnedMessages = [];
      currentCanPin = false;
      pinDrawerOpen = false;
      expandedPinIds.clear();
    }
    currentLoadedRoomId = roomId;

    if (isRoomSwitch && activeEnhancer) {
      activeEnhancer.setDraftValue(loadChatDraft(roomId));
    }

    const cachedMsgs = getCachedRoomMessages(_chatMessagesByRoom, bus, "chatMessagesByRoom", roomId);
    if (isRoomSwitch) {
      renderPinnedBanner();
      if (cachedMsgs) {
        currentMessages = [...cachedMsgs];
        renderMessages(false, { restoreSaved: true });
      } else {
        currentMessages = [];
        renderMessages(false, { restoreSaved: true });
      }
    }

    const resp = await client.call("room/public/history", { room_id: roomId });
    if (!container || mySeq !== historyLoadSeq || bus.getState("activeRoomId") !== roomId) return;
    const data = client.unwrapResult(resp);
    if (!data || !Array.isArray(data.messages)) return;
    if (data.room_id && data.room_id !== roomId) return;
    const prevSnap = JSON.stringify({ msgs: currentMessages, pins: currentPinnedMessages, canPin: currentCanPin });
    currentMessages = data.messages;
    currentPinnedMessages = Array.isArray(data.pinned_messages) ? data.pinned_messages : [];
    currentCanPin = Boolean(data.can_pin);
    setCachedRoomMessages(_chatMessagesByRoom, bus, "chatMessagesByRoom", roomId, [...currentMessages]);

    let hasCommandTransition = false;
    for (const m of currentMessages) {
      const meta = (m.metadata && typeof m.metadata === "object") ? m.metadata : {};
      const status = meta.command_status || meta.tool_loop_status;
      if (m.message_id && status) {
        const prev = lastKnownCommands.get(m.message_id);
        if (prev && prev !== status && (status === "completed" || status === "executed")) {
          hasCommandTransition = true;
        }
        lastKnownCommands.set(m.message_id, status);
      }
    }
    if (hasCommandTransition) {
      bus.emit("rooms:refresh");
      bus.emit("artifacts:updated", { room_id: roomId });
      bus.emit("skills:updated", { room_id: roomId });
      bus.emit("anchors:updated", { room_id: roomId });
      bus.emit("room:moderation_updated", { room_id: roomId });
    }

    const nextSnap = JSON.stringify({ msgs: currentMessages, pins: currentPinnedMessages, canPin: currentCanPin });
    renderPinnedBanner();
    if (!cachedMsgs || prevSnap !== nextSnap) {
      renderMessages(false, { restoreSaved: isRoomSwitch && !cachedMsgs });
    }
  }

  function renderPinnedBanner() {
    if (!container) return;
    const host = container.querySelector(".chat-pin-banner-host");
    if (!host) return;
    if (!currentPinnedMessages.length) {
      host.innerHTML = "";
      return;
    }
    const latest = currentPinnedMessages[0];
    const latestAuthor = latest.display_name || latest.author_principal_id || "User";
    const latestRaw = String(latest.content || "").replace(/\s+/g, " ").trim();
    const latestPreview = latestRaw.length > 72 ? `${latestRaw.slice(0, 72)}...` : latestRaw;
    const drawerHtml = pinDrawerOpen ? `
      <div class="chat-pin-drawer">
        ${currentPinnedMessages.map(p => {
          const mid = String(p.message_id || "");
          const pAuthor = p.display_name || p.author_principal_id || "User";
          const pContent = String(p.content || "");
          const isExp = expandedPinIds.has(mid);
          const snippet = isExp || pContent.length <= 160 ? pContent : `${pContent.slice(0, 160)}...`;
          return `
            <div class="chat-pin-item" data-pin-msg-id="${escapeHtml(mid)}">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                <span style="font-weight:600;color:var(--status-warn);font-size:0.72rem;">📌 ${escapeHtml(pAuthor)} <span style="color:var(--muted);font-weight:400;">${escapeHtml(formatDateTime(p.pinned_at || p.created_at))}</span></span>
                <div class="chat-pin-item-actions">
                  <button type="button" class="btn btn-sm btn-ghost chat-pin-jump-btn" data-msg-id="${escapeHtml(mid)}" style="padding:1px 6px;font-size:0.68rem;">Jump</button>
                  ${currentCanPin ? `<button type="button" class="btn btn-sm btn-ghost chat-pin-unpin-btn" data-msg-id="${escapeHtml(mid)}" style="padding:1px 6px;font-size:0.68rem;color:var(--status-danger);">Unpin</button>` : ""}
                </div>
              </div>
              <div style="color:var(--text);white-space:pre-wrap;word-break:break-word;">${escapeHtml(snippet)}</div>
            </div>
          `;
        }).join("")}
      </div>
    ` : "";

    host.innerHTML = `
      <div class="chat-pin-banner">
        <div style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
          <span style="font-weight:700;color:var(--status-warn);">📌 ${currentPinnedMessages.length} pinned</span>
          <span style="color:var(--muted);margin-left:6px;">${escapeHtml(latestAuthor)}: ${escapeHtml(latestPreview)}</span>
        </div>
        <button type="button" class="btn btn-sm btn-ghost chat-pin-toggle-btn" style="padding:2px 8px;font-size:0.7rem;flex-shrink:0;">
          ${pinDrawerOpen ? "▲ Hide" : "▼ View"}
        </button>
      </div>
      ${drawerHtml}
    `;
  }

  async function handleTogglePin(messageId, shouldPin) {
    const roomId = bus.getState("activeRoomId");
    if (!roomId || !messageId) return;
    try {
      const action = shouldPin ? "room/message/pin" : "room/message/unpin";
      const res = await client.call(action, { room_id: roomId, message_id: messageId });
      unwrapClientOrThrow(client, res);
      await loadHistory();
    } catch (err) {
      showPortalToast(err?.message || "Failed to update pinned message", true);
    }
  }

  function renderMessages(forceSnapBottom = false, opts = {}) {
    if (!container) return;
    const logEl = container.querySelector(".chat-log-area");
    const hdrTitle = container.querySelector(".chat-room-title");
    const hdrHint = container.querySelector(".chat-room-hint");
    const roomId = bus.getState("activeRoomId");
    const rawActive = bus.getState("activeRoom");
    const r = (rawActive && rawActive.room_id === roomId)
      ? rawActive
      : ((bus.getState("rooms", []) || []).find(x => x && x.room_id === roomId) || null);

    if (hdrTitle) {
      if (r) {
        const icon = r.type === "sanctuary" ? "🏛️" : r.type === "private" ? "🔒" : r.type === "whisper" ? "🦉" : "#";
        hdrTitle.textContent = `${icon} ${r.name}`;
        hdrHint.textContent = r.type === "sanctuary"
          ? `Personal AI Sanctuary (${r.default_persona_id || "ident_robin"}) • Type / or @ for autocomplete • Ctrl+V image`
          : `Type @ to tag user/persona (@here to notify room), / for workflow commands, or Ctrl+V image`;
      } else {
        hdrTitle.textContent = "Select or join a room";
        hdrHint.textContent = "Use Browse / Join in the Rooms panel or create a room to start messaging";
      }
    }

    if (!logEl) return;
    const saved = roomId ? _chatScrollByRoom.get(roomId) : null;
    const prevTop = logEl.scrollTop;
    const wasAtBottom = Boolean(
      forceSnapBottom ||
      (opts.restoreSaved
        ? (!saved || saved.atBottom)
        : (logEl.clientHeight > 0
            ? (logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight) <= 60
            : (!saved || saved.atBottom)))
    );

    const canDomMd = typeof document !== "undefined"
      && typeof document.createElement === "function"
      && typeof document.createDocumentFragment === "function";

    const mountHoverToolbarForMsg = (msgEl, { msgId, msgIdx, canPin, isPinned }) => {
      if (!canDomMd || !msgEl) return;
      const toolbar = document.createElement("div");
      toolbar.className = "msg-hover-toolbar";
      if (canPin && msgId) {
        const pinBtn = document.createElement("button");
        pinBtn.type = "button";
        pinBtn.className = `msg-action-btn msg-pin-btn${isPinned ? " pinned" : ""}`;
        pinBtn.dataset.msgId = msgId;
        pinBtn.dataset.pinned = isPinned ? "1" : "0";
        pinBtn.title = isPinned ? "Unpin message" : "Pin message to room banner";
        pinBtn.setAttribute("aria-label", pinBtn.title);
        const pIco = createSvgIcon("pin", { size: 13 });
        if (pIco) pinBtn.replaceChildren(pIco); else pinBtn.textContent = "Pin";
        toolbar.appendChild(pinBtn);
      }
      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "msg-action-btn msg-copy-btn";
      copyBtn.dataset.msgIdx = String(msgIdx);
      copyBtn.title = "Copy message";
      copyBtn.setAttribute("aria-label", "Copy message");
      const cIco = createSvgIcon("copy", { size: 13 });
      if (cIco) copyBtn.replaceChildren(cIco); else copyBtn.textContent = "Copy";
      toolbar.appendChild(copyBtn);
      msgEl.appendChild(toolbar);
    };

    const pinnedIds = new Set(currentPinnedMessages.map(p => String(p.message_id || "")).filter(Boolean));
    renderPinnedBanner();

    const parsedMetas = currentMessages.map(m => (
      typeof m.metadata === "string"
        ? (() => { try { return JSON.parse(m.metadata); } catch (_) { return {}; } })()
        : (m.metadata || {})
    ));

    logEl.innerHTML = currentMessages.map((m, idx) => {
      const meta = parsedMetas[idx];
      const ts = formatDateTime(m.created_at);
      const badgeHtml = renderStatusBadge(meta);
      const hitlHtml = renderApprovalCard(m, meta, client);
      const avatarIcon = unwrapAvatarIcon(m.avatar_icon) || (m.role === "assistant" ? "🤖" : (m.author_principal_id === client.principalId ? (unwrapAvatarIcon(client.avatarIcon) || "👤") : "👤"));
      const rawText = String(m.content || "");
      const hasMentionTag = /(?:^|\s)@[a-zA-Z0-9_.-]+/.test(rawText);
      const roomMentions = Array.isArray(meta.room_mentions) ? meta.room_mentions : null;
      const mentionsMe = isMessageMentioningMe(client, rawText, r?.type || "", roomMentions);
      const highlightStyle = mentionsMe
        ? "border-left:3px solid var(--status-warn);background:var(--status-warn-bg);"
        : (hasMentionTag ? "border-left:3px solid var(--status-info);background:var(--status-info-bg);" : "");

      const msgIdStr = String(m.message_id || "");
      const isPinned = Boolean(m.pinned_at || (msgIdStr && pinnedIds.has(msgIdStr)));
      const pinnedBadgeHtml = isPinned
        ? `<span class="msg-pinned-badge" title="Pinned message">📌</span>`
        : "";
      const outputCardHtml = safeRenderWorkflowOutputCard(meta, m);
      const fallbackBody = canDomMd ? "" : renderMessageContentWithImages(rawText);
      return `
        <div class="msg ${m.role === "assistant" ? "assistant" : ""}" data-msg-id="${escapeHtml(msgIdStr)}" data-msg-idx="${idx}" style="${highlightStyle}">
          <div class="msg-hdr">
            <span class="msg-author" style="display:inline-flex;align-items:center;gap:5px;">
              <span style="font-size:0.92rem;">${escapeHtml(avatarIcon)}</span>
              <span>${escapeHtml(m.display_name || m.author_principal_id || m.role)}</span>
            </span>
            <span class="msg-time">${escapeHtml(ts)}</span>
            ${pinnedBadgeHtml}
            ${badgeHtml}
          </div>
          <div class="msg-body" data-md-idx="${idx}">${fallbackBody}</div>
          ${outputCardHtml}
          ${hitlHtml}
        </div>
      `;
    }).join("");

    if (canDomMd) {
      logEl.querySelectorAll(".msg[data-msg-idx]").forEach((msgEl) => {
        const idx = Number(msgEl.dataset.msgIdx);
        const msg = currentMessages[idx];
        if (!msg) return;
        const msgIdStr = String(msg.message_id || "");
        const isPinned = Boolean(msg.pinned_at || (msgIdStr && pinnedIds.has(msgIdStr)));
        mountHoverToolbarForMsg(msgEl, {
          msgId: msgIdStr,
          msgIdx: idx,
          canPin: Boolean(currentCanPin && msgIdStr),
          isPinned
        });
      });
      logEl.querySelectorAll(".msg-body[data-md-idx]").forEach((bodyEl) => {
        const idx = Number(bodyEl.dataset.mdIdx);
        const msg = currentMessages[idx];
        const meta = parsedMetas[idx] || {};
        if (!msg) return;
        mountChatMessageBody(bodyEl, msg.content, {
          currentPrincipalId: client.principalId || "",
          currentDisplayName: client.displayName || "",
          roomType: r?.type || "",
          roomMentions: Array.isArray(meta.room_mentions) ? meta.room_mentions : null,
          onCopy: (codeText, btn) => {
            copyTextToClipboard(codeText).then(() => {
              if (btn) {
                btn.textContent = "✓ Copied";
                setTimeout(() => { if (btn.isConnected) btn.textContent = "Copy"; }, 1400);
              }
              uiToast("Code copied to clipboard", "success");
            }).catch(() => uiToast("Failed copying code", "error"));
          }
        });
      });
    }

    hydrateInlineImages(logEl, client, {
      onImageLoaded: () => {
        if (!container || !logEl.isConnected || bus.getState("activeRoomId") !== roomId) return;
        const curSaved = _chatScrollByRoom.get(roomId);
        if (wasAtBottom || !curSaved || curSaved.atBottom) {
          logEl.scrollTop = logEl.scrollHeight;
          syncBottomAndSeen(logEl, false);
          saveRoomScroll(roomId, logEl);
        }
      }
    });

    logEl.querySelectorAll(".hitl-decide-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const card = btn.closest(".hitl-card");
        const approval_id = card.dataset.approvalId;
        const run_id = card.dataset.runId;
        const decision = btn.dataset.decision;
        const origBtnText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Submitting...";
        try {
          const res = await client.call("workflow/public/resolve_approval", { approval_id, run_id, decision });
          unwrapClientOrThrow(client, res);
          card.innerHTML = `<div style="font-size:0.76rem;color:var(--status-success);">✓ Ticket ${escapeHtml(approval_id)}: ${escapeHtml(decision.toUpperCase())}</div>`;
          showPortalToast(`Ticket ${approval_id}: ${decision.toUpperCase()}`);
          setTimeout(loadHistory, 1200);
          setTimeout(loadHistory, 3500);
        } catch (err) {
          showPortalToast(err?.message || "Failed to resolve approval gate", true);
          btn.disabled = false;
          btn.textContent = origBtnText;
        }
      });
    });

    if (opts.restoreSaved || !wasAtBottom) {
      if (!opts.restoreSaved && !wasAtBottom && logEl.clientHeight > 0 && roomId) {
        _chatScrollByRoom.set(roomId, { scrollTop: prevTop, atBottom: false });
      }
      restoreRoomScroll(roomId, logEl, wasAtBottom);
    } else {
      restoreRoomScroll(roomId, logEl, true);
    }
  }

  return {
    mount(el) {
      container = el;
      container.innerHTML = `
        <div class="chat-drop-root" style="display:flex;flex-direction:column;height:100%;position:relative;">
          <div class="chat-room-bar">
            <span class="chat-room-title" style="font-weight:700;">Select a room</span>
            <span class="chat-room-hint" style="color:var(--muted);font-size:0.73rem;"></span>
          </div>
          <div class="chat-pin-banner-host"></div>
          <div class="chat-log-area"></div>
          <button id="chat-new-below-pill" class="chat-new-below-pill" type="button">↓ New message below</button>
          <div class="chat-staged-images" style="display:none;flex-wrap:wrap;gap:6px;padding:6px 10px;border-top:1px solid var(--border);background:var(--bg-subtle);"></div>
          <form class="chat-composer-bar">
            <input type="file" class="chat-img-file-input" multiple style="display:none;" />
            <button type="button" class="btn btn-sm btn-ghost chat-attach-img-btn" title="Attach, paste, or drop images/files (saves to Room Artifacts)" style="padding:6px 9px;">📎</button>
            <textarea id="chat-input" class="chat-text-input" rows="1" placeholder="Message room (@tag, /command, Ctrl+V image, or drop files)..." autocomplete="off" style="resize:none;min-height:38px;max-height:150px;line-height:1.4;"></textarea>
            <button class="btn" type="submit">Send</button>
          </form>
        </div>
      `;

      const dropRoot = container.querySelector(".chat-drop-root");
      const form = container.querySelector(".chat-composer-bar");
      const input = container.querySelector(".chat-text-input");
      const logEl = container.querySelector(".chat-log-area");
      const newBelowPill = container.querySelector("#chat-new-below-pill");
      const fileInp = container.querySelector(".chat-img-file-input");
      const attachBtn = container.querySelector(".chat-attach-img-btn");

      attachChatAutocomplete(input, client, bus);
      const enhancer = attachChatInputEnhancements(input, form, () => bus.getState("activeRoomId"), {
        onDraftChange: (rid, val) => saveChatDraft(rid, val),
        onDraftClear: (rid) => saveChatDraft(rid, "")
      });
      activeInputEl = input;
      activeEnhancer = enhancer;
      const mountRoomId = bus.getState("activeRoomId");
      if (mountRoomId) {
        enhancer.setDraftValue(loadChatDraft(mountRoomId));
      }

      if (newBelowPill && logEl) {
        newBelowPill.addEventListener("click", () => {
          try {
            logEl.scrollTo({ top: logEl.scrollHeight, behavior: "smooth" });
          } catch (_) {
            logEl.scrollTop = logEl.scrollHeight;
          }
          updateNewBelowVisibility(false);
          bus.setState("chatAtBottom", true);
          const rId = bus.getState("activeRoomId");
          if (rId && document.hasFocus() && document.visibilityState === "visible") {
            markRoomSeen(bus, rId);
          }
        });
      }

      const pinHost = container.querySelector(".chat-pin-banner-host");
      if (pinHost) {
        pinHost.addEventListener("click", async (e) => {
          const toggleBtn = e.target.closest(".chat-pin-toggle-btn");
          if (toggleBtn) {
            pinDrawerOpen = !pinDrawerOpen;
            renderPinnedBanner();
            return;
          }
          const jumpBtn = e.target.closest(".chat-pin-jump-btn");
          if (jumpBtn) {
            const mid = jumpBtn.dataset.msgId;
            if (!mid) return;
            const targetMsgEl = logEl
              ? Array.from(logEl.querySelectorAll(".msg")).find(node => node.dataset.msgId === mid)
              : null;
            if (targetMsgEl) {
              try {
                targetMsgEl.scrollIntoView({ behavior: "smooth", block: "center" });
              } catch (_) {}
              targetMsgEl.classList.add("msg-pin-flash");
              setTimeout(() => targetMsgEl.classList.remove("msg-pin-flash"), 1800);
            } else {
              if (expandedPinIds.has(mid)) expandedPinIds.delete(mid);
              else expandedPinIds.add(mid);
              renderPinnedBanner();
            }
            return;
          }
          const unpinBtn = e.target.closest(".chat-pin-unpin-btn");
          if (unpinBtn) {
            const mid = unpinBtn.dataset.msgId;
            if (mid) await handleTogglePin(mid, false);
          }
        });
      }

      if (logEl) {
        logEl.addEventListener("scroll", () => {
          saveRoomScroll(bus.getState("activeRoomId"), logEl);
          syncBottomAndSeen(logEl, false);
        }, { passive: true });
        logEl.addEventListener("click", async (e) => {
          const pinBtn = e.target.closest(".msg-pin-btn");
          if (pinBtn) {
            e.preventDefault();
            const mid = pinBtn.dataset.msgId;
            const shouldPin = pinBtn.dataset.pinned !== "1";
            await handleTogglePin(mid, shouldPin);
            return;
          }
          const copyMsgBtn = e.target.closest(".msg-copy-btn");
          if (copyMsgBtn) {
            e.preventDefault();
            const idx = Number(copyMsgBtn.dataset.msgIdx);
            const msgObj = Number.isInteger(idx) ? currentMessages[idx] : null;
            const rawContent = String(msgObj?.content ?? "");
            copyTextToClipboard(rawContent).then(() => {
              const okIco = createSvgIcon("check", { size: 13 });
              if (okIco) copyMsgBtn.replaceChildren(okIco); else copyMsgBtn.textContent = "✓";
              setTimeout(() => {
                if (!copyMsgBtn.isConnected) return;
                const cIco = createSvgIcon("copy", { size: 13 });
                if (cIco) copyMsgBtn.replaceChildren(cIco); else copyMsgBtn.textContent = "Copy";
              }, 1200);
              uiToast("Message copied to clipboard", "success");
            }).catch(() => uiToast("Failed copying message", "error"));
            return;
          }
          const openTicketBtn = e.target.closest(".tracker-open-ticket-btn");
          if (openTicketBtn) {
            e.preventDefault();
            const ticketKey = String(openTicketBtn.dataset.ticketKey || "").trim();
            if (ticketKey && typeof bus.openTrackerTicket === "function") {
              bus.openTrackerTicket(ticketKey);
            }
            return;
          }
          const helpOptBtn = e.target.closest(".wingman-help-opt-btn");
          if (helpOptBtn) {
            e.preventDefault();
            const rid = bus.getState("activeRoomId");
            const promptTxt = helpOptBtn.dataset.helpPrompt || "";
            if (rid && promptTxt) {
              const allRooms = bus.getState("rooms") || [];
              const activeRoom = bus.getState("activeRoom") || (Array.isArray(allRooms) ? allRooms.find(x => x.room_id === rid) : null) || null;
              let identities = bus.getState("roomIdentities");
              if ((!Array.isArray(identities) || !identities.length) && activeRoom && activeRoom.type !== "sanctuary") {
                try {
                  const listResp = await client.call("room/public/list", {});
                  const listData = client.unwrapResult(listResp) || {};
                  if (Array.isArray(listData.identities)) {
                    identities = listData.identities;
                    bus.setState("roomIdentities", identities);
                  }
                } catch (_) {}
              }
              const finalPrompt = formatHelpQuickOptionContent(promptTxt, activeRoom, identities);
              if (finalPrompt) {
                const includeWsCtx = Boolean(activeRoom?.type === "sanctuary" || /^\/(?:help|bug|feature)(?:\s|$)/i.test(finalPrompt));
                const baseWsCtx = includeWsCtx && typeof bus.getWorkspaceContext === "function" ? bus.getWorkspaceContext() : null;
                const wsCtx = baseWsCtx ? { ...baseWsCtx, source_panel: "chat" } : {};
                try {
                  const resp = await client.call("room/public/post", { room_id: rid, content: finalPrompt, workspace_context: wsCtx });
                  unwrapClientOrThrow(client, resp);
                  await loadHistory();
                } catch (err) {
                  showPortalToast(err?.message || "Failed to send prompt", true);
                }
              }
            }
            return;
          }
          const copyBtn = e.target.closest(".chat-code-copy-btn");
          if (copyBtn) {
            e.preventDefault();
            const code = decodeURIComponent(copyBtn.dataset.code || "");
            copyTextToClipboard(code).then(() => {
              const prev = copyBtn.textContent;
              copyBtn.textContent = "✓ Copied!";
              setTimeout(() => { copyBtn.textContent = prev; }, 1600);
            }).catch(() => {
              const prev = copyBtn.textContent;
              copyBtn.textContent = "Copy failed";
              setTimeout(() => { copyBtn.textContent = prev; }, 1600);
            });
            return;
          }
          const imgTile = e.target.closest(".chat-img-tile");
          if (imgTile) {
            e.preventDefault();
            e.stopPropagation();
            const artId = imgTile.dataset.artId;
            const artName = imgTile.dataset.artName || "Image";
            const url = getCachedImageUrl(artId) || await fetchImageUrl(client, artId).catch(() => null);
            if (url && url !== "DELETED") openImageLightbox(url, artName);
          }
        });
      }

      attachBtn.addEventListener("click", () => fileInp.click());
      fileInp.addEventListener("change", () => {
        if (fileInp.files && fileInp.files.length) {
          staged.stageFiles(Array.from(fileInp.files));
          fileInp.value = "";
        }
      });

      input.addEventListener("paste", (e) => {
        const items = e.clipboardData && e.clipboardData.items;
        if (!items) return;
        const files = [];
        for (const item of items) {
          if (item.kind === "file") {
            const f = item.getAsFile();
            if (f) files.push(f);
          }
        }
        if (files.length) {
          e.preventDefault();
          staged.stageFiles(files);
        }
      });

      // OS file / image drag-and-drop onto the panel AND the text input (text inputs otherwise swallow/reject file drops)
      detachDropZone = attachFileDropZone({
        host: dropRoot,
        targets: [input],
        label: "📥 Drop files to attach to your message",
        onFiles: (files) => staged.stageFiles(files)
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const roomId = bus.getState("activeRoomId");
        const text = input.value.trim();
        if ((!text && !staged.hasItems()) || !roomId) return;
        recordMessageHistory(roomId, text);
        enhancer.resetDraft();

        const { tags: uploadedTags, errors } = await staged.uploadAll(roomId);
        if (errors.length) {
          showUploadToast(`⚠️ ${errors.join(" • ")}`, "error");
        }

        const finalContent = [text, ...uploadedTags].filter(Boolean).join(" ");
        if (!finalContent) return;

        const activeRoom = bus.getState("activeRoom") || (bus.getState("rooms") || []).find(x => x.room_id === roomId) || null;
        const includeWsCtx = Boolean(activeRoom?.type === "sanctuary" || /^\/(?:help|bug|feature)(?:\s|$)/i.test(finalContent));
        const baseWsCtx = includeWsCtx && typeof bus.getWorkspaceContext === "function" ? bus.getWorkspaceContext() : null;
        const workspace_context = baseWsCtx ? { ...baseWsCtx, source_panel: "chat" } : {};
        try {
          const resp = await client.call("room/public/post", {
            room_id: roomId,
            content: finalContent,
            workspace_context
          });
          unwrapClientOrThrow(client, resp);
        } catch (err) {
          if (!input.value) {
            input.value = text;
            autoResizeTextarea(input);
          }
          showPortalToast(err?.message || "Message rejected by CBAC policy", true);
          return;
        }
        await loadHistory();
      });

      const handleCommandStatus = (ev) => {
        if (!ev) return;
        const targetRoom = ev.room_id || (ev.data && ev.data.room_id) || (ev.message && ev.message.room_id) || "";
        const curRoomId = bus.getState("activeRoomId");
        const evStatusRaw = ev.command_status || ev.status || (ev.data && (ev.data.command_status || ev.data.status));
        const isCurrentRoom = !targetRoom || !curRoomId || targetRoom === curRoomId;
        let effectiveStatus = evStatusRaw;
        if (isCurrentRoom) {
          const applied = applyCommandStatusToMessages(currentMessages, ev);
          if (applied && applied.status) effectiveStatus = applied.status;
          if (applied && applied.matched) {
            if (curRoomId) setCachedRoomMessages(_chatMessagesByRoom, bus, "chatMessagesByRoom", curRoomId, [...currentMessages]);
            renderMessages();
          }
        }
        if (effectiveStatus === "completed" || effectiveStatus === "executed" || !effectiveStatus) {
          const emitRoomId = targetRoom || curRoomId;
          bus.emit("artifacts:updated", { room_id: emitRoomId });
          bus.emit("skills:updated", { room_id: emitRoomId });
          bus.emit("anchors:updated", { room_id: emitRoomId });
          bus.emit("room:moderation_updated", { room_id: emitRoomId });
          bus.emit("tracker:updated", { room_id: emitRoomId });
        }
        if (isCurrentRoom) {
          loadHistory();
        }
      };
      const handleRoomStreamEvent = (ev) => {
        if (!ev) return;
        const type = ev.type || ev.event_type || ev.event;
        const activeRoomId = bus.getState("activeRoomId");
        const targetRoom = ev.room_id || (ev.data && ev.data.room_id) || (ev.message && ev.message.room_id) || activeRoomId;
        if (type === "ROOM_MANIFEST_UPDATED") {
          bus.emit("artifacts:updated", { room_id: targetRoom });
        } else if (type === "ROOM_SKILLS_UPDATED") {
          bus.emit("skills:updated", { room_id: targetRoom });
        } else if (type === "ROOM_MODERATION_UPDATED") {
          bus.emit("room:moderation_updated", { room_id: targetRoom });
        } else if (type === "ROOM_PINS_UPDATED") {
          if (!targetRoom || !activeRoomId || targetRoom === activeRoomId) {
            loadHistory();
          }
        } else if (type === "WORKFLOW_APPROVAL_REQUIRED") {
          if (!targetRoom || !activeRoomId || targetRoom === activeRoomId) {
            currentMessages = upsertApprovalStreamMessage(currentMessages, ev, targetRoom || activeRoomId || "");
            renderMessages();
            return;
          }
        } else if (type === "ROOM_TURN_ERROR") {
          if (!targetRoom || !activeRoomId || targetRoom === activeRoomId) {
            const errMsg = String(ev.error || ev.data?.error || "[1002] Inference failed or returned an empty response.");
            showPortalToast(errMsg, true);
            loadHistory();
          }
        } else if (type === "ROOM_MESSAGE" || type === "MESSAGE_MUTATED" || type === "TURN_COMPLETE") {
          if (type === "ROOM_TURN_ERROR") {
          if (activeSanctuaryId && (!targetRoom || targetRoom === activeSanctuaryId)) {
            const errMsg = String(ev.error || ev.data?.error || "[1002] Inference failed or returned an empty response.");
            showPortalToast(errMsg, true);
            loadWingmanHistory();
          }
          return;
        }
        if (type === "MESSAGE_MUTATED") {
            const applied = applyCommandStatusToMessages(currentMessages, ev);
            if (applied && applied.matched) renderMessages();
          }
          if (!targetRoom || !activeRoomId || targetRoom === activeRoomId) {
            loadHistory();
          }
        }
      };
      initRoomStreamWebSocket(bus, client);
      busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED", handleRoomStreamEvent));
      busUnsubs.push(bus.on("ROOM_SKILLS_UPDATED", handleRoomStreamEvent));
      busUnsubs.push(bus.on("ROOM_MODERATION_UPDATED", handleRoomStreamEvent));
      busUnsubs.push(bus.on("ROOM_PINS_UPDATED", handleRoomStreamEvent));
      busUnsubs.push(bus.on("WORKFLOW_APPROVAL_REQUIRED", handleRoomStreamEvent));
      busUnsubs.push(bus.on("room:pins_updated", (ev) => {
        const activeRoomId = bus.getState("activeRoomId");
        const targetRoom = ev?.room_id || (ev?.payload && ev.payload.room_id) || "";
        if (!targetRoom || !activeRoomId || targetRoom === activeRoomId) {
          loadHistory();
        }
      }));
      busUnsubs.push(bus.on("ROOM_MESSAGE", handleRoomStreamEvent));
      busUnsubs.push(bus.on("ROOM_TURN_ERROR", handleRoomStreamEvent));
      busUnsubs.push(bus.on("MESSAGE_MUTATED", handleRoomStreamEvent));
      busUnsubs.push(bus.on("TURN_COMPLETE", handleRoomStreamEvent));
      busUnsubs.push(bus.on("room:command_status", handleCommandStatus));
      busUnsubs.push(bus.on("COMMAND_STATUS", handleCommandStatus));
      busUnsubs.push(bus.on("chat:unread_in_active_room", (ev) => {
        const activeRoomId = bus.getState("activeRoomId");
        if ((!ev?.room_id || ev.room_id === activeRoomId) && bus.getState("chatAtBottom") !== true) {
          updateNewBelowVisibility(true);
        }
      }));
      busUnsubs.push(bus.on("state:activeRoomId", () => loadHistory(true)));
      busUnsubs.push(bus.on("room:deleted", (ev) => {
        if (ev?.room_id && ev.room_id === currentLoadedRoomId) {
          loadHistory(true);
        }
      }));
      busUnsubs.push(bus.on("state:activeRoom", () => renderMessages()));
      busUnsubs.push(bus.on("identity:self:updated", () => renderMessages()));
      busUnsubs.push(bus.on("artifacts:deleted", (evt) => {
        if (evt && evt.artifact_id) markArtifactDeleted(evt.artifact_id);
        renderMessages();
      }));
      loadHistory(true);
    },
    unmount() {
      const rid = currentLoadedRoomId || bus.getState("activeRoomId");
      const logEl = container?.querySelector(".chat-log-area");
      if (rid) {
        saveRoomScroll(rid, logEl);
        if (activeInputEl) saveChatDraft(rid, activeInputEl.value);
      }
      if (logEl && logEl._imgObserver) {
        try { logEl._imgObserver.disconnect(); } catch (_) {}
        logEl._imgObserver = null;
      }
      if (rafScrollHandle) {
        try { cancelAnimationFrame(rafScrollHandle); } catch (_) {}
        rafScrollHandle = null;
      }
      activeInputEl = null;
      activeEnhancer = null;
      bus.setState("chatAtBottom", false);
      if (pollTimer) clearInterval(pollTimer);
      if (detachDropZone) detachDropZone();
      detachDropZone = null;
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      ++historyLoadSeq;
      container = null;
    }
  };
}

// ─── 5. SANCTUARY WINGMAN OVERLAY / MODULE (ui.room.wingman) ─────────────────
// Persona routing: Sanctuary rooms route every turn to rooms.default_persona_id (room.orchestration.turn),
// so the Wingman never prepends @mention tags. The dropdown selection is persisted per Sanctuary room in
// bus state "wingmanPersonaByRoom" (instant across tab switches / re-mounts) AND in rooms.default_persona_id
// via room.moderation.save_state (owner/admin guarded; sanctuary-only persona column).
// In-flight persona saves are shared across module instances so a re-mounted Wingman waits for them.
const _wingmanPendingPersonaSaves = new Map();

function identityAvatarIcon(ident) {
  if (!ident) return "";
  let meta = ident.metadata;
  if (typeof meta === "string") {
    try { meta = JSON.parse(meta); } catch (_) { meta = {}; }
  }
  meta = meta && typeof meta === "object" ? meta : {};
  return unwrapAvatarIcon(meta.avatar) || unwrapAvatarIcon(meta.avatar_icon) || unwrapAvatarIcon(ident.avatar_icon);
}

export function createSanctuaryWingmanModule({ client, bus }) {
  let container = null;
  let pollTimer = null;
  let sanctuaryRooms = [];
  let personas = [];
  let activeSanctuaryId = bus.getState("wingmanActiveSanctuaryId") || null;
  let historyLoadedRoomId = null;
  let targetPersona = "";
  let messages = [];
  let wmInputEl = null;
  let wmEnhancer = null;
  let detachDropZone = null;
  const busUnsubs = [];
  const staged = createStagedAttachments({
    client,
    bus,
    getBar: () => (container ? container.querySelector(".chat-staged-images") : null)
  });

  function saveWingmanDraft(roomId, text) {
    setRoomDraft(_wingmanDraftsByRoom, bus, "wingmanDraftsByRoom", "flock_wingman_drafts_v1", client.principalId, roomId, text);
  }
  function loadWingmanDraft(roomId) {
    return getRoomDraft(_wingmanDraftsByRoom, bus, "wingmanDraftsByRoom", "flock_wingman_drafts_v1", client.principalId, roomId);
  }

  function getPersonaMap() {
    const m = bus.getState("wingmanPersonaByRoom");
    return m && typeof m === "object" ? { ...m } : {};
  }

  function rememberPersona(roomId, personaId) {
    if (!roomId || !personaId) return;
    const m = getPersonaMap();
    if (m[roomId] === personaId) return;
    m[roomId] = personaId;
    bus.setState("wingmanPersonaByRoom", m);
  }

  function findRoom(roomId) {
    return sanctuaryRooms.find(r => r.room_id === roomId) || null;
  }

  function applySavedRoom(savedRoom) {
    if (!savedRoom || !savedRoom.room_id) return;
    const local = findRoom(savedRoom.room_id);
    if (local) local.default_persona_id = savedRoom.default_persona_id;
    const shared = bus.getState("rooms");
    if (Array.isArray(shared)) {
      const sr = shared.find(r => r.room_id === savedRoom.room_id);
      if (sr) sr.default_persona_id = savedRoom.default_persona_id;
    }
    const activeRoom = bus.getState("activeRoom");
    if (activeRoom && activeRoom.room_id === savedRoom.room_id && activeRoom.default_persona_id !== savedRoom.default_persona_id) {
      bus.setState("activeRoom", { ...activeRoom, default_persona_id: savedRoom.default_persona_id });
    }
  }

  // Persists rooms.default_persona_id for a Sanctuary room. room.moderation.save_state only overwrites
  // name / invited / metadata when provided: name is omitted (kept), invited is always [] for sanctuary rooms,
  // and an empty metadata patch is a no-op merge.
  function persistPersona(roomId, personaId) {
    const prev = _wingmanPendingPersonaSaves.get(roomId);
    const savePromise = (async () => {
      if (prev) {
        try { await prev; } catch (_) {}
      }
      const resp = await client.call("room/moderation/save_state", {
        room_id: roomId,
        default_persona_id: personaId,
        invited_json: "[]",
        metadata_patch_json: "{}"
      });
      const out = unwrapClientOrThrow(client, resp);
      if (!out || !out.room) {
        throw new Error("Failed saving the Wingman persona for this Sanctuary");
      }
      if (out.room.default_persona_id !== personaId) {
        throw new Error(`Sanctuary persona could not be changed (still ${out.room.default_persona_id || "unset"}).`);
      }
      return out.room;
    })();
    _wingmanPendingPersonaSaves.set(roomId, savePromise);
    savePromise
      .then((savedRoom) => {
        applySavedRoom(savedRoom);
        rememberPersona(roomId, savedRoom.default_persona_id);
        bus.emit("rooms:refresh");
      })
      .catch(() => {})
      .finally(() => {
        if (_wingmanPendingPersonaSaves.get(roomId) === savePromise) _wingmanPendingPersonaSaves.delete(roomId);
      });
    return savePromise;
  }

  // Session choice wins while a save for this room is in flight; otherwise the DB value is the source of truth.
  function resolvePersonaForRoom(roomId) {
    if (!roomId) return "";
    const remembered = getPersonaMap()[roomId] || "";
    const room = findRoom(roomId);
    const dbValue = room && room.default_persona_id ? room.default_persona_id : "";
    if (_wingmanPendingPersonaSaves.has(roomId) && remembered) return remembered;
    if (dbValue) return dbValue;
    if (remembered) return remembered;
    return personas.length ? personas[0].principal_id : "";
  }

  function personaDisplay(personaId) {
    const p = personas.find(x => x.principal_id === personaId);
    if (!p) return personaId || "Wingman";
    const icon = identityAvatarIcon(p);
    return `${icon ? icon + " " : ""}${p.display_name || p.principal_id}`;
  }

  function renderPersonaSelect() {
    if (!container) return;
    const sel = container.querySelector("#cp-persona-select");
    const input = container.querySelector("#cp-input");
    if (!sel) return;
    const options = personas.map(p => `
      <option value="${escapeHtml(p.principal_id)}" ${p.principal_id === targetPersona ? "selected" : ""}>${escapeHtml(personaDisplay(p.principal_id))}</option>
    `);
    if (targetPersona && !personas.some(p => p.principal_id === targetPersona)) {
      options.unshift(`<option value="${escapeHtml(targetPersona)}" selected>${escapeHtml(targetPersona)}</option>`);
    }
    sel.innerHTML = options.join("") || `<option value="">No personas available</option>`;
    if (targetPersona) sel.value = targetPersona;
    sel.disabled = !activeSanctuaryId || !personas.length;
    if (input) {
      const p = personas.find(x => x.principal_id === targetPersona);
      input.placeholder = p
        ? `Ask ${p.display_name || p.principal_id} (/command, Ctrl+V or drop files)...`
        : "Ask your Wingman (/command, Ctrl+V or drop files)...";
    }
  }

  function selectSanctuary(roomId) {
    if (activeSanctuaryId && activeSanctuaryId !== roomId && wmInputEl) {
      saveWingmanDraft(activeSanctuaryId, wmInputEl.value);
    }
    if (activeSanctuaryId !== (roomId || null)) {
      historyLoadedRoomId = null;
    }
    activeSanctuaryId = roomId || null;
    bus.setState("wingmanActiveSanctuaryId", activeSanctuaryId);
    targetPersona = resolvePersonaForRoom(activeSanctuaryId);
    if (activeSanctuaryId && targetPersona) rememberPersona(activeSanctuaryId, targetPersona);
    if (wmEnhancer && activeSanctuaryId) {
      wmEnhancer.setDraftValue(loadWingmanDraft(activeSanctuaryId));
    }
    const cached = getCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", activeSanctuaryId);
    if (cached) {
      messages = cached;
      renderMessagesList();
    }
    renderHeaderAndContextBadge();
    renderPersonaSelect();
  }

  function syncRoomsAndIdentities(roomsList, identitiesList) {
    if (Array.isArray(roomsList)) {
      sanctuaryRooms = roomsList.filter(r => r && r.type === "sanctuary");
    }
    if (Array.isArray(identitiesList)) {
      personas = identitiesList.filter(i => i && i.type === "persona");
    }
    const nextRoomId = (activeSanctuaryId && findRoom(activeSanctuaryId))
      ? activeSanctuaryId
      : (sanctuaryRooms.length ? sanctuaryRooms[0].room_id : null);
    if (nextRoomId !== activeSanctuaryId) {
      selectSanctuary(nextRoomId);
    } else {
      targetPersona = resolvePersonaForRoom(activeSanctuaryId);
      if (activeSanctuaryId && targetPersona) rememberPersona(activeSanctuaryId, targetPersona);
      renderHeaderAndContextBadge();
      renderPersonaSelect();
    }
    return Boolean(activeSanctuaryId && activeSanctuaryId !== historyLoadedRoomId);
  }

  async function initSanctuary() {
    if (!container) return;
    // Fast path: seed from bus state immediately (rooms & identities if already fetched by ui.room.list)
    const cachedRooms = bus.getState("rooms");
    const cachedIdents = bus.getState("roomIdentities");
    if (Array.isArray(cachedRooms) || Array.isArray(cachedIdents)) {
      const needsHist = syncRoomsAndIdentities(cachedRooms, cachedIdents);
      if (needsHist) loadWingmanHistory();
    } else {
      targetPersona = resolvePersonaForRoom(activeSanctuaryId);
      renderHeaderAndContextBadge();
      renderPersonaSelect();
    }
    if (activeSanctuaryId) {
      if (wmEnhancer) wmEnhancer.setDraftValue(loadWingmanDraft(activeSanctuaryId));
      const fastCached = getCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", activeSanctuaryId);
      if (fastCached) {
        messages = fastCached;
        renderMessagesList();
      }
    }

    // Let any in-flight persona save (possibly started by a previous Wingman instance) land before reading the DB
    const pending = Array.from(_wingmanPendingPersonaSaves.values());
    if (pending.length) await Promise.allSettled(pending);
    if (!container) return;

    try {
      const resp = await client.call("room/public/list", {});
      if (!container) return;
      const data = client.unwrapResult(resp) || {};
      const busRoomsNow = bus.getState("rooms");
      const effectiveRooms = (Array.isArray(data.rooms) && (data.rooms.length > 0 || !Array.isArray(busRoomsNow) || !busRoomsNow.length))
        ? data.rooms
        : (Array.isArray(busRoomsNow) ? busRoomsNow : []);
      if (Array.isArray(data.rooms) && data.rooms.length > 0 && (!Array.isArray(busRoomsNow) || !busRoomsNow.length)) {
        bus.setState("rooms", data.rooms);
      }
      const busIdentsNow = bus.getState("roomIdentities");
      const effectiveIdents = (Array.isArray(data.identities) && data.identities.length > 0)
        ? data.identities
        : (Array.isArray(busIdentsNow) ? busIdentsNow : []);
      if (Array.isArray(data.identities) && data.identities.length > 0) {
        bus.setState("roomIdentities", data.identities);
      }
      syncRoomsAndIdentities(effectiveRooms, effectiveIdents);
    } catch (_) {
      const fallbackRooms = bus.getState("rooms");
      const fallbackIdents = bus.getState("roomIdentities");
      if (Array.isArray(fallbackRooms) || Array.isArray(fallbackIdents)) {
        syncRoomsAndIdentities(fallbackRooms, fallbackIdents);
      }
    }
    if (container && activeSanctuaryId) {
      await loadWingmanHistory();
    }
  }

  async function loadWingmanHistory() {
    if (!container || !activeSanctuaryId) return;
    const roomId = activeSanctuaryId;
    const resp = await client.call("room/public/history", { room_id: roomId });
    if (!container || roomId !== activeSanctuaryId) return;
    const data = client.unwrapResult(resp) || {};
    if (Array.isArray(data.messages)) {
      historyLoadedRoomId = roomId;
      const nextMsgs = data.messages.slice(-25);
      const changed = JSON.stringify(messages) !== JSON.stringify(nextMsgs);
      messages = nextMsgs;
      setCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", roomId, nextMsgs);
      const logEl = container.querySelector("#cp-msg-log");
      const isLogEmpty = !logEl || (logEl.children && typeof logEl.children.length === "number"
        ? logEl.children.length === 0
        : !String(logEl.innerHTML || "").trim());
      if (changed || isLogEmpty) {
        renderMessagesList();
      }
    }
  }

  function renderHeaderAndContextBadge() {
    if (!container) return;
    const ctxPill = container.querySelector("#cp-env-badge");
    const roomSel = container.querySelector("#cp-room-select");
    if (roomSel) {
      roomSel.innerHTML = sanctuaryRooms.length
        ? sanctuaryRooms.map(r => `
            <option value="${escapeHtml(r.room_id)}" ${r.room_id === activeSanctuaryId ? "selected" : ""}>🏛️ ${escapeHtml(r.name)}</option>
          `).join("")
        : `<option value="">No Sanctuary rooms (create one via + New Room)</option>`;
      roomSel.disabled = !sanctuaryRooms.length;
    }
    if (ctxPill && typeof bus.getWorkspaceContext === "function") {
      const ctx = bus.getWorkspaceContext();
      const focusParts = [];
      if (ctx.active_room) focusParts.push(`room: ${ctx.active_room.name}`);
      if (ctx.active_workflow) focusParts.push(`wf: ${ctx.active_workflow.class_path}${ctx.active_workflow.selected_step_id ? "#" + ctx.active_workflow.selected_step_id : ""}`);
      if (ctx.active_class_path) focusParts.push(`node: ${ctx.active_class_path}`);
      if (ctx.active_identity) focusParts.push(`id: ${ctx.active_identity.principal_id}`);
      if (ctx.active_role) focusParts.push(`role: ${ctx.active_role.role_id}`);
      if (ctx.shell === "enterprise") {
        const pageName = String(ctx.page_label || ctx.workspace_tab || "Enterprise Portal");
        ctxPill.textContent = focusParts.length
          ? `👁️ Env Context: ${pageName} • ${focusParts.join(" • ")}`
          : `👁️ Env Context: ${pageName}`;
      } else {
        ctxPill.textContent = focusParts.length
          ? `👁️ Env Context: ${focusParts.join(" • ")}`
          : `👁️ Env Context: ${ctx.workspace_tab || "Workspace"} (${(ctx.open_modules || []).length} panels)`;
      }
    }
  }

  async function postToSanctuary(rawText) {
    const roomId = activeSanctuaryId;
    if (!roomId || !rawText) return false;
    const room = findRoom(roomId);
    const cleanText = formatHelpQuickOptionContent(rawText, room || { room_id: roomId, type: "sanctuary" }, personas);
    if (!cleanText) return false;
    const pending = _wingmanPendingPersonaSaves.get(roomId);
    if (pending) applySavedRoom(await pending);
    const updatedRoom = findRoom(roomId);
    if (targetPersona && updatedRoom && updatedRoom.default_persona_id !== targetPersona) {
      applySavedRoom(await persistPersona(roomId, targetPersona));
    }
    const baseWsCtx = typeof bus.getWorkspaceContext === "function" ? bus.getWorkspaceContext() : null;
    const workspace_context = baseWsCtx ? { ...baseWsCtx, source_panel: "wingman" } : { source_panel: "wingman" };
    const resp = await client.call("room/public/post", {
      room_id: roomId,
      content: cleanText,
      workspace_context
    });
    unwrapClientOrThrow(client, resp);
    await loadWingmanHistory();
    return true;
  }

  async function invokeScreenHelp(queryOrCommand = "/help") {
    const rawStr = String(queryOrCommand || "").trim();
    const cleanQuery = rawStr.replace(/^\/help\s*/i, "").trim();
    const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
    const baseHelpCtx = typeof bus.getWorkspaceContext === "function" ? bus.getWorkspaceContext() : null;
    const workspace_context = baseHelpCtx ? { ...baseHelpCtx, source_panel: "wingman" } : { source_panel: "wingman" };
    if (activeSanctuaryId && !isGuest) {
      const cmdText = rawStr.startsWith("/") ? rawStr : (cleanQuery || "/help");
      try {
        await postToSanctuary(cmdText);
      } catch (err) {
        showPortalToast(err?.message || "Failed to send help request", true);
      }
      return;
    }
    try {
      const resp = await client.call("docs/help/guide", {
        query: cleanQuery,
        workspace_context
      });
      const card = unwrapClientOrThrow(client, resp);
      if (card && typeof card === "object") {
        messages = [
          ...messages.slice(-24),
          {
            message_id: `help_${Date.now()}_${Math.random().toString(16).slice(2, 8)}`,
            role: "assistant",
            display_name: "FlockV Help",
            author_principal_id: "ident_system",
            avatar_icon: "💡",
            content: cleanQuery ? `Guided help for: ${cleanQuery}` : "Screen-aware guided help",
            metadata: {
              slash_command: true,
              command_status: "completed",
              command_result: card
            },
            created_at: Date.now() / 1000
          }
        ];
        renderMessagesList();
      }
    } catch (err) {
      showPortalToast(err?.message || "Failed to load guided help", true);
    }
  }

  function renderMessagesList() {
    if (!container) return;
    const logEl = container.querySelector("#cp-msg-log");
    if (!logEl) return;
    const wasBottom = (logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight) < 60;
    const canDomMd = typeof document !== "undefined"
      && typeof document.createElement === "function"
      && typeof document.createDocumentFragment === "function";
    const parsedMetas = messages.map(m => (
      typeof m.metadata === "string"
        ? (() => { try { return JSON.parse(m.metadata); } catch (_) { return {}; } })()
        : (m.metadata || {})
    ));
    logEl.innerHTML = messages.map((m, idx) => {
      const meta = parsedMetas[idx];
      const badgeHtml = renderStatusBadge(meta);
      const hitlHtml = renderApprovalCard(m, meta, client);
      const outputCardHtml = safeRenderWorkflowOutputCard(meta, m);
      const icon = unwrapAvatarIcon(m.avatar_icon) || (m.role === "assistant" ? "🤖" : (unwrapAvatarIcon(client.avatarIcon) || "👤"));
      const fallbackBody = canDomMd ? "" : renderMessageContentWithImages(m.content);
      return `
        <div class="msg ${m.role === "assistant" ? "assistant" : ""}" data-msg-id="${escapeHtml(m.message_id || "")}" data-msg-idx="${idx}" style="padding:7px 9px;font-size:0.76rem;">
          <div class="msg-hdr" style="margin-bottom:2px;">
            <span class="msg-author">${escapeHtml(icon)} ${escapeHtml(m.display_name || m.author_principal_id)}</span>
            <span class="msg-time">${escapeHtml(formatDateTime(m.created_at))}</span>
            ${badgeHtml}
          </div>
          <div class="msg-body" data-md-idx="${idx}">${fallbackBody}</div>
          ${outputCardHtml}
          ${hitlHtml}
        </div>
      `;
    }).join("") || `<div style="color:var(--muted);font-size:0.75rem;padding:10px;">Ask your Sanctuary Wingman to inspect or collaborate on what you have open in this workspace.</div>`;
    if (canDomMd) {
      logEl.querySelectorAll(".msg[data-msg-idx]").forEach((msgEl) => {
        const idx = Number(msgEl.dataset.msgIdx);
        const m = messages[idx];
        if (!m) return;
        const toolbar = document.createElement("div");
        toolbar.className = "msg-hover-toolbar";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "msg-action-btn msg-copy-btn";
        copyBtn.dataset.msgIdx = String(idx);
        copyBtn.title = "Copy message";
        copyBtn.setAttribute("aria-label", "Copy message");
        const cIco = createSvgIcon("copy", { size: 13 });
      if (cIco) copyBtn.replaceChildren(cIco); else copyBtn.textContent = "Copy";
        toolbar.appendChild(copyBtn);
        msgEl.appendChild(toolbar);
      });
      logEl.querySelectorAll(".msg-body[data-md-idx]").forEach((bodyEl) => {
        const idx = Number(bodyEl.dataset.mdIdx);
        const m = messages[idx];
        if (!m) return;
        mountChatMessageBody(bodyEl, m.content, {
          currentPrincipalId: client.principalId || "",
          currentDisplayName: client.displayName || "",
          roomType: "sanctuary",
          roomMentions: null,
          onCopy: (codeText, btn) => {
            copyTextToClipboard(codeText).then(() => {
              if (btn) {
                btn.textContent = "✓ Copied";
                setTimeout(() => { if (btn.isConnected) btn.textContent = "Copy"; }, 1400);
              }
              uiToast("Code copied to clipboard", "success");
            }).catch(() => uiToast("Failed copying code", "error"));
          }
        });
      });
    }
    hydrateInlineImages(logEl, client);

    logEl.querySelectorAll(".hitl-decide-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const card = btn.closest(".hitl-card");
        const approval_id = card.dataset.approvalId;
        const run_id = card.dataset.runId;
        const decision = btn.dataset.decision;
        const origBtnText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Submitting...";
        try {
          const res = await client.call("workflow/public/resolve_approval", { approval_id, run_id, decision });
          unwrapClientOrThrow(client, res);
          card.innerHTML = `<div style="font-size:0.76rem;color:var(--status-success);">✓ Ticket ${escapeHtml(approval_id)}: ${escapeHtml(decision.toUpperCase())}</div>`;
          showPortalToast(`Ticket ${approval_id}: ${decision.toUpperCase()}`);
          setTimeout(loadWingmanHistory, 1200);
          setTimeout(loadWingmanHistory, 3500);
        } catch (err) {
          showPortalToast(err?.message || "Failed to resolve approval gate", true);
          btn.disabled = false;
          btn.textContent = origBtnText;
        }
      });
    });

    if (wasBottom) logEl.scrollTop = logEl.scrollHeight;
  }

  return {
    mount(el) {
      container = el;
      container.innerHTML = `
        <div class="wingman-drop-root" style="display:flex;flex-direction:column;height:100%;overflow:hidden;position:relative;">
          <div style="display:flex;flex-direction:column;gap:5px;padding:8px 10px;background:linear-gradient(135deg, var(--status-info-bg), var(--status-warn-bg));border-bottom:1px solid var(--status-info-border);">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <select id="cp-room-select" style="flex:1;min-width:0;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:4px 7px;border-radius:6px;font-size:0.75rem;font-weight:700;"></select>
              <select id="cp-persona-select" title="Sanctuary Wingman persona (saved as this Sanctuary's default persona)" style="max-width:42%;background:var(--bg-panel);border:1px solid var(--status-info-border);color:var(--status-info);padding:4px 7px;border-radius:6px;font-size:0.73rem;">
                <option value="">Loading personas...</option>
              </select>
              <button id="cp-help-btn" class="btn btn-sm btn-ghost" type="button" title="Screen-aware guided help (/help)" style="padding:3px 8px;flex-shrink:0;">?</button>
            </div>
            <div id="cp-env-badge" style="font-size:0.68rem;font-family:monospace;color:var(--status-success);background:var(--status-success-bg);border:1px solid var(--status-success-border);padding:3px 7px;border-radius:5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
              👁️ Env Context: Syncing active workspace state...
            </div>
          </div>
          <div id="cp-msg-log" class="chat-log-area" style="flex:1;overflow-y:auto;padding:8px;display:flex;flex-direction:column;gap:6px;"></div>
          <div class="chat-staged-images" style="display:none;flex-wrap:wrap;gap:6px;padding:6px 8px;border-top:1px solid var(--border);background:var(--bg-subtle);"></div>
          <form id="cp-form" class="chat-composer-bar" style="padding:7px 8px;">
            <input id="cp-file-input" type="file" multiple style="display:none;" />
            <button id="cp-attach-btn" type="button" class="btn btn-sm btn-ghost" title="Attach, paste, or drop images/files (saves to this Sanctuary's Room Artifacts)" style="padding:5px 8px;">📎</button>
            <textarea id="cp-input" class="chat-text-input" rows="1" placeholder="Ask your Wingman (/command, Ctrl+V or drop files)..." autocomplete="off" style="font-size:0.77rem;resize:none;min-height:38px;max-height:150px;line-height:1.4;"></textarea>
            <button class="btn btn-sm" type="submit">Send</button>
          </form>
        </div>
      `;

      const dropRoot = container.querySelector(".wingman-drop-root");
      const roomSel = container.querySelector("#cp-room-select");
      const personaSel = container.querySelector("#cp-persona-select");
      const helpBtn = container.querySelector("#cp-help-btn");
      const form = container.querySelector("#cp-form");
      const input = container.querySelector("#cp-input");
      const logEl = container.querySelector("#cp-msg-log");
      const fileInp = container.querySelector("#cp-file-input");
      const attachBtn = container.querySelector("#cp-attach-btn");

      attachChatAutocomplete(input, client, bus);
      const enhancer = attachChatInputEnhancements(input, form, () => activeSanctuaryId, {
        onDraftChange: (rid, val) => saveWingmanDraft(rid, val),
        onDraftClear: (rid) => saveWingmanDraft(rid, "")
      });
      wmInputEl = input;
      wmEnhancer = enhancer;
      if (activeSanctuaryId) {
        enhancer.setDraftValue(loadWingmanDraft(activeSanctuaryId));
      }

      if (helpBtn) {
        helpBtn.addEventListener("click", () => {
          invokeScreenHelp("/help");
        });
      }

      if (logEl) {
        logEl.addEventListener("click", async (e) => {
          const openTicketBtn = e.target.closest(".tracker-open-ticket-btn");
          if (openTicketBtn) {
            e.preventDefault();
            const ticketKey = String(openTicketBtn.dataset.ticketKey || "").trim();
            if (ticketKey && typeof bus.openTrackerTicket === "function") {
              bus.openTrackerTicket(ticketKey);
            }
            return;
          }
          const helpOptBtn = e.target.closest(".wingman-help-opt-btn");
          if (helpOptBtn) {
            e.preventDefault();
            const optPrompt = String(helpOptBtn.dataset.helpPrompt || "").trim();
            const optTopic = String(helpOptBtn.dataset.helpTopic || "").trim();
            if (activeSanctuaryId && client.role !== "guest" && client.principalId !== "guest") {
              await invokeScreenHelp(optPrompt || optTopic || "/help");
            } else {
              await invokeScreenHelp(optTopic || optPrompt);
            }
            return;
          }
          const copyMsgBtn = e.target.closest(".msg-copy-btn");
          if (copyMsgBtn) {
            e.preventDefault();
            const idx = Number(copyMsgBtn.dataset.msgIdx);
            const msgObj = Number.isInteger(idx) ? messages[idx] : null;
            const rawContent = String(msgObj?.content ?? "");
            copyTextToClipboard(rawContent).then(() => {
              const okIco = createSvgIcon("check", { size: 13 });
              if (okIco) copyMsgBtn.replaceChildren(okIco); else copyMsgBtn.textContent = "✓";
              setTimeout(() => {
                if (!copyMsgBtn.isConnected) return;
                const cIco = createSvgIcon("copy", { size: 13 });
                if (cIco) copyMsgBtn.replaceChildren(cIco); else copyMsgBtn.textContent = "Copy";
              }, 1200);
              uiToast("Message copied to clipboard", "success");
            }).catch(() => uiToast("Failed copying message", "error"));
            return;
          }
          const copyBtn = e.target.closest(".chat-code-copy-btn");
          if (copyBtn) {
            e.preventDefault();
            const code = decodeURIComponent(copyBtn.dataset.code || "");
            copyTextToClipboard(code).then(() => {
              const prev = copyBtn.textContent;
              copyBtn.textContent = "✓ Copied!";
              setTimeout(() => { copyBtn.textContent = prev; }, 1600);
            }).catch(() => {
              const prev = copyBtn.textContent;
              copyBtn.textContent = "Copy failed";
              setTimeout(() => { copyBtn.textContent = prev; }, 1600);
            });
            return;
          }
          const imgTile = e.target.closest(".chat-img-tile");
          if (imgTile) {
            e.preventDefault();
            e.stopPropagation();
            const artId = imgTile.dataset.artId;
            const artName = imgTile.dataset.artName || "Image";
            const url = getCachedImageUrl(artId) || await fetchImageUrl(client, artId).catch(() => null);
            if (url && url !== "DELETED") openImageLightbox(url, artName);
          }
        });
      }

      roomSel.addEventListener("change", () => {
        const nextRoomId = roomSel.value;
        const cached = getCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", nextRoomId);
        messages = cached || [];
        selectSanctuary(nextRoomId);
        if (!cached) renderMessagesList();
        loadWingmanHistory();
      });

      personaSel.addEventListener("change", () => {
        const roomId = activeSanctuaryId;
        const personaId = personaSel.value;
        if (!roomId || !personaId) return;
        targetPersona = personaId;
        rememberPersona(roomId, personaId);
        renderPersonaSelect();
        persistPersona(roomId, personaId).catch((err) => {
          const room = findRoom(roomId);
          const fallback = room && room.default_persona_id ? room.default_persona_id : "";
          if (fallback) rememberPersona(roomId, fallback);
          if (container && activeSanctuaryId === roomId && fallback) {
            targetPersona = fallback;
            renderPersonaSelect();
          }
          showUploadToast(`⚠️ ${err.message}`, "error");
        });
      });

      attachBtn.addEventListener("click", () => fileInp.click());
      fileInp.addEventListener("change", () => {
        if (fileInp.files && fileInp.files.length) {
          staged.stageFiles(Array.from(fileInp.files));
          fileInp.value = "";
        }
      });

      input.addEventListener("paste", (e) => {
        const items = e.clipboardData && e.clipboardData.items;
        if (!items) return;
        const files = [];
        for (const item of items) {
          if (item.kind === "file") {
            const f = item.getAsFile();
            if (f) files.push(f);
          }
        }
        if (files.length) {
          e.preventDefault();
          staged.stageFiles(files);
        }
      });

      detachDropZone = attachFileDropZone({
        host: dropRoot,
        targets: [input],
        label: "📥 Drop files to attach for your Wingman",
        onFiles: (files) => staged.stageFiles(files)
      });

      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const raw = input.value.trim();
        const roomId = activeSanctuaryId;
        const isHelpSlash = /^\/help(?:\s|$)/i.test(raw);
        if (!roomId) {
          if (isHelpSlash) {
            enhancer.resetDraft();
            await invokeScreenHelp(raw);
          }
          return;
        }
        if (!raw && !staged.hasItems()) return;
        recordMessageHistory(roomId, raw);
        enhancer.resetDraft();

        // Make sure the Sanctuary routes to the selected persona BEFORE posting (no @mention prefix is ever added)
        try {
          const pending = _wingmanPendingPersonaSaves.get(roomId);
          if (pending) applySavedRoom(await pending);
          const room = findRoom(roomId);
          if (targetPersona && room && room.default_persona_id !== targetPersona) {
            applySavedRoom(await persistPersona(roomId, targetPersona));
          }
        } catch (err) {
          if (!input.value) {
            input.value = raw;
            autoResizeTextarea(input);
          }
          showUploadToast(`⚠️ Message not sent: ${err.message}`, "error");
          return;
        }

        const { tags: uploadedTags, errors } = await staged.uploadAll(roomId);
        if (errors.length) {
          showUploadToast(`⚠️ ${errors.join(" • ")}`, "error");
        }
        const content = [raw, ...uploadedTags].filter(Boolean).join(" ");
        if (!content) return;

        const baseWmCtx = typeof bus.getWorkspaceContext === "function" ? bus.getWorkspaceContext() : null;
        const workspace_context = baseWmCtx ? { ...baseWmCtx, source_panel: "wingman" } : { source_panel: "wingman" };
        try {
          const resp = await client.call("room/public/post", {
            room_id: roomId,
            content,
            workspace_context
          });
          unwrapClientOrThrow(client, resp);
        } catch (err) {
          if (!input.value) {
            input.value = raw;
            autoResizeTextarea(input);
          }
          showPortalToast(err?.message || "Message rejected by CBAC policy", true);
          return;
        }
        await loadWingmanHistory();
      });

      const handleWingmanCommandStatus = (ev) => {
        if (!ev) return;
        const targetRoom = ev.room_id || (ev.data && ev.data.room_id) || (ev.message && ev.message.room_id) || "";
        const isTargetRoom = !targetRoom || !activeSanctuaryId || targetRoom === activeSanctuaryId;
        const evStatusRaw = ev.command_status || ev.status || (ev.data && (ev.data.command_status || ev.data.status));
        let evStatus = evStatusRaw;
        if (isTargetRoom) {
          const applied = applyCommandStatusToMessages(messages, ev);
          if (applied.status) evStatus = applied.status;
          if (applied.matched) {
            if (activeSanctuaryId) setCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", activeSanctuaryId, [...messages]);
            renderMessagesList();
          }
        }
        if (evStatus === "completed" || evStatus === "executed" || !evStatus) {
          const curRoomId = targetRoom || activeSanctuaryId || bus.getState("activeRoomId");
          bus.emit("artifacts:updated", { room_id: curRoomId });
          bus.emit("skills:updated", { room_id: curRoomId });
          bus.emit("tracker:updated", { room_id: curRoomId });
        }
        if (isTargetRoom) {
          loadWingmanHistory();
        }
      };
      const handleWingmanStreamEvent = (ev) => {
        if (!ev || ev._duplicate || !container || container.isConnected === false) return;
        const type = ev.type || ev.event_type || ev.event;
        const targetRoom = ev.room_id || (ev.data && ev.data.room_id) || (ev.message && ev.message.room_id) || "";
        const curRoomId = activeSanctuaryId || bus.getState("activeRoomId");
        if (type === "WORKFLOW_APPROVAL_REQUIRED") {
          if (activeSanctuaryId && (!targetRoom || targetRoom === activeSanctuaryId)) {
            messages = upsertApprovalStreamMessage(messages, ev, targetRoom || activeSanctuaryId).slice(-25);
            setCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", activeSanctuaryId, messages);
            renderMessagesList();
            return;
          }
          return;
        }
        if (type === "ROOM_TURN_ERROR") {
          if (activeSanctuaryId && (!targetRoom || targetRoom === activeSanctuaryId)) {
            const errMsg = String(ev.error || ev.data?.error || "[1002] Inference failed or returned an empty response.");
            showPortalToast(errMsg, true);
            loadWingmanHistory();
          }
          return;
        }
        if (type === "MESSAGE_MUTATED") {
          const applied = applyCommandStatusToMessages(messages, ev);
          if (applied.matched) renderMessagesList();
        } else if (type === "ROOM_MESSAGE" && activeSanctuaryId && (!targetRoom || targetRoom === activeSanctuaryId)) {
          const msgObj = (ev.message && typeof ev.message === "object")
            ? ev.message
            : ((ev.data && typeof ev.data === "object") ? ev.data : ev);
          if (msgObj && msgObj.content !== undefined) {
            const incomingId = msgObj.message_id || `stream_${Date.now()}_${Math.random().toString(16).slice(2, 6)}`;
            const normalized = {
              message_id: incomingId,
              room_id: targetRoom || activeSanctuaryId,
              role: msgObj.role || "assistant",
              content: msgObj.content,
              display_name: msgObj.display_name || msgObj.sender || msgObj.author_principal_id || msgObj.role || "Assistant",
              author_principal_id: msgObj.author_principal_id || "",
              avatar_icon: msgObj.avatar_icon || "",
              metadata: msgObj.metadata || {},
              created_at: msgObj.created_at || (Date.now() / 1000)
            };
            const existingIdx = messages.findIndex(x => x && normalized.message_id && x.message_id === normalized.message_id);
            if (existingIdx >= 0) {
              messages[existingIdx] = { ...messages[existingIdx], ...normalized };
            } else {
              messages = [...messages.slice(-24), normalized];
            }
            setCachedRoomMessages(_wingmanMessagesByRoom, bus, "wingmanMessagesByRoom", activeSanctuaryId, messages);
            renderMessagesList();
          }
        }
        if (!targetRoom || !curRoomId || targetRoom === curRoomId) {
          renderHeaderAndContextBadge();
          loadWingmanHistory();
        }
      };
      initRoomStreamWebSocket(bus, client);
      busUnsubs.push(bus.on("state:rooms", (nextRooms) => {
        if (syncRoomsAndIdentities(nextRooms, bus.getState("roomIdentities"))) {
          loadWingmanHistory();
        }
      }));
      busUnsubs.push(bus.on("state:roomIdentities", (nextIdents) => {
        syncRoomsAndIdentities(bus.getState("rooms") || sanctuaryRooms, nextIdents);
      }));
      busUnsubs.push(bus.on("rooms:refresh", () => {
        initSanctuary();
      }));
      busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED", (ev) => {
        const targetRoom = ev?.room_id || (ev?.data && ev.data.room_id) || activeSanctuaryId;
        bus.emit("artifacts:updated", { room_id: targetRoom });
      }));
      busUnsubs.push(bus.on("ROOM_SKILLS_UPDATED", (ev) => {
        const targetRoom = ev?.room_id || (ev?.data && ev.data.room_id) || activeSanctuaryId;
        bus.emit("skills:updated", { room_id: targetRoom });
      }));
      busUnsubs.push(bus.on("ROOM_MESSAGE", handleWingmanStreamEvent));
      busUnsubs.push(bus.on("ROOM_TURN_ERROR", handleWingmanStreamEvent));
      busUnsubs.push(bus.on("MESSAGE_MUTATED", handleWingmanStreamEvent));
      busUnsubs.push(bus.on("TURN_COMPLETE", handleWingmanStreamEvent));
      busUnsubs.push(bus.on("WORKFLOW_APPROVAL_REQUIRED", handleWingmanStreamEvent));
      busUnsubs.push(bus.on("room:command_status", handleWingmanCommandStatus));
      busUnsubs.push(bus.on("COMMAND_STATUS", handleWingmanCommandStatus));
      busUnsubs.push(bus.on("workspace:switched", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("workspace:panels_changed", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeRoom", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeWorkflow", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:selectedStepId", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeStepId", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeClassPath", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeIdentity", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeRole", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("state:activeCognitiveProfile", renderHeaderAndContextBadge));
      busUnsubs.push(bus.on("identity:self:updated", () => {
        renderHeaderAndContextBadge();
        renderMessagesList();
      }));
      initSanctuary();
    },
    unmount() {
      if (activeSanctuaryId && wmInputEl) {
        saveWingmanDraft(activeSanctuaryId, wmInputEl.value);
      }
      wmInputEl = null;
      wmEnhancer = null;
      historyLoadedRoomId = null;
      if (pollTimer) clearInterval(pollTimer);
      if (detachDropZone) detachDropZone();
      detachDropZone = null;
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}

export function createUiControlPanelModule({ client, bus }) {
  let container = null;

  function render() {
    if (!container) return;
    const mods = client.uiModules || [];
    const isAdmin = client.role === "admin";
    const rowsHtml = mods.map(m => `
      <tr>
        <td style="font-family:monospace;font-size:0.78rem;color:var(--accent-text);">${escapeHtml(m.class_path)}</td>
        <td>${m.icon || "🧩"} <b>${escapeHtml(m.title)}</b></td>
        <td style="color:var(--muted);font-size:0.76rem;">${escapeHtml(m.category)}</td>
        <td style="font-family:monospace;font-size:0.74rem;color:var(--muted);">${escapeHtml(m.required_cap)}</td>
        <td>
          <label style="display:inline-flex;align-items:center;gap:6px;cursor:${isAdmin ? "pointer" : "not-allowed"};font-size:0.78rem;">
            <input type="checkbox" class="ui-mod-toggle" data-cp="${escapeHtml(m.class_path)}" ${m.enabled ? "checked" : ""} ${isAdmin ? "" : "disabled"} />
            <span style="color:${m.enabled ? "var(--status-success)" : "var(--status-danger)"};">${m.enabled ? "Enabled" : "Disabled"}</span>
          </label>
        </td>
      </tr>
    `).join("");

    container.innerHTML = `
      <div style="padding:0;overflow-y:auto;height:100%;">
        <div class="flock-sticky-hdr flock-ws-only-hdr" style="margin:0;top:0;padding:12px 14px;background:var(--bg-panel);">
          <div>
            <div style="font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("layout-grid", { size: 15 })} Admin UI Module Visibility Control Panel</div>
            <div style="font-size:0.74rem;color:var(--muted);">Toggle UI components on or off globally across the workspace regardless of role capabilities.</div>
          </div>
        </div>
        <div style="padding:10px 14px 14px 14px;">
        <table class="data-table">
          <thead>
            <tr>
              <th>Class Path</th>
              <th>Module Title</th>
              <th>Category</th>
              <th>Required Capability</th>
              <th>Global Status</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
        </div>
      </div>
    `;

    hydrateSvgIcons(container);
    container.querySelectorAll(".ui-mod-toggle").forEach(cb => {
      cb.addEventListener("change", async () => {
        const module_class_path = cb.dataset.cp;
        const enabled = cb.checked;
        try {
          const resp = await client.call("system/ui/toggle_module", { module_class_path, enabled });
          unwrapClientOrThrow(client, resp);
          const mod = client.uiModules.find(x => x.class_path === module_class_path);
          if (mod) mod.enabled = enabled;
          bus.emit("ui_modules:updated");
          showPortalToast(`Module '${module_class_path}' ${enabled ? "enabled" : "disabled"}`);
          render();
        } catch (err) {
          showPortalToast(err?.message || "Failed to toggle module", true);
          cb.checked = !enabled;
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      render();
    },
    unmount() {
      container = null;
    }
  };
}

// ui.system.class_explorer now lives in ./class_explorer.js (Graph & LCA Navigator + virtual-schema query builder).
// Re-exported here so existing imports of createClassExplorerModule from core_rooms_admin.js keep working.
export { createClassExplorerModule } from "./class_explorer.js?v=1796500060";

// ─────────────────────────────────────────────────────────────────────────────
// 6. ui.system.package_manager (Admin Package v2 Exporter & Scoped Sync Manager)
//    Uses reusable FlockTreeNavigator with Tri-State Checkboxes & Class/System toggle
// ─────────────────────────────────────────────────────────────────────────────
export function formatPackageImportSummary(out, importMode, isDryRun) {
  const c = (out && out.counts) || {};
  const fmtList = (arr, limit = 12) => {
    const xs = Array.isArray(arr) ? arr : [];
    if (!xs.length) return "none";
    const labels = xs.slice(0, limit).map(x => (typeof x === "string" ? x : x.class_path || JSON.stringify(x)));
    return xs.length > limit ? `${labels.join(", ")} (+${xs.length - limit} more)` : labels.join(", ");
  };
  if (out && out.sealed_pack === true) {
    const packId = String(out.pack_id || "").trim() || "unknown";
    const packVer = String(out.pack_version || "").trim();
    const packSeq = out.pack_seq ?? "";
    const meta = [packId, packVer ? `v${packVer}` : "", packSeq !== "" ? `seq ${packSeq}` : ""].filter(Boolean).join(" ");
    const blocked = c.blocked_prunes ?? 0;
    if (isDryRun) {
      const toUpsert = c.to_upsert ?? 0;
      const toPrune = c.to_prune ?? 0;
      const uiAssetsList = Array.isArray(out.ui_assets_to_upsert) ? out.ui_assets_to_upsert : [];
      const uiCnt = Number.isFinite(Number(c.ui_assets)) ? Number(c.ui_assets) : uiAssetsList.length;
      const uiStatusSuffix = uiCnt > 0 ? `, +${uiCnt} UI asset${uiCnt === 1 ? "" : "s"}` : "";
      const uiPreviewLine = uiCnt > 0 ? `\nUI Assets: ${uiCnt} (${fmtList(uiAssetsList)})` : "";
      return {
        statusText: `🔍 Dry-Run (Sealed Pack ${meta}): ~${toUpsert} node${toUpsert === 1 ? "" : "s"} to upsert, -${toPrune} prune (${blocked} blocked)${uiStatusSuffix}.`,
        previewText:
          `[DRY RUN Sealed Pack | ${meta}]\n` +
          `Upsert: ${toUpsert} | Prune: ${toPrune} | Blocked: ${blocked}` +
          (uiCnt > 0 ? ` | UI Assets: ${uiCnt}` : "") + `\n` +
          `Nodes: ${fmtList(out.nodes_to_upsert)}\n` +
          `Prune: ${fmtList(out.nodes_to_prune)}` +
          uiPreviewLine +
          (blocked > 0 ? `\nBLOCKED PRUNES: ${fmtList(out.blocked_prunes)}` : "")
      };
    }
    const upserted = c.upserted ?? 0;
    const pruned = c.pruned ?? 0;
    const uiApplied = Number(c.ui_assets || 0);
    const uiAppliedSuffix = uiApplied > 0 ? `, ${uiApplied} UI asset${uiApplied === 1 ? "" : "s"} synced` : "";
    return {
      statusText: `✅ Applied Sealed Pack (${meta}): ${upserted} node${upserted === 1 ? "" : "s"} upserted, -${pruned} pruned (${blocked} blocked)${uiAppliedSuffix}.`,
      previewText: ""
    };
  }
  const mode = String((out && out.import_mode) || importMode || "");
  if (isDryRun) {
    const blocked = c.blocked_prunes ?? 0;
    const uiAssetsList = Array.isArray(out?.ui_assets_to_upsert) ? out.ui_assets_to_upsert : [];
    const uiCnt = Number.isFinite(Number(c.ui_assets)) ? Number(c.ui_assets) : uiAssetsList.length;
    const uiStatusSuffix = uiCnt > 0 ? `, +${uiCnt} UI asset${uiCnt === 1 ? "" : "s"}` : "";
    const uiPreviewLine = uiCnt > 0 ? `\nUI Assets: ${uiCnt} (${fmtList(uiAssetsList)})` : "";
    return {
      statusText: `🔍 Dry-Run (${mode}): +${c.to_insert ?? 0} insert, ~${c.to_update ?? 0} update, ${c.to_seed_settings ?? 0} seed / ${c.to_keep_settings ?? 0} keep settings, -${c.to_prune ?? 0} prune (${blocked} blocked)${uiStatusSuffix}.`,
      previewText:
        `[DRY RUN ${mode} | ${out?.scope_mode || ""}] ` +
        `+Insert: ${c.to_insert ?? 0} | ~Update: ${c.to_update ?? 0} | ` +
        `Seed Settings: ${c.to_seed_settings ?? 0} | Keep Settings: ${c.to_keep_settings ?? 0} | ` +
        `-Prune: ${c.to_prune ?? 0} | Blocked: ${blocked}` +
        (uiCnt > 0 ? ` | UI Assets: ${uiCnt}` : "") + `\n` +
        `Insert: ${fmtList(out?.to_insert)}\n` +
        `Update: ${fmtList(out?.to_update)}\n` +
        `Prune: ${fmtList(out?.to_prune)}` +
        uiPreviewLine +
        (blocked > 0 ? `\nBLOCKED PRUNES: ${fmtList(out?.blocked_prunes)}` : "")
    };
  }
  const uiApplied = Number(c.ui_assets || 0);
  const uiAppliedSuffix = uiApplied > 0 ? `, ${uiApplied} UI asset${uiApplied === 1 ? "" : "s"} synced` : "";
  return {
    statusText: `✅ Applied (${mode}): +${c.inserted ?? 0} inserted, ~${c.updated ?? 0} updated, ${c.seeded_settings ?? 0} settings seeded (${c.kept_settings ?? 0} existing kept), -${c.pruned ?? 0} pruned${uiAppliedSuffix}.`,
    previewText: ""
  };
}

export function createPackageManagerModule({ client, bus }) {
  let container = null;
  let activeTab = "bundles"; // "bundles" | "installed" | "registry"
  let liveBundle = null;
  let scopeMode = "full_system"; // "full_system" | "domains"
  let scopeDomainsText = "";
  let includeSettings = true;
  let loadingLive = false;
  let exportTree = null;
  let importTree = null;
  let exportItems = [];
  let exportSelectedKeys = new Set();

  // Import state
  let importedBundle = null;
  let importedFileName = "";
  let importItems = [];
  let importSelectedKeys = new Set();
  let importMode = "merge"; // "merge" | "sync_scoped"
  let importStatusMsg = "";
  let dryRunPreview = null;

  // Installed Packs & Trust tab state
  let installedData = null;
  let installedLoading = false;
  let installedError = "";
  let licenseStatusData = null;
  let licenseLoading = false;
  let offOpenTab = null;

  // Registry tab state
  let registryData = null;
  let registryLoading = false;
  let registryUrlSaving = false;
  let registryLastUrl = "";
  let registryError = "";
  let registrySearch = "";
  let registryTier = "all";
  let registryFetchingPackId = "";

  // Helper DOM builders (strictly pure DOM)
  const _pEl = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };
  const _pIconBtn = (iconName, label, { id = "", className = "btn btn-sm btn-ghost", style = "", title = "", handleClick = null } = {}) => {
    const btn = _pEl("button", className);
    if (id) btn.id = id;
    btn.type = "button";
    btn.style.cssText = `display:inline-flex;align-items:center;gap:5px;white-space:nowrap;${style}`;
    if (title) btn.title = title;
    if (iconName) {
      const ico = createSvgIcon(iconName, { size: 13 });
      if (ico) btn.appendChild(ico);
    }
    if (label) btn.appendChild(_pEl("span", "", label));
    if (typeof handleClick === "function") btn.addEventListener("click", handleClick);
    return btn;
  };

  const KIND_TO_COLLECTION = {
    workflow: "workflows",
    ui_module: "ui_modules",
    persona: "identities",
    role: "roles",
    cognitive_engine: "cognitive_engines",
    cognitive_profile: "cognitive_profiles",
    skill: "skills",
    domain: "domain_registry",
    report: "reports"
  };

  function normalizeBundlePayload(raw) {
    if (!raw || typeof raw !== "object") return null;
    const b = (raw.bundle && typeof raw.bundle === "object") ? raw.bundle : raw;
    if (String(b.bundle_version || "") !== "2.0" || !Array.isArray(b.nodes)) {
      return null;
    }
    const settings = Array.isArray(b.settings) ? b.settings : [];
    const engines = Array.isArray(b.engines) ? b.engines : [];
    const profiles = Array.isArray(b.profiles) ? b.profiles : [];
    const seed_skills = Array.isArray(b.seed_skills) ? b.seed_skills : [];
    const domains = Array.isArray(b.domains) ? b.domains.map(d => String(d || "").trim()).filter(Boolean) : [];
    const packManifest = (b.pack_manifest && typeof b.pack_manifest === "object" && !Array.isArray(b.pack_manifest))
      ? b.pack_manifest
      : null;
    const rawAssets = (b.ui_assets && typeof b.ui_assets === "object" && !Array.isArray(b.ui_assets))
      ? b.ui_assets
      : {};
    const uiAssets = {};
    for (const [k, v] of Object.entries(rawAssets)) {
      if (typeof v === "string") uiAssets[k] = v;
    }
    const uiAssetCount = Object.keys(uiAssets).length;
    return {
      bundle_version: "2.0",
      pack_manifest: packManifest,
      sealed_raw: packManifest ? b : null,
      scope_mode: String(b.scope_mode || (domains.length ? "domains" : "full_system")),
      domains,
      include_settings: Boolean(b.include_settings),
      counts: {
        nodes: b.nodes.length,
        settings: settings.length,
        engines: engines.length,
        profiles: profiles.length,
        seed_skills: seed_skills.length,
        ui_assets: uiAssetCount
      },
      nodes: b.nodes,
      settings,
      engines,
      profiles,
      seed_skills,
      ui_assets: uiAssets
    };
  }

  function buildNavigatorItems(bundle, compareLiveBundle = null) {
    if (!bundle) return [];
    const list = [];
    const liveNodeMap = new Map();
    const liveSettingSet = new Set();
    if (compareLiveBundle) {
      for (const n of compareLiveBundle.nodes || []) {
        if (n && n.class_path) liveNodeMap.set(n.class_path, n);
      }
      for (const s of compareLiveBundle.settings || []) {
        if (s && s.class_path) liveSettingSet.add(s.class_path);
      }
    }

    for (const n of bundle.nodes || []) {
      const cp = String(n?.class_path || "");
      if (!cp) continue;
      const col = KIND_TO_COLLECTION[n.kind] || n.kind || "domain_registry";
      const existsInLive = compareLiveBundle ? liveNodeMap.has(cp) : false;
      list.push({
        key: `node:${cp}`,
        id: n.node_id || cp,
        collection: col,
        classPath: cp,
        label: String(n.title || cp),
        sublabel: `[${n.kind}] ${cp}`,
        badge: n.kind === "workflow" ? (n.tier === "primitive" ? "T1" : "T2") : String(n.kind || ""),
        statusTag: compareLiveBundle ? (existsInLive ? "EXISTS" : "+ NEW") : String(n.domain || ""),
        statusColor: compareLiveBundle ? (existsInLive ? "var(--status-warn-bg)" : "var(--status-success-bg)") : "var(--accent-soft)",
        statusTextColor: compareLiveBundle ? (existsInLive ? "var(--status-warn)" : "var(--status-success)") : "var(--accent-text)",
        raw: n
      });
    }

    for (const s of bundle.settings || []) {
      const cp = String(s?.class_path || "");
      if (!cp) continue;
      const existsInLive = compareLiveBundle ? liveSettingSet.has(cp) : false;
      list.push({
        key: `setting:${cp}`,
        id: s.node_id || cp,
        collection: "settings",
        classPath: cp,
        label: String(s.title || cp),
        sublabel: `[setting] ${cp} = ${JSON.stringify(s.data?.value)}`,
        badge: "CFG",
        statusTag: compareLiveBundle ? (existsInLive ? "KEEP" : "+ SEED") : String(s.domain || ""),
        statusColor: compareLiveBundle ? (existsInLive ? "var(--status-info-bg)" : "var(--status-success-bg)") : "var(--status-info-bg)",
        statusTextColor: compareLiveBundle ? (existsInLive ? "var(--status-info)" : "var(--status-success)") : "var(--status-info)",
        raw: s
      });
    }
    return list;
  }

  function parseDomainsList(text) {
    return String(text || "")
      .split(",")
      .map(s => s.trim())
      .filter(Boolean);
  }

  function isActiveLoading() {
    if (activeTab === "installed") return installedLoading;
    if (activeTab === "registry") return registryLoading;
    return loadingLive;
  }

  function renderHeaderStatus() {
    const btn = container?.querySelector("#pkg-refresh-btn");
    if (btn) {
      const busy = isActiveLoading();
      btn.disabled = busy;
      const span = btn.querySelector("span");
      const label = busy ? "Loading..." : (activeTab === "installed" ? "Refresh Installed" : activeTab === "registry" ? "Refresh Registry" : "Refresh Inventory");
      if (span) span.textContent = label;
      else btn.textContent = label;
    }
    const statusEl = container?.querySelector("#pkg-status-banner");
    if (statusEl) {
      statusEl.style.display = importStatusMsg ? "block" : "none";
      statusEl.textContent = importStatusMsg;
    }
  }

  function syncTabVisibility() {
    const bundlesPane = container?.querySelector("#pkg-tab-bundles");
    const installedPane = container?.querySelector("#pkg-tab-installed");
    const registryPane = container?.querySelector("#pkg-tab-registry");
    if (bundlesPane) bundlesPane.style.display = activeTab === "bundles" ? "flex" : "none";
    if (installedPane) installedPane.style.display = activeTab === "installed" ? "flex" : "none";
    if (registryPane) registryPane.style.display = activeTab === "registry" ? "flex" : "none";

    container?.querySelectorAll(".pkg-tab-btn").forEach((b) => {
      const on = b.dataset.tab === activeTab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
      b.style.background = on ? "var(--accent-subtle)" : "transparent";
      b.style.color = on ? "var(--accent)" : "var(--muted)";
      b.style.borderColor = on ? "var(--accent)" : "transparent";
    });
    renderHeaderStatus();
  }

  function switchTab(nextTab) {
    activeTab = nextTab;
    syncTabVisibility();
    if (nextTab === "installed") {
      if (!installedData && !installedLoading) loadInstalledTrust();
      else renderInstalledTabHost();
    } else if (nextTab === "registry") {
      if (!registryData && !registryLoading) loadRegistryIndex();
      else renderRegistryTabHost();
    }
  }

  async function refreshLiveCatalog() {
    if (loadingLive) return;
    const domains = scopeMode === "domains" ? parseDomainsList(scopeDomainsText) : [];
    if (scopeMode === "domains" && domains.length === 0) {
      importStatusMsg = "Enter at least one domain slug when Scope Mode is 'domains'.";
      renderHeaderStatus();
      return;
    }
    loadingLive = true;
    renderHeaderStatus();
    try {
      const resp = await client.call("system/package/export_bundle", {
        scope_mode: scopeMode,
        domains,
        include_settings: includeSettings
      });
      const out = unwrapClientOrThrow(client, resp);
      const norm = normalizeBundlePayload(out);
      if (norm) {
        liveBundle = norm;
        exportItems = buildNavigatorItems(liveBundle, null);
        exportSelectedKeys = new Set(exportItems.map(i => i.key));
        if (exportTree) {
          exportTree.setItems(exportItems, exportSelectedKeys);
        }
        if (importedBundle && importTree) {
          importItems = buildNavigatorItems(importedBundle, liveBundle);
          importTree.setItems(importItems, importSelectedKeys);
        }
      }
    } catch (err) {
      const msg = err?.message || "Failed exporting live catalog bundle";
      importStatusMsg = `Export error: ${msg}`;
      showPortalToast(msg, true);
    } finally {
      loadingLive = false;
      renderHeaderStatus();
    }
  }

  async function copyCliCommand(cmdText, label) {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(cmdText);
        showPortalToast(`Copied ${label} to clipboard.`);
        return;
      }
    } catch (_) {}
    showPortalToast(cmdText);
  }

  async function handleUninstallPack(pk) {
    const packId = String(pk?.pack_id || "").trim();
    if (!packId) return;
    const confirmed = await uiConfirm({
      title: "Uninstall Sealed Pack",
      message: `This removes sealed pack "${packId}" (${pk.live_owned_count ?? pk.expected_node_count ?? 0} nodes) and its pack_installs record from this instance.`,
      danger: true,
      confirmLabel: "Uninstall Pack",
      requireText: packId
    });
    if (!confirmed) return;
    try {
      const resp = await client.call("system/package/uninstall_pack", { pack_id: packId });
      unwrapClientOrThrow(client, resp);
      showPortalToast(`Uninstalled sealed pack ${packId}.`);
      importStatusMsg = `Uninstalled sealed pack ${packId}.`;
      bus?.emit("workflow:catalog:refresh");
      bus?.emit("identity:updated", {});
      bus?.emit("ui_modules:updated");
      const tasks = [loadInstalledTrust(), refreshLiveCatalog()];
      if (registryData) tasks.push(loadRegistryIndex());
      await Promise.all(tasks);
    } catch (err) {
      const msg = err?.message || `Failed uninstalling pack ${packId}`;
      showPortalToast(msg, true);
    }
  }

  async function handleUninstallDomain(domObj) {
    const domSlug = String(domObj?.domain || "").trim().toLowerCase();
    if (!domSlug) return;
    const fromInstalled = Array.isArray(installedData?.unsealed_domains)
      ? installedData.unsealed_domains.find((d) => String(d?.domain || "").toLowerCase() === domSlug)
      : null;
    const fromRegistry = (registryData?.installed_unsealed_meta && typeof registryData.installed_unsealed_meta === "object")
      ? registryData.installed_unsealed_meta[domSlug]
      : null;
    const meta = fromInstalled || domObj || fromRegistry || {};
    const decision = await openUninstallDomainModal({
      domain: domSlug,
      nodeCount: meta.node_count ?? fromRegistry?.node_count ?? 0,
      dataRecordCount: meta.data_record_count ?? fromRegistry?.data_record_count ?? 0,
      workerCount: meta.worker_count ?? fromRegistry?.worker_count ?? 0,
    });
    if (!decision || !decision.confirmed) return;
    try {
      const resp = await client.call("system/package/uninstall_domain", {
        domain: domSlug,
        confirm_domain: domSlug,
        purge_data_records: Boolean(decision.purgeDataRecords),
      });
      const out = unwrapClientOrThrow(client, resp) || {};
      const workerMsg = out.running_workers_notice ? ` ${out.running_workers_notice}` : "";
      showPortalToast(`Uninstalled domain "${domSlug}" (${out.removed_nodes ?? 0} nodes, ${out.removed_data_records ?? 0} records).${workerMsg}`);
      importStatusMsg = `Uninstalled domain ${domSlug}.`;
      bus?.emit("workflow:catalog:refresh");
      bus?.emit("identity:updated", {});
      bus?.emit("ui_modules:updated");
      const tasks = [loadInstalledTrust(), refreshLiveCatalog()];
      if (registryData) tasks.push(loadRegistryIndex());
      await Promise.all(tasks);
    } catch (err) {
      showPortalToast(err?.message || `Failed uninstalling domain ${domSlug}`, true);
    }
  }

  function handleQuickExportDomain(domainSlug) {
    const dom = String(domainSlug || "").trim();
    if (!dom) return;
    scopeMode = "domains";
    scopeDomainsText = dom;
    const sel = container?.querySelector("#pkg-scope-select");
    if (sel) sel.value = "domains";
    const dw = container?.querySelector("#pkg-domains-wrap");
    if (dw) dw.style.display = "flex";
    const inp = container?.querySelector("#pkg-domains-inp");
    if (inp) inp.value = dom;
    switchTab("bundles");
    refreshLiveCatalog();
  }

  async function handleRefreshLicenses() {
    if (licenseLoading) return;
    licenseLoading = true;
    renderInstalledTabHost();
    try {
      const resp = await client.call("system/license/refresh", {});
      const out = unwrapClientOrThrow(client, resp) || {};
      if (out.status === "noop") {
        showPortalToast("No online-keyed licensed packs to refresh (0 outbound calls).");
      } else if (Number(out.failed || 0) > 0) {
        showPortalToast(`Refreshed ${out.refreshed ?? 0}, ${out.failed} failed (existing leases preserved).`, true);
      } else {
        showPortalToast(`Refreshed ${out.refreshed ?? 0} pack license${Number(out.refreshed) === 1 ? "" : "s"}.`);
      }
      await loadInstalledTrust();
    } catch (err) {
      showPortalToast(err?.message || "Failed refreshing pack licenses.", true);
    } finally {
      licenseLoading = false;
      renderInstalledTabHost();
    }
  }

  async function handleActivateLicense(pk, licInfo) {
    const packId = String(pk?.pack_id || "").trim();
    if (!packId) return;
    const serverUrl = String(pk?.license_server_url || licInfo?.license_server_url || "").trim();
    const res = await openLicenseActivateModal({
      packId,
      packVersion: String(pk?.pack_version || licInfo?.pack_version || ""),
      publisherId: String(pk?.publisher_id || licInfo?.publisher_id || ""),
      licenseServerUrl: serverUrl,
      instanceId: String(licenseStatusData?.instance_id || ""),
      currentState: String(licInfo?.state || "missing"),
      handleSubmit: async (payload) => {
        const resp = await client.call("system/license/activate", payload);
        return unwrapClientOrThrow(client, resp);
      },
    });
    if (res && res.submitted) {
      showPortalToast(`Activated license for ${packId}.`);
      await loadInstalledTrust();
    }
  }

  function renderInstalledTabHost() {
    const host = container?.querySelector("#pkg-tab-installed");
    if (!host) return;
    renderInstalledTrustTab(host, {
      data: installedData,
      licenseStatus: licenseStatusData,
      licenseLoading,
      loading: installedLoading,
      error: installedError,
      onRefresh: () => loadInstalledTrust(),
      onUninstallPack: (pk) => handleUninstallPack(pk),
      onUninstallDomain: (dom) => handleUninstallDomain(dom),
      onQuickExportDomain: (dom) => handleQuickExportDomain(dom),
      onCopyCommand: (cmd, label) => copyCliCommand(cmd, label),
      handleRefreshLicenses: () => handleRefreshLicenses(),
      handleActivateLicense: (pk, licInfo) => handleActivateLicense(pk, licInfo),
      handleCopyInstanceId: (id) => copyCliCommand(id, "Node Instance ID"),
    });
  }

  async function loadInstalledTrust() {
    if (installedLoading) return;
    installedLoading = true;
    installedError = "";
    renderHeaderStatus();
    renderInstalledTabHost();
    try {
      const [instRes, licRes] = await Promise.all([
        client.call("system/package/list_installed", {}),
        client.call("system/license/status", {}).catch(() => null),
      ]);
      installedData = unwrapClientOrThrow(client, instRes) || {};
      if (licRes) {
        try {
          licenseStatusData = unwrapClientOrThrow(client, licRes) || null;
          bus?.emit("license:updated", licenseStatusData);
        } catch (_) {}
      }
    } catch (err) {
      installedError = err?.message || "Failed loading installed packs and trust store.";
      showPortalToast(installedError, true);
    } finally {
      installedLoading = false;
      renderHeaderStatus();
      renderInstalledTabHost();
    }
  }

  function renderRegistryTabHost() {
    const host = container?.querySelector("#pkg-tab-registry");
    if (!host) return;
    renderRegistryTab(host, {
      data: registryData,
      registryUrl: String(registryData?.registry_url ?? registryLastUrl ?? ""),
      savingRegistryUrl: registryUrlSaving,
      loading: registryLoading,
      error: registryError,
      searchText: registrySearch,
      tierFilter: registryTier,
      fetchingPackId: registryFetchingPackId,
      onSearchChange: (val) => {
        registrySearch = String(val || "");
        renderRegistryTabHost();
        const inp = host.querySelector(".pkg-registry-search");
        if (inp) {
          inp.focus();
          try { inp.setSelectionRange(inp.value.length, inp.value.length); } catch (_) {}
        }
      },
      onTierChange: (val) => {
        registryTier = String(val || "all");
        renderRegistryTabHost();
      },
      onRefresh: () => loadRegistryIndex(),
      onOpenSettings: (settingCp) => {
        bus?.setState?.("pendingClassSelect", settingCp);
        bus?.switchToModuleTab?.("ui.system.class_explorer", "system_ops");
        setTimeout(() => bus?.emit("class_explorer:select", settingCp), 60);
      },
      onSaveRegistryUrl: (val) => handleSaveRegistryUrl(val),
      onFetchAndPreview: (pk) => handleRegistryFetchAndPreview(pk),
      onUninstallPack: (pk) => handleUninstallPack(pk),
      onUninstallDomain: (dom) => handleUninstallDomain(dom),
      onManageInstalled: () => switchTab("installed")
    });
  }

  async function handleSaveRegistryUrl(nextUrl) {
    if (registryUrlSaving) return;
    const cleanUrl = String(nextUrl || "").trim();
    if (cleanUrl && !/^https:\/\//i.test(cleanUrl)) {
      showPortalToast("Pack registry URL must start with https:// (or leave blank for air-gap).", true);
      return;
    }
    registryUrlSaving = true;
    renderRegistryTabHost();
    try {
      const resp = await client.call("system/settings/set", {
        class_path: "system.pack_registry_url",
        value: cleanUrl
      });
      unwrapClientOrThrow(client, resp);
      registryLastUrl = cleanUrl;
      registryError = "";
      showPortalToast(cleanUrl ? "Saved pack registry URL." : "Cleared pack registry URL (air-gapped mode).");
    } catch (err) {
      showPortalToast(err?.message || "Failed saving pack registry URL.", true);
      registryUrlSaving = false;
      renderRegistryTabHost();
      return;
    }
    registryUrlSaving = false;
    await loadRegistryIndex();
  }

  async function loadRegistryIndex() {
    if (registryLoading) return;
    registryLoading = true;
    registryError = "";
    renderHeaderStatus();
    renderRegistryTabHost();
    try {
      const resp = await client.call("system/package/registry_index", {});
      registryData = unwrapClientOrThrow(client, resp) || { configured: false, packs: [] };
      registryLastUrl = String(registryData?.registry_url || "");
    } catch (err) {
      registryError = err?.message || "Failed loading pack registry index.";
      if (!registryLastUrl) {
        try {
          const sResp = await client.call("system/settings/get", { class_path: "system.pack_registry_url" });
          const sOut = unwrapClientOrThrow(client, sResp);
          registryLastUrl = String(sOut?.value ?? sOut?.result?.value ?? "").trim();
        } catch (_) {}
      }
      showPortalToast(registryError, true);
    } finally {
      registryLoading = false;
      renderHeaderStatus();
      renderRegistryTabHost();
    }
  }

  function autoResolveWorkflowDependencies(currentSelectedKeys) {
    if (!liveBundle) return;
    const nextKeys = new Set(currentSelectedKeys);
    const allNodes = Array.isArray(liveBundle.nodes) ? liveBundle.nodes : [];
    const wfByKey = new Map();
    for (const n of allNodes) {
      if (n.kind === "workflow") {
        wfByKey.set(n.node_id, n);
        wfByKey.set(n.class_path, n);
      }
    }

    const queue = [];
    for (const n of allNodes) {
      if (n.kind === "workflow" && nextKeys.has(`node:${n.class_path}`)) {
        queue.push(n);
      }
    }

    const visited = new Set(queue.map(n => n.class_path));
    while (queue.length > 0) {
      const cur = queue.pop();
      const steps = Array.isArray(cur.data?.steps) ? cur.data.steps : [];
      for (const s of steps) {
        if (s.type === "workflow_call" || s.type === "sub_workflow_call") {
          const target = s.tag_or_id || s.workflow_id || (s.params && s.params.tag_or_id);
          if (target && wfByKey.has(target)) {
            const dep = wfByKey.get(target);
            if (!visited.has(dep.class_path)) {
              visited.add(dep.class_path);
              nextKeys.add(`node:${dep.class_path}`);
              queue.push(dep);
            }
          }
        }
      }
    }
    exportSelectedKeys = nextKeys;
    if (exportTree) exportTree.setSelectedKeys(exportSelectedKeys);
  }

  function buildFilteredBundleFromKeys(sourceBundle, keysSet) {
    if (!sourceBundle) return null;
    const nodes = (sourceBundle.nodes || []).filter(n => keysSet.has(`node:${n.class_path}`));
    const settings = (sourceBundle.settings || []).filter(s => keysSet.has(`setting:${s.class_path}`));
    const uiAssets = (sourceBundle.ui_assets && typeof sourceBundle.ui_assets === "object" && !Array.isArray(sourceBundle.ui_assets))
      ? sourceBundle.ui_assets
      : {};
    const uiAssetCount = Object.keys(uiAssets).length;
    const out = {
      bundle_version: "2.0",
      scope_mode: sourceBundle.scope_mode,
      domains: Array.isArray(sourceBundle.domains) ? sourceBundle.domains : [],
      include_settings: Boolean(sourceBundle.include_settings),
      counts: { nodes: nodes.length, settings: settings.length },
      nodes,
      settings
    };
    if (uiAssetCount > 0) {
      out.ui_assets = uiAssets;
      out.counts.ui_assets = uiAssetCount;
    }
    return out;
  }

  function renderDryRunPreviewBox() {
    const box = container?.querySelector("#pkg-dryrun-box");
    if (!box) return;
    if (!dryRunPreview) {
      box.style.display = "none";
      box.textContent = "";
      return;
    }
    box.style.display = "block";
    box.textContent = formatPackageImportSummary(dryRunPreview, importMode, true).previewText;
  }

  function isSealedImport() {
    return Boolean(importedBundle && importedBundle.pack_manifest && importedBundle.sealed_raw);
  }

  function buildSealedPackBadgeEl() {
    const man = importedBundle?.pack_manifest || {};
    const packId = String(man.pack_id || "").trim();
    const badge = _pEl("span", "mod-badge live pkg-sealed-pack-badge");
    badge.style.cssText = "display:inline-flex;align-items:center;gap:4px;";
    badge.title = "Signed commercial pack: installs atomically (all nodes), verified server-side before any write.";
    badge.appendChild(createSvgIcon("lock", { size: 11 }));
    badge.appendChild(document.createTextNode(packId ? `Sealed Pack: ${packId}` : "Sealed Pack"));
    return badge;
  }

  async function runBundleImport(isDryRun) {
    if (!importedBundle) return;
    const selectedSet = importTree ? importTree.getSelectedKeys() : importSelectedKeys;
    // Sealed packs are atomic: send the verbatim signed bundle (incl. pack_manifest), never a re-filtered copy.
    const filteredImport = isSealedImport()
      ? importedBundle.sealed_raw
      : buildFilteredBundleFromKeys(importedBundle, selectedSet);
    importStatusMsg = isDryRun ? "Computing bundle dry-run plan..." : `Applying v2 ${importMode} import...`;
    renderHeaderStatus();
    try {
      const resp = await client.call("system/package/import_bundle", {
        bundle: filteredImport,
        import_mode: importMode,
        dry_run: isDryRun
      });
      const out = unwrapClientOrThrow(client, resp);
      if (!out || !out.counts) {
        throw new Error("Package import returned no counts");
      }
      if (isDryRun) {
        dryRunPreview = out;
        renderDryRunPreviewBox();
        importStatusMsg = formatPackageImportSummary(out, importMode, true).statusText;
        renderHeaderStatus();
        return;
      }
      dryRunPreview = null;
      renderDryRunPreviewBox();
      importStatusMsg = formatPackageImportSummary(out, importMode, false).statusText;
      showPortalToast(out.sealed_pack === true ? "Sealed pack applied." : "v2 bundle applied.");
      bus?.emit("workflow:catalog:refresh");
      bus?.emit("identity:updated", {});
      bus?.emit("ui_modules:updated");
      installedData = null;
      registryData = null;
      await refreshLiveCatalog();
    } catch (err) {
      const msg = err?.message || "Unknown import error";
      importStatusMsg = `Import error: ${msg}`;
      showPortalToast(msg, true);
      renderHeaderStatus();
    }
  }

  async function handleRegistryFetchAndPreview(pk) {
    const packId = String(pk?.pack_id || "").trim();
    if (!packId || registryFetchingPackId) return;
    registryFetchingPackId = packId;
    renderRegistryTabHost();
    try {
      const resp = await client.call("system/package/registry_fetch", { pack_id: packId });
      const out = unwrapClientOrThrow(client, resp);
      const norm = normalizeBundlePayload(out?.bundle);
      if (!norm) {
        throw new Error("Fetched registry bundle is not a valid FlockV v2 bundle.");
      }
      importedBundle = norm;
      importedFileName = `${packId}-v${out?.pack?.version || pk.version || "0"}.flock.json`;
      dryRunPreview = null;
      importItems = buildNavigatorItems(importedBundle, liveBundle);
      importSelectedKeys = new Set(importItems.map(i => i.key));
      importStatusMsg = `Fetched and SHA-256 verified ${importedFileName}. Running Dry-Run Preview...`;
      switchTab("bundles");
      renderImportControls();
      await runBundleImport(true);
    } catch (err) {
      const msg = err?.message || `Failed fetching pack ${packId}`;
      registryError = msg;
      showPortalToast(msg, true);
      renderRegistryTabHost();
    } finally {
      registryFetchingPackId = "";
      renderRegistryTabHost();
    }
  }

  function renderImportControls() {
    const wrap = container?.querySelector("#pkg-import-body");
    if (!wrap) return;
    if (isSealedImport()) importMode = "sync_scoped";
    const frag = document.createDocumentFragment();
    if (!importedBundle) {
      const empty = _pEl("div");
      empty.style.cssText = "flex:1 1 auto;display:flex;align-items:center;justify-content:center;padding:22px;color:var(--muted);font-size:0.76rem;text-align:center;background:var(--bg-canvas);border:1px dashed var(--border);border-radius:7px;";
      empty.appendChild(document.createTextNode("Load a v2 "));
      empty.appendChild(_pEl("code", "", ".flock.json"));
      empty.appendChild(document.createTextNode(" bundle ("));
      empty.appendChild(_pEl("code", "", 'bundle_version: "2.0"'));
      empty.appendChild(document.createTextNode("), Personal Artifact, or fetch from Pack Registry to inspect its hierarchy and preview or apply sync."));
      frag.appendChild(empty);
      wrap.replaceChildren(frag);
      return;
    }
    const scLabel = importedBundle.scope_mode === "domains"
      ? `domains: [${(importedBundle.domains || []).join(", ")}]`
      : "full_system";

    const topRow = _pEl("div");
    topRow.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;";
    const loadedSpan = _pEl("span");
    loadedSpan.style.cssText = "display:inline-flex;align-items:center;gap:5px;font-size:0.75rem;font-weight:700;color:var(--status-success);";
    loadedSpan.appendChild(createSvgIcon("file-text", { size: 13 }));
    loadedSpan.appendChild(document.createTextNode("Loaded: "));
    loadedSpan.appendChild(_pEl("code", "", importedFileName));
    topRow.appendChild(loadedSpan);
    topRow.appendChild(_pEl("span", "mod-badge stub", `v2 Scope: ${scLabel}`));
    const badgeSlot = _pEl("span");
    badgeSlot.id = "pkg-sealed-badge-slot";
    topRow.appendChild(badgeSlot);
    frag.appendChild(topRow);

    const treeHost = _pEl("div");
    treeHost.id = "pkg-import-tree-host";
    treeHost.style.cssText = "flex:1 1 auto;min-height:240px;display:flex;flex-direction:column;overflow:hidden;";
    frag.appendChild(treeHost);

    const dryBox = _pEl("pre");
    dryBox.id = "pkg-dryrun-box";
    dryBox.style.cssText = "display:none;margin:0;padding:8px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:6px;font-size:0.7rem;white-space:pre-wrap;max-height:130px;overflow-y:auto;color:var(--text);";
    frag.appendChild(dryBox);

    const actionRow = _pEl("div");
    actionRow.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:4px;flex-wrap:wrap;";
    const modeGroup = _pEl("div");
    modeGroup.style.cssText = "display:flex;align-items:center;gap:6px;";
    const modeLbl = _pEl("span", "", "Import Mode:");
    modeLbl.style.cssText = "font-size:0.72rem;color:var(--muted);";
    const modeSel = _pEl("select", "inp");
    modeSel.id = "pkg-import-mode";
    modeSel.style.cssText = "width:auto;height:26px;font-size:0.72rem;padding:2px 8px;";
    const optMerge = _pEl("option", "", "Merge (Upsert Code, Seed Missing Settings)");
    optMerge.value = "merge";
    optMerge.selected = importMode === "merge";
    const optSync = _pEl("option", "", "Scoped Sync (Upsert + Prune Removed Nodes in Scope)");
    optSync.value = "sync_scoped";
    optSync.selected = importMode === "sync_scoped";
    modeSel.appendChild(optMerge);
    modeSel.appendChild(optSync);
    modeGroup.appendChild(modeLbl);
    modeGroup.appendChild(modeSel);

    const btns = _pEl("div");
    btns.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;";
    btns.appendChild(_pIconBtn("search", "Dry-Run Preview", {
      id: "pkg-dryrun-import-btn",
      className: "btn btn-sm btn-ghost",
      handleClick: () => runBundleImport(true)
    }));
    btns.appendChild(_pIconBtn("upload", "Apply Bundle", {
      id: "pkg-exec-import-btn",
      className: "btn btn-sm",
      style: "background:var(--status-success);color:#ffffff;font-weight:700;",
      handleClick: () => runBundleImport(false)
    }));
    actionRow.appendChild(modeGroup);
    actionRow.appendChild(btns);
    frag.appendChild(actionRow);

    wrap.replaceChildren(frag);

    importTree = createTreeNavigator({
      selectable: true,
      defaultViewMode: "system",
      defaultExpanded: false,
      searchPlaceholder: "Filter loaded bundle by class, domain, or name...",
      showViewToggle: true,
      showDepsButton: false,
      onSelectionChange: (nextKeys) => {
        importSelectedKeys = nextKeys;
        dryRunPreview = null;
        renderDryRunPreviewBox();
      }
    });
    importTree.mount(treeHost);
    importTree.setItems(importItems, importSelectedKeys);
    renderDryRunPreviewBox();

    if (isSealedImport()) {
      importSelectedKeys = new Set(importItems.map(i => i.key));
      importTree.setSelectedKeys(importSelectedKeys);
      importTree.setSelectionLocked(true);
      badgeSlot.replaceChildren(buildSealedPackBadgeEl());
      modeSel.value = "sync_scoped";
      modeSel.disabled = true;
      modeSel.title = "Sealed packs always install via Scoped Sync (atomic, all-or-nothing).";
    }

    modeSel.addEventListener("change", (e) => {
      importMode = e.target.value;
      dryRunPreview = null;
      renderDryRunPreviewBox();
    });
  }

  function openPersonalArtifactPickerModal(bundleArtifacts) {
    let modal = document.getElementById("pkg-personal-art-modal");
    if (modal) modal.remove();
    modal = _pEl("div");
    modal.id = "pkg-personal-art-modal";
    modal.style.cssText = "position:fixed;inset:0;background:var(--bg-backdrop);z-index:10000;display:flex;align-items:center;justify-content:center;padding:16px;";

    const dialog = _pEl("div");
    dialog.style.cssText = "width:480px;max-width:95vw;max-height:80vh;background:var(--bg-panel);border:1px solid var(--border);border-radius:10px;padding:14px;display:flex;flex-direction:column;gap:10px;box-shadow:var(--shadow-lg);";
    const hdr = _pEl("div");
    hdr.style.cssText = "display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border);padding-bottom:8px;";
    const titleSpan = _pEl("span");
    titleSpan.style.cssText = "display:inline-flex;align-items:center;gap:6px;font-size:0.84rem;font-weight:700;color:var(--status-info);";
    titleSpan.appendChild(createSvgIcon("folder", { size: 14 }));
    titleSpan.appendChild(document.createTextNode("Select Bundle from Personal Artifacts"));
    const closeBtn = _pEl("button", "pnl-btn", "×");
    closeBtn.id = "pkg-art-modal-close";
    closeBtn.type = "button";
    hdr.appendChild(titleSpan);
    hdr.appendChild(closeBtn);
    dialog.appendChild(hdr);

    const list = _pEl("div");
    list.style.cssText = "display:flex;flex-direction:column;gap:5px;overflow-y:auto;max-height:55vh;";
    bundleArtifacts.forEach((a, idx) => {
      const rowBtn = _pEl("button", "pkg-art-pick-row");
      rowBtn.type = "button";
      rowBtn.dataset.idx = String(idx);
      rowBtn.style.cssText = "display:flex;justify-content:space-between;align-items:center;padding:8px 10px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:6px;color:var(--text);cursor:pointer;text-align:left;gap:8px;";

      const info = _pEl("div");
      info.style.cssText = "display:flex;flex-direction:column;gap:2px;min-width:0;";
      const nameRow = _pEl("span");
      nameRow.style.cssText = "display:inline-flex;align-items:center;gap:5px;font-size:0.78rem;font-weight:700;font-family:monospace;color:var(--text);";
      nameRow.appendChild(createSvgIcon("file-text", { size: 13 }));
      nameRow.appendChild(document.createTextNode(a.name || a.artifact_id || ""));
      const cpRow = _pEl("span", "", a.class_path || "");
      cpRow.style.cssText = "font-size:0.66rem;color:var(--muted);font-family:monospace;";
      info.appendChild(nameRow);
      info.appendChild(cpRow);

      const sz = _pEl("span", "mod-badge live", `${Math.max(1, Math.round(Number(a.size_bytes || 0) / 1024))} KB`);
      rowBtn.appendChild(info);
      rowBtn.appendChild(sz);

      rowBtn.addEventListener("click", async () => {
        const picked = bundleArtifacts[idx];
        modal.remove();
        if (!picked) return;
        let art = picked;
        let meta = (typeof art.metadata === "string") ? (() => { try { return JSON.parse(art.metadata); } catch (_) { return {}; } })() : (art.metadata || {});
        let rawText = meta.content || art.content || "";
        if (!rawText && art.artifact_id) {
          const hydrated = await fetchArtifact(client, art).catch(() => null);
          if (hydrated) {
            art = hydrated;
            meta = (typeof art.metadata === "string") ? (() => { try { return JSON.parse(art.metadata); } catch (_) { return {}; } })() : (art.metadata || {});
            rawText = meta.content || art.content || "";
          }
        }
        if (!rawText) {
          uiToast("Selected artifact has no text content.", "warn");
          return;
        }
        try {
          const parsed = JSON.parse(rawText);
          const norm = normalizeBundlePayload(parsed.bundle || parsed);
          if (!norm) {
            throw new Error("Expected v2 bundle with bundle_version='2.0' and nodes array.");
          }
          importedBundle = norm;
          importedFileName = art.name || art.artifact_id;
          dryRunPreview = null;
          importItems = buildNavigatorItems(importedBundle, liveBundle);
          importSelectedKeys = new Set(importItems.map(i => i.key));
          importStatusMsg = "";
          renderHeaderStatus();
          renderImportControls();
        } catch (err) {
          uiToast("Selected artifact is not a valid JSON bundle: " + err.message, "error");
        }
      });
      list.appendChild(rowBtn);
    });
    dialog.appendChild(list);
    modal.appendChild(dialog);
    document.body.appendChild(modal);
    closeBtn.addEventListener("click", () => modal.remove());
    modal.addEventListener("click", (ev) => { if (ev.target === modal) modal.remove(); });
  }

  function renderShell() {
    if (!container) return;
    if (client.role !== "admin") {
      const denied = _pEl("div");
      denied.style.cssText = "display:flex;align-items:center;gap:8px;padding:18px;color:var(--muted);font-size:0.82rem;";
      denied.appendChild(createSvgIcon("lock", { size: 15 }));
      denied.appendChild(document.createTextNode("Package & Sync Manager requires an "));
      denied.appendChild(_pEl("b", "", "admin"));
      denied.appendChild(document.createTextNode(" principal."));
      container.replaceChildren(denied);
      return;
    }

    const root = _pEl("div");
    root.style.cssText = "display:flex;flex-direction:column;height:100%;min-height:0;padding:0;gap:0;overflow-y:auto;";

    // Workspace-only sticky header
    const wsHdr = _pEl("div", "flock-sticky-hdr flock-ws-only-hdr");
    wsHdr.style.cssText = "margin:0;top:0;padding:10px 14px;background:var(--bg-panel);";
    const wsHdrInner = _pEl("div");
    const wsTitle = _pEl("div");
    wsTitle.style.cssText = "font-size:0.88rem;font-weight:700;display:flex;align-items:center;gap:6px;";
    wsTitle.appendChild(createSvgIcon("package", { size: 15 }));
    wsTitle.appendChild(document.createTextNode("Pack Manager"));
    const wsSub = _pEl("div");
    wsSub.style.cssText = "font-size:0.72rem;color:var(--muted);";
    wsSub.appendChild(document.createTextNode("Schema-complete deterministic bundles, installed sealed packs, read-only publisher trust, and static HTTPS registry."));
    wsHdrInner.appendChild(wsTitle);
    wsHdrInner.appendChild(wsSub);
    wsHdr.appendChild(wsHdrInner);
    root.appendChild(wsHdr);

    // Standardized flush 44px toolbar with 3-tab switcher
    const toolbar = _pEl("div", "flock-page-toolbar");
    toolbar.style.cssText = "gap:10px;flex-wrap:wrap;";
    const tabsWrap = _pEl("div", "pkg-tab-bar");
    tabsWrap.setAttribute("role", "tablist");
    tabsWrap.style.cssText = "display:flex;align-items:center;gap:4px;flex-wrap:wrap;";
    for (const [tabId, iconName, label] of [
      ["bundles", "package", "Bundles & Sync"],
      ["installed", "shield", "Installed Packs & Trust"],
      ["registry", "globe", "Pack Registry"]
    ]) {
      const tb = _pIconBtn(iconName, label, {
        id: `pkg-tab-btn-${tabId}`,
        className: "btn btn-sm btn-ghost pkg-tab-btn",
        style: "border:1px solid transparent;",
        handleClick: () => switchTab(tabId)
      });
      tb.dataset.tab = tabId;
      tb.setAttribute("role", "tab");
      tabsWrap.appendChild(tb);
    }
    toolbar.appendChild(tabsWrap);
    toolbar.appendChild(_pIconBtn("refresh-cw", "Refresh Inventory", {
      id: "pkg-refresh-btn",
      className: "btn btn-sm btn-ghost",
      handleClick: () => {
        if (activeTab === "installed") loadInstalledTrust();
        else if (activeTab === "registry") loadRegistryIndex();
        else refreshLiveCatalog();
      }
    }));
    root.appendChild(toolbar);

    // Tab 1 — Bundles & Sync
    const bundlesPane = _pEl("div");
    bundlesPane.id = "pkg-tab-bundles";
    bundlesPane.style.cssText = "display:flex;flex-direction:column;gap:12px;padding:12px;flex:1 1 auto;min-height:0;";

    const statusBanner = _pEl("div");
    statusBanner.id = "pkg-status-banner";
    statusBanner.style.cssText = "display:none;padding:8px 10px;background:var(--status-info-bg);border:1px solid var(--status-info);border-radius:6px;font-size:0.74rem;color:var(--status-info);";
    bundlesPane.appendChild(statusBanner);

    const grid = _pEl("div");
    grid.style.cssText = "display:grid;grid-template-columns:repeat(auto-fit, minmax(360px, 1fr));grid-auto-rows:minmax(0, 1fr);gap:12px;flex:1 1 auto;min-height:0;";

    // EXPORT PANE
    const expPane = _pEl("div");
    expPane.style.cssText = "padding:12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:9px;height:100%;min-height:360px;";
    const expHdr = _pEl("div");
    expHdr.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;";
    const expTitle = _pEl("span");
    expTitle.style.cssText = "font-size:0.8rem;font-weight:700;color:var(--status-info);display:inline-flex;align-items:center;gap:5px;";
    expTitle.appendChild(createSvgIcon("download", { size: 14 }));
    expTitle.appendChild(document.createTextNode("1. Compose & Export v2 Bundle"));
    const expCtrl = _pEl("div");
    expCtrl.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
    const scopeSel = _pEl("select", "inp");
    scopeSel.id = "pkg-scope-select";
    scopeSel.style.cssText = "width:auto;height:26px;font-size:0.72rem;padding:2px 8px;";
    const oFull = _pEl("option", "", "Full System");
    oFull.value = "full_system";
    oFull.selected = scopeMode === "full_system";
    const oDom = _pEl("option", "", "Selected Domains");
    oDom.value = "domains";
    oDom.selected = scopeMode === "domains";
    scopeSel.appendChild(oFull);
    scopeSel.appendChild(oDom);
    const incLbl = _pEl("label");
    incLbl.style.cssText = "display:flex;align-items:center;gap:4px;font-size:0.71rem;color:var(--muted);cursor:pointer;";
    const incChk = _pEl("input");
    incChk.type = "checkbox";
    incChk.id = "pkg-inc-settings";
    incChk.checked = includeSettings;
    incLbl.appendChild(incChk);
    incLbl.appendChild(document.createTextNode(" Include Settings"));
    expCtrl.appendChild(scopeSel);
    expCtrl.appendChild(incLbl);
    expHdr.appendChild(expTitle);
    expHdr.appendChild(expCtrl);
    expPane.appendChild(expHdr);

    const domWrap = _pEl("div");
    domWrap.id = "pkg-domains-wrap";
    domWrap.style.cssText = `display:${scopeMode === "domains" ? "flex" : "none"};gap:6px;align-items:center;`;
    const domInp = _pEl("input", "inp");
    domInp.id = "pkg-domains-inp";
    domInp.type = "text";
    domInp.placeholder = "Comma-separated domains (e.g. news,legislation)";
    domInp.value = scopeDomainsText;
    domInp.style.cssText = "flex:1;height:26px;font-size:0.72rem;";
    const domLoadBtn = _pEl("button", "btn btn-sm btn-ghost", "Load");
    domLoadBtn.id = "pkg-domains-load-btn";
    domLoadBtn.type = "button";
    domWrap.appendChild(domInp);
    domWrap.appendChild(domLoadBtn);
    expPane.appendChild(domWrap);

    const expTreeHost = _pEl("div");
    expTreeHost.id = "pkg-export-tree-host";
    expTreeHost.style.cssText = "flex:1 1 auto;min-height:240px;display:flex;flex-direction:column;overflow:hidden;";
    expPane.appendChild(expTreeHost);

    const expFtr = _pEl("div");
    expFtr.style.cssText = "display:flex;gap:8px;align-items:center;justify-content:flex-end;margin-top:4px;flex-wrap:wrap;";
    expFtr.appendChild(_pIconBtn("folder", "Save to Personal Artifacts", {
      id: "pkg-save-artifact-btn",
      className: "btn btn-sm btn-ghost",
      title: "Save bundle JSON directly into your Personal Artifacts"
    }));
    expFtr.appendChild(_pIconBtn("download", "Download .flock.json", {
      id: "pkg-download-btn",
      className: "btn btn-sm"
    }));
    expPane.appendChild(expFtr);

    // IMPORT PANE
    const impPane = _pEl("div");
    impPane.style.cssText = "padding:12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:9px;height:100%;min-height:360px;";
    const impTitle = _pEl("div");
    impTitle.style.cssText = "font-size:0.8rem;font-weight:700;color:var(--status-success);display:inline-flex;align-items:center;gap:5px;";
    impTitle.appendChild(createSvgIcon("upload", { size: 14 }));
    impTitle.appendChild(document.createTextNode("2. Preview & Apply v2 Bundle"));
    const impDesc = _pEl("div");
    impDesc.style.cssText = "font-size:0.72rem;color:var(--muted);";
    impDesc.appendChild(document.createTextNode("Executes "));
    impDesc.appendChild(_pEl("code", "", "system.package.import_bundle"));
    impDesc.appendChild(document.createTextNode(" atomically: parents-first code upsert, "));
    impDesc.appendChild(_pEl("code", "", "ON CONFLICT DO NOTHING"));
    impDesc.appendChild(document.createTextNode(" settings, and leaves-first scoped pruning."));
    const impActions = _pEl("div");
    impActions.style.cssText = "display:flex;gap:8px;align-items:center;flex-wrap:wrap;";
    const fileInput = _pEl("input");
    fileInput.type = "file";
    fileInput.id = "pkg-import-file";
    fileInput.accept = ".json,.flock.json";
    fileInput.style.display = "none";
    impActions.appendChild(fileInput);
    impActions.appendChild(_pIconBtn("upload", "Load .flock.json File", {
      id: "pkg-choose-file-btn",
      className: "btn btn-sm btn-ghost",
      handleClick: () => fileInput.click()
    }));
    impActions.appendChild(_pIconBtn("folder", "Load from Personal Artifacts", {
      id: "pkg-pick-artifact-btn",
      className: "btn btn-sm btn-ghost"
    }));
    const impBody = _pEl("div");
    impBody.id = "pkg-import-body";
    impBody.style.cssText = "display:flex;flex-direction:column;gap:8px;flex:1 1 auto;min-height:0;";

    impPane.appendChild(impTitle);
    impPane.appendChild(impDesc);
    impPane.appendChild(impActions);
    impPane.appendChild(impBody);

    grid.appendChild(expPane);
    grid.appendChild(impPane);
    bundlesPane.appendChild(grid);
    root.appendChild(bundlesPane);

    // Tab 2 — Installed Packs & Trust
    const installedPane = _pEl("div");
    installedPane.id = "pkg-tab-installed";
    installedPane.style.cssText = "display:none;flex-direction:column;flex:1 1 auto;min-height:0;";
    root.appendChild(installedPane);

    // Tab 3 — Pack Registry
    const registryPane = _pEl("div");
    registryPane.id = "pkg-tab-registry";
    registryPane.style.cssText = "display:none;flex-direction:column;flex:1 1 auto;min-height:0;";
    root.appendChild(registryPane);

    container.replaceChildren(root);

    exportTree = createTreeNavigator({
      selectable: true,
      defaultViewMode: "system",
      defaultExpanded: false,
      searchPlaceholder: "Filter by class path, domain, or name...",
      showViewToggle: true,
      showDepsButton: true,
      onResolveDeps: (curKeys) => autoResolveWorkflowDependencies(curKeys),
      onSelectionChange: (nextKeys) => {
        exportSelectedKeys = nextKeys;
      }
    });
    exportTree.mount(expTreeHost);
    exportTree.setItems(exportItems, exportSelectedKeys);

    renderImportControls();
    syncTabVisibility();

    scopeSel.addEventListener("change", (e) => {
      scopeMode = e.target.value;
      domWrap.style.display = scopeMode === "domains" ? "flex" : "none";
      if (scopeMode === "full_system") refreshLiveCatalog();
    });
    incChk.addEventListener("change", (e) => {
      includeSettings = Boolean(e.target.checked);
      refreshLiveCatalog();
    });
    domInp.addEventListener("input", (e) => {
      scopeDomainsText = e.target.value;
    });
    domLoadBtn.addEventListener("click", () => refreshLiveCatalog());

    container.querySelector("#pkg-download-btn")?.addEventListener("click", () => {
      const activeKeys = exportTree ? exportTree.getSelectedKeys() : exportSelectedKeys;
      const bundleObj = buildFilteredBundleFromKeys(liveBundle, activeKeys);
      if (!bundleObj) return;
      const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 16);
      const fname = `flockv_${scopeMode}_${stamp}.flock.json`;
      const blob = new Blob([JSON.stringify(bundleObj, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = _pEl("a");
      a.href = url;
      a.download = fname;
      a.click();
      URL.revokeObjectURL(url);
    });

    container.querySelector("#pkg-save-artifact-btn")?.addEventListener("click", async () => {
      const activeKeys = exportTree ? exportTree.getSelectedKeys() : exportSelectedKeys;
      const bundleObj = buildFilteredBundleFromKeys(liveBundle, activeKeys);
      if (!bundleObj) return;
      const stamp = new Date().toISOString().slice(0, 10);
      const defaultName = `flockv_${scopeMode}_${stamp}.flock.json`;
      const title = await uiPrompt({
        title: "Save Bundle to Personal Artifacts",
        message: "Enter artifact filename:",
        defaultValue: defaultName,
        confirmLabel: "Save"
      });
      if (!title || !title.trim()) return;
      try {
        const resp = await client.call("room/artifact/save", {
          artifact_id: "",
          owner_type: "principal",
          owner_id: client.principalId || "",
          class_path: `system.package.${scopeMode}`,
          name: title.trim(),
          artifact_kind: "document",
          storage_uri: "inline://bundle",
          mime_type: "application/json",
          content: JSON.stringify(bundleObj, null, 2),
          tags: `backup,flock_bundle,v2,${scopeMode}`,
          description: `FlockV v2 ${scopeMode} bundle (${new Date().toISOString().slice(0, 10)})`
        });
        unwrapClientOrThrow(client, resp);
        importStatusMsg = `Saved ${title.trim()} to your Personal Artifacts.`;
        showPortalToast(`Saved ${title.trim()} to Personal Artifacts`);
        bus?.emit("artifacts:updated");
        renderHeaderStatus();
      } catch (err) {
        showPortalToast(err?.message || "Failed saving bundle to Personal Artifacts", true);
      }
    });

    fileInput.addEventListener("change", (e) => {
      const f = e.target.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const parsed = JSON.parse(String(reader.result || "{}"));
          const norm = normalizeBundlePayload(parsed.bundle || parsed);
          if (!norm) {
            throw new Error("Expected v2 bundle with bundle_version='2.0' and nodes array.");
          }
          importedBundle = norm;
          importedFileName = f.name;
          dryRunPreview = null;
          importItems = buildNavigatorItems(importedBundle, liveBundle);
          importSelectedKeys = new Set(importItems.map(i => i.key));
          importStatusMsg = "";
          renderHeaderStatus();
          renderImportControls();
        } catch (err) {
          uiToast("Invalid JSON bundle file: " + err.message, "error");
        }
      };
      reader.readAsText(f);
    });

    container.querySelector("#pkg-pick-artifact-btn")?.addEventListener("click", async () => {
      const resp = await client.call("room/artifact/list", {});
      const out = unwrapClientOrThrow(client, resp) || {};
      const personal = Array.isArray(out.personal_artifacts) ? out.personal_artifacts : [];
      const bundleArtifacts = personal.filter(a => {
        const name = (a.name || a.artifact_id || "").toLowerCase();
        const cp = (a.class_path || "").toLowerCase();
        return name.endsWith(".flock.json") || name.endsWith(".json") || cp.startsWith("system.package");
      });
      if (!bundleArtifacts.length) {
        uiToast("No bundle artifacts (.flock.json, .json, or system.package.*) found in your Personal Artifacts.", "warn");
        return;
      }
      openPersonalArtifactPickerModal(bundleArtifacts);
    });

    // Enable Drag-and-Drop of local .flock.json files OR File Explorer artifact rows onto the Import pane
    impPane.addEventListener("dragover", (e) => {
      e.preventDefault();
      impPane.style.borderColor = "var(--status-success)";
      impPane.style.background = "var(--status-success-bg)";
    });
    impPane.addEventListener("dragleave", () => {
      impPane.style.borderColor = "var(--border)";
      impPane.style.background = "var(--bg-surface)";
    });
    impPane.addEventListener("drop", async (e) => {
      e.preventDefault();
      impPane.style.borderColor = "var(--border)";
      impPane.style.background = "var(--bg-surface)";

      let flockArtJson = e.dataTransfer?.getData("application/x-flock-artifact");
      if (!flockArtJson) {
        const plainText = e.dataTransfer?.getData("text/plain");
        if (plainText && (plainText.includes("__flock_artifact") || plainText.includes("artifact_id") || plainText.includes("class_path") || plainText.startsWith("{"))) {
          try {
            const testParsed = JSON.parse(plainText);
            if (testParsed && (testParsed.__flock_artifact || testParsed.artifact_id || testParsed.content || testParsed.bundle || testParsed.nodes)) {
              flockArtJson = plainText;
            }
          } catch (_) {}
        }
      }
      if (flockArtJson) {
        try {
          const art = JSON.parse(flockArtJson);
          let rawText = art.content || (art.metadata && art.metadata.content) || (art.bundle || art.nodes ? flockArtJson : "");
          if (!rawText && art.artifact_id) {
            const hydrated = await fetchArtifact(client, art).catch(() => null);
            rawText = hydrated?.metadata?.content || hydrated?.content || "";
          }
          if (!rawText) {
            uiToast("Dropped artifact has no bundle content.", "warn");
            return;
          }
          const parsed = typeof rawText === "string" ? JSON.parse(rawText) : rawText;
          const norm = normalizeBundlePayload(parsed.bundle || parsed);
          if (!norm) {
            throw new Error("Expected v2 bundle with bundle_version='2.0' and nodes array.");
          }
          importedBundle = norm;
          importedFileName = art.name || art.title || art.artifact_id || "artifact.flock.json";
          dryRunPreview = null;
          importItems = buildNavigatorItems(importedBundle, liveBundle);
          importSelectedKeys = new Set(importItems.map(i => i.key));
          importStatusMsg = "";
          renderHeaderStatus();
          renderImportControls();
          return;
        } catch (err) {
          uiToast("Dropped artifact is not a valid FlockV JSON v2 bundle: " + err.message, "error");
          return;
        }
      }

      const f = e.dataTransfer?.files?.[0];
      if (f) {
        const reader = new FileReader();
        reader.onload = () => {
          try {
            const parsed = JSON.parse(String(reader.result || "{}"));
            const norm = normalizeBundlePayload(parsed.bundle || parsed);
            if (!norm) {
              throw new Error("Expected v2 bundle with bundle_version='2.0' and nodes array.");
            }
            importedBundle = norm;
            importedFileName = f.name;
            dryRunPreview = null;
            importItems = buildNavigatorItems(importedBundle, liveBundle);
            importSelectedKeys = new Set(importItems.map(i => i.key));
            importStatusMsg = "";
            renderHeaderStatus();
            renderImportControls();
          } catch (err) {
            uiToast("Dropped file is not a valid JSON bundle: " + err.message, "error");
          }
        };
        reader.readAsText(f);
      }
    });
  }

  return {
    mount(el) {
      container = el;
      renderShell();
      if (bus?.on) {
        offOpenTab = bus.on("packages:open_tab", (tabId) => {
          if (tabId === "installed" || tabId === "registry" || tabId === "bundles") {
            switchTab(tabId);
          }
        });
      }
      refreshLiveCatalog();
    },
    unmount() {
      if (typeof offOpenTab === "function") {
        offOpenTab();
        offOpenTab = null;
      }
      document.getElementById("pkg-personal-art-modal")?.remove();
      document.getElementById("pkg-license-activate-backdrop")?.remove();
      exportTree = null;
      importTree = null;
      container = null;
    }
  };
}

// ─────────────────────────────────────────────────────────────────────────────
// 7. Global Top Shell Search Controller (Tracker ID #20)
//    Debounced execution of system.discovery.search with reactive entity routing
// ─────────────────────────────────────────────────────────────────────────────
export function initGlobalShellSearch({
  client,
  bus,
  wsManager,
  inputEl = document.getElementById("global-shell-search-inp"),
  resultsEl = document.getElementById("global-shell-search-results")
} = {}) {
  if (!inputEl || !resultsEl) return null;

  let debounceTimer = null;
  let searchSeq = 0;
  let currentMatches = [];
  let highlightedIndex = -1;

  function extractSearchResults(resp, clientRef) {
    if (!resp) return [];
    if (Array.isArray(resp.declarative_output)) return resp.declarative_output;
    const unwrapped = (typeof clientRef?.unwrapResult === "function") ? clientRef.unwrapResult(resp) : (resp.result || resp);
    if (Array.isArray(unwrapped)) return unwrapped;
    if (Array.isArray(unwrapped?.matches)) return unwrapped.matches;
    if (Array.isArray(unwrapped?.results?.matches)) return unwrapped.results.matches;
    if (Array.isArray(resp?.result?.results?.matches)) return resp.result.results.matches;
    if (Array.isArray(resp?.result?.matches)) return resp.result.matches;
    return [];
  }

  function getKindInfo(match) {
    const kind = String(match.kind || match.entity_type || match.scope || "").toLowerCase();
    if (kind.includes("workflow")) {
      return {
        category: "workflow",
        badgeText: `${iconSpanHtml("zap", { size: 11 })} WORKFLOW`,
        badgeStyle: "background:var(--accent-soft);border:1px solid var(--accent);color:var(--accent-text);",
        groupOrder: 1,
        groupLabel: "Workflows & Macros"
      };
    }
    if (kind.includes("room")) {
      return {
        category: "room",
        badgeText: `${iconSpanHtml("message-square", { size: 11 })} ROOM`,
        badgeStyle: "background:var(--status-success-bg);border:1px solid var(--status-success);color:var(--status-success);",
        groupOrder: 2,
        groupLabel: "Rooms & Channels"
      };
    }
    if (kind.includes("artifact")) {
      return {
        category: "artifact",
        badgeText: `${iconSpanHtml("package", { size: 11 })} ARTIFACT`,
        badgeStyle: "background:var(--status-danger-bg);border:1px solid #ec4899;color:#f472b6;",
        groupOrder: 3,
        groupLabel: "Artifacts & Files"
      };
    }
    if (kind.includes("ident") || kind.includes("persona") || kind.includes("user")) {
      return {
        category: "identity",
        badgeText: `${iconSpanHtml("user", { size: 11 })} IDENTITY`,
        badgeStyle: "background:var(--status-warn-bg);border:1px solid var(--status-warn);color:var(--status-warn);",
        groupOrder: 4,
        groupLabel: "Identities & Personas"
      };
    }
    if (kind.includes("domain")) {
      return {
        category: "domain",
        badgeText: `${iconSpanHtml("globe", { size: 11 })} DOMAIN`,
        badgeStyle: "background:var(--status-info-bg);border:1px solid var(--status-info);color:var(--status-info);",
        groupOrder: 5,
        groupLabel: "Domains"
      };
    }
    if (kind.includes("substrate")) {
      return {
        category: "substrate",
        badgeText: `${iconSpanHtml("server", { size: 11 })} SUBSTRATE`,
        badgeStyle: "background:var(--status-purple-bg);border:1px solid var(--status-purple);color:var(--status-purple);",
        groupOrder: 6,
        groupLabel: "Substrates"
      };
    }
    if (kind.includes("skill")) {
      return {
        category: "skill",
        badgeText: `${iconSpanHtml("book-open", { size: 11 })} SKILL`,
        badgeStyle: "background:var(--status-warn-bg);border:1px solid var(--status-warn);color:var(--status-warn);",
        groupOrder: 7,
        groupLabel: "Cognitive Skills"
      };
    }
    if (kind.includes("role")) {
      return {
        category: "role",
        badgeText: `${iconSpanHtml("key", { size: 11 })} ROLE`,
        badgeStyle: "background:var(--status-danger-bg);border:1px solid var(--status-danger);color:var(--status-danger);",
        groupOrder: 8,
        groupLabel: "Roles & Permissions"
      };
    }
    if (kind.includes("profile")) {
      return {
        category: "profile",
        badgeText: `${iconSpanHtml("sliders", { size: 11 })} PROFILE`,
        badgeStyle: "background:var(--accent-soft);border:1px solid var(--accent);color:var(--accent-text);",
        groupOrder: 9,
        groupLabel: "Profiles"
      };
    }
    if (kind.includes("ui") || kind.includes("module")) {
      return {
        category: "ui_module",
        badgeText: `${iconSpanHtml("layout-grid", { size: 11 })} MODULE`,
        badgeStyle: "background:var(--status-purple-bg);border:1px solid var(--status-purple);color:var(--status-purple);",
        groupOrder: 10,
        groupLabel: "UI Modules"
      };
    }
    return {
      category: "class",
      badgeText: `${iconSpanHtml("layers", { size: 11 })} CLASS`,
      badgeStyle: "background:var(--bg-subtle);border:1px solid var(--muted);color:var(--text-secondary);",
      groupOrder: 11,
      groupLabel: "Catalog & Classes"
    };
  }

  function navigateToEntity(match) {
    if (!match) return;
    if (wsManager && typeof wsManager.navigateToSearchMatch === "function") {
      return wsManager.navigateToSearchMatch(match);
    }
    const kind = String(match.kind || match.entity_type || match.scope || "").toLowerCase();
    const targetId = match.class_path || match.identifier || match.node_id || "";
    const roomId = match.identifier || match.node_id || match.room_id || match.class_path || "";
    const label = match.title || match.display_name || match.name || targetId;

    const switchToTab = (matcher, fallbackPreset) => {
      if (!wsManager) return;
      const activeWs = wsManager.getActiveWorkspace();
      if (activeWs && matcher(activeWs)) return;

      const targetWs = wsManager.workspaces?.find(matcher);
      if (targetWs) {
        wsManager.activeWorkspaceId = targetWs.id;
        wsManager.saveWorkspaces();
        wsManager.renderAll();
        bus?.emit("workspace:switched", wsManager.getWorkspaceContext());
      } else if (fallbackPreset && typeof wsManager.createWorkspaceFromPreset === "function") {
        wsManager.createWorkspaceFromPreset(fallbackPreset);
      }
    };

    if (kind.includes("workflow")) {
      switchToTab(
        w => w.panels?.some(p => p.class_path?.startsWith("ui.workflow.")) || (w.name || "").toLowerCase().includes("workflow"),
        "workflow_studio"
      );
      bus?.setState("pendingWorkflowSelect", targetId);
      const dispatchSelect = () => {
        bus?.emit("workflow:select_by_id", { workflowIdOrPath: targetId, preserveTrace: false });
        bus?.emit("workflow:select_by_id", targetId);
      };
      dispatchSelect();
      setTimeout(dispatchSelect, 150);
      return;
    }

    if (kind.includes("room")) {
      switchToTab(
        w => w.panels?.some(p => p.class_path?.startsWith("ui.room.")) || (w.name || "").toLowerCase().includes("room") || (w.name || "").toLowerCase().includes("chat"),
        "rooms_collab"
      );
      const dispatchRoom = () => {
        bus?.setState("activeRoomId", roomId);
        bus?.emit("state:activeRoomId", roomId);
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
        switchToTab(
          w => w.panels?.some(p => p.class_path?.startsWith("ui.room.")) || (w.name || "").toLowerCase().includes("room") || (w.name || "").toLowerCase().includes("chat"),
          "rooms_collab"
        );
        bus?.setState("activeRoomId", targetRoomId);
        bus?.emit("state:activeRoomId", targetRoomId);
        bus?.setState("pendingArtifactSelect", { artifactId, roomId: targetRoomId });
        const dispatchArt = () => {
          bus?.emit("artifact:select_by_id", { artifactId, roomId: targetRoomId });
        };
        dispatchArt();
        setTimeout(dispatchArt, 150);
        return;
      }
      if (scopeStr.startsWith("user:") || scopeStr.startsWith("principal:")) {
        switchToTab(
          w => w.panels?.some(p => p.class_path === "ui.system.file_explorer") || (w.name || "").toLowerCase().includes("file") || (w.name || "").toLowerCase().includes("storage"),
          null
        );
        bus?.setState("pendingArtifactSelect", { artifactId, scope: scopeStr });
        const dispatchPersonal = () => {
          bus?.emit("artifact:select_by_id", { artifactId, scope: scopeStr });
        };
        dispatchPersonal();
        setTimeout(dispatchPersonal, 150);
        return;
      }
      // Fallback artifact
      switchToTab(
        w => w.panels?.some(p => p.class_path?.startsWith("ui.room.")) || (w.name || "").toLowerCase().includes("room") || (w.name || "").toLowerCase().includes("chat"),
        "rooms_collab"
      );
      bus?.setState("pendingArtifactSelect", { artifactId });
      const dispatchGeneric = () => {
        bus?.emit("artifact:select_by_id", { artifactId });
      };
      dispatchGeneric();
      setTimeout(dispatchGeneric, 150);
      return;
    }

    if (kind.includes("ident") || kind.includes("persona") || kind.includes("user")) {
      switchToTab(
        w => w.panels?.some(p => p.class_path?.startsWith("ui.identity.")) || (w.name || "").toLowerCase().includes("identity") || (w.name || "").toLowerCase().includes("role"),
        "identity_cbac"
      );
      const principalId = match.identifier || String(match.class_path || "").split(".").pop() || "";
      bus?.setState("pendingIdentitySelect", principalId);
      const dispatchIdent = () => {
        bus?.emit("identity:select_by_id", principalId);
      };
      dispatchIdent();
      setTimeout(dispatchIdent, 150);
      return;
    }

    // Default: Structural Class Nodes (domain, substrate, instance, class, ui_module, role, skill, profile, entity)
    switchToTab(
      w => w.panels?.some(p => p.class_path === "ui.system.class_explorer" || p.class_path === "ui.system.topology") || (w.name || "").toLowerCase().includes("system") || (w.name || "").toLowerCase().includes("topology") || (w.name || "").toLowerCase().includes("class"),
      "system_ops"
    );
    if (wsManager && !wsManager.getActiveWorkspace()?.panels?.some(p => p.class_path === "ui.system.class_explorer")) {
      if (typeof wsManager.addPanelToActiveWorkspace === "function") {
        wsManager.addPanelToActiveWorkspace("ui.system.class_explorer", "left");
      }
    }
    const classTarget = match.class_path || match.identifier || targetId;
    bus?.setState("pendingClassSelect", classTarget);
    const dispatchClass = () => {
      bus?.emit("class_explorer:select", classTarget);
      bus?.emit("class_node:selected", match);
    };
    dispatchClass();
    setTimeout(dispatchClass, 150);
  }

  function renderResults(matches, query) {
    currentMatches = matches || [];
    highlightedIndex = -1;

    if (!currentMatches.length) {
      resultsEl.innerHTML = `
        <div style="padding:14px 16px;text-align:center;color:var(--muted);font-size:0.78rem;">
          No matching entities found for "<strong style="color:var(--text);">${escapeHtml(query)}</strong>"
        </div>
      `;
      resultsEl.style.display = "block";
      return;
    }

    // Group matches
    const groups = {};
    for (const match of currentMatches) {
      const info = getKindInfo(match);
      if (!groups[info.category]) {
        groups[info.category] = { label: info.groupLabel, order: info.groupOrder, items: [] };
      }
      groups[info.category].items.push({ match, info });
    }

    const sortedCats = Object.keys(groups).sort((a, b) => groups[a].order - groups[b].order);

    let html = `<div style="padding:4px 0;">`;
    let flatIndex = 0;
    for (const cat of sortedCats) {
      const group = groups[cat];
      html += `
        <div style="padding:6px 12px 3px;font-size:0.66rem;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:0.06em;background:var(--bg-hover);border-bottom:1px solid var(--bg-hover);border-top:1px solid var(--bg-hover);">
          ${escapeHtml(group.label)} (${group.items.length})
        </div>
      `;
      for (const { match, info } of group.items) {
        const targetId = match.class_path || match.identifier || match.node_id || "";
        const label = match.title || match.display_name || match.name || targetId;
        const desc = match.description || match.biography || "";
        const tierBadge = match.tier ? `<span style="font-size:0.62rem;padding:1px 5px;border-radius:3px;background:var(--accent-soft);border:1px solid var(--accent-border);color:var(--accent-text);margin-left:4px;">${escapeHtml(match.tier)}</span>` : "";

        html += `
          <div class="search-result-item" data-flat-idx="${flatIndex}" data-id="${escapeHtml(targetId)}" style="padding:8px 12px;border-bottom:1px solid var(--bg-hover);cursor:pointer;display:flex;flex-direction:column;gap:2px;transition:background 0.12s ease;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
              <div style="display:flex;align-items:center;gap:6px;min-width:0;">
                <span style="font-weight:600;font-size:0.78rem;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
                  ${escapeHtml(label)}
                </span>
                ${tierBadge}
              </div>
              <span style="font-size:0.63rem;padding:1px 6px;border-radius:4px;font-family:monospace;white-space:nowrap;${info.badgeStyle}">
                ${info.badgeText}
              </span>
            </div>
            <div style="display:flex;align-items:center;gap:6px;font-size:0.68rem;font-family:monospace;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
              <span>${escapeHtml(targetId)}</span>
              ${match.scope ? `<span style="opacity:0.6;">• ${escapeHtml(match.scope)}</span>` : ""}
            </div>
            ${desc ? `<div style="font-size:0.71rem;color:var(--muted);line-height:1.3;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:1px;">${escapeHtml(desc)}</div>` : ""}
          </div>
        `;
        flatIndex++;
      }
    }
    html += `</div>`;

    resultsEl.innerHTML = html;
    hydrateSvgIcons(resultsEl);
    resultsEl.style.display = "block";

    const itemEls = resultsEl.querySelectorAll(".search-result-item");
    itemEls.forEach((el, idx) => {
      el.addEventListener("mouseenter", () => {
        highlightedIndex = idx;
        updateItemHighlights();
      });
      el.addEventListener("click", () => {
        const id = el.dataset.id;
        const m = currentMatches.find(item => (item.class_path || item.identifier || item.node_id) === id) || currentMatches[idx];
        resultsEl.style.display = "none";
        navigateToEntity(m);
      });
    });
  }

  function updateItemHighlights() {
    const itemEls = resultsEl.querySelectorAll(".search-result-item");
    itemEls.forEach((el, idx) => {
      if (idx === highlightedIndex) {
        el.style.background = "var(--accent-soft)";
        el.scrollIntoView({ block: "nearest" });
      } else {
        el.style.background = "transparent";
      }
    });
  }

  inputEl.addEventListener("keydown", (e) => {
    const itemEls = resultsEl.querySelectorAll(".search-result-item");
    if (e.key === "ArrowDown") {
      if (resultsEl.style.display === "none") return;
      e.preventDefault();
      if (itemEls.length > 0) {
        highlightedIndex = (highlightedIndex + 1) % itemEls.length;
        updateItemHighlights();
      }
    } else if (e.key === "ArrowUp") {
      if (resultsEl.style.display === "none") return;
      e.preventDefault();
      if (itemEls.length > 0) {
        highlightedIndex = (highlightedIndex - 1 + itemEls.length) % itemEls.length;
        updateItemHighlights();
      }
    } else if (e.key === "Enter") {
      if (resultsEl.style.display !== "none" && highlightedIndex >= 0 && itemEls[highlightedIndex]) {
        e.preventDefault();
        itemEls[highlightedIndex].click();
      }
    } else if (e.key === "Escape") {
      resultsEl.style.display = "none";
      inputEl.blur();
    }
  });

  inputEl.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    const q = inputEl.value.trim();
    if (!q) {
      resultsEl.style.display = "none";
      resultsEl.innerHTML = "";
      currentMatches = [];
      highlightedIndex = -1;
      return;
    }
    resultsEl.style.display = "block";
    resultsEl.innerHTML = `
      <div style="padding:14px;text-align:center;color:var(--muted);font-size:0.75rem;">
        <span style="display:inline-block;animation:spin 1s linear infinite;">⏳</span> Searching for "${escapeHtml(q)}"...
      </div>
    `;
    debounceTimer = setTimeout(async () => {
      const currentSeq = ++searchSeq;
      if (client.principalId === "guest" || client.role === "guest") {
        resultsEl.innerHTML = `
          <div style="padding:10px 12px;color:var(--muted);font-size:0.75rem;">
            🔒 Link your device / sign in as a member to use global search.
          </div>
        `;
        return;
      }
      try {
        const resp = await client.call("system/discovery/search", { query: q });
        if (currentSeq !== searchSeq) return;
        if (!resp || resp.status !== "ok") {
          resultsEl.innerHTML = `
            <div style="padding:10px 12px;color:var(--status-danger);font-size:0.75rem;">
              ⚠️ Search failed: ${escapeHtml((resp && resp.error) || "Unknown error")}
            </div>
          `;
          return;
        }
        const matches = extractSearchResults(resp, client);
        renderResults(matches, q);
      } catch (err) {
        if (currentSeq !== searchSeq) return;
        resultsEl.innerHTML = `
          <div style="padding:10px 12px;color:var(--status-danger);font-size:0.75rem;">
            ⚠️ ${escapeHtml(err.message || String(err))}
          </div>
        `;
      }
    }, 220);
  });

  inputEl.addEventListener("focus", () => {
    if (inputEl.value.trim() && resultsEl.innerHTML) {
      resultsEl.style.display = "block";
    }
  });

  const onGlobalKeydown = (e) => {
    if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K")) {
      e.preventDefault();
      inputEl.focus();
      inputEl.select();
      if (inputEl.value.trim() && resultsEl.innerHTML) {
        resultsEl.style.display = "block";
      }
    } else if (e.key === "Escape") {
      if (resultsEl.style.display !== "none") {
        resultsEl.style.display = "none";
        inputEl.blur();
      }
    }
  };
  window.addEventListener("keydown", onGlobalKeydown);

  const onDocClick = (e) => {
    if (!e.target.closest(".shell-search-cluster, .ent-topbar-search")) {
      resultsEl.style.display = "none";
    }
  };
  document.addEventListener("click", onDocClick);

  return {
    destroy() {
      window.removeEventListener("keydown", onGlobalKeydown);
      document.removeEventListener("click", onDocClick);
    }
  };
}

