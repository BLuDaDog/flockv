// SPDX-License-Identifier: Apache-2.0
// FlockV Enterprise Business Portal Bootstrap (strict CSP external script, pure DOM).

import {
  EdgeClient,
  FlockCrypto,
  recordClientError,
  renderPairingCodeActions,
  showPortalToast,
  unwrapAvatarIcon,
  unwrapClientOrThrow
} from "./crypto_edge.js?v=1796500060";
import { EventBus } from "./workspace_manager.js?v=1796500060";
import { EnterpriseShellManager } from "./enterprise_shell.js?v=1796500060";
import { registerAllPortalModules } from "./module_registry.js?v=1796500060";
import { createFlockBrandMarkSvg, createSvgIcon } from "./svg_icons.js?v=1796500060";
import {
  renderProfileMenu,
  shouldShowSsoGatePairButton,
  handleProfileMenuKeydown
} from "./profile_menu.js?v=1796500060";
import {
  uiAlert,
  uiConfirm,
  shouldHideSchnorrProfileControls,
  extractExternalIdRows,
  buildExternalIdsPayload,
  renderProfileExternalIdsSlot
} from "./ui_chrome.js?v=1796500060";
import {
  initGlobalShellSearch,
  initRoomStreamWebSocket,
  refreshPendingApprovals
} from "./modules/core_rooms_admin.js?v=1796500060";
import { buildTokenQuotaMeterNode } from "./modules/group_c_identity_cognition.js?v=1796500060";
import {
  initTrackerReportModal,
  openTrackerReportModal
} from "./modules/tracker_board.js?v=1796500060";
import { renderLicenseAlertBanner } from "./modules/package_manager_tabs.js?v=1796500060";

const client = new EdgeClient();
const bus = new EventBus();
const shell = new EnterpriseShellManager({
  client,
  bus,
  shellEl: document.getElementById("ent-shell"),
  navEl: document.getElementById("ent-sidebar-nav"),
  stageEl: document.getElementById("ent-stage"),
  pageTitleEl: document.getElementById("ent-page-title"),
  pageSectionEl: document.getElementById("ent-page-section"),
  pageActionsEl: document.getElementById("ent-page-actions"),
  drawerBackdropEl: document.getElementById("ent-drawer-backdrop"),
  drawerEl: document.getElementById("ent-drawer"),
  drawerTitleEl: document.getElementById("ent-drawer-title"),
  drawerBodyEl: document.getElementById("ent-drawer-body"),
  drawerCloseBtn: document.getElementById("ent-drawer-close"),
  wingmanBtnEl: document.getElementById("ent-wingman-btn"),
  wingmanDrawerEl: document.getElementById("ent-wingman-drawer"),
  wingmanTitleEl: document.getElementById("ent-wingman-title"),
  wingmanBodyEl: document.getElementById("ent-wingman-body"),
  wingmanCloseBtn: document.getElementById("ent-wingman-close"),
  mobileMenuBtnEl: document.getElementById("ent-mobile-menu-btn"),
  sidebarBackdropEl: document.getElementById("ent-sidebar-backdrop"),
  mobileApprovalsBtnEl: document.getElementById("ent-mobile-approvals-btn")
});

registerAllPortalModules(shell);

initGlobalShellSearch({
  client,
  bus,
  wsManager: shell,
  inputEl: document.getElementById("global-shell-search-inp"),
  resultsEl: document.getElementById("global-shell-search-results")
});

let _activeTheme = "light";
let _sidebarCollapsed = false;
let _latestModeStatus = null;
let _modeRefreshTimer = null;
let _identQuotaSeq = 0;
let _pendingInviteToken = "";
let _pendingAuthErrorCode = "";
let _sessionLostMessage = "";
let _gateDismissed = false;
let _identExtIdRows = [];

const AUTH_ERROR_MESSAGES = {
  invite_invalid: "This invite link is invalid or malformed. Ask an administrator for a new invite.",
  invite_expired: "This invite link has expired. Ask an administrator to issue a new invite.",
  invite_revoked: "This invite link has been revoked by an administrator.",
  invite_redeemed: "This invite link has already been used.",
  invite_email_mismatch: "Your SSO email does not match the email address authorized for this invite.",
  invite_email_unverified: "Your identity provider did not return a verified email address required by this invite.",
  oidc_access_denied: "Sign-in was canceled or denied by your identity provider.",
  oidc_tx_expired: "Your sign-in session expired before completion. Please try again.",
  oidc_auth_failed: "Single sign-on could not be completed. Please try again or contact an administrator."
};

function consumeLaunchAuthParams() {
  if (typeof window === "undefined" || !window.location) return;
  try {
    const u = new URL(window.location.href);
    const inv = String(u.searchParams.get("invite") || "").trim();
    const err = String(u.searchParams.get("auth_error") || "").trim();
    let changed = false;
    if (inv) {
      _pendingInviteToken = inv;
      u.searchParams.delete("invite");
      changed = true;
    }
    if (err) {
      _pendingAuthErrorCode = Object.prototype.hasOwnProperty.call(AUTH_ERROR_MESSAGES, err) ? err : "oidc_auth_failed";
      u.searchParams.delete("auth_error");
      changed = true;
    }
    if (changed && window.history && typeof window.history.replaceState === "function") {
      const clean = `${u.pathname || "/"}${u.search || ""}${u.hash || ""}`;
      window.history.replaceState(null, "", clean);
    }
  } catch (_) {}
}

