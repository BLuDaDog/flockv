import {
  escapeHtml,
  renderSafeMarkdownHtml,
  showPortalToast,
  unwrapClientOrThrow,
  getClientErrorBuffer
} from "../crypto_edge.js?v=1796500052";
import {
  buildSdlcTriggerPayload,
  extractSdlcJobId,
  mapTrackerComponentToDomain
} from "./sdlc_studio.js?v=1796500052";
import { attachUniversalExpandButton } from "../ui_chrome.js?v=1796500052";
import { createSvgIcon, iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500052";

export const TRACKER_STATUS_OPTIONS = [
  "open",
  "triaging",
  "planned",
  "in_progress",
  "resolved",
  "wont_fix"
];

export const TRACKER_SEVERITY_OPTIONS = ["low", "medium", "high", "critical"];

export const TRACKER_COMPONENT_OPTIONS = [
  "portal",
  "wingman",
  "rooms",
  "workflows",
  "cognition",
  "identity",
  "packs",
  "system",
  "other"
];

export const TRACKER_LEGACY_COMPONENT_OPTIONS = ["legislation", "gameserver"];

export const TRACKER_AI_STATUS_OPTIONS = ["none", "queued", "completed", "failed"];

const STATUS_COLORS = {
  open: "var(--status-info)",
  triaging: "var(--status-warn)",
  planned: "var(--status-purple)",
  in_progress: "#3b82f6",
  resolved: "var(--status-success)",
  wont_fix: "var(--muted)"
};

const SEVERITY_COLORS = {
  low: "var(--muted)",
  medium: "var(--status-info)",
  high: "var(--status-warn)",
  critical: "var(--status-danger)"
};

let _modalBindings = null;

function mapHintToComponent(hint) {
  const h = String(hint || "").toLowerCase();
  if (!h.trim()) return "";
  if (h.includes("rooms & chat") || h.includes("ui.room.")) return "rooms";
  if (h.includes("ui.workflow") || h.includes("workflow studio") || h.includes("workflow")) return "workflows";
  if (h.includes("ui.cognition") || h.includes("cognition")) return "cognition";
  if (h.includes("ui.identity") || h.includes("identity")) return "identity";
  if (h.includes("ui.legislation") || h.includes("legislation") || h.includes("ui.gameserver") || h.includes("gameserver") || h.includes("packs")) return "packs";
  if (
    h.includes("class & ui") ||
    h.includes("system & topology") ||
    h.includes("ui.system.") ||
    h.includes("ui.class.") ||
    h.includes("ui.data.")
  ) {
    return "system";
  }
  if (h.includes("tracker") || h.includes("ui.tracker.")) return "portal";
  return "";
}

export function inferComponentFromContext(wsCtx) {
  if (!wsCtx || typeof wsCtx !== "object") return "other";
  const srcPanel = String(wsCtx.source_panel || "").trim().toLowerCase();

  const mods = Array.isArray(wsCtx.open_modules) ? wsCtx.open_modules : [];
  const centerMods = mods
    .filter(m => String(m?.slot || "").toLowerCase() === "center" && String(m?.class_path || "").toLowerCase() !== "ui.room.wingman")
    .map(m => String(m?.class_path || ""))
    .join(" ");
  const nonWingmanMods = mods
    .filter(m => String(m?.class_path || "").toLowerCase() !== "ui.room.wingman")
    .map(m => String(m?.class_path || ""))
    .join(" ");

  const primaryMatch = mapHintToComponent(`${wsCtx.workspace_tab || ""} ${centerMods}`);
  if (primaryMatch) return primaryMatch;

  const secondaryMatch = mapHintToComponent(nonWingmanMods);
  if (secondaryMatch) return secondaryMatch;

  if (srcPanel === "wingman") return "wingman";
  if (srcPanel === "chat") return "rooms";
  return "other";
}

export function buildReportPayload({
  ticket_type,
  severity,
  component,
  title,
  description,
  source_surface,
  source_room_id,
  workspaceContext,
  attachContext = true
}) {
  const tType = String(ticket_type || "").trim().toLowerCase();
  const sev = String(severity || "").trim().toLowerCase();
  const comp = String(component || "").trim().toLowerCase();
  const surf = String(source_surface || "").trim().toLowerCase();
  const cleanTitle = String(title || "").trim();
  const cleanDesc = String(description || "").trim();

  if (tType !== "bug" && tType !== "feature") {
    throw new Error("Ticket type must be 'bug' or 'feature'.");
  }
  if (!TRACKER_SEVERITY_OPTIONS.includes(sev)) {
    throw new Error("Please select a valid severity.");
  }
  if (!TRACKER_COMPONENT_OPTIONS.includes(comp)) {
    throw new Error("Please select a valid component.");
  }
  if (!cleanTitle) {
    throw new Error("Please provide a short title.");
  }
  if (!cleanDesc) {
    throw new Error("Please provide a description.");
  }
  if (!["portal", "slash", "wingman", "api"].includes(surf)) {
    throw new Error("Invalid source_surface.");
  }

  let contextSnapshot = {};
  let roomId = typeof source_room_id === "string" ? source_room_id.trim() : "";
  if (attachContext && workspaceContext && typeof workspaceContext === "object") {
    const recentErrors = Array.isArray(workspaceContext.recent_errors)
      ? workspaceContext.recent_errors.slice(-10)
      : getClientErrorBuffer(10);
    contextSnapshot = {
      workspace_tab: String(workspaceContext.workspace_tab || ""),
      open_modules: Array.isArray(workspaceContext.open_modules)
        ? workspaceContext.open_modules.slice(0, 12).map(m => ({
            class_path: String(m?.class_path || ""),
            slot: String(m?.slot || ""),
            mode: String(m?.mode || "")
          }))
        : [],
      active_room: workspaceContext.active_room
        ? {
            room_id: String(workspaceContext.active_room.room_id || ""),
            name: String(workspaceContext.active_room.name || ""),
            type: String(workspaceContext.active_room.type || "")
          }
        : null,
      active_workflow: workspaceContext.active_workflow
        ? {
            class_path: String(workspaceContext.active_workflow.class_path || ""),
            selected_step_id: workspaceContext.active_workflow.selected_step_id || null
          }
        : null,
      active_class_path: workspaceContext.active_class_path || null,
      user_role: workspaceContext.user_role || null,
      recent_errors: recentErrors
    };
    if (!roomId && workspaceContext.active_room?.room_id) {
      roomId = String(workspaceContext.active_room.room_id);
    }
  }

  return {
    ticket_type: tType,
    severity: sev,
    component: comp,
    title: cleanTitle.slice(0, 200),
    description: cleanDesc.slice(0, 8000),
    source_surface: surf,
    source_room_id: roomId,
    context_snapshot: contextSnapshot
  };
}

export function formatTrackerTicketCardHtml(card) {
  if (!card || typeof card !== "object") return "";
  const ticketKey = String(card.ticket_key || "").trim();
  const tType = String(card.ticket_type || "bug").toLowerCase();
  const sev = String(card.severity || "medium").toLowerCase();
  const comp = String(card.component || "other").toLowerCase();
  const status = String(card.status || "open").toLowerCase();
  const title = String(card.title || ticketKey || "Tracker Ticket");
  const sevColor = SEVERITY_COLORS[sev] || "var(--status-info)";
  const stColor = STATUS_COLORS[status] || "var(--status-info)";
  const typeBadge = tType === "feature" ? "✨ FEAT" : "🐞 BUG";

  return `
    <div class="tracker-ticket-card" style="padding:10px 12px;border-radius:10px;border:1px solid var(--border);background:var(--bg-card);display:flex;flex-direction:column;gap:6px;">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <span style="font-family:monospace;font-weight:700;color:var(--text);">${escapeHtml(ticketKey)}</span>
          <span style="font-size:0.7rem;padding:1px 6px;border-radius:999px;border:1px solid var(--border);">${escapeHtml(typeBadge)}</span>
          <span style="font-size:0.7rem;padding:1px 6px;border-radius:999px;border:1px solid ${escapeHtml(sevColor)};color:${escapeHtml(sevColor)};">${escapeHtml(sev)}</span>
          <span style="font-size:0.7rem;padding:1px 6px;border-radius:999px;border:1px solid ${escapeHtml(stColor)};color:${escapeHtml(stColor)};">${escapeHtml(status)}</span>
          <span style="font-size:0.7rem;color:var(--muted);">${escapeHtml(comp)}</span>
        </div>
        ${ticketKey ? `<button type="button" class="btn btn-sm btn-ghost tracker-open-ticket-btn" data-ticket-key="${escapeHtml(ticketKey)}" style="font-size:0.72rem;padding:2px 8px;">Open in Tracker</button>` : ""}
      </div>
      <div style="font-size:0.84rem;font-weight:600;color:var(--text);">${escapeHtml(title)}</div>
    </div>
  `;
}

export function openTrackerReportModal(prefill = {}) {
  if (typeof document === "undefined") return false;
  const modal = document.getElementById("tracker-report-modal");
  if (!modal) return false;
  const wsCtx = _modalBindings?.bus?.getWorkspaceContext
    ? _modalBindings.bus.getWorkspaceContext()
    : { recent_errors: getClientErrorBuffer(10) };

  const typeEl = document.getElementById("tr-type");
  const sevEl = document.getElementById("tr-severity");
  const compEl = document.getElementById("tr-component");
  const titleEl = document.getElementById("tr-title");
  const descEl = document.getElementById("tr-desc");
  const attachEl = document.getElementById("tr-attach-ctx");
  const ctxSummaryEl = document.getElementById("tr-ctx-summary");

  if (typeEl) typeEl.value = prefill.ticket_type || "bug";
  if (sevEl) sevEl.value = prefill.severity || "medium";
  if (compEl) compEl.value = prefill.component || inferComponentFromContext(wsCtx);
  if (titleEl) titleEl.value = prefill.title || "";
  if (descEl) descEl.value = prefill.description || "";
  if (attachEl) attachEl.checked = prefill.attachContext !== false;
  if (ctxSummaryEl) {
    const errCount = Array.isArray(wsCtx?.recent_errors) ? wsCtx.recent_errors.length : 0;
    const modCount = Array.isArray(wsCtx?.open_modules) ? wsCtx.open_modules.length : 0;
    ctxSummaryEl.textContent = `Workspace: ${wsCtx?.workspace_tab || "Default"} • ${modCount} module(s) • ${errCount} scrubbed recent error(s)`;
  }

  modal.style.display = "flex";
  if (titleEl) titleEl.focus();
  return true;
}

export function initTrackerReportModal({ client, bus }) {
  _modalBindings = { client, bus };
  if (typeof document === "undefined") return;
  const modal = document.getElementById("tracker-report-modal");
  if (!modal || modal.dataset.bound === "1") return;
  modal.dataset.bound = "1";

  const cancelBtn = document.getElementById("tr-cancel");
  const submitBtn = document.getElementById("tr-submit");

  if (cancelBtn) {
    cancelBtn.addEventListener("click", () => {
      modal.style.display = "none";
    });
  }

  if (submitBtn) {
    submitBtn.addEventListener("click", async () => {
      const bindings = _modalBindings || { client, bus };
      const activeClient = bindings.client;
      const activeBus = bindings.bus;
      if (!activeClient || activeClient.role === "guest") {
        showPortalToast("Pair as a member or admin before filing a ticket.", true);
        return;
      }

      const typeEl = document.getElementById("tr-type");
      const sevEl = document.getElementById("tr-severity");
      const compEl = document.getElementById("tr-component");
      const titleEl = document.getElementById("tr-title");
      const descEl = document.getElementById("tr-desc");
      const attachEl = document.getElementById("tr-attach-ctx");

      let payload;
      try {
        const wsCtx = activeBus?.getWorkspaceContext
          ? activeBus.getWorkspaceContext()
          : { recent_errors: getClientErrorBuffer(10) };
        payload = buildReportPayload({
          ticket_type: typeEl?.value,
          severity: sevEl?.value,
          component: compEl?.value,
          title: titleEl?.value,
          description: descEl?.value,
          source_surface: "portal",
          source_room_id: wsCtx?.active_room?.room_id || "",
          workspaceContext: wsCtx,
          attachContext: Boolean(attachEl?.checked !== false)
        });
      } catch (validationErr) {
        showPortalToast(validationErr?.message || "Invalid report form input.", true);
        return;
      }

      submitBtn.disabled = true;
      try {
        const resp = await activeClient.call("tracker/ticket/create", payload);
        const out = unwrapClientOrThrow(activeClient, resp);
        const resObj = out?.result || out || {};
        const createdKey = resObj.ticket_key || resObj.ticket?.ticket_key || "";
        modal.style.display = "none";
        if (titleEl) titleEl.value = "";
        if (descEl) descEl.value = "";
        showPortalToast(`Created ${createdKey || "tracker ticket"}.`);
        if (activeBus) {
          if (createdKey) activeBus.setState("activeTrackerTicket", createdKey);
          activeBus.emit("tracker:updated", { ticket_key: createdKey });
          if (typeof activeBus.openTrackerTicket === "function" && createdKey) {
            activeBus.openTrackerTicket(createdKey);
          }
        }
      } catch (err) {
        showPortalToast(err?.message || "Failed submitting tracker ticket.", true);
      } finally {
        submitBtn.disabled = false;
      }
    });
  }
}

function renderOptionsHtml(options, selected, includeAll = false, allLabel = "All") {
  const parts = [];
  if (includeAll) {
    parts.push(`<option value="all"${selected === "all" ? " selected" : ""}>${escapeHtml(allLabel)}</option>`);
  }
  for (const opt of options) {
    parts.push(
      `<option value="${escapeHtml(opt)}"${selected === opt ? " selected" : ""}>${escapeHtml(opt)}</option>`
    );
  }
  return parts.join("");
}

function unwrapTrackerResult(client, resp) {
  const out = unwrapClientOrThrow(client, resp);
  return out?.result || out || {};
}

export function createTrackerListModule({ client, bus }) {
  let _cleanup = null;
  return {
    title: "Tracker Queue",
    mount(container) {
      if (typeof _cleanup === "function") _cleanup();
      let tickets = [];
      let summaryCounts = { total: 0, open: 0, bug: 0, feature: 0 };
      let filters = {
        query: "",
        ticket_type: "all",
        status: "all",
        severity: "all",
        component: "all",
        mine_only: false
      };
      let loading = false;
      let destroyed = false;

      container.innerHTML = `
        <div style="display:flex;flex-direction:column;height:100%;min-height:0;gap:0;padding:0;overflow:hidden;">
          <div class="flock-pane-hdr--rail">
            <span id="tl-counts" class="flock-pane-hdr-label">Loading...</span>
            <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;">
              <button id="tl-refresh-btn" type="button" class="btn btn-sm btn-ghost" title="Refresh tracker" style="white-space:nowrap;flex-shrink:0;">↻</button>
              <button id="tl-report-btn" type="button" class="btn btn-sm" style="white-space:nowrap;flex-shrink:0;">${iconSpanHtml("bug", { size: 12 })} + Report</button>
            </div>
          </div>
          <div style="display:flex;flex-direction:column;gap:8px;padding:8px 10px;flex:1;min-height:0;overflow:hidden;">

          <div style="display:flex;flex-direction:column;gap:6px;padding:7px;border:1px solid var(--border);border-radius:8px;background:var(--bg-card);">
            <input id="tl-search" type="text" placeholder="Search key, title, RCA..." style="width:100%;padding:5px 8px;border-radius:6px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.78rem;box-sizing:border-box;" />
            <div style="display:grid;grid-template-columns:repeat(2, minmax(0, 1fr));gap:5px;">
              <select id="tl-filter-type" style="padding:4px 5px;border-radius:5px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.74rem;">
                <option value="all">All Types</option>
                <option value="bug">🐞 Bug (INC)</option>
                <option value="feature">✨ Feature (FEAT)</option>
              </select>
              <select id="tl-filter-status" style="padding:4px 5px;border-radius:5px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.74rem;">
                ${renderOptionsHtml(TRACKER_STATUS_OPTIONS, "all", true, "All Statuses")}
              </select>
              <select id="tl-filter-sev" style="padding:4px 5px;border-radius:5px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.74rem;">
                ${renderOptionsHtml(TRACKER_SEVERITY_OPTIONS, "all", true, "All Severities")}
              </select>
              <select id="tl-filter-comp" style="padding:4px 5px;border-radius:5px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.74rem;">
                ${renderOptionsHtml(TRACKER_COMPONENT_OPTIONS, "all", true, "All Components")}
              </select>
            </div>
            <label style="display:flex;align-items:center;gap:5px;font-size:0.74rem;cursor:pointer;color:var(--muted);">
              <input id="tl-filter-mine" type="checkbox" style="width:auto;margin:0;" />
              <span>Mine only</span>
            </label>
          </div>

          <div id="tl-list" style="flex:1;min-height:0;overflow-y:auto;border:1px solid var(--border);border-radius:8px;padding:6px;display:flex;flex-direction:column;gap:6px;background:var(--bg-card);"></div>
          </div>
        </div>
      `;
      hydrateSvgIcons(container);

      const countsEl = container.querySelector("#tl-counts");
      const listEl = container.querySelector("#tl-list");
      const searchEl = container.querySelector("#tl-search");
      const typeEl = container.querySelector("#tl-filter-type");
      const statusEl = container.querySelector("#tl-filter-status");
      const sevEl = container.querySelector("#tl-filter-sev");
      const compEl = container.querySelector("#tl-filter-comp");
      const mineEl = container.querySelector("#tl-filter-mine");
      const refreshBtn = container.querySelector("#tl-refresh-btn");
      const reportBtn = container.querySelector("#tl-report-btn");

      const renderList = () => {
        if (countsEl) {
          countsEl.textContent = `${summaryCounts.total || 0} total • ${summaryCounts.open || 0} open • ${summaryCounts.bug || 0} INC • ${summaryCounts.feature || 0} FEAT`;
        }
        if (loading) {
          listEl.innerHTML = `<div style="padding:14px;color:var(--muted);font-size:0.8rem;">Loading tracker queue...</div>`;
          return;
        }
        if (!tickets.length) {
          listEl.innerHTML = `<div style="padding:14px;color:var(--muted);font-size:0.8rem;">No matching tickets. Click <strong>+ Report</strong> or type <code>/bug</code> / <code>/feature</code>.</div>`;
          return;
        }
        const activeKey = bus.getState("activeTrackerTicket") || "";
        listEl.innerHTML = tickets
          .map(t => {
            const key = String(t.ticket_key || "");
            const isSel = key && key === activeKey;
            const sevColor = SEVERITY_COLORS[t.severity] || "var(--status-info)";
            const stColor = STATUS_COLORS[t.status] || "var(--status-info)";
            const badge = t.ticket_type === "feature" ? "✨" : "🐞";
            return `
              <button type="button" class="tb-ticket-row" data-ticket-key="${escapeHtml(key)}" style="text-align:left;width:100%;padding:8px 9px;border-radius:7px;border:1px solid ${isSel ? "var(--accent)" : "var(--border)"};background:${isSel ? "var(--status-info-bg)" : "var(--bg-main)"};cursor:pointer;display:flex;flex-direction:column;gap:4px;color:var(--text);">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:5px;font-size:0.72rem;">
                  <span style="font-family:monospace;font-weight:700;">${escapeHtml(badge)} ${escapeHtml(key)}</span>
                  <span style="display:flex;gap:4px;flex-wrap:wrap;">
                    <span style="padding:1px 5px;border-radius:999px;border:1px solid ${escapeHtml(sevColor)};color:${escapeHtml(sevColor)};">${escapeHtml(t.severity || "")}</span>
                    <span style="padding:1px 5px;border-radius:999px;border:1px solid ${escapeHtml(stColor)};color:${escapeHtml(stColor)};">${escapeHtml(t.status || "")}</span>
                  </span>
                </div>
                <div style="font-size:0.8rem;font-weight:600;line-height:1.25;">${escapeHtml(t.title || "")}</div>
                <div style="font-size:0.69rem;color:var(--muted);">
                  ${escapeHtml(t.component || "other")} • ${escapeHtml(t.reporter_name || t.reporter_id || "unknown")} • ${escapeHtml((t.created_at || "").slice(0, 10))}
                </div>
              </button>
            `;
          })
          .join("");
      };

      const loadTickets = async (focusKey = "") => {
        if (destroyed) return;
        loading = true;
        renderList();
        try {
          const q = filters.query.trim();
          let res;
          if (q) {
            const payload = {
              query: q,
              ...(filters.ticket_type !== "all" ? { ticket_type: filters.ticket_type } : {}),
              ...(filters.status !== "all" ? { status: filters.status } : {}),
              ...(filters.severity !== "all" ? { severity: filters.severity } : {}),
              ...(filters.component !== "all" ? { component: filters.component } : {}),
              limit: 30
            };
            res = unwrapTrackerResult(client, await client.call("tracker/ticket/search", payload));
            tickets = Array.isArray(res.tickets) ? res.tickets : [];
          } else {
            const payload = {
              ...(filters.ticket_type !== "all" ? { ticket_type: filters.ticket_type } : {}),
              ...(filters.status !== "all" ? { status: filters.status } : {}),
              ...(filters.severity !== "all" ? { severity: filters.severity } : {}),
              ...(filters.component !== "all" ? { component: filters.component } : {}),
              mine_only: Boolean(filters.mine_only),
              limit: 50,
              offset: 0
            };
            res = unwrapTrackerResult(client, await client.call("tracker/ticket/list", payload));
            tickets = Array.isArray(res.tickets) ? res.tickets : [];
            if (res.summary_counts) summaryCounts = res.summary_counts;
          }
          const currentActive = focusKey || bus.getState("activeTrackerTicket") || "";
          const matched = tickets.find(t => t.ticket_key === currentActive) || tickets[0] || null;
          if (matched && matched.ticket_key && matched.ticket_key !== currentActive) {
            bus.setState("activeTrackerTicket", matched.ticket_key);
          } else if (focusKey && focusKey !== bus.getState("activeTrackerTicket")) {
            bus.setState("activeTrackerTicket", focusKey);
          }
        } catch (err) {
          if (!destroyed) showPortalToast(err?.message || "Failed loading tracker queue", true);
        } finally {
          loading = false;
          if (!destroyed) renderList();
        }
      };

      let searchTimer = null;
      searchEl.addEventListener("input", () => {
        filters.query = searchEl.value;
        if (searchTimer) clearTimeout(searchTimer);
        searchTimer = setTimeout(() => loadTickets(), 220);
      });
      typeEl.addEventListener("change", () => { filters.ticket_type = typeEl.value; loadTickets(); });
      statusEl.addEventListener("change", () => { filters.status = statusEl.value; loadTickets(); });
      sevEl.addEventListener("change", () => { filters.severity = sevEl.value; loadTickets(); });
      compEl.addEventListener("change", () => { filters.component = compEl.value; loadTickets(); });
      mineEl.addEventListener("change", () => { filters.mine_only = mineEl.checked; loadTickets(); });
      refreshBtn.addEventListener("click", () => loadTickets(bus.getState("activeTrackerTicket") || ""));
      reportBtn.addEventListener("click", () => openTrackerReportModal());

      listEl.addEventListener("click", (e) => {
        const row = e.target.closest(".tb-ticket-row");
        if (!row) return;
        const key = String(row.dataset.ticketKey || "").trim();
        if (!key) return;
        bus.setState("activeTrackerTicket", key);
        bus.emit("tracker:select", { ticket_key: key });
        renderList();
      });

      const unsubUpdated = bus.on("tracker:updated", (ev) => {
        loadTickets(ev?.ticket_key || bus.getState("activeTrackerTicket") || "");
      });
      const unsubActive = bus.on("state:activeTrackerTicket", () => {
        if (!destroyed) renderList();
      });
      const unsubSelect = bus.on("tracker:select", (ev) => {
        if (ev?.ticket_key && ev.ticket_key !== bus.getState("activeTrackerTicket")) {
          bus.setState("activeTrackerTicket", ev.ticket_key);
        }
        if (!destroyed) renderList();
      });

      loadTickets(bus.getState("activeTrackerTicket") || "");

      _cleanup = () => {
        destroyed = true;
        if (searchTimer) clearTimeout(searchTimer);
        if (typeof unsubUpdated === "function") unsubUpdated();
        if (typeof unsubActive === "function") unsubActive();
        if (typeof unsubSelect === "function") unsubSelect();
        _cleanup = null;
      };
      return _cleanup;
    },
    unmount() {
      if (typeof _cleanup === "function") _cleanup();
    }
  };
}

export function createTrackerDetailModule({ client, bus }) {
  let _cleanup = null;
  return {
    title: "🎫 Ticket Inspector",
    mount(container) {
      if (typeof _cleanup === "function") _cleanup();
      let selectedTicket = null;
      let triageModelProfile = "";
      let aiRunning = false;
      let loading = false;
      let destroyed = false;
      let loadSeq = 0;

      container.innerHTML = `
        <div id="td-root" style="height:100%;overflow-y:auto;padding:0;"></div>
      `;
      const detailEl = container.querySelector("#td-root");

      const renderDetail = () => {
        if (!detailEl || destroyed) return;
        if (loading && !selectedTicket) {
          detailEl.innerHTML = `<div style="padding:20px;color:var(--muted);font-size:0.84rem;">Loading ticket details...</div>`;
          return;
        }
        if (!selectedTicket) {
          detailEl.innerHTML = `<div style="padding:20px;color:var(--muted);font-size:0.84rem;">Select a ticket in <strong>Tracker Queue</strong> (or click <strong>Open in Tracker</strong> on any chat ticket card) to view details, diagnostics snapshot, RCA/enhancement plan, comments, and triage controls.</div>`;
          return;
        }
        const t = selectedTicket;
        const isAdmin = client.role === "admin";
        const isReporter = Boolean(t.reporter_id && t.reporter_id === client.principalId);
        const canComment = isAdmin || isReporter;
        const comments = Array.isArray(t.comments) ? t.comments : [];
        const sevColor = SEVERITY_COLORS[t.severity] || "var(--status-info)";
        const stColor = STATUS_COLORS[t.status] || "var(--status-info)";
        const hasExistingAi = t.ticket_type === "feature"
          ? Boolean(t.enhancement_plan)
          : Boolean(t.rca_summary);
        const isRetry = hasExistingAi || t.ai_triage_status === "completed" || t.ai_triage_status === "failed";
        const aiBtnLabel = t.ticket_type === "feature"
          ? (isRetry ? "Re-draft Plan" : "Draft Plan")
          : (isRetry ? "Re-run RCA" : "Run RCA");
        const adminAiBtnHtml = isAdmin
          ? `<button id="td-run-ai-btn" type="button" class="btn btn-sm" data-force="${isRetry ? "true" : "false"}" ${aiRunning ? "disabled" : ""} title="${triageModelProfile ? `Run using configured profile: ${escapeHtml(triageModelProfile)}` : "Requires configured tracker.triage_model_profile"}" style="font-size:0.74rem;padding:3px 9px;">${aiRunning ? "⏳ Running AI Triage..." : escapeHtml(aiBtnLabel)}</button>`
          : "";
        const adminSdlcBtnHtml = isAdmin && t.ticket_type === "feature"
          ? `<button id="td-build-wf-btn" type="button" class="btn btn-sm" title="Build declarative workflow draft with Autonomous SDLC Builder" style="font-size:0.74rem;padding:3px 9px;">${iconSpanHtml("wrench", { size: 13 })} Build Workflow</button>`
          : "";
        const suggestedDom = mapTrackerComponentToDomain(t.component);
        const keySlug = String(t.ticket_key || "feat").toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
        const suggestedCp = `${suggestedDom}.feat.${keySlug || "draft"}`;
        const suggestedSpec = [t.title || "", t.description || "", t.enhancement_plan || ""].filter(Boolean).join("\n\n");
        const adminSdlcDrawerHtml = isAdmin && t.ticket_type === "feature"
          ? `
            <div id="td-sdlc-drawer" style="display:none;padding:10px;border-radius:8px;border:1px solid var(--status-purple-border);background:var(--status-purple-bg);flex-direction:column;gap:8px;">
              <div style="font-size:0.78rem;font-weight:700;">${iconSpanHtml("wrench", { size: 14 })} Launch Autonomous SDLC Workflow Build</div>
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
                <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;">Target Domain
                  <input id="td-sdlc-domain" type="text" value="${escapeHtml(suggestedDom)}" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.76rem;font-family:monospace;" />
                </label>
                <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;">Target Class Path
                  <input id="td-sdlc-cp" type="text" value="${escapeHtml(suggestedCp)}" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.76rem;font-family:monospace;" />
                </label>
              </div>
              <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;">Workflow Title
                <input id="td-sdlc-title" type="text" value="${escapeHtml(t.title || "")}" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.76rem;" />
              </label>
              <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;">Specification
                <textarea id="td-sdlc-spec" rows="3" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.76rem;font-family:inherit;">${escapeHtml(suggestedSpec)}</textarea>
              </label>
              <div style="display:flex;justify-content:flex-end;gap:6px;">
                <button id="td-sdlc-cancel-btn" type="button" class="btn btn-sm">Cancel</button>
                <button id="td-sdlc-launch-btn" type="button" class="btn btn-sm">${iconSpanHtml("play", { size: 13 })} Launch SDLC Build</button>
              </div>
            </div>
          `
          : "";

        let ctxBlock = "";
        if (t.context_redacted) {
          ctxBlock = `<div style="padding:8px 10px;border-radius:6px;border:1px dashed var(--border);color:var(--muted);font-size:0.76rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("lock", { size: 13 })} <span>Context snapshot is visible only to the ticket reporter and admins.</span></div>`;
        } else if (t.context_snapshot && Object.keys(t.context_snapshot).length > 0) {
          ctxBlock = `
            <details style="border:1px solid var(--border);border-radius:6px;padding:8px;">
              <summary style="cursor:pointer;font-size:0.78rem;font-weight:600;display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("search", { size: 13 })} Captured Context Snapshot</summary>
              <pre style="margin:8px 0 0;font-size:0.72rem;white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto;">${escapeHtml(JSON.stringify(t.context_snapshot, null, 2))}</pre>
            </details>
          `;
        }

        const rcaHtml = t.rca_summary
          ? `<div style="padding:8px 10px;border-radius:6px;border:1px solid var(--border);background:var(--bg-main);"><div style="font-size:0.74rem;font-weight:700;color:var(--muted);margin-bottom:4px;">Root Cause Analysis (RCA)</div><div id="td-rca-rendered" class="tracker-md-body" style="font-size:0.8rem;line-height:1.45;word-break:break-word;">${renderSafeMarkdownHtml(t.rca_summary)}</div></div>`
          : "";

        const planHtml = t.enhancement_plan
          ? `<div style="padding:8px 10px;border-radius:6px;border:1px solid var(--border);background:var(--bg-main);"><div style="font-size:0.74rem;font-weight:700;color:var(--muted);margin-bottom:4px;">Enhancement Plan</div><div id="td-plan-rendered" class="tracker-md-body" style="font-size:0.8rem;line-height:1.45;word-break:break-word;">${renderSafeMarkdownHtml(t.enhancement_plan)}</div></div>`
          : "";

        const triageNotesHtml = t.triage_notes
          ? `<div style="padding:8px 10px;border-radius:6px;border:1px solid var(--border);background:var(--bg-main);"><div style="font-size:0.74rem;font-weight:700;color:var(--muted);margin-bottom:4px;">Triage Notes (AI status: ${escapeHtml(t.ai_triage_status || "none")})</div><div style="font-size:0.8rem;white-space:pre-wrap;">${escapeHtml(t.triage_notes)}</div></div>`
          : `<div style="font-size:0.74rem;color:var(--muted);">AI Triage Status: <code>${escapeHtml(t.ai_triage_status || "none")}</code></div>`;

        const commentsHtml = comments.length
          ? comments
              .map(
                c => `
                <div style="padding:8px 10px;border-radius:6px;border:1px solid var(--border);background:var(--bg-main);">
                  <div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--muted);margin-bottom:4px;">
                    <span><strong>${escapeHtml(c.author_name || c.author_id || "user")}</strong> (${escapeHtml(c.author_role || "")})</span>
                    <span>${escapeHtml((c.created_at || "").slice(0, 19).replace("T", " "))}</span>
                  </div>
                  <div style="font-size:0.8rem;white-space:pre-wrap;">${escapeHtml(c.body || "")}</div>
                </div>
              `
              )
              .join("")
          : `<div style="font-size:0.76rem;color:var(--muted);">No comments yet.</div>`;

        const commentFormHtml = canComment
          ? `
            <div style="display:flex;flex-direction:column;gap:6px;padding-top:6px;">
              <textarea id="tb-comment-input" rows="2" placeholder="Add a comment on ${escapeHtml(t.ticket_key)}..." style="width:100%;padding:6px 8px;border-radius:6px;border:1px solid var(--border);background:var(--bg-main);color:var(--text);font-size:0.8rem;font-family:inherit;box-sizing:border-box;"></textarea>
              <div style="display:flex;justify-content:flex-end;">
                <button id="tb-comment-submit" type="button" class="btn btn-sm">${iconSpanHtml("message-square", { size: 13 })} Post Comment</button>
              </div>
            </div>
          `
          : `<div style="font-size:0.74rem;color:var(--muted);">Only the original reporter and admins may post comments.</div>`;

        const adminTriageHtml = isAdmin
          ? `
            <details style="border:1px solid var(--border);border-radius:8px;padding:10px;background:var(--bg-main);" open>
              <summary style="cursor:pointer;font-size:0.82rem;font-weight:700;display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("shield", { size: 13 })} Admin Triage Controls</summary>
              <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(140px, 1fr));gap:8px;margin-top:8px;">
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">Status
                  <select id="tb-admin-status" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);">${renderOptionsHtml(TRACKER_STATUS_OPTIONS, t.status || "open")}</select>
                </label>
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">Severity
                  <select id="tb-admin-sev" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);">${renderOptionsHtml(TRACKER_SEVERITY_OPTIONS, t.severity || "medium")}</select>
                </label>
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">Component
                  <select id="tb-admin-comp" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);">${renderOptionsHtml(TRACKER_LEGACY_COMPONENT_OPTIONS.includes(String(t.component || "").toLowerCase()) ? [...TRACKER_COMPONENT_OPTIONS, String(t.component).toLowerCase()] : TRACKER_COMPONENT_OPTIONS, t.component || "other")}</select>
                </label>
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">AI Triage
                  <select id="tb-admin-ai" style="padding:4px 6px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);">${renderOptionsHtml(TRACKER_AI_STATUS_OPTIONS, t.ai_triage_status || "none")}</select>
                </label>
              </div>
              <div style="display:flex;flex-direction:column;gap:6px;margin-top:8px;">
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">Triage Notes
                  <textarea id="tb-admin-notes" rows="2" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.78rem;font-family:inherit;box-sizing:border-box;">${escapeHtml(t.triage_notes || "")}</textarea>
                </label>
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">RCA Summary
                  <textarea id="tb-admin-rca" rows="2" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.78rem;font-family:inherit;box-sizing:border-box;">${escapeHtml(t.rca_summary || "")}</textarea>
                </label>
                <label style="font-size:0.74rem;display:flex;flex-direction:column;gap:3px;">Enhancement Plan
                  <textarea id="tb-admin-plan" rows="2" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border);background:var(--bg-card);color:var(--text);font-size:0.78rem;font-family:inherit;box-sizing:border-box;">${escapeHtml(t.enhancement_plan || "")}</textarea>
                </label>
                <div style="display:flex;justify-content:flex-end;">
                  <button id="tb-admin-save" type="button" class="btn btn-sm">${iconSpanHtml("save", { size: 13 })} Save Triage Update</button>
                </div>
              </div>
            </details>
          `
          : "";

        detailEl.innerHTML = `
          <div style="display:flex;flex-direction:column;">
            <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:0;top:0;padding:10px 12px;background:var(--bg-panel);">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span style="font-family:monospace;font-size:0.95rem;font-weight:700;">${escapeHtml(t.ticket_key || "")}</span>
                <span style="font-size:0.74rem;padding:2px 7px;border-radius:999px;border:1px solid var(--border);">${escapeHtml(t.ticket_type === "feature" ? "✨ feature" : "🐞 bug")}</span>
                <span style="font-size:0.74rem;padding:2px 7px;border-radius:999px;border:1px solid ${escapeHtml(sevColor)};color:${escapeHtml(sevColor)};">${escapeHtml(t.severity || "")}</span>
                <span style="font-size:0.74rem;padding:2px 7px;border-radius:999px;border:1px solid ${escapeHtml(stColor)};color:${escapeHtml(stColor)};">${escapeHtml(t.status || "")}</span>
                <span style="font-size:0.74rem;padding:2px 7px;border-radius:999px;border:1px solid var(--border);">${escapeHtml(t.component || "other")}</span>
              </div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                ${adminAiBtnHtml}
                ${adminSdlcBtnHtml}
                <span style="font-size:0.72rem;color:var(--muted);">Surface: ${escapeHtml(t.source_surface || "portal")}</span>
              </div>
            </div>
            <div style="padding:10px 12px 14px 12px;display:flex;flex-direction:column;gap:10px;">

            <h3 style="margin:0;font-size:1rem;">${escapeHtml(t.title || "")}</h3>
            <div style="font-size:0.74rem;color:var(--muted);">
              Reported by <strong>${escapeHtml(t.reporter_name || t.reporter_id || "")}</strong> • Created ${escapeHtml((t.created_at || "").slice(0, 19).replace("T", " "))}
            </div>
            <div style="padding:10px;border-radius:6px;background:var(--bg-main);border:1px solid var(--border);white-space:pre-wrap;font-size:0.83rem;">${escapeHtml(t.description || "")}</div>

            ${adminSdlcDrawerHtml}
            ${ctxBlock}
            ${triageNotesHtml}
            ${rcaHtml}
            ${planHtml}
            ${adminTriageHtml}

            <div style="display:flex;flex-direction:column;gap:6px;padding-top:4px;border-top:1px solid var(--border);">
              <strong style="font-size:0.82rem;">Comments (${comments.length})</strong>
              ${commentsHtml}
              ${commentFormHtml}
            </div>
            </div>
          </div>
        `;
        hydrateSvgIcons(detailEl);
        if (typeof detailEl.querySelector === "function") {
          const notesTa = detailEl.querySelector("#tb-admin-notes");
          const rcaTa = detailEl.querySelector("#tb-admin-rca");
          const planTa = detailEl.querySelector("#tb-admin-plan");
          const specTa = detailEl.querySelector("#td-sdlc-spec");
          if (notesTa) attachUniversalExpandButton(notesTa, { title: `${t.ticket_key} — Triage Notes`, language: "markdown", readOnly: !isAdmin });
          if (rcaTa) attachUniversalExpandButton(rcaTa, { title: `${t.ticket_key} — RCA Summary`, language: "markdown", readOnly: !isAdmin });
          if (planTa) attachUniversalExpandButton(planTa, { title: `${t.ticket_key} — Enhancement Plan`, language: "markdown", readOnly: !isAdmin });
          if (specTa) attachUniversalExpandButton(specTa, { title: `${t.ticket_key} — SDLC Specification`, language: "markdown", readOnly: !isAdmin });
        }
      };

      const loadTicketDetail = async (ticketKey) => {
        const key = String(ticketKey || "").trim();
        if (!key || destroyed) {
          selectedTicket = null;
          renderDetail();
          return;
        }
        const mySeq = ++loadSeq;
        loading = true;
        renderDetail();
        try {
          const resp = await client.call("tracker/ticket/get", { ticket_key: key });
          if (destroyed || mySeq !== loadSeq) return;
          const res = unwrapTrackerResult(client, resp);
          triageModelProfile = String(res?.triage_model_profile || "").trim();
          if (res?.ticket) {
            selectedTicket = res.ticket;
          }
        } catch (err) {
          if (!destroyed && mySeq === loadSeq) {
            showPortalToast(err?.message || `Could not load ${key}`, true);
          }
        } finally {
          if (!destroyed && mySeq === loadSeq) {
            loading = false;
            renderDetail();
          }
        }
      };

      detailEl.addEventListener("click", async (e) => {
        const aiBtn = e.target.closest("#td-run-ai-btn");
        if (aiBtn && selectedTicket) {
          if (!triageModelProfile) {
            showPortalToast("tracker.triage_model_profile setting is not available.", true);
            return;
          }
          const endpoint = selectedTicket.ticket_type === "feature"
            ? "tracker/ticket/plan_feat"
            : "tracker/ticket/analyze_inc";
          const force = aiBtn.dataset.force === "true";
          aiRunning = true;
          renderDetail();
          try {
            const resp = await client.call(endpoint, {
              ticket_key: selectedTicket.ticket_key,
              model_profile: triageModelProfile,
              force
            });
            const res = unwrapTrackerResult(client, resp);
            if (res?.ticket && typeof res.ticket === "object" && Object.keys(res.ticket).length > 0) {
              selectedTicket = res.ticket;
            }
            if (res?.status === "failed" || res?.ai_triage_status === "failed") {
              showPortalToast(res?.error || `AI triage failed for ${selectedTicket.ticket_key}.`, true);
            } else {
              showPortalToast(
                selectedTicket.ticket_type === "feature"
                  ? `Enhancement plan ready for ${selectedTicket.ticket_key}.`
                  : `RCA complete for ${selectedTicket.ticket_key}.`
              );
            }
            bus.emit("tracker:updated", { ticket_key: selectedTicket.ticket_key });
            await loadTicketDetail(selectedTicket.ticket_key);
          } catch (err) {
            showPortalToast(err?.message || "Failed running ticket AI analysis.", true);
          } finally {
            aiRunning = false;
            if (!destroyed) renderDetail();
          }
          return;
        }

        const buildBtn = e.target.closest("#td-build-wf-btn");
        if (buildBtn && selectedTicket) {
          const drawer = detailEl.querySelector("#td-sdlc-drawer");
          if (drawer) {
            drawer.style.display = drawer.style.display === "none" ? "flex" : "none";
          }
          return;
        }

        const cancelSdlcBtn = e.target.closest("#td-sdlc-cancel-btn");
        if (cancelSdlcBtn) {
          const drawer = detailEl.querySelector("#td-sdlc-drawer");
          if (drawer) drawer.style.display = "none";
          return;
        }

        const launchSdlcBtn = e.target.closest("#td-sdlc-launch-btn");
        if (launchSdlcBtn && selectedTicket) {
          let payload;
          try {
            payload = buildSdlcTriggerPayload({
              target_domain: detailEl.querySelector("#td-sdlc-domain")?.value,
              target_class_path: detailEl.querySelector("#td-sdlc-cp")?.value,
              title: detailEl.querySelector("#td-sdlc-title")?.value,
              specification: detailEl.querySelector("#td-sdlc-spec")?.value,
              source_ticket_id: selectedTicket.ticket_key,
              async_dispatch: true
            });
          } catch (valErr) {
            showPortalToast(valErr?.message || "Invalid SDLC build specification.", true);
            return;
          }
          launchSdlcBtn.disabled = true;
          launchSdlcBtn.textContent = "⏳ Launching...";
          try {
            const resp = await client.call("sdlc/workflow/build", payload);
            const res = unwrapClientOrThrow(client, resp);
            const jobId = extractSdlcJobId(res);
            const drawer = detailEl.querySelector("#td-sdlc-drawer");
            if (drawer) drawer.style.display = "none";
            launchSdlcBtn.disabled = false;
            const playIco = createSvgIcon("play", { size: 13 });
            if (playIco) {
              launchSdlcBtn.replaceChildren(playIco, document.createTextNode(" Launch SDLC Build"));
            } else {
              launchSdlcBtn.textContent = "Launch SDLC Build";
            }
            showPortalToast(jobId ? `🛠️ SDLC build ${jobId} launched.` : "🛠️ SDLC build launched.");
            bus?.emit?.("sdlc:updated", {
              job_id: jobId,
              ticket_key: selectedTicket.ticket_key,
              target_class_path: payload.target_class_path,
              launch_pending: !jobId
            });
            if (jobId) {
              if (typeof bus?.openSdlcJob === "function") bus.openSdlcJob(jobId);
              else {
                bus?.setState?.("activeSdlcJobId", jobId);
                bus?.emit?.("sdlc:selected", { job_id: jobId });
              }
            }
          } catch (err) {
            showPortalToast(err?.message || "Failed launching SDLC workflow build.", true);
            launchSdlcBtn.disabled = false;
            const playIco = createSvgIcon("play", { size: 13 });
            if (playIco) {
              launchSdlcBtn.replaceChildren(playIco, document.createTextNode(" Launch SDLC Build"));
            } else {
              launchSdlcBtn.textContent = "Launch SDLC Build";
            }
          }
          return;
        }

        const commentBtn = e.target.closest("#tb-comment-submit");
        if (commentBtn && selectedTicket) {
          const inp = detailEl.querySelector("#tb-comment-input");
          const body = inp ? inp.value.trim() : "";
          if (!body) {
            showPortalToast("Please enter a comment.", true);
            return;
          }
          commentBtn.disabled = true;
          try {
            const resp = await client.call("tracker/ticket/update", {
              ticket_key: selectedTicket.ticket_key,
              comment: body
            });
            const res = unwrapTrackerResult(client, resp);
            if (res?.ticket) selectedTicket = res.ticket;
            showPortalToast("Comment posted.");
            renderDetail();
            bus.emit("tracker:updated", { ticket_key: selectedTicket.ticket_key });
          } catch (err) {
            showPortalToast(err?.message || "Failed posting comment.", true);
          } finally {
            commentBtn.disabled = false;
          }
          return;
        }

        const adminBtn = e.target.closest("#tb-admin-save");
        if (adminBtn && selectedTicket) {
          adminBtn.disabled = true;
          try {
            const payload = {
              ticket_key: selectedTicket.ticket_key,
              status: detailEl.querySelector("#tb-admin-status")?.value || selectedTicket.status,
              severity: detailEl.querySelector("#tb-admin-sev")?.value || selectedTicket.severity,
              component: detailEl.querySelector("#tb-admin-comp")?.value || selectedTicket.component,
              ai_triage_status: detailEl.querySelector("#tb-admin-ai")?.value || selectedTicket.ai_triage_status,
              triage_notes: detailEl.querySelector("#tb-admin-notes")?.value ?? "",
              rca_summary: detailEl.querySelector("#tb-admin-rca")?.value ?? "",
              enhancement_plan: detailEl.querySelector("#tb-admin-plan")?.value ?? ""
            };
            const resp = await client.call("tracker/ticket/update", payload);
            const res = unwrapTrackerResult(client, resp);
            if (res?.ticket) selectedTicket = res.ticket;
            showPortalToast(`Updated triage for ${selectedTicket.ticket_key}.`);
            renderDetail();
            bus.emit("tracker:updated", { ticket_key: selectedTicket.ticket_key });
          } catch (err) {
            showPortalToast(err?.message || "Failed saving triage update.", true);
          } finally {
            adminBtn.disabled = false;
          }
        }
      });

      const unsubActive = bus.on("state:activeTrackerTicket", (nextKey) => {
        if (nextKey) loadTicketDetail(nextKey);
        else {
          selectedTicket = null;
          renderDetail();
        }
      });
      const unsubSelect = bus.on("tracker:select", (ev) => {
        if (ev?.ticket_key) loadTicketDetail(ev.ticket_key);
      });
      const unsubUpdated = bus.on("tracker:updated", (ev) => {
        const key = ev?.ticket_key || bus.getState("activeTrackerTicket") || selectedTicket?.ticket_key || "";
        if (key) loadTicketDetail(key);
      });

      const initialKey = bus.getState("activeTrackerTicket") || "";
      if (initialKey) loadTicketDetail(initialKey);
      else renderDetail();

      _cleanup = () => {
        destroyed = true;
        if (typeof unsubActive === "function") unsubActive();
        if (typeof unsubSelect === "function") unsubSelect();
        if (typeof unsubUpdated === "function") unsubUpdated();
        _cleanup = null;
      };
      return _cleanup;
    },
    unmount() {
      if (typeof _cleanup === "function") _cleanup();
    }
  };
}
