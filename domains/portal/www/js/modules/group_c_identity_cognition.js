// SPDX-License-Identifier: Apache-2.0
// Group C Modules — Identity, Persona, Role & Cognition Studio:
// 1. ui.identity.directory      (flock.persona_directory)      — Scroll-preserving + live auto-refresh (Tracker ID #14)
// 2. ui.identity.visual_card    (flock.persona_visual_card)    — Identity / Persona Visual Card & Self-Admin Lock Protection
// 3. ui.identity.mechanics      (flock.persona_mechanics)      — 7-Axis Cadence, Directives & Profile Binding
// 4. ui.identity.role_list      (flock.role_list)              — Scroll-preserving RBAC/CBAC Role Directory
// 5. ui.identity.role_editor    (flock.role_manager)           — Read-Only Admin Lock, Base Role Lock Toggle & Staged Save
// 6. ui.cognition.profile_list  (flock.cognitive_profile_list) — Scroll-preserving Cognitive Profile Directory
// 7. ui.cognition.profile_editor(flock.cognitive_profile_editor)— Hardware, Context & Sampling Profile Editor

import {
  escapeHtml,
  showPortalToast,
  unwrapAvatarIcon,
  unwrapClientOrThrow
} from "../crypto_edge.js?v=1796500060";
import { buildInferenceTargetOptionsHtml } from "./cognition_workpools.js?v=1796500060";
import {
  LOCAL_INFERENCE_BACKENDS,
  CLOUD_INFERENCE_BACKENDS,
  ALL_INFERENCE_BACKENDS,
  LLAMA_KV_CACHE_TYPES,
  REASONING_EFFORT_LEVELS,
  isCloudBackend,
  getBackendBadgeLabel,
  filterDiscoveredModelsForBackend,
  hostMatchesAllowedHosts,
  buildCognitiveEngineSavePayload
} from "./cognition_engines.js?v=1796500060";
import { attachUniversalExpandButton, uiConfirm, uiPrompt, uiToast } from "../ui_chrome.js?v=1796500060";
import { createSvgIcon, iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500060";

export {
  LOCAL_INFERENCE_BACKENDS,
  CLOUD_INFERENCE_BACKENDS,
  ALL_INFERENCE_BACKENDS,
  LLAMA_KV_CACHE_TYPES,
  REASONING_EFFORT_LEVELS,
  isCloudBackend,
  getBackendBadgeLabel,
  filterDiscoveredModelsForBackend,
  hostMatchesAllowedHosts,
  buildCognitiveEngineSavePayload
};

function parseMeta(raw) {
  if (!raw) return {};
  if (typeof raw === "object") return { ...raw };
  try {
    return JSON.parse(raw);
  } catch (_) {
    return {};
  }
}

export function formatQuotaInputValue(val) {
  if (val === 0) return "0";
  if (val === null || val === undefined || val === "") return "";
  const num = Number(val);
  return Number.isFinite(num) && num >= 0 ? String(Math.trunc(num)) : "";
}

export function parseQuotaInputValue(raw) {
  const trimmed = String(raw ?? "").trim();
  if (!trimmed) return null;
  if (!/^[0-9]{1,15}$/.test(trimmed)) {
    throw new Error("Token quota must be blank (unlimited/inherit) or a non-negative whole integer.");
  }
  const num = Number(trimmed);
  if (!Number.isSafeInteger(num) || num < 0) {
    throw new Error("Token quota must be a valid non-negative integer.");
  }
  return num;
}

export function buildTokenQuotaMeterNode(statusObj) {
  const mkEl = (tag, styleText, text) => {
    const node = document.createElement(tag);
    if (styleText) node.style.cssText = styleText;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };

  const card = mkEl(
    "div",
    "padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:8px;"
  );
  card.dataset.testid = "token-quota-meter";

  if (!statusObj || typeof statusObj !== "object" || !statusObj.principal_id) {
    card.appendChild(mkEl("div", "font-size:0.74rem;color:var(--muted);", "Token usage telemetry unavailable."));
    return card;
  }

  const hdr = mkEl("div", "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;");
  hdr.appendChild(mkEl("span", "font-size:0.72rem;font-weight:700;letter-spacing:0.04em;color:var(--text);", "⚡ TOKEN QUOTA USAGE"));

  const pillsWrap = mkEl("div", "display:flex;align-items:center;gap:5px;flex-wrap:wrap;");
  const enforced = Boolean(statusObj.enabled);
  const modePill = mkEl(
    "span",
    `font-size:0.66rem;padding:2px 7px;border-radius:999px;font-weight:600;border:1px solid ${enforced ? "var(--status-info-border)" : "var(--status-warn-border)"};background:${enforced ? "var(--status-info-bg)" : "var(--status-warn-bg)"};color:${enforced ? "var(--status-info)" : "var(--status-warn)"};`,
    enforced ? "Enforced" : "Monitoring Only"
  );
  const winLabel = statusObj.window === "monthly_utc" ? "Monthly UTC" : "Daily UTC";
  const winPill = mkEl(
    "span",
    "font-size:0.66rem;padding:2px 7px;border-radius:999px;border:1px solid var(--border);color:var(--muted);font-family:monospace;",
    winLabel
  );
  pillsWrap.appendChild(modePill);
  pillsWrap.appendChild(winPill);
  hdr.appendChild(pillsWrap);
  card.appendChild(hdr);

  const isExempt = Boolean(statusObj.exempt);
  const subText = isExempt
    ? `Exempt from blocking (${statusObj.role_id || "exempt"} — ledger metering active)`
    : `Resets ${statusObj.reset_at || "next UTC window"}`;
  card.appendChild(mkEl("div", "font-size:0.7rem;color:var(--muted);", subText));

  const limits = statusObj.limits && typeof statusObj.limits === "object" ? statusObj.limits : {};
  const sources = statusObj.sources && typeof statusObj.sources === "object" ? statusObj.sources : {};
  const used = statusObj.used && typeof statusObj.used === "object" ? statusObj.used : {};
  const remaining = statusObj.remaining && typeof statusObj.remaining === "object" ? statusObj.remaining : {};
  const pctUsed = statusObj.pct_used && typeof statusObj.pct_used === "object" ? statusObj.pct_used : {};

  const buildRow = (label, usedRaw, limitRaw, remRaw, pctRaw, srcLabel) => {
    const row = mkEl("div", "display:flex;flex-direction:column;gap:4px;");
    const top = mkEl("div", "display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:0.73rem;");
    top.appendChild(mkEl("span", "font-weight:600;color:var(--text);", label));

    const usedNum = Number(usedRaw || 0);
    const hasCap = !isExempt && limitRaw !== null && limitRaw !== undefined;
    const limitNum = hasCap ? Number(limitRaw) : null;
    const isBlocked = hasCap && limitNum <= 0;
    const remNum = remRaw !== null && remRaw !== undefined ? Number(remRaw) : Math.max(0, (limitNum || 0) - usedNum);
    const pctNum = isBlocked ? 100 : (hasCap && limitNum > 0 ? Number(pctRaw ?? ((usedNum / limitNum) * 100)) : 0);

    let summary = "";
    if (isExempt) {
      summary = `${usedNum.toLocaleString()} used • Exempt`;
    } else if (!hasCap) {
      summary = `${usedNum.toLocaleString()} used • Unlimited (${srcLabel || "unlimited"})`;
    } else if (isBlocked) {
      summary = `${usedNum.toLocaleString()} / 0 • Blocked (${srcLabel || "role_default"})`;
    } else {
      const pctRounded = Math.round(pctNum * 10) / 10;
      summary = `${usedNum.toLocaleString()} / ${limitNum.toLocaleString()} (${pctRounded}%) • ${remNum.toLocaleString()} left (${srcLabel || "role_default"})`;
    }
    top.appendChild(mkEl("span", "font-family:monospace;font-size:0.7rem;color:var(--muted);", summary));
    row.appendChild(top);

    const track = mkEl("div", "height:6px;border-radius:999px;background:var(--bg-subtle);overflow:hidden;");
    const fillColor = isBlocked || pctNum >= 95 ? "var(--status-danger)" : (pctNum >= 75 ? "var(--status-warn)" : "var(--status-info)");
    const fillPct = hasCap ? Math.min(100, Math.max(0, pctNum)) : 0;
    const fill = mkEl("div", `height:100%;width:${fillPct}%;background:${fillColor};transition:width 0.2s ease;`);
    track.appendChild(fill);
    row.appendChild(track);
    return row;
  };

  card.appendChild(buildRow("Local Inference", used.local, limits.local, remaining.local, pctUsed.local, sources.local));
  card.appendChild(buildRow("Cloud APIs", used.cloud, limits.cloud, remaining.cloud, pctUsed.cloud, sources.cloud));

  if (Array.isArray(statusObj.by_backend) && statusObj.by_backend.length > 0) {
    const bkWrap = mkEl("div", "display:flex;flex-wrap:wrap;gap:5px;margin-top:2px;");
    for (const item of statusObj.by_backend.slice(0, 6)) {
      if (!item || typeof item !== "object") continue;
      const bName = String(item.backend || "unknown");
      const bToks = Number(item.total_tokens || 0).toLocaleString();
      const bCalls = Number(item.calls || 0);
      bkWrap.appendChild(
        mkEl(
          "span",
          "font-size:0.66rem;padding:2px 6px;border-radius:6px;background:var(--bg-panel);border:1px solid var(--border);font-family:monospace;color:var(--muted);",
          `${bName}: ${bToks} (${bCalls})`
        )
      );
    }
    card.appendChild(bkWrap);
  }

  return card;
}

function parseJsonArray(raw) {
  if (Array.isArray(raw)) return [...raw];
  if (typeof raw === "string") {
    try {
      const p = JSON.parse(raw);
      return Array.isArray(p) ? p : [];
    } catch (_) {
      return [];
    }
  }
  return [];
}

const CADENCE_AXES = [
  { key: "candor", label: "Candor", leftPole: "0.00 Diplomatic Tact", rightPole: "1.00 Uncompromising Rigor" },
  { key: "banter", label: "Banter & Wit", leftPole: "0.00 Formal Solemnity", rightPole: "1.00 Playful Banter" },
  { key: "verbosity", label: "Verbosity", leftPole: "0.00 Minimalist Brevity", rightPole: "1.00 Exhaustive Depth" },
  { key: "agency", label: "Autonomous Agency", leftPole: "0.00 Passive Executor", rightPole: "1.00 Proactive Driver" },
  { key: "tone_cadence", label: "Tone Cadence", leftPole: "0.00 Academic Prose", rightPole: "1.00 Punchy Conversational" },
  { key: "epistemic", label: "Epistemic Posture", leftPole: "0.00 Verified Telemetry Only", rightPole: "1.00 Lateral Speculator" },
  { key: "affect", label: "Affect & Empathy", leftPole: "0.00 Clinical Detachment", rightPole: "1.00 Warm Validation" }
];

const CADENCE_PRESETS = {
  balanced: { candor: 0.5, banter: 0.5, verbosity: 0.5, agency: 0.5, tone_cadence: 0.5, epistemic: 0.5, affect: 0.5 },
  archimedes: { candor: 0.95, banter: 0.35, verbosity: 0.65, agency: 0.85, tone_cadence: 0.15, epistemic: 0.2, affect: 0.1 },
  robin: { candor: 0.75, banter: 0.55, verbosity: 0.5, agency: 0.8, tone_cadence: 0.65, epistemic: 0.35, affect: 0.75 },
  goose: { candor: 0.85, banter: 0.9, verbosity: 0.45, agency: 0.75, tone_cadence: 0.8, epistemic: 0.6, affect: 0.5 }
};

// ─── 1. IDENTITY & PERSONA DIRECTORY (ui.identity.directory) ─────────────────
export function createIdentityDirectoryModule({ client, bus }) {
  let container = null;
  let identities = [];
  let roles = [];
  let filterFacet = "all";
  let searchQuery = "";
  let savedScrollTop = 0;
  let directoryLoading = false;

  function selectIdentityById(idOrPath) {
    if (!idOrPath) return false;
    const cleanId = String(idOrPath).trim();
    const found = identities.find(i =>
      i.principal_id === cleanId ||
      i.node_id === cleanId ||
      i.class_path === cleanId ||
      String(cleanId).endsWith("." + i.principal_id)
    );
    if (found) {
      bus.setState("pendingIdentitySelect", null);
      if (filterFacet !== "all") {
        if (filterFacet === "persona" && found.type !== "persona") filterFacet = "all";
        if (filterFacet === "user" && (found.type === "persona" || found.role === "guest")) filterFacet = "all";
        if (filterFacet === "guest" && found.role !== "guest") filterFacet = "all";
      }
      if (searchQuery) searchQuery = "";
      render();
      if (container) {
        container.querySelectorAll("[data-pid]").forEach(b => {
          b.classList.toggle("active", b.dataset.pid === found.principal_id);
        });
        const activeBtn = Array.from(container.querySelectorAll("[data-pid]")).find(b => b.dataset.pid === found.principal_id);
        activeBtn?.scrollIntoView({ block: "nearest" });
      }
      bus.setState("activeIdentity", found);
      bus.emit("identity:selected", found);
      return true;
    }
    return false;
  }

  async function loadDirectory(preferPrincipalId = null) {
    if (!container) return;
    if (client.principalId === "guest" || client.role === "guest") {
      identities = [];
      roles = [];
      bus.setState("allIdentities", identities);
      bus.setState("allRoles", roles);
      return;
    }
    directoryLoading = true;
    const listEl = container.querySelector("#id-list-scroll");
    if (listEl) savedScrollTop = listEl.scrollTop;

    try {
      const resp = await client.call("identity/primitive/list_directory", {});
      const data = client.unwrapResult(resp) || {};
      identities = Array.isArray(data.identities) ? data.identities : [];
      roles = Array.isArray(data.roles) ? data.roles : [];
      bus.setState("allIdentities", identities);
      bus.setState("allRoles", roles);
    } finally {
      directoryLoading = false;
    }

    const pendingId = bus.getState("pendingIdentitySelect");
    if (pendingId && selectIdentityById(pendingId)) {
      return;
    }

    const currentActive = bus.getState("activeIdentity");
    const targetId = preferPrincipalId || (currentActive && currentActive.principal_id) || bus.getState("activeIdentityId") || "";
    const nextActive = identities.find(i => i.principal_id === targetId) || identities[0] || null;
    bus.setState("activeIdentity", nextActive);
    render();
  }

  function openCreateIdentityModal() {
    const modal = document.createElement("div");
    modal.className = "modal-backdrop";
    modal.style.display = "flex";
    const roleOpts = (roles.length ? roles : [
      { role_id: "agent", display_name: "Autonomous Agent Persona" },
      { role_id: "member", display_name: "Authenticated Member" },
      { role_id: "admin", display_name: "System Administrator" },
      { role_id: "guest", display_name: "Public Edge Guest" }
    ]).map(r => `<option value="${escapeHtml(r.role_id)}" ${r.role_id === "agent" ? "selected" : ""}>${escapeHtml(r.display_name || r.role_id)} (${escapeHtml(r.role_id)})</option>`).join("");

    modal.innerHTML = `
      <div class="modal" style="width:460px;">
        <div style="font-weight:700;font-size:0.92rem;">👥 Create New Persona or User Identity</div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
          <div>
            <label>Display Name</label>
            <input id="ni-name" type="text" placeholder="e.g. Socrates or Alice" />
          </div>
          <div>
            <label>Identity Type</label>
            <select id="ni-type">
              <option value="persona" selected>🤖 AI Persona</option>
              <option value="user">👤 Human User / Device</option>
            </select>
          </div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
          <div>
            <label>Principal ID</label>
            <input id="ni-id" type="text" placeholder="ident_socrates" style="font-family:monospace;" />
          </div>
          <div>
            <label>Assigned Role</label>
            <select id="ni-role">${roleOpts}</select>
          </div>
        </div>
        <div>
          <label>Avatar Emoji / Icon</label>
          <input id="ni-icon" type="text" value="🤖" style="width:90px;text-align:center;font-size:1rem;" />
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px;">
          <button id="ni-cancel" class="btn btn-ghost btn-sm" type="button">Cancel</button>
          <button id="ni-create" class="btn btn-sm" type="button">Create Identity</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);

    const nameEl = modal.querySelector("#ni-name");
    const idEl = modal.querySelector("#ni-id");
    const typeEl = modal.querySelector("#ni-type");
    const roleEl = modal.querySelector("#ni-role");
    const iconEl = modal.querySelector("#ni-icon");

    nameEl.addEventListener("input", () => {
      const slug = nameEl.value.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
      if (slug) idEl.value = `ident_${slug}`;
    });

    typeEl.addEventListener("change", () => {
      if (typeEl.value === "persona") {
        roleEl.value = "agent";
        iconEl.value = "🤖";
      } else {
        roleEl.value = "member";
        iconEl.value = "👤";
      }
    });

    modal.querySelector("#ni-cancel").addEventListener("click", () => modal.remove());
    modal.querySelector("#ni-create").addEventListener("click", async () => {
      const display_name = nameEl.value.trim();
      const target_principal_id = idEl.value.trim();
      if (!display_name || !target_principal_id) {
        uiToast("Both Display Name and Principal ID are required.", "error");
        return;
      }
      const identity_type = typeEl.value;
      const target_role = roleEl.value;
      const metadata = {
        avatar_icon: iconEl.value.trim() || (identity_type === "persona" ? "🤖" : "👤"),
        tagline: identity_type === "persona" ? "Autonomous FlockV Persona" : "Workspace Member",
        cognitive_profile_id: "default",
        cadence: { ...CADENCE_PRESETS.balanced },
        npubs: [],
        platform_ids: []
      };
      try {
        const resp = await client.call("identity/primitive/save_identity", {
          target_principal_id,
          display_name,
          identity_type,
          target_role,
          metadata,
          metadata_raw: "JSON:" + JSON.stringify(metadata)
        });
        unwrapClientOrThrow(client, resp);
        modal.remove();
        await loadDirectory(target_principal_id);
        bus.emit("identity:updated", { principal_id: target_principal_id });
        showPortalToast(`Created identity '${display_name}' (${target_principal_id}).`);
      } catch (err) {
        showPortalToast(err?.message || "Failed creating identity", true);
      }
    });
  }

  function render() {
    if (!container) return;
    const prevListEl = container.querySelector("#id-list-scroll");
    if (prevListEl) savedScrollTop = prevListEl.scrollTop;

    const activeIdent = bus.getState("activeIdentity");
    const filtered = identities.filter(item => {
      if (filterFacet === "persona" && item.type !== "persona") return false;
      if (filterFacet === "user" && (item.type === "persona" || item.role === "guest")) return false;
      if (filterFacet === "guest" && item.role !== "guest") return false;
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      return (
        String(item.display_name || "").toLowerCase().includes(q) ||
        String(item.principal_id || "").toLowerCase().includes(q) ||
        String(item.role || "").toLowerCase().includes(q)
      );
    });

    const rowsHtml = filtered.map(item => {
      const meta = parseMeta(item.metadata);
      const isSel = activeIdent && activeIdent.principal_id === item.principal_id;
      const defaultIcon = item.type === "persona" ? "🤖" : (item.role === "admin" ? "🛡️" : (item.role === "guest" ? "👤" : "🔑"));
      const icon = unwrapAvatarIcon(meta.avatar) || unwrapAvatarIcon(meta.avatar_icon) || unwrapAvatarIcon(item.avatar_icon) || defaultIcon;
      const roleColor = item.role === "admin" ? "var(--status-warn)" : (item.role === "agent" ? "var(--status-info)" : (item.role === "member" ? "var(--status-success)" : "var(--muted)"));
      return `
        <button class="room-btn ${isSel ? "active" : ""}" data-pid="${escapeHtml(item.principal_id)}" style="display:flex;flex-direction:column;align-items:stretch;gap:3px;padding:7px 9px;">
          <div style="display:flex;justify-content:space-between;align-items:center;width:100%;">
            <span style="display:flex;align-items:center;gap:6px;font-weight:600;font-size:0.8rem;">
              <span>${escapeHtml(icon)}</span>
              <span>${escapeHtml(item.display_name || item.principal_id)}</span>
            </span>
            <span style="font-size:0.66rem;font-family:monospace;padding:1px 6px;border-radius:999px;border:1px solid ${roleColor}55;color:${roleColor};background:${roleColor}14;">
              ${escapeHtml(item.role)}
            </span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.68rem;color:var(--muted);font-family:monospace;">
            <span>${escapeHtml(item.principal_id)}</span>
            <span>${escapeHtml(item.type)}</span>
          </div>
        </button>
      `;
    }).join("");

    const facets = [
      { id: "all", label: `All (${identities.length})` },
      { id: "persona", label: `Personas (${identities.filter(i => i.type === "persona").length})` },
      { id: "user", label: `Users (${identities.filter(i => i.type !== "persona" && i.role !== "guest").length})` },
      { id: "guest", label: `Guests (${identities.filter(i => i.role === "guest").length})` }
    ];

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;overflow:hidden;">
        <div class="flock-pane-hdr--rail">
          <span class="flock-pane-hdr-label">${iconSpanHtml("users", { size: 13 })} IDENTITIES</span>
          <div style="display:flex;gap:4px;align-items:center;flex-shrink:0;">
            ${client.role === "admin" ? `<button id="id-invite-btn" class="btn btn-sm btn-ghost" type="button" title="Manage OIDC Invite Links" style="white-space:nowrap;flex-shrink:0;">Invite</button><button id="id-new-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ Identity</button>` : ""}
            <button id="id-refresh-btn" class="btn btn-sm btn-ghost" type="button" title="Refresh Directory" style="white-space:nowrap;flex-shrink:0;">↻</button>
          </div>
        </div>
        <div style="flex:1;min-height:0;display:flex;flex-direction:column;padding:8px 10px;gap:8px;overflow:hidden;">
          <div style="position:relative;display:flex;align-items:center;">
            <input id="id-search" type="text" value="${escapeHtml(searchQuery)}" placeholder="Filter name, principal_id, role..." style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.76rem;" />
            ${searchQuery ? `<button id="id-clear-search" type="button" style="position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:0.85rem;">×</button>` : ""}
          </div>
          <div style="display:flex;gap:4px;flex-wrap:wrap;">
            ${facets.map(f => `
              <button type="button" class="btn btn-sm ${filterFacet === f.id ? "" : "btn-ghost"}" data-facet="${f.id}" style="padding:2px 7px;font-size:0.69rem;">
                ${escapeHtml(f.label)}
              </button>
            `).join("")}
          </div>
          <div id="id-list-scroll" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px;">
            ${rowsHtml || `<div style="color:var(--muted);font-size:0.77rem;padding:10px;">No matching identities.</div>`}
          </div>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    const nextListEl = container.querySelector("#id-list-scroll");
    if (nextListEl) nextListEl.scrollTop = savedScrollTop;

    const invBtn = container.querySelector("#id-invite-btn");
    if (invBtn) invBtn.addEventListener("click", () => bus?.switchToModuleTab?.("ui.identity.invites"));
    const newBtn = container.querySelector("#id-new-btn");
    if (newBtn) newBtn.addEventListener("click", openCreateIdentityModal);
    const refBtn = container.querySelector("#id-refresh-btn");
    if (refBtn) refBtn.addEventListener("click", () => loadDirectory());

    const sInput = container.querySelector("#id-search");
    if (sInput) {
      sInput.addEventListener("input", () => {
        searchQuery = sInput.value;
        savedScrollTop = 0;
        render();
        const next = container.querySelector("#id-search");
        if (next) {
          next.focus();
          next.setSelectionRange(next.value.length, next.value.length);
        }
      });
    }
    const clearBtn = container.querySelector("#id-clear-search");
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        searchQuery = "";
        savedScrollTop = 0;
        render();
      });
    }

    container.querySelectorAll("[data-facet]").forEach(btn => {
      btn.addEventListener("click", () => {
        filterFacet = btn.dataset.facet;
        savedScrollTop = 0;
        render();
      });
    });

    // In-place selection toggle so scroll position never jumps on click
    container.querySelectorAll("[data-pid]").forEach(btn => {
      btn.addEventListener("click", () => {
        const found = identities.find(i => i.principal_id === btn.dataset.pid);
        if (found) {
          container.querySelectorAll("[data-pid]").forEach(b => {
            b.classList.toggle("active", b.dataset.pid === found.principal_id);
          });
          bus.setState("activeIdentity", found);
          bus.emit("identity:selected", found);
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      bus.on("identity:updated", (evt) => {
        const pid = evt && evt.principal_id ? evt.principal_id : null;
        loadDirectory(pid);
      });
      bus.on("roles:updated", () => loadDirectory());
      bus.on("identity:select_by_id", (idOrPath) => {
        if (!selectIdentityById(idOrPath)) {
          bus.setState("pendingIdentitySelect", idOrPath);
          if (!directoryLoading) loadDirectory();
        }
      });
      loadDirectory();
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 2. PERSONA / IDENTITY VISUAL CARD (ui.identity.visual_card) ─────────────
export function createPersonaVisualCardModule({ client, bus }) {
  let container = null;
  let selfLoadState = "idle"; // idle | loading | done
  let quotaFetchSeq = 0;
  let unsubs = [];

  // When the card is opened without the Identity Directory (e.g. a non-admin member), hydrate
  // activeIdentity with the caller's own identity row so they can edit their own visual card.
  async function ensureActiveIdentity() {
    if (bus.getState("activeIdentity") || selfLoadState === "loading") return;
    if (!client.principalId || client.principalId === "guest" || client.role === "guest") return;
    selfLoadState = "loading";
    try {
      let identities = [];
      const dirResp = await client.call("identity/primitive/list_directory", {});
      const dirData = client.unwrapResult(dirResp) || {};
      if (Array.isArray(dirData.identities)) {
        identities = dirData.identities;
        if (!bus.getState("allIdentities")) bus.setState("allIdentities", identities);
        if (Array.isArray(dirData.roles) && !(bus.getState("allRoles") || []).length) bus.setState("allRoles", dirData.roles);
      }
      let self = identities.find(i => i.principal_id === client.principalId) || null;
      if (!self) {
        const listResp = await client.call("room/public/list", {});
        const listData = client.unwrapResult(listResp) || {};
        const fromRooms = Array.isArray(listData.identities) ? listData.identities : [];
        self = fromRooms.find(i => i.principal_id === client.principalId) || null;
      }
      if (!self) {
        // Last resort: the caller row hydrated by system.public.bootstrap_workspace
        self = {
          principal_id: client.principalId,
          display_name: client.displayName,
          type: client.identityType || "user",
          role: client.role,
          metadata: { ...(client.identityMetadata || {}) }
        };
      }
      if (!bus.getState("activeIdentity")) bus.setState("activeIdentity", self);
    } finally {
      selfLoadState = "done";
      render();
    }
  }

  function render() {
    if (!container) return;
    const ident = bus.getState("activeIdentity");
    const roles = bus.getState("allRoles") || [];
    if (!ident) {
      const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
      if (!isGuest && selfLoadState !== "done") {
        container.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:0.8rem;">Loading your identity card...</div>`;
        ensureActiveIdentity();
        return;
      }
      container.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:0.8rem;">Select an identity or persona from the Identity Directory to inspect or edit its visual card.</div>`;
      return;
    }

    const meta = parseMeta(ident.metadata);
    const npubs = Array.isArray(meta.npubs) ? [...meta.npubs] : (meta.npub ? [meta.npub] : []);
    const platformsObj = (meta.platforms && typeof meta.platforms === "object" && !Array.isArray(meta.platforms))
      ? { ...meta.platforms }
      : {};
    const externalIdsObj = (meta.external_ids && typeof meta.external_ids === "object" && !Array.isArray(meta.external_ids))
      ? { ...meta.external_ids }
      : {};
    const mergedExternalIds = [];
    const seenExtKeys = new Set();
    for (const [k, v] of Object.entries(externalIdsObj)) {
      const ck = String(k || "").trim().toLowerCase();
      if (!ck || seenExtKeys.has(ck)) continue;
      seenExtKeys.add(ck);
      mergedExternalIds.push({ key: ck, value: String(v ?? "") });
    }
    for (const [k, v] of Object.entries(platformsObj)) {
      const ck = String(k || "").trim().toLowerCase();
      const sv = String(v ?? "").trim();
      if (!ck || !sv || seenExtKeys.has(ck)) continue;
      if (ck === "epic" && seenExtKeys.has("eos") && String(externalIdsObj.eos ?? platformsObj.eos ?? "").trim() === sv) continue;
      seenExtKeys.add(ck);
      mergedExternalIds.push({ key: ck, value: sv });
    }
    let extIdRows = mergedExternalIds.map(item => ({ ...item }));
    const quotaMb = Math.round(Number(meta.quota_bytes || 52428800) / 1048576);
    const isAdmin = client.role === "admin";
    const isSelf = Boolean(client.principalId) && client.principalId !== "guest" && ident.principal_id === client.principalId;
    const canEdit = isAdmin || (isSelf && client.role !== "guest");
    const isSelfAdmin = ident.principal_id === "principal_operator" || (ident.principal_id === client.principalId && ident.role === "admin");
    const icon = unwrapAvatarIcon(meta.avatar) || unwrapAvatarIcon(meta.avatar_icon) || unwrapAvatarIcon(ident.avatar_icon) || "";

    const roleOptions = roles.map(r => `<option value="${escapeHtml(r.role_id)}" ${ident.role === r.role_id ? "selected" : ""}>${escapeHtml(r.display_name || r.role_id)} (${escapeHtml(r.role_id)})</option>`).join("");

    const npubChipsHtml = npubs.map((k, idx) => `
      <span class="tag-pill" style="font-family:monospace;font-size:0.7rem;display:inline-flex;align-items:center;gap:4px;">
        ${iconSpanHtml("key", { size: 11 })} ${escapeHtml(k.length > 24 ? k.slice(0, 14) + "…" + k.slice(-8) : k)}
        ${isAdmin ? `<button type="button" class="vc-del-npub" data-idx="${idx}">×</button>` : ""}
      </span>
    `).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;overflow-y:auto;">
        <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:0;top:0;padding:10px 14px;background:var(--bg-panel);">
          <div style="display:flex;align-items:center;gap:12px;min-width:0;">
            <div style="width:42px;height:42px;border-radius:10px;background:var(--accent-soft);border:1px solid var(--accent-border);display:flex;align-items:center;justify-content:center;font-size:1.45rem;flex-shrink:0;">
              ${escapeHtml(icon)}
            </div>
            <div style="min-width:0;">
              <div style="font-size:0.95rem;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(ident.display_name || ident.principal_id)}</div>
              <div style="font-size:0.71rem;color:var(--muted);font-family:monospace;">${escapeHtml(ident.principal_id)} • type: ${escapeHtml(ident.type)} • role: ${escapeHtml(ident.role)}</div>
              <div style="font-size:0.72rem;color:var(--accent-text);margin-top:1px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(meta.tagline || meta.bio || "")}</div>
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;flex-shrink:0;">
            ${isAdmin && !isSelfAdmin && !isSelf ? `
              <button id="vc-delete-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("trash", { size: 13 })} Delete</button>
            ` : ""}
            ${canEdit ? `
              <button id="vc-save-btn" class="btn btn-sm" type="button" style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${iconSpanHtml("save", { size: 13 })} Save</button>
            ` : ""}
          </div>
        </div>
        <div style="padding:12px 14px 14px 14px;display:flex;flex-direction:column;gap:12px;">

        <div style="display:grid;grid-template-columns:80px minmax(0,1fr) minmax(0,1fr);gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Avatar Icon</label>
            <input id="vc-icon" type="text" value="${escapeHtml(icon)}" ${canEdit ? "" : "disabled"} style="width:100%;box-sizing:border-box;text-align:center;font-size:1.1rem;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px;border-radius:6px;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Display Name</label>
            <input id="vc-name" type="text" value="${escapeHtml(ident.display_name || "")}" ${canEdit ? "" : "disabled"} style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.8rem;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Tagline / Subtitle</label>
            <input id="vc-tagline" type="text" value="${escapeHtml(meta.tagline || "")}" placeholder="e.g. Analytical Systems Architect" ${canEdit ? "" : "disabled"} style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.8rem;margin-top:3px;" />
          </div>
        </div>

        <div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Identity Type</label>
            <select id="vc-type" ${isAdmin ? "" : "disabled"} style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;">
              <option value="persona" ${ident.type === "persona" ? "selected" : ""}>Persona (Agent)</option>
              <option value="user" ${ident.type !== "persona" ? "selected" : ""}>User / Principal</option>
            </select>
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);display:inline-flex;align-items:center;gap:4px;">RBAC / CBAC Role ${isSelfAdmin ? iconSpanHtml("lock", { size: 11 }) : ""}</label>
            <select id="vc-role" ${(isAdmin && !isSelfAdmin) ? "" : "disabled"} title="${isSelfAdmin ? "Your active admin role is protected from self-demotion" : ""}" style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;">
              ${roleOptions}
            </select>
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Artifact Quota (MB)</label>
            <input id="vc-quota" type="number" min="5" max="10240" value="${quotaMb}" ${isAdmin ? "" : "disabled"} style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
          </div>
        </div>

        <div style="padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;">
          <div class="sec-hdr"><span>LINKED BIP-340 DEVICE NPUBS (${npubs.length})</span></div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;">
            ${npubChipsHtml || `<span style="font-size:0.74rem;color:var(--muted);">No device npubs linked yet.</span>`}
          </div>
          ${isAdmin ? `
            <div style="display:flex;gap:6px;margin-top:4px;">
              <input id="vc-add-npub-input" type="text" placeholder="npub1... or 64-char hex pubkey" style="flex:1;min-width:0;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:5px 8px;border-radius:6px;font-family:monospace;font-size:0.74rem;" />
              <button id="vc-add-npub-btn" class="btn btn-sm btn-ghost" type="button" style="white-space:nowrap;">+ Bind Device Key</button>
            </div>
          ` : ""}
        </div>

        <div id="vc-oidc-slot"></div>

        <div id="vc-ext-ids-slot"></div>

        <div id="vc-token-quota-slot"></div>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    const oidcSlot = container.querySelector("#vc-oidc-slot");
    let oidcSyncChk = null;
    let oidcSyncExplicitlyToggled = false;
    const isOidcLinked = Boolean(
      ident.type !== "persona" &&
      meta.oidc &&
      typeof meta.oidc === "object" &&
      !Array.isArray(meta.oidc) &&
      String(meta.oidc.iss || "").trim() &&
      String(meta.oidc.sub || "").trim()
    );
    const isOperator = ident.principal_id === "principal_operator";
    if (oidcSlot && isOidcLinked) {
      const oBox = document.createElement("div");
      oBox.style.cssText = "padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:7px;";
      const oHdr = document.createElement("div");
      oHdr.className = "sec-hdr";
      oHdr.style.cssText = "display:flex;align-items:center;justify-content:flex-start;gap:6px;";
      const sIco = createSvgIcon("shield-check", { size: 12 });
      if (sIco) oHdr.appendChild(sIco);
      oHdr.appendChild(document.createTextNode("ENTERPRISE SSO / OIDC BINDING"));
      oBox.appendChild(oHdr);

      const metaWrap = document.createElement("div");
      metaWrap.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;";
      const issPill = document.createElement("span");
      issPill.className = "tag-pill";
      issPill.style.cssText = "font-family:monospace;font-size:0.7rem;";
      issPill.textContent = `iss: ${String(meta.oidc.iss).trim()}`;
      const subRaw = String(meta.oidc.sub).trim();
      const subPill = document.createElement("span");
      subPill.className = "tag-pill";
      subPill.style.cssText = "font-family:monospace;font-size:0.7rem;";
      subPill.title = subRaw;
      subPill.textContent = `sub: ${subRaw.length > 28 ? `${subRaw.slice(0, 14)}…${subRaw.slice(-8)}` : subRaw}`;
      metaWrap.append(issPill, subPill);
      oBox.appendChild(metaWrap);

      const syncLabel = document.createElement("label");
      syncLabel.style.cssText = "display:flex;align-items:center;gap:6px;font-size:0.75rem;color:var(--text);cursor:pointer;margin-top:2px;";
      oidcSyncChk = document.createElement("input");
      oidcSyncChk.id = "vc-oidc-role-sync";
      oidcSyncChk.type = "checkbox";
      oidcSyncChk.checked = isOperator ? false : (meta.oidc_role_sync !== false);
      oidcSyncChk.disabled = !isAdmin || isOperator;
      syncLabel.appendChild(oidcSyncChk);
      syncLabel.appendChild(document.createTextNode("Sync Role from IdP (oidc_role_sync)"));
      oBox.appendChild(syncLabel);

      const syncNote = document.createElement("div");
      syncNote.id = "vc-oidc-sync-note";
      syncNote.style.cssText = "font-size:0.71rem;color:var(--muted);";
      const updateOidcSyncNote = (customMsg = "") => {
        if (customMsg) {
          syncNote.textContent = customMsg;
          return;
        }
        if (isOperator) {
          syncNote.textContent = "Protected operator account; IdP group role sync is permanently disabled.";
        } else if (oidcSyncChk.checked) {
          syncNote.textContent = "Role synced automatically from IdP group claims on each SSO sign-in.";
        } else {
          syncNote.textContent = "Role managed manually in FlockV; IdP group sync paused.";
        }
      };
      updateOidcSyncNote();
      oBox.appendChild(syncNote);

      oidcSyncChk.addEventListener("change", () => {
        oidcSyncExplicitlyToggled = true;
        updateOidcSyncNote();
      });
      const roleSel = container.querySelector("#vc-role");
      if (roleSel && isAdmin && !isOperator) {
        roleSel.addEventListener("change", () => {
          if (oidcSyncChk.checked) {
            oidcSyncChk.checked = false;
            oidcSyncExplicitlyToggled = false;
            updateOidcSyncNote("Paused automatically because role was changed manually; re-check to re-enable IdP group sync.");
          }
        });
      }
      oidcSlot.replaceChildren(oBox);
    }

    const extSlot = container.querySelector("#vc-ext-ids-slot");
    const readExternalIdsFromUi = () => {
      const next = {};
      for (const row of extIdRows) {
        const ck = String(row.key || "").trim().toLowerCase();
        const cv = String(row.value || "").trim();
        if (!ck || !cv) continue;
        next[ck] = cv;
      }
      return next;
    };
    const renderExtIds = () => {
      if (!extSlot) return;
      const box = document.createElement("div");
      box.style.cssText = "padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:8px;";
      const hdr = document.createElement("div");
      hdr.className = "sec-hdr";
      hdr.style.cssText = "display:flex;justify-content:space-between;align-items:center;gap:6px;";
      const hdrTitle = document.createElement("span");
      hdrTitle.style.cssText = "display:inline-flex;align-items:center;gap:5px;";
      const linkIco = createSvgIcon("plug", { size: 12 });
      if (linkIco) hdrTitle.appendChild(linkIco);
      const countSet = extIdRows.filter(r => r.key.trim() && r.value.trim()).length;
      hdrTitle.appendChild(document.createTextNode(`EXTERNAL IDENTIFIERS (metadata.external_ids • ${countSet} set)`));
      hdr.appendChild(hdrTitle);
      if (isAdmin) {
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.id = "vc-ext-add-btn";
        addBtn.className = "btn btn-sm btn-ghost";
        addBtn.style.cssText = "padding:2px 8px;font-size:0.7rem;white-space:nowrap;";
        addBtn.textContent = "+ Add ID";
        addBtn.addEventListener("click", () => {
          extIdRows.push({ key: "", value: "" });
          renderExtIds();
        });
        hdr.appendChild(addBtn);
      }
      box.appendChild(hdr);

      const dl = document.createElement("datalist");
      dl.id = "vc-ext-key-presets";
      for (const presetKey of ["slack", "teams", "github", "steam", "eos", "handle", "jira", "pagerduty"]) {
        const opt = document.createElement("option");
        opt.value = presetKey;
        dl.appendChild(opt);
      }
      box.appendChild(dl);

      if (!extIdRows.length) {
        const empty = document.createElement("div");
        empty.style.cssText = "font-size:0.74rem;color:var(--muted);";
        empty.textContent = isAdmin ? "No external identifiers linked. Click + Add ID (e.g. slack, teams, github, steam, eos)." : "No external identifiers linked.";
        box.appendChild(empty);
      } else {
        extIdRows.forEach((row, idx) => {
          const rEl = document.createElement("div");
          rEl.className = "vc-ext-id-row";
          rEl.style.cssText = "display:grid;grid-template-columns:130px minmax(0,1fr) auto;gap:6px;align-items:center;";
          const kInp = document.createElement("input");
          kInp.type = "text";
          kInp.className = "vc-ext-key";
          kInp.setAttribute("list", "vc-ext-key-presets");
          kInp.placeholder = "provider (slack)";
          kInp.value = row.key;
          kInp.disabled = !isAdmin;
          kInp.style.cssText = "width:100%;box-sizing:border-box;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:5px 7px;border-radius:6px;font-family:monospace;font-size:0.74rem;";
          kInp.addEventListener("input", () => { row.key = kInp.value; });
          const vInp = document.createElement("input");
          vInp.type = "text";
          vInp.className = "vc-ext-val";
          vInp.placeholder = "external user ID or handle";
          vInp.value = row.value;
          vInp.disabled = !isAdmin;
          vInp.style.cssText = "width:100%;box-sizing:border-box;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:5px 7px;border-radius:6px;font-family:monospace;font-size:0.74rem;";
          vInp.addEventListener("input", () => { row.value = vInp.value; });
          rEl.appendChild(kInp);
          rEl.appendChild(vInp);
          if (isAdmin) {
            const rmBtn = document.createElement("button");
            rmBtn.type = "button";
            rmBtn.className = "btn btn-sm btn-ghost vc-ext-del";
            rmBtn.setAttribute("aria-label", `Remove external ID ${row.key || idx + 1}`);
            rmBtn.style.cssText = "padding:3px 7px;color:var(--status-danger);";
            rmBtn.textContent = "×";
            rmBtn.addEventListener("click", () => {
              extIdRows.splice(idx, 1);
              renderExtIds();
            });
            rEl.appendChild(rmBtn);
          }
          box.appendChild(rEl);
        });
      }
      extSlot.replaceChildren(box);
    };
    renderExtIds();

    // Pure-DOM Token Quota Overrides + Live Status Meter (strict CSP / zero innerHTML)
    const vcQuotaSlot = container.querySelector("#vc-token-quota-slot");
    if (vcQuotaSlot) {
      const mkQ = (tag, styleText, text) => {
        const el = document.createElement(tag);
        if (styleText) el.style.cssText = styleText;
        if (text !== undefined && text !== null) el.textContent = String(text);
        return el;
      };
      if (ident.type === "persona") {
        const note = mkQ(
          "div",
          "padding:8px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;font-size:0.72rem;color:var(--muted);",
          "Token quotas are enforced per invoking human user (not per AI persona)."
        );
        vcQuotaSlot.textContent = "";
        vcQuotaSlot.appendChild(note);
      } else {
        const qBox = mkQ(
          "div",
          "padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:8px;"
        );
        qBox.appendChild(mkQ("div", "font-size:0.72rem;font-weight:700;letter-spacing:0.04em;color:var(--text);", "TOKEN QUOTA OVERRIDES (ADMIN ONLY)"));
        const grid = mkQ("div", "display:grid;grid-template-columns:1fr 1fr auto;gap:8px;align-items:end;");

        const mkField = (id, labelTxt, valRaw) => {
          const wrap = document.createElement("div");
          const lbl = mkQ("label", "font-size:0.69rem;color:var(--muted);display:block;", labelTxt);
          lbl.setAttribute("for", id);
          const inp = document.createElement("input");
          inp.id = id;
          inp.type = "text";
          inp.placeholder = "Inherit Role Default";
          inp.value = formatQuotaInputValue(valRaw);
          inp.disabled = !isAdmin;
          inp.style.cssText = "width:100%;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-family:monospace;font-size:0.76rem;margin-top:3px;";
          wrap.appendChild(lbl);
          wrap.appendChild(inp);
          return wrap;
        };

        grid.appendChild(mkField("vc-quota-local", "Local Token Cap (0=Block)", meta.token_quota_local));
        grid.appendChild(mkField("vc-quota-cloud", "Cloud Token Cap (0=Block)", meta.token_quota_cloud));

        const exWrap = mkQ("label", "display:flex;align-items:center;gap:6px;font-size:0.74rem;color:var(--text);padding:6px 2px;cursor:pointer;");
        const exChk = document.createElement("input");
        exChk.id = "vc-quota-exempt";
        exChk.type = "checkbox";
        exChk.checked = Boolean(meta.token_quota_exempt);
        exChk.disabled = !isAdmin;
        exWrap.appendChild(exChk);
        exWrap.appendChild(document.createTextNode("Exempt"));
        grid.appendChild(exWrap);
        qBox.appendChild(grid);

        const meterSlot = mkQ("div", "");
        qBox.appendChild(meterSlot);

        vcQuotaSlot.textContent = "";
        vcQuotaSlot.appendChild(qBox);

        if ((isAdmin || isSelf) && client.role !== "guest") {
          const seq = ++quotaFetchSeq;
          meterSlot.appendChild(mkQ("div", "font-size:0.71rem;color:var(--muted);", "Loading token quota status..."));
          const reqArgs = isAdmin ? { principal_id: ident.principal_id } : {};
          Promise.resolve(client.call("cognition/quota/status", reqArgs))
            .then((qResp) => {
              if (!container || seq !== quotaFetchSeq) return;
              const statusObj = unwrapClientOrThrow(client, qResp);
              meterSlot.textContent = "";
              meterSlot.appendChild(buildTokenQuotaMeterNode(statusObj));
            })
            .catch(() => {
              if (!container || seq !== quotaFetchSeq) return;
              meterSlot.textContent = "";
            });
        }
      }
    }

    if (!canEdit) return;

    async function persistVisualCard(nextNpubs = npubs) {
      const nameVal = (container.querySelector("#vc-name")?.value || "").trim();
      if (!nameVal || nameVal.length > 64) {
        showPortalToast("Display name is required (1-64 characters).", true);
        return;
      }
      const iconVal = container.querySelector("#vc-icon").value.trim();
      const taglineVal = container.querySelector("#vc-tagline").value.trim();
      let updatedMeta;
      if (isAdmin) {
        let nextLocalQuota = null;
        let nextCloudQuota = null;
        if (ident.type !== "persona") {
          try {
            nextLocalQuota = parseQuotaInputValue(container.querySelector("#vc-quota-local")?.value ?? "");
            nextCloudQuota = parseQuotaInputValue(container.querySelector("#vc-quota-cloud")?.value ?? "");
          } catch (qErr) {
            showPortalToast(qErr?.message || "Invalid token quota input.", true);
            return;
          }
        }
        const nextExternalIds = readExternalIdsFromUi();
        for (const k of Object.keys(nextExternalIds)) {
          if (!/^[a-z0-9_.-]{1,40}$/.test(k)) {
            showPortalToast(`Invalid external ID key '${k}' (use lowercase letters, digits, _, ., -).`, true);
            return;
          }
        }
        const nextPlatforms = { ...platformsObj };
        for (const gk of ["steam", "handle", "eos", "epic"]) {
          if (Object.prototype.hasOwnProperty.call(nextExternalIds, gk)) nextPlatforms[gk] = nextExternalIds[gk];
          else delete nextPlatforms[gk];
        }
        if (nextExternalIds.eos && !nextExternalIds.epic) nextPlatforms.epic = nextExternalIds.eos;
        const mechGetter = bus.getState?.("personaMechanicsDraftGetter");
        const mechPatch = (ident.type === "persona" && typeof mechGetter === "function") ? mechGetter(ident.principal_id) : null;
        updatedMeta = {
          ...meta,
          ...(mechPatch || {}),
          avatar_icon: iconVal,
          avatar: { type: "emoji", value: iconVal },
          tagline: taglineVal,
          npubs: nextNpubs,
          external_ids: nextExternalIds,
          platforms: nextPlatforms,
          quota_bytes: Math.max(5, Number(container.querySelector("#vc-quota").value || 50)) * 1048576
        };
        if (ident.type !== "persona") {
          updatedMeta.token_quota_local = nextLocalQuota;
          updatedMeta.token_quota_cloud = nextCloudQuota;
          updatedMeta.token_quota_exempt = Boolean(container.querySelector("#vc-quota-exempt")?.checked);
        }
        if (isOidcLinked && oidcSyncChk) {
          updatedMeta.oidc_role_sync = Boolean(oidcSyncChk.checked);
        }
      } else {
        // Security (SEC-13): Non-admin self-updates send only editable profile fields.
        updatedMeta = {
          avatar_icon: iconVal,
          avatar: { type: "emoji", value: iconVal },
          tagline: taglineVal
        };
      }
      const targetRole = isAdmin ? (isSelfAdmin ? "admin" : container.querySelector("#vc-role").value) : ident.role;
      const identityType = isAdmin ? container.querySelector("#vc-type").value : (ident.type || "user");
      const savePayload = {
        target_principal_id: ident.principal_id,
        display_name: nameVal,
        identity_type: identityType,
        target_role: targetRole,
        metadata: updatedMeta,
        metadata_raw: "JSON:" + JSON.stringify(updatedMeta)
      };
      if (isAdmin && isOidcLinked && oidcSyncChk) {
        savePayload.oidc_role_sync_explicit = Boolean(oidcSyncExplicitlyToggled && oidcSyncChk.checked);
      }
      try {
        const resp = await client.call("identity/primitive/save_identity", savePayload);
        const out = unwrapClientOrThrow(client, resp);
        if (!out || !out.identity) {
          throw new Error("Save identity returned no identity record.");
        }
        if (isSelf && out.identity.display_name) {
          client.setDisplayName(out.identity.display_name);
        }
        bus.setState("activeIdentity", out.identity);
        bus.emit("identity:updated", out.identity);
        showPortalToast(`Saved identity card for ${out.identity.display_name || ident.principal_id}.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed saving identity card", true);
      }
    }

    container.querySelector("#vc-save-btn").addEventListener("click", () => persistVisualCard());

    const addNpubBtn = container.querySelector("#vc-add-npub-btn");
    if (addNpubBtn) {
      addNpubBtn.addEventListener("click", () => {
        const val = container.querySelector("#vc-add-npub-input").value.trim();
        if (!val) return;
        if (!npubs.includes(val)) npubs.push(val);
        persistVisualCard(npubs);
      });
    }

    container.querySelectorAll(".vc-del-npub").forEach(btn => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.idx);
        const removedNpub = npubs[idx] || "";
        if (!(await uiConfirm({
          title: "Remove Device Key",
          message: `Remove linked device key "${removedNpub}" from "${ident.display_name}"?`,
          confirmLabel: "Remove Key",
          danger: true
        }))) {
          return;
        }
        npubs.splice(idx, 1);
        persistVisualCard(npubs);
      });
    });

    const delBtn = container.querySelector("#vc-delete-btn");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        if (!(await uiConfirm({
          title: "Delete Identity",
          message: `Delete identity "${ident.display_name}" (${ident.principal_id})? Any rooms or workflows owned by this identity will be reassigned to principal_operator.`,
          confirmLabel: "Delete Identity",
          danger: true
        }))) return;
        try {
          const resp = await client.call("identity/primitive/delete_identity", {
            target_principal_id: ident.principal_id
          });
          unwrapClientOrThrow(client, resp);
          bus.setState("activeIdentity", null);
          bus.emit("identity:updated", {});
          showPortalToast(`Deleted identity '${ident.principal_id}'.`);
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting identity", true);
        }
      });
    }
  }

  return {
    mount(el) {
      container = el;
      selfLoadState = "idle";
      bus.setState?.("visualCardMounted", true);
      unsubs = [
        bus.on("state:activeIdentity", render),
        bus.on("identity:selected", render)
      ];
      render();
    },
    unmount() {
      for (const off of unsubs) {
        if (typeof off === "function") off();
      }
      unsubs = [];
      bus.setState?.("visualCardMounted", false);
      container = null;
    }
  };
}

// ─── 3. PERSONA MECHANICS & 7-AXIS CADENCE (ui.identity.mechanics) ───────────
export function createPersonaMechanicsModule({ client, bus }) {
  let container = null;
  let profiles = [];
  let workpools = [];
  let unsubs = [];

  function extractResult(resp) {
    if (!resp || typeof resp !== "object") return {};
    if (typeof client.unwrapResult === "function") return client.unwrapResult(resp) || {};
    return resp.declarative_output || resp.result || resp.data || resp || {};
  }

  async function loadProfilesAndRender() {
    if (!container) return;
    const [wpResp, profResp] = await Promise.all([
      client.call("cognition/workpool/list", {}).catch(() => null),
      client.call("cognition/profile/list", {}).catch(() => null)
    ]);
    const wpData = extractResult(wpResp);
    const profData = extractResult(profResp);
    const rawWps = wpData.workpools?.workpools || wpData.workpools || [];
    const rawProfs = profData.profiles?.profiles || profData.profiles || [];
    workpools = Array.isArray(rawWps) ? rawWps : [];
    profiles = Array.isArray(rawProfs) ? rawProfs : [];
    render();
  }

  function render() {
    if (!container) return;
    const ident = bus.getState("activeIdentity");
    if (!ident) {
      container.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:0.8rem;">Select a Persona or Identity to tune its 7-axis cadence coordinates, directives, and cognitive profile binding.</div>`;
      return;
    }

    const meta = parseMeta(ident.metadata);
    const cadence = { ...CADENCE_PRESETS.balanced, ...(meta.cadence || {}) };
    const directives = meta.biography || meta.directives || meta.bio || "";
    function buildConstellationSvg(cad) {
      const cx = 140, cy = 120, maxR = 68;
      const n = CADENCE_AXES.length;
      const shortLabels = {
        candor: "Candor",
        banter: "Banter",
        verbosity: "Verbosity",
        agency: "Agency",
        tone_cadence: "Tone",
        epistemic: "Epistemic",
        affect: "Affect"
      };
      let rings = "";
      for (const frac of [0.25, 0.5, 0.75, 1.0]) {
        const pts = CADENCE_AXES.map((_, i) => {
          const a = (2 * Math.PI * i) / n - Math.PI / 2;
          return `${(cx + maxR * frac * Math.cos(a)).toFixed(1)},${(cy + maxR * frac * Math.sin(a)).toFixed(1)}`;
        }).join(" ");
        rings += `<polygon points="${pts}" fill="none" stroke="var(--border)" stroke-width="1" />`;
      }
      let spokes = "";
      const polyPts = [];
      let dots = "";
      CADENCE_AXES.forEach((ax, i) => {
        const a = (2 * Math.PI * i) / n - Math.PI / 2;
        const cosA = Math.cos(a);
        const sinA = Math.sin(a);
        const xEnd = cx + maxR * cosA;
        const yEnd = cy + maxR * sinA;
        const lx = cx + (maxR + 14) * cosA;
        const ly = cy + (maxR + 14) * sinA;
        const anchor = Math.abs(cosA) < 0.2 ? "middle" : (cosA > 0 ? "start" : "end");
        const val = Math.max(0, Math.min(1, Number(cad[ax.key] ?? 0.5)));
        const vx = cx + maxR * val * cosA;
        const vy = cy + maxR * val * sinA;
        polyPts.push(`${vx.toFixed(1)},${vy.toFixed(1)}`);
        spokes += `<line x1="${cx}" y1="${cy}" x2="${xEnd.toFixed(1)}" y2="${yEnd.toFixed(1)}" stroke="var(--bg-subtle)" stroke-width="1" />`;
        spokes += `<text x="${lx.toFixed(1)}" y="${(ly + 3).toFixed(1)}" text-anchor="${anchor}" fill="var(--muted)" font-size="10" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">${shortLabels[ax.key] || ax.label}</text>`;
        dots += `<circle cx="${vx.toFixed(1)}" cy="${vy.toFixed(1)}" r="3.5" fill="var(--status-info)" stroke="var(--bg-panel)" stroke-width="1.2" />`;
      });
      return `<svg viewBox="0 0 280 240" style="width:100%;max-width:260px;height:auto;flex-shrink:0;overflow:visible;">${rings}${spokes}<polygon points="${polyPts.join(" ")}" fill="var(--status-info-bg)" stroke="var(--status-info)" stroke-width="2" />${dots}</svg>`;
    }
    const activeProfileId = meta.cognitive_profile_id || "default";
    const aliases = Array.isArray(meta.aliases) ? meta.aliases.join(", ") : (meta.aliases || "");
    const canEdit = client.role === "admin";

    const profileOpts = buildInferenceTargetOptionsHtml(workpools, profiles, activeProfileId);

    const slidersHtml = CADENCE_AXES.map(axis => {
      const val = Number(cadence[axis.key] ?? 0.5);
      return `
        <div style="padding:7px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:7px;display:flex;flex-direction:column;gap:3px;">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <b style="font-size:0.76rem;">${escapeHtml(axis.label)} <code style="color:var(--accent-text);font-size:0.68rem;">(${escapeHtml(axis.key)})</code></b>
            <span id="pm-val-${axis.key}" style="font-family:monospace;font-size:0.76rem;font-weight:700;color:var(--status-info);">${val.toFixed(2)}</span>
          </div>
          <input type="range" class="pm-slider" data-axis="${axis.key}" min="0" max="1" step="0.05" value="${val}" ${canEdit ? "" : "disabled"} style="width:100%;accent-color:var(--accent);" />
          <div style="display:flex;justify-content:space-between;font-size:0.66rem;color:var(--muted);">
            <span>${escapeHtml(axis.leftPole)}</span>
            <span>${escapeHtml(axis.rightPole)}</span>
          </div>
        </div>
      `;
    }).join("");

    const showStandaloneSave = !bus.getState?.("visualCardMounted");
    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;overflow-y:auto;">
        <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:0;top:0;padding:10px 12px;background:var(--bg-panel);">
          <div class="flock-sticky-hdr-main">
            <div style="font-weight:700;font-size:0.86rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("sliders", { size: 15 })} Persona Mechanics — ${escapeHtml(ident.display_name)}</div>
            <div style="font-size:0.7rem;color:var(--muted);">7-Axis Cadence Calibration, Directives & Workpool Binding</div>
          </div>
          ${canEdit ? `
            <div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center;">
              <button type="button" class="btn btn-sm btn-ghost pm-preset" data-preset="balanced">0.50 Baseline</button>
              <button type="button" class="btn btn-sm btn-ghost pm-preset" data-preset="archimedes">Archimedes</button>
              <button type="button" class="btn btn-sm btn-ghost pm-preset" data-preset="robin">Robin</button>
              <button type="button" class="btn btn-sm btn-ghost pm-preset" data-preset="goose">Goose</button>
              ${showStandaloneSave ? `<button id="pm-save-btn" class="btn btn-sm" type="button" style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${iconSpanHtml("save", { size: 13 })} Save</button>` : ""}
            </div>
          ` : ""}
        </div>
        <div style="padding:12px;display:flex;flex-direction:column;gap:10px;">

        <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Workpool</label>
            <select id="pm-profile" ${canEdit ? "" : "disabled"} style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;">
              ${profileOpts}
            </select>
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">@Mention Aliases (comma-separated)</label>
            <input id="pm-aliases" type="text" value="${escapeHtml(aliases)}" placeholder="e.g. arc, archimedes" ${canEdit ? "" : "disabled"} style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;font-family:monospace;margin-top:3px;" />
          </div>
        </div>

        <div style="display:flex;flex-wrap:wrap;gap:14px;align-items:center;padding:12px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;">
          <div style="display:flex;flex-direction:column;gap:4px;flex:1 1 240px;min-width:220px;">
            <label style="font-size:0.72rem;color:var(--muted);font-weight:700;">Biography & Core System Directives (<code>metadata.biography</code>)</label>
            <textarea id="pm-directives" rows="7" ${canEdit ? "" : "disabled"} placeholder="Persona biography & operational directives injected into <context_envelope>..." style="width:100%;box-sizing:border-box;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:8px;border-radius:6px;font-size:0.77rem;line-height:1.45;">${escapeHtml(directives)}</textarea>
          </div>
          <div style="display:flex;flex-direction:column;align-items:center;flex:0 0 260px;min-width:240px;margin:0 auto;">
            <div style="font-size:0.65rem;color:var(--muted);font-family:monospace;margin-bottom:4px;">7-AXIS CONSTELLATION</div>
            <div id="pm-radar-wrap" style="width:100%;display:flex;justify-content:center;">${buildConstellationSvg(cadence)}</div>
          </div>
        </div>

        <div class="sec-hdr"><span>7-AXIS CADENCE COORDINATES [0.00 .. 1.00]</span></div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:6px;">
          ${slidersHtml}
        </div>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);
    const pmDirTa = container.querySelector("#pm-directives");
    if (pmDirTa) attachUniversalExpandButton(pmDirTa, { title: `Persona Directives — ${ident.display_name}`, language: "markdown", readOnly: !canEdit });

    function refreshRadarFromSliders() {
      const cur = {};
      container.querySelectorAll(".pm-slider").forEach(s => { cur[s.dataset.axis] = Number(s.value); });
      const rw = container.querySelector("#pm-radar-wrap");
      if (rw) rw.innerHTML = buildConstellationSvg(cur);
    }
    container.querySelectorAll(".pm-slider").forEach(sl => {
      sl.addEventListener("input", () => {
        const key = sl.dataset.axis;
        const lbl = container.querySelector(`#pm-val-${key}`);
        if (lbl) lbl.textContent = Number(sl.value).toFixed(2);
        refreshRadarFromSliders();
      });
    });

    container.querySelectorAll(".pm-preset").forEach(btn => {
      btn.addEventListener("click", () => {
        const p = CADENCE_PRESETS[btn.dataset.preset];
        if (!p) return;
        Object.entries(p).forEach(([k, v]) => {
          const sl = container.querySelector(`.pm-slider[data-axis="${k}"]`);
          const lbl = container.querySelector(`#pm-val-${k}`);
          if (sl) sl.value = v;
          if (lbl) lbl.textContent = Number(v).toFixed(2);
        });
        refreshRadarFromSliders();
      });
    });

    const saveBtn = container.querySelector("#pm-save-btn");
    if (saveBtn) {
      saveBtn.addEventListener("click", async () => {
        const nextCadence = {};
        container.querySelectorAll(".pm-slider").forEach(sl => {
          nextCadence[sl.dataset.axis] = Number(sl.value);
        });
        const aliasArr = container.querySelector("#pm-aliases").value
          .split(",")
          .map(s => s.trim().replace(/^@/, ""))
          .filter(Boolean);

        const updatedMeta = {
          ...meta,
          cognitive_profile_id: container.querySelector("#pm-profile").value,
          aliases: aliasArr,
          biography: container.querySelector("#pm-directives").value.trim(),
          directives: container.querySelector("#pm-directives").value.trim(),
          cadence: nextCadence
        };

        try {
          const resp = await client.call("identity/primitive/save_identity", {
            target_principal_id: ident.principal_id,
            display_name: ident.display_name,
            identity_type: ident.type,
            target_role: ident.role,
            metadata: updatedMeta,
            metadata_raw: "JSON:" + JSON.stringify(updatedMeta)
          });
          const out = unwrapClientOrThrow(client, resp);
          if (!out || !out.identity) {
            throw new Error("Save persona mechanics returned no identity record.");
          }
          bus.setState("activeIdentity", out.identity);
          bus.emit("identity:updated", out.identity);
          showPortalToast(`Saved mechanics for ${ident.display_name}.`);
        } catch (err) {
          showPortalToast(err?.message || "Failed saving persona mechanics", true);
        }
      });
    }
  }

  const mechanicsDraftGetter = (expectedPid) => {
    if (!container) return null;
    const active = bus.getState("activeIdentity");
    if (!active || active.type !== "persona" || (expectedPid && active.principal_id !== expectedPid)) return null;
    const profEl = container.querySelector("#pm-profile");
    const aliasEl = container.querySelector("#pm-aliases");
    const dirEl = container.querySelector("#pm-directives");
    if (!profEl && !dirEl) return null;
    const nextCadence = {};
    container.querySelectorAll(".pm-slider").forEach(sl => {
      nextCadence[sl.dataset.axis] = Number(sl.value);
    });
    const aliasArr = (aliasEl?.value || "")
      .split(",")
      .map(s => s.trim().replace(/^@/, ""))
      .filter(Boolean);
    const dirText = (dirEl?.value || "").trim();
    return {
      cognitive_profile_id: profEl?.value || "default",
      aliases: aliasArr,
      biography: dirText,
      directives: dirText,
      cadence: nextCadence
    };
  };

  return {
    mount(el) {
      container = el;
      bus.setState?.("personaMechanicsDraftGetter", mechanicsDraftGetter);
      unsubs = [
        bus.on("state:activeIdentity", render),
        bus.on("identity:selected", render),
        bus.on("cognition:profiles:updated", loadProfilesAndRender),
        bus.on("cognition:workpools:updated", loadProfilesAndRender)
      ];
      loadProfilesAndRender();
    },
    unmount() {
      for (const off of unsubs) {
        if (typeof off === "function") off();
      }
      unsubs = [];
      if (bus.getState?.("personaMechanicsDraftGetter") === mechanicsDraftGetter) {
        bus.setState?.("personaMechanicsDraftGetter", null);
      }
      container = null;
    }
  };
}

// ─── 4. ROLE DIRECTORY (ui.identity.role_list) ───────────────────────────────
export function createRoleListModule({ client, bus }) {
  let container = null;
  let roles = [];
  let searchQuery = "";
  let savedScrollTop = 0;

  async function loadRoles(preferRoleId = null) {
    if (!container) return;
    const prevList = container.querySelector("#rl-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;

    const resp = await client.call("identity/primitive/list_roles", {});
    const data = client.unwrapResult(resp) || {};
    roles = Array.isArray(data.roles) ? data.roles : [];
    bus.setState("allRoles", roles);
    bus.setState("roleCatalogWorkflows", Array.isArray(data.workflows) ? data.workflows : []);
    bus.setState("roleCatalogUiModules", Array.isArray(data.ui_modules) ? data.ui_modules : []);

    const cur = bus.getState("activeRole");
    const targetId = preferRoleId || (cur && cur.role_id) || bus.getState("activeRoleId") || "agent";
    const nextRole = roles.find(r => r.role_id === targetId) || roles[0] || null;
    bus.setState("activeRole", nextRole);
    render();
  }

  async function promptNewOrCloneRole(sourceRole = null) {
    const roleId = await uiPrompt({
      title: sourceRole ? "Clone Role" : "New Role",
      message: sourceRole ? `Clone role "${sourceRole.role_id}" as new role_id:` : "New Role ID (lowercase slug, e.g. teacher or moderator):",
      defaultValue: sourceRole ? `${sourceRole.role_id === "admin" ? "custom_admin" : sourceRole.role_id + "_copy"}` : "",
      confirmLabel: "Next"
    });
    if (!roleId || !roleId.trim()) return;
    const cleanId = roleId.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_");
    if (cleanId === "admin") {
      showPortalToast("The 'admin' role ID is reserved and read-only. Choose a custom role ID.", true);
      return;
    }
    const displayName = await uiPrompt({
      title: "Role Display Name",
      message: "Enter display name for this role:",
      defaultValue: sourceRole ? `${sourceRole.display_name} (Copy)` : cleanId.toUpperCase(),
      confirmLabel: "Create Role"
    });
    if (!displayName) return;

    const caps = sourceRole ? parseJsonArray(sourceRole.capabilities) : ["workflow.room.public.*", "ui.room.list", "ui.room.chat"];
    const approvals = sourceRole ? parseJsonArray(sourceRole.require_approval_for) : [];

    try {
      const resp = await client.call("identity/primitive/save_role", {
        target_role_id: cleanId,
        display_name: displayName.trim(),
        description: sourceRole ? sourceRole.description : "Custom CBAC Role",
        capabilities: caps,
        capabilities_raw: "JSON:" + JSON.stringify(caps),
        require_approval_for: approvals,
        require_approval_for_raw: "JSON:" + JSON.stringify(approvals)
      });
      unwrapClientOrThrow(client, resp);
      await loadRoles(cleanId);
      bus.emit("roles:updated");
      showPortalToast(`Saved role '${cleanId}'.`);
    } catch (err) {
      showPortalToast(err?.message || "Failed creating role", true);
    }
  }

  function render() {
    if (!container) return;
    const prevList = container.querySelector("#rl-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;

    const activeRole = bus.getState("activeRole");
    const filtered = roles.filter(r => {
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      return (
        String(r.role_id || "").toLowerCase().includes(q) ||
        String(r.display_name || "").toLowerCase().includes(q) ||
        String(r.description || "").toLowerCase().includes(q)
      );
    });

    const listHtml = filtered.map(r => {
      const caps = parseJsonArray(r.capabilities);
      const gates = parseJsonArray(r.require_approval_for);
      const isSel = activeRole && activeRole.role_id === r.role_id;
      const isCore = ["admin", "agent", "member", "guest"].includes(r.role_id);
      return `
        <button class="room-btn ${isSel ? "active" : ""}" data-rid="${escapeHtml(r.role_id)}" style="display:flex;flex-direction:column;align-items:stretch;gap:3px;padding:8px 10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <span style="font-weight:700;font-size:0.8rem;display:inline-flex;align-items:center;gap:5px;">
              ${iconSpanHtml(r.role_id === "admin" ? "lock" : (isCore ? "shield" : "key"), { size: 13 })} ${escapeHtml(r.display_name || r.role_id)}
            </span>
            <span style="font-family:monospace;font-size:0.68rem;color:var(--muted);">${Number(r.member_count || 0)} principals</span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.68rem;color:var(--muted);font-family:monospace;">
            <span>id: ${escapeHtml(r.role_id)}</span>
            <span>${caps.includes("*") ? "ALL (*)" : `${caps.length} caps`} • ${gates.length} HITL</span>
          </div>
        </button>
      `;
    }).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;overflow:hidden;">
        <div class="flock-pane-hdr--rail">
          <span class="flock-pane-hdr-label" style="min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${iconSpanHtml("shield", { size: 13 })} ROLES (${roles.length})</span>
          <div style="display:flex;gap:4px;flex-shrink:0;align-items:center;">
            ${client.role === "admin" ? `
              <button id="rl-clone-btn" class="btn btn-sm btn-ghost" type="button" title="Clone Selected Role" style="white-space:nowrap;flex-shrink:0;">${iconSpanHtml("copy", { size: 12 })}</button>
              <button id="rl-new-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ Role</button>
            ` : ""}
            <button id="rl-refresh-btn" class="btn btn-sm btn-ghost" type="button" title="Refresh roles" style="white-space:nowrap;flex-shrink:0;">${iconSpanHtml("refresh-cw", { size: 12 })}</button>
          </div>
        </div>
        <div style="flex:1;min-height:0;display:flex;flex-direction:column;padding:8px 10px;gap:8px;overflow:hidden;">
          <div style="position:relative;display:flex;align-items:center;">
            <input id="rl-search" type="text" value="${escapeHtml(searchQuery)}" placeholder="Search roles..." style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.76rem;" />
            ${searchQuery ? `<button id="rl-clear" type="button" style="position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;">×</button>` : ""}
          </div>
          <div id="rl-list-scroll" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px;">
            ${listHtml || `<div style="color:var(--muted);font-size:0.76rem;padding:8px;">No roles found.</div>`}
          </div>
        </div>
      </div>
    `;

    const nextList = container.querySelector("#rl-list-scroll");
    if (nextList) nextList.scrollTop = savedScrollTop;
    hydrateSvgIcons(container);

    const newBtn = container.querySelector("#rl-new-btn");
    if (newBtn) newBtn.addEventListener("click", () => promptNewOrCloneRole(null));
    const cloneBtn = container.querySelector("#rl-clone-btn");
    if (cloneBtn) cloneBtn.addEventListener("click", () => promptNewOrCloneRole(activeRole));
    container.querySelector("#rl-refresh-btn").addEventListener("click", () => loadRoles());

    const sInput = container.querySelector("#rl-search");
    sInput.addEventListener("input", () => {
      searchQuery = sInput.value;
      savedScrollTop = 0;
      render();
      const next = container.querySelector("#rl-search");
      if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
    });
    const clr = container.querySelector("#rl-clear");
    if (clr) clr.addEventListener("click", () => { searchQuery = ""; savedScrollTop = 0; render(); });

    container.querySelectorAll("[data-rid]").forEach(btn => {
      btn.addEventListener("click", () => {
        const found = roles.find(r => r.role_id === btn.dataset.rid);
        if (found) {
          container.querySelectorAll("[data-rid]").forEach(b => {
            b.classList.toggle("active", b.dataset.rid === found.role_id);
          });
          bus.setState("activeRole", found);
          bus.emit("role:selected", found);
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      bus.on("roles:updated", () => loadRoles());
      loadRoles();
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 5. ROLE & CAPABILITY EDITOR (ui.identity.role_editor) ───────────────────
export function createRoleEditorModule({ client, bus }) {
  let container = null;
  let activeTab = bus.getState("roleEditorTab") || "capabilities";
  let currentRoleId = null;
  let draftCaps = [];
  let draftApprovals = [];
  let draftName = "";
  let draftDesc = "";
  let draftQuotaLocal = "";
  let draftQuotaCloud = "";
  let isDirty = false;
  let unlockedBaseRoles = new Set(); // Base roles (agent, member, guest) require explicit unlock; 'admin' is permanently read-only

  const QUICK_DOMAIN_STEMS = [
    "workflow.*",
    "workflow.room.*",
    "workflow.room.public.*",
    "workflow.cognition.*",
    "workflow.household.*",
    "workflow.identity.public.*",
    "workflow.system.public.bootstrap_workspace",
    "substrate.inference.*",
    "substrate.hypervisor.list_containers",
    "substrate.hypervisor.list_monitors",
    "substrate.hypervisor.start_monitor",
    "substrate.hypervisor.stop_monitor",
    "substrate.hypervisor.tcp_send",
    "substrate.hypervisor.exec_in_container",
    "substrate.hypervisor.get_host_telemetry",
    "substrate.database.query",
    "workflow.gameserver.instance.exec",
    "workflow.gameserver.engine.search",
    "state.*.read",
    "state.room.*",
    "state.cognition.*",
    "state.household.*",
    "ui.room.*",
    "ui.workflow.*",
    "ui.identity.*",
    "ui.cognition.*",
    "ui.system.*"
  ];

  const COMMON_APPROVAL_GATES = [
    "hypervisor.spawn_container",
    "hypervisor.stop_container",
    "hypervisor.destroy_container",
    "hypervisor.tcp_send",
    "hypervisor.exec_in_container",
    "substrate.hypervisor.spawn_container",
    "substrate.hypervisor.stop_container",
    "substrate.hypervisor.destroy_container",
    "substrate.hypervisor.tcp_send",
    "substrate.hypervisor.exec_in_container",
    "database.execute",
    "substrate.database.execute",
    "gameserver.instance.launch",
    "gameserver.instance.stop",
    "gameserver.instance.exec",
    "workflow.save_workflow",
    "workflow.delete_workflow"
  ];

  function syncDraftFromRole(role, force = false) {
    if (!role) return;
    if (force || role.role_id !== currentRoleId) {
      currentRoleId = role.role_id;
      draftCaps = parseJsonArray(role.capabilities);
      draftApprovals = parseJsonArray(role.require_approval_for);
      draftName = role.display_name || role.role_id;
      draftDesc = role.description || "";
      draftQuotaLocal = formatQuotaInputValue(role.token_quota_local);
      draftQuotaCloud = formatQuotaInputValue(role.token_quota_cloud);
      isDirty = false;
    }
  }

  function render() {
    if (!container) return;
    const role = bus.getState("activeRole");
    if (!role) {
      container.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:0.8rem;">Select a role from the Role Directory to inspect or edit its dot-stem capabilities and HITL approval gates.</div>`;
      return;
    }

    syncDraftFromRole(role, false);

    const uiModules = bus.getState("roleCatalogUiModules") || [];
    const isAdminRole = role.role_id === "admin";
    const isBaseSystemRole = ["admin", "agent", "member", "guest"].includes(role.role_id);
    const isLocked = isAdminRole || (isBaseSystemRole && !unlockedBaseRoles.has(role.role_id));
    const canEdit = client.role === "admin" && !isLocked;

    const capPillsHtml = draftCaps.map((c, idx) => `
      <span class="tag-pill" style="font-family:monospace;font-size:0.72rem;background:var(--status-info-bg);border-color:var(--status-info-border);color:var(--status-info);">
        ✓ ${escapeHtml(c)}
        ${canEdit ? `<button type="button" class="re-del-cap" data-idx="${idx}">×</button>` : ""}
      </span>
    `).join("");

    const approvalPillsHtml = draftApprovals.map((g, idx) => `
      <span class="tag-pill" style="font-family:monospace;font-size:0.72rem;background:var(--status-warn-bg);border-color:var(--status-warn-border);color:var(--status-warn);">
        🛑 ${escapeHtml(g)}
        ${canEdit ? `<button type="button" class="re-del-gate" data-idx="${idx}">×</button>` : ""}
      </span>
    `).join("");

    const quickStemButtons = QUICK_DOMAIN_STEMS.map(stem => {
      const active = draftCaps.includes(stem) || draftCaps.includes("*");
      return `
        <button type="button" class="btn btn-sm ${active ? "" : "btn-ghost"} re-toggle-stem" data-stem="${escapeHtml(stem)}" ${canEdit ? "" : "disabled"} style="font-family:monospace;font-size:0.7rem;padding:3px 8px;">
          ${active ? "✓ " : "+ "}${escapeHtml(stem)}
        </button>
      `;
    }).join("");

    const uiStemButtons = uiModules.map(m => {
      const stem = m.class_path;
      const active = draftCaps.includes(stem) || draftCaps.includes("*");
      return `
        <button type="button" class="btn btn-sm ${active ? "" : "btn-ghost"} re-toggle-stem" data-stem="${escapeHtml(stem)}" ${canEdit ? "" : "disabled"} style="font-family:monospace;font-size:0.69rem;padding:2px 7px;" title="${escapeHtml(m.title)}">
          ${active ? "✓ " : "+ "}${escapeHtml(stem)}
        </button>
      `;
    }).join("");

    const gateButtons = COMMON_APPROVAL_GATES.map(gate => {
      const active = draftApprovals.includes(gate) || draftApprovals.includes("*");
      return `
        <button type="button" class="btn btn-sm ${active ? "" : "btn-ghost"} re-toggle-gate" data-gate="${escapeHtml(gate)}" ${canEdit ? "" : "disabled"} style="font-family:monospace;font-size:0.7rem;padding:3px 8px;">
          ${active ? "🛑 " : "+ "}${escapeHtml(gate)}
        </button>
      `;
    }).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:12px;gap:10px;overflow-y:auto;">
        <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:-12px -12px 2px -12px;padding:9px 12px;">
          <div>
            <div style="font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:8px;">
              <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("shield", { size: 15 })} Role & Capability Studio — <code style="color:var(--status-info);">${escapeHtml(role.role_id)}</code></span>
              ${isDirty ? `<span style="font-size:0.68rem;color:var(--status-warn);background:var(--status-warn-bg);border:1px solid var(--status-warn-border);padding:1px 7px;border-radius:999px;">● Unsaved Changes</span>` : ""}
            </div>
            <div style="font-size:0.72rem;color:var(--muted);">Hierarchical Dot-Stem CBAC Capabilities & HITL Approval Gating</div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            ${isAdminRole ? `
              <span style="font-size:0.72rem;color:var(--status-warn);background:var(--status-warn-bg);border:1px solid var(--status-warn-border);padding:4px 10px;border-radius:6px;font-weight:600;display:inline-flex;align-items:center;gap:5px;">
                ${iconSpanHtml("lock", { size: 12 })} System Admin Role (Permanently Read-Only)
              </span>
            ` : (isBaseSystemRole && client.role === "admin" ? `
              <button id="re-lock-toggle-btn" class="btn btn-sm btn-ghost" type="button" style="display:inline-flex;align-items:center;gap:4px;border-color:${isLocked ? "var(--status-warn-border)" : "var(--status-info-border)"};color:${isLocked ? "var(--status-warn)" : "var(--status-info)"};">
                ${iconSpanHtml(isLocked ? "lock" : "unlock", { size: 12 })} ${isLocked ? "Base Role Locked (Click to Unlock)" : "Unlocked for Editing"}
              </button>
            ` : "")}
            ${canEdit && !isBaseSystemRole ? `<button id="re-delete-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("trash", { size: 12 })} Delete Role</button>` : ""}
            ${canEdit && isDirty ? `<button id="re-discard-btn" class="btn btn-sm btn-ghost" type="button">↺ Discard</button>` : ""}
            ${canEdit ? `<button id="re-save-btn" class="btn btn-sm" type="button" style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${iconSpanHtml("save", { size: 13 })} Save Role & Hydrate EKV</button>` : ""}
          </div>
        </div>

        <div style="display:grid;grid-template-columns:1fr 2fr;gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Role Display Name</label>
            <input id="re-name" type="text" value="${escapeHtml(draftName)}" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Role Description</label>
            <input id="re-desc" type="text" value="${escapeHtml(draftDesc)}" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
          </div>
        </div>

        <div id="re-token-quota-slot"></div>

        <div style="display:flex;gap:6px;border-bottom:1px solid var(--border);padding-bottom:6px;">
          <button type="button" class="btn btn-sm ${activeTab === "capabilities" ? "" : "btn-ghost"}" data-tab="capabilities">
            ✅ Allowed Capability Stems (${draftCaps.length})
          </button>
          <button type="button" class="btn btn-sm ${activeTab === "approvals" ? "" : "btn-ghost"}" data-tab="approvals">
            🛑 HITL Approval Gates (${draftApprovals.length})
          </button>
        </div>

        ${activeTab === "capabilities" ? `
          <div style="display:flex;flex-direction:column;gap:10px;">
            <div style="padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;">
              <div class="sec-hdr"><span>ACTIVE CAPABILITY STEMS</span></div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">
                ${capPillsHtml || `<span style="font-size:0.75rem;color:var(--muted);">No capabilities assigned.</span>`}
              </div>
              ${canEdit ? `
                <div style="display:flex;gap:6px;margin-top:4px;">
                  <input id="re-custom-cap" type="text" placeholder="e.g. workflow.household.credits.* or ui.room.*" style="flex:1;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:5px 8px;border-radius:6px;font-family:monospace;font-size:0.75rem;" />
                  <button id="re-add-cap-btn" class="btn btn-sm btn-ghost" type="button">+ Add Stem</button>
                </div>
              ` : ""}
            </div>

            <div style="padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;">
              <div class="sec-hdr"><span>QUICK DOMAIN & SUBSTRATE WILDCARDS</span></div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">${quickStemButtons}</div>
            </div>

            <div style="padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;">
              <div class="sec-hdr"><span>UI MODULE VISIBILITY STEMS (ui.*)</span></div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">${uiStemButtons}</div>
            </div>
          </div>
        ` : `
          <div style="display:flex;flex-direction:column;gap:10px;">
            <div style="padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;">
              <div class="sec-hdr"><span>REQUIRE HITL APPROVAL FOR (${draftApprovals.length})</span></div>
              <div style="font-size:0.72rem;color:var(--muted);">Any action matching these stems will suspend the DCG run in <code>waiting_approval</code> until an Admin approves the ticket.</div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;margin-top:4px;">
                ${approvalPillsHtml || `<span style="font-size:0.75rem;color:var(--muted);">No HITL approval gates configured for this role.</span>`}
              </div>
              ${canEdit ? `
                <div style="display:flex;gap:6px;margin-top:4px;">
                  <input id="re-custom-gate" type="text" placeholder="e.g. hypervisor.stop_container or *" style="flex:1;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:5px 8px;border-radius:6px;font-family:monospace;font-size:0.75rem;" />
                  <button id="re-add-gate-btn" class="btn btn-sm btn-ghost" type="button">+ Add HITL Gate</button>
                </div>
              ` : ""}
            </div>

            <div style="padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;">
              <div class="sec-hdr"><span>COMMON INFRASTRUCTURE & STATE MUTATION GATES</span></div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;">${gateButtons}</div>
            </div>
          </div>
        `}
      </div>
    `;

    // Pure-DOM Role Token Quota Panel (strict CSP / zero innerHTML)
    const reQuotaSlot = container.querySelector("#re-token-quota-slot");
    if (reQuotaSlot) {
      const box = document.createElement("div");
      box.style.cssText = "padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;";
      const hdr = document.createElement("div");
      hdr.style.cssText = "font-size:0.7rem;font-weight:700;letter-spacing:0.04em;color:var(--muted);";
      hdr.textContent = "DEFAULT TOKEN QUOTAS PER UTC WINDOW (BLANK = UNLIMITED, 0 = BLOCKED)";
      box.appendChild(hdr);

      const grid = document.createElement("div");
      grid.style.cssText = "display:grid;grid-template-columns:1fr 1fr;gap:8px;";

      const mkQuotaInp = (id, labelTxt, curVal, onChange) => {
        const wrap = document.createElement("div");
        const lbl = document.createElement("label");
        lbl.style.cssText = "font-size:0.71rem;color:var(--muted);display:block;";
        lbl.textContent = labelTxt;
        lbl.setAttribute("for", id);
        const inp = document.createElement("input");
        inp.id = id;
        inp.type = "text";
        inp.placeholder = "Unlimited";
        inp.value = curVal;
        inp.disabled = !canEdit;
        inp.style.cssText = "width:100%;background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-family:monospace;font-size:0.78rem;margin-top:3px;";
        if (canEdit) {
          inp.addEventListener("input", () => {
            onChange(inp.value);
            isDirty = true;
          });
        }
        wrap.appendChild(lbl);
        wrap.appendChild(inp);
        return wrap;
      };

      grid.appendChild(mkQuotaInp("re-quota-local", "Local Token Cap", draftQuotaLocal, (v) => { draftQuotaLocal = v; }));
      grid.appendChild(mkQuotaInp("re-quota-cloud", "Cloud API Token Cap", draftQuotaCloud, (v) => { draftQuotaCloud = v; }));
      box.appendChild(grid);
      reQuotaSlot.textContent = "";
      reQuotaSlot.appendChild(box);
    }

    container.querySelectorAll("[data-tab]").forEach(btn => {
      btn.addEventListener("click", () => {
        activeTab = btn.dataset.tab;
        bus.setState("roleEditorTab", activeTab);
        render();
      });
    });

    const lockToggleBtn = container.querySelector("#re-lock-toggle-btn");
    if (lockToggleBtn) {
      lockToggleBtn.addEventListener("click", () => {
        if (unlockedBaseRoles.has(role.role_id)) {
          unlockedBaseRoles.delete(role.role_id);
          syncDraftFromRole(role, true);
        } else {
          unlockedBaseRoles.add(role.role_id);
        }
        render();
      });
    }

    if (!canEdit) return;

    const nameInp = container.querySelector("#re-name");
    const descInp = container.querySelector("#re-desc");
    if (nameInp) nameInp.addEventListener("input", () => { draftName = nameInp.value; isDirty = true; });
    if (descInp) descInp.addEventListener("input", () => { draftDesc = descInp.value; isDirty = true; });

    const discardBtn = container.querySelector("#re-discard-btn");
    if (discardBtn) {
      discardBtn.addEventListener("click", () => {
        syncDraftFromRole(role, true);
        render();
      });
    }

    async function persistRole() {
      let nextLocalQuota = null;
      let nextCloudQuota = null;
      try {
        nextLocalQuota = parseQuotaInputValue(container.querySelector("#re-quota-local")?.value ?? draftQuotaLocal);
        nextCloudQuota = parseQuotaInputValue(container.querySelector("#re-quota-cloud")?.value ?? draftQuotaCloud);
      } catch (qErr) {
        showPortalToast(qErr?.message || "Invalid role token quota.", true);
        return;
      }
      try {
        const resp = await client.call("identity/primitive/save_role", {
          target_role_id: role.role_id,
          display_name: (container.querySelector("#re-name")?.value || draftName).trim() || role.role_id,
          description: (container.querySelector("#re-desc")?.value || draftDesc).trim(),
          capabilities: draftCaps,
          capabilities_raw: "JSON:" + JSON.stringify(draftCaps),
          require_approval_for: draftApprovals,
          require_approval_for_raw: "JSON:" + JSON.stringify(draftApprovals),
          token_quota_local: nextLocalQuota,
          token_quota_cloud: nextCloudQuota
        });
        const out = unwrapClientOrThrow(client, resp);
        if (!out || !out.role) {
          throw new Error("Save role returned no role record.");
        }
        isDirty = false;
        bus.setState("activeRole", out.role);
        syncDraftFromRole(out.role, true);
        bus.emit("roles:updated", out.role);
        showPortalToast(`Saved role '${role.role_id}'.`);
        render();
      } catch (err) {
        showPortalToast(err?.message || "Failed saving role", true);
      }
    }

    const saveBtn = container.querySelector("#re-save-btn");
    if (saveBtn) saveBtn.addEventListener("click", () => persistRole());

    container.querySelectorAll(".re-del-cap").forEach(btn => {
      btn.addEventListener("click", () => {
        draftCaps.splice(Number(btn.dataset.idx), 1);
        isDirty = true;
        render();
      });
    });

    container.querySelectorAll(".re-toggle-stem").forEach(btn => {
      btn.addEventListener("click", () => {
        const stem = btn.dataset.stem;
        const idx = draftCaps.indexOf(stem);
        if (idx >= 0) draftCaps.splice(idx, 1);
        else draftCaps.push(stem);
        isDirty = true;
        render();
      });
    });

    const addCapBtn = container.querySelector("#re-add-cap-btn");
    if (addCapBtn) {
      addCapBtn.addEventListener("click", () => {
        const val = container.querySelector("#re-custom-cap").value.trim();
        if (!val) return;
        if (!draftCaps.includes(val)) draftCaps.push(val);
        isDirty = true;
        render();
      });
    }

    container.querySelectorAll(".re-del-gate").forEach(btn => {
      btn.addEventListener("click", () => {
        draftApprovals.splice(Number(btn.dataset.idx), 1);
        isDirty = true;
        render();
      });
    });

    container.querySelectorAll(".re-toggle-gate").forEach(btn => {
      btn.addEventListener("click", () => {
        const gate = btn.dataset.gate;
        const idx = draftApprovals.indexOf(gate);
        if (idx >= 0) draftApprovals.splice(idx, 1);
        else draftApprovals.push(gate);
        isDirty = true;
        render();
      });
    });

    const addGateBtn = container.querySelector("#re-add-gate-btn");
    if (addGateBtn) {
      addGateBtn.addEventListener("click", () => {
        const val = container.querySelector("#re-custom-gate").value.trim();
        if (!val) return;
        if (!draftApprovals.includes(val)) draftApprovals.push(val);
        isDirty = true;
        render();
      });
    }

    const delRoleBtn = container.querySelector("#re-delete-btn");
    if (delRoleBtn) {
      delRoleBtn.addEventListener("click", async () => {
        if (!(await uiConfirm({
          title: "Delete Custom Role",
          message: `Delete custom role "${role.role_id}"? Any principals with this role will be reassigned to "member".`,
          confirmLabel: "Delete Role",
          danger: true
        }))) return;
        try {
          const resp = await client.call("identity/primitive/delete_role", {
            target_role_id: role.role_id
          });
          unwrapClientOrThrow(client, resp);
          currentRoleId = null;
          bus.setState("activeRole", null);
          bus.emit("roles:updated");
          showPortalToast(`Deleted role '${role.role_id}'.`);
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting role", true);
        }
      });
    }
  }

  return {
    mount(el) {
      container = el;
      bus.on("state:activeRole", render);
      bus.on("role:selected", render);
      if (!bus.getState("activeRole")) {
        client.call("identity/primitive/list_roles", {}).then(resp => {
          const data = client.unwrapResult(resp) || {};
          const roles = Array.isArray(data.roles) ? data.roles : [];
          bus.setState("allRoles", roles);
          bus.setState("roleCatalogWorkflows", Array.isArray(data.workflows) ? data.workflows : []);
          bus.setState("roleCatalogUiModules", Array.isArray(data.ui_modules) ? data.ui_modules : []);
          if (roles.length) bus.setState("activeRole", roles.find(r => r.role_id === "agent") || roles[0]);
          render();
        });
      } else {
        render();
      }
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 6. COGNITIVE PROFILES DIRECTORY (ui.cognition.profile_list — Pure DOM) ──
function cpDomEl(tag, opts = {}, children = []) {
  const el = document.createElement(tag);
  if (opts.id) el.id = opts.id;
  if (opts.className) el.className = opts.className;
  if (opts.style) el.style.cssText = opts.style;
  if (opts.type !== undefined) el.type = opts.type;
  if (opts.value !== undefined) el.value = String(opts.value);
  if (opts.placeholder !== undefined) el.placeholder = opts.placeholder;
  if (opts.disabled !== undefined) el.disabled = Boolean(opts.disabled);
  if (opts.checked !== undefined) el.checked = Boolean(opts.checked);
  if (opts.min !== undefined) el.min = String(opts.min);
  if (opts.max !== undefined) el.max = String(opts.max);
  if (opts.step !== undefined) el.step = String(opts.step);
  if (opts.text !== undefined) el.textContent = String(opts.text);
  if (opts.attrs) {
    for (const [ak, av] of Object.entries(opts.attrs)) {
      el.setAttribute(ak, String(av));
    }
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    el.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return el;
}

function cpClearEl(el) {
  while (el && el.firstChild) el.removeChild(el.firstChild);
}

const CP_FIELD_STYLE = "width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;";
const CP_MONO_STYLE = `${CP_FIELD_STYLE}font-family:monospace;`;
const CP_LBL_STYLE = "font-size:0.72rem;color:var(--muted);";

function cpLabeledInput(labelText, opts) {
  return cpDomEl("div", {}, [
    cpDomEl("label", { style: CP_LBL_STYLE, text: labelText }),
    cpDomEl("input", opts)
  ]);
}

function cpLabeledSelect(labelText, opts, optionsList, selectedVal) {
  const sel = cpDomEl("select", opts);
  const normSel = String(selectedVal ?? "");
  for (const [val, txt] of optionsList) {
    const o = cpDomEl("option", { value: val, text: txt });
    if (String(val) === normSel) {
      o.selected = true;
      sel.value = String(val);
    }
    sel.appendChild(o);
  }
  return cpDomEl("div", {}, [
    cpDomEl("label", { style: CP_LBL_STYLE, text: labelText }),
    sel
  ]);
}

function cpCheckbox(id, labelText, checked, canEdit) {
  const inp = cpDomEl("input", { id, type: "checkbox", checked, disabled: !canEdit });
  return cpDomEl("label", { style: "display:flex;align-items:center;gap:6px;cursor:pointer;" }, [
    inp,
    cpDomEl("span", { text: labelText })
  ]);
}

function cpBadge(text, bg, fg) {
  return cpDomEl("span", {
    style: `font-size:0.64rem;padding:1px 5px;border-radius:4px;background:${bg};color:${fg};font-family:monospace;white-space:nowrap;flex-shrink:0;`,
    text
  });
}

export function buildCognitiveProfileSavePayload(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const profile_id = String(src.profile_id || "").trim().toLowerCase();
  const name = String(src.name || "").trim();
  const engine_id = String(src.engine_id || "").trim().toLowerCase();
  if (!profile_id) throw new Error("Profile ID is required.");
  if (!/^[a-z0-9_]+$/.test(profile_id)) {
    throw new Error("Profile ID must match lowercase ^[a-z0-9_]+$.");
  }
  if (!name) throw new Error("Profile Display Name is required.");
  if (!engine_id) throw new Error("Inference Engine ID (engine_id) is required.");

  const rawTask = String(src.task || "").trim().toLowerCase();
  const task = rawTask === "embedding" ? "embed" : rawTask;
  if (task !== "text_to_text" && task !== "embed") {
    throw new Error("Task must be explicit 'text_to_text' or 'embed'.");
  }

  const reasoning_effort = String(
    src.reasoning_effort ?? src.sampling_params?.reasoning_effort ?? ""
  ).trim().toLowerCase();
  if (!REASONING_EFFORT_LEVELS.includes(reasoning_effort)) {
    throw new Error("reasoning_effort must be off, low, medium, high, xhigh, default, or blank.");
  }

  const rawTimeout = src.timeout_sec;
  if (rawTimeout === null || rawTimeout === undefined || rawTimeout === "" || typeof rawTimeout === "boolean") {
    throw new Error("Explicit timeout_sec is required (5..300s cloud, 5..600s local).");
  }
  const timeout_sec = Number(rawTimeout);
  const engineBackend = String(src.engine_backend || src.backend || "").trim().toLowerCase();
  const maxTimeout = isCloudBackend(engineBackend) ? 300 : 600;
  if (!Number.isFinite(timeout_sec) || timeout_sec < 5 || timeout_sec > maxTimeout) {
    throw new Error(`timeout_sec must be between 5 and ${maxTimeout} seconds.`);
  }

  const temperature = Number(src.temperature);
  const top_p = Number(src.top_p);
  const rawMaxTok = src.max_tokens;
  const max_tokens = Number(rawMaxTok);
  if (!Number.isFinite(temperature) || temperature < 0 || temperature > 2) {
    throw new Error("Temperature must be between 0.0 and 2.0.");
  }
  if (!Number.isFinite(top_p) || top_p < 0.01 || top_p > 1) {
    throw new Error("Top-P must be between 0.01 and 1.0.");
  }
  if (
    rawMaxTok === null || rawMaxTok === undefined || rawMaxTok === "" ||
    typeof rawMaxTok === "boolean" || !Number.isInteger(max_tokens) || max_tokens < 16
  ) {
    throw new Error("Max output tokens must be an integer >= 16.");
  }

  const rawMaxLen = Number(src.max_model_len || 0);
  if (task === "text_to_text" && Number.isFinite(rawMaxLen) && rawMaxLen >= 256 && max_tokens > rawMaxLen) {
    throw new Error(`max_tokens (${max_tokens}) cannot exceed engine max_model_len (${rawMaxLen}) for text_to_text profiles.`);
  }

  return {
    profile_id,
    name,
    engine_id,
    task,
    temperature,
    top_p,
    max_tokens,
    is_default: Boolean(src.is_default),
    timeout_sec: Math.round(timeout_sec),
    reasoning_effort
  };
}

export function createCognitiveProfileListModule({ client, bus }) {
  let container = null;
  let profiles = [];
  let searchQuery = "";
  let savedScrollTop = 0;

  async function loadProfiles(preferId = null) {
    if (!container) return;
    const prevList = container.querySelector("#cp-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;

    const resp = await client.call("cognition/profile/list", {});
    const data = client.unwrapResult(resp) || {};
    profiles = Array.isArray(data.profiles) ? data.profiles : [];
    bus.setState("allCognitiveProfiles", profiles);

    const cur = bus.getState("activeCognitiveProfile");
    const targetId = preferId || (cur && cur.profile_id) || bus.getState("activeCognitiveProfileId") || "default";
    const nextProf = profiles.find(p => p.profile_id === targetId) || profiles[0] || null;
    bus.setState("activeCognitiveProfile", nextProf);
    render();
  }

  async function createNewProfile() {
    const pid = await uiPrompt({
      title: "New Cognitive Profile",
      message: "New Cognitive Profile ID (e.g. fast_coder or deep_architect):",
      placeholder: "fast_coder",
      confirmLabel: "Create"
    });
    if (!pid || !pid.trim()) return;
    const cleanId = pid.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
    if (!cleanId) {
      showPortalToast("Profile ID must contain alphanumeric characters.", true);
      return;
    }
    const base = bus.getState("activeCognitiveProfile") || profiles[0] || {};
    const allEngines = bus.getState("allCognitiveEngines") || [];
    const targetEngineId = base.engine_id || (allEngines[0] && allEngines[0].engine_id) || "default";
    const matchedEngine = allEngines.find(e => e.engine_id === targetEngineId) || null;
    let payload;
    try {
      payload = buildCognitiveProfileSavePayload({
        profile_id: cleanId,
        name: cleanId.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase()),
        engine_id: targetEngineId,
        engine_backend: matchedEngine?.backend || base.backend || "",
        max_model_len: Number(matchedEngine?.max_model_len || base.max_model_len || 8192),
        task: "text_to_text",
        temperature: Number(base.temperature ?? 0.7),
        top_p: Number(base.top_p ?? 0.95),
        max_tokens: Number(base.max_tokens || 2048),
        is_default: false,
        reasoning_effort: base.reasoning_effort || "",
        timeout_sec: Number(base.timeout_sec || (isCloudBackend(matchedEngine?.backend || base.backend) ? 90 : 180))
      });
    } catch (err) {
      showPortalToast(err?.message || "Invalid baseline profile configuration", true);
      return;
    }
    try {
      const resp = await client.call("cognition/profile/save", payload);
      unwrapClientOrThrow(client, resp);
      await loadProfiles(cleanId);
      bus.emit("cognition:profiles:updated");
      showPortalToast(`Created cognitive profile '${cleanId}' bound to engine '${targetEngineId}'.`);
    } catch (err) {
      showPortalToast(err?.message || "Failed creating profile", true);
    }
  }

  function render() {
    if (!container) return;
    const prevList = container.querySelector("#cp-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;
    cpClearEl(container);

    const active = bus.getState("activeCognitiveProfile");
    const filtered = profiles.filter(p => {
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      return (
        String(p.profile_id || "").toLowerCase().includes(q) ||
        String(p.name || "").toLowerCase().includes(q) ||
        String(p.engine_id || "").toLowerCase().includes(q) ||
        String(p.model_name || "").toLowerCase().includes(q) ||
        String(p.backend || "").toLowerCase().includes(q)
      );
    });

    const headerBtns = cpDomEl("div", { style: "display:flex;gap:4px;align-items:center;flex-shrink:0;" });
    if (client.role === "admin") {
      const newBtn = cpDomEl("button", { id: "cp-new-btn", className: "btn btn-sm", type: "button", style: "white-space:nowrap;flex-shrink:0;", text: "+ Profile" });
      newBtn.addEventListener("click", createNewProfile);
      headerBtns.appendChild(newBtn);
    }
    const refreshBtn = cpDomEl("button", { id: "cp-refresh-btn", className: "btn btn-sm btn-ghost", type: "button", style: "white-space:nowrap;flex-shrink:0;", text: "↻" });
    refreshBtn.addEventListener("click", () => loadProfiles());
    headerBtns.appendChild(refreshBtn);

    const sInput = cpDomEl("input", {
      id: "cp-search",
      type: "text",
      value: searchQuery,
      placeholder: "Filter profile, engine, model...",
      style: "width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.76rem;"
    });
    sInput.addEventListener("input", () => {
      searchQuery = sInput.value;
      savedScrollTop = 0;
      render();
      const next = container?.querySelector("#cp-search");
      if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
    });
    const searchRow = cpDomEl("div", { style: "position:relative;display:flex;align-items:center;" }, [sInput]);
    if (searchQuery) {
      const clr = cpDomEl("button", {
        id: "cp-clear",
        type: "button",
        style: "position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;",
        text: "×"
      });
      clr.addEventListener("click", () => { searchQuery = ""; savedScrollTop = 0; render(); });
      searchRow.appendChild(clr);
    }

    const listEl = cpDomEl("div", {
      id: "cp-list-scroll",
      style: "flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px;"
    });

    if (filtered.length === 0) {
      listEl.appendChild(cpDomEl("div", {
        style: "color:var(--muted);font-size:0.76rem;padding:8px;",
        text: "No cognitive profiles found."
      }));
    } else {
      for (const p of filtered) {
        const isSel = Boolean(active && active.profile_id === p.profile_id);
        const isEmbed = p.task === "embedding" || p.task === "embed";
        const isCloud = isCloudBackend(p.backend);
        const backendKey = String(p.backend || "").trim().toLowerCase();
        const backendTag = getBackendBadgeLabel(p.backend);
        const backendTagBg = backendKey === "llama_cpp"
          ? "var(--status-warn-bg)"
          : (isCloud ? "var(--status-purple-bg)" : "var(--bg-subtle)");
        const backendTagFg = backendKey === "llama_cpp"
          ? "var(--status-warn)"
          : (isCloud ? "var(--status-purple)" : "var(--text-secondary)");

        const badges = cpDomEl("div", { style: "display:flex;gap:4px;flex-wrap:wrap;align-items:center;" });
        if (p.engine_id) badges.appendChild(cpBadge(p.engine_id, "var(--status-info-bg)", "var(--status-info)"));
        if (backendTag) badges.appendChild(cpBadge(backendTag, backendTagBg, backendTagFg));
        if (p.is_default) badges.appendChild(cpBadge("DEFAULT", "var(--status-success-bg)", "var(--status-success)"));

        const profIcon = createSvgIcon(isCloud ? "cloud" : (isEmbed ? "database" : "cpu"), { size: 13 });
        const btn = cpDomEl("button", {
          type: "button",
          className: `room-btn ${isSel ? "active" : ""}`,
          style: "display:flex;flex-direction:column;align-items:stretch;gap:3px;padding:8px 10px;text-align:left;min-width:0;",
          attrs: { "data-prof-id": p.profile_id }
        }, [
          cpDomEl("div", { style: "display:flex;flex-direction:column;gap:3px;min-width:0;" }, [
            cpDomEl("span", {
              style: "font-weight:700;font-size:0.8rem;display:inline-flex;align-items:center;gap:5px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
            }, [profIcon, p.name || p.profile_id]),
            badges
          ]),
          cpDomEl("div", {
            style: "font-size:0.69rem;color:var(--accent-text);font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;",
            text: p.model_name || ""
          }),
          cpDomEl("div", {
            style: "display:flex;justify-content:space-between;font-size:0.67rem;color:var(--muted);font-family:monospace;"
          }, [
            cpDomEl("span", { text: `temp:${Number(p.temperature ?? 0.7)} • max:${Number(p.max_tokens ?? 2048)}${p.reasoning_effort ? ` • r:${p.reasoning_effort}` : ""}` }),
            cpDomEl("span", { text: `ctx: ${Number(p.max_model_len || 8192)}` })
          ])
        ]);

        btn.addEventListener("click", () => {
          listEl.querySelectorAll("[data-prof-id]").forEach(b => {
            b.classList.toggle("active", b.dataset.profId === p.profile_id);
          });
          bus.setState("activeCognitiveProfile", p);
          bus.emit("cognition:profile:selected", p);
        });
        listEl.appendChild(btn);
      }
    }

    const cogHeaderTitle = cpDomEl("span", { className: "flock-pane-hdr-label" });
    const cogHeaderIco = createSvgIcon("sliders", { size: 13 });
    if (cogHeaderIco) {
      cogHeaderIco.style.flexShrink = "0";
      cogHeaderTitle.appendChild(cogHeaderIco);
    }
    cogHeaderTitle.appendChild(cpDomEl("span", {
      style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;",
      text: `PROFILES (${profiles.length})`
    }));

    container.appendChild(
      cpDomEl("div", { style: "display:flex;flex-direction:column;height:100%;padding:0;overflow:hidden;" }, [
        cpDomEl("div", { className: "flock-pane-hdr--rail" }, [
          cogHeaderTitle,
          headerBtns
        ]),
        cpDomEl("div", { style: "flex:1;min-height:0;display:flex;flex-direction:column;padding:8px 10px;gap:8px;overflow:hidden;" }, [
          searchRow,
          listEl
        ])
      ])
    );

    listEl.scrollTop = savedScrollTop;
  }

  return {
    mount(el) {
      container = el;
      bus.on("cognition:profiles:updated", () => loadProfiles());
      bus.on("cognition:engines:updated", () => loadProfiles());
      loadProfiles();
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 7. COGNITIVE PROFILE EDITOR (ui.cognition.profile_editor — Pure DOM) ────
export function createCognitiveProfileEditorModule({ client, bus }) {
  let container = null;
  let engines = [];

  async function loadEngines() {
    try {
      const resp = await client.call("cognition/engine/list", {});
      const data = client.unwrapResult(resp) || {};
      const list = data.engines?.engines || data.engines || [];
      engines = Array.isArray(list) ? list : [];
      bus.setState("allCognitiveEngines", engines);
    } catch (_) {
      engines = Array.isArray(bus.getState("allCognitiveEngines")) ? bus.getState("allCognitiveEngines") : [];
    }
    render();
  }

  function resolveSelectedEngine(engineId, profileFallback) {
    const eid = String(engineId || "").trim().toLowerCase();
    const match = engines.find(e => e.engine_id === eid);
    if (match) return match;
    if (profileFallback && (profileFallback.backend || profileFallback.model_name)) {
      return {
        engine_id: eid || profileFallback.engine_id || "",
        name: profileFallback.engine_name || eid || "",
        backend: profileFallback.backend || "",
        model_name: profileFallback.model_name || "",
        max_model_len: profileFallback.max_model_len || 8192,
        device_id: profileFallback.device_id || "",
        port: profileFallback.port,
        is_boot_preset: Boolean(profileFallback.is_boot_preset),
        api_base_url: profileFallback.api_base_url || "",
        endpoint_class_path: profileFallback.endpoint_class_path || "",
        allowed_hosts: profileFallback.allowed_hosts || []
      };
    }
    return null;
  }

  function renderEngineSpecsBox(specsBox, eng) {
    cpClearEl(specsBox);
    if (!eng) {
      specsBox.appendChild(cpDomEl("div", {
        style: "font-size:0.74rem;color:var(--status-warn);",
        text: "Select an Inference Engine above to inspect bound hardware/cloud runtime specs."
      }));
      return;
    }
    const bVal = String(eng.backend || "").trim().toLowerCase();
    const isCloud = isCloudBackend(bVal);
    let placeText = "";
    if (isCloud) {
      const hosts = parseJsonArray(eng.allowed_hosts);
      placeText = eng.endpoint_class_path || eng.api_base_url || hosts.join(", ") || "cloud egress";
    } else {
      placeText = `device=${eng.device_id || "?"} :${Number(eng.port || 8000)}${eng.is_boot_preset ? " • BOOT PRESET" : ""}`;
    }
    specsBox.appendChild(cpDomEl("div", {
      style: "font-size:0.73rem;font-weight:700;color:var(--status-info);margin-bottom:4px;",
      text: `⚡ Resolved Engine Runtime — ${eng.name || eng.engine_id}`
    }));
    specsBox.appendChild(cpDomEl("div", {
      style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:6px;font-size:0.72rem;font-family:monospace;"
    }, [
      cpDomEl("div", {}, [cpDomEl("span", { style: "color:var(--muted);", text: "Backend: " }), cpDomEl("span", { text: bVal || "unknown" })]),
      cpDomEl("div", {}, [cpDomEl("span", { style: "color:var(--muted);", text: "Context: " }), cpDomEl("span", { text: `${Number(eng.max_model_len || 8192)} tok` })]),
      cpDomEl("div", {}, [cpDomEl("span", { style: "color:var(--muted);", text: "Model: " }), cpDomEl("span", { style: "color:var(--accent-text);", text: eng.model_name || "-" })]),
      cpDomEl("div", {}, [cpDomEl("span", { style: "color:var(--muted);", text: "Target: " }), cpDomEl("span", { text: placeText })])
    ]));
  }

  function render() {
    if (!container) return;
    cpClearEl(container);
    const p = bus.getState("activeCognitiveProfile");
    if (!p) {
      container.appendChild(
        cpDomEl("div", {
          style: "padding:16px;color:var(--muted);font-size:0.8rem;",
          text: "Select a profile from Cognitive Profiles to bind an Inference Engine and configure task, sampling parameters, reasoning effort, and timeout."
        })
      );
      return;
    }

    const canEdit = client.role === "admin";
    const curEngineId = String(p.engine_id || "").trim().toLowerCase() || (engines[0]?.engine_id || "");
    const selEng = resolveSelectedEngine(curEngineId, p);
    const isCloud = isCloudBackend(selEng?.backend || p.backend);
    const isEmbed = p.task === "embedding" || p.task === "embed";
    const spObj = parseMeta(p.sampling_params);
    const curReasoningEffort = String(p.reasoning_effort ?? spObj.reasoning_effort ?? "").trim().toLowerCase();

    const root = cpDomEl("div", {
      style: "display:flex;flex-direction:column;height:100%;padding:14px;gap:10px;overflow-y:auto;"
    });

    const headerBtns = cpDomEl("div", { style: "display:flex;gap:6px;flex-shrink:0;" });
    if (canEdit && p.profile_id !== "default") {
      headerBtns.appendChild(cpDomEl("button", {
        id: "cpe-del-btn",
        className: "btn btn-sm btn-ghost",
        type: "button",
        style: "color:var(--status-danger);display:inline-flex;align-items:center;gap:4px;white-space:nowrap;"
      }, [createSvgIcon("trash", { size: 12 }), "Delete"]));
    }
    if (canEdit) {
      headerBtns.appendChild(cpDomEl("button", {
        id: "cpe-save-btn",
        className: "btn btn-sm",
        type: "button",
        style: "display:inline-flex;align-items:center;gap:4px;white-space:nowrap;"
      }, [createSvgIcon("save", { size: 13 }), "Save Profile"]));
    }

    root.appendChild(
      cpDomEl("div", {
        className: "flock-sticky-hdr flock-pane-hdr--detail",
        style: "margin:-14px -14px 4px -14px;padding:10px 14px;"
      }, [
        cpDomEl("div", { className: "flock-sticky-hdr-main" }, [
          cpDomEl("div", { style: "font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;" }, [
            createSvgIcon("cpu", { size: 15 }),
            "Cognitive Profile Editor — ",
            cpDomEl("code", { style: "color:var(--status-info);", text: p.profile_id })
          ]),
          cpDomEl("div", {
            style: "font-size:0.72rem;color:var(--muted);",
            text: "Engine Binding, Task Mode & Per-Call Sampling / Reasoning Parameters (Hardware lives in Inference Engines)"
          })
        ]),
        headerBtns
      ])
    );

    root.appendChild(
      cpDomEl("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:8px;" }, [
        cpLabeledInput("Profile Display Name", {
          id: "cpe-name",
          type: "text",
          value: p.name || p.profile_id,
          disabled: !canEdit,
          style: CP_FIELD_STYLE
        }),
        cpLabeledSelect("Task Mode", {
          id: "cpe-task",
          disabled: !canEdit,
          style: CP_FIELD_STYLE
        }, [
          ["text_to_text", "💬 text_to_text"],
          ["embed", "📐 embed"]
        ], isEmbed ? "embed" : "text_to_text")
      ])
    );

    // Engine selector + Edit Engine link + Read-Only Resolved Engine Specs
    const engOptions = engines.length
      ? engines.map(e => [e.engine_id, `${e.engine_id} — ${e.name || e.engine_id} [${e.backend}]`])
      : (curEngineId ? [[curEngineId, `${curEngineId} (resolved)`]] : [["", "-- Select Inference Engine --"]]);
    if (curEngineId && !engOptions.some(([val]) => val === curEngineId)) {
      engOptions.unshift([curEngineId, `${curEngineId} (resolved)`]);
    }
    const engSelectWrap = cpLabeledSelect("Bound Inference Engine (engine_id)", {
      id: "cpe-engine",
      disabled: !canEdit,
      style: CP_MONO_STYLE
    }, engOptions, curEngineId);
    const editEngBtn = cpDomEl("button", {
      id: "cpe-edit-engine-btn",
      className: "btn btn-sm btn-ghost",
      type: "button",
      style: "white-space:nowrap;align-self:end;height:31px;",
      text: "⚡ Edit Engine →"
    });
    root.appendChild(
      cpDomEl("div", { style: "display:grid;grid-template-columns:1fr auto;gap:8px;align-items:end;" }, [
        engSelectWrap,
        editEngBtn
      ])
    );

    const specsBox = cpDomEl("div", {
      id: "cpe-engine-specs",
      style: "padding:10px;border-radius:8px;border:1px solid var(--border);background:var(--bg-subtle);"
    });
    renderEngineSpecsBox(specsBox, selEng);
    root.appendChild(specsBox);

    // Per-call Sampling & Output Parameters
    root.appendChild(
      cpDomEl("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:8px;" }, [
        cpLabeledInput("Temperature", {
          id: "cpe-temp",
          type: "number",
          step: 0.05,
          min: 0,
          max: 2,
          value: Number(p.temperature ?? 0.7),
          disabled: !canEdit,
          style: CP_MONO_STYLE
        }),
        cpLabeledInput("Top-P", {
          id: "cpe-topp",
          type: "number",
          step: 0.05,
          min: 0.01,
          max: 1,
          value: Number(p.top_p ?? 0.95),
          disabled: !canEdit,
          style: CP_MONO_STYLE
        }),
        cpLabeledInput("Max Output Tokens", {
          id: "cpe-maxtok",
          type: "number",
          step: 128,
          min: 16,
          max: 131072,
          value: Number(p.max_tokens ?? 2048),
          disabled: !canEdit,
          style: CP_MONO_STYLE
        }),
        cpLabeledInput("Timeout (5–600s local / 5–300s cloud)", {
          id: "cpe-timeout",
          type: "number",
          min: 5,
          max: isCloud ? 300 : 600,
          step: 5,
          value: p.timeout_sec !== null && p.timeout_sec !== undefined ? Number(p.timeout_sec) : "",
          placeholder: isCloud ? "90" : "180",
          disabled: !canEdit,
          style: CP_MONO_STYLE
        }),
        cpLabeledSelect("Reasoning Effort", {
          id: "cpe-reasoning-effort",
          disabled: !canEdit,
          style: CP_FIELD_STYLE
        }, [
          ["", "(unset)"],
          ["off", "off"],
          ["low", "low"],
          ["medium", "medium"],
          ["high", "high"],
          ["xhigh", "xhigh"],
          ["default", "default"]
        ], curReasoningEffort),
        cpDomEl("div", { style: "display:flex;align-items:flex-end;padding-bottom:6px;font-size:0.77rem;" }, [
          cpCheckbox("cpe-default", "⭐ Default Profile", Boolean(p.is_default), canEdit)
        ])
      ])
    );

    container.appendChild(root);

    const engSel = container.querySelector("#cpe-engine");
    const timeoutInp = container.querySelector("#cpe-timeout");
    if (engSel) {
      engSel.addEventListener("change", () => {
        const nextEng = resolveSelectedEngine(engSel.value, null);
        renderEngineSpecsBox(specsBox, nextEng);
        if (timeoutInp && nextEng) {
          timeoutInp.max = isCloudBackend(nextEng.backend) ? "300" : "600";
        }
      });
    }

    editEngBtn.addEventListener("click", () => {
      const targetId = String(engSel?.value || curEngineId || "").trim().toLowerCase();
      if (targetId && typeof bus.focusEngineEditor === "function") {
        bus.focusEngineEditor(targetId);
      } else {
        showPortalToast("Open Inference Engine Editor from + Modules or Cognition Studio.", false);
      }
    });

    if (!canEdit) return;

    const saveBtn = container.querySelector("#cpe-save-btn");
    if (saveBtn) {
      saveBtn.addEventListener("click", async () => {
        let payload;
        try {
          const eid = String(container.querySelector("#cpe-engine").value || "").trim().toLowerCase();
          const chosenEng = resolveSelectedEngine(eid, p);
          payload = buildCognitiveProfileSavePayload({
            profile_id: p.profile_id,
            name: container.querySelector("#cpe-name").value,
            engine_id: eid,
            engine_backend: chosenEng?.backend || p.backend || "",
            max_model_len: Number(chosenEng?.max_model_len || p.max_model_len || 0),
            task: container.querySelector("#cpe-task").value,
            temperature: container.querySelector("#cpe-temp").value,
            top_p: container.querySelector("#cpe-topp").value,
            max_tokens: container.querySelector("#cpe-maxtok").value,
            timeout_sec: container.querySelector("#cpe-timeout").value,
            reasoning_effort: container.querySelector("#cpe-reasoning-effort")?.value || "",
            is_default: container.querySelector("#cpe-default").checked
          });
        } catch (valErr) {
          showPortalToast(valErr?.message || "Invalid profile configuration", true);
          return;
        }
        try {
          const resp = await client.call("cognition/profile/save", {
            profile_id: payload.profile_id,
            name: payload.name,
            engine_id: payload.engine_id,
            task: payload.task,
            temperature: payload.temperature,
            top_p: payload.top_p,
            max_tokens: payload.max_tokens,
            timeout_sec: payload.timeout_sec,
            reasoning_effort: payload.reasoning_effort,
            is_default: payload.is_default
          });
          const out = unwrapClientOrThrow(client, resp);
          if (!out || !out.profile) {
            throw new Error("Save cognitive profile returned no profile record.");
          }
          bus.setState("activeCognitiveProfile", out.profile);
          bus.emit("cognition:profiles:updated", out.profile);
          showPortalToast(`Saved cognitive profile "${payload.profile_id}".`);
        } catch (err) {
          showPortalToast(err?.message || "Failed saving cognitive profile", true);
        }
      });
    }

    const delBtn = container.querySelector("#cpe-del-btn");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        if (!(await uiConfirm({
          title: "Delete Cognitive Profile",
          message: `Delete cognitive profile "${p.profile_id}"?`,
          confirmLabel: "Delete Profile",
          danger: true
        }))) return;
        try {
          const resp = await client.call("cognition/profile/delete", { profile_id: p.profile_id });
          unwrapClientOrThrow(client, resp);
          bus.setState("activeCognitiveProfile", null);
          bus.emit("cognition:profiles:updated");
          showPortalToast(`Deleted cognitive profile '${p.profile_id}'.`);
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting cognitive profile", true);
        }
      });
    }
  }

  return {
    mount(el) {
      container = el;
      bus.on("state:activeCognitiveProfile", render);
      bus.on("cognition:profile:selected", render);
      bus.on("cognition:engines:updated", () => loadEngines());
      loadEngines();
    },
    unmount() {
      container = null;
    }
  };
}



// ─── 8. SKILLS DIRECTORY (ui.cognition.skill_list) ───────────────────────────
export function createSkillListModule({ client, bus }) {
  let container = null;
  let skills = [];
  let searchQuery = "";
  let savedScrollTop = 0;

  async function loadSkills(preferSkillId = null) {
    if (!container) return;
    const listEl = container.querySelector("#sk-list-scroll");
    if (listEl) savedScrollTop = listEl.scrollTop;

    const resp = await client.call("cognition/skill/list", {});
    const data = client.unwrapResult(resp) || {};
    skills = Array.isArray(data.skills) ? data.skills : [];
    bus.setState("allSkills", skills);

    const cur = bus.getState("activeSkill");
    const targetId = preferSkillId || (cur && cur.skill_id) || bus.getState("activeSkillId") || (skills[0] && skills[0].skill_id) || null;
    const nextSkill = skills.find(s => s.skill_id === targetId) || skills[0] || null;
    bus.setState("activeSkill", nextSkill);
    render();
  }

  async function createNewSkill() {
    const rawId = await uiPrompt({
      title: "New Skill",
      message: "New Skill ID (e.g. skill_code_reviewer or skill_network_audit):",
      defaultValue: "skill_",
      confirmLabel: "Next"
    });
    if (!rawId || !rawId.trim()) return;
    const skill_id = rawId.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_");
    const name = await uiPrompt({
      title: "Skill Title",
      message: "Display title for this skill:",
      defaultValue: skill_id.replace(/^skill_/, "").replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase()),
      confirmLabel: "Create Skill"
    });
    if (!name) return;

    try {
      const resp = await client.call("cognition/skill/save", {
        skill_id,
        name: name.trim(),
        category: "custom",
        icon: "🛠️",
        description: "Custom agent skill",
        instructions: "Follow these domain instructions when this skill is active in a room...",
        tool_stems_raw: "JSON:[]",
        criteria_raw: "JSON:{}"
      });
      unwrapClientOrThrow(client, resp);
      await loadSkills(skill_id);
      bus.emit("skills:updated");
      showPortalToast(`Created skill '${skill_id}'.`);
    } catch (err) {
      showPortalToast(err?.message || "Failed creating skill", true);
    }
  }

  function render() {
    if (!container) return;
    const prevList = container.querySelector("#sk-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;

    const activeSkill = bus.getState("activeSkill");
    const filtered = skills.filter(s => {
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      return (
        String(s.skill_id || "").toLowerCase().includes(q) ||
        String(s.name || "").toLowerCase().includes(q) ||
        String(s.category || "").toLowerCase().includes(q)
      );
    });

    const listHtml = filtered.map(s => {
      const isSel = activeSkill && activeSkill.skill_id === s.skill_id;
      const crit = s.criteria && typeof s.criteria === "object" ? Object.keys(s.criteria) : [];
      return `
        <button type="button" class="room-btn ${isSel ? "active" : ""}" data-skid="${escapeHtml(s.skill_id)}" style="display:flex;flex-direction:column;align-items:stretch;gap:3px;padding:8px 10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span style="font-weight:700;font-size:0.8rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(s.icon || "🛠️")} ${escapeHtml(s.name)}</span>
            <span style="font-size:0.65rem;font-family:monospace;color:var(--muted);flex-shrink:0;">${escapeHtml(s.category)}</span>
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.68rem;font-family:monospace;color:var(--accent-text);">
            <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(s.skill_id)}</span>
            ${crit.length ? `<span style="color:var(--status-success);">⚡ auto</span>` : ""}
          </div>
        </button>
      `;
    }).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;overflow:hidden;">
        <div class="flock-pane-hdr--rail">
          <span class="flock-pane-hdr-label">${iconSpanHtml("wrench", { size: 13 })} SKILLS (${skills.length})</span>
          <div style="display:flex;gap:4px;align-items:center;flex-shrink:0;">
            ${client.role !== "guest" ? `<button id="sk-new-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ Skill</button>` : ""}
            <button id="sk-refresh-btn" class="btn btn-sm btn-ghost" type="button" style="white-space:nowrap;flex-shrink:0;">↻</button>
          </div>
        </div>
        <div style="flex:1;min-height:0;display:flex;flex-direction:column;padding:8px 10px;gap:8px;overflow:hidden;">
          <div style="position:relative;display:flex;align-items:center;">
            <input id="sk-search" type="text" value="${escapeHtml(searchQuery)}" placeholder="Filter skills..." style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.75rem;" />
            ${searchQuery ? `<button id="sk-clear" type="button" style="position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;">×</button>` : ""}
          </div>
          <div id="sk-list-scroll" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px;">
            ${listHtml || `<div style="color:var(--muted);font-size:0.75rem;padding:8px;">No skills found.</div>`}
          </div>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    const nextList = container.querySelector("#sk-list-scroll");
    if (nextList) nextList.scrollTop = savedScrollTop;

    const newBtn = container.querySelector("#sk-new-btn");
    if (newBtn) newBtn.addEventListener("click", createNewSkill);
    container.querySelector("#sk-refresh-btn").addEventListener("click", () => loadSkills());

    const sInp = container.querySelector("#sk-search");
    sInp.addEventListener("input", () => {
      searchQuery = sInp.value;
      savedScrollTop = 0;
      render();
      const next = container.querySelector("#sk-search");
      if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
    });
    const clr = container.querySelector("#sk-clear");
    if (clr) clr.addEventListener("click", () => { searchQuery = ""; savedScrollTop = 0; render(); });

    container.querySelectorAll("[data-skid]").forEach(btn => {
      btn.addEventListener("click", () => {
        const found = skills.find(s => s.skill_id === btn.dataset.skid);
        if (found) {
          container.querySelectorAll("[data-skid]").forEach(b => {
            b.classList.toggle("active", b.dataset.skid === found.skill_id);
          });
          bus.setState("activeSkill", found);
          bus.emit("skill:selected", found);
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      bus.on("skills:updated", () => loadSkills());
      loadSkills();
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 9. SKILL EDITOR (ui.cognition.skill_editor) ─────────────────────────────
export function createSkillEditorModule({ client, bus }) {
  let container = null;

  function render() {
    if (!container) return;
    const activeSkill = bus.getState("activeSkill");
    if (!activeSkill) {
      container.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:0.8rem;">Select a skill from the Skills Directory to edit its instructions, auto-attach criteria, and tool capability stems.</div>`;
      return;
    }

    const stems = parseJsonArray(activeSkill.tool_stems);
    const canEdit = client.role === "admin" || activeSkill.owner_principal_id === client.principalId;

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;min-height:0;padding:14px;gap:10px;overflow-y:auto;">
        <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:-14px -14px 4px -14px;padding:10px 14px;">
          <div>
            <div style="font-weight:700;font-size:0.9rem;">${escapeHtml(activeSkill.icon || "🛠️")} ${escapeHtml(activeSkill.name)} <code style="color:var(--status-info);font-size:0.78rem;">(${escapeHtml(activeSkill.skill_id)})</code></div>
            <div style="font-size:0.72rem;color:var(--muted);">Reusable Room & Persona Skill Definition (Canonical <code>global:skills</code> Entity)</div>
          </div>
          <div style="display:flex;gap:6px;">
            ${canEdit ? `<button id="sk-del-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);">🗑️ Delete</button>` : ""}
            ${canEdit ? `<button id="sk-save-btn" class="btn btn-sm" type="button">💾 Save Skill</button>` : ""}
          </div>
        </div>

        <div style="display:grid;grid-template-columns:80px 1fr 1fr;gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Icon</label>
            <input id="sk-icon" type="text" value="${escapeHtml(activeSkill.icon || "🛠️")}" ${canEdit ? "" : "disabled"} style="width:100%;text-align:center;font-size:1.05rem;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px;border-radius:6px;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Skill Name</label>
            <input id="sk-name" type="text" value="${escapeHtml(activeSkill.name || "")}" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Category</label>
            <input id="sk-cat" type="text" value="${escapeHtml(activeSkill.category || "general")}" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
          </div>
        </div>

        <div>
          <label style="font-size:0.72rem;color:var(--muted);">Short Description</label>
          <input id="sk-desc" type="text" value="${escapeHtml(activeSkill.description || "")}" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
        </div>

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Auto-Attach Criteria JSON (matched on artifact launch)</label>
            <input id="sk-criteria" type="text" value="${escapeHtml(JSON.stringify(activeSkill.criteria || {}))}" placeholder='e.g. {"domain":"gameserver","engine":"7dtd-ul"}' ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--status-success);padding:6px 8px;border-radius:6px;font-size:0.76rem;font-family:monospace;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Associated Tool / Capability Stems (comma-separated)</label>
            <input id="sk-stems" type="text" value="${escapeHtml(stems.join(", "))}" placeholder="e.g. workflow.gameserver.*, substrate.hypervisor.tcp_send, workflow.household.*" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.76rem;font-family:monospace;margin-top:3px;" />
          </div>
        </div>

        <div style="flex:1 1 auto;display:flex;flex-direction:column;min-height:240px;">
          <label style="font-size:0.72rem;color:var(--muted);">Skill System Instructions (injected into room/agent prompt when active)</label>
          <textarea id="sk-inst" rows="8" data-expand-flex="1" ${canEdit ? "" : "disabled"} style="width:100%;flex:1 1 auto;height:100%;min-height:200px;resize:vertical;background:var(--bg-input);border:1px solid var(--border);color:var(--text);padding:8px;border-radius:6px;font-size:0.78rem;line-height:1.45;margin-top:3px;">${escapeHtml(activeSkill.instructions || "")}</textarea>
        </div>
      </div>
    `;
    const skCriteriaInp = container.querySelector("#sk-criteria");
    if (skCriteriaInp) attachUniversalExpandButton(skCriteriaInp, { title: `Skill Criteria JSON — ${activeSkill.skill_id}`, language: "json", readOnly: !canEdit });
    const skInstTa = container.querySelector("#sk-inst");
    if (skInstTa) attachUniversalExpandButton(skInstTa, { title: `Skill Instructions — ${activeSkill.skill_id}`, language: "markdown", readOnly: !canEdit });

    if (!canEdit) return;

    container.querySelector("#sk-save-btn").addEventListener("click", async () => {
      const stemArr = container.querySelector("#sk-stems").value
        .split(",")
        .map(s => s.trim())
        .filter(Boolean);
      let parsedCriteria = {};
      try {
        parsedCriteria = JSON.parse(container.querySelector("#sk-criteria").value.trim() || "{}");
      } catch (err) {
        uiToast("Invalid Criteria JSON: " + err.message, "error");
        return;
      }
      try {
        const resp = await client.call("cognition/skill/save", {
          skill_id: activeSkill.skill_id,
          name: container.querySelector("#sk-name").value.trim() || activeSkill.skill_id,
          category: container.querySelector("#sk-cat").value.trim() || "general",
          icon: container.querySelector("#sk-icon").value.trim() || "🛠️",
          description: container.querySelector("#sk-desc").value.trim(),
          instructions: container.querySelector("#sk-inst").value.trim(),
          tool_stems_raw: "JSON:" + JSON.stringify(stemArr),
          criteria_raw: "JSON:" + JSON.stringify(parsedCriteria)
        });
        unwrapClientOrThrow(client, resp);
        const updated = {
          ...activeSkill,
          name: container.querySelector("#sk-name").value.trim() || activeSkill.skill_id,
          category: container.querySelector("#sk-cat").value.trim() || "general",
          icon: container.querySelector("#sk-icon").value.trim() || "🛠️",
          description: container.querySelector("#sk-desc").value.trim(),
          instructions: container.querySelector("#sk-inst").value.trim(),
          tool_stems: stemArr,
          criteria: parsedCriteria
        };
        bus.setState("activeSkill", updated);
        bus.emit("skills:updated", updated);
        showPortalToast(`Saved skill "${activeSkill.skill_id}".`);
      } catch (err) {
        showPortalToast(err?.message || "Failed saving skill", true);
      }
    });

    container.querySelector("#sk-del-btn").addEventListener("click", async () => {
      if (!(await uiConfirm({
        title: "Delete Skill",
        message: `Delete skill "${activeSkill.name}" (${activeSkill.skill_id})?`,
        confirmLabel: "Delete Skill",
        danger: true
      }))) return;
      try {
        const resp = await client.call("cognition/skill/delete", { skill_id: activeSkill.skill_id });
        unwrapClientOrThrow(client, resp);
        bus.setState("activeSkill", null);
        bus.emit("skills:updated");
        showPortalToast(`Deleted skill '${activeSkill.skill_id}'.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed deleting skill", true);
      }
    });
  }

  return {
    mount(el) {
      container = el;
      bus.on("state:activeSkill", render);
      bus.on("skill:selected", render);
      if (!bus.getState("activeSkill")) {
        client.call("cognition/skill/list", {}).then(resp => {
          const data = client.unwrapResult(resp) || {};
          const list = Array.isArray(data.skills) ? data.skills : [];
          bus.setState("allSkills", list);
          if (list.length) bus.setState("activeSkill", list[0]);
          render();
        });
      } else {
        render();
      }
    },
    unmount() {
      container = null;
    }
  };
}