function renderSsoGateBanner() {
  const banner = document.getElementById("sso-gate-banner");
  const titleEl = document.getElementById("sso-gate-title");
  const dismissBtn = document.getElementById("sso-gate-dismiss-btn");
  if (!banner) return;
  banner.classList.remove("is-error", "is-info");
  if (_pendingAuthErrorCode && AUTH_ERROR_MESSAGES[_pendingAuthErrorCode]) {
    banner.textContent = AUTH_ERROR_MESSAGES[_pendingAuthErrorCode];
    banner.classList.add("is-error");
    banner.style.display = "block";
    if (titleEl) titleEl.textContent = "Sign-In Could Not Complete";
  } else if (_sessionLostMessage) {
    banner.textContent = _sessionLostMessage;
    banner.classList.add("is-error");
    banner.style.display = "block";
    if (titleEl) titleEl.textContent = "Session Expired";
  } else if (_pendingInviteToken) {
    banner.textContent = "You have been invited to join FlockV. Sign in with your organization's SSO to accept this single-use invite.";
    banner.classList.add("is-info");
    banner.style.display = "block";
    if (titleEl) titleEl.textContent = "Accept Your FlockV Invite";
  } else {
    banner.textContent = "";
    banner.style.display = "none";
    if (titleEl) titleEl.textContent = "Enterprise SSO Sign-In Required";
  }
  if (dismissBtn) {
    const canDismiss = !_gateDismissed && client.authMode !== "unauthenticated" && Boolean(_pendingAuthErrorCode || _sessionLostMessage || _pendingInviteToken);
    dismissBtn.style.display = canDismiss ? "" : "none";
  }
}

function setSvgSlot(el, iconName, size = 16) {
  if (!el) return;
  const svg = createSvgIcon(iconName, { size });
  if (svg) el.replaceChildren(svg);
}

function hydrateStaticShellIcons() {
  const brandEl = document.getElementById("ent-brand-mark");
  const brandSvg = createFlockBrandMarkSvg({ size: 28 });
  if (brandEl && brandSvg) brandEl.replaceChildren(brandSvg);
  setSvgSlot(document.getElementById("ent-mobile-menu-btn"), "menu", 16);
  setSvgSlot(document.getElementById("ent-mobile-search-btn"), "search", 15);
  setSvgSlot(document.getElementById("ent-search-ico"), "search", 14);
  setSvgSlot(document.getElementById("ent-drawer-close"), "x", 15);
  setSvgSlot(document.getElementById("ent-wingman-close"), "x", 15);
  setSvgSlot(document.getElementById("ent-sso-gate-ico"), "shield-check", 22);
  setSvgSlot(document.getElementById("ent-ws-link-ico"), "external-link", 15);

  const mkLabelBtn = (el, iconName, text) => {
    if (!el) return;
    const lbl = document.createElement("span");
    lbl.className = "ent-btn-label";
    lbl.textContent = text;
    el.replaceChildren(createSvgIcon(iconName, { size: 14 }), lbl);
  };
  const mkUtilBtn = (el, iconName, text) => {
    if (!el) return;
    const lbl = document.createElement("span");
    lbl.className = "ent-link-text";
    lbl.textContent = text;
    el.replaceChildren(createSvgIcon(iconName, { size: 15 }), lbl);
  };
  mkLabelBtn(document.getElementById("ent-wingman-btn"), "wingman", "Wingman");
  mkLabelBtn(document.getElementById("open-tracker-report-btn"), "bug", "Report");
  mkUtilBtn(document.getElementById("ent-mobile-mode-btn"), "sliders", "Mode");
  mkUtilBtn(document.getElementById("ent-mobile-report-btn"), "bug", "Report Issue");
}

function applyThemeState(theme, accent) {
  const cleanTheme = theme === "dark" ? "dark" : "light";
  const cleanAccent = ["teal", "blue", "indigo", "emerald"].includes(accent) ? accent : "teal";
  _activeTheme = cleanTheme;
  if (typeof document !== "undefined") {
    document.documentElement.setAttribute("data-theme", cleanTheme);
    document.documentElement.setAttribute("data-accent", cleanAccent);
  }
  try {
    localStorage.setItem("flock_ent_theme", cleanTheme);
    localStorage.setItem("flock_ent_accent", cleanAccent);
  } catch (_) {}

  const themeBtn = document.getElementById("ent-theme-toggle");
  if (themeBtn) {
    themeBtn.replaceChildren(createSvgIcon(cleanTheme === "dark" ? "sun" : "moon", { size: 15 }));
    themeBtn.title = cleanTheme === "dark" ? "Switch to Light Mode" : "Switch to Dark Mode";
    themeBtn.setAttribute("aria-label", themeBtn.title);
  }
  bus.emit("portal:theme:changed", { theme: cleanTheme, accent: cleanAccent });
}

