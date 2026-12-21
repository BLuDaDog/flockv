import {
  escapeHtml,
  renderSafeMarkdownHtml,
  showPortalToast,
  unwrapClientOrThrow
} from "../crypto_edge.js?v=1796500044";
import { iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500044";

export const SDLC_STATUS_META = {
  queued: { label: "queued", color: "var(--status-info)" },
  researching: { label: "researching", color: "var(--accent-text)" },
  architecting: { label: "architecting", color: "var(--status-purple)" },
  developing: { label: "developing", color: "var(--status-info)" },
  verifying: { label: "verifying", color: "var(--accent)" },
  testing: { label: "testing", color: "var(--status-purple)" },
  awaiting_approval: { label: "awaiting_approval", color: "var(--status-warn)" },
  promoted: { label: "promoted", color: "var(--status-success)" },
  rejected: { label: "rejected", color: "var(--status-warn)" },
  failed: { label: "failed", color: "var(--status-danger)" }
};

export const SDLC_POLLING_STATUSES = new Set([
  "queued",
  "researching",
  "architecting",
  "developing",
  "verifying",
  "testing"
]);

export const SDLC_ACTIVE_STATUSES = new Set([
  "queued",
  "researching",
  "architecting",
  "developing",
  "verifying",
  "testing",
  "awaiting_approval"
]);

export function extractSdlcJobId(res) {
  const r = res && typeof res === "object" ? res : {};
  return String(
    r?.result?.job_id ||
    r?.declarative_output?.job_id ||
    r?.output?.result?.job_id ||
    r?.output?.declarative_output?.job_id ||
    r?.job_id ||
    ""
  ).trim();
}

const COMPONENT_DOMAIN_MAP = {
  workflows: "workflow",
  workflow: "workflow",
  rooms: "rooms",
  room: "room",
  wingman: "room",
  portal: "portal",
  cognition: "cognition",
  identity: "identity",
  legislation: "legislation",
  gameserver: "gameserver",
  news: "news",
  web: "web",
  tracker: "tracker",
  system: "system",
  other: "system"
};

export function mapTrackerComponentToDomain(component) {
  const key = String(component || "").trim().toLowerCase();
  if (!key) return "system";
  if (Object.prototype.hasOwnProperty.call(COMPONENT_DOMAIN_MAP, key)) {
    return COMPONENT_DOMAIN_MAP[key];
  }
  const slug = key.replace(/[^a-z0-9_]/g, "_").replace(/^_+/, "");
  return /^[a-z][a-z0-9_]{0,63}$/.test(slug) ? slug : "system";
}

export function formatSdlcStatusBadge(status) {
  const key = String(status || "").trim().toLowerCase() || "queued";
  return SDLC_STATUS_META[key] || { label: key, color: "var(--muted)" };
}

export function summarizeVerificationReport(report) {
  const r = report && typeof report === "object" ? report : {};
  const errs = Array.isArray(r.errors) ? r.errors : [];
  const smoke = r.smoke_report && typeof r.smoke_report === "object" ? r.smoke_report : {};
  const stats = r.stats && typeof r.stats === "object" ? r.stats : {};
  return {
    passed: Boolean(r.passed),
    errorCount: errs.length,
    errorCodes: errs.map(e => String(e?.code || "ERROR")).filter(Boolean),
    smokeOutcome: String(smoke.outcome || ""),
    sqlPrepared: Number(stats.sql_prepared || 0),
    refsChecked: Number(stats.refs_checked || 0)
  };
}

export function buildSdlcTriggerPayload(input) {
  const src = input && typeof input === "object" ? input : {};
  const specification = String(src.specification || "").trim();
  const target_domain = String(src.target_domain || "").trim().toLowerCase();
  const target_class_path = String(src.target_class_path || "").trim().toLowerCase();
  const title = String(src.title || "").trim();
  const source_ticket_id = String(src.source_ticket_id || "").trim().toUpperCase();
  const default_role = String(src.default_role || "").trim().toLowerCase();

  if (!specification) {
    throw new Error("[1004] Workflow specification is required.");
  }
  if (!/^[a-z][a-z0-9_]{0,63}$/.test(target_domain)) {
    throw new Error("[1004] Target domain must be a lowercase identifier (e.g. 'tracker' or 'legislation').");
  }
  if (!/^[a-z][a-z0-9_]*\.[a-z0-9_.]+$/.test(target_class_path) || target_class_path.includes("..") || target_class_path.endsWith(".")) {
    throw new Error("[1004] Target class_path must use dotted lowercase syntax (e.g. 'tracker.reports.daily').");
  }
  if (target_class_path.split(".")[0] !== target_domain) {
    throw new Error(`[1004] Target class_path '${target_class_path}' must start with '${target_domain}.'.`);
  }
  if (!title) {
    throw new Error("[1004] Workflow title is required.");
  }
  if (default_role && !["admin", "member", "guest"].includes(default_role)) {
    throw new Error("[1004] default_role must be admin, member, or guest.");
  }

  const out = {
    specification,
    target_domain,
    target_class_path,
    title
  };
  if (source_ticket_id) out.source_ticket_id = source_ticket_id;
  if (default_role) out.default_role = default_role;
  if (src.async_dispatch === true) out.async_dispatch = true;
  if (src.async_dispatch === false) out.async_dispatch = false;
  return out;
}

export function createSdlcJobsModule({ client, bus }) {
  let _cleanup = null;
  return {
    title: "SDLC Build Jobs",
    mount(container) {
      if (typeof _cleanup === "function") _cleanup();
      let jobs = [];
      let statusFilter = "all";
      let showForm = false;
      let submitting = false;
      let loading = false;
      let pendingLaunch = false;
      let pendingBannerText = "";
      let pendingKnownJobIds = new Set();
      let pendingTargetClassPath = "";
      let pendingStartedAt = 0;
      let listPollTimer = null;
      let listPollMs = 0;
      let activeLoadPromise = null;
      let destroyed = false;
      const unsubs = [];

      function isAdmin() {
        return client?.role === "admin";
      }

      function stopListPolling() {
        if (listPollTimer !== null) {
          clearInterval(listPollTimer);
          listPollTimer = null;
          listPollMs = 0;
        }
      }

      function hasInFlightJob() {
        return jobs.some(j => SDLC_POLLING_STATUSES.has(String(j?.status || "").toLowerCase()));
      }

      function syncListPolling() {
        if (!destroyed && isAdmin() && (pendingLaunch || hasInFlightJob())) {
          const desiredMs = bus?.getState?.("wsConnected") === true ? 10000 : 1500;
          if (listPollTimer !== null && listPollMs !== desiredMs) {
            stopListPolling();
          }
          if (listPollTimer === null) {
            listPollMs = desiredMs;
            listPollTimer = setInterval(() => {
              void loadJobs({ quiet: true });
            }, desiredMs);
          }
        } else {
          stopListPolling();
        }
      }

      function selectSdlcJob(jid) {
        const key = String(jid || "").trim();
        if (!key) return;
        bus?.setState?.("activeSdlcJobId", key);
        if (typeof bus?.openSdlcJob === "function") bus.openSdlcJob(key);
        else bus?.emit?.("sdlc:selected", { job_id: key });
      }

      function buildRowsHtml() {
        const activeJobId = String(bus?.getState?.("activeSdlcJobId") || "");
        return jobs.length
          ? jobs.map(j => {
              const badge = formatSdlcStatusBadge(j.status);
              const selected = activeJobId === j.job_id;
              return `
                <div class="sdlc-job-row" data-job-id="${escapeHtml(j.job_id || "")}" style="padding:9px 10px;border-bottom:1px solid var(--border);cursor:pointer;background:${selected ? "var(--accent-soft)" : "transparent"};">
                  <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
                    <span style="font-family:monospace;font-size:0.78rem;font-weight:700;color:var(--text);">${escapeHtml(j.job_id || "")}</span>
                    <span style="font-size:0.68rem;padding:1px 6px;border-radius:999px;border:1px solid ${escapeHtml(badge.color)};color:${escapeHtml(badge.color)};">${escapeHtml(badge.label)}</span>
                  </div>
                  <div style="font-size:0.8rem;font-weight:600;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--text);">${escapeHtml(j.title || j.target_class_path || "")}</div>
                  <div style="display:flex;align-items:center;justify-content:space-between;font-size:0.71rem;color:var(--muted);margin-top:2px;">
                    <span style="font-family:monospace;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(j.target_class_path || "")}</span>
                    <span>${Number(j.current_iteration || 0)}/${Number(j.max_iterations || 0)}</span>
                  </div>
                </div>
              `;
            }).join("")
          : `<div style="padding:16px;font-size:0.8rem;color:var(--muted);">${loading ? "Loading SDLC build jobs..." : "No SDLC build jobs found. Click + New Build or Build Workflow on a FEAT ticket."}</div>`;
      }

      async function loadJobs(opts = {}) {
        if (!container || destroyed) return;
        if (!isAdmin()) {
          stopListPolling();
          render();
          return;
        }
        if (activeLoadPromise) {
          if (opts.quiet) return activeLoadPromise;
          await activeLoadPromise;
        }
        const runLoad = (async () => {
          if (!opts.quiet) {
            loading = true;
            render();
          }
          try {
            const payload = statusFilter === "all" ? { limit: 60 } : { status: statusFilter, limit: 60 };
            const resp = await client.call("sdlc/job/list", payload);
            const res = unwrapClientOrThrow(client, resp);
            const resultObj = res?.result || res || {};
            jobs = Array.isArray(resultObj.jobs) ? resultObj.jobs : [];
            if (pendingLaunch) {
              const detected =
                jobs.find(j => {
                  const jid = String(j?.job_id || "").trim();
                  return jid && !pendingKnownJobIds.has(jid) && (!pendingTargetClassPath || j?.target_class_path === pendingTargetClassPath);
                }) ||
                jobs.find(j => {
                  const jid = String(j?.job_id || "").trim();
                  return jid && !pendingKnownJobIds.has(jid);
                });
              if (detected && detected.job_id) {
                const detectedId = String(detected.job_id).trim();
                pendingLaunch = false;
                pendingBannerText = "";
                pendingTargetClassPath = "";
                pendingStartedAt = 0;
                selectSdlcJob(detectedId);
              } else if (pendingStartedAt > 0 && Date.now() - pendingStartedAt >= 60000) {
                pendingLaunch = false;
                pendingBannerText = "";
                pendingTargetClassPath = "";
                pendingStartedAt = 0;
              }
            }
          } catch (err) {
            if (!opts.quiet) showPortalToast(err?.message || "Failed loading SDLC jobs.", true);
          } finally {
            loading = false;
            if (!destroyed) {
              syncListPolling();
              if (showForm && opts.quiet) {
                const listEl = container.querySelector?.("#sdlc-jobs-list");
                if (listEl) listEl.innerHTML = buildRowsHtml();
                else render();
              } else {
                render();
              }
            }
          }
        })();
        activeLoadPromise = runLoad;
        try {
          return await runLoad;
        } finally {
          if (activeLoadPromise === runLoad) activeLoadPromise = null;
        }
      }

      function render() {
        if (!container || destroyed) return;
        if (!isAdmin()) {
          container.innerHTML = `<div style="padding:16px;font-size:0.84rem;color:var(--muted);display:flex;align-items:center;gap:6px;">${iconSpanHtml("lock", { size: 14 })} Autonomous SDLC Builder is restricted to administrators.</div>`;
          hydrateSvgIcons(container);
          return;
        }
        const statusOpts = ["all", ...Object.keys(SDLC_STATUS_META)]
          .map(s => `<option value="${escapeHtml(s)}" ${statusFilter === s ? "selected" : ""}>${escapeHtml(s)}</option>`)
          .join("");

        const formHtml = showForm
          ? `
            <div id="sdlc-new-form" style="padding:10px;border-bottom:1px solid var(--border);background:var(--bg-subtle);display:flex;flex-direction:column;gap:8px;">
              <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;">
                <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);">Target Domain
                  <input id="sdlc-f-domain" type="text" placeholder="e.g. tracker" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.78rem;font-family:monospace;" />
                </label>
                <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);">Default Role
                  <select id="sdlc-f-role" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.78rem;">
                    <option value="member" selected>member</option>
                    <option value="admin">admin</option>
                    <option value="guest">guest</option>
                  </select>
                </label>
              </div>
              <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);">Target Class Path
                <input id="sdlc-f-cp" type="text" placeholder="e.g. tracker.reports.summary" style="padding:5px 7px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.78rem;font-family:monospace;" />
              </label>
              <div style="display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:6px;min-width:0;">
                <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);min-width:0;">Title
                  <input id="sdlc-f-title" type="text" placeholder="Workflow title" style="width:100%;min-width:0;box-sizing:border-box;padding:5px 7px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.78rem;" />
                </label>
                <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);min-width:0;">Source Ticket
                  <input id="sdlc-f-ticket" type="text" placeholder="FEAT-0001" style="width:100%;min-width:0;box-sizing:border-box;padding:5px 7px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.78rem;font-family:monospace;" />
                </label>
              </div>
              <label style="font-size:0.72rem;display:flex;flex-direction:column;gap:2px;color:var(--muted);min-width:0;">Specification
                <textarea id="sdlc-f-spec" rows="3" placeholder="Describe inputs, SQL queries/tables, branching logic, and expected outputs..." style="width:100%;min-width:0;box-sizing:border-box;padding:6px 8px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.78rem;font-family:inherit;"></textarea>
              </label>
              <div style="display:flex;justify-content:flex-end;gap:6px;">
                <button id="sdlc-f-cancel" type="button" class="btn btn-sm btn-ghost">Cancel</button>
                <button id="sdlc-f-submit" type="button" class="btn btn-sm" ${submitting ? "disabled" : ""}>${submitting ? `${iconSpanHtml("clock", { size: 12 })} Launching...` : `${iconSpanHtml("play", { size: 12 })} Start SDLC Build`}</button>
              </div>
            </div>
          `
          : "";

        const bannerHtml = pendingBannerText
          ? `<div id="sdlc-launch-banner" style="padding:8px 10px;border-bottom:1px solid var(--status-info-border);background:var(--status-info-bg);font-size:0.76rem;color:var(--status-info);display:flex;align-items:center;gap:6px;">${iconSpanHtml("clock", { size: 13 })} ${escapeHtml(pendingBannerText)}</div>`
          : "";

        const rowsHtml = buildRowsHtml();

        container.innerHTML = `
          <div style="display:flex;flex-direction:column;height:100%;overflow:hidden;">
            <div class="flock-pane-hdr--rail">
              <span class="flock-pane-hdr-label">${iconSpanHtml("code", { size: 13 })} SDLC JOBS</span>
              <div style="display:flex;gap:4px;align-items:center;flex-shrink:0;">
                <button id="sdlc-refresh-btn" type="button" class="btn btn-sm btn-ghost" title="Refresh jobs" style="flex-shrink:0;">${iconSpanHtml("refresh-cw", { size: 12 })}</button>
                <button id="sdlc-new-btn" type="button" class="btn btn-sm" style="white-space:nowrap;flex-shrink:0;">${iconSpanHtml("plus", { size: 12 })} New Build</button>
              </div>
            </div>
            <div style="padding:8px 10px;border-bottom:1px solid var(--border);display:flex;align-items:center;gap:6px;flex-shrink:0;">
              <label for="sdlc-status-filter" style="font-size:0.71rem;color:var(--muted);white-space:nowrap;">Status:</label>
              <select id="sdlc-status-filter" style="flex:1;min-width:0;padding:4px 6px;border-radius:5px;border:1px solid var(--border-strong);background:var(--bg-input);color:var(--text);font-size:0.75rem;">${statusOpts}</select>
            </div>
            ${bannerHtml}
            ${formHtml}
            <div id="sdlc-jobs-list" style="flex:1;min-height:0;overflow:auto;">${rowsHtml}</div>
          </div>
        `;
        hydrateSvgIcons(container);
      }

      const onChange = (e) => {
        if (e.target && e.target.id === "sdlc-status-filter") {
          statusFilter = e.target.value || "all";
          void loadJobs();
        }
      };

      const onClick = async (e) => {
        const target = e.target;
        if (!target) return;
        if (target.closest("#sdlc-refresh-btn")) {
          void loadJobs();
          return;
        }
        if (target.closest("#sdlc-new-btn")) {
          showForm = !showForm;
          render();
          return;
        }
        if (target.closest("#sdlc-f-cancel")) {
          showForm = false;
          render();
          return;
        }
        if (target.closest("#sdlc-f-submit")) {
          let payload;
          try {
            payload = buildSdlcTriggerPayload({
              target_domain: container.querySelector("#sdlc-f-domain")?.value,
              target_class_path: container.querySelector("#sdlc-f-cp")?.value,
              title: container.querySelector("#sdlc-f-title")?.value,
              default_role: container.querySelector("#sdlc-f-role")?.value,
              source_ticket_id: container.querySelector("#sdlc-f-ticket")?.value,
              specification: container.querySelector("#sdlc-f-spec")?.value,
              async_dispatch: true
            });
          } catch (valErr) {
            showPortalToast(valErr?.message || "Invalid SDLC build specification.", true);
            return;
          }
          const priorIds = new Set(jobs.map(j => String(j?.job_id || "").trim()).filter(Boolean));
          submitting = true;
          render();
          try {
            const resp = await client.call("sdlc/workflow/build", payload);
            const res = unwrapClientOrThrow(client, resp);
            const jobId = extractSdlcJobId(res);
            submitting = false;
            showForm = false;
            pendingKnownJobIds = priorIds;
            pendingTargetClassPath = payload.target_class_path;
            pendingStartedAt = Date.now();
            pendingLaunch = true;
            pendingBannerText = "Build launched — waiting for job registration...";
            render();
            syncListPolling();
            showPortalToast(jobId ? `SDLC job ${jobId} started.` : "SDLC build launched.");
            if (jobId) {
              selectSdlcJob(jobId);
            }
            bus?.emit?.("sdlc:updated", {
              job_id: jobId,
              launch_pending: !jobId,
              target_class_path: payload.target_class_path
            });
            await loadJobs({ quiet: true });
          } catch (err) {
            submitting = false;
            showPortalToast(err?.message || "Failed launching SDLC build.", true);
            if (!destroyed) render();
          }
          return;
        }

        const row = target.closest(".sdlc-job-row");
        if (row) {
          const jid = row.dataset.jobId;
          if (jid) {
            selectSdlcJob(jid);
            render();
          }
        }
      };

      container.addEventListener("change", onChange);
      container.addEventListener("click", onClick);
      if (bus) {
        unsubs.push(bus.on("sdlc:updated", (ev) => {
          const evJid = String(ev?.job_id || "").trim().toUpperCase();
          const evSt = String(ev?.status || "").trim().toLowerCase();
          if (ev?.launch_pending && !pendingLaunch) {
            pendingLaunch = true;
            pendingBannerText = "Build launched — waiting for job registration...";
            pendingKnownJobIds = new Set(jobs.map(j => String(j?.job_id || "").trim()).filter(Boolean));
            pendingTargetClassPath = String(ev?.target_class_path || "");
            pendingStartedAt = Date.now();
            render();
            syncListPolling();
          }
          if (evJid && evSt) {
            const patch = {
              job_id: evJid,
              status: evSt,
              ...(ev.current_iteration !== undefined && ev.current_iteration !== "" ? { current_iteration: Number(ev.current_iteration) } : {}),
              ...(ev.max_iterations !== undefined && ev.max_iterations !== "" ? { max_iterations: Number(ev.max_iterations) } : {}),
              ...(ev.target_class_path ? { target_class_path: ev.target_class_path } : {}),
              ...(ev.approval_id ? { approval_id: ev.approval_id } : {}),
              ...(ev.promoted_workflow_class_path ? { promoted_class_path: ev.promoted_workflow_class_path } : {})
            };
            const existingIdx = jobs.findIndex(j => String(j?.job_id || "").trim().toUpperCase() === evJid);
            if (existingIdx >= 0) {
              jobs = jobs.map((j, idx) => (idx === existingIdx ? { ...j, ...patch } : j));
            } else {
              jobs = [{ title: ev.target_class_path || evJid, current_iteration: 0, max_iterations: Number(ev.max_iterations || 3), ...patch }, ...jobs];
            }
            if (
              pendingLaunch &&
              !pendingKnownJobIds.has(evJid) &&
              (!pendingTargetClassPath || !patch.target_class_path || patch.target_class_path === pendingTargetClassPath)
            ) {
              pendingLaunch = false;
              pendingBannerText = "";
              pendingTargetClassPath = "";
              pendingStartedAt = 0;
              selectSdlcJob(evJid);
            }
            syncListPolling();
            if (!showForm) render();
          }
          void loadJobs({ quiet: true });
        }));
        unsubs.push(bus.on("sdlc:selected", () => { if (!destroyed) render(); }));
        unsubs.push(bus.on("workflow:approvals:updated", () => void loadJobs({ quiet: true })));
        unsubs.push(bus.on("APPROVAL_RESOLVED", () => void loadJobs({ quiet: true })));
        unsubs.push(bus.on("ws:auth_ok", () => syncListPolling()));
        unsubs.push(bus.on("ws:resync_ok", () => syncListPolling()));
        unsubs.push(bus.on("identity:self:updated", () => void loadJobs()));
      }
      void loadJobs();

      _cleanup = () => {
        destroyed = true;
        stopListPolling();
        container.removeEventListener("change", onChange);
        container.removeEventListener("click", onClick);
        for (const u of unsubs) {
          if (typeof u === "function") u();
        }
        _cleanup = null;
      };
      return _cleanup;
    },
    unmount() {
      if (typeof _cleanup === "function") _cleanup();
    }
  };
}

export function createSdlcDetailModule({ client, bus }) {
  let _cleanup = null;
  return {
    title: "SDLC Job Inspector",
    mount(container) {
      if (typeof _cleanup === "function") _cleanup();
      let activeJobId = String(bus?.getState?.("activeSdlcJobId") || "");
      let jobData = null;
      let approvalData = null;
      let loading = false;
      let acting = false;
      let pollTimer = null;
      let pollMs = 0;
      let destroyed = false;
      const unsubs = [];

      function isAdmin() {
        return client?.role === "admin";
      }

      function stopPolling() {
        if (pollTimer !== null) {
          clearInterval(pollTimer);
          pollTimer = null;
          pollMs = 0;
        }
      }

      function syncPolling() {
        const st = String(jobData?.status || "").toLowerCase();
        if (!destroyed && activeJobId && SDLC_POLLING_STATUSES.has(st)) {
          const desiredMs = bus?.getState?.("wsConnected") === true ? 10000 : 1500;
          if (pollTimer !== null && pollMs !== desiredMs) {
            stopPolling();
          }
          if (pollTimer === null) {
            pollMs = desiredMs;
            pollTimer = setInterval(() => {
              void loadDetail(activeJobId, { quiet: true });
            }, desiredMs);
          }
        } else {
          stopPolling();
        }
      }

      async function loadDetail(jobId, opts = {}) {
        const key = String(jobId || "").trim().toUpperCase();
        if (!key || destroyed) return;
        activeJobId = key;
        if (!isAdmin()) {
          stopPolling();
          render();
          return;
        }
        if (!opts.quiet) {
          loading = true;
          render();
        }
        try {
          const resp = await client.call("sdlc/job/get", { job_id: key });
          const res = unwrapClientOrThrow(client, resp);
          const payload = res?.result || res || {};
          jobData = payload.job || null;
          approvalData = payload.approval || null;
          syncPolling();
        } catch (err) {
          stopPolling();
          if (!opts.quiet) showPortalToast(err?.message || `Failed loading ${key}`, true);
        } finally {
          loading = false;
          if (!destroyed) render();
        }
      }

      function render() {
        if (!container || destroyed) return;
        if (!isAdmin()) {
          container.innerHTML = `<div style="padding:16px;font-size:0.84rem;color:var(--muted);display:flex;align-items:center;gap:6px;">${iconSpanHtml("lock", { size: 14 })} SDLC Job Inspector is restricted to administrators.</div>`;
          hydrateSvgIcons(container);
          return;
        }
        if (!activeJobId) {
          container.innerHTML = `<div style="padding:18px;font-size:0.84rem;color:var(--muted);">Select an SDLC build job from the queue or click <strong>Build Workflow</strong> on a FEAT ticket.</div>`;
          return;
        }
        if (!jobData) {
          container.innerHTML = `<div style="padding:18px;font-size:0.84rem;color:var(--muted);">${loading ? `Loading ${escapeHtml(activeJobId)}...` : `Job ${escapeHtml(activeJobId)} not loaded.`}</div>`;
          return;
        }

        const j = jobData;
        const badge = formatSdlcStatusBadge(j.status);
        const verSummary = summarizeVerificationReport(j.verification_report);
        const history = Array.isArray(j.iteration_history) ? j.iteration_history : [];
        const apprId = String(approvalData?.approval_id || j.approval_id || "").trim();
        const apprStatus = String(approvalData?.status || "").toLowerCase();
        const apprRunId = String(approvalData?.run_id || j.build_run_id || "").trim();

        const approvalBannerHtml = String(j.status || "").toLowerCase() === "awaiting_approval" && apprId
          ? `
            <div style="padding:10px;border-radius:8px;border:1px solid var(--status-warn-border);background:var(--status-warn-bg);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <div style="font-size:0.78rem;">
                <strong>${iconSpanHtml("pause", { size: 12 })} Human Approval Required</strong> — Ticket <code>${escapeHtml(apprId)}</code> (${escapeHtml(apprStatus || "pending")}) will save <code>${escapeHtml(j.target_class_path || "")}</code> as an unlocked workflow (disabled by default via <code>sdlc.default_publish_enabled</code>) via <code>workflow.studio.save</code>.
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button id="sdlc-approve-btn" type="button" class="btn btn-sm" data-aid="${escapeHtml(apprId)}" data-rid="${escapeHtml(apprRunId)}" ${acting ? "disabled" : ""}>${iconSpanHtml("check", { size: 12 })} Approve &amp; Promote</button>
                <button id="sdlc-reject-btn" type="button" class="btn btn-sm btn-ghost" style="color:var(--status-danger);border-color:var(--status-danger-border);" data-aid="${escapeHtml(apprId)}" data-rid="${escapeHtml(apprRunId)}" ${acting ? "disabled" : ""}>${iconSpanHtml("x", { size: 12 })} Reject</button>
                <button id="sdlc-open-approvals-btn" type="button" class="btn btn-sm btn-ghost">${iconSpanHtml("shield-check", { size: 12 })} Approvals</button>
              </div>
            </div>
          `
          : "";

        const promotedHtml = j.promoted_class_path
          ? `
            <div style="padding:9px 10px;border-radius:8px;border:1px solid var(--status-success-border);background:var(--status-success-bg);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <span style="font-size:0.78rem;">${iconSpanHtml("check", { size: 12 })} Promoted unlocked workflow <code>${escapeHtml(j.promoted_class_path)}</code> (disabled by default via <code>sdlc.default_publish_enabled</code>) via Workflow Studio.</span>
              <button id="sdlc-open-studio-btn" type="button" class="btn btn-sm btn-ghost" data-cp="${escapeHtml(j.promoted_class_path)}">${iconSpanHtml("git-branch", { size: 12 })} Inspect in Workflow Studio</button>
            </div>
          `
          : "";

        const errHtml = j.error
          ? `<div style="padding:8px 10px;border-radius:6px;border:1px solid var(--status-danger-border);background:var(--status-danger-bg);font-size:0.78rem;color:var(--status-danger);">${escapeHtml(j.error)}</div>`
          : "";

        const pmSummary = j.pm_dossier_summary && typeof j.pm_dossier_summary === "object"
          ? j.pm_dossier_summary
          : (j.pm_selection && typeof j.pm_selection === "object" ? j.pm_selection : {});
        const pmWfs = Array.isArray(pmSummary.selected_workflows) ? pmSummary.selected_workflows : [];
        const pmEnts = Array.isArray(pmSummary.selected_entities) ? pmSummary.selected_entities : [];
        const pmSubs = Array.isArray(pmSummary.selected_substrates) ? pmSummary.selected_substrates : [];
        const pmNotes = String(pmSummary.research_notes || "").trim();
        const pmChars = Number(j.pm_dossier_chars || pmSummary.chars || 0);
        const pmPasses = Number(j.pm_research_count || 0);
        const renderTagBadges = (items, emptyText) => items.length
          ? items.map(v => `<code style="margin-right:4px;">${escapeHtml(String(v || ""))}</code>`).join("")
          : `<span style="color:var(--muted);">${escapeHtml(emptyText)}</span>`;
        const pmDossierHtml = (pmPasses > 0 || pmWfs.length || pmEnts.length || pmSubs.length || pmNotes)
          ? `
            <details style="border:1px solid var(--border);border-radius:6px;padding:8px;background:var(--bg-subtle);">
              <summary style="cursor:pointer;font-size:0.78rem;font-weight:600;">${iconSpanHtml("search", { size: 12 })} PM Research Dossier (Pass ${pmPasses || 1}${pmChars ? `, ${pmChars} chars` : ""})</summary>
              <div style="margin-top:6px;display:flex;flex-direction:column;gap:5px;font-size:0.75rem;">
                <div><strong>Workflow Exemplars:</strong> ${renderTagBadges(pmWfs, "none")}</div>
                <div><strong>Entities:</strong> ${renderTagBadges(pmEnts, "none")}</div>
                <div><strong>Substrates:</strong> ${renderTagBadges(pmSubs, "none")}</div>
                ${pmNotes ? `<div style="color:var(--muted);"><strong>Research Notes:</strong> ${escapeHtml(pmNotes)}</div>` : ""}
              </div>
            </details>
          `
          : "";

        const histHtml = history.length
          ? history.map(it => {
              const itErrs = Array.isArray(it.errors) ? it.errors : [];
              const errLines = itErrs.map(e => `<li><code>${escapeHtml(e.code || "ERR")}</code> ${e.step_id ? `[${escapeHtml(e.step_id)}] ` : ""}${escapeHtml(e.message || "")}</li>`).join("");
              const qaSkipped = it.tester_skipped === true || !it.verify_passed;
              const qaBadge = qaSkipped
                ? "Skipped"
                : (it.tester_approved ? "Approved" : "Not approved");
              const findingsList = !qaSkipped && Array.isArray(it.tester_findings)
                ? it.tester_findings.map(f => String(f || "").trim()).filter(Boolean)
                : [];
              const findingsHtml = findingsList.length
                ? `<ul style="margin:4px 0 0 18px;padding:0;font-size:0.74rem;color:var(--status-warn);">${findingsList.map(f => `<li>${escapeHtml(f)}</li>`).join("")}</ul>`
                : "";
              const qaFeedback = !qaSkipped ? String(it.tester_feedback || "").trim() : "";
              return `
                <div style="padding:8px 10px;border:1px solid var(--border);border-radius:6px;background:var(--bg-subtle);">
                  <div style="display:flex;justify-content:space-between;font-size:0.76rem;font-weight:700;">
                    <span>Iteration #${Number(it.iteration || 0)}</span>
                    <span>Verify: ${it.verify_passed ? "PASSED" : `${Number(it.error_count || itErrs.length)} error(s)`} | Smoke: <code>${escapeHtml(it.smoke_outcome || "n/a")}</code> | QA: ${qaBadge}</span>
                  </div>
                  ${errLines ? `<ul style="margin:6px 0 0 18px;padding:0;font-size:0.74rem;color:var(--status-danger);">${errLines}</ul>` : ""}
                  ${qaFeedback ? `<div style="margin-top:6px;font-size:0.76rem;color:var(--muted);">QA Feedback: ${escapeHtml(qaFeedback)}</div>` : ""}
                  ${findingsHtml}
                </div>
              `;
            }).join("")
          : `<div style="font-size:0.76rem;color:var(--muted);">No build iterations recorded yet.</div>`;

        container.innerHTML = `
          <div style="display:flex;flex-direction:column;gap:10px;padding:12px;overflow:auto;height:100%;box-sizing:border-box;">
            <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:-12px -12px 2px -12px;padding:9px 12px;">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span style="font-family:monospace;font-weight:700;font-size:0.95rem;">${escapeHtml(j.job_id || "")}</span>
                <span style="font-size:0.72rem;padding:2px 7px;border-radius:999px;border:1px solid ${escapeHtml(badge.color)};color:${escapeHtml(badge.color)};">${escapeHtml(badge.label)}</span>
                <code style="font-size:0.75rem;">${escapeHtml(j.target_class_path || "")}</code>
                <span style="font-size:0.72rem;color:var(--muted);">Iter ${Number(j.current_iteration || 0)}/${Number(j.max_iterations || 0)}</span>
              </div>
              <div style="display:flex;gap:6px;">
                ${j.source_ticket_id ? `<button id="sdlc-open-ticket-btn" type="button" class="btn btn-sm btn-ghost" data-ticket="${escapeHtml(j.source_ticket_id)}">${iconSpanHtml("check-square", { size: 12 })} ${escapeHtml(j.source_ticket_id)}</button>` : ""}
                <button id="sdlc-detail-refresh-btn" type="button" class="btn btn-sm btn-ghost">${iconSpanHtml("refresh-cw", { size: 12 })} Refresh</button>
              </div>
            </div>

            <h3 style="margin:0;font-size:0.98rem;">${escapeHtml(j.title || "")}</h3>
            <div style="font-size:0.74rem;color:var(--muted);">
              Profiles: PM=<code>${escapeHtml(j.pm_profile || "")}</code> | Architect=<code>${escapeHtml(j.architect_profile || "")}</code> | Developer=<code>${escapeHtml(j.developer_profile || "")}</code> | Tester=<code>${escapeHtml(j.tester_profile || "")}</code> | Verifier: ${verSummary.passed ? "PASSED" : `FAILED (${verSummary.errorCount})`} (SQL prepared: ${verSummary.sqlPrepared}, refs: ${verSummary.refsChecked})
            </div>

            ${approvalBannerHtml}
            ${promotedHtml}
            ${errHtml}

            <details style="border:1px solid var(--border);border-radius:6px;padding:8px;background:var(--bg-subtle);">
              <summary style="cursor:pointer;font-size:0.78rem;font-weight:600;">${iconSpanHtml("file-text", { size: 12 })} Specification</summary>
              <div style="margin-top:6px;font-size:0.78rem;">${renderSafeMarkdownHtml(j.specification || "")}</div>
            </details>

            ${pmDossierHtml}

            <details style="border:1px solid var(--border);border-radius:6px;padding:8px;background:var(--bg-subtle);">
              <summary style="cursor:pointer;font-size:0.78rem;font-weight:600;">${iconSpanHtml("layers", { size: 12 })} Architecture Plan</summary>
              <pre style="margin:6px 0 0;padding:8px;border-radius:5px;background:var(--bg-code);color:var(--code-text);border:1px solid var(--border);font-size:0.72rem;white-space:pre-wrap;word-break:break-word;max-height:220px;overflow:auto;">${escapeHtml(JSON.stringify(j.architecture_spec || {}, null, 2))}</pre>
            </details>

            <div style="display:flex;flex-direction:column;gap:6px;">
              <div style="font-size:0.8rem;font-weight:700;display:flex;align-items:center;gap:6px;">${iconSpanHtml("activity", { size: 13 })} Iteration Timeline</div>
              ${histHtml}
            </div>

            <details style="border:1px solid var(--border);border-radius:6px;padding:8px;background:var(--bg-subtle);">
              <summary style="cursor:pointer;font-size:0.78rem;font-weight:600;">${iconSpanHtml("code", { size: 12 })} Latest Candidate Workflow Draft JSON</summary>
              <pre style="margin:6px 0 0;padding:8px;border-radius:5px;background:var(--bg-code);color:var(--code-text);border:1px solid var(--border);font-size:0.72rem;white-space:pre-wrap;word-break:break-word;max-height:260px;overflow:auto;">${escapeHtml(JSON.stringify(j.latest_draft || {}, null, 2))}</pre>
            </details>
          </div>
        `;
        hydrateSvgIcons(container);
      }

      async function resolveGate(decision, aid, rid) {
        if (!aid || !rid) return;
        acting = true;
        render();
        try {
          const resp = await client.call("workflow/public/resolve_approval", {
            approval_id: aid,
            run_id: rid,
            decision
          });
          unwrapClientOrThrow(client, resp);
          bus?.emit?.("workflow:approvals:updated", { approval_id: aid, run_id: rid, decision });
          bus?.emit?.("sdlc:updated", { job_id: activeJobId });
          showPortalToast(`SDLC Approval ${aid}: ${decision.toUpperCase()}`);
          await loadDetail(activeJobId, { quiet: true });
        } catch (err) {
          showPortalToast(err?.message || "Failed resolving SDLC approval gate.", true);
        } finally {
          acting = false;
          if (!destroyed) render();
        }
      }

      const onClick = (e) => {
        const t = e.target;
        if (!t) return;
        if (t.closest("#sdlc-detail-refresh-btn")) {
          void loadDetail(activeJobId);
          return;
        }
        const ticketBtn = t.closest("#sdlc-open-ticket-btn");
        if (ticketBtn) {
          const tk = ticketBtn.dataset.ticket;
          if (tk) bus?.openTrackerTicket?.(tk);
          return;
        }
        if (t.closest("#sdlc-open-approvals-btn")) {
          bus?.switchToModuleTab?.("ui.workflow.approvals", "sdlc_builder");
          return;
        }
        const studioBtn = t.closest("#sdlc-open-studio-btn");
        if (studioBtn) {
          const cp = String(studioBtn.dataset.cp || jobData?.promoted_class_path || "").trim();
          if (cp) bus?.setState?.("pendingWorkflowSelect", cp);
          bus?.switchToModuleTab?.("ui.workflow.directory", "workflow_studio");
          bus?.emit?.("workflow:catalog:refresh");
          return;
        }
        const appBtn = t.closest("#sdlc-approve-btn");
        if (appBtn) {
          void resolveGate("approved", appBtn.dataset.aid, appBtn.dataset.rid);
          return;
        }
        const rejBtn = t.closest("#sdlc-reject-btn");
        if (rejBtn) {
          void resolveGate("rejected", rejBtn.dataset.aid, rejBtn.dataset.rid);
        }
      };

      container.addEventListener("click", onClick);
      if (bus) {
        unsubs.push(bus.on("sdlc:selected", (ev) => {
          if (ev?.job_id) void loadDetail(ev.job_id);
        }));
        unsubs.push(bus.on("sdlc:updated", (ev) => {
          const evJid = String(ev?.job_id || "").trim().toUpperCase();
          const jid = evJid || activeJobId;
          if (jid && jid === activeJobId) {
            if (jobData && ev?.status) {
              jobData = {
                ...jobData,
                status: String(ev.status).trim().toLowerCase(),
                ...(ev.current_iteration !== undefined && ev.current_iteration !== "" ? { current_iteration: Number(ev.current_iteration) } : {}),
                ...(ev.approval_id ? { approval_id: ev.approval_id } : {}),
                ...(ev.promoted_workflow_class_path ? { promoted_class_path: ev.promoted_workflow_class_path } : {})
              };
              syncPolling();
              if (!destroyed) render();
            }
            void loadDetail(jid, { quiet: true });
          }
        }));
        unsubs.push(bus.on("workflow:approvals:updated", () => {
          if (activeJobId) void loadDetail(activeJobId, { quiet: true });
        }));
        unsubs.push(bus.on("APPROVAL_RESOLVED", () => {
          if (activeJobId) void loadDetail(activeJobId, { quiet: true });
        }));
        unsubs.push(bus.on("ws:auth_ok", () => syncPolling()));
        unsubs.push(bus.on("ws:resync_ok", () => syncPolling()));
        unsubs.push(bus.on("identity:self:updated", () => {
          if (activeJobId) void loadDetail(activeJobId, { quiet: true });
          else render();
        }));
      }

      if (activeJobId) void loadDetail(activeJobId);
      else render();

      _cleanup = () => {
        destroyed = true;
        stopPolling();
        container.removeEventListener("click", onClick);
        for (const u of unsubs) {
          if (typeof u === "function") u();
        }
        _cleanup = null;
      };
      return _cleanup;
    },
    unmount() {
      if (typeof _cleanup === "function") _cleanup();
    }
  };
}
