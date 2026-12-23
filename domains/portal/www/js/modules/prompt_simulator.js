// SPDX-License-Identifier: Apache-2.0
// Prompt & Context Simulator (ui.cognition.prompt_simulator)
// Read-only dry-run assembly of cognition.core.turn ChatML prompt, 8-section
// chars/4 token budget bar, and runtime-parity CBAC tool catalog inspection.

import {
  hasCapability,
  unwrapClientOrThrow,
  showPortalToast
} from "../crypto_edge.js?v=1796500060";
import {
  buildInferenceTargetGroups,
  isTextGenerationProfile
} from "./cognition_workpools.js?v=1796500060";
import { createSvgIcon } from "../svg_icons.js?v=1796500060";

const SECTION_COLORS = {
  persona_and_cadence: "#38bdf8",
  system_directives: "#6366f1",
  active_skills: "#a855f7",
  operational_invariants: "#2dd4bf",
  episodic_anchors: "#f59e0b",
  room_artifacts: "#ec4899",
  room_transcript: "#22c55e",
  active_turn: "#f97316"
};

function makeEl(tag, opts = {}, children = []) {
  const el = document.createElement(tag);
  if (opts.className) el.className = opts.className;
  if (opts.text !== undefined && opts.text !== null) el.textContent = String(opts.text);
  if (opts.title) el.title = String(opts.title);
  if (opts.type && (tag === "button" || tag === "input")) el.type = opts.type;
  if (opts.placeholder && ("placeholder" in el)) el.placeholder = String(opts.placeholder);
  if (opts.value !== undefined) el.value = String(opts.value);
  if (opts.rows !== undefined && tag === "textarea") el.rows = Number(opts.rows);
  if (opts.style) el.style.cssText = opts.style;
  for (const child of children) {
    if (child !== null && child !== undefined) {
      el.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
  }
  return el;
}

function clearNode(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function isAdminClient(client) {
  if (!client) return false;
  if (String(client.role || "").toLowerCase() === "admin") return true;
  if (typeof hasCapability === "function" && hasCapability(client, "*")) return true;
  return false;
}

/** Validates simulator controls and constructs the strict zero-default payload for cognition/prompt/simulate. */
export function buildSimulatePayload(state = {}) {
  const roomId = String(state.room_id || "").trim();
  if (!roomId) {
    throw new Error("Select a room before running prompt simulation.");
  }
  const personaId = String(state.persona_id || "").trim();
  if (!personaId) {
    throw new Error("Select a persona before running prompt simulation.");
  }
  const payload = {
    room_id: roomId,
    persona_id: personaId
  };
  if (state.sample_message !== undefined && state.sample_message !== null && String(state.sample_message).trim() !== "") {
    payload.sample_message = String(state.sample_message);
  }
  const asPid = String(state.as_principal_id || "").trim();
  if (asPid) {
    payload.as_principal_id = asPid;
  }
  const cogProfId = String(state.cognitive_profile_id || "").trim();
  if (cogProfId) {
    payload.cognitive_profile_id = cogProfId;
  }
  return payload;
}

/** Computes proportional width percentages across prompt sections, output reserve, and headroom. */
export function computeBudgetSegments(sections = [], budget = {}) {
  const maxModelLen = Math.max(1, Number(budget.max_model_len || 8192));
  const outputReserve = Math.max(0, Number(budget.output_reserve_tokens ?? 2048));
  const totalPromptEst = Math.max(0, Number(budget.total_prompt_est_tokens || 0));
  const denom = Math.max(maxModelLen, totalPromptEst + outputReserve, 1);

  const list = Array.isArray(sections) ? sections : [];
  const segments = list.map(sec => {
    const est = Math.max(0, Number(sec?.est_tokens || 0));
    const key = String(sec?.key || "other");
    return {
      key,
      label: String(sec?.label || key),
      chars: Math.max(0, Number(sec?.chars || 0)),
      est_tokens: est,
      pct: Number(((est / denom) * 100).toFixed(2)),
      color: SECTION_COLORS[key] || "#94a3b8"
    };
  });

  const remainingTokens = Math.max(0, maxModelLen - totalPromptEst - outputReserve);
  return {
    totalDenominator: denom,
    segments,
    outputReserveTokens: outputReserve,
    outputReservePct: Number(((outputReserve / denom) * 100).toFixed(2)),
    remainingTokens,
    remainingPct: Number(((remainingTokens / denom) * 100).toFixed(2)),
    overBudget: Boolean(budget.over_budget ?? (totalPromptEst > Math.max(0, maxModelLen - outputReserve)))
  };
}

/** Filters inspected CBAC tool catalog rows by status, source, skill stem, and search text. */
export function filterToolCatalog(tools = [], filters = {}) {
  const list = Array.isArray(tools) ? tools : [];
  const statusFilter = String(filters.status || "all").trim();
  const sourceFilter = String(filters.source || "all").trim();
  const skillStemFilter = String(filters.skillStem || "").trim();
  const query = String(filters.search || "").trim().toLowerCase();

  return list.filter(item => {
    if (!item || typeof item !== "object") return false;
    if (statusFilter !== "all" && item.cbac_status !== statusFilter) return false;
    if (sourceFilter !== "all" && item.source !== sourceFilter) return false;

    const stems = Array.isArray(item.matched_skill_stems) ? item.matched_skill_stems : [];
    if (skillStemFilter === "__matched__") {
      if (stems.length === 0) return false;
    } else if (skillStemFilter && !stems.includes(skillStemFilter)) {
      return false;
    }

    if (query) {
      const hay = [
        item.name,
        item.source,
        item.domain,
        item.class_path,
        item.description,
        item.reason
      ].filter(Boolean).join(" ").toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });
}

export function createPromptSimulatorModule({ client, bus = null }) {
  let rootEl = null;
  let unmounted = false;
  let unsubs = [];

  const state = {
    rooms: [],
    personas: [],
    principals: [],
    workpools: [],
    profiles: [],
    selectedRoomId: "",
    selectedPersonaId: "",
    selectedInferenceTarget: "",
    asPrincipalId: "",
    sampleMessage: "Summarize current room state and available tools.",
    activeTab: "sections", // "sections" | "tools" | "prompt"
    promptViewMode: "messages", // "messages" | "raw"
    expandedSections: new Set(["persona_and_cadence", "active_turn"]),
    toolStatusFilter: "all",
    toolSourceFilter: "all",
    toolSkillStemFilter: "",
    toolSearchText: "",
    loadingMeta: false,
    simulating: false,
    errorMsg: "",
    simResult: null
  };

  let roomSelEl = null;
  let personaSelEl = null;
  let targetSelEl = null;
  let callerSelEl = null;
  let msgTextareaEl = null;
  let simBtnEl = null;
  let errorBannerEl = null;
  let outputAreaEl = null;

  function resolveTargetMaxModelLen(targetVal) {
    const clean = String(targetVal || "").trim();
    if (!clean) return null;
    const textProfs = state.profiles.filter(isTextGenerationProfile);
    const profById = new Map(textProfs.map(p => [String(p.profile_id || "").trim(), p]));
    const wp = state.workpools.find(
      w => w && w.enabled !== false && (w.pool_id === clean || `cognition.workpool.${w.pool_id}` === clean)
    );
    if (wp && Array.isArray(wp.members)) {
      for (const mid of wp.members) {
        const mp = profById.get(String(mid || "").trim());
        if (mp && Number(mp.max_model_len) > 0) return Number(mp.max_model_len);
      }
    }
    const bareProfId = clean.startsWith("cognition.profile.") ? clean.slice("cognition.profile.".length) : clean;
    const dp = profById.get(bareProfId);
    if (dp && Number(dp.max_model_len) > 0) return Number(dp.max_model_len);
    return null;
  }

  function renderSelectors() {
    if (roomSelEl) {
      clearNode(roomSelEl);
      if (state.rooms.length === 0) {
        roomSelEl.appendChild(makeEl("option", { value: "", text: "(No accessible rooms)" }));
      } else {
        for (const r of state.rooms) {
          const id = r.room_id || r.node_id || "";
          const name = r.name || r.title || id;
          const typ = r.type || "public";
          const opt = makeEl("option", { value: id, text: `${name} (${typ})` });
          if (state.selectedRoomId === id) opt.selected = true;
          roomSelEl.appendChild(opt);
        }
      }
    }

    if (personaSelEl) {
      clearNode(personaSelEl);
      if (state.personas.length === 0) {
        for (const fallbackId of ["ident_archimedes", "ident_robin", "ident_goose"]) {
          const opt = makeEl("option", { value: fallbackId, text: fallbackId });
          if (state.selectedPersonaId === fallbackId) opt.selected = true;
          personaSelEl.appendChild(opt);
        }
      } else {
        for (const p of state.personas) {
          const id = p.principal_id || p.node_id || "";
          const label = p.display_name || p.title || id;
          const opt = makeEl("option", { value: id, text: `${label} (${id})` });
          if (state.selectedPersonaId === id) opt.selected = true;
          personaSelEl.appendChild(opt);
        }
      }
    }

    if (targetSelEl) {
      clearNode(targetSelEl);
      const groups = buildInferenceTargetGroups(
        state.workpools,
        state.profiles,
        state.selectedInferenceTarget,
        { emptyLabel: "Persona Default (Resolved)" }
      );
      if (groups.emptyOption) {
        const opt = makeEl("option", { value: groups.emptyOption.value, text: groups.emptyOption.label });
        if (groups.emptyOption.selected) opt.selected = true;
        targetSelEl.appendChild(opt);
      }
      if (groups.workpoolOptions.length > 0) {
        const grp = makeEl("optgroup", {});
        grp.label = "🔀 Cognitive Workpools";
        for (const o of groups.workpoolOptions) {
          const opt = makeEl("option", { value: o.value, text: o.label });
          if (o.selected) opt.selected = true;
          grp.appendChild(opt);
        }
        targetSelEl.appendChild(grp);
      }
      if (groups.profileOptions.length > 0) {
        const grp = makeEl("optgroup", {});
        grp.label = "🧠 Direct Cognitive Profiles (Pinned)";
        for (const o of groups.profileOptions) {
          const opt = makeEl("option", { value: o.value, text: o.label });
          if (o.selected) opt.selected = true;
          grp.appendChild(opt);
        }
        targetSelEl.appendChild(grp);
      }
      if (groups.fallbackOption) {
        const grp = makeEl("optgroup", {});
        grp.label = "⚠️ Current / Custom Value";
        const opt = makeEl("option", { value: groups.fallbackOption.value, text: groups.fallbackOption.label });
        opt.selected = true;
        grp.appendChild(opt);
        targetSelEl.appendChild(grp);
      }
    }

    if (callerSelEl) {
      clearNode(callerSelEl);
      const selfOpt = makeEl("option", {
        value: "",
        text: `Self (${client?.principalId || "caller"})`
      });
      if (!state.asPrincipalId) selfOpt.selected = true;
      callerSelEl.appendChild(selfOpt);
      for (const u of state.principals) {
        const id = u.principal_id || u.node_id || "";
        if (!id) continue;
        const label = u.display_name || u.title || id;
        const role = u.role || u.type || "";
        const opt = makeEl("option", { value: id, text: `${label} [${role}] (${id})` });
        if (state.asPrincipalId === id) opt.selected = true;
        callerSelEl.appendChild(opt);
      }
    }
  }

  function renderErrorBanner() {
    if (!errorBannerEl) return;
    if (!state.errorMsg) {
      errorBannerEl.style.display = "none";
      errorBannerEl.textContent = "";
    } else {
      errorBannerEl.style.display = "block";
      errorBannerEl.textContent = state.errorMsg;
    }
  }

  function renderBudgetCard(result) {
    const rawBudget = result.budget || {};
    const targetOverrideCtx = resolveTargetMaxModelLen(state.selectedInferenceTarget);
    const budget = targetOverrideCtx ? { ...rawBudget, max_model_len: targetOverrideCtx } : rawBudget;
    const sections = Array.isArray(result.sections) ? result.sections : [];
    const layout = computeBudgetSegments(sections, budget);
    const caller = result.caller || {};
    const persona = result.persona || {};

    const card = makeEl("div", {
      style: "padding:10px;border-radius:8px;background:var(--bg-subtle);border:1px solid var(--border);margin-bottom:8px;"
    });

    const topRow = makeEl("div", {
      style: "display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-bottom:7px;"
    }, [
      makeEl("div", { style: "display:flex;flex-wrap:wrap;align-items:center;gap:8px;" }, [
        makeEl("span", {
          text: `${persona.display_name || persona.principal_id || state.selectedPersonaId} @ ${result.room?.name || state.selectedRoomId}`,
          style: "font-size:0.8rem;font-weight:700;color:var(--text);"
        }),
        makeEl("span", {
          text: `Model: ${persona.model_name || "default"} (ctx ${budget.max_model_len || 8192})`,
          style: "font-size:0.71rem;color:var(--status-info);font-family:monospace;"
        }),
        makeEl("span", {
          text: `Caller: ${caller.effective_principal_id || "—"} [${caller.effective_role || "—"}]${caller.impersonated ? " (simulated)" : ""}`,
          style: "font-size:0.71rem;color:var(--text-secondary);font-family:monospace;"
        })
      ]),
      makeEl("div", { style: "display:flex;align-items:center;gap:6px;" }, [
        layout.overBudget
          ? makeEl("span", {
              text: "OVER BUDGET",
              style: "padding:2px 7px;border-radius:999px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);font-size:0.68rem;font-weight:800;"
            })
          : null,
        makeEl("span", {
          text: `${budget.total_prompt_est_tokens || 0} / ${budget.available_input_tokens || 0} avail input • est_tokens (chars/4)`,
          style: "font-size:0.72rem;font-family:monospace;color:var(--text);font-weight:600;"
        })
      ])
    ]);
    card.appendChild(topRow);

    // Stacked proportional bar
    const barTrack = makeEl("div", {
      style: "display:flex;width:100%;height:16px;border-radius:6px;overflow:hidden;background:var(--bg-code);border:1px solid var(--border);"
    });
    for (const seg of layout.segments) {
      if (seg.est_tokens <= 0) continue;
      barTrack.appendChild(makeEl("div", {
        title: `${seg.label}: ${seg.est_tokens} est_tokens (${seg.chars} chars, ${seg.pct}%)`,
        style: `width:${Math.max(0.6, seg.pct)}%;background:${seg.color};height:100%;`
      }));
    }
    if (layout.outputReserveTokens > 0) {
      barTrack.appendChild(makeEl("div", {
        title: `Output Reserve (max_tokens): ${layout.outputReserveTokens} tokens (${layout.outputReservePct}%)`,
        style: `width:${layout.outputReservePct}%;background:var(--border);height:100%;border-left:1px dashed var(--border-strong);`
      }));
    }
    card.appendChild(barTrack);

    // Legend & schema overhead note
    const legendRow = makeEl("div", {
      style: "display:flex;flex-wrap:wrap;gap:8px;margin-top:6px;font-size:0.68rem;color:var(--muted);"
    });
    for (const seg of layout.segments) {
      if (seg.est_tokens <= 0) continue;
      legendRow.appendChild(makeEl("span", { style: "display:inline-flex;align-items:center;gap:4px;" }, [
        makeEl("span", { style: `width:8px;height:8px;border-radius:2px;background:${seg.color};display:inline-block;` }),
        makeEl("span", { text: `${seg.label}: ${seg.est_tokens}` })
      ]));
    }
    legendRow.appendChild(makeEl("span", {
      text: `Output reserve: ${layout.outputReserveTokens} • Remaining: ${layout.remainingTokens} • Total util: ${budget.utilization_pct ?? 0}%`,
      style: "margin-left:auto;font-family:monospace;"
    }));
    card.appendChild(legendRow);

    card.appendChild(makeEl("div", {
      text: `Prompt chars: ${budget.total_prompt_chars || 0} | Authorized CBAC tool schemas (metadata/tool-loop catalog): ~${budget.authorized_tool_schema_est_tokens || 0} est_tokens (${budget.authorized_tool_schema_chars || 0} chars)`,
      style: "margin-top:5px;font-size:0.69rem;color:var(--muted);font-family:monospace;"
    }));
    return card;
  }

  function renderSectionsTab(result) {
    const wrap = makeEl("div", { style: "display:flex;flex-direction:column;gap:6px;" });
    const sections = Array.isArray(result.sections) ? result.sections : [];
    const totalEst = Math.max(1, Number(result.budget?.total_prompt_est_tokens || 1));

    for (const sec of sections) {
      const key = String(sec.key || "");
      const color = SECTION_COLORS[key] || "#94a3b8";
      const isExpanded = state.expandedSections.has(key);
      const est = Number(sec.est_tokens || 0);
      const sharePct = ((est / totalEst) * 100).toFixed(1);

      const box = makeEl("div", {
        style: "border-radius:7px;border:1px solid var(--border);background:var(--bg-subtle);overflow:hidden;"
      });
      const toggleBtn = makeEl("button", {
        type: "button",
        style: "display:flex;justify-content:space-between;align-items:center;width:100%;padding:7px 10px;background:transparent;border:none;color:var(--text);cursor:pointer;text-align:left;"
      }, [
        makeEl("div", { style: "display:flex;align-items:center;gap:8px;" }, [
          makeEl("span", { style: `width:9px;height:9px;border-radius:2px;background:${color};flex-shrink:0;` }),
          makeEl("span", { text: sec.label || key, style: "font-size:0.76rem;font-weight:700;" }),
          makeEl("span", { text: key, style: "font-size:0.68rem;color:var(--muted);font-family:monospace;" })
        ]),
        makeEl("div", { style: "display:flex;align-items:center;gap:10px;font-family:monospace;font-size:0.71rem;" }, [
          makeEl("span", { text: `${sec.chars || 0} chars`, style: "color:var(--muted);" }),
          makeEl("span", { text: `${est} est_tok (${sharePct}%)`, style: `color:${color};font-weight:700;` }),
          makeEl("span", { text: isExpanded ? "▾" : "▸", style: "color:var(--muted);" })
        ])
      ]);
      toggleBtn.addEventListener("click", () => {
        if (state.expandedSections.has(key)) state.expandedSections.delete(key);
        else state.expandedSections.add(key);
        renderOutputArea();
      });
      box.appendChild(toggleBtn);

      if (isExpanded) {
        box.appendChild(makeEl("pre", {
          text: sec.content ? sec.content : "(empty section — not emitted for current room/persona state)",
          style: "margin:0;padding:8px 10px;border-top:1px solid var(--border);background:var(--bg-code);color:var(--code-text);font-size:0.71rem;font-family:monospace;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;"
        }));
      }
      wrap.appendChild(box);
    }
    return wrap;
  }

  function renderToolsTab(result) {
    const catalog = result.tool_catalog || {};
    const summary = catalog.summary || {};
    const allTools = Array.isArray(catalog.tools) ? catalog.tools : [];
    const activeStems = Array.isArray(result.active_skill_stems) ? result.active_skill_stems : [];

    const wrap = makeEl("div", { style: "display:flex;flex-direction:column;gap:8px;" });

    // Summary pills + filter bar
    const summaryRow = makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:6px;align-items:center;" }, [
      makeEl("span", { text: `Total: ${summary.total_count ?? allTools.length}`, style: "padding:3px 8px;border-radius:999px;background:var(--bg-subtle);border:1px solid var(--border);color:var(--text-secondary);font-size:0.7rem;font-weight:600;" }),
      makeEl("span", { text: `Allowed: ${summary.allowed_count ?? 0}`, style: "padding:3px 8px;border-radius:999px;background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);font-size:0.7rem;font-weight:600;" }),
      makeEl("span", { text: `Approval: ${summary.requires_approval_count ?? 0}`, style: "padding:3px 8px;border-radius:999px;background:var(--status-warn-bg);border:1px solid var(--status-warn-border);color:var(--status-warn);font-size:0.7rem;font-weight:600;" }),
      makeEl("span", { text: `Denied: ${summary.denied_count ?? 0}`, style: "padding:3px 8px;border-radius:999px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);font-size:0.7rem;font-weight:600;" }),
      makeEl("span", {
        text: `Room skill stems: ${activeStems.length > 0 ? activeStems.join(", ") : "none"}`,
        style: "margin-left:auto;font-size:0.69rem;color:var(--muted);font-family:monospace;"
      })
    ]);
    wrap.appendChild(summaryRow);

    const ctrlCss = "background:var(--bg-card);border:1px solid var(--border);border-radius:5px;color:var(--text);font-size:0.72rem;padding:4px 7px;";
    const filterRow = makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:6px;align-items:center;" });

    const statusSel = makeEl("select", { style: ctrlCss });
    for (const [v, lbl] of [["all", "All Statuses"], ["allowed", "allowed"], ["requires_approval", "requires_approval"], ["denied", "denied"]]) {
      const o = makeEl("option", { value: v, text: lbl });
      if (state.toolStatusFilter === v) o.selected = true;
      statusSel.appendChild(o);
    }
    statusSel.addEventListener("change", () => { state.toolStatusFilter = statusSel.value; renderOutputArea(); });

    const sourceSel = makeEl("select", { style: ctrlCss });
    for (const [v, lbl] of [["all", "All Sources"], ["substrate_action", "substrate_action"], ["substrate_introspect", "substrate_introspect"], ["ai_invokable_workflow", "ai_invokable_workflow"]]) {
      const o = makeEl("option", { value: v, text: lbl });
      if (state.toolSourceFilter === v) o.selected = true;
      sourceSel.appendChild(o);
    }
    sourceSel.addEventListener("change", () => { state.toolSourceFilter = sourceSel.value; renderOutputArea(); });

    const stemSel = makeEl("select", { style: ctrlCss });
    stemSel.appendChild(makeEl("option", { value: "", text: "All Skill Stems" }));
    const anyMatchOpt = makeEl("option", { value: "__matched__", text: "Any matched room skill stem" });
    if (state.toolSkillStemFilter === "__matched__") anyMatchOpt.selected = true;
    stemSel.appendChild(anyMatchOpt);
    for (const st of activeStems) {
      const o = makeEl("option", { value: st, text: `stem: ${st}` });
      if (state.toolSkillStemFilter === st) o.selected = true;
      stemSel.appendChild(o);
    }
    stemSel.addEventListener("change", () => { state.toolSkillStemFilter = stemSel.value; renderOutputArea(); });

    const searchInp = makeEl("input", {
      type: "text",
      placeholder: "Filter tool name, domain, reason...",
      value: state.toolSearchText,
      style: `${ctrlCss}flex:1;min-width:160px;`
    });
    searchInp.addEventListener("input", () => {
      state.toolSearchText = searchInp.value;
      renderOutputArea();
    });

    filterRow.appendChild(statusSel);
    filterRow.appendChild(sourceSel);
    filterRow.appendChild(stemSel);
    filterRow.appendChild(searchInp);
    wrap.appendChild(filterRow);

    const filtered = filterToolCatalog(allTools, {
      status: state.toolStatusFilter,
      source: state.toolSourceFilter,
      skillStem: state.toolSkillStemFilter,
      search: state.toolSearchText
    });

    const tableWrap = makeEl("div", {
      style: "border:1px solid var(--border);border-radius:7px;overflow:auto;max-height:360px;background:var(--bg-panel);"
    });
    const table = makeEl("table", { style: "width:100%;border-collapse:collapse;font-size:0.72rem;" });
    const thead = makeEl("thead");
    const hr = makeEl("tr", { style: "background:var(--bg-subtle);text-align:left;border-bottom:1px solid var(--border);" });
    for (const col of ["Tool", "Source", "Domain", "CBAC Status", "Reason", "Stems", "Est Tok"]) {
      hr.appendChild(makeEl("th", { text: col, style: "padding:6px 8px;color:var(--accent-text);font-weight:700;white-space:nowrap;" }));
    }
    thead.appendChild(hr);
    table.appendChild(thead);

    const tbody = makeEl("tbody");
    if (filtered.length === 0) {
      const tr = makeEl("tr");
      const td = makeEl("td", {
        text: "No tools match the active filters.",
        style: "padding:14px;text-align:center;color:var(--muted);"
      });
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      for (const t of filtered) {
        const tr = makeEl("tr", { style: "border-bottom:1px solid var(--border-subtle);" });
        tr.appendChild(makeEl("td", {
          text: t.name || "",
          title: t.description || t.class_path || "",
          style: "padding:5px 8px;font-family:monospace;font-weight:600;color:var(--text);"
        }));
        tr.appendChild(makeEl("td", { text: t.source || "", style: "padding:5px 8px;color:var(--muted);font-family:monospace;" }));
        tr.appendChild(makeEl("td", { text: t.domain || "", style: "padding:5px 8px;color:var(--text-secondary);" }));

        const stColor = t.cbac_status === "allowed"
          ? "background:var(--status-success-bg);color:var(--status-success);border:1px solid var(--status-success-border);"
          : (t.cbac_status === "requires_approval"
              ? "background:var(--status-warn-bg);color:var(--status-warn);border:1px solid var(--status-warn-border);"
              : "background:var(--status-danger-bg);color:var(--status-danger);border:1px solid var(--status-danger-border);");
        const statusTd = makeEl("td", { style: "padding:5px 8px;" });
        statusTd.appendChild(makeEl("span", {
          text: t.cbac_status || "",
          style: `padding:2px 6px;border-radius:4px;font-size:0.67rem;font-family:monospace;font-weight:700;${stColor}`
        }));
        tr.appendChild(statusTd);

        tr.appendChild(makeEl("td", { text: t.reason || "", style: "padding:5px 8px;color:var(--muted);font-family:monospace;" }));
        const stemsText = Array.isArray(t.matched_skill_stems) && t.matched_skill_stems.length > 0
          ? t.matched_skill_stems.join(", ")
          : "—";
        tr.appendChild(makeEl("td", { text: stemsText, style: "padding:5px 8px;color:var(--status-purple);font-family:monospace;" }));
        tr.appendChild(makeEl("td", { text: String(t.est_tokens ?? 0), style: "padding:5px 8px;font-family:monospace;text-align:right;" }));
        tbody.appendChild(tr);
      }
    }
    table.appendChild(tbody);
    tableWrap.appendChild(table);
    wrap.appendChild(tableWrap);
    return wrap;
  }

  function renderPromptTab(result) {
    const wrap = makeEl("div", { style: "display:flex;flex-direction:column;gap:8px;" });
    const hdr = makeEl("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:8px;" });

    const toggleWrap = makeEl("div", { style: "display:flex;gap:5px;" });
    for (const [m, lbl] of [["messages", "Structured Messages"], ["raw", "Raw ChatML"]]) {
      const act = state.promptViewMode === m;
      const b = makeEl("button", {
        type: "button",
        text: lbl,
        className: `pnl-btn${act ? " active" : ""}`
      });
      b.addEventListener("click", () => {
        state.promptViewMode = m;
        renderOutputArea();
      });
      toggleWrap.appendChild(b);
    }

    const copyBtn = makeEl("button", {
      type: "button",
      className: "pnl-btn"
    }, [createSvgIcon("copy", { size: 12 }), " Copy Raw ChatML"]);
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(result.raw_prompt || "");
        showPortalToast("Raw ChatML prompt copied to clipboard.");
      } catch (err) {
        showPortalToast(`Copy failed: ${err.message}`, true);
      }
    });
    hdr.appendChild(toggleWrap);
    hdr.appendChild(copyBtn);
    wrap.appendChild(hdr);

    if (state.promptViewMode === "raw") {
      wrap.appendChild(makeEl("pre", {
        text: result.raw_prompt || "",
        style: "margin:0;padding:10px;border-radius:7px;background:var(--bg-code);border:1px solid var(--border);color:var(--code-text);font-size:0.72rem;font-family:monospace;max-height:380px;overflow:auto;white-space:pre-wrap;word-break:break-word;"
      }));
    } else {
      const msgs = Array.isArray(result.messages) ? result.messages : [];
      for (const m of msgs) {
        const roleColor = m.role === "system" ? "var(--status-info)" : (m.role === "user" ? "var(--status-success)" : "var(--status-purple)");
        const msgBox = makeEl("div", {
          style: "border:1px solid var(--border);border-radius:7px;background:var(--bg-panel);overflow:hidden;"
        }, [
          makeEl("div", {
            style: "display:flex;justify-content:space-between;align-items:center;padding:5px 9px;background:var(--bg-subtle);border-bottom:1px solid var(--border);"
          }, [
            makeEl("span", { text: String(m.role || "").toUpperCase(), style: `font-size:0.7rem;font-weight:800;color:${roleColor};font-family:monospace;` }),
            makeEl("span", { text: `${m.chars || 0} chars • ${m.est_tokens || 0} est_tok`, style: "font-size:0.69rem;color:var(--muted);font-family:monospace;" })
          ]),
          makeEl("pre", {
            text: m.content || "(assistant generation turn)",
            style: "margin:0;padding:8px 10px;background:var(--bg-code);color:var(--code-text);font-size:0.71rem;font-family:monospace;max-height:240px;overflow:auto;white-space:pre-wrap;word-break:break-word;"
          })
        ]);
        wrap.appendChild(msgBox);
      }
    }
    return wrap;
  }

  function renderOutputArea() {
    if (!outputAreaEl) return;
    clearNode(outputAreaEl);
    renderErrorBanner();

    if (state.simulating) {
      outputAreaEl.appendChild(makeEl("div", {
        text: "Simulating prompt context and evaluating CBAC tool catalog (zero LLM calls)...",
        style: "padding:18px;font-size:0.78rem;color:var(--muted);"
      }));
      return;
    }

    const res = state.simResult;
    if (!res) {
      outputAreaEl.appendChild(makeEl("div", {
        text: "Select a room and persona, optionally enter a hypothetical message, and click Simulate Prompt.",
        style: "padding:18px;font-size:0.78rem;color:var(--muted);"
      }));
      return;
    }

    outputAreaEl.appendChild(renderBudgetCard(res));

    const tabBar = makeEl("div", { style: "display:flex;gap:6px;margin-bottom:8px;" });
    const toolCount = Array.isArray(res.tool_catalog?.tools) ? res.tool_catalog.tools.length : 0;
    const tabs = [
      ["sections", `1. Sections (${Array.isArray(res.sections) ? res.sections.length : 0})`],
      ["tools", `2. CBAC Tools (${toolCount})`],
      ["prompt", "3. Prompt (Messages / Raw)"]
    ];
    for (const [id, lbl] of tabs) {
      const act = state.activeTab === id;
      const b = makeEl("button", {
        type: "button",
        text: lbl,
        className: `pnl-btn${act ? " active" : ""}`
      });
      b.addEventListener("click", () => {
        state.activeTab = id;
        renderOutputArea();
      });
      tabBar.appendChild(b);
    }
    outputAreaEl.appendChild(tabBar);

    if (state.activeTab === "tools") {
      outputAreaEl.appendChild(renderToolsTab(res));
    } else if (state.activeTab === "prompt") {
      outputAreaEl.appendChild(renderPromptTab(res));
    } else {
      outputAreaEl.appendChild(renderSectionsTab(res));
    }
  }

  async function runSimulation() {
    state.simulating = true;
    state.errorMsg = "";
    if (simBtnEl) simBtnEl.disabled = true;
    renderOutputArea();
    try {
      const payload = buildSimulatePayload({
        room_id: state.selectedRoomId,
        persona_id: state.selectedPersonaId,
        sample_message: state.sampleMessage,
        as_principal_id: isAdminClient(client) ? state.asPrincipalId : ""
      });
      const resp = await client.call("cognition/prompt/simulate", payload);
      const data = unwrapClientOrThrow(client, resp);
      if (unmounted) return;
      state.simResult = data;
    } catch (err) {
      if (!unmounted) {
        state.errorMsg = err?.message || "Prompt simulation failed.";
        showPortalToast(state.errorMsg, true);
      }
    } finally {
      if (!unmounted) {
        state.simulating = false;
        if (simBtnEl) simBtnEl.disabled = false;
        renderOutputArea();
      }
    }
  }

  async function loadInferenceMeta() {
    try {
      const [wpResp, profResp] = await Promise.all([
        client.call("cognition/workpool/list", {}).catch(() => null),
        client.call("cognition/profile/list", {}).catch(() => null)
      ]);
      if (unmounted) return;
      const wpData = wpResp ? (unwrapClientOrThrow(client, wpResp) || {}) : {};
      const profData = profResp ? (unwrapClientOrThrow(client, profResp) || {}) : {};
      const rawWps = wpData.workpools?.workpools || wpData.workpools || [];
      const rawProfs = profData.profiles?.profiles || profData.profiles || [];
      state.workpools = Array.isArray(rawWps) ? rawWps : [];
      state.profiles = Array.isArray(rawProfs) ? rawProfs : [];
      renderSelectors();
    } catch (_) {
      // keep existing metadata
    }
  }

  async function loadMetadata() {
    state.loadingMeta = true;
    try {
      const isGuest = !client.principalId || client.principalId === "guest" || client.role === "guest";
      const [roomsResp, dirResp] = await Promise.all([
        client.call("room/public/list", {}),
        isGuest ? Promise.resolve(null) : client.call("identity/primitive/list_directory", {}).catch(() => null),
        loadInferenceMeta()
      ]);
      if (unmounted) return;

      const roomsData = unwrapClientOrThrow(client, roomsResp) || {};
      state.rooms = Array.isArray(roomsData.rooms) ? roomsData.rooms : [];
      if (state.rooms.length > 0 && !state.selectedRoomId) {
        const firstRoom = state.rooms[0];
        state.selectedRoomId = firstRoom.room_id || firstRoom.node_id || "";
      }

      if (dirResp && dirResp.status === "ok") {
        try {
          const dirData = unwrapClientOrThrow(client, dirResp) || {};
          const idents = Array.isArray(dirData.identities) ? dirData.identities : [];
          state.personas = idents.filter(i => i && i.type === "persona");
          state.principals = idents;
        } catch (_) {
          state.personas = [];
          state.principals = [];
        }
      }

      const activeRoom = state.rooms.find(r => (r.room_id || r.node_id) === state.selectedRoomId);
      const roomDefPersona = activeRoom?.default_persona_id || "";
      if (!state.selectedPersonaId) {
        state.selectedPersonaId = roomDefPersona || state.personas[0]?.principal_id || "ident_archimedes";
      }
      renderSelectors();
    } catch (err) {
      if (!unmounted) {
        state.errorMsg = err?.message || "Failed loading rooms or personas.";
        showPortalToast(state.errorMsg, true);
        renderErrorBanner();
      }
    } finally {
      state.loadingMeta = false;
    }
  }

  function buildLayout(container) {
    clearNode(container);
    const wrap = makeEl("div", {
      style: "display:flex;flex-direction:column;height:100%;min-height:0;overflow-y:auto;padding:0;box-sizing:border-box;color:var(--text);"
    });

    const hdrTitle = makeEl("div", {
      style: "font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;"
    }, [
      createSvgIcon("sliders", { size: 15 }),
      "Prompt & Context Simulator"
    ]);
    const stickyHdr = makeEl("div", {
      className: "flock-sticky-hdr flock-ws-only-hdr",
      style: "margin:0;top:0;padding:10px 12px;background:var(--bg-panel);"
    }, [
      makeEl("div", { className: "flock-sticky-hdr-main" }, [
        hdrTitle,
        makeEl("div", {
          className: "flock-sticky-hdr-sub",
          text: "Inspect assembled persona prompt sections, CBAC tool visibility, and estimated token budgets."
        })
      ])
    ]);
    wrap.appendChild(stickyHdr);

    const bodyWrap = makeEl("div", {
      style: "display:flex;flex-direction:column;gap:8px;padding:10px 12px 14px 12px;flex:1 1 auto;min-height:0;"
    });
    const inputCss = "background:var(--bg-input);border:1px solid var(--border-strong);border-radius:6px;color:var(--text);font-size:0.75rem;padding:5px 8px;box-sizing:border-box;";
    const controlsCard = makeEl("div", {
      style: "display:flex;flex-direction:column;gap:7px;padding:9px;border-radius:8px;background:var(--bg-subtle);border:1px solid var(--border);"
    });

    const row1 = makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;" });

    roomSelEl = makeEl("select", { style: `${inputCss}min-width:190px;flex:1;` });
    roomSelEl.addEventListener("change", () => {
      state.selectedRoomId = roomSelEl.value;
      const rm = state.rooms.find(r => (r.room_id || r.node_id) === state.selectedRoomId);
      if (rm?.default_persona_id) {
        state.selectedPersonaId = rm.default_persona_id;
        renderSelectors();
      }
    });
    row1.appendChild(makeEl("div", { style: "display:flex;flex-direction:column;gap:3px;flex:1;min-width:190px;" }, [
      makeEl("label", { text: "Room Context", style: "font-size:0.69rem;color:var(--muted);font-weight:700;" }),
      roomSelEl
    ]));

    personaSelEl = makeEl("select", { style: `${inputCss}min-width:180px;flex:1;` });
    personaSelEl.addEventListener("change", () => { state.selectedPersonaId = personaSelEl.value; });
    row1.appendChild(makeEl("div", { style: "display:flex;flex-direction:column;gap:3px;flex:1;min-width:180px;" }, [
      makeEl("label", { text: "Target Persona", style: "font-size:0.69rem;color:var(--muted);font-weight:700;" }),
      personaSelEl
    ]));

    targetSelEl = makeEl("select", { style: `${inputCss}min-width:190px;flex:1;` });
    targetSelEl.addEventListener("change", () => {
      state.selectedInferenceTarget = targetSelEl.value;
      if (state.simResult) renderOutputArea();
    });
    row1.appendChild(makeEl("div", { style: "display:flex;flex-direction:column;gap:3px;flex:1;min-width:190px;" }, [
      makeEl("label", { text: "Workpool / Profile", style: "font-size:0.69rem;color:var(--muted);font-weight:700;" }),
      targetSelEl
    ]));

    if (isAdminClient(client)) {
      callerSelEl = makeEl("select", { style: `${inputCss}min-width:180px;flex:1;` });
      callerSelEl.addEventListener("change", () => { state.asPrincipalId = callerSelEl.value; });
      row1.appendChild(makeEl("div", { style: "display:flex;flex-direction:column;gap:3px;flex:1;min-width:180px;" }, [
        makeEl("label", { text: "Caller Principal (Admin Impersonate)", style: "font-size:0.69rem;color:var(--status-warn);font-weight:700;" }),
        callerSelEl
      ]));
    } else {
      callerSelEl = null;
    }

    simBtnEl = makeEl("button", {
      type: "button",
      className: "btn btn-sm",
      style: "white-space:nowrap;padding:6px 14px;"
    }, [createSvgIcon("terminal", { size: 13 }), " Simulate Prompt"]);
    simBtnEl.addEventListener("click", runSimulation);
    row1.appendChild(simBtnEl);
    controlsCard.appendChild(row1);

    msgTextareaEl = makeEl("textarea", {
      rows: 2,
      placeholder: "Hypothetical user message for active_turn simulation (optional)...",
      value: state.sampleMessage,
      style: `${inputCss}width:100%;resize:vertical;font-family:inherit;`
    });
    msgTextareaEl.addEventListener("input", () => { state.sampleMessage = msgTextareaEl.value; });
    controlsCard.appendChild(msgTextareaEl);
    bodyWrap.appendChild(controlsCard);

    errorBannerEl = makeEl("div", {
      style: "display:none;padding:7px 10px;border-radius:6px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);font-size:0.75rem;"
    });
    bodyWrap.appendChild(errorBannerEl);

    outputAreaEl = makeEl("div", { style: "flex:1;min-height:0;overflow-y:auto;padding-right:2px;" });
    bodyWrap.appendChild(outputAreaEl);
    wrap.appendChild(bodyWrap);

    container.appendChild(wrap);
  }

  return {
    mount(container) {
      unmounted = false;
      rootEl = container;
      buildLayout(container);
      renderSelectors();
      renderOutputArea();
      if (bus && typeof bus.on === "function") {
        unsubs = [
          bus.on("cognition:workpools:updated", () => loadInferenceMeta()),
          bus.on("cognition:profiles:updated", () => loadInferenceMeta())
        ];
      }
      loadMetadata();
    },
    unmount() {
      unmounted = true;
      for (const off of unsubs) {
        if (typeof off === "function") off();
      }
      unsubs = [];
      if (rootEl) clearNode(rootEl);
      rootEl = null;
    }
  };
}
