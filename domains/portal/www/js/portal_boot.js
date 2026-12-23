// SPDX-License-Identifier: Apache-2.0
// FlockV Portal Bootstrap (externalized for strict CSP: script-src 'self')

import {
  EdgeClient,
  FlockCrypto,
  recordClientError,
  renderPairingCodeActions,
  showPortalToast,
  unwrapAvatarIcon,
  unwrapClientOrThrow
} from "./crypto_edge.js?v=1796500059";
import { EventBus, WorkspaceManager } from "./workspace_manager.js?v=1796500059";
import { registerAllPortalModules } from "./module_registry.js?v=1796500059";
import { uiAlert, uiConfirm } from "./ui_chrome.js?v=1796500059";
import {
  initGlobalShellSearch,
  initRoomStreamWebSocket,
  refreshPendingApprovals
} from "./modules/core_rooms_admin.js?v=1796500059";
import { buildTokenQuotaMeterNode } from "./modules/group_c_identity_cognition.js?v=1796500059";
import {
  initTrackerReportModal,
  openTrackerReportModal
} from "./modules/tracker_board.js?v=1796500059";

const client = new EdgeClient();
const bus = new EventBus();
const wsManager = new WorkspaceManager({
  client,
  bus,
  rootEl: document.getElementById("ws-root"),
  tabBarEl: document.getElementById("ws-tab-bar"),
  moduleMenuEl: document.getElementById("add-module-drawer"),
  mobileNavEl: document.getElementById("mobile-nav-bar")
});

initGlobalShellSearch({
  client,
  bus,
  wsManager,
  inputEl: document.getElementById("global-shell-search-inp"),
  resultsEl: document.getElementById("global-shell-search-results")
});

registerAllPortalModules(wsManager);

bus.on("ui_modules:updated", () => wsManager.renderAddModuleMenu());
bus.on("identity:updated", async (ident) => {
  if (!ident || !ident.principal_id || ident.principal_id === client.principalId) {
    await client.bootstrapWorkspace();
    updateIdentityPill();
    refreshSystemMode();
    bus.emit("identity:self:updated");
  }
});

const MODE_SOURCE_LABELS = {
  manual_override: "Manual",
  auto_schedule: "Auto",
  yielded_interactive: "Yielded",
  baseline: "Auto"
};
let _latestModeStatus = null;
let _modeRefreshTimer = null;