function applySidebarCollapsed(collapsed) {
  _sidebarCollapsed = Boolean(collapsed);
  const shellEl = document.getElementById("ent-shell");
  if (shellEl) {
    shellEl.classList.toggle("sidebar-collapsed", _sidebarCollapsed);
  }
  shell.renderSidebar();
  try {
    localStorage.setItem("flock_ent_sidebar_collapsed", _sidebarCollapsed ? "true" : "false");
  } catch (_) {}

  const collapseBtn = document.getElementById("ent-sidebar-collapse");
  if (collapseBtn) {
    const ico = createSvgIcon(_sidebarCollapsed ? "panel-left-open" : "panel-left-close", { size: 15 });
    const txt = document.createElement("span");
    txt.className = "ent-link-text";
    txt.textContent = _sidebarCollapsed ? "Expand" : "Collapse";
    collapseBtn.replaceChildren(ico, txt);
    collapseBtn.title = _sidebarCollapsed ? "Expand Navigation" : "Collapse Navigation";
  }
}

function reconcileUiPreferences() {
  const accent = client.portalConfig?.brand_accent || "teal";
  const dbPrefs = client.uiPrefs && typeof client.uiPrefs === "object" ? client.uiPrefs : null;
  const defaultTheme = client.portalConfig?.default_theme === "dark" ? "dark" : "light";

  let theme = defaultTheme;
  if (dbPrefs && (dbPrefs.theme === "light" || dbPrefs.theme === "dark")) {
    theme = dbPrefs.theme;
  } else if (!client.principalId || client.principalId === "guest") {
    try {
      const ls = localStorage.getItem("flock_ent_theme");
      if (ls === "light" || ls === "dark") theme = ls;
    } catch (_) {}
  }

  let collapsed = false;
  if (dbPrefs && typeof dbPrefs.sidebar_collapsed === "boolean") {
    collapsed = dbPrefs.sidebar_collapsed;
  } else if (!client.principalId || client.principalId === "guest") {
    try {
      collapsed = localStorage.getItem("flock_ent_sidebar_collapsed") === "true";
    } catch (_) {}
  }

  applyThemeState(theme, accent);
  applySidebarCollapsed(collapsed);
}

async function persistUiPreferences() {
  if (!client.principalId || client.principalId === "guest" || client.authMode === "unauthenticated") {
    return;
  }
  try {
    const resp = await client.call("identity/public/save_preferences", {
      theme: _activeTheme,
      sidebar_collapsed: Boolean(_sidebarCollapsed)
    });
    const out = unwrapClientOrThrow(client, resp);
    if (out && out.ui_prefs && typeof out.ui_prefs === "object") {
      client.uiPrefs = out.ui_prefs;
    }
  } catch (err) {
    showPortalToast(err?.message || "Could not save display preference.", true);
  }
}

const profileWrapEl = document.getElementById("ent-profile-wrap");
const profileMenuEl = document.getElementById("ent-profile-menu");
const PAIR_AFTER_LOGOUT_KEY = "flock_open_pair_after_logout";

function closeMobileSearch() {
  document.getElementById("ent-shell")?.classList.remove("mobile-search-open");
  document.getElementById("ent-mobile-search-btn")?.setAttribute("aria-expanded", "false");
}

function closeProfileMenu() {
  if (profileWrapEl) profileWrapEl.classList.remove("is-open");
  document.getElementById("identity-pill")?.setAttribute("aria-expanded", "false");
}

function openProfileMenu({ focusFirst = false } = {}) {
  if (!profileWrapEl || !profileMenuEl) return;
  shell.setMobileSidebarOpen(false);
  closeMobileSearch();
  const modePop = document.getElementById("system-mode-popover");
  if (modePop) modePop.style.display = "none";
  refreshProfileMenu();
  profileWrapEl.classList.add("is-open");
  document.getElementById("identity-pill")?.setAttribute("aria-expanded", "true");
  if (focusFirst) {
    const firstItem = profileMenuEl.querySelector?.('[role="menuitem"]');
    firstItem?.focus?.();
  }
}

function toggleProfileMenu({ focusFirst = false } = {}) {
  if (profileWrapEl?.classList.contains("is-open")) {
    closeProfileMenu();
  } else {
    openProfileMenu({ focusFirst });
  }
}

function openPairModal(modeOverride = null) {
  const modal = document.getElementById("pair-modal");
  const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
  const showGenerate = modeOverride === "generate"
    ? true
    : (modeOverride === "claim" ? false : isGuest);
  const genSec = document.getElementById("pair-generate-section");
  const claimSec = document.getElementById("pair-claim-section");
  if (genSec) genSec.style.display = showGenerate ? "block" : "none";
  if (claimSec) claimSec.style.display = showGenerate ? "none" : "block";
  if (modal) modal.style.display = "flex";
}

async function handleSwitchToDevicePairing() {
  const ok = await uiConfirm({
    title: "Switch to Device Pairing?",
    message: "This will sign out of your current FlockV SSO guest session on this browser and open the device pairing dialog so you can link an existing device.",
    confirmLabel: "Sign Out & Pair"
  });
  if (!ok) return;
  try {
    sessionStorage.setItem(PAIR_AFTER_LOGOUT_KEY, "1");
  } catch (_) {}
  try {
    await client.logoutOidc({ skipIdpRedirect: true });
  } catch (err) {
    try { sessionStorage.removeItem(PAIR_AFTER_LOGOUT_KEY); } catch (_) {}
    showPortalToast(err?.message || "Failed signing out for pairing.", true);
  }
}

