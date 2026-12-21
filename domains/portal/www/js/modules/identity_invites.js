// SPDX-License-Identifier: Apache-2.0
// Pure-DOM Enterprise OIDC Invites Manager (`ui.identity.invites`).
// Zero innerHTML/outerHTML, zero inline event handlers, zero native dialogs, zero data: SVG URIs.

import { showPortalToast, unwrapClientOrThrow } from "../crypto_edge.js?v=1796500052";
import { createSvgIcon } from "../svg_icons.js?v=1796500052";
import { uiConfirm } from "../ui_chrome.js?v=1796500052";

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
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

function _pill(label, { bg = "var(--bg-subtle)", color = "var(--muted)", border = "var(--border)", icon = "" } = {}) {
  const span = _el("span", "mod-badge");
  span.style.cssText = `display:inline-flex;align-items:center;gap:4px;background:${bg};color:${color};border:1px solid ${border};white-space:nowrap;`;
  if (icon) {
    const ico = createSvgIcon(icon, { size: 11 });
    if (ico) span.appendChild(ico);
  }
  span.appendChild(document.createTextNode(String(label || "")));
  return span;
}

export const INVITE_STATUS_META = {
  pending: { label: "Pending", bg: "var(--status-info-bg)", color: "var(--status-info)", border: "var(--status-info)", icon: "clock" },
  redeemed: { label: "Redeemed", bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "check" },
  revoked: { label: "Revoked", bg: "var(--status-danger-bg)", color: "var(--status-danger)", border: "var(--status-danger-border)", icon: "x" },
  expired: { label: "Expired", bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn-border)", icon: "alert-triangle" }
};

export function computeInviteDisplayStatus(invite, nowMs = Date.now()) {
  const st = String(invite?.status || "pending").trim().toLowerCase();
  if (st !== "pending") return st;
  const expRaw = String(invite?.expires_at || "").trim();
  if (!expRaw) return "pending";
  const expMs = Date.parse(expRaw);
  if (Number.isFinite(expMs) && expMs <= nowMs) return "expired";
  return "pending";
}

export function validateInviteDraft(draft = {}) {
  const roleId = String(draft.role_id || "").trim().toLowerCase();
  if (roleId !== "member" && roleId !== "guest") {
    return { ok: false, error: "Role must be 'member' or 'guest'." };
  }
  const exp = Number(draft.expires_in_hours);
  if (!Number.isInteger(exp) || exp < 1 || exp > 168) {
    return { ok: false, error: "Expiration must be an integer between 1 and 168 hours." };
  }
  const email = String(draft.allowed_email || "").trim().toLowerCase();
  if (email && (email.length > 254 || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email))) {
    return { ok: false, error: "Allowed email must be a valid email address." };
  }
  const note = String(draft.note || "").trim();
  if (note.length > 240) {
    return { ok: false, error: "Note must be 240 characters or fewer." };
  }
  const roomIds = Array.isArray(draft.room_ids)
    ? Array.from(new Set(draft.room_ids.map((r) => String(r || "").trim()).filter(Boolean)))
    : [];
  if (roomIds.length > 25) {
    return { ok: false, error: "Cannot auto-join more than 25 rooms per invite." };
  }
  return {
    ok: true,
    payload: {
      role_id: roleId,
      expires_in_hours: exp,
      allowed_email: email,
      room_ids: roomIds,
      note
    }
  };
}

function _formatIso(isoStr) {
  const s = String(isoStr || "").trim();
  if (!s) return "—";
  return s.replace("T", " ").replace(/\.\d+Z$/, "Z");
}

function _makeCard(iconName, titleText, subtitleText, rightEl = null) {
  const card = _el("div", "inv-card");
  card.style.cssText = "padding:12px 14px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:10px;";
  const hdr = _el("div");
  hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;";
  const left = _el("div");
  left.style.cssText = "display:flex;flex-direction:column;gap:2px;min-width:0;";
  const tRow = _el("div");
  tRow.style.cssText = "display:flex;align-items:center;gap:6px;font-size:0.84rem;font-weight:700;color:var(--text);";
  if (iconName) {
    const ico = createSvgIcon(iconName, { size: 14 });
    if (ico) tRow.appendChild(ico);
  }
  tRow.appendChild(_el("span", "", titleText));
  left.appendChild(tRow);
  if (subtitleText) {
    const sub = _el("div", "", subtitleText);
    sub.style.cssText = "font-size:0.72rem;color:var(--muted);";
    left.appendChild(sub);
  }
  hdr.appendChild(left);
  if (rightEl) hdr.appendChild(rightEl);
  card.appendChild(hdr);
  return card;
}

