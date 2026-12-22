// SPDX-License-Identifier: Apache-2.0
// Group D Modules — System Operations, Dynamic Flock-V Topology & System Log Stream:
// 1. ui.system.hypervisor     (flock.hypervisor_monitor) — Fixes Tracker ID #8 (Interactive Container Control + Telemetry)
// 2. ui.system.topology_rings (flock.topology_rings)     — Fixes Tracker ID #9 (Dynamic Profile-Bound Worker Satellites, Pan/Zoom & Accurate Traffic)
// 3. ui.system.logs           (flock.system_logs)        — System Log Stream + Scroll Preservation

import {
  escapeHtml,
  formatDateTime,
  sanitizeCssColor,
  showPortalToast,
  unwrapClientOrThrow
} from "../crypto_edge.js?v=1796500054";
import { uiConfirm, uiToast } from "../ui_chrome.js?v=1796500054";
import { iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500054";
import {
  buildVirtualEngineSatellites,
  buildVirtualProfileSatellites,
  classifyTopologyContainers,
  computeSwimlaneTopologyLayout,
  containerName,
  formatGatewayPortsLabel,
  hypervisorCategoryFor,
  isCloudCognitiveProfile,
  isTopologyWorkerActive,
  resolveInstancePrefix
} from "./topology_classify.js?v=1796500054";

function readCssToken(name, fallbackHex) {
  try {
    if (typeof document !== "undefined" && typeof getComputedStyle === "function" && document.documentElement) {
      const val = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
      if (val) return val;
    }
  } catch { /* fallback in SSR / headless mocks */ }
  return fallbackHex;
}

function extractContainersList(raw) {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw;
  if (Array.isArray(raw.containers)) return raw.containers;
  if (raw.containers && typeof raw.containers === "object") {
    const nested = extractContainersList(raw.containers);
    if (nested.length > 0) return nested;
  }
  if (Array.isArray(raw.data)) return raw.data;
  if (raw.data && typeof raw.data === "object") {
    const nested = extractContainersList(raw.data);
    if (nested.length > 0) return nested;
  }
  if (typeof raw === "object") {
    const vals = Object.values(raw).filter(
      v => v && typeof v === "object" && !Array.isArray(v) && (v.name || v.id || v.Names || v.image)
    );
    if (vals.length > 0) return vals;
  }
  return [];
}

function extractTelemetryObj(raw) {
  if (!raw) return {};
  if (raw.data && typeof raw.data === "object" && !Array.isArray(raw.data)) return raw.data;
  return typeof raw === "object" ? raw : {};
}

const WORKER_PALETTE = ["#ef4444", "#f97316", "#a855f7", "#ec4899", "#eab308", "#14b8a6"];

// Workflows that actually invoke the inference / embedding engines (excludes DB-only UI read workflows like room.public.list)
const INFERENCE_CLASS_PATHS = new Set([
  "cognition.core.turn",
  "cognition.core.tool_loop",
  "room.orchestration.turn",
  "cognition.context.sift",
  "room.context.sift",
  "system.diagnostics.inference_smoke"
]);

// ─── 1. CONTAINER & HOST CONTROL (ui.system.hypervisor — Fixes Tracker ID #8) ─
export function createHypervisorMonitorModule({ client, bus }) {
  let container = null;
  let containers = [];
  let telemetry = {};
  let selectedContainerName = null;
  let filterText = "";
  let statusFilter = "all";
  let busyOp = false;
  let savedScrollTop = 0;
  let lastSpawnNotice = null;

  async function loadStatus() {
    if (!container) return;
    const scrollEl = container.querySelector("#hv-scroll-root");
    if (scrollEl) savedScrollTop = scrollEl.scrollTop;

    const resp = await client.call("system/hypervisor/status", {});
    const data = client.unwrapResult(resp) || {};
    containers = extractContainersList(data.containers);
    telemetry = extractTelemetryObj(data.telemetry);
    if (selectedContainerName && !containers.some(c => (c.name || c.Names?.[0] || "").replace(/^\//, "") === selectedContainerName)) {
      selectedContainerName = null;
    }
    if (!selectedContainerName && containers.length > 0) {
      selectedContainerName = (containers[0].name || containers[0].Names?.[0] || "").replace(/^\//, "");
    }
    render();
  }

  async function runLifecycleOp(operation, name, extra = {}) {
    if (busyOp) return;
    const instPrefix = resolveInstancePrefix(client.instance);
    if (operation === "destroy" && !(await uiConfirm({
      title: "Destroy Container",
      message: `Destroy container "${name}" permanently?`,
      confirmLabel: "Destroy",
      danger: true
    }))) return;
    if (operation === "stop" && name === `${instPrefix}wan_portal` && !(await uiConfirm({
      title: "Stop Portal Container",
      message: `Stopping "${name}" will disconnect your public edge session. Continue?`,
      confirmLabel: "Stop Container",
      danger: true
    }))) return;

    busyOp = true;
    render();
    try {
      const resp = await client.call("system/hypervisor/control", {
        operation,
        name,
        ...extra
      });
      const out = unwrapClientOrThrow(client, resp);
      if (operation === "spawn") {
        const ss = out?.spawn_status && typeof out.spawn_status === "object" ? out.spawn_status : null;
        const targetName = (ss && ss.name) || out?.name || name;
        if (targetName) selectedContainerName = targetName;
        if (ss && ss.running === false) {
          if (statusFilter === "running") statusFilter = "all";
          const codeTxt = ss.exit_code !== null && ss.exit_code !== undefined ? `exit code ${ss.exit_code}` : "exited";
          const errTxt = ss.error ? ` — ${ss.error}` : "";
          lastSpawnNotice = {
            tone: "warn",
            text: `Container "${targetName}" started and exited immediately (${ss.state || "exited"}, ${codeTxt}${errTxt}). Inspect it under Stopped or check its command/entrypoint.`
          };
        } else {
          lastSpawnNotice = {
            tone: "ok",
            text: `Container "${targetName}" spawned and running.`
          };
        }
      } else {
        showPortalToast(`Container '${name}': ${operation} completed.`);
      }
    } catch (err) {
      showPortalToast(err?.message || `Operation "${operation}" failed on ${name}`, true);
    } finally {
      busyOp = false;
      await loadStatus();
    }
  }

  async function openSpawnModal() {
    const instPrefix = resolveInstancePrefix(client.instance);
    const modal = document.createElement("div");
    modal.className = "modal-backdrop";
    modal.style.display = "flex";
    modal.innerHTML = `
      <div class="modal" style="width:460px;">
        <div style="font-weight:700;font-size:0.92rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("sliders", { size: 15 })} Spawn Managed Container</div>
        <div>
          <label>Optional Catalog Preset (<span style="font-family:monospace;font-size:0.7rem;">worker / substrate / engine</span>)</label>
          <select id="sp-preset">
            <option value="">-- Custom Container Specification --</option>
          </select>
        </div>
        <div>
          <label>Container Name (Required)</label>
          <input id="sp-name" type="text" placeholder="e.g. ${escapeHtml(instPrefix)}worker_sandbox" style="font-family:monospace;" />
        </div>
        <div>
          <label>Container Image (Required)</label>
          <input id="sp-image" type="text" placeholder="e.g. alpine:latest" style="font-family:monospace;" />
        </div>
        <div>
          <label>Container Network (Required)</label>
          <input id="sp-net" type="text" value="${escapeHtml(instPrefix)}net" style="font-family:monospace;" />
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:6px;">
          <button id="sp-cancel" class="btn btn-sm btn-ghost" type="button">Cancel</button>
          <button id="sp-go" class="btn btn-sm" type="button" style="display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("plus", { size: 12 })} Spawn Container</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);
    hydrateSvgIcons(modal);

    const presetSel = modal.querySelector("#sp-preset");
    const nameEl = modal.querySelector("#sp-name");
    const imageEl = modal.querySelector("#sp-image");
    const presets = [];
    try {
      const qResp = await client.call("system/graph/query", { limit: 100 });
      const qData = client.unwrapResult(qResp) || {};
      const nodes = Array.isArray(qData.nodes) ? qData.nodes : [];
      for (const n of nodes) {
        if (n.kind === "worker" || n.kind === "substrate" || n.parent_class_path === "gameserver.engine") {
          const img = n.data?.runtime?.image || n.data?.image || "";
          const cname = n.data?.container_suffix || n.data?.container || "";
          if (img) {
            presets.push({
              class_path: n.class_path,
              label: `${n.title || n.class_path} (${img})`,
              image: img,
              name: cname ? `${instPrefix}${cname}` : ""
            });
          }
        }
      }
      if (presets.length) {
        presetSel.innerHTML = `<option value="">-- Custom Container Specification --</option>` + presets.map(p =>
          `<option value="${escapeHtml(p.class_path)}">${escapeHtml(p.label)}</option>`
        ).join("");
      }
    } catch (_) {}

    presetSel.addEventListener("change", () => {
      const p = presets.find(x => x.class_path === presetSel.value);
      if (p) {
        if (p.name && !nameEl.value.trim()) nameEl.value = p.name;
        imageEl.value = p.image;
      }
    });

    modal.querySelector("#sp-cancel").addEventListener("click", () => modal.remove());
    modal.querySelector("#sp-go").addEventListener("click", async () => {
      const name = nameEl.value.trim();
      const image = imageEl.value.trim();
      const network = modal.querySelector("#sp-net").value.trim();
      const worker_class_path = presetSel.value.trim();
      if (!name || !image || !network) {
        uiToast("Container Name, Image and Container Network are required.", "error");
        return;
      }
      modal.remove();
      await runLifecycleOp("spawn", name, {
        image,
        network,
        ...(worker_class_path ? { worker_class_path } : {})
      });
    });
  }

  function normalizeContainer(c) {
    const name = String(c.name || (Array.isArray(c.Names) ? c.Names[0] : "") || c.id || "unknown").replace(/^\//, "");
    const rawState = String(c.state || c.State || c.status || c.Status || "unknown").toLowerCase();
    const isRunning = rawState === "running" || rawState === "restarting" || rawState.startsWith("up");
    const image = String(c.image || c.Image || "unknown");
    const statusText = String(c.status_detail || c.Status || c.status || c.state || "unknown");
    const idShort = String(c.id || c.Id || "").slice(0, 12);
    const ports = c.ports || c.Ports || [];
    const exitCode = (c.exit_code !== undefined && c.exit_code !== null) ? c.exit_code : null;
    const finishedAt = c.finished_at || null;
    const stateError = c.error || "";
    const category = hypervisorCategoryFor(name, resolveInstancePrefix(client.instance));
    return { name, rawState, isRunning, image, statusText, idShort, ports, exitCode, finishedAt, stateError, category, raw: c };
  }

  function render() {
    if (!container) return;
    const prevScroll = container.querySelector("#hv-scroll-root");
    if (prevScroll) savedScrollTop = prevScroll.scrollTop;

    if (!client.instance) {
      container.innerHTML = `<div style="padding:14px;color:var(--status-danger);background:var(--status-danger-bg);font-size:0.76rem;border:1px solid var(--status-danger-border);border-radius:8px;margin:10px;display:flex;align-items:flex-start;gap:7px;">${iconSpanHtml("alert-triangle", { size: 14 })}<span>Instance root unresolved: <code>system.public.bootstrap_workspace</code> did not return <code>instance</code> (catalog_nodes kind = 'instance'). Container ownership cannot be determined, so no containers are shown.</span></div>`;
      hydrateSvgIcons(container);
      return;
    }
    const normList = containers.map(normalizeContainer);
    const runningCount = normList.filter(c => c.isRunning).length;
    const filtered = normList.filter(c => {
      if (statusFilter === "running" && !c.isRunning) return false;
      if (statusFilter === "stopped" && c.isRunning) return false;
      if (!filterText) return true;
      const q = filterText.toLowerCase();
      return c.name.toLowerCase().includes(q) || c.image.toLowerCase().includes(q) || c.category.toLowerCase().includes(q);
    });

    const selected = normList.find(c => c.name === selectedContainerName) || filtered[0] || null;
    const cpuPct = telemetry.cpu_percent ?? telemetry.cpu_usage ?? "—";
    const memPct = telemetry.memory_percent ?? telemetry.ram_percent ?? "—";
    const loadAvg = Array.isArray(telemetry.load_avg)
      ? telemetry.load_avg.map(n => Number(n).toFixed(2)).join(" / ")
      : (telemetry.load_1m !== undefined ? `${telemetry.load_1m} / ${telemetry.load_5m || 0}` : (telemetry.cpu_count ? `${telemetry.cpu_count} vCPU Cores` : "—"));

    const cardsHtml = filtered.map(c => {
      const isSel = selected && selected.name === c.name;
      const dotColor = c.isRunning ? "var(--status-success)" : "var(--status-danger)";
      const badgeBg = c.isRunning ? "var(--status-success-bg)" : "var(--status-danger-bg)";
      return `
        <div class="hv-card" data-cname="${escapeHtml(c.name)}" style="cursor:pointer;padding:10px 12px;border-radius:9px;background:${isSel ? "var(--accent-soft)" : "var(--bg-card)"};border:1px solid ${isSel ? "var(--accent-border)" : "var(--border)"};display:flex;flex-direction:column;gap:5px;transition:all 0.12s;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <div style="display:flex;align-items:center;gap:7px;min-width:0;">
              <span style="width:9px;height:9px;border-radius:50%;background:${dotColor};flex-shrink:0;"></span>
              <span style="font-weight:700;font-size:0.81rem;font-family:monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(c.name)}</span>
            </div>
            <span style="font-size:0.65rem;padding:1px 6px;border-radius:999px;background:${badgeBg};color:${dotColor};font-family:monospace;font-weight:700;flex-shrink:0;">
              ${c.isRunning ? "RUNNING" : "STOPPED"}
            </span>
          </div>
          <div style="font-size:0.7rem;color:var(--accent-text);font-family:monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
            ${escapeHtml(c.image)}
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.67rem;color:var(--muted);">
            <span>${escapeHtml(c.category)}</span>
            <span style="font-family:monospace;">${escapeHtml(c.statusText)}</span>
          </div>
        </div>
      `;
    }).join("");

    const inspectorHtml = selected ? `
      <div style="padding:12px;background:var(--bg-card);border:1px solid var(--border);border-radius:10px;display:flex;flex-direction:column;gap:10px;">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:8px;">
          <div>
            <div style="display:flex;align-items:center;gap:8px;">
              <span style="font-size:0.95rem;font-weight:800;font-family:monospace;color:var(--accent-text);">${escapeHtml(selected.name)}</span>
              <span style="font-size:0.68rem;padding:2px 8px;border-radius:999px;background:${selected.isRunning ? "var(--status-success-bg)" : "var(--status-danger-bg)"};color:${selected.isRunning ? "var(--status-success)" : "var(--status-danger)"};border:1px solid ${selected.isRunning ? "var(--status-success-border)" : "var(--status-danger-border)"};font-weight:700;">
                ${selected.isRunning ? "● ONLINE" : "○ OFFLINE"}
              </span>
            </div>
            <div style="font-size:0.72rem;color:var(--muted);font-family:monospace;margin-top:2px;">
              id: ${escapeHtml(selected.idShort || "n/a")} • image: ${escapeHtml(selected.image)} • role: ${escapeHtml(selected.category)}
            </div>
          </div>
          ${client.role === "admin" ? `
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              ${!selected.isRunning ? `
                <button type="button" class="btn btn-sm btn-ok hv-op-btn" data-op="start" data-target="${escapeHtml(selected.name)}" ${busyOp ? "disabled" : ""} style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("play", { size: 11 })} Start</button>
              ` : `
                <button type="button" class="btn btn-sm btn-ghost hv-op-btn" data-op="stop" data-target="${escapeHtml(selected.name)}" ${busyOp ? "disabled" : ""} style="border-color:var(--status-warn-border);color:var(--status-warn);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("square", { size: 11 })} Stop</button>
              `}
              <button type="button" class="btn btn-sm btn-ghost hv-op-btn" data-op="restart" data-target="${escapeHtml(selected.name)}" ${busyOp ? "disabled" : ""} style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("refresh-cw", { size: 11 })} Restart</button>
              <button type="button" class="btn btn-sm btn-ghost hv-op-btn" data-op="destroy" data-target="${escapeHtml(selected.name)}" ${busyOp ? "disabled" : ""} style="border-color:var(--status-danger-border);color:var(--status-danger);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("trash", { size: 11 })} Destroy</button>
            </div>
          ` : ""}
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;font-size:0.73rem;min-width:0;">
          <div style="padding:7px 9px;background:var(--bg-panel);border-radius:6px;border:1px solid var(--border);min-width:0;">
            <div style="color:var(--muted);font-size:0.66rem;">STATUS DETAIL</div>
            <div style="font-family:monospace;margin-top:2px;word-break:break-word;overflow-wrap:anywhere;">${escapeHtml(selected.statusText)}</div>
          </div>
          ${!selected.isRunning ? (() => {
            const exitPart = selected.exitCode !== null ? `Exit ${selected.exitCode}` : selected.rawState;
            const finPart = selected.finishedAt ? formatDateTime(selected.finishedAt) : "";
            const exitFinishedText = [exitPart, finPart, selected.stateError].filter(Boolean).join(" • ");
            return `
            <div style="padding:7px 9px;background:var(--bg-panel);border-radius:6px;border:1px solid var(--border);min-width:0;">
              <div style="color:var(--muted);font-size:0.66rem;">EXIT / FINISHED</div>
              <div style="font-family:monospace;margin-top:2px;word-break:break-word;overflow-wrap:anywhere;">${escapeHtml(exitFinishedText)}</div>
            </div>
          `;
          })() : ""}
          <div style="padding:7px 9px;background:var(--bg-panel);border-radius:6px;border:1px solid var(--border);min-width:0;">
            <div style="color:var(--muted);font-size:0.66rem;">PORTS / ENDPOINTS</div>
            <div style="font-family:monospace;margin-top:2px;word-break:break-word;overflow-wrap:anywhere;">${escapeHtml(typeof selected.ports === "string" ? selected.ports : JSON.stringify(selected.ports || []))}</div>
          </div>
        </div>
      </div>
    ` : "";

    const noticeHtml = lastSpawnNotice ? `
      <div id="hv-spawn-notice" style="padding:8px 11px;border-radius:8px;display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:0.75rem;${lastSpawnNotice.tone === "warn" ? "background:var(--status-warn-bg);border:1px solid var(--status-warn-border);color:var(--status-warn);" : "background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);"}">
        <span style="display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml(lastSpawnNotice.tone === "warn" ? "alert-triangle" : "check", { size: 13 })} ${escapeHtml(lastSpawnNotice.text)}</span>
        <button id="hv-dismiss-notice" type="button" class="btn btn-xs btn-ghost" style="padding:1px 6px;display:inline-flex;align-items:center;">${iconSpanHtml("x", { size: 11 })}</button>
      </div>
    ` : "";

    container.innerHTML = `
      <div id="hv-scroll-root" style="display:flex;flex-direction:column;height:100%;width:100%;min-width:0;box-sizing:border-box;padding:0;gap:0;overflow-y:auto;">
        <div class="flock-page-toolbar" style="flex-direction:column;align-items:stretch;gap:8px;">
          <div class="flock-ws-only-hdr" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
            <div>
              <div style="font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("server", { size: 15 })} Hypervisor Container & Host Control</div>
              <div style="font-size:0.71rem;color:var(--muted);">Click any container node to manage lifecycle (Start / Stop / Restart / Destroy)</div>
            </div>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;">
              <button type="button" class="btn btn-sm ${statusFilter === "all" ? "" : "btn-ghost"}" data-sfilter="all">All (${normList.length})</button>
              <button type="button" class="btn btn-sm ${statusFilter === "running" ? "" : "btn-ghost"}" data-sfilter="running">Running (${runningCount})</button>
              <button type="button" class="btn btn-sm ${statusFilter === "stopped" ? "" : "btn-ghost"}" data-sfilter="stopped">Stopped (${normList.length - runningCount})</button>
            </div>
            <input id="hv-filter" type="text" value="${escapeHtml(filterText)}" placeholder="Search container name, image, role..." style="flex:1;min-width:160px;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:5px 9px;border-radius:6px;font-size:0.76rem;box-sizing:border-box;" />
            <div style="display:flex;gap:6px;align-items:center;flex-shrink:0;">
              ${client.role === "admin" ? `<button id="hv-spawn-btn" class="btn btn-sm" type="button" style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${iconSpanHtml("plus", { size: 12 })} Spawn Container</button>` : ""}
              <button id="hv-refresh-btn" class="btn btn-sm btn-ghost" type="button" style="display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${iconSpanHtml("refresh-cw", { size: 12 })} Refresh</button>
            </div>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:10px;padding:10px 12px;flex:1 1 auto;min-height:0;">

        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;min-width:0;">
          <div style="padding:8px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;">
            <div style="font-size:0.66rem;color:var(--muted);">ACTIVE CONTAINERS</div>
            <div style="font-size:0.95rem;font-weight:800;color:var(--status-success);font-family:monospace;">${runningCount} / ${normList.length}</div>
          </div>
          <div style="padding:8px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;">
            <div style="font-size:0.66rem;color:var(--muted);">HOST CPU</div>
            <div style="font-size:0.95rem;font-weight:800;color:var(--status-info);font-family:monospace;">${escapeHtml(String(cpuPct))}${typeof cpuPct === "number" ? "%" : ""}</div>
          </div>
          <div style="padding:8px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;">
            <div style="font-size:0.66rem;color:var(--muted);">HOST MEMORY</div>
            <div style="font-size:0.95rem;font-weight:800;color:var(--status-purple);font-family:monospace;">${escapeHtml(String(memPct))}${typeof memPct === "number" ? "%" : ""}</div>
          </div>
          <div style="padding:8px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;">
            <div style="font-size:0.66rem;color:var(--muted);">HOST CORES / LOAD</div>
            <div style="font-size:0.84rem;font-weight:700;color:var(--text);font-family:monospace;">${escapeHtml(String(loadAvg))}</div>
          </div>
        </div>

        ${noticeHtml}

        ${inspectorHtml}

        <div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(235px,1fr));gap:8px;">
          ${cardsHtml || `<div style="padding:14px;color:var(--muted);font-size:0.78rem;">No containers match current filter.</div>`}
        </div>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    const nextScroll = container.querySelector("#hv-scroll-root");
    if (nextScroll) nextScroll.scrollTop = savedScrollTop;

    container.querySelector("#hv-dismiss-notice")?.addEventListener("click", () => {
      lastSpawnNotice = null;
      render();
    });

    container.querySelector("#hv-refresh-btn").addEventListener("click", loadStatus);
    const spawnBtn = container.querySelector("#hv-spawn-btn");
    if (spawnBtn) spawnBtn.addEventListener("click", openSpawnModal);

    container.querySelectorAll("[data-sfilter]").forEach(btn => {
      btn.addEventListener("click", () => {
        statusFilter = btn.dataset.sfilter;
        render();
      });
    });

    const fInp = container.querySelector("#hv-filter");
    fInp.addEventListener("input", () => {
      filterText = fInp.value;
      render();
      const next = container.querySelector("#hv-filter");
      if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
    });

    container.querySelectorAll(".hv-card").forEach(card => {
      card.addEventListener("click", () => {
        selectedContainerName = card.dataset.cname;
        render();
      });
    });

    container.querySelectorAll(".hv-op-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        runLifecycleOp(btn.dataset.op, btn.dataset.target);
      });
    });
  }

  return {
    mount(el) {
      container = el;
      loadStatus();
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 2. FLOCK-V TOPOLOGY + DYNAMIC PROFILE-BOUND SATELLITES (ui.system.topology_rings) ─
export function createTopologyRingsModule({ client, bus }) {
  let container = null;
  let snapshot = { instance: null, containers: [], engines: [], profiles: [], kpi: {}, traffic: [], recent_flows: [] };
  let instPrefix = null;      // Resolved from snapshot.instance (catalog_nodes kind = 'instance'); never guessed
  let instanceError = null;
  let selectedNodeId = "sub_workflow";
  let baselineWindow = "15m";
  let colorMode = "target"; // "target" | "domain"
  let showWorkers = true;
  let showIngress = true;
  let showInactive = false;
  let hiddenInactiveCount = 0;

  let zoom = 1.0;
  let panX = 0;
  let panY = 0;
  let isPanning = false;
  let panStartX = 0;
  let panStartY = 0;

  let particles = [];
  let nodePositions = new Map();
  let edgeCurveMap = new Map();
  let dynamicTargetLegend = [];
  let defaultLlmWorkerId = null;
  let embedWorkerId = null;
  let animFrame = null;
  let pollTimer = null;
  let inFlight = false;
  let shellMounted = false;
  let unsubTheme = null;
  let userAdjustedViewport = false;
  let resizeObs = null;
  let windowResizeHandler = null;
  let windowMouseMoveHandler = null;
  let windowMouseUpHandler = null;

  function getDomainRecord(slug) {
    const clean = String(slug || "").replace(/^substrate\./, "").replace(/^surface\./, "").split(".")[0].toLowerCase();
    if (Array.isArray(snapshot.domains)) {
      const found = snapshot.domains.find(d => d.domain === clean || d.domain === slug);
      if (found) return found;
    }
    if (client && typeof client.getDomainMeta === "function") {
      return client.getDomainMeta(clean);
    }
    return null;
  }

  function domIcon(slug) {
    const rec = getDomainRecord(slug);
    return (rec && rec.icon) ? rec.icon : "⚙️";
  }

  function domColor(slug) {
    const rec = getDomainRecord(slug);
    return sanitizeCssColor(rec && rec.color, "#64748b");
  }

  // Guard 2: Two-pass lookup on snapshot.substrates to prevent domain collisions
  // (e.g. substrate.database and substrate.postgres both share domain = 'database')
  function getSubstrateRecord(slug) {
    if (!Array.isArray(snapshot.substrates)) return null;
    const clean = String(slug || "").toLowerCase().trim();
    // Pass 1: exact class_path or node_id match
    const p1 = snapshot.substrates.find(s => {
      const cp = String(s.class_path || "").toLowerCase();
      const nid = String(s.node_id || "").toLowerCase();
      return cp === `substrate.${clean}` ||
             cp === `system.${clean}` ||
             cp === clean ||
             nid === `sub_${clean}` ||
             nid === `cls_system_${clean}`;
    });
    if (p1) return p1;
    // Pass 2: fallback match on substrate slug or domain
    return snapshot.substrates.find(s => {
      const sub = String(s.substrate || s.domain || "").toLowerCase();
      return sub === clean;
    }) || null;
  }

  function subIcon(slug) {
    const rec = getSubstrateRecord(slug);
    return (rec && rec.icon) ? rec.icon : "⚙️";
  }

  function subColor(slug) {
    const rec = getSubstrateRecord(slug);
    return sanitizeCssColor(rec && rec.color, "#38bdf8");
  }

  function hasSubstrateDaemon(slug) {
    if (!Array.isArray(snapshot.substrates)) return false;
    const clean = String(slug || "").toLowerCase();
    return snapshot.substrates.some(s => s.domain === clean || s.class_path === `substrate.${clean}` || s.node_id === `sub_${clean}`);
  }

  function getCoreSubstrateSpecs() {
    return [
      { id: "sub_hypervisor", slug: "hypervisor", label: "hypervisor", title: "Core Container & Host Lifecycle",      icon: subIcon("hypervisor"), echelon: 0, tierNumber: 2, container: `${instPrefix}hypervisor`, color: subColor("hypervisor") },
      { id: "sub_ekv",        slug: "ekv",        label: "ekv (bus)",  title: "Core Ephemeral State & Pub/Sub Bus",   icon: subIcon("ekv"),        echelon: 0, tierNumber: 2, container: `${instPrefix}ekv`,        color: subColor("ekv") },
      { id: "sub_workflow",   slug: "workflow",   label: "workflow",   title: "Core DCG Orchestration & HITL Engine", icon: subIcon("workflow"),   echelon: 0, tierNumber: 2, container: `${instPrefix}workflow`,   color: subColor("workflow") },
      { id: "sub_database",   slug: "database",   label: "database",   title: "Core Datastore & Persistence Router",  icon: subIcon("database"),   echelon: 0, tierNumber: 2, container: `${instPrefix}database`,   color: subColor("database") },
      { id: "sub_inference",  slug: "inference",  label: "inference",  title: "Core GPU & Embedding Compute Router",  icon: subIcon("inference"),  echelon: 0, tierNumber: 2, container: `${instPrefix}inference`,  color: subColor("inference") }
    ];
  }

  function getExtendedIdentitySpec() {
    return {
      id: "sub_identity",
      slug: "identity",
      label: "identity",
      title: "BIP-340 Schnorr & CBAC Principal Resolver",
      icon: subIcon("identity"),
      echelon: 1,
      tierNumber: 2,
      container: `${instPrefix}identity`,
      surface: "uds",
      color: subColor("identity")
    };
  }

  // Dynamically match a container name (e.g. flock_engine0, flock_engine1, flock_embed0) to its cognitive_engines / cognitive_profiles row!
  function matchProfileForContainer(cName, profiles) {
    if (!Array.isArray(profiles) || !profiles.length) return null;
    const localProfs = profiles.filter(p => p && !isCloudCognitiveProfile(p));
    const lowerName = String(cName || "").toLowerCase();
    // 1. Exact container name / suffix match
    const byContainer = localProfs.find(p => {
      const c = String(p.container_name || p.container || "").toLowerCase();
      return c && (lowerName === c || lowerName.endsWith(`_${c}`) || lowerName.endsWith(c));
    });
    if (byContainer) return byContainer;
    // 2. Embedding workers (supports both profiles with task='embedding' and engines with backend='cpu_onnx')
    if (lowerName.includes("embed")) {
      return localProfs.find(p =>
        p.task === "embedding" || p.task === "embed" || String(p.backend || "").toLowerCase() === "cpu_onnx"
      ) || null;
    }
    // 3. GPU engine index match (handles multi-GPU device_id like "0,1")
    const numMatch = lowerName.match(/engine(\d+)/);
    if (numMatch) {
      const devNum = numMatch[1];
      const byDev = localProfs.find(p => {
        if (p.task === "embedding" || p.task === "embed" || String(p.backend || "").toLowerCase() === "cpu_onnx") {
          return false;
        }
        const devTokens = String(p.device_id || "").split(",").map(s => s.trim().replace(/^gpu/i, "")).filter(Boolean);
        return devTokens.includes(devNum);
      });
      if (byDev) return byDev;
      // 4. Match engine_id suffix fallback (e.g. engine0 -> _0 / 0)
      const byId = localProfs.find(p => String(p.engine_id || "").toLowerCase().includes(`engine${devNum}`));
      if (byId) return byId;
    }
    return null;
  }

  function buildWorkerSatellites() {
    dynamicTargetLegend = [];
    defaultLlmWorkerId = null;
    embedWorkerId = null;
    if (!showWorkers) return [];

    const engines = Array.isArray(snapshot.engines) ? snapshot.engines : [];
    const profiles = Array.isArray(snapshot.profiles) ? snapshot.profiles : [];
    const infRecords = engines.length > 0 ? engines : profiles;
    const buckets = classifyTopologyContainers(snapshot.containers, instPrefix);
    const inferenceWorkers = buckets.inference;
    const edgeProxies = buckets.edge.slice().sort((a, b) => a.slug.localeCompare(b.slug));
    const gatewayWorkers = buckets.gateway;
    const gameWorkers = buckets.game.slice().sort((a, b) => a.slug.localeCompare(b.slug));
    const hypervisorPods = buckets.pods.slice().sort((a, b) => a.slug.localeCompare(b.slug));

    const satellites = [];

    // Lookup map from container name -> catalog metadata (port, tls_port, tls_enabled, icon, color, title)
    const workerSpecByContainer = new Map();
    for (const sub of Array.isArray(snapshot.substrates) ? snapshot.substrates : []) {
      if (!sub) continue;
      const cSuffix = String(sub.container || "").trim();
      if (!cSuffix) continue;
      const fullName = cSuffix.startsWith(instPrefix) ? cSuffix : `${instPrefix}${cSuffix}`;
      workerSpecByContainer.set(fullName, {
        port: Number(sub.port) || 0,
        tls_port: Number(sub.tls_port) || 0,
        tls_enabled: Boolean(sub.tls_enabled),
        icon: sub.icon || "",
        color: sub.color || "",
        title: sub.title || "",
        domain: sub.domain || ""
      });
    }

    // Tier 1 Edge & Gateway Satellites (Caddy + LAN/WAN gateways tethered toward sub_ekv)
    const lanGateways = gatewayWorkers.filter(w => !String(w.slug || "").startsWith("wan_")).sort((a, b) => a.slug.localeCompare(b.slug));
    const wanGateways = gatewayWorkers.filter(w => String(w.slug || "").startsWith("wan_")).sort((a, b) => a.slug.localeCompare(b.slug));

    [...lanGateways, ...wanGateways].forEach((w) => {
      const isWan = String(w.slug || "").startsWith("wan_");
      const roleLbl = isWan ? "WAN" : "LAN";
      const wSpec = workerSpecByContainer.get(w.name) || null;
      const wPorts = (w.raw && (w.raw.ports || w.raw.Ports)) || [];
      const wPortsLbl = wSpec ? formatGatewayPortsLabel(wPorts, wSpec) : "";
      const fallbackIcon = isWan ? subIcon("edge") : domIcon("household");
      const fallbackColor = isWan ? subColor("edge") : "#14b8a6";
      satellites.push({
        id: w.name,
        slug: isWan ? "edge" : "household",
        parentId: "sub_ekv",
        tierId: "tier_edge",
        label: w.slug,
        subLabel: wPortsLbl ? `${isWan ? "dmz" : roleLbl} ${wPortsLbl}` : (isWan ? "dmz :8085" : "LAN Gateway"),
        title: `${w.name} — ${wSpec?.title ? `${wSpec.title} • ` : ""}Air-Gapped ${isWan ? "WAN DMZ" : "LAN HTTP"} Gateway Worker tethered to ekv (bus)${wPortsLbl ? ` (${wPortsLbl})` : ""}`,
        icon: (wSpec && wSpec.icon) || fallbackIcon,
        echelon: 2,
        container: w.name,
        online: w.online,
        color: sanitizeCssColor((wSpec && wSpec.color) || fallbackColor, fallbackColor),
        isSatellite: true,
        isGatewayWorker: true,
        meta: w.raw
      });
    });

    edgeProxies.forEach((w) => {
      const wSpec = workerSpecByContainer.get(w.name) || null;
      const isCaddy = w.slug === "caddy";
      satellites.push({
        id: w.name,
        slug: w.slug,
        parentId: "sub_ekv",
        tierId: "tier_edge",
        label: w.slug,
        subLabel: isCaddy ? "TLS Reverse Proxy" : "Edge Proxy",
        title: `${w.name} — ${(wSpec && wSpec.title) || "DMZ TLS Reverse Proxy Worker"}`,
        icon: (wSpec && wSpec.icon) || "🔒",
        echelon: 2,
        container: w.name,
        online: w.online,
        color: sanitizeCssColor((wSpec && wSpec.color) || "#10b981", "#10b981"),
        isSatellite: true,
        isEdgeProxy: true,
        meta: w.raw
      });
    });

    // Tier 3 Compute, Data & Auxiliary Satellites (ordered left-to-right under hypervisor -> workflow -> database -> inference)
    gameWorkers.forEach((w) => {
      satellites.push({
        id: w.name,
        slug: "gameserver",
        parentId: "sub_hypervisor",
        tierId: "tier_workers",
        label: w.slug,
        subLabel: "Game Instance",
        title: `${w.name} — Managed Game Server Container (monitored by hypervisor)`,
        icon: "🕹️",
        echelon: 2,
        container: w.name,
        online: w.online,
        color: "#22c55e",
        isSatellite: true,
        meta: w.raw
      });
    });

    const generalPods = hypervisorPods.filter(w => !String(w.slug || "").startsWith("web_"));
    const webPods = hypervisorPods.filter(w => String(w.slug || "").startsWith("web_"));

    generalPods.forEach((w) => {
      const wSpec = workerSpecByContainer.get(w.name) || null;
      satellites.push({
        id: w.name,
        slug: "hypervisor",
        parentId: "sub_hypervisor",
        tierId: "tier_workers",
        label: w.slug,
        subLabel: "Sandbox Pod",
        title: `${w.name} — ${(wSpec && wSpec.title) || "Spawned by hypervisor substrate"}`,
        icon: (wSpec && wSpec.icon) || "📦",
        echelon: 2,
        container: w.name,
        online: w.online,
        color: sanitizeCssColor((wSpec && wSpec.color) || "#10b981", "#10b981"),
        isSatellite: true,
        meta: w.raw
      });
    });

    webPods.forEach((w) => {
      const wSpec = workerSpecByContainer.get(w.name) || null;
      satellites.push({
        id: w.name,
        slug: (wSpec && wSpec.domain) || "web",
        parentId: "sub_workflow",
        tierId: "tier_workers",
        label: w.slug,
        subLabel: "Web Search / Egress",
        title: `${w.name} — ${(wSpec && wSpec.title) || "Internal Web / Egress Worker"}`,
        icon: (wSpec && wSpec.icon) || "🔎",
        echelon: 2,
        container: w.name,
        online: w.online,
        color: sanitizeCssColor((wSpec && wSpec.color) || "#0284c7", "#0284c7"),
        isSatellite: true,
        meta: w.raw
      });
    });

    // Always include PostgreSQL 16 engine container as a tethered worker of sub_database
    const pgState = coreContainerState(`${instPrefix}postgres`);
    const hasPgWorker = Array.isArray(snapshot.substrates) && snapshot.substrates.some(
      s => s.node_id === "worker_postgres" || s.class_path === "substrate.postgres" || s.container === "postgres"
    );
    const pgStoppedKnown = hasPgWorker && !pgState.deployed;
    satellites.push({
      id: "worker_postgres",
      slug: "postgres",
      parentId: "sub_database",
      tierId: "tier_workers",
      label: "postgres",
      subLabel: pgStoppedKnown ? "postgres (stopped)" : "postgres :5432",
      title: `${instPrefix}postgres — PostgreSQL 16 relational & vector engine container (:5432)`,
      icon: subIcon("postgres"),
      echelon: 2,
      container: `${instPrefix}postgres`,
      online: pgState.online,
      notDeployed: pgStoppedKnown ? false : !pgState.deployed,
      color: subColor("postgres"),
      isSatellite: true,
      meta: null
    });

    // Guard 1: Single running index for all inference satellites (0..totalInf - 1)
    // Synthesize virtual satellites for all profiles when local containers are unmanaged,
    // or specifically for cloud API profiles alongside local GPU/embed containers.
    const virtualWorkers = inferenceWorkers.length === 0
      ? (engines.length > 0 ? buildVirtualEngineSatellites(engines) : buildVirtualProfileSatellites(profiles))
      : (engines.length > 0
          ? buildVirtualEngineSatellites(engines.filter(isCloudCognitiveProfile))
          : buildVirtualProfileSatellites(profiles.filter(isCloudCognitiveProfile)));
    let infIdx = 0;

    inferenceWorkers.forEach((w) => {
      const rec = matchProfileForContainer(w.name, infRecords);
      const sigColor = WORKER_PALETTE[infIdx % WORKER_PALETTE.length];
      infIdx++;

      let subText = "Inference Worker";
      let fullTitle = `${w.name} — Tethered worker container of inference substrate`;
      let isDefaultProfile = false;
      let isEmbeddingWorker = w.name.includes("embed");
      const recId = rec ? (rec.engine_id || rec.profile_id) : w.slug;
      const profileIds = Array.isArray(rec?.profile_ids) ? rec.profile_ids : [];
      const pCount = Number(rec?.profile_count ?? profileIds.length);
      const profBadge = engines.length > 0 && rec ? ` [${pCount}p]` : "";

      if (rec) {
        const devLabel = String(rec.device_id || "").toLowerCase() === "cpu"
          ? "CPU"
          : `GPU ${String(rec.device_id).replace(/^gpu/i, "")}`;
        isDefaultProfile = Boolean(rec.is_default);
        isEmbeddingWorker = rec.task === "embedding" || rec.task === "embed" || rec.backend === "cpu_onnx";
        subText = `${devLabel} :${rec.port}${isDefaultProfile ? " ★ DEFAULT" : ""}${profBadge} • ${rec.name}`;
        const boundNote = profileIds.length ? ` • Profiles (${profileIds.length}): ${profileIds.join(", ")}` : "";
        fullTitle = `${w.name} → ${engines.length > 0 ? "Engine" : "Profile"} '${recId}' (${rec.name}) • Backend: ${rec.backend} • Model: ${rec.model_name} • Device: ${devLabel} :${rec.port}${boundNote}${isDefaultProfile ? " [System Default LLM]" : ""}`;
      }

      if (isDefaultProfile) defaultLlmWorkerId = w.name;
      if (isEmbeddingWorker) embedWorkerId = w.name;

      satellites.push({
        id: w.name,
        slug: recId,
        parentId: "sub_inference",
        tierId: "tier_workers",
        label: recId,
        subLabel: subText.length > 26 ? subText.slice(0, 25) + "…" : subText,
        title: fullTitle,
        icon: isEmbeddingWorker ? "📐" : "🚀",
        echelon: 2,
        online: w.online,
        color: sigColor,
        isSatellite: true,
        isDefaultProfile,
        isEmbeddingWorker,
        profile: rec,
        engine: rec?.engine_id ? rec : null,
        meta: w.raw
      });
    });

    // Synthesize virtual satellites for unmanaged local engines/profiles and external Cloud API engines/profiles.
    virtualWorkers.forEach((v) => {
      const rec = v.engine || v.profile;
      const recId = rec.engine_id || rec.profile_id;
      const sigColor = WORKER_PALETTE[infIdx % WORKER_PALETTE.length];
      infIdx++;

      const isCloud = Boolean(v.isCloudEngine || v.isCloudProfile || isCloudCognitiveProfile(rec));
      const profileIds = Array.isArray(rec.profile_ids) ? rec.profile_ids : [];
      const pCount = Number(rec.profile_count ?? profileIds.length);
      const profBadge = v.engine ? ` • ${pCount}p` : "";
      const boundNote = profileIds.length ? ` • Profiles (${profileIds.length}): ${profileIds.join(", ")}` : "";
      let subText = "";
      let fullTitle = "";
      if (isCloud) {
        let hostHint = rec.endpoint_class_path || "";
        if (!hostHint && rec.api_base_url) {
          try { hostHint = new URL(rec.api_base_url).host; } catch (_) { hostHint = rec.api_base_url; }
        }
        subText = `${rec.backend || "cloud"}${hostHint ? ` • ${hostHint}` : ""}${profBadge}${v.isDefaultProfile ? " ★" : ""}`;
        fullTitle = `Cloud ${v.engine ? "Engine" : "Cognitive Profile"} '${recId}' (${rec.name}) • Backend: ${rec.backend} • Model: ${rec.model_name}${hostHint ? ` • Target: ${hostHint}` : ""}${boundNote}${v.isDefaultProfile ? " [System Default LLM]" : ""}`;
      } else {
        const devLabel = String(rec.device_id || "").toLowerCase() === "cpu"
          ? "CPU"
          : `GPU ${String(rec.device_id).replace(/^gpu/i, "")}`;
        subText = `${devLabel} :${rec.port}${profBadge}${v.isDefaultProfile ? " ★" : ""} • remote`;
        fullTitle = `Virtual ${v.engine ? "engine" : "profile"} satellite '${recId}' (${rec.name}) • Model: ${rec.model_name} • ${devLabel} :${rec.port}${boundNote}${v.isDefaultProfile ? " [System Default LLM]" : ""} — no local engine container on this instance`;
      }
      if (v.isDefaultProfile) defaultLlmWorkerId = v.id;
      if (v.isEmbeddingWorker) embedWorkerId = v.id;
      satellites.push({
        id: v.id,
        slug: recId,
        parentId: "sub_inference",
        tierId: "tier_workers",
        label: recId,
        subLabel: subText.length > 26 ? subText.slice(0, 25) + "…" : subText,
        title: fullTitle,
        icon: isCloud ? "☁️" : (v.isEmbeddingWorker ? "📐" : "🚀"),
        echelon: 2,
        online: rec.enabled !== false,
        isVirtual: true,
        isCloudProfile: isCloud,
        color: sigColor,
        isSatellite: true,
        isDefaultProfile: v.isDefaultProfile,
        isEmbeddingWorker: v.isEmbeddingWorker,
        profile: rec,
        engine: v.engine || null,
        meta: null
      });
    });

    let hiddenCount = 0;
    const finalSatellites = [];
    for (const sat of satellites) {
      if (sat.tierId !== "tier_edge" && !isTopologyWorkerActive(sat)) {
        if (!showInactive) {
          hiddenCount++;
          continue;
        }
        sat.isInactive = true;
        sat.notDeployed = true;
      }
      finalSatellites.push(sat);
    }
    hiddenInactiveCount = hiddenCount;
    return finalSatellites;
  }

  function getWindowMinutes(win) {
    if (win === "5m") return 5;
    if (win === "15m") return 15;
    if (win === "60m") return 60;
    return 1440;
  }

  // Accurate per-node throughput calculation:
  // - Only counts actual inference/embedding workflows toward inference & its worker containers!
  // - Attributes default LLM runs to whichever worker container runs the `is_default = true` profile!
  function computeNodeMetrics(node) {
    const winMins = getWindowMinutes(baselineWindow);
    const winKey = `hits_${baselineWindow}`;
    let hits1m = 0;
    let hitsWin = 0;
    let errors1h = 0;

    for (const row of snapshot.traffic) {
      const dom = row.domain || "";
      const cp = row.class_path || "";
      const surf = row.surface || "";
      const isInferenceWf = INFERENCE_CLASS_PATHS.has(cp) || cp.startsWith("cognition.core.");
      let match = false;

      if (node.id === "sub_workflow" || node.id === "sub_ekv" || node.id === "sub_database" || node.id === "worker_postgres") {
        match = true;
      } else if (node.id === "sub_inference") {
        match = isInferenceWf;
      } else if (node.parentId === "sub_inference") {
        if (node.isEmbeddingWorker && (cp === "cognition.context.sift" || cp === "room.context.sift")) {
          match = true;
        } else if (node.isDefaultProfile && isInferenceWf) {
          match = true;
        }
      } else if (node.id === "sub_hypervisor" && (dom === "hypervisor" || cp.startsWith("system.hypervisor.") || dom === "gameserver")) {
        match = true;
      } else if (node.parentId === "sub_ekv" && node.slug === "edge" && surf === "edge") {
        match = true;
      } else if (node.parentId === "sub_ekv" && node.slug !== "edge" && surf === "http") {
        match = true;
      } else if (node.surface && surf === node.surface) {
        match = true;
      } else if (node.slug && dom === node.slug) {
        match = true;
      }

      if (match) {
        hits1m += Number(row.hits_1m || 0);
        hitsWin += Number(row[winKey] || 0);
        errors1h += Number(row.errors_60m || 0);
      }
    }

    const avgPerMin = hitsWin / Math.max(1, winMins);
    const currentOpsMin = hits1m > 0 ? hits1m : Math.round(avgPerMin);
    const isSpike = currentOpsMin >= 20 && currentOpsMin > Math.max(10, avgPerMin * 2.2);
    return {
      currentOpsMin,
      avgPerMin: Number(avgPerMin.toFixed(1)),
      totalWindowHits: hitsWin,
      errors1h,
      isSpike
    };
  }

  function enqueueParticle(srcId, dstId, color = readCssToken("--status-info", "#38bdf8"), radius = 4.2) {
    if (!nodePositions.has(srcId) || !nodePositions.has(dstId)) return;
    if (particles.length > 110) particles.shift();
    particles.push({
      srcId,
      dstId,
      color,
      progress: Math.random() * 0.28,
      speed: 0.011 + Math.random() * 0.012,
      radius
    });
  }

  function spawnParticlesFromFlows() {
    const flows = Array.isArray(snapshot.recent_flows) ? snapshot.recent_flows.slice(0, 12) : [];
    const infoHex = readCssToken("--status-info", "#38bdf8");
    const dangerHex = readCssToken("--status-danger", "#f43f5e");
    const successHex = readCssToken("--status-success", "#10b981");

    for (const run of flows) {
      const dom = run.domain || "workflow";
      const cp = run.class_path || "";
      const surf = run.surface || "uds";
      const isInferenceWf = INFERENCE_CLASS_PATHS.has(cp) || cp.startsWith("cognition.core.");

      let workerTargetId = null;
      if (cp === "cognition.context.sift" || cp === "room.context.sift") {
        workerTargetId = embedWorkerId;
      } else if (isInferenceWf) {
        workerTargetId = defaultLlmWorkerId;
      }

      const workerNode = workerTargetId ? nodePositions.get(workerTargetId) : null;
      let dotColor = infoHex;
      if (run.status === "failed") {
        dotColor = dangerHex;
      } else if (colorMode === "target") {
        if (workerNode && workerNode.color) dotColor = workerNode.color;
        else if (dom === "identity") dotColor = subColor("identity");
        else if (dom === "gameserver") dotColor = domColor("gameserver");
        else if (dom === "hypervisor" || cp.startsWith("system.hypervisor.")) dotColor = subColor("hypervisor");
        else dotColor = subColor(dom);
      } else {
        dotColor = domColor(dom);
      }

      // Ingress hop coloring (Guard 1: using exact originating ingress substrate / worker color)
      const ingressColor = surf === "edge"
        ? subColor("edge")
        : (surf === "http" ? subColor("http") : subColor("ekv"));
      const flowIngressColor = run.status === "failed" ? dangerHex : (colorMode === "target" ? ingressColor : dotColor);

      // Ingress flow hops: Caddy/WAN (edge) and LAN (http) gateway workers tether directly to sub_ekv -> sub_workflow
      if (surf === "edge" || surf === "http") {
        let edgeSrc = "sub_ekv";
        if (showWorkers) {
          const wanNode = `${instPrefix}wan_portal`;
          const lanNode = `${instPrefix}lan_household`;
          const caddyNode = `${instPrefix}caddy`;
          if (surf === "edge" && nodePositions.has(wanNode)) edgeSrc = wanNode;
          else if (surf === "http" && nodePositions.has(lanNode)) edgeSrc = lanNode;
          else if (nodePositions.has(wanNode)) edgeSrc = wanNode;
          else if (nodePositions.has(lanNode)) edgeSrc = lanNode;
          if (surf === "edge" && edgeSrc !== "sub_ekv" && nodePositions.has(caddyNode)) {
            enqueueParticle(caddyNode, edgeSrc, subColor("edge") || successHex);
          }
        }
        if (edgeSrc !== "sub_ekv") {
          enqueueParticle(edgeSrc, "sub_ekv", flowIngressColor);
        }
      }
      enqueueParticle("sub_ekv", "sub_workflow", flowIngressColor);

      // Persistence hop coloring (workflow -> database -> postgres)
      const dbColor = run.status === "failed" ? dangerHex : (colorMode === "target" ? subColor("database") : dotColor);
      const pgColor = run.status === "failed" ? dangerHex : (colorMode === "target" ? subColor("postgres") : dotColor);
      enqueueParticle("sub_workflow", "sub_database", dbColor);
      if (nodePositions.has("worker_postgres")) {
        enqueueParticle("sub_database", "worker_postgres", pgColor, 4.2);
      }

      // Dispatch hops (workflow -> target substrate or worker satellite)
      if (workerTargetId && nodePositions.has(workerTargetId)) {
        const infColor = run.status === "failed" ? dangerHex : (colorMode === "target" ? subColor("inference") : dotColor);
        const satColor = run.status === "failed" ? dangerHex : (colorMode === "target" ? (workerNode && workerNode.color ? workerNode.color : subColor("inference")) : dotColor);
        enqueueParticle("sub_workflow", "sub_inference", infColor, 4.8);
        enqueueParticle("sub_inference", workerTargetId, satColor, 5.2);
      } else if (dom === "identity") {
        enqueueParticle("sub_workflow", "sub_identity", run.status === "failed" ? dangerHex : (colorMode === "target" ? subColor("identity") : dotColor));
      } else if (dom === "gameserver" || cp.startsWith("system.hypervisor.")) {
        enqueueParticle("sub_workflow", "sub_hypervisor", run.status === "failed" ? dangerHex : (colorMode === "target" ? subColor("hypervisor") : dotColor));
      } else if (dom === "web" && nodePositions.has(`${instPrefix}web_searxng`)) {
        enqueueParticle("sub_workflow", `${instPrefix}web_searxng`, run.status === "failed" ? dangerHex : dotColor);
      }
    }
  }

  function computeEdgeCurveSpec(a, b) {
    if (a.tierIndex !== b.tierIndex) {
      const midY = Math.round((a.y + b.y) / 2);
      return { x1: a.x, y1: a.y, cx1: a.x, cy1: midY, cx2: b.x, cy2: midY, x2: b.x, y2: b.y };
    }
    const dx = Math.abs(b.x - a.x);
    if (a.rowIndex === b.rowIndex && dx <= 210) {
      return {
        x1: a.x,
        y1: a.y,
        cx1: Math.round(a.x + (b.x - a.x) * 0.33),
        cy1: a.y,
        cx2: Math.round(a.x + (b.x - a.x) * 0.67),
        cy2: b.y,
        x2: b.x,
        y2: b.y
      };
    }
    const lift = Math.min(46, 30 + (dx / 240) * 14);
    const cy = Math.round(Math.min(a.y, b.y) - lift);
    return {
      x1: a.x,
      y1: a.y,
      cx1: Math.round(a.x + (b.x - a.x) * 0.25),
      cy1: cy,
      cx2: Math.round(a.x + (b.x - a.x) * 0.75),
      cy2: cy,
      x2: b.x,
      y2: b.y
    };
  }

  function startAnimationLoop() {
    if (animFrame) cancelAnimationFrame(animFrame);
    const tick = () => {
      if (!container) return;
      const pLayer = container.querySelector("#fv-particles-layer");
      if (pLayer) {
        if (particles.length < 12 && snapshot.recent_flows.length > 0 && Math.random() < 0.16) {
          spawnParticlesFromFlows();
        }
        const keep = [];
        const circles = [];
        for (const p of particles) {
          p.progress += p.speed;
          if (p.progress < 1.0) {
            keep.push(p);
            const s = nodePositions.get(p.srcId);
            const d = nodePositions.get(p.dstId);
            if (s && d) {
              const c = edgeCurveMap.get(`${p.srcId}->${p.dstId}`);
              const t = p.progress;
              let x;
              let y;
              if (c) {
                const mt = 1 - t;
                x = mt * mt * mt * c.x1 + 3 * mt * mt * t * c.cx1 + 3 * mt * t * t * c.cx2 + t * t * t * c.x2;
                y = mt * mt * mt * c.y1 + 3 * mt * mt * t * c.cy1 + 3 * mt * t * t * c.cy2 + t * t * t * c.y2;
              } else {
                x = s.x + (d.x - s.x) * t;
                y = s.y + (d.y - s.y) * t;
              }
              circles.push(
                `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${p.radius}" fill="${sanitizeCssColor(p.color, "#38bdf8")}" stroke="var(--bg-panel)" stroke-width="0.8" opacity="0.95" />`
              );
            }
          }
        }
        particles = keep;
        pLayer.innerHTML = circles.join("");
      }
      animFrame = requestAnimationFrame(tick);
    };
    animFrame = requestAnimationFrame(tick);
  }

  async function loadSnapshot() {
    if (!container || document.hidden || inFlight) return;
    inFlight = true;
    try {
      const resp = await client.call("system/topology/snapshot", {});
      const data = client.unwrapResult(resp) || {};
      const safeParse = (val, fallback) => {
        if (!val) return fallback;
        if (typeof val === "object") return val;
        if (typeof val === "string") {
          try { return JSON.parse(val); } catch (e) { return fallback; }
        }
        return fallback;
      };
      snapshot = {
        instance: typeof data.instance === "string" && data.instance ? data.instance : null,
        containers: extractContainersList(data.containers),
        engines: safeParse(data.engines, []),
        profiles: safeParse(data.profiles, []),
        domains: safeParse(data.domains, client.domains || []),
        substrates: safeParse(data.substrates, []),
        surfaces: safeParse(data.surfaces, []),
        workflow_counts: safeParse(data.workflow_counts, {}),
        kpi: safeParse(data.kpi, {}),
        traffic: safeParse(data.traffic, []),
        recent_flows: safeParse(data.recent_flows, [])
      };
      try {
        instPrefix = resolveInstancePrefix(snapshot.instance);
        instanceError = null;
      } catch (err) {
        instPrefix = null;
        instanceError = err.message;
      }
      updateDynamicRegions();
      spawnParticlesFromFlows();
    } finally {
      inFlight = false;
    }
  }

  // Returns { deployed, online } for a core container name from the instance-owned container list.
  function coreContainerState(cName) {
    const found = snapshot.containers.find(c => {
      const n = String(c.name || (Array.isArray(c.Names) ? c.Names[0] : "") || "").replace(/^\//, "");
      return n === cName;
    });
    if (!found) return { deployed: false, online: false, ports: [], raw: null };
    const st = String(found.state || found.State || found.status || found.Status || "").toLowerCase();
    return {
      deployed: true,
      online: st.includes("running") || st.startsWith("up"),
      ports: found.ports || found.Ports || [],
      raw: found
    };
  }

  function applyViewportTransform() {
    if (!container) return;
    const vp = container.querySelector("#fv-viewport");
    if (vp) {
      vp.setAttribute("transform", `translate(${panX.toFixed(1)}, ${panY.toFixed(1)}) scale(${zoom.toFixed(3)})`);
    }
    const zLbl = container.querySelector("#fv-zoom-lbl");
    if (zLbl) zLbl.textContent = `${Math.round(zoom * 100)}%`;
  }

  function fitViewportToCanvas() {
    zoom = 1.0;
    panX = 0;
    panY = 0;
    userAdjustedViewport = false;
    applyViewportTransform();
  }

  function mountShellOnce() {
    if (!container) return;
    container.innerHTML = `
      <div id="fv-outer-scroll" style="display:flex;flex-direction:column;height:100%;width:100%;min-width:0;min-height:0;box-sizing:border-box;padding:0;gap:0;overflow:hidden;">
        <div class="flock-ws-only-hdr" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;padding:8px 12px;background:var(--bg-panel);border-bottom:1px solid var(--border);min-width:0;max-width:100%;flex-shrink:0;">
          <div style="display:flex;align-items:center;gap:10px;min-width:0;">
            <span style="display:inline-flex;align-items:center;color:var(--text);">${iconSpanHtml("network", { size: 18 })}</span>
            <div>
              <div style="font-weight:800;font-size:0.88rem;">Substrate &amp; Worker Topology</div>
              <div style="font-size:0.7rem;color:var(--muted);">3-Tier Swimlane Architecture • Drag to pan • Scroll to zoom</div>
            </div>
          </div>
        </div>
        <div id="fv-controls-strip" class="flock-page-toolbar" style="min-width:0;max-width:100%;overflow:visible;">
          <div id="fv-toolbar" style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;min-width:0;"></div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-left:auto;min-width:0;">
            <div id="fv-kpi-bar" style="display:flex;gap:6px;flex-wrap:wrap;font-size:0.7rem;font-family:monospace;min-width:0;"></div>
            <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;">
              <button id="fv-zoom-out" type="button" class="btn btn-sm btn-ghost" style="padding:1px 7px;">−</button>
              <span id="fv-zoom-lbl" style="font-family:monospace;font-size:0.7rem;min-width:38px;text-align:center;">100%</span>
              <button id="fv-zoom-in" type="button" class="btn btn-sm btn-ghost" style="padding:1px 7px;">+</button>
              <button id="fv-zoom-reset" type="button" class="btn btn-sm btn-ghost" style="padding:1px 7px;font-size:0.68rem;display:inline-flex;align-items:center;gap:3px;">${iconSpanHtml("maximize-2", { size: 11 })} Fit</button>
            </div>
          </div>
        </div>

        <div style="display:flex;flex-wrap:nowrap;gap:10px;align-items:stretch;flex:1 1 auto;min-height:0;min-width:0;overflow:hidden;padding:10px 12px;box-sizing:border-box;">
          <div style="flex:4 1 0;min-width:0;min-height:0;display:flex;flex-direction:column;gap:6px;overflow:hidden;">

            <div id="fv-canvas-wrap" style="position:relative;flex:1 1 auto;min-height:0;min-width:0;background:radial-gradient(circle at center, var(--bg-elevated) 0%, var(--dag-canvas-bg) 88%);border:1px solid var(--border);border-radius:10px;display:flex;align-items:center;justify-content:center;overflow:hidden;cursor:grab;user-select:none;">
              <svg id="fv-svg" viewBox="0 0 920 478" preserveAspectRatio="xMidYMid meet" style="width:100%;height:100%;display:block;">
                <g id="fv-viewport" transform="translate(0, 0) scale(1)">
                  <g id="fv-guides-layer"></g>
                  <g id="fv-edges-layer"></g>
                  <g id="fv-particles-layer"></g>
                  <g id="fv-lane-headers-layer"></g>
                  <g id="fv-nodes-layer"></g>
                </g>
              </svg>
            </div>

            <div id="fv-legend-bar" style="display:flex;flex-wrap:wrap;gap:5px;align-items:center;padding:6px 10px;background:var(--bg-card);border:1px solid var(--border);border-radius:8px;flex-shrink:0;"></div>
          </div>

          <div style="flex:0 0 300px;max-width:34%;min-width:240px;min-height:0;background:var(--bg-card);border:1px solid var(--border);border-radius:10px;padding:10px;display:flex;flex-direction:column;gap:8px;overflow:hidden;">
            <div id="fv-inspector-pane" style="display:flex;flex-direction:column;gap:8px;flex-shrink:0;"></div>
            <div class="sec-hdr" style="flex-shrink:0;"><span>LIVE DISPATCH STREAM</span></div>
            <div id="fv-flow-list" style="flex:1 1 auto;min-height:0;overflow-y:auto;display:flex;flex-direction:column;gap:5px;"></div>
          </div>
        </div>
      </div>
    `;

    hydrateSvgIcons(container);
    container.querySelector("#fv-zoom-in").addEventListener("click", () => {
      userAdjustedViewport = true;
      zoom = Math.min(2.2, zoom + 0.15);
      applyViewportTransform();
    });
    container.querySelector("#fv-zoom-out").addEventListener("click", () => {
      userAdjustedViewport = true;
      zoom = Math.max(0.55, zoom - 0.15);
      applyViewportTransform();
    });
    container.querySelector("#fv-zoom-reset").addEventListener("click", () => {
      fitViewportToCanvas();
    });

    const wrap = container.querySelector("#fv-canvas-wrap");
    wrap.addEventListener("wheel", (e) => {
      e.preventDefault();
      userAdjustedViewport = true;
      const delta = e.deltaY < 0 ? 0.1 : -0.1;
      zoom = Math.max(0.55, Math.min(2.2, zoom + delta));
      applyViewportTransform();
    }, { passive: false });

    wrap.addEventListener("mousedown", (e) => {
      if (e.target.closest(".fv-node") || e.target.closest("button")) return;
      isPanning = true;
      panStartX = e.clientX - panX;
      panStartY = e.clientY - panY;
      wrap.style.cursor = "grabbing";
    });
    if (windowMouseMoveHandler) window.removeEventListener("mousemove", windowMouseMoveHandler);
    windowMouseMoveHandler = (e) => {
      if (!isPanning) return;
      userAdjustedViewport = true;
      panX = e.clientX - panStartX;
      panY = e.clientY - panStartY;
      applyViewportTransform();
    };
    window.addEventListener("mousemove", windowMouseMoveHandler);

    if (windowMouseUpHandler) window.removeEventListener("mouseup", windowMouseUpHandler);
    windowMouseUpHandler = () => {
      if (isPanning) {
        isPanning = false;
        if (wrap) wrap.style.cursor = "grab";
      }
    };
    window.addEventListener("mouseup", windowMouseUpHandler);

    if (resizeObs) {
      try { resizeObs.disconnect(); } catch (_) {}
      resizeObs = null;
    }
    if (typeof ResizeObserver !== "undefined" && wrap) {
      resizeObs = new ResizeObserver(() => {
        if (container && container.isConnected && !userAdjustedViewport) {
          fitViewportToCanvas();
        }
      });
      resizeObs.observe(wrap);
    }
    if (windowResizeHandler) window.removeEventListener("resize", windowResizeHandler);
    windowResizeHandler = () => {
      if (container && container.isConnected && !userAdjustedViewport) {
        fitViewportToCanvas();
      }
    };
    window.addEventListener("resize", windowResizeHandler);

    fitViewportToCanvas();
    shellMounted = true;
  }

  function updateDynamicRegions() {
    if (!container) return;
    if (!shellMounted) mountShellOnce();

    const flowListEl = container.querySelector("#fv-flow-list");
    const savedFlowScroll = flowListEl ? flowListEl.scrollTop : 0;

    nodePositions.clear();
    edgeCurveMap.clear();
    if (!instPrefix) {
      container.querySelector("#fv-guides-layer").innerHTML = `<text x="460" y="200" text-anchor="middle" fill="var(--status-danger)" font-size="12" font-family="monospace" font-weight="800">${escapeHtml(instanceError || "Instance root unresolved")}</text>`;
      container.querySelector("#fv-edges-layer").innerHTML = "";
      const lh = container.querySelector("#fv-lane-headers-layer");
      if (lh) lh.innerHTML = "";
      container.querySelector("#fv-nodes-layer").innerHTML = "";
      return;
    }
    // Build satellites first so defaultLlmWorkerId & embedWorkerId are resolved before computing metrics
    const rawSatellites = buildWorkerSatellites();

    const withState = (n) => {
      const rec = getDomainRecord(n.slug);
      const subRec = Array.isArray(snapshot.substrates)
        ? snapshot.substrates.find(s => s.domain === n.slug || s.class_path === `substrate.${n.slug}` || s.node_id === `sub_${n.slug}`)
        : null;
      const rawExpected = n.container || (rec && rec.container) || (subRec && subRec.container) || "";
      const isLogical = !rawExpected && !hasSubstrateDaemon(n.slug);

      if (isLogical) {
        const wfCount = (snapshot.workflow_counts && snapshot.workflow_counts[n.slug]) || 0;
        return {
          ...n,
          isLogicalDomain: true,
          online: true,
          notDeployed: false,
          subLabel: `WORKFLOW DOMAIN • ${wfCount} flows`,
          metrics: computeNodeMetrics(n)
        };
      }

      const expectedContainer = rawExpected
        ? (rawExpected.startsWith(instPrefix) ? rawExpected : `${instPrefix}${rawExpected}`)
        : n.container;
      const st = coreContainerState(expectedContainer);
      const isStoppedSubstrate = Boolean(subRec && !st.deployed);
      return {
        ...n,
        container: expectedContainer,
        isLogicalDomain: false,
        online: st.online,
        notDeployed: isStoppedSubstrate ? false : !st.deployed,
        subLabel: isStoppedSubstrate ? "stopped" : (st.deployed ? (n.subLabel || (st.online ? "online" : "stopped")) : "not deployed"),
        metrics: computeNodeMetrics(n)
      };
    };

    const coreNodesRaw = getCoreSubstrateSpecs().map(withState);
    const identityNodesRaw = showIngress ? [withState(getExtendedIdentitySpec())] : [];
    const logicalNodesRaw = (Array.isArray(snapshot.logical_domains) ? snapshot.logical_domains : [])
      .map(ld => withState({
        id: ld.id || `dom_${ld.slug || ld.domain}`,
        slug: ld.slug || ld.domain,
        label: ld.label || ld.slug || ld.domain,
        title: ld.title || `Logical Domain ${ld.slug || ld.domain}`,
        icon: ld.icon || domIcon(ld.slug || ld.domain),
        color: sanitizeCssColor(ld.color, domColor(ld.slug || ld.domain)),
        echelon: 1,
        tierNumber: 2
      }))
      .filter(ln => ln.isLogicalDomain);

    const satNodesRaw = rawSatellites.map(n => ({ ...n, metrics: computeNodeMetrics(n) }));
    const tier1Sats = satNodesRaw.filter(n => n.tierId === "tier_edge");
    const tier3Sats = satNodesRaw.filter(n => n.tierId !== "tier_edge");

    const infoHex = readCssToken("--status-info", "#0284c7");
    const accentHex = readCssToken("--accent", "#6366f1");
    const successHex = readCssToken("--status-success", "#10b981");
    const warnHex = readCssToken("--status-warn", "#f59e0b");
    const dangerHex = readCssToken("--status-danger", "#f43f5e");
    const mutedHex = readCssToken("--muted", "#64748b");

    const layout = computeSwimlaneTopologyLayout([
      {
        id: "tier_edge",
        tierNumber: 1,
        title: "TIER 1 • EDGE, DMZ & PROTOCOL INGRESS",
        accent: infoHex,
        nodes: tier1Sats
      },
      {
        id: "tier_core",
        tierNumber: 2,
        title: "TIER 2 • CORE SUBSTRATE & ORCHESTRATION MESH",
        accent: accentHex,
        nodes: [...coreNodesRaw, ...identityNodesRaw, ...logicalNodesRaw]
      },
      {
        id: "tier_workers",
        tierNumber: 3,
        title: "TIER 3 • COMPUTE, DATA & AUXILIARY WORKERS",
        accent: successHex,
        nodes: tier3Sats
      }
    ]);

    const svgEl = container.querySelector("#fv-svg");
    if (svgEl) {
      svgEl.setAttribute("viewBox", `0 0 ${layout.width} ${layout.height}`);
    }
    if (!userAdjustedViewport) {
      fitViewportToCanvas();
    }

    const allNodes = layout.nodes;
    for (const obj of allNodes) {
      nodePositions.set(obj.id, obj);
    }
    const corePlaced = allNodes.filter(n => n.id.startsWith("sub_") && n.tierId === "tier_core");
    const extPlaced = allNodes.filter(n => n.id === "sub_identity" || n.isLogicalDomain);
    const satPlaced = allNodes.filter(n => n.isSatellite);
    const selectedNode = allNodes.find(n => n.id === selectedNodeId) || nodePositions.get("sub_workflow") || allNodes[0];

    const seenLegend = new Set();
    dynamicTargetLegend = [];
    const addLegendNode = (n) => {
      if (!n || !n.label || seenLegend.has(n.label)) return;
      seenLegend.add(n.label);
      dynamicTargetLegend.push({
        id: n.id,
        color: sanitizeCssColor(n.color, subColor(n.slug)),
        label: n.label
      });
    };
    corePlaced.forEach(addLegendNode);
    extPlaced.forEach(addLegendNode);
    satPlaced.forEach(addLegendNode);

    const backboneEdges = [
      { a: "sub_hypervisor", b: "sub_ekv",        kind: "core" },
      { a: "sub_ekv",        b: "sub_workflow",   kind: "core" },
      { a: "sub_workflow",   b: "sub_database",   kind: "core" },
      { a: "sub_database",   b: "sub_inference",  kind: "core" },
      { a: "sub_workflow",   b: "sub_inference",  kind: "rpc" },
      { a: "sub_workflow",   b: "sub_hypervisor", kind: "rpc" },
      { a: "sub_workflow",   b: "sub_identity",   kind: "rpc" }
    ];
    for (const ln of logicalNodesRaw) {
      backboneEdges.push({ a: "sub_workflow", b: ln.id, kind: "rpc", color: ln.color });
    }
    const wanSats = satPlaced.filter(s => s.isGatewayWorker && s.slug === "edge");
    for (const sat of satPlaced) {
      if (sat.isEdgeProxy && sat.slug === "caddy" && wanSats.length > 0) {
        for (const wan of wanSats) {
          backboneEdges.push({ a: sat.id, b: wan.id, kind: "ingress", color: sanitizeCssColor(sat.color, "#10b981") });
        }
      } else {
        backboneEdges.push({ a: sat.parentId || "sub_inference", b: sat.id, kind: "tether", color: sanitizeCssColor(sat.color, "#38bdf8") });
      }
    }

    const edgesSvg = backboneEdges.map(e => {
      const a = nodePositions.get(e.a);
      const b = nodePositions.get(e.b);
      if (!a || !b) return "";
      const c = computeEdgeCurveSpec(a, b);
      edgeCurveMap.set(`${a.id}->${b.id}`, c);
      edgeCurveMap.set(`${b.id}->${a.id}`, {
        x1: c.x2,
        y1: c.y2,
        cx1: c.cx2,
        cy1: c.cy2,
        cx2: c.cx1,
        cy2: c.cy1,
        x2: c.x1,
        y2: c.y1
      });
      const isTether = e.kind === "tether";
      const isCore = e.kind === "core";
      const isIngress = e.kind === "ingress";
      const stroke = (isTether || isIngress)
        ? sanitizeCssColor(e.color, infoHex)
        : (isCore ? "var(--accent-border)" : "var(--border-strong)");
      const width = isCore ? "2.2" : ((isTether || isIngress) ? "1.9" : "1.4");
      const dash = isTether ? `stroke-dasharray="5 3"` : (isIngress ? `stroke-dasharray="3 3"` : "");
      const opacity = (isTether || isIngress) ? 'stroke-opacity="0.72"' : "";
      const pathD = `M ${c.x1},${c.y1} C ${c.cx1},${c.cy1} ${c.cx2},${c.cy2} ${c.x2},${c.y2}`;
      return `<path d="${pathD}" fill="none" stroke="${stroke}" stroke-width="${width}" ${dash} ${opacity} />`;
    }).join("");

    const vGuidesSvg = layout.lanes.map(lane => {
      const acc = sanitizeCssColor(lane.accent, infoHex);
      return `
        <g class="fv-lane" data-lane="${escapeHtml(lane.id)}">
          <rect x="${lane.x}" y="${lane.y}" width="${lane.width}" height="${lane.height}" rx="10" fill="var(--bg-panel)" fill-opacity="0.72" stroke="${acc}" stroke-opacity="0.28" stroke-width="1" />
        </g>
      `;
    }).join("");

    const laneHeadersSvg = layout.lanes.map(lane => {
      const acc = sanitizeCssColor(lane.accent, infoHex);
      const title = String(lane.title || "");
      const pillW = Math.max(120, Math.round(title.length * 6.0 + 18));
      const pillX = lane.headerX - 6;
      const pillY = lane.headerY - 12;
      return `
        <g class="fv-lane-header" data-lane="${escapeHtml(lane.id)}" style="pointer-events:none;">
          <rect x="${pillX}" y="${pillY}" width="${pillW}" height="18" rx="5" fill="var(--bg-panel)" stroke="${acc}" stroke-opacity="0.45" stroke-width="1" />
          <text x="${lane.headerX + 2}" y="${lane.headerY}" text-anchor="start" fill="${acc}" font-size="9.5" font-family="monospace" font-weight="800">${escapeHtml(title)}</text>
        </g>
      `;
    }).join("");

    const nodesSvg = allNodes.map(n => {
      const isSel = selectedNode && selectedNode.id === n.id;
      const m = n.metrics || { currentOpsMin: 0, avgPerMin: 0, isSpike: false };
      const strokeColor = sanitizeCssColor(
        n.isLogicalDomain
          ? (n.color || infoHex)
          : (n.notDeployed ? mutedHex : (!n.online ? dangerHex : (m.isSpike ? warnHex : (n.color || infoHex)))),
        infoHex
      );
      const ringDash = (!n.isLogicalDomain && (n.notDeployed || n.isVirtual)) ? `stroke-dasharray="4 3"` : "";
      const baseR = n.echelon === 0 ? 24 : (n.isSatellite ? 19 : 20);
      const r = Math.min(32, baseR + Math.log2(1 + m.currentOpsMin) * 1.6);
      const badgeRate = m.currentOpsMin > 0 ? `${m.currentOpsMin}/m` : (m.avgPerMin > 0 ? `${m.avgPerMin}/m` : "");
      const badgeBg = sanitizeCssColor(m.isSpike ? warnHex : (n.isSatellite ? n.color : infoHex), infoHex);

      return `
        <g class="fv-node" data-nid="${escapeHtml(n.id)}" style="cursor:pointer;">
          ${(isSel || m.currentOpsMin > 0) ? `
            <circle cx="${n.x}" cy="${n.y}" r="${(r + 6).toFixed(1)}" fill="none" stroke="${strokeColor}" stroke-width="${isSel ? "2.4" : "1.3"}" stroke-opacity="${isSel ? "0.95" : "0.4"}" />
          ` : ""}
          <circle cx="${n.x}" cy="${n.y}" r="${r.toFixed(1)}" fill="${(n.online || n.notDeployed) ? "var(--bg-panel)" : "var(--status-danger-bg)"}" stroke="${strokeColor}" stroke-width="${isSel ? "3.2" : "2.4"}" ${ringDash} opacity="${n.notDeployed ? "0.55" : "1"}" />
          <text x="${n.x}" y="${n.y + 5}" text-anchor="middle" font-size="${n.echelon === 0 ? "15" : "13"}">${escapeHtml(n.icon)}</text>
          <text x="${n.x}" y="${(n.y + r + 13).toFixed(1)}" text-anchor="middle" fill="var(--text)" font-family="monospace" font-size="10.2" font-weight="700" stroke="var(--bg-panel)" stroke-width="3.2" stroke-linejoin="round" style="paint-order:stroke;">${escapeHtml(n.label)}</text>
          ${n.subLabel ? `<text x="${n.x}" y="${(n.y + r + 24).toFixed(1)}" text-anchor="middle" fill="${strokeColor}" font-family="monospace" font-size="8.2" font-weight="600" stroke="var(--bg-panel)" stroke-width="3" stroke-linejoin="round" style="paint-order:stroke;">${escapeHtml(n.subLabel)}</text>` : ""}
          ${badgeRate ? `
            <g transform="translate(${(n.x + r - 2).toFixed(1)}, ${(n.y - r + 2).toFixed(1)})">
              <rect x="-20" y="-8" width="40" height="15" rx="7" fill="${badgeBg}" stroke="var(--bg-panel)" stroke-width="1" />
              <text x="0" y="2.5" text-anchor="middle" fill="#fff" font-family="monospace" font-size="8.5" font-weight="800">${escapeHtml(badgeRate)}</text>
            </g>
          ` : ""}
        </g>
      `;
    }).join("");

    container.querySelector("#fv-guides-layer").innerHTML = vGuidesSvg;
    container.querySelector("#fv-edges-layer").innerHTML = edgesSvg;
    const laneHeadersEl = container.querySelector("#fv-lane-headers-layer");
    if (laneHeadersEl) laneHeadersEl.innerHTML = laneHeadersSvg;
    container.querySelector("#fv-nodes-layer").innerHTML = nodesSvg;

    container.querySelectorAll(".fv-node").forEach(g => {
      g.addEventListener("click", (e) => {
        e.stopPropagation();
        selectedNodeId = g.dataset.nid;
        const selNode = allNodes.find(n => n.id === selectedNodeId);
        if (selNode) {
          bus.emit("topology:node_selected", {
            id: selNode.id,
            slug: selNode.slug,
            label: selNode.label,
            container: selNode.container || "",
            isWorker: !!selNode.isSatellite
          });
        }
        updateDynamicRegions();
      });
    });

    const kpi = snapshot.kpi || {};
    container.querySelector("#fv-kpi-bar").innerHTML = `
      <div style="padding:4px 8px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
        Active: <b style="color:var(--status-info);">${Number(kpi.active_runs || 0)}</b>
      </div>
      <div style="padding:4px 8px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
        1m Rate: <b style="color:var(--status-success);">${Number(kpi.runs_1m || 0)}/m</b>
      </div>
      <div style="padding:4px 8px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
        5m Runs: <b>${Number(kpi.runs_5m || 0)}</b>
      </div>
      <div id="fv-kpi-1h-errors" style="padding:4px 8px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;cursor:pointer;" title="Click to view errored workflows">
        1h Errors: <b style="color:${Number(kpi.failed_60m || 0) > 0 ? "var(--status-danger)" : "var(--muted)"};text-decoration:underline dotted;">${Number(kpi.failed_60m || 0)}</b>
      </div>
    `;

    container.querySelector("#fv-kpi-1h-errors")?.addEventListener("click", () => {
      bus.emit("workflow:filter", "errored");
      bus.emit("logs:filter", { status: "failed" });
      const wfDir = document.querySelector(".wf-dir-scroll") ||
                    document.querySelector("[data-module-id='ui.workflow.directory']") ||
                    document.querySelector("[data-module-id='flock.workflow_directory']");
      if (wfDir) {
        wfDir.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    });

    const tb = container.querySelector("#fv-toolbar");
    tb.innerHTML = `
      <button id="fv-color-mode-btn" type="button" class="btn btn-sm" style="padding:3px 8px;font-size:0.7rem;white-space:nowrap;display:inline-flex;align-items:center;gap:4px;">
        ${colorMode === "target" ? `${iconSpanHtml("plug", { size: 12 })} Dots: By Substrate / Worker` : `${iconSpanHtml("layers", { size: 12 })} Dots: By Domain`}
      </button>
      <button id="fv-toggle-workers" type="button" class="btn btn-sm ${showWorkers ? "" : "btn-ghost"}" style="padding:3px 7px;font-size:0.69rem;white-space:nowrap;display:inline-flex;align-items:center;gap:4px;">
        ${showWorkers ? iconSpanHtml("check", { size: 11 }) : iconSpanHtml("plus", { size: 11 })} Workers
      </button>
      <button id="fv-toggle-ingress" type="button" class="btn btn-sm ${showIngress ? "" : "btn-ghost"}" style="padding:3px 7px;font-size:0.69rem;white-space:nowrap;display:inline-flex;align-items:center;gap:4px;">
        ${showIngress ? iconSpanHtml("check", { size: 11 }) : iconSpanHtml("plus", { size: 11 })} Substrates
      </button>
      <button id="fv-toggle-inactive" type="button" class="btn btn-sm ${showInactive ? "" : "btn-ghost"}" style="padding:3px 7px;font-size:0.69rem;white-space:nowrap;display:inline-flex;align-items:center;gap:4px;" title="Show stopped containers, disabled engines, and non-boot-preset local engines">
        ${iconSpanHtml("eye", { size: 11 })} Show Inactive${!showInactive && hiddenInactiveCount > 0 ? ` (${hiddenInactiveCount})` : ""}
      </button>
      ${["5m", "15m", "60m", "24h"].map(w => `
        <button type="button" class="btn btn-sm ${baselineWindow === w ? "" : "btn-ghost"}" data-bwin="${w}" style="padding:2px 6px;font-size:0.68rem;white-space:nowrap;">${w}</button>
      `).join("")}
      <button id="fv-refresh-btn" type="button" class="btn btn-sm btn-ghost" style="padding:2px 7px;white-space:nowrap;display:inline-flex;align-items:center;" title="Refresh">${iconSpanHtml("refresh-cw", { size: 12 })}</button>
    `;
    hydrateSvgIcons(tb);

    tb.querySelector("#fv-refresh-btn").addEventListener("click", loadSnapshot);
    tb.querySelector("#fv-color-mode-btn").addEventListener("click", () => {
      colorMode = colorMode === "target" ? "domain" : "target";
      particles = [];
      updateDynamicRegions();
      spawnParticlesFromFlows();
    });
    tb.querySelector("#fv-toggle-workers").addEventListener("click", () => {
      showWorkers = !showWorkers;
      updateDynamicRegions();
      spawnParticlesFromFlows();
    });
    tb.querySelector("#fv-toggle-ingress").addEventListener("click", () => {
      showIngress = !showIngress;
      updateDynamicRegions();
      spawnParticlesFromFlows();
    });
    tb.querySelector("#fv-toggle-inactive")?.addEventListener("click", () => {
      showInactive = !showInactive;
      updateDynamicRegions();
      spawnParticlesFromFlows();
    });
    tb.querySelectorAll("[data-bwin]").forEach(btn => {
      btn.addEventListener("click", () => {
        baselineWindow = btn.dataset.bwin;
        updateDynamicRegions();
      });
    });

    const rawDomains = Array.isArray(snapshot.domains) ? snapshot.domains : [];
    const fallbackDomains = [];
    if (rawDomains.length === 0) {
      const seenDoms = new Set();
      for (const item of [...(Array.isArray(snapshot.traffic) ? snapshot.traffic : []), ...(Array.isArray(snapshot.recent_flows) ? snapshot.recent_flows : [])]) {
        const dSlug = item && item.domain ? String(item.domain) : "";
        if (!dSlug || seenDoms.has(dSlug)) continue;
        seenDoms.add(dSlug);
        fallbackDomains.push({ domain: dSlug, color: domColor(dSlug), title: dSlug });
      }
    }
    const legendDomains = (rawDomains.length > 0 ? rawDomains : fallbackDomains)
      .filter(d => d && d.domain)
      .map(d => ({
        color: sanitizeCssColor(d.color, domColor(d.domain)),
        label: `${d.domain}.*`,
        title: `${d.title || d.domain}${d.workflow_count != null ? ` (${d.workflow_count} workflows)` : ""}`
      }));

    const legendItems = colorMode === "target" ? dynamicTargetLegend : legendDomains;
    container.querySelector("#fv-legend-bar").innerHTML = `
      <span style="font-size:0.67rem;color:var(--muted);font-weight:700;margin-right:2px;">
        ${colorMode === "target" ? "SUBSTRATE & WORKER DOTS:" : "DOMAIN DOTS:"}
      </span>
      ${legendItems.map(item => `
        <span title="${escapeHtml(item.title || item.label)}" style="display:inline-flex;align-items:center;gap:5px;padding:2px 7px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:999px;font-size:0.68rem;font-family:monospace;color:var(--text);">
          <span style="width:8px;height:8px;border-radius:50%;background:${item.color};"></span>
          ${escapeHtml(item.label)}
        </span>
      `).join("")}
    `;

    const selMetrics = selectedNode ? selectedNode.metrics : { currentOpsMin: 0, avgPerMin: 0, totalWindowHits: 0, errors1h: 0, isSpike: false };
    const selNodeColor = sanitizeCssColor(selectedNode?.color, infoHex);
    container.querySelector("#fv-inspector-pane").innerHTML = `
      <div class="sec-hdr"><span>SELECTED NODE TELEMETRY (${escapeHtml(baselineWindow)})</span></div>
      ${selectedNode ? `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
          <div style="display:flex;align-items:center;gap:9px;">
            <div style="width:40px;height:40px;border-radius:10px;background:var(--bg-elevated);border:1px solid ${selNodeColor};display:flex;align-items:center;justify-content:center;font-size:1.3rem;">
              ${escapeHtml(selectedNode.icon)}
            </div>
            <div>
              <div style="font-weight:800;font-size:0.86rem;font-family:monospace;color:${selNodeColor};">${escapeHtml(selectedNode.label)}</div>
              <div style="font-size:0.68rem;color:var(--muted);">
                ${selectedNode.isLogicalDomain
                  ? "Logical Workflow Domain • ● Active DCG Runtime"
                  : (selectedNode.isSatellite
                    ? (selectedNode.isEdgeProxy && selectedNode.slug === "caddy"
                      ? `DMZ TLS Reverse Proxy • Fronts WAN Gateways • ${selectedNode.online ? "● Online" : "○ Offline"}`
                      : (selectedNode.parentId === "sub_ekv"
                        ? `Air-Gapped Gateway Worker • Tethered via ekv (bus) • ${selectedNode.online ? "● Online" : "○ Offline"}`
                        : (selectedNode.parentId === "sub_database" || selectedNode.id === "worker_postgres"
                          ? `Tethered Worker of database • ${selectedNode.online ? "● Online" : "○ Offline"}`
                          : `Tethered Worker of ${(selectedNode.parentId || "workflow").replace("sub_", "")}${selectedNode.isVirtual ? " • ⧉ Virtual (remote profile)" : (selectedNode.online ? " • ● Online" : " • ○ Offline")}`)))
                    : `Tier ${selectedNode.tierNumber || (selectedNode.echelon === 0 ? 2 : 1)} Substrate • ${selectedNode.notDeployed ? "◌ Not deployed on this instance" : (selectedNode.isVirtual ? "⧉ Virtual (remote profile)" : (selectedNode.online ? "● Online" : "○ Offline"))}`)}
              </div>
            </div>
          </div>
        </div>
        <div style="font-size:0.73rem;color:var(--text);padding:7px 9px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;line-height:1.4;">
          ${selectedNode.isLogicalDomain
            ? `Logical DCG workflow domain orchestrating workflows under <code>${selectedNode.slug}.*</code>. Executed natively on the workflow substrate without a standalone container daemon.`
            : escapeHtml(selectedNode.title || "")}
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;font-family:monospace;">
          <div style="padding:7px 9px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
            <div style="font-size:0.64rem;color:var(--muted);">LIVE VELOCITY</div>
            <div style="font-size:0.9rem;font-weight:800;color:var(--status-info);">${selMetrics.currentOpsMin} ops/m</div>
          </div>
          <div style="padding:7px 9px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
            <div style="font-size:0.64rem;color:var(--muted);">${escapeHtml(baselineWindow.toUpperCase())} BASELINE AVG</div>
            <div style="font-size:0.9rem;font-weight:800;color:var(--status-success);">${selMetrics.avgPerMin} ops/m</div>
          </div>
          <div style="padding:7px 9px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
            <div style="font-size:0.64rem;color:var(--muted);">${escapeHtml(baselineWindow.toUpperCase())} TOTAL OPS</div>
            <div style="font-size:0.86rem;font-weight:700;">${selMetrics.totalWindowHits}</div>
          </div>
          <div style="padding:7px 9px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;">
            <div style="font-size:0.64rem;color:var(--muted);">1H ERRORS</div>
            <div style="font-size:0.86rem;font-weight:700;color:${selMetrics.errors1h > 0 ? "var(--status-danger)" : "var(--muted)"};">${selMetrics.errors1h}</div>
          </div>
        </div>
      ` : ""}
    `;

    if (flowListEl) {
      flowListEl.innerHTML = snapshot.recent_flows.slice(0, 12).map(f => {
        const c = domColor(f.domain);
        return `
          <div style="padding:6px 8px;background:var(--bg-panel);border:1px solid var(--border);border-left:3px solid ${c};border-radius:5px;display:flex;justify-content:space-between;align-items:center;font-size:0.7rem;font-family:monospace;">
            <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
              <b style="color:${c};">${escapeHtml(f.class_path)}</b>
              <div style="font-size:0.64rem;color:var(--muted);">via ${escapeHtml(f.surface)}</div>
            </div>
            <span style="font-size:0.64rem;color:${f.status === "completed" ? "var(--status-success)" : (f.status === "failed" ? "var(--status-danger)" : "var(--status-warn)")};">${escapeHtml(f.status)}</span>
          </div>
        `;
      }).join("") || `<div style="font-size:0.73rem;color:var(--muted);">No recent flows recorded.</div>`;
      flowListEl.scrollTop = savedFlowScroll;
    }
  }

  return {
    mount(el) {
      container = el;
      shellMounted = false;
      mountShellOnce();
      updateDynamicRegions();
      loadSnapshot();
      startAnimationLoop();
      if (typeof unsubTheme === "function") unsubTheme();
      unsubTheme = (bus && typeof bus.on === "function") ? bus.on("portal:theme:changed", () => {
        if (container && container.isConnected) updateDynamicRegions();
      }) : null;
      pollTimer = setInterval(() => {
        if (container && container.isConnected) loadSnapshot();
      }, 10000);
    },
    unmount() {
      if (pollTimer) clearInterval(pollTimer);
      if (animFrame) cancelAnimationFrame(animFrame);
      pollTimer = null;
      animFrame = null;
      if (resizeObs) {
        try { resizeObs.disconnect(); } catch (_) {}
        resizeObs = null;
      }
      if (windowResizeHandler) {
        window.removeEventListener("resize", windowResizeHandler);
        windowResizeHandler = null;
      }
      if (windowMouseMoveHandler) {
        window.removeEventListener("mousemove", windowMouseMoveHandler);
        windowMouseMoveHandler = null;
      }
      if (windowMouseUpHandler) {
        window.removeEventListener("mouseup", windowMouseUpHandler);
        windowMouseUpHandler = null;
      }
      if (typeof unsubTheme === "function") unsubTheme();
      unsubTheme = null;
      shellMounted = false;
      container = null;
    }
  };
}

// ─── 3. SYSTEM LOG STREAM (ui.system.logs — Immediate Mount Load + Scroll Preservation) ─
export function createSystemLogsModule({ client, bus }) {
  let container = null;
  let activeTab = bus.getState("systemLogsTab") || "dcg"; // "dcg" | "substrate"

  // DCG Execution Stream State (60 runs limit untouched)
  let logs = [];
  let statusFacet = "all";
  let searchQuery = "";
  let autoPoll = true;
  let inFlight = false;

  // Substrate / Runtime Logs State
  let substrateContainers = [];
  let selectedSubstrate = "";
  let selectedTail = 200;
  let substrateLogs = "";
  let substrateSearchQuery = "";
  let substrateAutoPoll = true;
  let substrateInFlight = false;

  let pollTimer = null;
  let shellMounted = false;
  let containersLoadPromise = null;
  let containersLoading = false;
  let containersLoadError = "";
  let unsubTopology = null;
  let unsubFilter = null;
  let unsubTabState = null;

  async function loadLogs() {
    if (!container || (typeof document !== "undefined" && document.hidden) || inFlight) return;
    inFlight = true;
    try {
      const resp = await client.call("system/logs/query", {});
      const data = client.unwrapResult(resp) || {};
      logs = Array.isArray(data.logs) ? data.logs : [];
      updateLogRowsOnly();
    } finally {
      inFlight = false;
    }
  }

  async function loadSubstrateContainers({ force = false } = {}) {
    if (!force && substrateContainers.length) return substrateContainers;
    if (containersLoadPromise) return containersLoadPromise;
    containersLoading = true;
    containersLoadError = "";
    if (container && shellMounted && activeTab === "substrate") {
      updateToolbar();
    }
    containersLoadPromise = (async () => {
      try {
        const resp = await client.call("system/hypervisor/status", {});
        const data = client.unwrapResult(resp);
        if (data === null || data === undefined) {
          throw new Error(resp?.error || resp?.detail || "Failed to load runtime containers");
        }
        const cList = extractContainersList(data.containers ?? data);
        const names = Array.from(
          new Set(cList.map(c => containerName(c)).filter(Boolean))
        ).sort((a, b) => a.localeCompare(b));
        substrateContainers = names;
        if (!names.length) {
          selectedSubstrate = "";
        } else if (!selectedSubstrate || !names.includes(selectedSubstrate)) {
          selectedSubstrate = names.find(c => c.includes("workflow")) || names[0] || "";
        }
        return substrateContainers;
      } catch (err) {
        containersLoadError = err?.message || String(err);
        if (!substrateContainers.length) {
          selectedSubstrate = "";
        }
        return substrateContainers;
      } finally {
        containersLoading = false;
        containersLoadPromise = null;
        if (container && shellMounted && activeTab === "substrate") {
          updateToolbar();
        }
      }
    })();
    return containersLoadPromise;
  }

  async function initSubstrateView({ refreshContainers = false } = {}) {
    const alreadyLoaded = substrateContainers.length > 0 && !refreshContainers && !containersLoadPromise;
    if (!alreadyLoaded) {
      if (containersLoadPromise && container && shellMounted && activeTab === "substrate") {
        updateToolbar();
      }
      await loadSubstrateContainers({ force: refreshContainers });
    } else if (container && shellMounted && activeTab === "substrate") {
      updateToolbar();
    }
    if (!container || activeTab !== "substrate") return;
    await loadSubstrateLogs({ ensureContainers: false });
  }

  async function loadSubstrateLogs({ ensureContainers = true } = {}) {
    if (!container || (typeof document !== "undefined" && document.hidden) || substrateInFlight) return;
    if (ensureContainers && (!substrateContainers.length || !selectedSubstrate)) {
      await loadSubstrateContainers({ force: !substrateContainers.length });
    }
    if (!selectedSubstrate) {
      substrateLogs = containersLoadError
        ? `[Error loading runtime containers]: ${containersLoadError}`
        : "";
      renderSubstrateLogs();
      return;
    }
    substrateInFlight = true;
    try {
      const resp = await client.call("system/hypervisor/logs", {
        container: selectedSubstrate,
        tail: parseInt(selectedTail, 10) || 200
      });
      const data = client.unwrapResult(resp) || {};
      substrateLogs = typeof data === "string" ? data : (data.logs || "");
      renderSubstrateLogs();
    } catch (err) {
      substrateLogs = `[Error loading logs for ${selectedSubstrate}]: ${err.message || err}`;
      renderSubstrateLogs();
    } finally {
      substrateInFlight = false;
    }
  }

  function renderSubstrateBanner() {
    if (!container) return;
    const bannerEl = container.querySelector("#sl-sub-banner");
    if (!bannerEl) return;
    bannerEl.textContent = `Viewing logs for: ${selectedSubstrate || "(no container selected)"} (last ${selectedTail} lines)`;
  }

  function renderSubstrateLogs() {
    if (!container) return;
    renderSubstrateBanner();
    const consoleEl = container.querySelector("#sl-sub-console");
    if (!consoleEl) return;
    const isAtBottom = (consoleEl.scrollHeight - consoleEl.scrollTop) <= (consoleEl.clientHeight + 40);
    const savedScrollTop = consoleEl.scrollTop;

    let text = substrateLogs;
    if (substrateSearchQuery) {
      const q = substrateSearchQuery.toLowerCase();
      text = text.split("\n").filter(l => l.toLowerCase().includes(q)).join("\n");
    }
    consoleEl.textContent = text || `(No log output returned for ${selectedSubstrate || "container"})`;
    if (isAtBottom) {
      consoleEl.scrollTop = consoleEl.scrollHeight;
    } else {
      consoleEl.scrollTop = savedScrollTop;
    }
  }

  function mountLogShellOnce() {
    if (!container) return;
    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:0;gap:0;overflow:hidden;">
        <div class="flock-ws-only-hdr" style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;padding:8px 12px;background:var(--bg-panel);border-bottom:1px solid var(--border);flex-shrink:0;">
          <div>
            <div style="font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;">${iconSpanHtml("file-text", { size: 15 })} System Log Stream</div>
            <div style="font-size:0.72rem;color:var(--muted);">DCG Workflow Execution &amp; Live Container Runtime Logs</div>
          </div>
        </div>
        <div class="flock-page-toolbar">
          <div style="display:flex;align-items:center;gap:6px;">
            <button id="sl-tab-dcg" type="button" class="btn btn-sm ${activeTab === "dcg" ? "" : "btn-ghost"}" style="font-weight:700;display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("file-text", { size: 12 })} DCG Execution Stream</button>
            <button id="sl-tab-sub" type="button" class="btn btn-sm ${activeTab === "substrate" ? "" : "btn-ghost"}" style="font-weight:700;display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("terminal", { size: 12 })} Substrate Logs</button>
          </div>
          <div id="sl-toolbar" style="display:flex;gap:4px;align-items:center;flex-wrap:wrap;"></div>
        </div>

        <div id="sl-dcg-view" style="display:${activeTab === "dcg" ? "flex" : "none"};flex-direction:column;flex:1;min-height:0;gap:8px;overflow:hidden;padding:10px 12px;">
          <input id="sl-search" type="text" value="${escapeHtml(searchQuery)}" placeholder="Filter logs by class_path, run_id, principal_id, or error message..." style="width:100%;box-sizing:border-box;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:5px 9px;border-radius:6px;font-size:0.75rem;" />
          <div id="sl-log-scroll" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:5px;"></div>
        </div>

        <div id="sl-sub-view" style="display:${activeTab === "substrate" ? "flex" : "none"};flex-direction:column;flex:1;min-height:0;gap:6px;overflow:hidden;padding:10px 12px;">
          <div id="sl-sub-controls" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:2px 0;"></div>
          <div id="sl-sub-banner" style="padding:4px 9px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:5px;font-family:monospace;font-size:0.72rem;color:var(--accent-text);font-weight:700;"></div>
          <pre id="sl-sub-console" style="flex:1;overflow-y:auto;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;padding:10px;font-family:monospace;font-size:0.73rem;color:var(--code-text);line-height:1.45;white-space:pre-wrap;margin:0;"></pre>
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    container.querySelector("#sl-tab-dcg").addEventListener("click", () => {
      activeTab = "dcg";
      bus.setState("systemLogsTab", activeTab);
      updateTabDisplay();
      updateToolbar();
      loadLogs();
    });

    container.querySelector("#sl-tab-sub").addEventListener("click", async () => {
      activeTab = "substrate";
      bus.setState("systemLogsTab", activeTab);
      updateTabDisplay();
      await initSubstrateView();
    });

    if (typeof unsubTopology === "function") unsubTopology();
    unsubTopology = bus.on("topology:node_selected", async (node) => {
      if (!container) return;
      if (!substrateContainers.length) await loadSubstrateContainers();
      if (!container || !node) return;
      
      const rawContainer = String(node.container || "");
      const shortContainer = rawContainer.replace(/^[^_]+_/, "");
      const slug = String(node.slug || "").toLowerCase();
      
      const matched = substrateContainers.find(c =>
        c === rawContainer ||
        (shortContainer && (c === shortContainer || c.endsWith("_" + shortContainer))) ||
        (slug && (c.endsWith("_" + slug) || c.includes("_" + slug)))
      );

      if (matched) {
        selectedSubstrate = matched;
        const selEl = container.querySelector("#sl-sub-select");
        if (selEl) selEl.value = matched;
        renderSubstrateBanner();
        if (activeTab === "substrate") {
          loadSubstrateLogs({ ensureContainers: false });
        }
      }
    });

    const sInp = container.querySelector("#sl-search");
    sInp.addEventListener("input", () => {
      searchQuery = sInp.value;
      updateLogRowsOnly();
    });

    shellMounted = true;
    updateToolbar();
  }

  function updateTabDisplay() {
    if (!container) return;
    const tabDcg = container.querySelector("#sl-tab-dcg");
    const tabSub = container.querySelector("#sl-tab-sub");
    const viewDcg = container.querySelector("#sl-dcg-view");
    const viewSub = container.querySelector("#sl-sub-view");

    if (tabDcg) tabDcg.className = `btn btn-sm ${activeTab === "dcg" ? "" : "btn-ghost"}`;
    if (tabSub) tabSub.className = `btn btn-sm ${activeTab === "substrate" ? "" : "btn-ghost"}`;
    if (viewDcg) viewDcg.style.display = activeTab === "dcg" ? "flex" : "none";
    if (viewSub) viewSub.style.display = activeTab === "substrate" ? "flex" : "none";
  }

  function updateToolbar() {
    if (!container) return;
    const tb = container.querySelector("#sl-toolbar");
    if (!tb) return;

    if (activeTab === "dcg") {
      tb.innerHTML = `
        <button type="button" class="btn btn-sm ${statusFacet === "all" ? "" : "btn-ghost"}" data-lfacet="all">All (${logs.length})</button>
        <button type="button" class="btn btn-sm ${statusFacet === "completed" ? "" : "btn-ghost"}" data-lfacet="completed">Completed</button>
        <button type="button" class="btn btn-sm ${statusFacet === "waiting_approval" ? "" : "btn-ghost"}" data-lfacet="waiting_approval">HITL Gate</button>
        <button type="button" class="btn btn-sm ${statusFacet === "failed" ? "" : "btn-ghost"}" data-lfacet="failed">Failed</button>
        <button id="sl-poll-btn" type="button" class="btn btn-sm ${autoPoll ? "btn-ok" : "btn-ghost"}" style="display:inline-flex;align-items:center;gap:4px;">${autoPoll ? `${iconSpanHtml("activity", { size: 11 })} Live` : `${iconSpanHtml("pause", { size: 11 })} Paused`}</button>
        <button id="sl-refresh-btn" type="button" class="btn btn-sm btn-ghost" style="display:inline-flex;align-items:center;" title="Refresh">${iconSpanHtml("refresh-cw", { size: 12 })}</button>
      `;
      hydrateSvgIcons(tb);

      tb.querySelector("#sl-refresh-btn")?.addEventListener("click", loadLogs);
      tb.querySelector("#sl-poll-btn")?.addEventListener("click", () => {
        autoPoll = !autoPoll;
        updateToolbar();
      });
      tb.querySelectorAll("[data-lfacet]").forEach(btn => {
        btn.addEventListener("click", () => {
          statusFacet = btn.dataset.lfacet;
          updateToolbar();
          updateLogRowsOnly();
        });
      });
    } else {
      tb.innerHTML = "";
      const subControls = container.querySelector("#sl-sub-controls");
      if (subControls) {
        const optionsHtml = substrateContainers.map(c => `
          <option value="${escapeHtml(c)}" ${c === selectedSubstrate ? "selected" : ""}>${escapeHtml(c)}</option>
        `).join("");

        subControls.innerHTML = `
          <label style="font-size:0.71rem;color:var(--muted);font-weight:700;">Runtime:</label>
          <select id="sl-sub-select" style="background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:3px 7px;border-radius:4px;font-size:0.72rem;font-family:monospace;">
            ${optionsHtml || `<option value="">${containersLoading ? "(Loading runtimes...)" : "(No runtimes)"}</option>`}
          </select>
          <select id="sl-tail-select" style="background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:3px 7px;border-radius:4px;font-size:0.72rem;font-family:monospace;">
            <option value="100" ${selectedTail === 100 ? "selected" : ""}>100 lines</option>
            <option value="200" ${selectedTail === 200 ? "selected" : ""}>200 lines</option>
            <option value="500" ${selectedTail === 500 ? "selected" : ""}>500 lines</option>
          </select>
          <button id="sl-sub-poll" type="button" class="btn btn-sm ${substrateAutoPoll ? "btn-ok" : "btn-ghost"}" style="padding:2px 7px;font-size:0.7rem;display:inline-flex;align-items:center;gap:4px;">${substrateAutoPoll ? `${iconSpanHtml("activity", { size: 11 })} Live` : `${iconSpanHtml("pause", { size: 11 })} Paused`}</button>
          <button id="sl-sub-refresh" type="button" class="btn btn-sm btn-ghost" style="padding:2px 7px;font-size:0.7rem;display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("refresh-cw", { size: 11 })} Refresh</button>
          <input id="sl-sub-search" type="text" value="${escapeHtml(substrateSearchQuery)}" placeholder="Filter substrate log lines in view..." style="flex:1;min-width:180px;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:3px 7px;border-radius:4px;font-size:0.72rem;" />
        `;
        hydrateSvgIcons(subControls);

        subControls.querySelector("#sl-sub-select")?.addEventListener("change", (e) => {
          selectedSubstrate = e.target.value;
          renderSubstrateBanner();
          loadSubstrateLogs({ ensureContainers: false });
        });

        subControls.querySelector("#sl-tail-select")?.addEventListener("change", (e) => {
          selectedTail = parseInt(e.target.value, 10) || 200;
          renderSubstrateBanner();
          loadSubstrateLogs({ ensureContainers: false });
        });

        subControls.querySelector("#sl-sub-poll")?.addEventListener("click", () => {
          substrateAutoPoll = !substrateAutoPoll;
          updateToolbar();
        });

        subControls.querySelector("#sl-sub-refresh")?.addEventListener("click", () => {
          initSubstrateView({ refreshContainers: !substrateContainers.length });
        });

        const subInp = subControls.querySelector("#sl-sub-search");
        subInp?.addEventListener("input", () => {
          substrateSearchQuery = subInp.value;
          renderSubstrateLogs();
        });
      }
      renderSubstrateBanner();
    }
  }

  function updateLogRowsOnly() {
    if (!container) return;
    if (!shellMounted) mountLogShellOnce();
    if (activeTab === "dcg") updateToolbar();

    const scrollEl = container.querySelector("#sl-log-scroll");
    const savedScrollTop = scrollEl ? scrollEl.scrollTop : 0;

    const filtered = logs.filter(row => {
      if (statusFacet !== "all" && row.status !== statusFacet) return false;
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      return (
        String(row.class_path || "").toLowerCase().includes(q) ||
        String(row.run_id || "").toLowerCase().includes(q) ||
        String(row.principal_id || "").toLowerCase().includes(q) ||
        String(row.error_message || "").toLowerCase().includes(q)
      );
    });

    const rowsHtml = filtered.map(r => {
      const ts = formatDateTime(r.updated_at || r.created_at);
      const statusColor = r.status === "completed"
        ? "var(--status-success)"
        : (r.status === "failed" ? "var(--status-danger)" : (r.status === "waiting_approval" ? "var(--status-warn)" : "var(--status-info)"));
      const statusBg = r.status === "completed"
        ? "var(--status-success-bg)"
        : (r.status === "failed" ? "var(--status-danger-bg)" : (r.status === "waiting_approval" ? "var(--status-warn-bg)" : "var(--status-info-bg)"));
      const steps = Array.isArray(r.executed_steps) ? r.executed_steps : [];
      const stepSummary = steps.length ? steps.join(" → ") : "";
      return `
        <div style="padding:7px 10px;background:var(--bg-card);border:1px solid var(--border);border-left:3px solid ${statusColor};border-radius:6px;display:flex;flex-direction:column;gap:3px;font-size:0.74rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:8px;">
              <span style="font-family:monospace;font-size:0.71rem;color:var(--muted);">${escapeHtml(ts)}</span>
              <span style="font-family:monospace;font-weight:700;color:var(--accent-text);">${escapeHtml(r.class_path || "workflow")}</span>
              <span style="font-family:monospace;font-size:0.67rem;padding:1px 6px;border-radius:999px;background:${statusBg};color:${statusColor};font-weight:700;">
                ${escapeHtml(String(r.status || "").toUpperCase())}
              </span>
            </div>
            <div style="font-family:monospace;font-size:0.69rem;color:var(--muted);">
              caller: <b style="color:var(--text);">${escapeHtml(r.principal_id)}</b> (${escapeHtml(r.surface)}) • <code>${escapeHtml(r.run_id)}</code>
            </div>
          </div>
          ${stepSummary ? `<div style="font-family:monospace;font-size:0.68rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:flex;align-items:center;gap:4px;">${iconSpanHtml("zap", { size: 11 })} steps: ${escapeHtml(stepSummary)}</div>` : ""}
          ${r.error_message ? `<div style="font-family:monospace;font-size:0.71rem;color:var(--status-danger);margin-top:2px;display:flex;align-items:flex-start;gap:4px;">${iconSpanHtml("alert-triangle", { size: 11 })} <span>${escapeHtml(r.error_message)}</span></div>` : ""}
          ${r.approval_id ? `<div style="font-family:monospace;font-size:0.71rem;color:var(--status-warn);margin-top:2px;display:flex;align-items:center;gap:4px;">${iconSpanHtml("pause", { size: 11 })} Suspended at step <b>${escapeHtml(r.suspended_step_id || "")}</b> (ticket: ${escapeHtml(r.approval_id)})</div>` : ""}
        </div>
      `;
    }).join("");

    if (scrollEl) {
      scrollEl.innerHTML = rowsHtml || `<div style="padding:12px;color:var(--muted);font-size:0.76rem;">No log entries match filter.</div>`;
      hydrateSvgIcons(scrollEl);
      scrollEl.scrollTop = savedScrollTop;
    }
  }

  return {
    mount(el) {
      if (pollTimer) clearInterval(pollTimer);
      container = el;
      shellMounted = false;
      containersLoadError = "";
      activeTab = bus.getState("systemLogsTab") || activeTab || "dcg";
      mountLogShellOnce();
      if (activeTab === "substrate") {
        initSubstrateView({ refreshContainers: true });
      } else {
        loadLogs();
        loadSubstrateContainers();
      }
      if (typeof unsubFilter === "function") unsubFilter();
      unsubFilter = bus.on("logs:filter", ({ status, query } = {}) => {
        if (status) statusFacet = status;
        if (query !== undefined) searchQuery = query;
        updateLogRowsOnly();
      });
      if (typeof unsubTabState === "function") unsubTabState();
      unsubTabState = bus.on("state:systemLogsTab", (tabVal) => {
        if (!container || (tabVal !== "substrate" && tabVal !== "dcg") || tabVal === activeTab) return;
        activeTab = tabVal;
        updateTabDisplay();
        if (activeTab === "substrate") {
          initSubstrateView();
        } else {
          updateToolbar();
          loadLogs();
        }
      });
      pollTimer = setInterval(() => {
        if (!container || !container.isConnected) return;
        if (activeTab === "dcg" && autoPoll) {
          loadLogs();
        } else if (activeTab === "substrate" && substrateAutoPoll) {
          loadSubstrateLogs();
        }
      }, 5000);
    },
    unmount() {
      if (pollTimer) clearInterval(pollTimer);
      pollTimer = null;
      if (typeof unsubTopology === "function") unsubTopology();
      unsubTopology = null;
      if (typeof unsubFilter === "function") unsubFilter();
      unsubFilter = null;
      if (typeof unsubTabState === "function") unsubTabState();
      unsubTabState = null;
      shellMounted = false;
      container = null;
    }
  };
}