function refreshProfileMenu() {
  if (!profileMenuEl) return;
  renderProfileMenu(profileMenuEl, client, {
    handleAction: async (item) => {
      closeProfileMenu();
      if (!item) return;
      if (item.id === "profile") {
        openIdentityModal();
      } else if (item.id === "sso_login") {
        client.loginOidc(null, _pendingInviteToken);
      } else if (item.id === "pair") {
        openPairModal(item.pairMode || null);
      } else if (item.id === "switch_to_pairing") {
        await handleSwitchToDevicePairing();
      } else if (item.id === "logout") {
        try {
          await client.logoutOidc();
        } catch (err) {
          showPortalToast(err?.message || "Failed signing out", true);
        }
      }
    }
  });
}

function syncAuthChrome() {
  const isOidcSess = client.authMode === "oidc";
  const isUnauth = client.authMode === "unauthenticated";

  // Guardrail 2: static, concise corporate auth status labels
  const badgeEl = document.getElementById("dmz-auth-badge");
  if (badgeEl) {
    badgeEl.classList.toggle("is-oidc", isOidcSess);
    let labelText = "Local Auth";
    let icoName = "shield";
    if (isOidcSess) {
      labelText = client.serverAuthMode === "schnorr" ? "Break-Glass Session" : "Enterprise SSO";
      icoName = "shield-check";
    } else if (isUnauth) {
      labelText = "SSO Required";
      icoName = "lock";
    }
    badgeEl.replaceChildren(createSvgIcon(icoName, { size: 12 }), document.createTextNode(labelText));
  }

  const gatePairBtn = document.getElementById("sso-gate-pair-btn");
  if (gatePairBtn) {
    gatePairBtn.style.display = shouldShowSsoGatePairButton(client) ? "" : "none";
  }

  const gateOverlay = document.getElementById("sso-gate-overlay");
  if (gateOverlay) {
    const showForInviteOrErr = !_gateDismissed && Boolean(_pendingAuthErrorCode || _sessionLostMessage || (_pendingInviteToken && client.oidcEnabled && !isOidcSess));
    gateOverlay.style.display = (isUnauth || showForInviteOrErr) ? "flex" : "none";
  }
  renderSsoGateBanner();
  refreshProfileMenu();

  shell.syncGlobalWingmanButton();
}

function updateIdentityPill() {
  const pill = document.getElementById("identity-pill");
  if (pill) {
    const chev = createSvgIcon("chevron-down", { size: 12, className: "ent-user-pill-chev" });
    if (client.authMode === "unauthenticated") {
      pill.replaceChildren(createSvgIcon("lock", { size: 14 }), document.createTextNode(" Sign In"), chev);
    } else {
      const avatarSpan = document.createElement("span");
      avatarSpan.textContent = unwrapAvatarIcon(client.avatarIcon) || "👤";
      const nameSpan = document.createElement("span");
      nameSpan.className = "ent-user-name";
      nameSpan.textContent = client.displayName || client.principalId;
      const roleSpan = document.createElement("span");
      roleSpan.className = "ent-role-chip";
      roleSpan.textContent = client.role || "guest";
      pill.replaceChildren(avatarSpan, nameSpan, roleSpan, chev);
    }
  }
  refreshProfileMenu();
  const canReport = Boolean(client.role && client.role !== "guest" && client.authMode !== "unauthenticated");
  const reportBtn = document.getElementById("open-tracker-report-btn");
  if (reportBtn) reportBtn.style.display = canReport ? "" : "none";
  const mReportBtn = document.getElementById("ent-mobile-report-btn");
  if (mReportBtn) mReportBtn.style.display = canReport ? "" : "none";
  if (!client.role || client.role === "guest") {
    const modeWrap = document.getElementById("system-mode-wrap");
    if (modeWrap) modeWrap.style.display = "none";
    const mModeBtn = document.getElementById("ent-mobile-mode-btn");
    if (mModeBtn) mModeBtn.style.display = "none";
  }
}

function handleSessionLost(message) {
  const msgText = String(message || "Your SSO session expired. Please sign in again to continue.");
  _sessionLostMessage = msgText;
  _gateDismissed = false;
  client.authMode = client.disableLegacySchnorr ? "unauthenticated" : "schnorr";
  client.csrfToken = "";
  const msgEl = document.getElementById("sso-gate-msg");
  if (msgEl) msgEl.textContent = msgText;
  showPortalToast(msgText, true);
  updateIdentityPill();
  syncAuthChrome();
}