function renderModePopover() {
  const pop = document.getElementById("system-mode-popover");
  if (!pop) return;
  if (client.role !== "admin" || !_latestModeStatus) {
    pop.style.display = "none";
    pop.replaceChildren();
    return;
  }
  const st = _latestModeStatus;
  const modes = Array.isArray(st.available_modes) ? st.available_modes : [];
  const ov = st.override && typeof st.override === "object" ? st.override : {};
  const isManual = Boolean(ov.is_active && ov.mode);
  const expText = ov.expires_at
    ? `Expires ${new Date(Number(ov.expires_at) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
    : (isManual ? "Indefinite override" : (st.auto_enabled ? `Auto schedule (${st.timezone || ""})` : "Auto scheduling disabled"));

  const mkEl = (tag, styleText, text) => {
    const node = document.createElement(tag);
    if (styleText) node.style.cssText = styleText;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };

  const hdr = mkEl("div", "display:flex;align-items:center;justify-content:space-between;gap:6px;border-bottom:1px solid var(--border);padding-bottom:6px;");
  hdr.appendChild(mkEl("strong", "font-size:0.78rem;", "Operating Mode"));
  hdr.appendChild(mkEl("span", "font-size:0.68rem;color:var(--muted);font-family:monospace;", st.local_time || ""));

  const infoWrap = mkEl("div", "font-size:0.72rem;color:var(--muted);line-height:1.3;");
  const activeLine = document.createElement("div");
  activeLine.appendChild(document.createTextNode("Active: "));
  activeLine.appendChild(mkEl("strong", "color:var(--text);", `${st.icon || "🎛️"} ${st.label || st.active_mode || "Cruise"}`));
  activeLine.appendChild(document.createTextNode(` (${st.source || "baseline"})`));
  infoWrap.appendChild(activeLine);
  infoWrap.appendChild(mkEl("div", "", expText));
  const ovCount = Array.isArray(st.overrides) ? st.overrides.length : 0;
  if (ovCount > 0) {
    infoWrap.appendChild(mkEl("div", "font-size:0.68rem;color:var(--muted);", `${ovCount} relational override${ovCount === 1 ? "" : "s"} active`));
  }

  const ttlLabel = mkEl("label", "font-size:0.72rem;display:flex;align-items:center;justify-content:space-between;gap:6px;color:var(--muted);");
  ttlLabel.appendChild(mkEl("span", "", "Override Duration"));
  const ttlSelect = document.createElement("select");
  ttlSelect.id = "sm-ttl-select";
  ttlSelect.style.cssText = "width:auto;padding:3px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.72rem;";
  const ttlOptions = [
    ["0", "Indefinite", false],
    ["60", "1 hour", true],
    ["120", "2 hours", false],
    ["240", "4 hours", false],
    ["480", "8 hours", false]
  ];
  for (const [val, labelText, isDefault] of ttlOptions) {
    const opt = document.createElement("option");
    opt.value = val;
    opt.textContent = labelText;
    if (isDefault) opt.selected = true;
    ttlSelect.appendChild(opt);
  }
  ttlLabel.appendChild(ttlSelect);

  const btnCol = mkEl("div", "display:flex;flex-direction:column;gap:4px;");
  for (const m of modes) {
    const slug = String(m.slug || "").trim();
    if (!slug) continue;
    const isCurrent = st.active_mode === slug;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `btn btn-sm ${isCurrent ? "" : "btn-ghost"} sm-pick-mode`;
    btn.dataset.mode = slug;
    btn.style.cssText = "justify-content:flex-start;text-align:left;font-size:0.74rem;padding:4px 8px;";
    btn.textContent = `${m.icon || "🎛️"} ${m.label || slug}${isCurrent ? " ✓" : ""}`;
    btnCol.appendChild(btn);
  }

  const autoBtn = document.createElement("button");
  autoBtn.type = "button";
  autoBtn.className = "btn btn-sm btn-ghost sm-pick-mode";
  autoBtn.dataset.mode = "auto";
  autoBtn.style.cssText = "justify-content:flex-start;text-align:left;font-size:0.74rem;padding:4px 8px;border-top:1px solid var(--border);margin-top:2px;";
  autoBtn.textContent = "🔄 Auto (Clear Override)";
  btnCol.appendChild(autoBtn);

  pop.replaceChildren(hdr, infoWrap, ttlLabel, btnCol);
}

function renderModePill(st) {
  const wrap = document.getElementById("system-mode-wrap");
  const pill = document.getElementById("system-mode-pill");
  const pop = document.getElementById("system-mode-popover");
  if (!wrap || !pill) return;
  if (!client.role || client.role === "guest" || !st) {
    wrap.style.display = "none";
    if (pop) pop.style.display = "none";
    return;
  }
  _latestModeStatus = st;
  wrap.style.display = "";
  const icon = st.icon || "✈️";
  const label = st.label || st.active_mode || "Cruise";
  const srcTag = MODE_SOURCE_LABELS[st.source] || st.source || "Auto";
  pill.textContent = `${icon} ${label} • ${srcTag}`;
  const isAfterburner = st.active_mode === "afterburner" || st.active_mode === "sleep";
  const isGlide = st.active_mode === "glide";
  const isManual = st.source === "manual_override";
  pill.style.borderColor = isAfterburner
    ? "#6366f1"
    : (isManual ? "#f59e0b" : (isGlide ? "#10b981" : "var(--border)"));
  pill.style.color = isAfterburner
    ? "#a5b4fc"
    : (isManual ? "#fcd34d" : (isGlide ? "#6ee7b7" : "var(--text)"));
  const idleNote = st.minutes_since_last_interactive !== null && st.minutes_since_last_interactive !== undefined
    ? ` | Last active ${st.minutes_since_last_interactive}m ago`
    : "";
  const roleHint = client.role === "admin" ? " (click to switch)" : " (read-only)";
  pill.title = `Mode: ${label} (${st.source}) | ${st.timezone || ""} ${st.local_time || ""}${idleNote}${roleHint}`;
  pill.style.cursor = client.role === "admin" ? "pointer" : "default";
  if (pop && pop.style.display === "flex") renderModePopover();
}

async function refreshSystemMode() {
  const wrap = document.getElementById("system-mode-wrap");
  if (!client.role || client.role === "guest") {
    if (wrap) wrap.style.display = "none";
    return null;
  }
  try {
    const resp = await client.call("system/mode/status", {});
    const out = unwrapClientOrThrow(client, resp);
    const st = out?.result || out || null;
    if (st && st.active_mode) {
      bus.setState("systemModeStatus", st);
      renderModePill(st);
    }
    return st;
  } catch (_) {
    return null;
  }
}

const modeWrapEl = document.getElementById("system-mode-wrap");
const modePillEl = document.getElementById("system-mode-pill");
const modePopoverEl = document.getElementById("system-mode-popover");
if (modePillEl && modePopoverEl) {
  modePillEl.addEventListener("click", (e) => {
    e.stopPropagation();
    if (client.role !== "admin" || !_latestModeStatus) return;
    if (modePopoverEl.style.display === "flex") {
      modePopoverEl.style.display = "none";
    } else {
      renderModePopover();
      modePopoverEl.style.display = "flex";
    }
  });
  modePopoverEl.addEventListener("click", async (e) => {
    const btn = e.target.closest(".sm-pick-mode");
    if (!btn || client.role !== "admin") return;
    const modeSlug = String(btn.dataset.mode || "").trim();
    if (!modeSlug) return;
    const ttlEl = modePopoverEl.querySelector("#sm-ttl-select");
    const mins = modeSlug === "auto" ? 0 : Number.parseInt(ttlEl?.value || "60", 10);
    btn.disabled = true;
    try {
      const resp = await client.call("system/mode/set", {
        mode: modeSlug,
        expires_in_minutes: Number.isNaN(mins) ? 60 : mins
      });
      const out = unwrapClientOrThrow(client, resp);
      const resObj = out?.result || out || {};
      modePopoverEl.style.display = "none";
      if (resObj.active_mode) renderModePill(resObj);
      bus.emit("system:mode:updated", resObj);
      showPortalToast(
        modeSlug === "auto"
          ? `Returned to Auto mode (${resObj.icon || ""} ${resObj.label || resObj.active_mode || "default"}).`
          : `Mode switched to ${resObj.icon || ""} ${resObj.label || resObj.active_mode || modeSlug}.`
      );
    } catch (err) {
      showPortalToast(err?.message || "Failed switching operating mode.", true);
    } finally {
      btn.disabled = false;
    }
  });
  document.addEventListener("click", (e) => {
    if (modeWrapEl && !modeWrapEl.contains(e.target)) {
      modePopoverEl.style.display = "none";
    }
  });
}

bus.on("SYSTEM_MODE_CHANGED", () => refreshSystemMode());
bus.on("SYSTEM_MODE_RECONCILED", (ev) => {
  refreshSystemMode();
  bus.emit("cognition:engines:updated");
  bus.emit("cognition:workpools:updated");
  if (Array.isArray(ev?.changes) && ev.changes.length > 0) {
    const summary = ev.changes
      .map((c) => `${c.engine_id || c.class_path || "engine"} → ${c.desired_state || c.action || "updated"}`)
      .join(", ");
    showPortalToast(`Mode engines reconciled: ${summary}`);
  }
});
bus.on("system:mode:updated", (st) => {
  if (st && st.active_mode) {
    bus.setState("systemModeStatus", st);
    renderModePill(st);
  } else {
    refreshSystemMode();
  }
});

function syncAuthChrome() {
  const isOidcSess = client.authMode === "oidc";
  const isUnauth = client.authMode === "unauthenticated";
  const legacyBlocked = Boolean(isOidcSess || client.disableLegacySchnorr);

  const badgeEl = document.getElementById("dmz-auth-badge");
  if (badgeEl) {
    if (isOidcSess) {
      badgeEl.textContent = client.serverAuthMode === "schnorr"
        ? "🛡️ Break-Glass CNSA 2.0 Session"
        : "🔐 CNSA 2.0 SSO";
    } else if (isUnauth) {
      badgeEl.textContent = "🔒 Enterprise SSO Required";
    } else if (client.serverAuthMode === "hybrid" && client.oidcEnabled) {
      badgeEl.textContent = "⚡ Schnorr / SSO";
    } else {
      badgeEl.textContent = "🛡️ Edge Surface (BIP-340 Schnorr)";
    }
  }

  const pairBtn = document.getElementById("open-pair-btn");
  if (pairBtn) pairBtn.style.display = legacyBlocked ? "none" : "";

  const ssoLoginBtn = document.getElementById("sso-login-btn");
  if (ssoLoginBtn) {
    const showLogin = isUnauth || (client.oidcEnabled && !isOidcSess);
    ssoLoginBtn.style.display = showLogin ? "" : "none";
  }

  const ssoLogoutBtn = document.getElementById("sso-logout-btn");
  if (ssoLogoutBtn) {
    ssoLogoutBtn.style.display = isOidcSess ? "" : "none";
  }

  const gateOverlay = document.getElementById("sso-gate-overlay");
  if (gateOverlay) {
    gateOverlay.style.display = isUnauth ? "flex" : "none";
  }
}

function handleSessionLost(message) {
  client.authMode = client.disableLegacySchnorr ? "unauthenticated" : "schnorr";
  client.csrfToken = "";
  const msgEl = document.getElementById("sso-gate-msg");
  if (msgEl && message) msgEl.textContent = message;
  const gateOverlay = document.getElementById("sso-gate-overlay");
  if (gateOverlay) gateOverlay.style.display = "flex";
  updateIdentityPill();
  syncAuthChrome();
}

function updateIdentityPill() {
  const pill = document.getElementById("identity-pill");
  if (pill) {
    if (client.authMode === "unauthenticated") {
      pill.textContent = "🔒 Sign In Required";
    } else {
      const userIcon = unwrapAvatarIcon(client.avatarIcon) || "👤";
      const roleIcon = client.role === "admin" ? "🛡️" : (client.role === "guest" ? "👤" : "🔑");
      pill.textContent = `${userIcon} ${client.displayName} (${client.principalId} • ${roleIcon} ${client.role})`;
    }
  }
  const reportBtn = document.getElementById("open-tracker-report-btn");
  if (reportBtn) {
    reportBtn.style.display = client.role && client.role !== "guest" ? "" : "none";
  }
  if (!client.role || client.role === "guest") {
    const modeWrap = document.getElementById("system-mode-wrap");
    if (modeWrap) modeWrap.style.display = "none";
  }
}

// Global guard: dragging OS files over the window must never trigger native browser file navigation.
// Module-level drop zones call stopPropagation() and handle the files themselves.
window.addEventListener("dragover", (e) => {
  if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
    e.preventDefault();
  }
}, false);
window.addEventListener("drop", (e) => {
  if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
    e.preventDefault();
  }
}, false);

async function boot() {
  await client.initAuth();
  syncAuthChrome();
  updateIdentityPill();
  if (client.authMode === "unauthenticated") {
    if (_modeRefreshTimer) {
      clearInterval(_modeRefreshTimer);
      _modeRefreshTimer = null;
    }
    return;
  }
  await client.bootstrapWorkspace();
  updateIdentityPill();
  syncAuthChrome();
  refreshSystemMode();
  if (_modeRefreshTimer) clearInterval(_modeRefreshTimer);
  _modeRefreshTimer = setInterval(() => {
    if (client.role && client.role !== "guest") refreshSystemMode();
  }, 60000);
  initRoomStreamWebSocket(bus, client);
  refreshPendingApprovals(client, bus);
  wsManager.loadWorkspaces();
  wsManager.renderAll();
}

client._onSessionExpired = () => {
  handleSessionLost("Your SSO session expired. Please sign in again to continue.");
};
bus.on("auth:session_revoked", () => {
  handleSessionLost("Your session was signed out or revoked. Please sign in again.");
});

document.getElementById("sso-login-btn")?.addEventListener("click", () => client.loginOidc());
document.getElementById("sso-gate-login-btn")?.addEventListener("click", () => client.loginOidc());
document.getElementById("sso-logout-btn")?.addEventListener("click", async () => {
  try {
    await client.logoutOidc();
  } catch (err) {
    showPortalToast(err?.message || "Failed signing out", true);
  }
});

// Add Module Drawer Toggle
const callWingmanBtn = document.getElementById("call-wingman-btn");
if (callWingmanBtn) {
  callWingmanBtn.addEventListener("click", () => wsManager.toggleFloatingWingman());
}
const addModBtn = document.getElementById("add-module-btn");
const addModDrawer = document.getElementById("add-module-drawer");
addModBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  const isOpen = addModDrawer.classList.toggle("open");
  if (isOpen) {
    const sInp = addModDrawer.querySelector("#ws-mod-search");
    if (sInp) {
      sInp.value = "";
      sInp.dispatchEvent(new Event("input"));
      setTimeout(() => sInp.focus(), 25);
    }
  }
});
document.addEventListener("click", (e) => {
  if (!e.target.closest(".mod-drawer-wrap")) addModDrawer.classList.remove("open");
});

// Multi-Device Pairing Modal (Role-aware UX: Generate for guests, Approve for linked accounts)
const pairModal = document.getElementById("pair-modal");
document.getElementById("open-pair-btn").addEventListener("click", () => {
  const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
  const genSec = document.getElementById("pair-generate-section");
  const claimSec = document.getElementById("pair-claim-section");
  if (genSec) genSec.style.display = isGuest ? "block" : "none";
  if (claimSec) claimSec.style.display = isGuest ? "none" : "block";
  pairModal.style.display = "flex";
});
document.getElementById("close-pair-btn").addEventListener("click", () => {
  pairModal.style.display = "none";
});
document.getElementById("gen-pin-btn").addEventListener("click", async () => {
  try {
    const resp = await client.call("identity/public/create_pairing_code", {});
    const out = unwrapClientOrThrow(client, resp);
    if (!out || !out.pin) {
      throw new Error("Could not generate pairing code");
    }
    const box = document.getElementById("pin-display-box");
    const help = document.getElementById("pin-help-text");
    const reloadBtn = document.getElementById("reload-pair-btn");
    box.style.display = "block";
    box.textContent = out.pin;
    let copySlot = document.getElementById("pin-copy-actions");
    if (!copySlot && box.parentNode) {
      copySlot = document.createElement("div");
      copySlot.id = "pin-copy-actions";
      copySlot.style.cssText = "display:none;margin-top:6px;justify-content:center;gap:6px;flex-wrap:wrap;";
      box.parentNode.insertBefore(copySlot, box.nextSibling);
    }
    if (copySlot) renderPairingCodeActions(copySlot, out.pin);
    if (help) help.style.display = "block";
    if (reloadBtn) reloadBtn.style.display = "inline-flex";
  } catch (err) {
    showPortalToast(err?.message || "Could not generate pairing code", true);
  }
});
document.getElementById("reload-pair-btn")?.addEventListener("click", () => {
  location.reload();
});
document.getElementById("claim-pin-btn").addEventListener("click", async () => {
  const pin = document.getElementById("claim-pin-input").value.trim().toUpperCase().replace(/[-\s]+/g, "");
  if (!pin) return;
  try {
    const resp = await client.call("identity/public/claim_pairing_code", {
      pin
    });
    const out = unwrapClientOrThrow(client, resp);
    if (!out || !out.linked) {
      throw new Error("Invalid or expired pairing code");
    }
    pairModal.style.display = "none";
    document.getElementById("claim-pin-input").value = "";
    await boot();
    showPortalToast(`Device (${(out.device_npub || "").slice(0, 12)}…) linked to ${out.display_name} (${out.principal_id} • ${out.role})`);
  } catch (err) {
    showPortalToast(err?.message || "Invalid or expired pairing code", true);
  }
});

// Identity & Key Modal (opened from both #identity-pill and #open-ident-btn)
const identModal = document.getElementById("ident-modal");
let _identQuotaSeq = 0;
function openIdentityModal() {
  const meta = client.identityMetadata || {};
  const isGuest = client.principalId === "guest" || client.role === "guest";
  const isAdmin = client.role === "admin";
  const iconEl = document.getElementById("ident-icon-input");
  const tagEl = document.getElementById("ident-tagline-input");
  const platEl = document.getElementById("ident-plat-input");
  if (iconEl) iconEl.value = unwrapAvatarIcon(client.avatarIcon) || unwrapAvatarIcon(meta.avatar) || unwrapAvatarIcon(meta.avatar_icon) || "👤";
  if (tagEl) tagEl.value = meta.tagline || "";
  if (platEl) platEl.value = (meta.platforms && meta.platforms.steam) ? String(meta.platforms.steam) : (Array.isArray(meta.platform_ids) ? meta.platform_ids.join(", ") : "");
  [iconEl, tagEl].forEach(el => { if (el) el.disabled = isGuest; });
  if (platEl) platEl.disabled = !isAdmin;
  const guestNote = document.getElementById("ident-guest-note");
  if (guestNote) guestNote.style.display = isGuest ? "block" : "none";
  document.getElementById("ident-name-input").value = client.displayName;
  document.getElementById("ident-npub-input").value = client.npub || "";
  document.getElementById("ident-import-input").value = "";
  const hideSchnorr = Boolean(client.authMode === "oidc" || String(client.serverAuthMode || "").trim().toLowerCase() === "oidc" || client.disableLegacySchnorr);
  const npubGrp = document.getElementById("ident-npub-group");
  const impGrp = document.getElementById("ident-import-group");
  const schnorrBtns = document.getElementById("ident-schnorr-btns");
  if (npubGrp) npubGrp.style.display = hideSchnorr ? "none" : "";
  if (impGrp) impGrp.style.display = hideSchnorr ? "none" : "";
  if (schnorrBtns) schnorrBtns.style.display = hideSchnorr ? "none" : "flex";
  identModal.style.display = "flex";
  const quotaSlot = document.getElementById("ident-token-quota-slot");
  const seq = ++_identQuotaSeq;
  if (quotaSlot) {
    quotaSlot.textContent = "";
    if (isGuest) {
      quotaSlot.style.display = "none";
    } else {
      quotaSlot.style.display = "block";
      const loadingEl = document.createElement("div");
      loadingEl.style.cssText = "font-size:0.72rem;color:var(--muted);";
      loadingEl.textContent = "Loading token quota status...";
      quotaSlot.appendChild(loadingEl);
      Promise.resolve(client.call("cognition/quota/status", {}))
        .then((qResp) => {
          if (seq !== _identQuotaSeq || identModal.style.display !== "flex") return;
          const statusObj = unwrapClientOrThrow(client, qResp);
          quotaSlot.textContent = "";
          quotaSlot.appendChild(buildTokenQuotaMeterNode(statusObj));
        })
        .catch(() => {
          if (seq !== _identQuotaSeq) return;
          quotaSlot.textContent = "";
          quotaSlot.style.display = "none";
        });
    }
  }
}
document.getElementById("open-ident-btn").addEventListener("click", openIdentityModal);
const identityPillEl = document.getElementById("identity-pill");
identityPillEl.addEventListener("click", openIdentityModal);
identityPillEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    openIdentityModal();
  }
});
document.getElementById("ident-cancel-btn").addEventListener("click", () => {
  identModal.style.display = "none";
});
document.getElementById("ident-export-btn").addEventListener("click", async () => {
  await uiAlert({
    title: "BIP-340 Schnorr Private Key (nsec1 — Keep Secret!)",
    message: "Keep this private key confidential. Anyone holding it can sign requests as this device.",
    copyValue: client.nsec,
    okLabel: "Done"
  });
});
document.getElementById("ident-newkey-btn").addEventListener("click", async () => {
  if (!(await uiConfirm({
    title: "Generate New Device Keypair?",
    message: "Generate a brand-new device keypair in this browser? Ensure you have backed up or linked your current key if needed.",
    confirmLabel: "Generate Keypair",
    danger: true
  }))) return;
  client._applyKeypair(FlockCrypto.generateKeypair());
  identModal.style.display = "none";
  await boot();
});
document.getElementById("ident-save-btn").addEventListener("click", async () => {
  const nameVal = document.getElementById("ident-name-input").value.trim();
  const iconVal = (document.getElementById("ident-icon-input")?.value || "👤").trim() || "👤";
  const taglineVal = (document.getElementById("ident-tagline-input")?.value || "").trim();
  const platRaw = (document.getElementById("ident-plat-input")?.value || "").trim();
  const platform_ids = platRaw ? platRaw.split(",").map(s => s.trim()).filter(Boolean) : [];
  const importVal = document.getElementById("ident-import-input").value.trim();
  try {
    // Persist profile under the CURRENT device key before any key import switches principals
    if (client.principalId && client.principalId !== "guest" && client.role !== "guest") {
      if (!nameVal && !importVal) {
        showPortalToast("Display name is required (1-64 characters).", true);
        return;
      }
      if (nameVal && nameVal.length > 64) {
        showPortalToast("Display name must be 64 characters or fewer.", true);
        return;
      }
      if (nameVal) {
        const isAdmin = client.role === "admin";
        let updatedMeta;
        if (isAdmin) {
          const existingPlats = (client.identityMetadata && typeof client.identityMetadata.platforms === "object") ? client.identityMetadata.platforms : {};
          updatedMeta = {
            ...(client.identityMetadata || {}),
            avatar_icon: iconVal,
            avatar: { type: "emoji", value: iconVal },
            tagline: taglineVal,
            platforms: { ...existingPlats, steam: platRaw.replace(/^Steam_/i, "") },
            platform_ids
          };
        } else {
          // Security (SEC-13): Non-admin self-updates send only editable profile fields.
          updatedMeta = {
            avatar_icon: iconVal,
            avatar: { type: "emoji", value: iconVal },
            tagline: taglineVal
          };
        }
        const saveResp = await client.call("identity/primitive/save_identity", {
          target_principal_id: client.principalId,
          display_name: nameVal,
          identity_type: client.identityType || "user",
          target_role: client.role,
          metadata_raw: "JSON:" + JSON.stringify(updatedMeta)
        });
        unwrapClientOrThrow(client, saveResp);
        client.setDisplayName(nameVal);
      }
    } else if (nameVal) {
      client.setDisplayName(nameVal);
    }
    identModal.style.display = "none";
    const allowKeyImport = !(client.authMode === "oidc" || String(client.serverAuthMode || "").trim().toLowerCase() === "oidc" || client.disableLegacySchnorr);
    if (importVal && allowKeyImport) {
      client.importPrivateKey(importVal);
      await boot();
    } else {
      await client.bootstrapWorkspace();
      updateIdentityPill();
    }
    bus.emit("identity:updated", { principal_id: client.principalId });
    showPortalToast("Saved identity settings.");
  } catch (e) {
    showPortalToast(e?.message || "Failed saving profile", true);
  }
});

// Create Room Modal
const crModal = document.getElementById("create-room-modal");
const crType = document.getElementById("cr-type");
function refreshCreateRoomPersonaOptions() {
  const sel = document.getElementById("cr-persona");
  if (!sel) return;
  const idents = Array.isArray(bus.getState("roomIdentities")) ? bus.getState("roomIdentities") : [];
  const personas = idents.filter(i => i && (i.type === "persona" || i.kind === "persona"));
  if (personas.length === 0) return;
  const prev = sel.value;
  sel.textContent = "";
  for (const p of personas) {
    const pid = String(p.principal_id || p.node_id || "").trim();
    if (!pid) continue;
    const opt = document.createElement("option");
    opt.value = pid;
    const rawIcon = unwrapAvatarIcon(p.avatar_icon);
    const iconPrefix = (rawIcon && rawIcon !== "🤖") ? `${rawIcon} ` : "";
    opt.textContent = `${iconPrefix}${p.display_name || p.title || pid} (${pid})`;
    sel.appendChild(opt);
  }
  if (prev && Array.from(sel.options).some(o => o.value === prev)) {
    sel.value = prev;
  } else if (Array.from(sel.options).some(o => o.value === "ident_robin")) {
    sel.value = "ident_robin";
  }
}
bus.on("state:roomIdentities", refreshCreateRoomPersonaOptions);
crType.addEventListener("change", () => {
  document.getElementById("cr-invite-wrap").style.display = crType.value === "private" ? "block" : "none";
});
document.getElementById("cr-cancel").addEventListener("click", () => {
  crModal.style.display = "none";
});
document.getElementById("cr-submit").addEventListener("click", async () => {
  const name = document.getElementById("cr-name").value.trim();
  const type = crType.value;
  const default_persona_id = document.getElementById("cr-persona").value;
  const rawInv = document.getElementById("cr-invited").value.trim();
  const invited = rawInv ? rawInv.split(",").map(s => s.trim()).filter(Boolean) : [];
  if (!name) { showPortalToast("Room name required", true); return; }
  try {
    const resp = await client.call("room/public/create", { name, type, default_persona_id, invited });
    const out = unwrapClientOrThrow(client, resp);
    crModal.style.display = "none";
    document.getElementById("cr-name").value = "";
    if (out?.room?.room_id) {
      if (bus.sharedState) bus.sharedState.activeRoom = out.room;
      bus.setState("activeRoomId", out.room.room_id);
      bus.setState("activeRoom", out.room);
    }
    bus.emit("rooms:refresh");
    bus.emit("ws:resync");
    showPortalToast(`Created room '${name}'.`);
  } catch (err) {
    showPortalToast(err?.message || "Failed creating room", true);
  }
});

// Track 4A Report Modal + Client Error Capture
initTrackerReportModal({ client, bus });
const openTrackerReportBtn = document.getElementById("open-tracker-report-btn");
if (openTrackerReportBtn) {
  openTrackerReportBtn.addEventListener("click", () => {
    openTrackerReportModal();
  });
}
if (typeof window !== "undefined") {
  window.addEventListener("error", (ev) => {
    const msg = ev?.message || ev?.error?.message || "Unhandled window error";
    const stack = ev?.error?.stack || "";
    recordClientError({ source: "window", endpoint: ev?.filename || "", message: msg, stack });
  });
  window.addEventListener("unhandledrejection", (ev) => {
    const reason = ev?.reason;
    const msg = reason?.message || (typeof reason === "string" ? reason : "Unhandled promise rejection");
    const stack = reason?.stack || "";
    recordClientError({ source: "promise", message: msg, stack });
  });
}

boot();