export function createIdentityInvitesModule({ client, bus }) {
  let container = null;
  let invites = [];
  let rooms = [];
  let authModeSetting = "";
  let loading = false;
  let creating = false;
  let errorMsg = "";
  let oneTimeCreated = null;
  let formRole = "member";
  let formEmail = "";
  let formExpires = 72;
  let formNote = "";
  let formRooms = new Set();
  const unsubs = [];

  function openAuthModeSetting() {
    bus?.setState?.("pendingClassSelect", "identity.auth_mode");
    bus?.switchToModuleTab?.("ui.system.class_explorer", "system_ops");
    setTimeout(() => bus?.emit?.("class_explorer:select", "identity.auth_mode"), 60);
  }

  async function copyInviteUrl(urlText) {
    const txt = String(urlText || "").trim();
    if (!txt) return;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(txt);
        showPortalToast("Invite link copied to clipboard.");
        return;
      }
    } catch (_) {}
    showPortalToast("Select and copy the invite link manually.");
  }

  async function loadAll() {
    if (!container || client.role !== "admin") {
      render();
      return;
    }
    loading = true;
    errorMsg = "";
    render();
    try {
      const [invRes, roomRes, modeRes] = await Promise.all([
        client.call("identity/invite/list", { limit: 200 }),
        client.call("room/public/list", {}).catch(() => null),
        client.call("system/settings/get", { class_path: "identity.auth_mode" }).catch(() => null)
      ]);
      const invOut = unwrapClientOrThrow(client, invRes) || {};
      invites = Array.isArray(invOut.invites) ? invOut.invites : [];
      if (roomRes) {
        try {
          const rOut = unwrapClientOrThrow(client, roomRes) || {};
          const rawRooms = Array.isArray(rOut.rooms) ? rOut.rooms : [];
          rooms = rawRooms.filter((r) => r && r.room_id && String(r.type || "").toLowerCase() === "public");
        } catch (_) {
          rooms = [];
        }
      }
      if (modeRes) {
        try {
          const mOut = unwrapClientOrThrow(client, modeRes) || {};
          authModeSetting = String(mOut.value || "").trim().toLowerCase();
        } catch (_) {
          authModeSetting = String(client.serverAuthMode || "").trim().toLowerCase();
        }
      } else {
        authModeSetting = String(client.serverAuthMode || "").trim().toLowerCase();
      }
    } catch (err) {
      errorMsg = err?.message || "Failed loading OIDC invites.";
      showPortalToast(errorMsg, true);
    } finally {
      loading = false;
      render();
    }
  }

  async function handleCreate() {
    if (creating) return;
    const valid = validateInviteDraft({
      role_id: formRole,
      expires_in_hours: Number(formExpires),
      allowed_email: formEmail,
      room_ids: Array.from(formRooms),
      note: formNote
    });
    if (!valid.ok) {
      showPortalToast(valid.error, true);
      return;
    }
    creating = true;
    render();
    try {
      const resp = await client.call("identity/invite/create", valid.payload);
      const out = unwrapClientOrThrow(client, resp) || {};
      oneTimeCreated = {
        invite_id: String(out.invite_id || ""),
        invite_url: String(out.invite_url || ""),
        role_id: String(out.role_id || valid.payload.role_id),
        allowed_email: String(out.allowed_email || ""),
        expires_at: String(out.expires_at || "")
      };
      formEmail = "";
      formNote = "";
      formRooms = new Set();
      showPortalToast("Single-use invite link created. Copy it now — it is shown only once.");
      await loadAll();
    } catch (err) {
      showPortalToast(err?.message || "Failed creating invite.", true);
    } finally {
      creating = false;
      render();
    }
  }

  async function handleRevoke(inv) {
    const inviteId = String(inv?.invite_id || "").trim();
    if (!inviteId) return;
    const ok = await uiConfirm({
      title: "Revoke Invite Link",
      message: `Revoke pending invite "${inviteId}" (${inv.role_id}${inv.allowed_email ? `, locked to ${inv.allowed_email}` : ""})? Any user with this link will no longer be able to redeem it.`,
      danger: true,
      confirmLabel: "Revoke Invite"
    });
    if (!ok) return;
    try {
      const resp = await client.call("identity/invite/revoke", { invite_id: inviteId });
      unwrapClientOrThrow(client, resp);
      showPortalToast(`Revoked invite ${inviteId}.`);
      await loadAll();
    } catch (err) {
      showPortalToast(err?.message || `Failed revoking invite ${inviteId}.`, true);
    }
  }

  function render() {
    if (!container) return;
    const frag = document.createDocumentFragment();
    const shell = _el("div", "inv-page-shell");
    shell.style.cssText = "display:flex;flex-direction:column;height:100%;min-height:0;overflow:hidden;background:var(--bg-canvas);";

    // Standalone workspace header (hidden inside Enterprise shell via CSS)
    const wsHdr = _el("div", "flock-ws-only-hdr");
    wsHdr.style.cssText = "display:flex;align-items:center;gap:8px;padding:8px 14px;border-bottom:1px solid var(--border);background:var(--bg-panel);font-weight:700;font-size:0.86rem;";
    const wsIco = createSvgIcon("user", { size: 15 });
    if (wsIco) wsHdr.appendChild(wsIco);
    wsHdr.appendChild(_el("span", "", "OIDC Invites"));
    shell.appendChild(wsHdr);

    // Pattern 1 flush 44px page toolbar
    const toolbar = _el("div", "flock-page-toolbar");
    const tbLeft = _el("div");
    tbLeft.style.cssText = "display:flex;align-items:center;gap:8px;min-width:0;";
    tbLeft.appendChild(_pill(`${invites.length} total`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)", icon: "user" }));
    const pendingCount = invites.filter((i) => computeInviteDisplayStatus(i) === "pending").length;
    tbLeft.appendChild(_pill(`${pendingCount} pending`, { bg: "var(--status-info-bg)", color: "var(--status-info)", border: "var(--status-info)", icon: "clock" }));
    toolbar.appendChild(tbLeft);

    const tbRight = _el("div");
    tbRight.style.cssText = "display:flex;align-items:center;gap:6px;flex-shrink:0;";
    tbRight.appendChild(_iconBtn("refresh-cw", loading ? "Loading..." : "Refresh", {
      className: "btn btn-sm btn-ghost inv-refresh-btn",
      disabled: loading,
      handleClick: () => loadAll()
    }));
    toolbar.appendChild(tbRight);
    shell.appendChild(toolbar);

    const scroll = _el("div", "inv-scroll");
    scroll.style.cssText = "flex:1 1 auto;min-height:0;overflow-y:auto;padding:12px 14px;display:flex;flex-direction:column;gap:12px;";

    if (client.role !== "admin") {
      const denied = _el("div", "inv-denied-box");
      denied.style.cssText = "padding:18px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);border-radius:8px;color:var(--status-danger);font-size:0.8rem;";
      denied.textContent = "Administrator access is required to manage OIDC invite links.";
      scroll.appendChild(denied);
      shell.appendChild(scroll);
      frag.appendChild(shell);
      container.replaceChildren(frag);
      return;
    }

    const effAuthMode = authModeSetting || String(client.serverAuthMode || "").trim().toLowerCase();
    if (effAuthMode && effAuthMode !== "oidc") {
      const notice = _el("div", "inv-auth-mode-notice");
      notice.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:9px 12px;background:var(--status-warn-bg);border:1px solid var(--status-warn-border);border-radius:8px;color:var(--status-warn);font-size:0.75rem;";
      const left = _el("div");
      left.style.cssText = "display:flex;align-items:center;gap:8px;flex:1 1 260px;min-width:0;";
      const nIco = createSvgIcon("alert-triangle", { size: 15 });
      if (nIco) left.appendChild(nIco);
      left.appendChild(_el("span", "", `Current auth mode is "${effAuthMode}". Invite links can be prepared now, but recipients can only redeem them when identity.auth_mode is set to "oidc" (or hybrid SSO is enabled).`));
      notice.appendChild(left);
      notice.appendChild(_iconBtn("settings", "Open identity.auth_mode", {
        className: "btn btn-sm btn-ghost inv-open-auth-mode-btn",
        handleClick: openAuthModeSetting
      }));
      scroll.appendChild(notice);
    }

    if (errorMsg) {
      const errBox = _el("div", "inv-error-banner");
      errBox.style.cssText = "display:flex;align-items:center;gap:8px;padding:9px 12px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);border-radius:7px;color:var(--status-danger);font-size:0.75rem;";
      const eIco = createSvgIcon("alert-circle", { size: 14 });
      if (eIco) errBox.appendChild(eIco);
      errBox.appendChild(_el("span", "", errorMsg));
      scroll.appendChild(errBox);
    }

    // One-Time Created Invite Link Banner
    if (oneTimeCreated && oneTimeCreated.invite_url) {
      const onceCard = _el("div", "inv-onetime-banner");
      onceCard.setAttribute("role", "alert");
      onceCard.style.cssText = "display:flex;flex-direction:column;gap:8px;padding:12px 14px;background:var(--status-success-bg);border:1px solid var(--status-success);border-radius:8px;";
      const top = _el("div");
      top.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;";
      const titleWrap = _el("div");
      titleWrap.style.cssText = "display:flex;align-items:center;gap:6px;font-size:0.82rem;font-weight:700;color:var(--status-success);";
      const okIco = createSvgIcon("shield-check", { size: 15 });
      if (okIco) titleWrap.appendChild(okIco);
      titleWrap.appendChild(_el("span", "", `Invite Created (${oneTimeCreated.invite_id}) — Shown Once`));
      top.appendChild(titleWrap);
      top.appendChild(_iconBtn("x", "Dismiss", {
        className: "btn btn-sm btn-ghost inv-onetime-dismiss-btn",
        handleClick: () => {
          oneTimeCreated = null;
          render();
        }
      }));
      onceCard.appendChild(top);

      const warnText = _el("div", "", "Copy this single-use link now. FlockV stores only its SHA-256 hash and cannot retrieve it after you close this banner.");
      warnText.style.cssText = "font-size:0.73rem;color:var(--text);";
      onceCard.appendChild(warnText);

      const urlRow = _el("div");
      urlRow.style.cssText = "display:flex;align-items:center;gap:8px;flex-wrap:wrap;";
      const urlInp = _el("input", "inp inv-onetime-url-input");
      urlInp.type = "text";
      urlInp.readOnly = true;
      urlInp.value = oneTimeCreated.invite_url;
      urlInp.style.cssText = "flex:1 1 280px;font-family:monospace;font-size:0.74rem;";
      urlInp.addEventListener("focus", () => {
        try { urlInp.select(); } catch (_) {}
      });
      urlRow.appendChild(urlInp);
      urlRow.appendChild(_iconBtn("copy", "Copy Link", {
        className: "btn btn-sm inv-copy-link-btn",
        handleClick: () => copyInviteUrl(oneTimeCreated.invite_url)
      }));
      onceCard.appendChild(urlRow);
      scroll.appendChild(onceCard);
    }

    // Create Invite Form Card
    const createCard = _makeCard(
      "plus",
      "Create Single-Use Invite",
      "Issues a cryptographically random 256-bit token stored only as SHA-256. Recipients retain their invited role across logins (oidc_role_sync = false)."
    );
    const grid = _el("div");
    grid.style.cssText = "display:grid;grid-template-columns:repeat(auto-fit, minmax(190px, 1fr));gap:10px;";

    // Role select
    const roleWrap = _el("label");
    roleWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;font-size:0.73rem;color:var(--muted);";
    roleWrap.appendChild(_el("span", "", "Assigned Role"));
    const roleSel = _el("select", "inp inv-role-select");
    for (const [val, txt] of [["member", "Member (standard workspace)"], ["guest", "Guest (limited public access)"]]) {
      const opt = _el("option", "", txt);
      opt.value = val;
      if (formRole === val) opt.selected = true;
      roleSel.appendChild(opt);
    }
    roleSel.addEventListener("change", () => {
      formRole = roleSel.value === "guest" ? "guest" : "member";
      render();
    });
    roleWrap.appendChild(roleSel);
    grid.appendChild(roleWrap);

    // Expiration select
    const expWrap = _el("label");
    expWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;font-size:0.73rem;color:var(--muted);";
    expWrap.appendChild(_el("span", "", "Expires In"));
    const expSel = _el("select", "inp inv-expires-select");
    for (const [hrs, txt] of [[24, "24 hours"], [72, "72 hours (3 days)"], [168, "7 days"]]) {
      const opt = _el("option", "", txt);
      opt.value = String(hrs);
      if (Number(formExpires) === hrs) opt.selected = true;
      expSel.appendChild(opt);
    }
    expSel.addEventListener("change", () => {
      formExpires = Number(expSel.value) || 72;
    });
    expWrap.appendChild(expSel);
    grid.appendChild(expWrap);

    // Allowed email input
    const emailWrap = _el("label");
    emailWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;font-size:0.73rem;color:var(--muted);";
    emailWrap.appendChild(_el("span", "", "Allowed Email (optional, requires verified claim)"));
    const emailInp = _el("input", "inp inv-email-input");
    emailInp.type = "email";
    emailInp.maxLength = 254;
    emailInp.placeholder = "alice@example.com";
    emailInp.value = formEmail;
    emailInp.addEventListener("input", () => {
      formEmail = emailInp.value;
    });
    emailWrap.appendChild(emailInp);
    grid.appendChild(emailWrap);

    // Note input
    const noteWrap = _el("label");
    noteWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;font-size:0.73rem;color:var(--muted);";
    noteWrap.appendChild(_el("span", "", "Note (optional, admin-visible)"));
    const noteInp = _el("input", "inp inv-note-input");
    noteInp.type = "text";
    noteInp.maxLength = 240;
    noteInp.placeholder = "e.g. Q1 contractor onboarding";
    noteInp.value = formNote;
    noteInp.addEventListener("input", () => {
      formNote = noteInp.value;
    });
    noteWrap.appendChild(noteInp);
    grid.appendChild(noteWrap);
    createCard.appendChild(grid);

    // Auto-join public rooms checkboxes
    const roomsWrap = _el("div");
    roomsWrap.style.cssText = "display:flex;flex-direction:column;gap:5px;";
    const roomsLbl = _el("div", "", "Auto-Join Public Rooms (optional)");
    roomsLbl.style.cssText = "font-size:0.73rem;color:var(--muted);";
    roomsWrap.appendChild(roomsLbl);
    if (rooms.length === 0) {
      const noR = _el("div", "", "No public rooms available.");
      noR.style.cssText = "font-size:0.72rem;color:var(--muted);";
      roomsWrap.appendChild(noR);
    } else {
      const chips = _el("div", "inv-rooms-list");
      chips.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;";
      for (const r of rooms) {
        const rid = String(r.room_id || "");
        const lbl = _el("label");
        lbl.style.cssText = "display:inline-flex;align-items:center;gap:5px;padding:4px 8px;border:1px solid var(--border);border-radius:6px;background:var(--bg-elevated);font-size:0.72rem;color:var(--text);cursor:pointer;";
        const cb = _el("input");
        cb.type = "checkbox";
        cb.checked = formRooms.has(rid);
        cb.dataset.roomId = rid;
        cb.addEventListener("change", () => {
          if (cb.checked) formRooms.add(rid);
          else formRooms.delete(rid);
        });
        lbl.appendChild(cb);
        lbl.appendChild(_el("span", "", `${r.name || rid}`));
        chips.appendChild(lbl);
      }
      roomsWrap.appendChild(chips);
    }
    createCard.appendChild(roomsWrap);

    const formFtr = _el("div");
    formFtr.style.cssText = "display:flex;justify-content:flex-end;";
    formFtr.appendChild(_iconBtn("plus", creating ? "Creating..." : "Create Invite Link", {
      className: "btn btn-sm inv-create-btn",
      disabled: creating,
      handleClick: handleCreate
    }));
    createCard.appendChild(formFtr);
    scroll.appendChild(createCard);

    // Invites Table Card
    const listCard = _makeCard(
      "key",
      "Issued Invites",
      "Raw invite tokens and SHA-256 hashes are never returned after creation."
    );
    if (invites.length === 0) {
      const empty = _el("div", "", loading ? "Loading invites..." : "No invites have been issued yet.");
      empty.style.cssText = "padding:16px;text-align:center;color:var(--muted);font-size:0.75rem;border:1px dashed var(--border);border-radius:7px;";
      listCard.appendChild(empty);
    } else {
      const tblWrap = _el("div");
      tblWrap.style.cssText = "overflow-x:auto;";
      const tbl = _el("table", "inv-table");
      tbl.style.cssText = "width:100%;border-collapse:collapse;font-size:0.73rem;";
      const thead = _el("thead");
      const htr = _el("tr");
      for (const h of ["Status", "Invite ID", "Role", "Allowed Email", "Rooms", "Note", "Created / Expires", "Redeemed By", "Action"]) {
        const th = _el("th", "", h);
        th.style.cssText = "text-align:left;padding:6px 8px;border-bottom:1px solid var(--border);color:var(--muted);font-weight:600;white-space:nowrap;";
        htr.appendChild(th);
      }
      thead.appendChild(htr);
      tbl.appendChild(thead);

      const tbody = _el("tbody");
      for (const inv of invites) {
        const effSt = computeInviteDisplayStatus(inv);
        const tone = INVITE_STATUS_META[effSt] || INVITE_STATUS_META.pending;
        const tr = _el("tr");
        tr.dataset.inviteId = String(inv.invite_id || "");

        const tdSt = _el("td");
        tdSt.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
        tdSt.appendChild(_pill(tone.label, tone));
        tr.appendChild(tdSt);

        const tdId = _el("td");
        tdId.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);font-family:monospace;";
        tdId.textContent = String(inv.invite_id || "—");
        tr.appendChild(tdId);

        const tdRole = _el("td");
        tdRole.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
        tdRole.appendChild(_pill(inv.role_id || "—", { bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)" }));
        tr.appendChild(tdRole);

        const tdEmail = _el("td", "", inv.allowed_email || "Any verified");
        tdEmail.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
        tr.appendChild(tdEmail);

        const invRooms = Array.isArray(inv.room_ids) ? inv.room_ids : [];
        const tdRooms = _el("td", "", invRooms.length ? invRooms.join(", ") : "Default");
        tdRooms.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);max-width:180px;overflow-wrap:anywhere;";
        tr.appendChild(tdRooms);

        const tdNote = _el("td", "", inv.note || "—");
        tdNote.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);max-width:180px;overflow-wrap:anywhere;color:var(--muted);";
        tr.appendChild(tdNote);

        const tdDates = _el("td");
        tdDates.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);font-family:monospace;font-size:0.69rem;white-space:nowrap;";
        tdDates.appendChild(_el("div", "", `C: ${_formatIso(inv.created_at)}`));
        tdDates.appendChild(_el("div", "", `E: ${_formatIso(inv.expires_at)}`));
        tr.appendChild(tdDates);

        const tdRed = _el("td", "", inv.redeemed_by_principal ? `${inv.redeemed_by_principal}` : "—");
        tdRed.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);font-family:monospace;font-size:0.7rem;";
        tr.appendChild(tdRed);

        const tdAct = _el("td");
        tdAct.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
        if (effSt === "pending") {
          const revBtn = _iconBtn("x", "Revoke", {
            className: "btn btn-sm btn-ghost inv-revoke-btn",
            style: "color:var(--status-danger);border-color:var(--status-danger-border);",
            title: `Revoke invite ${inv.invite_id}`,
            handleClick: () => handleRevoke(inv)
          });
          revBtn.dataset.inviteId = String(inv.invite_id || "");
          tdAct.appendChild(revBtn);
        } else {
          tdAct.appendChild(_el("span", "", "—"));
        }
        tr.appendChild(tdAct);
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      tblWrap.appendChild(tbl);
      listCard.appendChild(tblWrap);
    }
    scroll.appendChild(listCard);

    shell.appendChild(scroll);
    frag.appendChild(shell);
    container.replaceChildren(frag);
  }

  return {
    mount(el) {
      container = el;
      render();
      loadAll();
      if (bus && typeof bus.on === "function") {
        unsubs.push(bus.on("identity:updated", () => loadAll()));
      }
    },
    unmount() {
      while (unsubs.length > 0) {
        const fn = unsubs.pop();
        try { if (typeof fn === "function") fn(); } catch (_) {}
      }
      container = null;
    }
  };
}