const MODE_SOURCE_LABELS = {
  manual_override: "Manual",
  auto_schedule: "Auto",
  yielded_interactive: "Yielded",
  baseline: "Auto"
};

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
  hdr.appendChild(mkEl("strong", "font-size:0.78rem;color:var(--text);", "Operating Mode"));
  hdr.appendChild(mkEl("span", "font-size:0.68rem;color:var(--muted);font-family:monospace;", st.local_time || ""));

  const infoWrap = mkEl("div", "font-size:0.73rem;color:var(--muted);line-height:1.35;");
  const activeLine = document.createElement("div");
  activeLine.appendChild(document.createTextNode("Active: "));
  activeLine.appendChild(mkEl("strong", "color:var(--text);", `${st.label || st.active_mode || "Cruise"}`));
  activeLine.appendChild(document.createTextNode(` (${st.source || "baseline"})`));
  infoWrap.appendChild(activeLine);
  infoWrap.appendChild(mkEl("div", "", expText));

  const ttlLabel = mkEl("label", "font-size:0.72rem;display:flex;align-items:center;justify-content:space-between;gap:6px;color:var(--muted);");
  ttlLabel.appendChild(mkEl("span", "", "Override Duration"));
  const ttlSelect = document.createElement("select");
  ttlSelect.id = "sm-ttl-select";
  ttlSelect.className = "inp";
  ttlSelect.style.cssText = "width:auto;padding:3px 6px;font-size:0.72rem;";
  for (const [val, labelText, isDefault] of [["0", "Indefinite", false], ["60", "1 hour", true], ["120", "2 hours", false], ["240", "4 hours", false], ["480", "8 hours", false]]) {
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
    btn.style.cssText = "justify-content:flex-start;text-align:left;font-size:0.75rem;padding:5px 8px;";
    btn.textContent = `${m.label || slug}${isCurrent ? " (Active)" : ""}`;
    btnCol.appendChild(btn);
  }

  const autoBtn = document.createElement("button");
  autoBtn.type = "button";
  autoBtn.className = "btn btn-sm btn-ghost sm-pick-mode";
  autoBtn.dataset.mode = "auto";
  autoBtn.style.cssText = "justify-content:flex-start;text-align:left;font-size:0.75rem;padding:5px 8px;border-top:1px solid var(--border);margin-top:2px;";
  autoBtn.appendChild(createSvgIcon("refresh-cw", { size: 13 }));
  autoBtn.appendChild(document.createTextNode(" Auto (Clear Override)"));
  btnCol.appendChild(autoBtn);

  pop.replaceChildren(hdr, infoWrap, ttlLabel, btnCol);
}

