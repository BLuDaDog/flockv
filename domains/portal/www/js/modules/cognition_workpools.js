// SPDX-License-Identifier: Apache-2.0
// FlockV Portal Modules: Named Cognitive Workpools (ui.cognition.workpool_list + ui.cognition.workpool_editor)

import { escapeHtml, showPortalToast, unwrapClientOrThrow } from "../crypto_edge.js?v=1796500060";
import { uiConfirm } from "../ui_chrome.js?v=1796500060";
import { iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500060";

export const WORKPOOL_ID_RE = /^[a-z][a-z0-9_-]{0,47}$/;
const CLOUD_BACKENDS = new Set(["openai_api", "anthropic_api", "gemini_api"]);

export function isInferenceRoutingSetting(classPath) {
  return /(?:_profile|_workpool)$/.test(String(classPath ?? "").trim().toLowerCase());
}

export function isTextGenerationProfile(profile) {
  return Boolean(
    profile
    && typeof profile === "object"
    && String(profile.task ?? "").trim().toLowerCase() === "text_to_text"
  );
}

export function filterTextGenerationProfiles(profiles) {
  return (Array.isArray(profiles) ? profiles : []).filter(isTextGenerationProfile);
}

export function buildInferenceTargetGroups(workpools, profiles, selectedValue, opts = {}) {
  const sel = String(selectedValue ?? "").trim();
  const emptyLabel = typeof opts.emptyLabel === "string" ? opts.emptyLabel : "";
  const emptyOption = emptyLabel
    ? { value: "", label: emptyLabel, selected: sel === "" }
    : null;

  let matchedSelected = sel === "";

  const workpoolOptions = [];
  const seenPools = new Set();
  for (const w of Array.isArray(workpools) ? workpools : []) {
    if (!w || typeof w !== "object" || w.enabled === false) continue;
    const poolId = String(w.pool_id || "").trim();
    if (!poolId || seenPools.has(poolId)) continue;
    seenPools.add(poolId);
    const title = String(w.title || poolId).trim();
    const strategy = String(w.strategy || "priority_fallback").trim().toLowerCase();
    const stratLabel = strategy === "round_robin"
      ? "🔄 round_robin"
      : (strategy === "least_busy" ? "⚖️ least_busy" : "⚡ priority_fallback");
    const memberCount = Array.isArray(w.members) ? w.members.length : 0;
    const isSel = sel === poolId || sel === `cognition.workpool.${poolId}`;
    const value = sel === `cognition.workpool.${poolId}` ? sel : poolId;
    if (isSel) matchedSelected = true;
    workpoolOptions.push({
      value,
      pool_id: poolId,
      label: `🔀 ${title} (${poolId}) — ${stratLabel} • ${memberCount} member(s)`,
      selected: isSel
    });
  }

  const profileOptions = [];
  const seenProfiles = new Set();
  for (const p of filterTextGenerationProfiles(profiles)) {
    if (p.enabled === false) continue;
    const pid = String(p.profile_id || "").trim();
    if (!pid || seenProfiles.has(pid)) continue;
    seenProfiles.add(pid);
    const collides = seenPools.has(pid);
    const pinnedPath = `cognition.profile.${pid}`;
    const name = String(p.name || p.title || pid).trim();
    const badge = formatWorkpoolMemberBadge(p);
    const modelHint = String(p.model_name || "").trim();
    const isSel = collides ? sel === pinnedPath : (sel === pid || sel === pinnedPath);
    const value = collides ? pinnedPath : (sel === pinnedPath ? pinnedPath : pid);
    if (isSel) matchedSelected = true;
    const suffix = modelHint ? `${badge.icon} ${modelHint}` : badge.icon;
    const label = collides
      ? `🧠 ${name} (Pinned: ${pinnedPath})${modelHint ? ` — ${modelHint}` : ""}`
      : `🧠 ${name} (${pid}) — ${suffix}`;
    profileOptions.push({
      value,
      profile_id: pid,
      label,
      selected: isSel
    });
  }

  const fallbackOption = (!matchedSelected && sel !== "")
    ? { value: sel, label: `${sel} (saved / custom)`, selected: true }
    : null;

  return {
    emptyOption,
    workpoolOptions,
    profileOptions,
    fallbackOption,
    matchedSelected
  };
}

export function buildInferenceTargetOptionsHtml(workpools, profiles, selectedValue, opts = {}) {
  const groups = buildInferenceTargetGroups(workpools, profiles, selectedValue, opts);
  const parts = [];
  if (groups.emptyOption) {
    parts.push(
      `<option value="${escapeHtml(groups.emptyOption.value)}" ${groups.emptyOption.selected ? "selected" : ""}>${escapeHtml(groups.emptyOption.label)}</option>`
    );
  }
  if (groups.workpoolOptions.length > 0) {
    const wpOpts = groups.workpoolOptions
      .map(o => `<option value="${escapeHtml(o.value)}" ${o.selected ? "selected" : ""}>${escapeHtml(o.label)}</option>`)
      .join("");
    parts.push(`<optgroup label="🔀 Cognitive Workpools">${wpOpts}</optgroup>`);
  }
  if (groups.profileOptions.length > 0) {
    const profOpts = groups.profileOptions
      .map(o => `<option value="${escapeHtml(o.value)}" ${o.selected ? "selected" : ""}>${escapeHtml(o.label)}</option>`)
      .join("");
    parts.push(`<optgroup label="🧠 Direct Cognitive Profiles (Pinned)">${profOpts}</optgroup>`);
  }
  if (groups.fallbackOption) {
    parts.push(
      `<optgroup label="⚠️ Current / Custom Value"><option value="${escapeHtml(groups.fallbackOption.value)}" selected>${escapeHtml(groups.fallbackOption.label)}</option></optgroup>`
    );
  }
  return parts.join("");
}

export function formatWorkpoolMemberBadge(member) {
  const backend = String(
    typeof member === "string" ? "" : (member?.backend || "")
  ).trim().toLowerCase();
  const isCloud = CLOUD_BACKENDS.has(backend);
  return {
    icon: isCloud ? "☁️" : "🖥️",
    label: isCloud ? "☁️ Cloud" : "🖥️ Local",
    isCloud
  };
}

export function reorderWorkpoolMembers(members, index, delta) {
  const arr = Array.isArray(members) ? [...members] : [];
  const idx = Number(index);
  const step = Number(delta);
  if (!Number.isInteger(idx) || !Number.isInteger(step) || step === 0) return arr;
  const target = idx + step;
  if (idx < 0 || idx >= arr.length || target < 0 || target >= arr.length) return arr;
  const tmp = arr[idx];
  arr[idx] = arr[target];
  arr[target] = tmp;
  return arr;
}

export function validateWorkpoolForm(form, profiles = null) {
  const src = form && typeof form === "object" ? form : {};
  const poolId = String(src.pool_id ?? "").trim();
  if (!WORKPOOL_ID_RE.test(poolId)) {
    return {
      ok: false,
      error: "pool_id must match ^[a-z][a-z0-9_-]{0,47}$ (lowercase slug)."
    };
  }

  const title = String(src.title ?? "").trim();
  if (!title) {
    return { ok: false, error: "Title is required." };
  }

  if (typeof src.description !== "string") {
    return { ok: false, error: "Description string is required." };
  }
  const description = src.description.trim();

  const strategy = String(src.strategy ?? "").trim().toLowerCase();
  if (strategy !== "priority_fallback" && strategy !== "round_robin" && strategy !== "least_busy") {
    return { ok: false, error: "Strategy must be priority_fallback, round_robin, or least_busy." };
  }

  const rawCd = src.cooldown_sec;
  if (rawCd === "" || rawCd === null || rawCd === undefined || typeof rawCd === "boolean") {
    return { ok: false, error: "Explicit cooldown_sec integer (0..600) is required." };
  }
  const cdNum = Number(rawCd);
  if (!Number.isInteger(cdNum) || cdNum < 0 || cdNum > 600) {
    return { ok: false, error: "cooldown_sec must be an integer between 0 and 600." };
  }

  if (typeof src.enabled !== "boolean") {
    return { ok: false, error: "Explicit boolean enabled flag is required." };
  }
  if (poolId === "default" && src.enabled === false) {
    return { ok: false, error: "Cannot disable the baseline 'default' workpool." };
  }

  const rawMembers = Array.isArray(src.members) ? src.members : [];
  const members = [];
  const seen = new Set();
  for (const m of rawMembers) {
    const pid = String(m ?? "").trim();
    if (!pid) {
      return { ok: false, error: "Blank entries are not allowed in members[]." };
    }
    if (seen.has(pid)) {
      return { ok: false, error: `Duplicate member '${pid}' in workpool members[].` };
    }
    seen.add(pid);
    members.push(pid);
  }
  if (members.length === 0) {
    return { ok: false, error: "At least one enabled cognitive_profile member is required." };
  }

  if (Array.isArray(profiles)) {
    const profileMap = new Map(
      profiles
        .filter(p => p && typeof p === "object")
        .map(p => [String(p.profile_id || "").trim(), p])
    );
    for (const pid of members) {
      const prof = profileMap.get(pid);
      if (prof && !isTextGenerationProfile(prof)) {
        return {
          ok: false,
          error: `Profile '${pid}' is not a text_to_text generation profile and cannot be added to a workpool.`
        };
      }
    }
  }

  return {
    ok: true,
    error: "",
    normalized: {
      pool_id: poolId,
      title,
      description,
      strategy,
      members,
      cooldown_sec: cdNum,
      enabled: src.enabled
    }
  };
}

// ─── 1. WORKPOOL LIST MODULE (ui.cognition.workpool_list) ─────────────────────
export function createWorkpoolListModule({ client, bus }) {
  let container = null;
  let workpools = [];
  let cooldowns = {};
  let engineInflight = {};
  let searchQuery = "";
  let savedScrollTop = 0;
  let loading = false;
  let loadError = "";
  let unsubs = [];

  async function loadWorkpools(preferPoolId = null) {
    loading = true;
    loadError = "";
    render();
    try {
      const wpResp = await client.call("cognition/workpool/list", {});
      const wpData = unwrapClientOrThrow(client, wpResp) || {};
      workpools = Array.isArray(wpData.workpools) ? wpData.workpools : [];
      cooldowns = wpData.cooldowns && typeof wpData.cooldowns === "object" ? wpData.cooldowns : {};
      engineInflight = wpData.engine_inflight && typeof wpData.engine_inflight === "object" ? wpData.engine_inflight : {};
      bus.setState("workpoolCooldowns", cooldowns);
      bus.setState("workpoolEngineInflight", engineInflight);

      const cur = bus.getState("activeWorkpool");
      if (!preferPoolId && cur && cur.__isNew) {
        return;
      }
      const targetId = String(
        preferPoolId || cur?.pool_id || bus.getState("activeWorkpoolId") || "default"
      ).trim();
      const matched = workpools.find(w => w.pool_id === targetId) || workpools[0] || null;
      bus.setState("activeWorkpool", matched);
    } catch (err) {
      loadError = err?.message || "Failed loading cognitive workpools.";
    } finally {
      loading = false;
      render();
    }
  }

  function startNewWorkpool() {
    const newDraft = {
      __isNew: true,
      pool_id: "",
      title: "",
      description: "",
      strategy: "priority_fallback",
      members: ["default"],
      cooldown_sec: 60,
      enabled: true,
      referenced_by: []
    };
    bus.setState("activeWorkpool", newDraft);
    bus.emit("cognition:workpool:selected", newDraft);
    bus.focusWorkpoolEditor?.();
  }

  function render() {
    if (!container) return;
    const prevScroll = container.querySelector("#wp-list-scroll");
    if (prevScroll) savedScrollTop = prevScroll.scrollTop;

    const canEdit = client.role === "admin";
    const activeWp = bus.getState("activeWorkpool");
    const q = searchQuery.trim().toLowerCase();
    const filtered = workpools.filter(w => {
      if (!q) return true;
      const membersTxt = Array.isArray(w.members) ? w.members.join(" ") : "";
      return (
        String(w.pool_id || "").toLowerCase().includes(q)
        || String(w.title || "").toLowerCase().includes(q)
        || String(w.description || "").toLowerCase().includes(q)
        || String(w.strategy || "").toLowerCase().includes(q)
        || membersTxt.toLowerCase().includes(q)
      );
    });

    const cardsHtml = filtered.map(w => {
      const isSel = Boolean(activeWp && !activeWp.__isNew && activeWp.pool_id === w.pool_id);
      const effStrat = String(w.effective_strategy || w.strategy || "priority_fallback").toLowerCase();
      const stratBadge = effStrat === "round_robin"
        ? `${iconSpanHtml("refresh-cw", { size: 11 })} Round Robin`
        : (effStrat === "least_busy"
            ? `${iconSpanHtml("activity", { size: 11 })} Least Busy`
            : `${iconSpanHtml("zap", { size: 11 })} Priority Fallback`);
      const hasModeOverride = Boolean(w.effective_source && w.effective_source !== "base");
      const refs = Array.isArray(w.referenced_by) ? w.referenced_by : [];
      const details = Array.isArray(w.member_details) ? w.member_details : [];
      const memberChips = details.map(md => {
        const badge = formatWorkpoolMemberBadge(md);
        const badgeIco = iconSpanHtml(badge.isCloud ? "cloud" : "server", { size: 10 });
        const cdSec = Number(md.cooldown_ttl_sec || (cooldowns[md.profile_id]?.ttl_sec) || 0);
        const cdPill = cdSec > 0
          ? `<span style="color:var(--status-warn);margin-left:3px;">${cdSec}s cd</span>`
          : "";
        const infCnt = Number(md.inflight ?? (md.engine_id ? engineInflight[md.engine_id] : 0) ?? 0);
        const infPill = infCnt > 0
          ? `<span style="color:var(--status-info);margin-left:3px;">${infCnt} active</span>`
          : "";
        return `<span style="display:inline-flex;align-items:center;gap:3px;font-size:0.64rem;padding:1px 5px;border-radius:4px;border:1px solid var(--border);background:var(--bg-subtle);color:var(--text-secondary);font-family:monospace;">${badgeIco} ${escapeHtml(md.profile_id || "")}${infPill}${cdPill}</span>`;
      }).join("");

      return `
        <button class="room-btn ${isSel ? "active" : ""}" data-wp-id="${escapeHtml(w.pool_id || "")}" type="button" style="display:flex;flex-direction:column;align-items:stretch;gap:4px;padding:8px 10px;text-align:left;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <span style="font-weight:700;font-size:0.8rem;display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("shuffle", { size: 13 })} ${escapeHtml(w.title || w.pool_id)} <code style="font-size:0.69rem;color:var(--accent-text);">${escapeHtml(w.pool_id)}</code></span>
            <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;">
              <span style="display:inline-flex;align-items:center;gap:3px;font-size:0.63rem;padding:1px 5px;border-radius:4px;background:var(--status-info-bg);border:1px solid var(--status-info-border);color:var(--status-info);font-family:monospace;">${stratBadge}</span>
              ${hasModeOverride ? `<span style="display:inline-flex;align-items:center;gap:3px;font-size:0.63rem;padding:1px 5px;border-radius:4px;background:var(--accent-soft);border:1px solid var(--accent-border);color:var(--accent-text);font-family:monospace;" title="Effective override from active operating mode (${escapeHtml(String(w.effective_source))})">${iconSpanHtml("sliders", { size: 10 })} ${escapeHtml(String(w.effective_source))}</span>` : ""}
              ${w.enabled === false ? `<span style="font-size:0.63rem;padding:1px 5px;border-radius:4px;background:var(--status-warn-bg);border:1px solid var(--status-warn-border);color:var(--status-warn);font-family:monospace;">Disabled</span>` : ""}
            </div>
          </div>
          <div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center;">
            ${memberChips || `<span style="font-size:0.68rem;color:var(--muted);">No members</span>`}
          </div>
          <div style="display:flex;justify-content:space-between;font-size:0.66rem;color:var(--muted);font-family:monospace;">
            <span>cooldown: ${Number(w.cooldown_sec ?? 60)}s</span>
            <span>${refs.length > 0 ? `${refs.length} ref(s)` : "unreferenced"}</span>
          </div>
        </button>
      `;
    }).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;gap:0;overflow:hidden;">
        <div class="flock-pane-hdr--rail">
          <span class="flock-pane-hdr-label">${iconSpanHtml("shuffle", { size: 14 })} WORKPOOLS (${workpools.length})</span>
          <div style="display:flex;gap:4px;flex-shrink:0;align-items:center;">
            ${canEdit ? `<button id="wp-new-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ Workpool</button>` : ""}
            <button id="wp-refresh-btn" class="btn btn-sm btn-ghost" type="button" ${loading ? "disabled" : ""} title="Refresh workpools" style="white-space:nowrap;flex-shrink:0;">${iconSpanHtml("refresh-cw", { size: 12 })}</button>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;padding:8px 10px;flex:1;min-height:0;overflow:hidden;">
        <div style="position:relative;display:flex;align-items:center;">
          <input id="wp-search" type="text" value="${escapeHtml(searchQuery)}" placeholder="Filter pool, strategy, member..." style="width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.76rem;" />
          ${searchQuery ? `<button id="wp-clear" type="button" style="position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;">×</button>` : ""}
        </div>
        ${loadError ? `<div style="padding:7px 9px;border-radius:6px;border:1px solid var(--status-danger-border);background:var(--status-danger-bg);color:var(--status-danger);font-size:0.74rem;">${escapeHtml(loadError)}</div>` : ""}
        <div id="wp-list-scroll" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:5px;">
          ${cardsHtml || `<div style="color:var(--muted);font-size:0.75rem;padding:8px;">No matching cognitive workpools.</div>`}
        </div>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    const nextScroll = container.querySelector("#wp-list-scroll");
    if (nextScroll) nextScroll.scrollTop = savedScrollTop;

    const newBtn = container.querySelector("#wp-new-btn");
    if (newBtn) newBtn.addEventListener("click", startNewWorkpool);
    const refBtn = container.querySelector("#wp-refresh-btn");
    if (refBtn) refBtn.addEventListener("click", () => loadWorkpools());

    const searchInp = container.querySelector("#wp-search");
    if (searchInp) {
      searchInp.addEventListener("input", () => {
        searchQuery = searchInp.value;
        savedScrollTop = 0;
        render();
        const nextInp = container.querySelector("#wp-search");
        if (nextInp) {
          nextInp.focus();
          nextInp.setSelectionRange(nextInp.value.length, nextInp.value.length);
        }
      });
    }
    const clrBtn = container.querySelector("#wp-clear");
    if (clrBtn) {
      clrBtn.addEventListener("click", () => {
        searchQuery = "";
        savedScrollTop = 0;
        render();
      });
    }

    container.querySelectorAll("[data-wp-id]").forEach(btn => {
      btn.addEventListener("click", () => {
        const picked = workpools.find(w => w.pool_id === btn.dataset.wpId);
        if (!picked) return;
        bus.setState("activeWorkpool", picked);
        bus.emit("cognition:workpool:selected", picked);
        bus.focusWorkpoolEditor?.();
      });
    });
  }

  return {
    mount(el) {
      container = el;
      unsubs = [
        bus.on("cognition:workpools:updated", (payload) => {
          const prefer = payload?.pool_id || (payload?.deleted ? "default" : null);
          loadWorkpools(prefer);
        }),
        bus.on("cognition:profiles:updated", () => loadWorkpools()),
        bus.on("system:mode:updated", () => loadWorkpools()),
        bus.on("state:activeWorkpool", () => render())
      ];
      loadWorkpools();
    },
    unmount() {
      for (const off of unsubs) {
        if (typeof off === "function") off();
      }
      unsubs = [];
      container = null;
    }
  };
}

// ─── 2. WORKPOOL EDITOR MODULE (ui.cognition.workpool_editor) ─────────────────
export function createWorkpoolEditorModule({ client, bus }) {
  let container = null;
  let profiles = [];
  let cooldowns = {};
  let engineInflight = {};
  let draftPool = null;
  let isNewDraft = false;
  let shouldFocusNewId = false;
  let savedScrollTop = 0;
  let saving = false;
  let loadingMeta = false;
  let unsubs = [];

  function getMergedCooldowns() {
    const activeCd = bus.getState("workpoolCooldowns");
    return Object.keys(cooldowns).length > 0
      ? cooldowns
      : (activeCd && typeof activeCd === "object" ? activeCd : {});
  }

  function getMergedEngineInflight() {
    const activeInf = bus.getState("workpoolEngineInflight");
    return Object.keys(engineInflight).length > 0
      ? engineInflight
      : (activeInf && typeof activeInf === "object" ? activeInf : {});
  }

  function captureScrollPositions() {
    if (!container) return { inner: 0, containerTop: 0, panelBodyTop: 0, panelBody: null };
    const innerEl = container.querySelector?.("#wp-editor-scroll");
    const inner = innerEl ? Number(innerEl.scrollTop || 0) : savedScrollTop;
    savedScrollTop = inner;
    const containerTop = Number(container.scrollTop || 0);
    const panelBody = typeof container.closest === "function"
      ? container.closest(".ws-panel-body, .panel-body")
      : null;
    const panelBodyTop = panelBody ? Number(panelBody.scrollTop || 0) : 0;
    return { inner, containerTop, panelBody, panelBodyTop };
  }

  function restoreScrollPositions(snap) {
    if (!container || !snap) return;
    const innerEl = container.querySelector?.("#wp-editor-scroll");
    if (innerEl) innerEl.scrollTop = snap.inner;
    if ("scrollTop" in container) container.scrollTop = snap.containerTop;
    if (snap.panelBody && "scrollTop" in snap.panelBody) {
      snap.panelBody.scrollTop = snap.panelBodyTop;
    }
  }

  function clonePoolIntoDraft(pool) {
    if (!pool || typeof pool !== "object") {
      draftPool = null;
      isNewDraft = false;
      shouldFocusNewId = false;
      savedScrollTop = 0;
      return;
    }
    const prevId = draftPool?.pool_id || "";
    const prevWasNew = isNewDraft;
    isNewDraft = Boolean(pool.__isNew);
    const nextId = String(pool.pool_id || "");
    if (prevId !== nextId || prevWasNew !== isNewDraft) {
      savedScrollTop = 0;
    }
    const eligible = filterTextGenerationProfiles(profiles);
    let members = Array.isArray(pool.members) ? [...pool.members] : [];
    if (isNewDraft && eligible.length > 0) {
      const eligibleIds = new Set(eligible.map(p => String(p.profile_id || "").trim()));
      const kept = members.filter(pid => eligibleIds.has(String(pid || "").trim()));
      if (kept.length > 0) {
        members = kept;
      } else {
        const defProf = eligible.find(p => p.profile_id === "default")?.profile_id || eligible[0].profile_id;
        members = [String(defProf || "")];
      }
    }
    draftPool = {
      pool_id: nextId,
      title: String(pool.title || ""),
      description: String(pool.description || ""),
      strategy: String(pool.strategy || "priority_fallback"),
      members,
      cooldown_sec: Number.isInteger(Number(pool.cooldown_sec)) ? Number(pool.cooldown_sec) : 60,
      enabled: pool.enabled !== false,
      referenced_by: Array.isArray(pool.referenced_by) ? [...pool.referenced_by] : [],
      effective_strategy: pool.effective_strategy ? String(pool.effective_strategy) : "",
      effective_members: Array.isArray(pool.effective_members) ? [...pool.effective_members] : null,
      effective_source: pool.effective_source ? String(pool.effective_source) : "base",
      member_details: Array.isArray(pool.member_details) ? pool.member_details : []
    };
    if (isNewDraft && !prevWasNew) {
      shouldFocusNewId = true;
    }
  }

  async function loadMeta() {
    loadingMeta = true;
    try {
      const [profResp, wpResp] = await Promise.all([
        client.call("cognition/profile/list", {}),
        client.call("cognition/workpool/list", {})
      ]);
      const profData = unwrapClientOrThrow(client, profResp) || {};
      const rawProfs = profData.profiles?.profiles || profData.profiles || [];
      profiles = Array.isArray(rawProfs) ? rawProfs : [];

      const wpData = unwrapClientOrThrow(client, wpResp) || {};
      const nextCd = wpData.cooldowns && typeof wpData.cooldowns === "object"
        ? wpData.cooldowns
        : (bus.getState("workpoolCooldowns") || {});
      cooldowns = nextCd;
      bus.setState("workpoolCooldowns", cooldowns);
      const nextInf = wpData.engine_inflight && typeof wpData.engine_inflight === "object"
        ? wpData.engine_inflight
        : (bus.getState("workpoolEngineInflight") || {});
      engineInflight = nextInf;
      bus.setState("workpoolEngineInflight", engineInflight);

      if (isNewDraft && draftPool) {
        const eligible = filterTextGenerationProfiles(profiles);
        const eligibleIds = new Set(eligible.map(p => String(p.profile_id || "").trim()));
        if (eligibleIds.size > 0 && !draftPool.members.some(pid => eligibleIds.has(pid))) {
          const defProf = eligible.find(p => p.profile_id === "default")?.profile_id || eligible[0].profile_id;
          draftPool.members = [String(defProf || "")];
        }
      }
      if (!draftPool && bus.getState("activeWorkpool")) {
        clonePoolIntoDraft(bus.getState("activeWorkpool"));
      }
    } catch (_) {
      const cachedCd = bus.getState("workpoolCooldowns");
      if (cachedCd && typeof cachedCd === "object") cooldowns = cachedCd;
    } finally {
      loadingMeta = false;
      render();
    }
  }

  function captureEditorInputs() {
    if (!container || !draftPool) return;
    const pidEl = container.querySelector("#wp-ed-id");
    const titleEl = container.querySelector("#wp-ed-title");
    const descEl = container.querySelector("#wp-ed-desc");
    const stratEl = container.querySelector("#wp-ed-strategy");
    const cdEl = container.querySelector("#wp-ed-cooldown");
    const enEl = container.querySelector("#wp-ed-enabled");
    if (pidEl && isNewDraft) draftPool.pool_id = pidEl.value;
    if (titleEl) draftPool.title = titleEl.value;
    if (descEl) draftPool.description = descEl.value;
    if (stratEl) draftPool.strategy = stratEl.value;
    if (cdEl) draftPool.cooldown_sec = cdEl.value === "" ? "" : Number(cdEl.value);
    if (enEl && draftPool.pool_id !== "default") draftPool.enabled = Boolean(enEl.checked);
  }

  async function handleSave() {
    if (!draftPool || saving) return;
    captureEditorInputs();
    const check = validateWorkpoolForm(draftPool, profiles);
    if (!check.ok) {
      showPortalToast(check.error, true);
      return;
    }
    saving = true;
    render();
    try {
      const resp = await client.call("cognition/workpool/save", check.normalized);
      const out = unwrapClientOrThrow(client, resp) || {};
      const nextWp = out.workpool && typeof out.workpool === "object"
        ? { ...out.workpool, referenced_by: draftPool.referenced_by || [] }
        : { ...check.normalized, referenced_by: draftPool.referenced_by || [] };
      clonePoolIntoDraft(nextWp);
      bus.setState("activeWorkpool", nextWp);
      bus.emit("cognition:workpools:updated", { pool_id: check.normalized.pool_id });
      showPortalToast(`Saved cognitive workpool '${check.normalized.pool_id}'.`);
    } catch (err) {
      showPortalToast(err?.message || "Failed saving cognitive workpool", true);
    } finally {
      saving = false;
      render();
    }
  }

  async function handleDelete() {
    if (!draftPool || isNewDraft || saving) return;
    const targetPoolId = draftPool.pool_id;
    if (targetPoolId === "default") {
      showPortalToast("Cannot delete the baseline 'default' workpool.", true);
      return;
    }
    if (!(await uiConfirm({
      title: "Delete Cognitive Workpool",
      message: `Delete cognitive workpool "${targetPoolId}" permanently?`,
      confirmLabel: "Delete Workpool",
      danger: true
    }))) return;
    saving = true;
    render();
    try {
      const resp = await client.call("cognition/workpool/delete", { pool_id: targetPoolId });
      unwrapClientOrThrow(client, resp);
      showPortalToast(`Deleted cognitive workpool '${targetPoolId}'.`);
      draftPool = null;
      bus.emit("cognition:workpools:updated", { deleted: targetPoolId });
    } catch (err) {
      showPortalToast(err?.message || "Failed deleting cognitive workpool", true);
    } finally {
      saving = false;
      render();
    }
  }

  function buildMembersListHtml(members, profileById, mergedCooldowns, canEdit) {
    const mergedInf = getMergedEngineInflight();
    const detailByPid = new Map(
      (Array.isArray(draftPool?.member_details) ? draftPool.member_details : []).map(d => [String(d?.profile_id || ""), d])
    );
    return members.map((pid, idx) => {
      const meta = profileById.get(pid) || {};
      const det = detailByPid.get(pid) || {};
      const badge = formatWorkpoolMemberBadge(meta);
      const cdInfo = mergedCooldowns[pid];
      const cdTtl = cdInfo && Number(cdInfo.ttl_sec || 0) > 0 ? Number(cdInfo.ttl_sec) : 0;
      const engId = String(meta.engine_id || det.engine_id || "");
      const infCnt = Number(det.inflight ?? (engId ? mergedInf[engId] : 0) ?? 0);
      const nonTextWarn = meta.task && !isTextGenerationProfile(meta);
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 9px;border:1px solid var(--border);border-radius:6px;background:var(--bg-subtle);">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;">
            <span style="font-size:0.7rem;color:var(--muted);font-family:monospace;">#${idx + 1}</span>
            <span style="display:inline-flex;align-items:center;gap:4px;font-size:0.68rem;padding:1px 6px;border-radius:4px;border:1px solid ${badge.isCloud ? "var(--status-purple-border)" : "var(--status-success-border)"};background:${badge.isCloud ? "var(--status-purple-bg)" : "var(--status-success-bg)"};color:${badge.isCloud ? "var(--status-purple)" : "var(--status-success)"};font-family:monospace;">${iconSpanHtml(badge.isCloud ? "cloud" : "server", { size: 11 })} ${badge.isCloud ? "Cloud" : "Local"}</span>
            <code style="font-size:0.77rem;color:var(--text);">${escapeHtml(pid)}</code>
            ${meta.name ? `<span style="font-size:0.72rem;color:var(--muted);">(${escapeHtml(meta.name)})</span>` : ""}
            ${meta.max_model_len ? `<span style="font-size:0.66rem;color:var(--muted);font-family:monospace;">ctx:${Number(meta.max_model_len)}</span>` : ""}
            ${infCnt > 0 ? `<span style="font-size:0.64rem;padding:1px 5px;border-radius:4px;background:var(--status-info-bg);color:var(--status-info);border:1px solid var(--status-info-border);font-family:monospace;" title="Active in-flight requests on engine ${escapeHtml(engId)}">${infCnt} active</span>` : ""}
            ${cdTtl > 0 ? `<span class="status-pill waiting" style="font-size:0.64rem;padding:1px 5px;" title="${escapeHtml(cdInfo?.reason || "In cooldown")}">Cooldown ${cdTtl}s</span>` : ""}
            ${nonTextWarn ? `<span style="font-size:0.64rem;padding:1px 5px;border-radius:4px;background:var(--status-danger-bg);color:var(--status-danger);border:1px solid var(--status-danger-border);">Non-text task: ${escapeHtml(meta.task)}</span>` : ""}
          </div>
          ${canEdit ? `
            <div style="display:flex;gap:4px;white-space:nowrap;">
              <button type="button" class="btn btn-sm btn-ghost wp-move-up" data-idx="${idx}" ${idx === 0 ? "disabled" : ""} title="Move up">${iconSpanHtml("chevron-up", { size: 12 })}</button>
              <button type="button" class="btn btn-sm btn-ghost wp-move-down" data-idx="${idx}" ${idx === members.length - 1 ? "disabled" : ""} title="Move down">${iconSpanHtml("chevron-down", { size: 12 })}</button>
              <button type="button" class="btn btn-sm btn-ghost wp-remove-mem" data-idx="${idx}" style="color:var(--status-danger);" ${members.length <= 1 ? "disabled" : ""} title="Remove member">${iconSpanHtml("x", { size: 12 })}</button>
            </div>
          ` : ""}
        </div>
      `;
    }).join("");
  }

  function buildAddMemberOptionsHtml(eligibleProfiles, availableToAdd) {
    if (availableToAdd.length > 0) {
      return availableToAdd.map(p => {
        const badge = formatWorkpoolMemberBadge(p);
        return `<option value="${escapeHtml(p.profile_id || "")}">${escapeHtml(badge.icon)} ${escapeHtml(p.profile_id || "")} — ${escapeHtml(p.name || p.model_name || "")}</option>`;
      }).join("");
    }
    return `<option value="">${eligibleProfiles.length ? "All enabled text generation profiles already in workpool" : "No enabled text generation profiles available"}</option>`;
  }

  function bindMemberRowHandlers(scopeEl) {
    if (!scopeEl) return;
    scopeEl.querySelectorAll(".wp-move-up").forEach(btn => {
      btn.addEventListener("click", () => {
        captureEditorInputs();
        draftPool.members = reorderWorkpoolMembers(draftPool.members, Number(btn.dataset.idx), -1);
        renderMembersSectionInPlace();
      });
    });
    scopeEl.querySelectorAll(".wp-move-down").forEach(btn => {
      btn.addEventListener("click", () => {
        captureEditorInputs();
        draftPool.members = reorderWorkpoolMembers(draftPool.members, Number(btn.dataset.idx), 1);
        renderMembersSectionInPlace();
      });
    });
    scopeEl.querySelectorAll(".wp-remove-mem").forEach(btn => {
      btn.addEventListener("click", () => {
        captureEditorInputs();
        const idx = Number(btn.dataset.idx);
        if (draftPool.members.length > 1 && idx >= 0 && idx < draftPool.members.length) {
          draftPool.members = draftPool.members.filter((_, i) => i !== idx);
          renderMembersSectionInPlace();
        }
      });
    });
  }

  function renderMembersSectionInPlace() {
    if (!container || !draftPool) return;
    const listEl = container.querySelector("#wp-members-list");
    if (!listEl) {
      render();
      return;
    }
    const scrollSnap = captureScrollPositions();
    const canEdit = client.role === "admin";
    const profileById = new Map(profiles.map(p => [String(p.profile_id || ""), p]));
    const members = Array.isArray(draftPool.members) ? draftPool.members : [];
    const eligibleProfiles = filterTextGenerationProfiles(profiles);
    const availableToAdd = eligibleProfiles.filter(p => !members.includes(String(p.profile_id || "")));
    const mergedCooldowns = getMergedCooldowns();

    const countEl = container.querySelector("#wp-members-count");
    if (countEl) countEl.textContent = `ORDERED TEXT GENERATION MEMBERS (${members.length})`;

    listEl.innerHTML = buildMembersListHtml(members, profileById, mergedCooldowns, canEdit);
    hydrateSvgIcons(listEl);
    bindMemberRowHandlers(listEl);

    const addMemSel = container.querySelector("#wp-add-member-select");
    const addMemBtn = container.querySelector("#wp-add-member-btn");
    if (addMemSel) addMemSel.innerHTML = buildAddMemberOptionsHtml(eligibleProfiles, availableToAdd);
    if (addMemBtn) addMemBtn.disabled = availableToAdd.length === 0;

    restoreScrollPositions(scrollSnap);
  }

  function render() {
    if (!container) return;
    const scrollSnap = captureScrollPositions();
    const canEdit = client.role === "admin";
    const mergedCooldowns = getMergedCooldowns();

    if (!draftPool) {
      container.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:0.8rem;">Select a workpool from Cognitive Workpools or click <b>+ Workpool</b> to configure failover strategy, ordered generation members, and cooldown recovery.</div>`;
      return;
    }

    const profileById = new Map(profiles.map(p => [String(p.profile_id || ""), p]));
    const members = Array.isArray(draftPool.members) ? draftPool.members : [];
    const eligibleProfiles = filterTextGenerationProfiles(profiles);
    const availableToAdd = eligibleProfiles.filter(p => !members.includes(String(p.profile_id || "")));
    const refList = Array.isArray(draftPool.referenced_by) ? draftPool.referenced_by : [];
    const isDefaultPool = draftPool.pool_id === "default";
    const deleteBlockedReason = isDefaultPool
      ? "Baseline 'default' workpool cannot be deleted."
      : (refList.length > 0 ? `Referenced by: ${refList.join(", ")}` : "");

    const membersHtml = buildMembersListHtml(members, profileById, mergedCooldowns, canEdit);
    const refsHtml = refList.map(refCp => (
      `<button type="button" class="btn btn-sm btn-ghost wp-ref-link" data-ref-cp="${escapeHtml(refCp)}" style="padding:2px 7px;font-size:0.7rem;font-family:monospace;" title="Inspect in Class Explorer"><code>${escapeHtml(refCp)}</code></button>`
    )).join(" ");

    container.innerHTML = `
      <div id="wp-editor-scroll" style="display:flex;flex-direction:column;height:100%;padding:14px;gap:12px;overflow-y:auto;">
        <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:-14px -14px 2px -14px;padding:10px 14px;">
          <div>
            <div style="font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("shuffle", { size: 14 })} ${isNewDraft ? "New Cognitive Workpool" : "Workpool Editor — "}<code style="color:var(--accent-text);">${escapeHtml(draftPool.pool_id || "new")}</code></div>
            <div style="font-size:0.72rem;color:var(--muted);">Ordered text-generation failover across local or cloud cognitive profiles with context-fit cascading.</div>
          </div>
          <div style="display:flex;gap:6px;align-items:center;">
            ${loadingMeta ? `<span style="font-size:0.7rem;color:var(--muted);">syncing...</span>` : ""}
            ${(canEdit && !isNewDraft) ? `<button id="wp-del-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);" ${deleteBlockedReason || saving ? "disabled" : ""} title="${escapeHtml(deleteBlockedReason || "Delete workpool")}">${iconSpanHtml("trash", { size: 12 })} Delete</button>` : ""}
            ${canEdit ? `<button id="wp-save-btn" class="btn btn-sm" type="button" ${saving ? "disabled" : ""}>${saving ? "Saving..." : `${iconSpanHtml("save", { size: 12 })} Save Workpool`}</button>` : ""}
          </div>
        </div>

        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Pool ID (lowercase slug)</label>
            <input id="wp-ed-id" type="text" value="${escapeHtml(draftPool.pool_id)}" placeholder="e.g. cloud_primary_hybrid" ${canEdit && isNewDraft ? "" : "disabled"} style="width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;font-family:monospace;margin-top:3px;" />
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Title</label>
            <input id="wp-ed-title" type="text" value="${escapeHtml(draftPool.title)}" placeholder="Human-readable workpool title" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
          </div>
        </div>

        <div>
          <label style="font-size:0.72rem;color:var(--muted);">Description</label>
          <input id="wp-ed-desc" type="text" value="${escapeHtml(draftPool.description)}" placeholder="Routing policy description" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;" />
        </div>

        <div style="display:grid;grid-template-columns:1fr 150px auto;gap:8px;align-items:end;">
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Dispatch Strategy</label>
            <select id="wp-ed-strategy" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;">
              <option value="priority_fallback" ${draftPool.strategy === "priority_fallback" ? "selected" : ""}>priority_fallback (Ordered Waterfall)</option>
              <option value="round_robin" ${draftPool.strategy === "round_robin" ? "selected" : ""}>round_robin (Atomic EKV Rotation)</option>
              <option value="least_busy" ${draftPool.strategy === "least_busy" ? "selected" : ""}>least_busy (Least Busy Engine)</option>
            </select>
          </div>
          <div>
            <label style="font-size:0.72rem;color:var(--muted);">Cooldown Sec (0–600)</label>
            <input id="wp-ed-cooldown" type="number" min="0" max="600" step="1" value="${escapeHtml(String(draftPool.cooldown_sec))}" ${canEdit ? "" : "disabled"} style="width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;font-family:monospace;margin-top:3px;" />
          </div>
          <label style="display:flex;align-items:center;gap:6px;font-size:0.76rem;padding-bottom:6px;cursor:${canEdit && !isDefaultPool ? "pointer" : "not-allowed"};">
            <input id="wp-ed-enabled" type="checkbox" ${draftPool.enabled ? "checked" : ""} ${canEdit && !isDefaultPool ? "" : "disabled"} />
            <span>Enabled</span>
          </label>
        </div>

        ${draftPool.effective_source && draftPool.effective_source !== "base" ? `
          <div style="font-size:0.72rem;padding:7px 9px;border-radius:6px;border:1px solid var(--accent-border);background:var(--accent-soft);color:var(--accent-text);">
            ${iconSpanHtml("sliders", { size: 12 })} <b>Active Mode Override (<code>${escapeHtml(draftPool.effective_source)}</code>):</b> runtime effective strategy is <code>${escapeHtml(draftPool.effective_strategy || draftPool.strategy)}</code>${Array.isArray(draftPool.effective_members) ? ` with members <code>${escapeHtml(draftPool.effective_members.join(", "))}</code>` : ""}.
          </div>
        ` : ""}

        <div style="display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--border);padding-top:10px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <span id="wp-members-count" style="font-size:0.73rem;font-weight:700;color:var(--muted);">ORDERED TEXT GENERATION MEMBERS (${members.length})</span>
            <span style="font-size:0.69rem;color:var(--muted);">Context-window overflows cascade without cooldown.</span>
          </div>
          <div id="wp-members-list" style="display:flex;flex-direction:column;gap:5px;">
            ${membersHtml}
          </div>
          ${canEdit ? `
            <div id="wp-add-member-wrap" style="display:flex;gap:6px;margin-top:3px;">
              <select id="wp-add-member-select" style="flex:1;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.76rem;">
                ${buildAddMemberOptionsHtml(eligibleProfiles, availableToAdd)}
              </select>
              <button id="wp-add-member-btn" class="btn btn-sm btn-ghost" type="button" ${availableToAdd.length === 0 ? "disabled" : ""}>+ Add Member</button>
            </div>
          ` : ""}
        </div>

        ${refList.length > 0 ? `
          <div style="font-size:0.72rem;color:var(--muted);border-top:1px solid var(--border);padding-top:8px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <span><b>Referenced by:</b></span>
            ${refsHtml}
          </div>
        ` : ""}
      </div>
    `;

    hydrateSvgIcons(container);
    restoreScrollPositions(scrollSnap);

    if (shouldFocusNewId && isNewDraft) {
      shouldFocusNewId = false;
      const idEl = container.querySelector("#wp-ed-id");
      if (idEl && !idEl.disabled) idEl.focus();
    }

    const saveBtn = container.querySelector("#wp-save-btn");
    if (saveBtn) saveBtn.addEventListener("click", handleSave);
    const delBtn = container.querySelector("#wp-del-btn");
    if (delBtn) delBtn.addEventListener("click", handleDelete);

    bindMemberRowHandlers(container);

    const addMemBtn = container.querySelector("#wp-add-member-btn");
    const addMemSel = container.querySelector("#wp-add-member-select");
    if (addMemBtn && addMemSel) {
      addMemBtn.addEventListener("click", () => {
        captureEditorInputs();
        const pid = String(addMemSel.value || "").trim();
        const matchedProf = profiles.find(p => String(p.profile_id || "").trim() === pid);
        if (!pid || draftPool.members.includes(pid)) return;
        if (matchedProf && !isTextGenerationProfile(matchedProf)) {
          showPortalToast(`Profile '${pid}' is not a text_to_text generation profile.`, true);
          return;
        }
        draftPool.members = [...draftPool.members, pid];
        renderMembersSectionInPlace();
      });
    }

    container.querySelectorAll(".wp-ref-link").forEach(btn => {
      btn.addEventListener("click", () => {
        const refCp = String(btn.dataset.refCp || "").trim();
        if (!refCp) return;
        bus.setState("activeClassPath", refCp);
        bus.switchToModuleTab?.("ui.system.class_explorer", "system_ops");
      });
    });
  }

  return {
    mount(el) {
      container = el;
      const existingActive = bus.getState("activeWorkpool");
      if (existingActive) clonePoolIntoDraft(existingActive);

      unsubs = [
        bus.on("state:activeWorkpool", (wp) => {
          clonePoolIntoDraft(wp);
          render();
        }),
        bus.on("cognition:workpool:selected", (wp) => {
          clonePoolIntoDraft(wp);
          render();
        }),
        bus.on("state:workpoolCooldowns", (cd) => {
          if (cd && typeof cd === "object") cooldowns = cd;
          render();
        }),
        bus.on("state:workpoolEngineInflight", (inf) => {
          if (inf && typeof inf === "object") engineInflight = inf;
          render();
        }),
        bus.on("cognition:profiles:updated", () => loadMeta()),
        bus.on("cognition:workpools:updated", () => loadMeta()),
        bus.on("system:mode:updated", () => loadMeta())
      ];
      render();
      loadMeta();
    },
    unmount() {
      for (const off of unsubs) {
        if (typeof off === "function") off();
      }
      unsubs = [];
      container = null;
    }
  };
}
