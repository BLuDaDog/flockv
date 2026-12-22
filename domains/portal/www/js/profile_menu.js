// SPDX-License-Identifier: Apache-2.0
// Pure-DOM protocol-aware Profile Dropdown Menu for the FlockV Enterprise Portal.
// Zero innerHTML/outerHTML, zero inline handlers, zero native dialogs.

import { createSvgIcon } from "./svg_icons.js?v=1796500057";

/**
 * Show the "Pair Device / Link Account" fallback button on the SSO gate overlay
 * only when legacy/local Schnorr device pairing is permitted.
 */
export function shouldShowSsoGatePairButton(client) {
  return Boolean(client && !client.disableLegacySchnorr && client.serverAuthMode !== "oidc");
}

/**
 * Compute header metadata and protocol-aware menu items across all supported
 * auth/session combinations (pure OIDC, pure Schnorr, break-glass, hybrid).
 */
export function computeProfileMenuState(client) {
  const authMode = String(client?.authMode || "schnorr");
  const serverAuthMode = String(client?.serverAuthMode || "schnorr");
  const oidcEnabled = Boolean(client?.oidcEnabled);
  const disableLegacySchnorr = Boolean(client?.disableLegacySchnorr);
  const principalId = String(client?.principalId || "guest");
  const rawDisplayName = String(client?.displayName || principalId || "Guest");
  const rawRole = String(client?.role || "guest");

  const isOidcSess = authMode === "oidc";
  const isUnauth = authMode === "unauthenticated";
  const isBreakGlass = isOidcSess && serverAuthMode === "schnorr";
  const isPureOidc = disableLegacySchnorr || serverAuthMode === "oidc";
  const isGuest = !principalId || principalId === "guest" || rawRole === "guest";

  let displayName = rawDisplayName;
  let role = rawRole;
  let authBadge;

  if (isOidcSess) {
    authBadge = {
      label: isBreakGlass ? "Break-Glass Session" : "Enterprise SSO",
      icon: "shield-check",
      tone: "oidc"
    };
  } else if (isUnauth) {
    displayName = "Not Signed In";
    role = "guest";
    authBadge = {
      label: "SSO Required",
      icon: "lock",
      tone: "warn"
    };
  } else {
    authBadge = {
      label: "Local Auth",
      icon: "shield",
      tone: "local"
    };
  }

  const items = [];

  if (isUnauth) {
    // Pure OIDC (unauthenticated)
    items.push({
      id: "sso_login",
      label: "Sign In with SSO",
      icon: "log-in",
      primary: true
    });
  } else if (isBreakGlass) {
    // Break-Glass session on Schnorr-configured server (or hybrid break-glass)
    items.push({
      id: "profile",
      label: "My Profile",
      icon: "user"
    });
    if (!disableLegacySchnorr && !isGuest) {
      items.push({
        id: "pair",
        label: "Approve Device Pairing",
        icon: "key",
        pairMode: "claim"
      });
    }
    items.push({
      id: "logout",
      label: "Sign Out",
      icon: "log-out",
      danger: true,
      separatorBefore: true
    });
  } else if (isPureOidc && isOidcSess) {
    // Pure OIDC authenticated
    items.push({
      id: "profile",
      label: "My Profile",
      icon: "user"
    });
    items.push({
      id: "logout",
      label: "Sign Out",
      icon: "log-out",
      danger: true,
      separatorBefore: true
    });
  } else if (!oidcEnabled && !disableLegacySchnorr) {
    // Pure Schnorr standard
    items.push({
      id: "profile",
      label: "My Profile",
      icon: "user"
    });
    items.push({
      id: "pair",
      label: isGuest ? "Pair Device / Link Account" : "Approve Device Pairing",
      icon: "key",
      pairMode: isGuest ? "generate" : "claim"
    });
  } else if (oidcEnabled && !disableLegacySchnorr && !isOidcSess) {
    // Hybrid, local Schnorr / visitor
    items.push({
      id: "profile",
      label: "My Profile",
      icon: "user"
    });
    items.push({
      id: "sso_login",
      label: "Sign In with SSO",
      icon: "log-in",
      primary: true
    });
    items.push({
      id: "pair",
      label: isGuest ? "Pair Device / Link Account" : "Approve Device Pairing",
      icon: "key",
      pairMode: isGuest ? "generate" : "claim"
    });
  } else if (isOidcSess && !isGuest) {
    // Hybrid, SSO admin/member
    items.push({
      id: "profile",
      label: "My Profile",
      icon: "user"
    });
    items.push({
      id: "pair",
      label: "Approve Device Pairing",
      icon: "key",
      pairMode: "claim"
    });
    items.push({
      id: "logout",
      label: "Sign Out",
      icon: "log-out",
      danger: true,
      separatorBefore: true
    });
  } else {
    // Hybrid, SSO guest
    items.push({
      id: "profile",
      label: "My Profile",
      icon: "user"
    });
    items.push({
      id: "switch_to_pairing",
      label: "Switch to Device Pairing",
      icon: "key"
    });
    items.push({
      id: "logout",
      label: "Sign Out",
      icon: "log-out",
      danger: true,
      separatorBefore: true
    });
  }

  return {
    header: { displayName, role, authBadge },
    items
  };
}