function renderModePill(st) {
  const wrap = document.getElementById("system-mode-wrap");
  const pill = document.getElementById("system-mode-pill");
  const pop = document.getElementById("system-mode-popover");
  if (!wrap || !pill) return;
  const mModeBtn = document.getElementById("ent-mobile-mode-btn");
  if (!client.role || client.role === "guest" || !st) {
    wrap.style.display = "none";
    if (pop) pop.style.display = "none";
    if (mModeBtn) mModeBtn.style.display = "none";
    return;
  }
  _latestModeStatus = st;
  wrap.style.display = "block";
  const label = st.label || st.active_mode || "Cruise";
  const srcTag = MODE_SOURCE_LABELS[st.source] || st.source || "Auto";
  pill.replaceChildren(createSvgIcon("activity", { size: 13 }), document.createTextNode(`${label} · ${srcTag}`));
  if (mModeBtn) {
    mModeBtn.style.display = "";
    const mLbl = document.createElement("span");
    mLbl.className = "ent-link-text";
    mLbl.textContent = `Mode: ${label} · ${srcTag}`;
    mModeBtn.replaceChildren(createSvgIcon("sliders", { size: 15 }), mLbl);
  }
  const isAfterburner = st.active_mode === "afterburner" || st.active_mode === "sleep";
  const isGlide = st.active_mode === "glide";
  const isManual = st.source === "manual_override";
  pill.style.borderColor = isAfterburner
    ? "var(--status-purple-border)"
    : (isManual ? "var(--status-warn-border)" : (isGlide ? "var(--status-success-border)" : "var(--border)"));
  pill.style.color = isAfterburner
    ? "var(--status-purple)"
    : (isManual ? "var(--status-warn)" : (isGlide ? "var(--status-success)" : "var(--text)"));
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
      showPortalToast(`Mode updated to ${resObj.label || resObj.active_mode || modeSlug}.`);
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
bus.on("SYSTEM_MODE_RECONCILED", () => {
  refreshSystemMode();
  bus.emit("cognition:engines:updated");
  bus.emit("cognition:workpools:updated");
});
bus.on("system:mode:updated", (st) => {
  if (st && st.active_mode) {
    bus.setState("systemModeStatus", st);
    renderModePill(st);
  } else {
    refreshSystemMode();
  }
});
bus.on("identity:updated", async (ident) => {
  if (!ident || !ident.principal_id || ident.principal_id === client.principalId) {
    await client.bootstrapWorkspace();
    reconcileUiPreferences();
    updateIdentityPill();
    syncAuthChrome();
    shell.rebuildNavigation();
    refreshSystemMode();
    bus.emit("identity:self:updated");
  }
});
bus.on("ui_modules:updated", async () => {
  await client.bootstrapWorkspace();
  shell.rebuildNavigation();
});

document.getElementById("ent-wingman-btn")?.addEventListener("click", () => {
  shell.toggleWingmanDrawer();
});

// Theme & Sidebar Controls
document.getElementById("ent-theme-toggle")?.addEventListener("click", async () => {
  const nextTheme = _activeTheme === "dark" ? "light" : "dark";
  applyThemeState(nextTheme, client.portalConfig?.brand_accent || "teal");
  await persistUiPreferences();
});

document.getElementById("ent-sidebar-collapse")?.addEventListener("click", async () => {
  applySidebarCollapsed(!_sidebarCollapsed);
  await persistUiPreferences();
});

document.getElementById("ent-mobile-menu-btn")?.addEventListener("click", () => {
  shell.toggleMobileSidebar();
});
document.getElementById("ent-mobile-search-btn")?.addEventListener("click", () => {
  const shellEl = document.getElementById("ent-shell");
  if (!shellEl) return;
  closeProfileMenu();
  shell.setMobileSidebarOpen(false);
  const opening = shellEl.classList.toggle("mobile-search-open");
  const btn = document.getElementById("ent-mobile-search-btn");
  if (btn) btn.setAttribute("aria-expanded", opening ? "true" : "false");
  if (opening) {
    document.getElementById("global-shell-search-inp")?.focus();
  }
});
document.getElementById("global-shell-search-results")?.addEventListener("click", () => {
  closeMobileSearch();
});
document.getElementById("ent-mobile-mode-btn")?.addEventListener("click", () => {
  shell.setMobileSidebarOpen(false);
  if (!shell.switchToModuleTab("ui.system.modes")) {
    shell.switchToModuleTab("ui.system.class_explorer");
  }
});
document.getElementById("ent-mobile-report-btn")?.addEventListener("click", () => {
  shell.setMobileSidebarOpen(false);
  openTrackerReportModal();
});

// SSO Gate Buttons
document.getElementById("sso-gate-login-btn")?.addEventListener("click", () => client.loginOidc(null, _pendingInviteToken));
document.getElementById("sso-gate-pair-btn")?.addEventListener("click", () => {
  _gateDismissed = true;
  syncAuthChrome();
  openPairModal("generate");
});
document.getElementById("sso-gate-dismiss-btn")?.addEventListener("click", async () => {
  const hadSessionLost = Boolean(_sessionLostMessage);
  _gateDismissed = true;
  _pendingAuthErrorCode = "";
  _pendingInviteToken = "";
  _sessionLostMessage = "";
  syncAuthChrome();
  if (hadSessionLost && client.authMode === "schnorr") {
    await boot();
  }
});

// Pairing Modal (Schnorr / Hybrid fallback)
const pairModal = document.getElementById("pair-modal");
document.getElementById("close-pair-btn")?.addEventListener("click", () => {
  if (pairModal) pairModal.style.display = "none";
});
document.getElementById("gen-pin-btn")?.addEventListener("click", async () => {
  try {
    const resp = await client.call("identity/public/create_pairing_code", {});
    const out = unwrapClientOrThrow(client, resp);
    if (!out || !out.pin) throw new Error("Could not generate pairing code");
    const box = document.getElementById("pin-display-box");
    const help = document.getElementById("pin-help-text");
    const reloadBtn = document.getElementById("reload-pair-btn");
    if (box) {
      box.style.display = "block";
      box.textContent = out.pin;
    }
    let copySlot = document.getElementById("pin-copy-actions");
    if (!copySlot && box && box.parentNode) {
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
document.getElementById("reload-pair-btn")?.addEventListener("click", () => location.reload());
document.getElementById("claim-pin-btn")?.addEventListener("click", async () => {
  const pin = (document.getElementById("claim-pin-input")?.value || "").trim().toUpperCase().replace(/[-\s]+/g, "");
  if (!pin) return;
  try {
    const resp = await client.call("identity/public/claim_pairing_code", { pin });
    const out = unwrapClientOrThrow(client, resp);
    if (!out || !out.linked) throw new Error("Invalid or expired pairing code");
    if (pairModal) pairModal.style.display = "none";
    document.getElementById("claim-pin-input").value = "";
    await boot();
    showPortalToast(`Device linked to ${out.display_name} (${out.principal_id}).`);
  } catch (err) {
    showPortalToast(err?.message || "Invalid or expired pairing code", true);
  }
});

// Static "My Profile" Modal (Guardrail 2)
const identModal = document.getElementById("ident-modal");
function openIdentityModal() {
  if (!identModal) return;
  const meta = client.identityMetadata || {};
  const isGuest = client.principalId === "guest" || client.role === "guest";
  const isAdmin = client.role === "admin";
  const iconEl = document.getElementById("ident-icon-input");
  const tagEl = document.getElementById("ident-tagline-input");
  const extSlot = document.getElementById("ident-ext-ids-slot");
  if (iconEl) iconEl.value = unwrapAvatarIcon(client.avatarIcon) || unwrapAvatarIcon(meta.avatar) || unwrapAvatarIcon(meta.avatar_icon) || "👤";
  if (tagEl) tagEl.value = meta.tagline || "";
  [iconEl, tagEl].forEach((el) => { if (el) el.disabled = isGuest; });
  _identExtIdRows = extractExternalIdRows(meta);
  if (extSlot) {
    renderProfileExternalIdsSlot(extSlot, _identExtIdRows, { isAdmin });
  }
  const guestNote = document.getElementById("ident-guest-note");
  if (guestNote) guestNote.style.display = isGuest ? "block" : "none";
  document.getElementById("ident-name-input").value = client.displayName || "";
  document.getElementById("ident-npub-input").value = client.npub || "";
  document.getElementById("ident-import-input").value = "";
  const hideSchnorr = shouldHideSchnorrProfileControls(client);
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
    quotaSlot.replaceChildren();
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
          quotaSlot.replaceChildren(buildTokenQuotaMeterNode(statusObj));
        })
        .catch(() => {
          if (seq !== _identQuotaSeq) return;
          quotaSlot.replaceChildren();
          quotaSlot.style.display = "none";
        });
    }
  }
}

const identityPillEl = document.getElementById("identity-pill");
identityPillEl?.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleProfileMenu({ focusFirst: false });
});
identityPillEl?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
    e.preventDefault();
    openProfileMenu({ focusFirst: true });
  } else if (e.key === "Escape") {
    closeProfileMenu();
  }
});
profileMenuEl?.addEventListener("keydown", (e) => {
  handleProfileMenuKeydown(e, {
    menuEl: profileMenuEl,
    triggerEl: identityPillEl,
    closeMenu: closeProfileMenu
  });
});
document.addEventListener("click", (e) => {
  if (profileWrapEl && !profileWrapEl.contains(e.target)) {
    closeProfileMenu();
  }
  const shellEl = document.getElementById("ent-shell");
  if (shellEl?.classList.contains("mobile-search-open")) {
    const searchWrap = shellEl.querySelector?.(".ent-topbar-search");
    const searchBtn = document.getElementById("ent-mobile-search-btn");
    const insideSearch = Boolean(searchWrap && searchWrap.contains(e.target));
    const insideBtn = Boolean(searchBtn && searchBtn.contains(e.target));
    if (!insideSearch && !insideBtn) closeMobileSearch();
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && profileWrapEl?.classList.contains("is-open")) {
    e.preventDefault();
    e.stopPropagation();
    closeProfileMenu();
    identityPillEl?.focus?.();
  }
}, true);
document.getElementById("ident-cancel-btn")?.addEventListener("click", () => {
  if (identModal) identModal.style.display = "none";
});
document.getElementById("ident-export-btn")?.addEventListener("click", async () => {
  await uiAlert({
    title: "Device Private Key (nsec1 — Keep Secret)",
    message: "Keep this private key confidential. Anyone holding it can sign requests as this device.",
    copyValue: client.nsec,
    okLabel: "Done"
  });
});
document.getElementById("ident-newkey-btn")?.addEventListener("click", async () => {
  if (!(await uiConfirm({
    title: "Generate New Device Keypair?",
    message: "Generate a brand-new device keypair in this browser? Ensure you have backed up or linked your current key if needed.",
    confirmLabel: "Generate Keypair",
    danger: true
  }))) return;
  client._applyKeypair(FlockCrypto.generateKeypair());
  if (identModal) identModal.style.display = "none";
  await boot();
});
document.getElementById("ident-save-btn")?.addEventListener("click", async () => {
  const nameVal = document.getElementById("ident-name-input").value.trim();
  const iconVal = (document.getElementById("ident-icon-input")?.value || "👤").trim() || "👤";
  const taglineVal = (document.getElementById("ident-tagline-input")?.value || "").trim();
  const importVal = document.getElementById("ident-import-input").value.trim();
  try {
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
          const existingPlats = (client.identityMetadata && typeof client.identityMetadata.platforms === "object")
            ? client.identityMetadata.platforms
            : {};
          const { external_ids, platforms } = buildExternalIdsPayload(_identExtIdRows, existingPlats);
          updatedMeta = {
            ...(client.identityMetadata || {}),
            avatar_icon: iconVal,
            avatar: { type: "emoji", value: iconVal },
            tagline: taglineVal,
            external_ids,
            platforms
          };
        } else {
          // SEC-13: Non-admin self-updates send only editable profile fields.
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
    if (identModal) identModal.style.display = "none";
    const allowKeyImport = !shouldHideSchnorrProfileControls(client);
    if (importVal && allowKeyImport) {
      client.importPrivateKey(importVal);
      await boot();
    } else {
      await client.bootstrapWorkspace();
      reconcileUiPreferences();
      updateIdentityPill();
    }
    bus.emit("identity:updated", { principal_id: client.principalId });
    showPortalToast("Profile saved.");
  } catch (e) {
    showPortalToast(e?.message || "Failed saving profile", true);
  }
});

