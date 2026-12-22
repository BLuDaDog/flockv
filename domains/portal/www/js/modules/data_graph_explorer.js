// SPDX-License-Identifier: Apache-2.0
// Data Graph Explorer (ui.data.explorer)
// Inspects visible entity schemas, queries public.data_records, runs semantic search,
// traverses public.data_edges relationships, and allows admin-gated record deletion.

import {
  formatDateTime,
  hasCapability,
  unwrapClientOrThrow,
  showPortalToast
} from "../crypto_edge.js?v=1796500058";
import { createSvgIcon } from "../svg_icons.js?v=1796500058";

function makeEl(tag, opts = {}, children = []) {
  const el = document.createElement(tag);
  if (opts.className) el.className = opts.className;
  if (opts.text !== undefined && opts.text !== null) el.textContent = String(opts.text);
  if (opts.title) el.title = String(opts.title);
  if (opts.type && tag === "button") el.type = opts.type;
  if (opts.type && tag === "input") el.type = opts.type;
  if (opts.placeholder && ("placeholder" in el)) el.placeholder = String(opts.placeholder);
  if (opts.value !== undefined) el.value = String(opts.value);
  if (opts.checked !== undefined) el.checked = Boolean(opts.checked);
  if (opts.style) el.style.cssText = opts.style;
  if (opts.attrs) {
    for (const [k, v] of Object.entries(opts.attrs)) {
      el.setAttribute(k, String(v));
    }
  }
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

function parseTagsCsv(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  const arr = text.split(",").map(s => s.trim()).filter(Boolean);
  return arr.length > 0 ? arr : null;
}

function parseWhereJson(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  let parsed;
  try {
    parsed = JSON.parse(text);
  } catch (err) {
    throw new Error(`Invalid Where JSON: ${err.message}`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("Where JSON must be a JSON object (e.g. {\"chamber\": \"House\"}).");
  }
  return parsed;
}

function isAdminClient(client) {
  if (!client) return false;
  if (String(client.role || "").toLowerCase() === "admin") return true;
  if (typeof hasCapability === "function" && hasCapability(client, "*")) return true;
  return false;
}

/** Groups entity contracts from system/data/stats by domain alphabetically. */
export function groupContractsByDomain(contracts) {
  const list = Array.isArray(contracts) ? contracts : [];
  const byDomain = new Map();
  for (const item of list) {
    if (!item || typeof item !== "object") continue;
    const dom = String(item.domain || "other").trim() || "other";
    if (!byDomain.has(dom)) {
      byDomain.set(dom, { domain: dom, contracts: [], totalRecords: 0, totalEdges: 0 });
    }
    const bucket = byDomain.get(dom);
    bucket.contracts.push(item);
    bucket.totalRecords += Number(item.record_count || 0);
    bucket.totalEdges += Number(item.outgoing_edge_count || 0) + Number(item.incoming_edge_count || 0);
  }
  const groups = Array.from(byDomain.values());
  groups.sort((a, b) => a.domain.localeCompare(b.domain));
  for (const g of groups) {
    g.contracts.sort((a, b) => String(a.class_path || "").localeCompare(String(b.class_path || "")));
  }
  return groups;
}

/** Validates UI filter state and builds the payload for system/data/query. */
export function buildDataQueryPayload(state = {}) {
  const classPath = String(state.class_path || "").trim();
  const domain = String(state.domain || "").trim();
  if (!classPath && !domain) {
    throw new Error("Select an entity contract or enter a domain filter before running a structured query.");
  }

  const allowedSortBy = new Set(["observed_at", "created_at", "updated_at", "external_key", "record_id"]);
  const sortBy = String(state.sort_by || "observed_at").trim();
  if (!allowedSortBy.has(sortBy)) {
    throw new Error(`Invalid sort_by '${sortBy}'.`);
  }
  const sortDir = String(state.sort_dir || "desc").trim().toLowerCase();
  if (sortDir !== "asc" && sortDir !== "desc") {
    throw new Error(`Invalid sort_dir '${sortDir}'.`);
  }

  const limitRaw = state.limit === undefined || state.limit === "" ? 25 : Number(state.limit);
  if (!Number.isInteger(limitRaw) || limitRaw < 1 || limitRaw > 500) {
    throw new Error("Limit must be an integer between 1 and 500.");
  }
  const offsetRaw = state.offset === undefined || state.offset === "" ? 0 : Number(state.offset);
  if (!Number.isInteger(offsetRaw) || offsetRaw < 0) {
    throw new Error("Offset must be a non-negative integer.");
  }

  const payload = {
    sort_by: sortBy,
    sort_dir: sortDir,
    limit: limitRaw,
    offset: offsetRaw
  };
  if (classPath) payload.class_path = classPath;
  if (domain) payload.domain = domain;

  const tagsAll = Array.isArray(state.tags) ? state.tags : parseTagsCsv(state.tagsText);
  if (tagsAll && tagsAll.length > 0) payload.tags = tagsAll;

  const tagsAny = Array.isArray(state.tags_any) ? state.tags_any : parseTagsCsv(state.tagsAnyText);
  if (tagsAny && tagsAny.length > 0) payload.tags_any = tagsAny;

  const obsFrom = String(state.observed_at_from || "").trim();
  if (obsFrom) payload.observed_at_from = obsFrom;
  const obsTo = String(state.observed_at_to || "").trim();
  if (obsTo) payload.observed_at_to = obsTo;

  const whereObj = (state.where_json && typeof state.where_json === "object" && !Array.isArray(state.where_json))
    ? state.where_json
    : parseWhereJson(state.whereJsonText);
  if (whereObj) payload.where_json = whereObj;

  return payload;
}

/** Validates UI search state and builds the payload for system/data/search. */
export function buildDataSearchPayload(state = {}) {
  const queryText = String(state.query_text || "").trim();
  if (!queryText) {
    throw new Error("Enter search query text for semantic search.");
  }

  const limitRaw = state.limit === undefined || state.limit === "" ? 25 : Number(state.limit);
  if (!Number.isInteger(limitRaw) || limitRaw < 1 || limitRaw > 100) {
    throw new Error("Search limit must be an integer between 1 and 100.");
  }

  const payload = {
    query_text: queryText,
    limit: limitRaw
  };

  if (state.min_similarity !== undefined && state.min_similarity !== null && String(state.min_similarity).trim() !== "") {
    const sim = Number(state.min_similarity);
    if (!Number.isFinite(sim) || sim < 0 || sim > 1) {
      throw new Error("Min similarity must be a number between 0.0 and 1.0.");
    }
    payload.min_similarity = sim;
  }

  const classPath = String(state.class_path || "").trim();
  if (classPath) payload.class_path = classPath;
  const domain = String(state.domain || "").trim();
  if (domain) payload.domain = domain;

  const tagsAll = Array.isArray(state.tags) ? state.tags : parseTagsCsv(state.tagsText);
  if (tagsAll && tagsAll.length > 0) payload.tags = tagsAll;
  const tagsAny = Array.isArray(state.tags_any) ? state.tags_any : parseTagsCsv(state.tagsAnyText);
  if (tagsAny && tagsAny.length > 0) payload.tags_any = tagsAny;

  const obsFrom = String(state.observed_at_from || "").trim();
  if (obsFrom) payload.observed_at_from = obsFrom;
  const obsTo = String(state.observed_at_to || "").trim();
  if (obsTo) payload.observed_at_to = obsTo;

  const whereObj = (state.where_json && typeof state.where_json === "object" && !Array.isArray(state.where_json))
    ? state.where_json
    : parseWhereJson(state.whereJsonText);
  if (whereObj) payload.where_json = whereObj;

  return payload;
}

export function summarizeRecordData(data) {
  if (!data || typeof data !== "object") return "";
  const nonEmptyStr = (v) => (typeof v === "string" && v.trim() ? v.trim() : "");
  const clip = (s, max = 140) => (s.length > max ? `${s.slice(0, max)}...` : s);

  // 1. Primary title / bill_title fields
  const title = nonEmptyStr(data.title);
  if (title) return clip(title);
  const billTitle = nonEmptyStr(data.bill_title);
  if (billTitle) return clip(billTitle);

  // 2. Card / holder style records (e.g. household.credits.card -> "⭐ Member 1 · balance: 6")
  const holderName = nonEmptyStr(data.holder_name);
  if (holderName) {
    const emoji = nonEmptyStr(data.avatar_emoji);
    const base = emoji ? `${emoji} ${holderName}` : holderName;
    if (typeof data.balance === "number" && Number.isFinite(data.balance)) {
      return `${base} · balance: ${data.balance}`;
    }
    return base;
  }

  // 3. Remaining primary descriptive fields in priority order
  for (const k of ["display_name", "name", "executive_summary"]) {
    const val = nonEmptyStr(data[k]);
    if (val) return clip(val);
  }

  // 4. Secondary fallback fields before compact JSON
  const secondary = [];
  for (const k of ["short_title", "summary", "bill_id", "stance", "status", "subject"]) {
    const val = nonEmptyStr(data[k]);
    if (val) {
      secondary.push(`${k}: ${val.slice(0, 90)}`);
      if (secondary.length >= 2) break;
    }
  }
  if (secondary.length > 0) return secondary.join(" · ");

  const raw = JSON.stringify(data);
  return clip(raw);
}

export function createDataGraphExplorerModule({ client }) {
  let rootEl = null;
  let unmounted = false;

  const state = {
    mode: "query", // "query" | "search"
    includeEmptyLegacy: false,
    stats: null,
    selectedClassPath: "",
    domainFilter: "",
    tagsText: "",
    tagsAnyText: "",
    observedAtFrom: "",
    observedAtTo: "",
    whereJsonText: "",
    sortBy: "observed_at",
    sortDir: "desc",
    limit: 25,
    offset: 0,
    queryText: "",
    minSimilarity: "",
    results: [],
    totalCount: 0,
    selectedRecordId: "",
    inspectedRecord: null,
    linksDirection: "both",
    linksRelationType: "",
    links: [],
    breadcrumbs: [], // [{ record_id, class_path, external_key }]
    loadingStats: false,
    loadingList: false,
    loadingDetail: false,
    listError: "",
    detailError: ""
  };

  let statsBarEl = null;
  let sidebarListEl = null;
  let resultsBodyEl = null;
  let resultsMetaEl = null;
  let listErrorEl = null;
  let paginationEl = null;
  let inspectorEl = null;
  let classPathInputEl = null;
  let domainInputEl = null;
  let queryFilterBoxEl = null;
  let searchFilterBoxEl = null;
  let deleteModalEl = null;

  function setErrorBox(el, msg) {
    if (!el) return;
    if (!msg) {
      el.style.display = "none";
      el.textContent = "";
    } else {
      el.style.display = "block";
      el.textContent = msg;
    }
  }

  function renderStatsBar() {
    if (!statsBarEl) return;
    clearNode(statsBarEl);
    const totals = state.stats?.totals || {};
    const scope = state.stats?.scope || "—";
    const pills = [
      { label: "Scope", val: scope, color: "var(--accent-text)" },
      { label: "Contracts", val: Number(totals.contract_count || 0), color: "var(--status-info)" },
      { label: "Domains", val: Number(totals.domain_count || 0), color: "var(--status-purple)" },
      { label: "Records", val: Number(totals.record_count || 0), color: "var(--status-success)" },
      { label: "Embedded", val: Number(totals.embedded_count || 0), color: "var(--accent)" },
      { label: "Edges", val: Number(totals.edge_count || 0), color: "var(--status-warn)" }
    ];
    for (const p of pills) {
      statsBarEl.appendChild(
        makeEl("span", {
          style: `display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:999px;background:var(--bg-subtle);border:1px solid var(--border);font-size:0.71rem;color:${p.color};font-weight:600;`
        }, [
          makeEl("span", { text: `${p.label}:`, style: "color:var(--muted);font-weight:500;" }),
          makeEl("span", { text: String(p.val) })
        ])
      );
    }
    const hiddenLegacy = Number(totals.hidden_legacy_count || 0);
    if (hiddenLegacy > 0 && !state.includeEmptyLegacy) {
      statsBarEl.appendChild(
        makeEl("span", {
          text: `${hiddenLegacy} empty legacy hidden`,
          style: "font-size:0.71rem;color:var(--muted);margin-left:auto;"
        })
      );
    }
  }

  function renderSidebar() {
    if (!sidebarListEl) return;
    clearNode(sidebarListEl);

    const allBtn = makeEl("button", {
      type: "button",
      className: `room-btn${!state.selectedClassPath ? " active" : ""}`,
      style: "display:flex;justify-content:space-between;align-items:center;width:100%;padding:7px 9px;font-size:0.76rem;font-weight:600;margin-bottom:8px;"
    }, [
      makeEl("span", { text: "All Visible Contracts" }),
      makeEl("span", {
        text: String(state.stats?.totals?.record_count ?? 0),
        style: "font-size:0.7rem;color:var(--accent-text);font-family:monospace;"
      })
    ]);
    allBtn.addEventListener("click", () => {
      state.selectedClassPath = "";
      state.offset = 0;
      if (classPathInputEl) classPathInputEl.value = "";
      if (state.mode === "query" && state.stats?.domains?.length > 0 && !state.domainFilter) {
        state.domainFilter = state.stats.domains[0].domain;
        if (domainInputEl) domainInputEl.value = state.domainFilter;
      }
      renderSidebar();
      runQueryOrSearch();
    });
    sidebarListEl.appendChild(allBtn);

    if (state.loadingStats) {
      sidebarListEl.appendChild(makeEl("div", {
        text: "Loading contracts...",
        style: "padding:10px;font-size:0.75rem;color:var(--muted);"
      }));
      return;
    }

    const groups = groupContractsByDomain(state.stats?.contracts || []);
    if (groups.length === 0) {
      sidebarListEl.appendChild(makeEl("div", {
        text: "No visible entity contracts in your scope.",
        style: "padding:10px;font-size:0.75rem;color:var(--muted);"
      }));
      return;
    }

    for (const grp of groups) {
      const grpWrap = makeEl("div", { style: "margin-bottom:10px;" });
      grpWrap.appendChild(
        makeEl("div", {
          style: "display:flex;justify-content:space-between;align-items:center;padding:3px 4px;font-size:0.69rem;font-weight:800;text-transform:uppercase;letter-spacing:0.05em;color:var(--accent-text);"
        }, [
          makeEl("span", { text: grp.domain }),
          makeEl("span", { text: `${grp.contracts.length} • ${grp.totalRecords}`, style: "color:var(--muted);font-weight:600;" })
        ])
      );
      for (const c of grp.contracts) {
        const active = state.selectedClassPath === c.class_path;
        const fields = Array.isArray(c.schema_fields) ? c.schema_fields : [];
        const itemBtn = makeEl("button", {
          type: "button",
          title: c.description || c.class_path,
          className: `room-btn${active ? " active" : ""}`,
          style: "display:flex;flex-direction:column;align-items:stretch;gap:3px;width:100%;padding:6px 8px;margin-top:4px;text-align:left;box-sizing:border-box;"
        }, [
          makeEl("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:6px;width:100%;" }, [
            makeEl("span", {
              text: c.class_path,
              style: "font-size:0.73rem;font-family:monospace;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
            }),
            makeEl("span", {
              text: String(c.record_count || 0),
              style: "font-size:0.69rem;padding:1px 6px;border-radius:999px;background:var(--status-info-bg);border:1px solid var(--status-info-border);color:var(--status-info);font-family:monospace;flex-shrink:0;"
            })
          ]),
          makeEl("div", {
            text: c.is_legacy_empty
              ? "legacy empty"
              : `${fields.length} schema fields • ↑${c.outgoing_edge_count || 0} ↓${c.incoming_edge_count || 0}`,
            style: "font-size:0.66rem;color:var(--muted);"
          })
        ]);
        itemBtn.addEventListener("click", () => {
          state.selectedClassPath = c.class_path;
          state.domainFilter = "";
          state.offset = 0;
          if (classPathInputEl) classPathInputEl.value = c.class_path;
          if (domainInputEl) domainInputEl.value = "";
          renderSidebar();
          runQueryOrSearch();
        });
        grpWrap.appendChild(itemBtn);
      }
      sidebarListEl.appendChild(grpWrap);
    }
  }

  function renderResults() {
    if (!resultsBodyEl || !resultsMetaEl || !paginationEl) return;
    clearNode(resultsBodyEl);
    clearNode(paginationEl);
    setErrorBox(listErrorEl, state.listError);

    const showing = state.results.length;
    resultsMetaEl.textContent = state.loadingList
      ? "Running query..."
      : (state.mode === "search"
          ? `${showing} semantic matches`
          : `Showing ${showing} of ${state.totalCount} records (offset ${state.offset})`);

    if (state.loadingList) {
      resultsBodyEl.appendChild(makeEl("div", {
        text: "Loading records...",
        style: "padding:18px;font-size:0.78rem;color:var(--muted);"
      }));
      return;
    }

    if (state.results.length === 0) {
      resultsBodyEl.appendChild(makeEl("div", {
        text: state.listError ? "Fix filter parameters above and try again." : "No matching records found.",
        style: "padding:18px;font-size:0.78rem;color:var(--muted);"
      }));
      return;
    }

    for (const rec of state.results) {
      const selected = state.selectedRecordId === rec.record_id;
      const card = makeEl("div", {
        style: `padding:9px 11px;border-radius:7px;border:1px solid ${selected ? "var(--accent-border)" : "var(--border)"};background:${selected ? "var(--accent-soft)" : "var(--bg-panel)"};cursor:pointer;margin-bottom:7px;`
      });

      const hdr = makeEl("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;" }, [
        makeEl("div", { style: "display:flex;align-items:center;gap:6px;min-width:0;" }, [
          makeEl("span", {
            text: rec.external_key || rec.record_id,
            style: "font-size:0.78rem;font-weight:700;color:var(--text);font-family:monospace;"
          }),
          makeEl("span", {
            text: rec.class_path || "",
            style: "font-size:0.68rem;padding:1px 6px;border-radius:4px;background:var(--bg-subtle);border:1px solid var(--border);color:var(--text-secondary);font-family:monospace;"
          }),
          rec.has_embedding ? makeEl("span", { title: "Vector embedded", style: "display:inline-flex;align-items:center;color:var(--accent-text);" }, [createSvgIcon("database", { size: 12 })]) : null
        ]),
        makeEl("div", { style: "display:flex;align-items:center;gap:8px;" }, [
          rec.similarity !== undefined && rec.similarity !== null
            ? makeEl("span", {
                text: `sim ${Number(rec.similarity).toFixed(3)}`,
                style: "font-size:0.69rem;padding:1px 6px;border-radius:999px;background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);font-family:monospace;font-weight:600;"
              })
            : null,
          makeEl("span", {
            text: rec.observed_at ? formatDateTime(rec.observed_at) : formatDateTime(rec.created_at),
            style: "font-size:0.68rem;color:var(--muted);"
          })
        ])
      ]);
      card.appendChild(hdr);

      const preview = summarizeRecordData(rec.data);
      if (preview) {
        card.appendChild(makeEl("div", {
          text: preview,
          style: "margin-top:4px;font-size:0.74rem;color:var(--text-secondary);line-height:1.35;"
        }));
      }

      const tags = Array.isArray(rec.tags) ? rec.tags : [];
      if (tags.length > 0) {
        const tagRow = makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;" });
        for (const t of tags.slice(0, 8)) {
          tagRow.appendChild(makeEl("span", {
            text: `#${t}`,
            style: "font-size:0.66rem;padding:1px 6px;border-radius:4px;background:var(--accent-soft);border:1px solid var(--accent-border);color:var(--accent-text);font-family:monospace;"
          }));
        }
        if (tags.length > 8) {
          tagRow.appendChild(makeEl("span", { text: `+${tags.length - 8}`, style: "font-size:0.66rem;color:var(--muted);" }));
        }
        card.appendChild(tagRow);
      }

      card.addEventListener("click", () => {
        inspectRecord(rec.record_id, false);
      });
      resultsBodyEl.appendChild(card);
    }

    if (state.mode === "query") {
      const hasPrev = state.offset > 0;
      const hasNext = state.offset + state.results.length < state.totalCount;
      const prevBtn = makeEl("button", {
        type: "button",
        text: "← Prev",
        style: `padding:4px 10px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.73rem;cursor:${hasPrev ? "pointer" : "not-allowed"};opacity:${hasPrev ? "1" : "0.45"};`
      });
      prevBtn.disabled = !hasPrev;
      prevBtn.addEventListener("click", () => {
        state.offset = Math.max(0, state.offset - state.limit);
        runQueryOrSearch();
      });
      const nextBtn = makeEl("button", {
        type: "button",
        text: "Next →",
        style: `padding:4px 10px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.73rem;cursor:${hasNext ? "pointer" : "not-allowed"};opacity:${hasNext ? "1" : "0.45"};`
      });
      nextBtn.disabled = !hasNext;
      nextBtn.addEventListener("click", () => {
        state.offset += state.limit;
        runQueryOrSearch();
      });
      paginationEl.appendChild(prevBtn);
      paginationEl.appendChild(makeEl("span", {
        text: `${state.offset + 1}–${state.offset + state.results.length} / ${state.totalCount}`,
        style: "font-size:0.72rem;color:var(--muted);font-family:monospace;"
      }));
      paginationEl.appendChild(nextBtn);
    }
  }

  function renderInspector() {
    if (!inspectorEl) return;
    clearNode(inspectorEl);

    if (state.breadcrumbs.length > 0) {
      const crumbRow = makeEl("div", {
        style: "display:flex;flex-wrap:wrap;align-items:center;gap:4px;margin-bottom:8px;padding-bottom:6px;border-bottom:1px solid var(--border);flex-shrink:0;"
      });
      state.breadcrumbs.forEach((b, idx) => {
        if (idx > 0) crumbRow.appendChild(makeEl("span", { text: "›", style: "color:var(--muted);font-size:0.75rem;" }));
        const isCurrent = idx === state.breadcrumbs.length - 1;
        const btn = makeEl("button", {
          type: "button",
          text: b.external_key || b.record_id,
          className: `pnl-btn${isCurrent ? " active" : ""}`,
          style: "padding:2px 6px;font-size:0.68rem;font-family:monospace;"
        });
        btn.addEventListener("click", () => {
          state.breadcrumbs = state.breadcrumbs.slice(0, idx + 1);
          inspectRecord(b.record_id, false);
        });
        crumbRow.appendChild(btn);
      });
      inspectorEl.appendChild(crumbRow);
    }

    if (state.detailError) {
      inspectorEl.appendChild(makeEl("div", {
        text: state.detailError,
        style: "padding:8px 10px;border-radius:6px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);font-size:0.74rem;margin-bottom:8px;flex-shrink:0;"
      }));
    }

    if (state.loadingDetail) {
      inspectorEl.appendChild(makeEl("div", {
        text: "Loading record & graph links...",
        style: "padding:14px;font-size:0.76rem;color:var(--muted);"
      }));
      return;
    }

    const rec = state.inspectedRecord;
    if (!rec) {
      inspectorEl.appendChild(makeEl("div", {
        text: "Select a record from results to inspect its JSON payload and graph edges.",
        style: "padding:16px;font-size:0.76rem;color:var(--muted);"
      }));
      return;
    }

    const hdrRow = makeEl("div", { style: "display:flex;justify-content:space-between;align-items:flex-start;gap:8px;margin-bottom:8px;flex-shrink:0;" }, [
      makeEl("div", { style: "min-width:0;" }, [
        makeEl("div", {
          text: rec.external_key || rec.record_id,
          style: "font-size:0.86rem;font-weight:700;color:var(--text);font-family:monospace;word-break:break-all;"
        }),
        makeEl("div", {
          text: `${rec.record_id} • ${rec.class_path}`,
          style: "font-size:0.69rem;color:var(--accent-text);font-family:monospace;word-break:break-all;"
        })
      ]),
      makeEl("div", { style: "display:flex;gap:5px;flex-shrink:0;" })
    ]);

    const actionsWrap = hdrRow.lastChild;
    const copyBtn = makeEl("button", {
      type: "button",
      className: "pnl-btn"
    }, [createSvgIcon("copy", { size: 11 }), " Copy JSON"]);
    copyBtn.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(JSON.stringify(rec, null, 2));
        showPortalToast("Record JSON copied to clipboard.");
      } catch (err) {
        showPortalToast(`Copy failed: ${err.message}`, true);
      }
    });
    actionsWrap.appendChild(copyBtn);

    if (isAdminClient(client)) {
      const delBtn = makeEl("button", {
        type: "button",
        className: "pnl-btn",
        style: "border-color:var(--status-danger-border);background:var(--status-danger-bg);color:var(--status-danger);font-weight:600;"
      }, [createSvgIcon("trash", { size: 11 }), " Delete"]);
      delBtn.addEventListener("click", () => openDeleteModal(rec));
      actionsWrap.appendChild(delBtn);
    }
    inspectorEl.appendChild(hdrRow);

    const metaGrid = makeEl("div", {
      style: "display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 10px;padding:8px;border-radius:6px;background:var(--bg-subtle);border:1px solid var(--border);font-size:0.7rem;margin-bottom:8px;flex-shrink:0;"
    });
    const metaRows = [
      ["Domain", rec.domain || "—"],
      ["Owner", rec.owner_principal_id || "—"],
      ["Observed", rec.observed_at ? formatDateTime(rec.observed_at) : "—"],
      ["Embedding", rec.has_embedding ? "Present (384d)" : "None"],
      ["Created", formatDateTime(rec.created_at)],
      ["Updated", formatDateTime(rec.updated_at)]
    ];
    for (const [k, v] of metaRows) {
      metaGrid.appendChild(makeEl("div", { style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" }, [
        makeEl("span", { text: `${k}: `, style: "color:var(--muted);" }),
        makeEl("span", { text: String(v), style: "color:var(--text);font-family:monospace;" })
      ]));
    }
    inspectorEl.appendChild(metaGrid);

    inspectorEl.appendChild(makeEl("div", {
      text: "Data Payload",
      style: "font-size:0.72rem;font-weight:700;color:var(--accent-text);margin-bottom:4px;flex-shrink:0;"
    }));
    inspectorEl.appendChild(makeEl("pre", {
      text: JSON.stringify(rec.data || {}, null, 2),
      style: "margin:0 0 10px 0;padding:8px;border-radius:6px;background:var(--bg-code);border:1px solid var(--border);color:var(--code-text);font-size:0.71rem;font-family:monospace;min-height:200px;max-height:45vh;flex-shrink:0;overflow-y:auto;overflow-x:auto;white-space:pre-wrap;word-break:break-word;"
    }));

    const linkHdr = makeEl("div", {
      style: "display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;flex-shrink:0;"
    }, [
      makeEl("span", {
        text: `Graph Links (${state.links.length})`,
        style: "font-size:0.72rem;font-weight:700;color:var(--accent-text);"
      })
    ]);

    const linkCtrl = makeEl("div", { style: "display:flex;gap:5px;align-items:center;" });
    const dirSel = makeEl("select", {
      style: "background:var(--bg-input);border:1px solid var(--border-strong);border-radius:5px;color:var(--text);font-size:0.7rem;padding:3px 5px;"
    });
    for (const opt of ["both", "outgoing", "incoming"]) {
      const o = makeEl("option", { value: opt, text: opt });
      if (state.linksDirection === opt) o.selected = true;
      dirSel.appendChild(o);
    }
    dirSel.addEventListener("change", () => {
      state.linksDirection = dirSel.value;
      refreshLinks(rec.record_id);
    });

    const relInp = makeEl("input", {
      type: "text",
      placeholder: "relation_type",
      value: state.linksRelationType,
      style: "width:105px;background:var(--bg-input);border:1px solid var(--border-strong);border-radius:5px;color:var(--text);font-size:0.7rem;padding:3px 6px;"
    });
    relInp.addEventListener("change", () => {
      state.linksRelationType = relInp.value.trim();
      refreshLinks(rec.record_id);
    });
    linkCtrl.appendChild(dirSel);
    linkCtrl.appendChild(relInp);
    linkHdr.appendChild(linkCtrl);
    inspectorEl.appendChild(linkHdr);

    const linksListEl = makeEl("div", {
      style: "display:flex;flex-direction:column;gap:6px;min-height:140px;flex:1 1 auto;overflow-y:auto;padding-right:2px;"
    });

    if (state.links.length === 0) {
      linksListEl.appendChild(makeEl("div", {
        text: "No visible graph edges for this filter.",
        style: "padding:8px;font-size:0.73rem;color:var(--muted);"
      }));
    } else {
      for (const edge of state.links) {
        const peer = edge.peer_record || {};
        const peerId = peer.record_id || (edge.source_record_id === rec.record_id ? edge.target_record_id : edge.source_record_id);
        const dir = edge.direction || (edge.source_record_id === rec.record_id ? "outgoing" : "incoming");
        const arrow = dir === "outgoing" ? "→" : "←";
        const edgeCard = makeEl("button", {
          type: "button",
          className: "room-btn",
          style: "display:flex;flex-direction:column;align-items:stretch;gap:3px;width:100%;flex-shrink:0;padding:7px 9px;border:1px solid var(--border);background:var(--bg-panel);text-align:left;box-sizing:border-box;"
        }, [
          makeEl("div", { style: "display:flex;justify-content:space-between;align-items:center;width:100%;gap:6px;" }, [
            makeEl("span", {
              text: `${arrow} ${edge.relation_type || "related_to"}`,
              style: "font-size:0.71rem;font-weight:700;color:var(--status-warn);font-family:monospace;"
            }),
            makeEl("span", {
              text: peer.class_path || "",
              style: "font-size:0.67rem;color:var(--accent-text);font-family:monospace;"
            })
          ]),
          makeEl("div", {
            text: `${peer.external_key || peerId}${peer.data ? ` — ${summarizeRecordData(peer.data)}` : ""}`,
            style: "font-size:0.72rem;color:var(--text-secondary);"
          })
        ]);
        edgeCard.addEventListener("click", () => {
          if (peerId) inspectRecord(peerId, true);
        });
        linksListEl.appendChild(edgeCard);
      }
    }
    inspectorEl.appendChild(linksListEl);
  }

  function closeDeleteModal() {
    if (deleteModalEl && deleteModalEl.parentElement) {
      deleteModalEl.parentElement.removeChild(deleteModalEl);
    }
    deleteModalEl = null;
  }

  function openDeleteModal(rec) {
    closeDeleteModal();
    const errBox = makeEl("div", {
      style: "display:none;padding:7px 9px;border-radius:6px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);font-size:0.74rem;margin-top:8px;"
    });
    const cancelBtn = makeEl("button", {
      type: "button",
      text: "Cancel",
      className: "btn btn-sm btn-ghost"
    });
    const confirmBtn = makeEl("button", {
      type: "button",
      text: "Delete Record",
      className: "btn btn-sm btn-danger"
    });

    cancelBtn.addEventListener("click", closeDeleteModal);
    confirmBtn.addEventListener("click", async () => {
      confirmBtn.disabled = true;
      errBox.style.display = "none";
      try {
        const resp = await client.call("system/data/delete", { record_id: rec.record_id });
        unwrapClientOrThrow(client, resp);
        closeDeleteModal();
        showPortalToast(`Deleted record '${rec.record_id}'.`);
        if (state.inspectedRecord?.record_id === rec.record_id) {
          state.selectedRecordId = "";
          state.inspectedRecord = null;
          state.links = [];
          state.breadcrumbs = [];
        }
        renderInspector();
        await loadStats(false);
        await runQueryOrSearch();
      } catch (err) {
        const msg = err?.message || "Failed deleting record.";
        errBox.textContent = msg;
        errBox.style.display = "block";
        showPortalToast(msg, true);
      } finally {
        confirmBtn.disabled = false;
      }
    });

    const dialog = makeEl("div", {
      style: "width:min(420px,92vw);padding:16px;border-radius:10px;background:var(--bg-panel);border:1px solid var(--border-strong);box-shadow:var(--shadow-lg);color:var(--text);"
    }, [
      makeEl("div", { text: "Confirm Record Deletion", style: "font-size:0.9rem;font-weight:700;color:var(--status-danger);margin-bottom:6px;" }),
      makeEl("div", {
        text: `Permanently delete data record '${rec.external_key || rec.record_id}' (${rec.record_id}) and its cascading graph edges?`,
        style: "font-size:0.77rem;color:var(--text-secondary);line-height:1.4;"
      }),
      errBox,
      makeEl("div", { style: "display:flex;justify-content:flex-end;gap:8px;margin-top:12px;" }, [cancelBtn, confirmBtn])
    ]);

    deleteModalEl = makeEl("div", {
      style: "position:fixed;inset:0;z-index:10050;background:var(--bg-backdrop);display:flex;align-items:center;justify-content:center;"
    }, [dialog]);
    document.body.appendChild(deleteModalEl);
  }

  async function refreshLinks(recordId) {
    try {
      const linkParams = { record_id: recordId, direction: state.linksDirection, limit: 50 };
      if (state.linksRelationType) linkParams.relation_type = state.linksRelationType;
      const resp = await client.call("system/data/links", linkParams);
      const data = unwrapClientOrThrow(client, resp) || {};
      if (!unmounted && state.selectedRecordId === recordId) {
        state.links = Array.isArray(data.edges) ? data.edges : [];
        renderInspector();
      }
    } catch (err) {
      if (!unmounted) {
        state.detailError = err?.message || "Failed loading graph links.";
        showPortalToast(state.detailError, true);
        renderInspector();
      }
    }
  }

  async function inspectRecord(recordId, pushCrumb) {
    state.selectedRecordId = recordId;
    state.loadingDetail = true;
    state.detailError = "";
    renderResults();
    renderInspector();
    try {
      const [getResp, linkResp] = await Promise.all([
        client.call("system/data/get", { record_id: recordId, include_embedding: false }),
        client.call("system/data/links", {
          record_id: recordId,
          direction: state.linksDirection,
          limit: 50,
          ...(state.linksRelationType ? { relation_type: state.linksRelationType } : {})
        })
      ]);
      const getData = unwrapClientOrThrow(client, getResp) || {};
      const linkData = unwrapClientOrThrow(client, linkResp) || {};
      if (unmounted) return;
      if (!getData.found || !getData.record) {
        state.inspectedRecord = null;
        state.links = [];
        state.detailError = `Record '${recordId}' was not found or is outside your scope.`;
      } else {
        state.inspectedRecord = getData.record;
        state.links = Array.isArray(linkData.edges) ? linkData.edges : [];
        const crumb = {
          record_id: getData.record.record_id,
          class_path: getData.record.class_path,
          external_key: getData.record.external_key
        };
        if (pushCrumb && state.breadcrumbs.length > 0) {
          if (state.breadcrumbs[state.breadcrumbs.length - 1].record_id !== crumb.record_id) {
            state.breadcrumbs = [...state.breadcrumbs, crumb];
          }
        } else if (!pushCrumb && !state.breadcrumbs.some(b => b.record_id === crumb.record_id)) {
          state.breadcrumbs = [crumb];
        }
      }
    } catch (err) {
      if (!unmounted) {
        state.detailError = err?.message || "Failed inspecting record.";
        showPortalToast(state.detailError, true);
      }
    } finally {
      if (!unmounted) {
        state.loadingDetail = false;
        renderInspector();
      }
    }
  }

  async function runQueryOrSearch() {
    state.loadingList = true;
    state.listError = "";
    renderResults();
    try {
      let payload;
      let path;
      if (state.mode === "search") {
        path = "system/data/search";
        payload = buildDataSearchPayload({
          query_text: state.queryText,
          min_similarity: state.minSimilarity,
          limit: Math.min(Number(state.limit || 25), 100),
          class_path: state.selectedClassPath,
          domain: state.domainFilter,
          tagsText: state.tagsText,
          tagsAnyText: state.tagsAnyText,
          observed_at_from: state.observedAtFrom,
          observed_at_to: state.observedAtTo,
          whereJsonText: state.whereJsonText
        });
      } else {
        path = "system/data/query";
        payload = buildDataQueryPayload({
          class_path: state.selectedClassPath,
          domain: state.domainFilter,
          tagsText: state.tagsText,
          tagsAnyText: state.tagsAnyText,
          observed_at_from: state.observedAtFrom,
          observed_at_to: state.observedAtTo,
          whereJsonText: state.whereJsonText,
          sort_by: state.sortBy,
          sort_dir: state.sortDir,
          limit: state.limit,
          offset: state.offset
        });
      }
      const resp = await client.call(path, payload);
      const data = unwrapClientOrThrow(client, resp) || {};
      if (unmounted) return;
      if (state.mode === "search") {
        state.results = Array.isArray(data.results) ? data.results : [];
        state.totalCount = state.results.length;
      } else {
        state.results = Array.isArray(data.records) ? data.records : [];
        state.totalCount = Number(data.total_count ?? state.results.length);
      }
      if (state.results.length > 0 && (!state.selectedRecordId || !state.results.some(r => r.record_id === state.selectedRecordId))) {
        inspectRecord(state.results[0].record_id, false);
      }
    } catch (err) {
      if (!unmounted) {
        state.results = [];
        state.totalCount = 0;
        state.listError = err?.message || "Failed querying data records.";
        showPortalToast(state.listError, true);
      }
    } finally {
      if (!unmounted) {
        state.loadingList = false;
        renderResults();
      }
    }
  }

  async function loadStats(autoSelectFirst = false) {
    state.loadingStats = true;
    renderSidebar();
    try {
      const resp = await client.call("system/data/stats", {
        include_empty_legacy: Boolean(state.includeEmptyLegacy)
      });
      const stats = unwrapClientOrThrow(client, resp) || {};
      if (unmounted) return;
      state.stats = stats;
      renderStatsBar();
      if (autoSelectFirst && !state.selectedClassPath && !state.domainFilter) {
        const contracts = Array.isArray(stats.contracts) ? stats.contracts : [];
        const firstPopulated = contracts.find(c => Number(c.record_count || 0) > 0) || contracts[0];
        if (firstPopulated) {
          state.selectedClassPath = firstPopulated.class_path;
          if (classPathInputEl) classPathInputEl.value = firstPopulated.class_path;
        }
      }
      renderSidebar();
      if (autoSelectFirst && (state.selectedClassPath || state.domainFilter)) {
        await runQueryOrSearch();
      }
    } catch (err) {
      if (!unmounted) {
        showPortalToast(err?.message || "Failed loading data stats.", true);
      }
    } finally {
      if (!unmounted) {
        state.loadingStats = false;
        renderSidebar();
      }
    }
  }

  function buildLayout(container) {
    clearNode(container);
    const wrap = makeEl("div", {
      style: "display:flex;flex-direction:column;height:100%;min-height:0;gap:0;padding:0;box-sizing:border-box;color:var(--text);overflow:hidden;"
    });

    // Top toolbar (Pattern 1 flush 44px toolbar)
    const toolbar = makeEl("div", {
      className: "flock-page-toolbar"
    });

    const modeWrap = makeEl("div", { style: "display:flex;gap:5px;align-items:center;" });
    const btnQuery = makeEl("button", { type: "button", text: "Structured Query" });
    const btnSearch = makeEl("button", { type: "button", text: "Semantic Search" });
    const syncModeButtons = () => {
      const qAct = state.mode === "query";
      btnQuery.className = `pnl-btn${qAct ? " active" : ""}`;
      btnSearch.className = `pnl-btn${!qAct ? " active" : ""}`;
      if (queryFilterBoxEl) queryFilterBoxEl.style.display = qAct ? "flex" : "none";
      if (searchFilterBoxEl) searchFilterBoxEl.style.display = qAct ? "none" : "flex";
    };
    btnQuery.addEventListener("click", () => { state.mode = "query"; syncModeButtons(); renderResults(); });
    btnSearch.addEventListener("click", () => { state.mode = "search"; syncModeButtons(); renderResults(); });
    modeWrap.appendChild(btnQuery);
    modeWrap.appendChild(btnSearch);

    const optWrap = makeEl("div", { style: "display:flex;align-items:center;gap:10px;" });
    const legacyChk = makeEl("input", { type: "checkbox", checked: state.includeEmptyLegacy });
    legacyChk.addEventListener("change", () => {
      state.includeEmptyLegacy = legacyChk.checked;
      loadStats(false);
    });
    const legacyLbl = makeEl("label", {
      style: "display:inline-flex;align-items:center;gap:5px;font-size:0.74rem;color:var(--muted);cursor:pointer;"
    }, [legacyChk, makeEl("span", { text: "Show empty legacy entities" })]);
    const refreshBtn = makeEl("button", {
      type: "button",
      className: "pnl-btn"
    }, [createSvgIcon("refresh-cw", { size: 12 }), " Refresh"]);
    refreshBtn.addEventListener("click", () => {
      loadStats(false);
      if (state.selectedClassPath || state.domainFilter || (state.mode === "search" && state.queryText)) {
        runQueryOrSearch();
      }
    });
    optWrap.appendChild(legacyLbl);
    optWrap.appendChild(refreshBtn);

    toolbar.appendChild(modeWrap);
    toolbar.appendChild(optWrap);
    wrap.appendChild(toolbar);

    const bodyWrap = makeEl("div", {
      style: "display:flex;flex-direction:column;gap:8px;padding:10px 12px;flex:1 1 auto;min-height:0;box-sizing:border-box;overflow:hidden;"
    });
    statsBarEl = makeEl("div", { style: "display:flex;flex-wrap:wrap;align-items:center;gap:6px;" });
    bodyWrap.appendChild(statsBarEl);

    // Main 3-pane body
    const grid = makeEl("div", {
      style: "display:grid;grid-template-columns:220px minmax(260px,1.2fr) minmax(260px,1fr);gap:10px;flex:1;min-height:0;"
    });

    // Left sidebar
    const sidebarPane = makeEl("div", {
      style: "display:flex;flex-direction:column;min-height:0;padding:8px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border);"
    }, [
      makeEl("div", { text: "Entity Contracts", style: "font-size:0.74rem;font-weight:700;color:var(--accent-text);margin-bottom:6px;" })
    ]);
    sidebarListEl = makeEl("div", { style: "flex:1;overflow-y:auto;padding-right:2px;" });
    sidebarPane.appendChild(sidebarListEl);
    grid.appendChild(sidebarPane);

    // Center results pane
    const centerPane = makeEl("div", {
      style: "display:flex;flex-direction:column;min-height:0;padding:8px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border);gap:7px;"
    });

    const inputCss = "background:var(--bg-input);border:1px solid var(--border-strong);border-radius:5px;color:var(--text);font-size:0.73rem;padding:5px 7px;box-sizing:border-box;";
    classPathInputEl = makeEl("input", { type: "text", placeholder: "class_path (e.g. legislation.bill)", value: state.selectedClassPath, style: `${inputCss}flex:1;min-width:140px;font-family:monospace;` });
    classPathInputEl.addEventListener("input", () => { state.selectedClassPath = classPathInputEl.value; });
    domainInputEl = makeEl("input", { type: "text", placeholder: "domain (e.g. legislation)", value: state.domainFilter, style: `${inputCss}width:130px;font-family:monospace;` });
    domainInputEl.addEventListener("input", () => { state.domainFilter = domainInputEl.value; });

    const tagsInp = makeEl("input", { type: "text", placeholder: "tags (comma CSV)", value: state.tagsText, style: `${inputCss}flex:1;min-width:110px;` });
    tagsInp.addEventListener("input", () => { state.tagsText = tagsInp.value; });
    const tagsAnyInp = makeEl("input", { type: "text", placeholder: "tags_any (comma CSV)", value: state.tagsAnyText, style: `${inputCss}flex:1;min-width:110px;` });
    tagsAnyInp.addEventListener("input", () => { state.tagsAnyText = tagsAnyInp.value; });

    const whereInp = makeEl("input", { type: "text", placeholder: "where_json (e.g. {\"stance\":\"oppose\"})", value: state.whereJsonText, style: `${inputCss}flex:1;min-width:180px;font-family:monospace;` });
    whereInp.addEventListener("input", () => { state.whereJsonText = whereInp.value; });

    const runBtn = makeEl("button", {
      type: "button",
      text: "Run",
      className: "btn btn-sm"
    });
    runBtn.addEventListener("click", () => {
      state.offset = 0;
      renderSidebar();
      runQueryOrSearch();
    });

    centerPane.appendChild(makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:6px;" }, [classPathInputEl, domainInputEl, runBtn]));
    centerPane.appendChild(makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:6px;" }, [tagsInp, tagsAnyInp]));

    // Structured query controls
    const sortBySel = makeEl("select", { style: inputCss });
    for (const s of ["observed_at", "created_at", "updated_at", "external_key", "record_id"]) {
      const o = makeEl("option", { value: s, text: `sort: ${s}` });
      if (state.sortBy === s) o.selected = true;
      sortBySel.appendChild(o);
    }
    sortBySel.addEventListener("change", () => { state.sortBy = sortBySel.value; });
    const sortDirSel = makeEl("select", { style: inputCss });
    for (const d of ["desc", "asc"]) {
      const o = makeEl("option", { value: d, text: d });
      if (state.sortDir === d) o.selected = true;
      sortDirSel.appendChild(o);
    }
    sortDirSel.addEventListener("change", () => { state.sortDir = sortDirSel.value; });
    const limitSel = makeEl("select", { style: inputCss });
    for (const lim of [25, 50, 100, 200]) {
      const o = makeEl("option", { value: String(lim), text: `limit: ${lim}` });
      if (state.limit === lim) o.selected = true;
      limitSel.appendChild(o);
    }
    limitSel.addEventListener("change", () => { state.limit = Number(limitSel.value); state.offset = 0; });

    queryFilterBoxEl = makeEl("div", { style: "display:flex;flex-wrap:wrap;gap:6px;" }, [whereInp, sortBySel, sortDirSel, limitSel]);
    centerPane.appendChild(queryFilterBoxEl);

    // Semantic search controls
    const qTextInp = makeEl("input", { type: "text", placeholder: "Semantic search query text...", value: state.queryText, style: `${inputCss}flex:1;min-width:180px;` });
    qTextInp.addEventListener("input", () => { state.queryText = qTextInp.value; });
    qTextInp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        state.offset = 0;
        runQueryOrSearch();
      }
    });
    const minSimInp = makeEl("input", { type: "text", placeholder: "min_sim (0..1)", value: state.minSimilarity, style: `${inputCss}width:95px;font-family:monospace;` });
    minSimInp.addEventListener("input", () => { state.minSimilarity = minSimInp.value; });
    searchFilterBoxEl = makeEl("div", { style: "display:none;flex-wrap:wrap;gap:6px;" }, [qTextInp, minSimInp]);
    centerPane.appendChild(searchFilterBoxEl);

    syncModeButtons();

    listErrorEl = makeEl("div", {
      style: "display:none;padding:7px 9px;border-radius:6px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);font-size:0.74rem;"
    });
    centerPane.appendChild(listErrorEl);

    resultsMetaEl = makeEl("div", { style: "font-size:0.71rem;color:var(--muted);" });
    centerPane.appendChild(resultsMetaEl);

    resultsBodyEl = makeEl("div", { style: "flex:1;overflow-y:auto;padding-right:2px;" });
    centerPane.appendChild(resultsBodyEl);

    paginationEl = makeEl("div", { style: "display:flex;align-items:center;justify-content:space-between;padding-top:4px;border-top:1px solid var(--border);" });
    centerPane.appendChild(paginationEl);
    grid.appendChild(centerPane);

    // Right inspector pane
    const rightPane = makeEl("div", {
      style: "display:flex;flex-direction:column;min-height:0;padding:8px;border-radius:8px;background:var(--bg-elevated);border:1px solid var(--border);overflow-y:auto;"
    });
    inspectorEl = rightPane;
    grid.appendChild(rightPane);

    bodyWrap.appendChild(grid);
    wrap.appendChild(bodyWrap);
    container.appendChild(wrap);
  }

  return {
    mount(container) {
      unmounted = false;
      rootEl = container;
      buildLayout(container);
      renderStatsBar();
      renderSidebar();
      renderResults();
      renderInspector();
      loadStats(true);
    },
    unmount() {
      unmounted = true;
      closeDeleteModal();
      if (rootEl) clearNode(rootEl);
      rootEl = null;
    }
  };
}