/**
 * Populate the profile dropdown container with pure-DOM header and menuitem nodes.
 */
export function renderProfileMenu(menuEl, client, actionHandlers = {}) {
  const state = computeProfileMenuState(client);
  const itemButtons = [];
  if (!menuEl) return { state, itemButtons };

  const frag = document.createDocumentFragment();

  const hdr = document.createElement("div");
  hdr.className = "ent-profile-menu-hdr";

  const identityRow = document.createElement("div");
  identityRow.className = "ent-profile-menu-ident";

  const nameEl = document.createElement("div");
  nameEl.className = "ent-profile-menu-name";
  nameEl.textContent = state.header.displayName;

  const roleEl = document.createElement("span");
  roleEl.className = "ent-role-chip";
  roleEl.textContent = state.header.role;

  identityRow.appendChild(nameEl);
  identityRow.appendChild(roleEl);
  hdr.appendChild(identityRow);

  const authPill = document.createElement("div");
  const toneClass = state.header.authBadge.tone === "oidc"
    ? "is-oidc"
    : (state.header.authBadge.tone === "warn" ? "is-warn" : "is-local");
  authPill.className = `ent-profile-menu-auth-pill ${toneClass}`;
  const authIco = createSvgIcon(state.header.authBadge.icon, { size: 12 });
  if (authIco) authPill.appendChild(authIco);
  const authLbl = document.createElement("span");
  authLbl.textContent = state.header.authBadge.label;
  authPill.appendChild(authLbl);
  hdr.appendChild(authPill);

  frag.appendChild(hdr);

  const topSep = document.createElement("div");
  topSep.className = "ent-profile-menu-sep";
  topSep.setAttribute("role", "separator");
  frag.appendChild(topSep);

  for (const item of state.items) {
    if (item.separatorBefore) {
      const sep = document.createElement("div");
      sep.className = "ent-profile-menu-sep";
      sep.setAttribute("role", "separator");
      frag.appendChild(sep);
    }

    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("role", "menuitem");
    const cls = ["ent-profile-menu-item"];
    if (item.primary) cls.push("is-primary");
    if (item.danger) cls.push("is-danger");
    btn.className = cls.join(" ");
    btn.dataset.actionId = item.id;
    btn.setAttribute("data-action-id", item.id);

    const ico = createSvgIcon(item.icon, { size: 14 });
    if (ico) btn.appendChild(ico);

    const lbl = document.createElement("span");
    lbl.textContent = item.label;
    btn.appendChild(lbl);

    btn.addEventListener("click", (ev) => {
      if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
      if (actionHandlers && typeof actionHandlers.handleAction === "function") {
        actionHandlers.handleAction(item);
      } else if (actionHandlers && typeof actionHandlers[item.id] === "function") {
        actionHandlers[item.id](item);
      }
    });

    itemButtons.push(btn);
    frag.appendChild(btn);
  }

  menuEl.replaceChildren(frag);
  return { state, itemButtons };
}

/**
 * Keyboard navigation handler for the profile dropdown menu.
 */
export function handleProfileMenuKeydown(event, ctx = {}) {
  if (!event) return false;
  const key = event.key;
  const menuEl = ctx.menuEl || null;
  const triggerEl = ctx.triggerEl || null;
  const closeMenu = typeof ctx.closeMenu === "function" ? ctx.closeMenu : () => {};

  if (key === "Escape") {
    event.preventDefault?.();
    event.stopPropagation?.();
    closeMenu();
    triggerEl?.focus?.();
    return true;
  }

  if (key === "Tab") {
    closeMenu();
    return false;
  }

  if (!menuEl || (key !== "ArrowDown" && key !== "ArrowUp" && key !== "Home" && key !== "End")) {
    return false;
  }

  const items = Array.from(menuEl.querySelectorAll?.('[role="menuitem"]') || []).filter((el) => !el.disabled);
  if (items.length === 0) return false;

  event.preventDefault?.();
  event.stopPropagation?.();

  const activeEl = typeof document !== "undefined" ? document.activeElement : null;
  const curIdx = items.indexOf(activeEl);
  let nextIdx = 0;

  if (key === "Home") {
    nextIdx = 0;
  } else if (key === "End") {
    nextIdx = items.length - 1;
  } else if (key === "ArrowDown") {
    nextIdx = curIdx >= 0 ? (curIdx + 1) % items.length : 0;
  } else if (key === "ArrowUp") {
    nextIdx = curIdx >= 0 ? (curIdx - 1 + items.length) % items.length : items.length - 1;
  }

  items[nextIdx]?.focus?.();
  return true;
}