// Create Room Modal (shared contract with core_rooms_admin.js)
const crModal = document.getElementById("create-room-modal");
const crType = document.getElementById("cr-type");
function refreshCreateRoomPersonaOptions() {
  const sel = document.getElementById("cr-persona");
  if (!sel) return;
  const idents = Array.isArray(bus.getState("roomIdentities")) ? bus.getState("roomIdentities") : [];
  const personas = idents.filter((i) => i && (i.type === "persona" || i.kind === "persona"));
  if (personas.length === 0) return;
  const prev = sel.value;
  sel.replaceChildren();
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
  if (prev && Array.from(sel.options).some((o) => o.value === prev)) {
    sel.value = prev;
  } else if (Array.from(sel.options).some((o) => o.value === "ident_robin")) {
    sel.value = "ident_robin";
  }
}
bus.on("state:roomIdentities", refreshCreateRoomPersonaOptions);
crType?.addEventListener("change", () => {
  const inv = document.getElementById("cr-invite-wrap");
  if (inv) inv.style.display = crType.value === "private" ? "block" : "none";
});
document.getElementById("cr-cancel")?.addEventListener("click", () => {
  if (crModal) crModal.style.display = "none";
});
document.getElementById("cr-submit")?.addEventListener("click", async () => {
  const name = (document.getElementById("cr-name")?.value || "").trim();
  const type = crType?.value || "public";
  const default_persona_id = document.getElementById("cr-persona")?.value || "ident_robin";
  const rawInv = (document.getElementById("cr-invited")?.value || "").trim();
  const invited = rawInv ? rawInv.split(",").map((s) => s.trim()).filter(Boolean) : [];
  if (!name) { showPortalToast("Room name required", true); return; }
  try {
    const resp = await client.call("room/public/create", { name, type, default_persona_id, invited });
    const out = unwrapClientOrThrow(client, resp);
    if (crModal) crModal.style.display = "none";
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

// Tracker Issue Report Modal + Global Error Capture
initTrackerReportModal({ client, bus });
document.getElementById("open-tracker-report-btn")?.addEventListener("click", () => {
  openTrackerReportModal();
});

if (typeof window !== "undefined") {
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) e.preventDefault();
  }, false);
  window.addEventListener("drop", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) e.preventDefault();
  }, false);
  window.addEventListener("error", (ev) => {
    recordClientError({
      source: "window",
      endpoint: ev?.filename || "",
      message: ev?.message || ev?.error?.message || "Unhandled window error",
      stack: ev?.error?.stack || ""
    });
  });
  window.addEventListener("unhandledrejection", (ev) => {
    const reason = ev?.reason;
    recordClientError({
      source: "promise",
      message: reason?.message || (typeof reason === "string" ? reason : "Unhandled promise rejection"),
      stack: reason?.stack || ""
    });
  });
  window.addEventListener("pageshow", async (ev) => {
    if (!ev?.persisted) return;
    const prevMode = client.authMode;
    const prevPid = client.principalId;
    await client.initAuth();
    if (client.authMode === "oidc") _sessionLostMessage = "";
    syncAuthChrome();
    updateIdentityPill();
    if (client.authMode !== prevMode || client.principalId !== prevPid) {
      await boot();
    }
  });
}

async function refreshLicenseBanner() {
  const bannerEl = document.getElementById("ent-license-banner");
  if (!bannerEl) return;
  if (client.role !== "admin") {
    renderLicenseAlertBanner(bannerEl, null);
    return;
  }
  try {
    const resp = await client.call("system/license/status", {});
    const out = unwrapClientOrThrow(client, resp) || null;
    renderLicenseAlertBanner(bannerEl, out, openPackagesInstalledTab);
  } catch (_) {
    // Non-fatal during initial boot (e.g. older backend mid-upgrade)
  }
}

function openPackagesInstalledTab() {
  shell.navigateToPage("packages");
  setTimeout(() => bus.emit("packages:open_tab", "installed"), 40);
}

bus.on("license:updated", (data) => {
  const bannerEl = document.getElementById("ent-license-banner");
  if (bannerEl) renderLicenseAlertBanner(bannerEl, data, openPackagesInstalledTab);
});

client._onSessionExpired = () => {
  handleSessionLost("Your SSO session expired. Please sign in again to continue.");
};
bus.on("auth:session_revoked", () => {
  handleSessionLost("Your session was signed out or revoked. Please sign in again.");
});

async function boot() {
  consumeLaunchAuthParams();
  hydrateStaticShellIcons();
  await client.initAuth();
  if (client.authMode === "oidc") _sessionLostMessage = "";
  if (_pendingInviteToken && (client.authMode === "oidc" || (client.authMode === "schnorr" && client.principalId && client.principalId !== "guest" && !client.oidcEnabled))) {
    _pendingInviteToken = "";
    showPortalToast("You are already signed in. Invite links apply only to new unlinked accounts.");
  }
  reconcileUiPreferences();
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
  reconcileUiPreferences();
  updateIdentityPill();
  syncAuthChrome();
  try {
    if (typeof sessionStorage !== "undefined" && sessionStorage.getItem(PAIR_AFTER_LOGOUT_KEY) === "1") {
      sessionStorage.removeItem(PAIR_AFTER_LOGOUT_KEY);
      if (!client.disableLegacySchnorr && client.authMode === "schnorr") {
        openPairModal("generate");
      }
    }
  } catch (_) {}
  shell.loadStickySelections();
  shell.rebuildNavigation();
  refreshSystemMode();
  if (_modeRefreshTimer) clearInterval(_modeRefreshTimer);
  _modeRefreshTimer = setInterval(() => {
    if (client.role && client.role !== "guest") refreshSystemMode();
  }, 60000);
  initRoomStreamWebSocket(bus, client);
  refreshPendingApprovals(client, bus);
  refreshLicenseBanner();
}

boot();
