// SPDX-License-Identifier: Apache-2.0
import {
  escapeHtml,
  formatDateTime,
  showPortalToast,
  unwrapClientOrThrow
} from "../crypto_edge.js?v=1796500048";
import {
  buildEdgeSelectSql,
  buildRuntimeTableSelectSql,
  buildSelectSql,
  projectionFor,
  schemaKey,
  schemaLabel
} from "../graph_sql_snippets.js?v=1796500048";
import { buildInferenceTargetOptionsHtml } from "./cognition_workpools.js?v=1796500048";
import { uiConfirm, uiPrompt, uiToast } from "../ui_chrome.js?v=1796500048";
import { createSvgIcon, iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500048";

let activeInspectorClient = null;

export function isJsonSchemaObject(schema) {
  if (!schema || typeof schema !== "object" || Array.isArray(schema)) return false;
  if (schema.type === "object") return true;
  if (
    schema.properties &&
    typeof schema.properties === "object" &&
    !Array.isArray(schema.properties) &&
    (schema.type === undefined || typeof schema.type === "string")
  ) {
    return true;
  }
  if (Array.isArray(schema.required) && schema.type === undefined) return true;
  return false;
}

export function unwrapSchemaProperties(schema) {
  const s = schema && typeof schema === "object" && !Array.isArray(schema) ? schema : {};
  const jsonSchema = isJsonSchemaObject(s);
  const props = jsonSchema
    ? (s.properties && typeof s.properties === "object" && !Array.isArray(s.properties) ? s.properties : {})
    : s;
  const req = new Set(Array.isArray(s.required) ? s.required.map(k => String(k)) : []);
  return {
    isJsonSchema: jsonSchema,
    properties: props,
    required: req,
    entries: Object.entries(props)
  };
}

export const WORKFLOW_CALL_META_KEYS = [
  "class_path", "tag_or_id", "workflow", "workflow_tag", "workflow_id",
  "detached", "background", "sync", "output_key"
];
const WORKFLOW_CALL_TARGET_KEYS = [
  "class_path", "tag_or_id", "workflow", "workflow_tag", "workflow_id", "target_workflow"
];

function isPlainObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}

/**
 * Resolve a workflow deterministically from a target class_path, workflow_id, or unambiguous tag.
 * Dotted class_paths (e.g. "cognition.profile.list", "tracker.ticket.get") never fall back to bare leaf tags or node_ids.
 */
export function findWorkflowByTarget(workflows, target) {
  const list = Array.isArray(workflows) ? workflows : [];
  const t = String(target || "").trim();
  if (!t) return null;

  const byExactCp = list.find(
    w =>
      w &&
      (w.class_path === t ||
        w._server_class_path === t ||
        w._original_class_path === t)
  );
  if (byExactCp) return byExactCp;

  if (t.includes(".")) {
    return (
      list.find(w => {
        if (!w) return false;
        const wTag = String(w.tag || "").trim();
        if (wTag.includes(".") && wTag === t) return true;
        const wId = String(w.workflow_id || "").trim();
        return wId.includes(".") && wId === t;
      }) || null
    );
  }

  const byId = list.find(
    w => w && (w.workflow_id === t || w.node_id === t)
  );
  if (byId) return byId;

  const tagMatches = list.filter(w => w && String(w.tag || "").trim() === t);
  return tagMatches.length === 1 ? tagMatches[0] : null;
}

/**
 * Determine whether a telemetry run/trace belongs to a specific workflow definition.
 * Prefers exact dotted class_path comparison; never collapses distinct workflows sharing a leaf tag like "list" or "get".
 */
export function matchesRunToWorkflow(run, wf) {
  if (!run || !wf) return false;
  const runCp = String(run.class_path || "").trim();
  const runWfTag = String(run.workflow_tag || "").trim();
  const runDotted = runCp.includes(".")
    ? runCp
    : (runWfTag.includes(".") ? runWfTag : "");
  const wfCps = [wf.class_path, wf._server_class_path, wf._original_class_path]
    .map(v => String(v || "").trim())
    .filter(Boolean);

  if (runDotted) {
    if (wfCps.length > 0) return wfCps.includes(runDotted);
    const wfTag = String(wf.tag || "").trim();
    return wfTag.includes(".") && wfTag === runDotted;
  }

  const runWfId = String(run.workflow_id || "").trim();
  const wfIds = [wf.workflow_id, wf.node_id]
    .map(v => String(v || "").trim())
    .filter(Boolean);
  if (runWfId) {
    if (runWfId.includes(".") && wfCps.length > 0) return wfCps.includes(runWfId);
    if (wfIds.length > 0) return wfIds.includes(runWfId);
  }

  if (runCp && wfCps.length > 0) {
    return wfCps.includes(runCp);
  }

  const runTag = String(run.tag || runWfTag || "").trim();
  const wfTag = String(wf.tag || "").trim();
  if (!runTag || !wfTag) return false;
  if (runTag.includes(".")) return wfCps.includes(runTag);
  if (!run.domain || !wf.domain || run.domain !== wf.domain) return false;
  return runTag === wfTag;
}

// Target workflow of a workflow_call step: canonical `class_path`, runtime aliases accepted.
export function resolveWorkflowCallTarget(step) {
  const s = isPlainObject(step) ? step : {};
  const p = isPlainObject(s.params) ? s.params : {};
  for (const src of [s, p]) {
    for (const k of WORKFLOW_CALL_TARGET_KEYS) {
      const v = src[k];
      if (typeof v === "string" && v.trim()) return { target: v.trim(), key: k, inParams: src === p };
    }
  }
  return { target: "", key: "class_path", inParams: false };
}

// Input container of a workflow_call step: canonical `context`, then `inputs`, then `params`.
export function resolveWorkflowCallInputs(step) {
  const s = isPlainObject(step) ? step : {};
  if (isPlainObject(s.context)) return { obj: s.context, key: "context" };
  if (isPlainObject(s.inputs)) return { obj: s.inputs, key: "inputs" };
  const p = isPlainObject(s.params) ? s.params : {};
  const obj = {};
  for (const [k, v] of Object.entries(p)) {
    if (!WORKFLOW_CALL_META_KEYS.includes(k)) obj[k] = v;
  }
  return { obj, key: "params" };
}

// Writes one input key back into the container the step already uses (creates `context` when none exists).
export function setWorkflowCallInput(step, name, value) {
  const { key } = resolveWorkflowCallInputs(step);
  if (!isPlainObject(step[key])) step[key] = {};
  if (value === undefined) delete step[key][name];
  else step[key][name] = value;
}

export function setWorkflowCallTarget(step, value) {
  const { key, inParams } = resolveWorkflowCallTarget(step);
  if (inParams && isPlainObject(step.params)) step.params[key] = value;
  else step[key] = value;
}

export function wrapSchemaProperties(originalSchema, nextProps) {
  const cleanProps = nextProps && typeof nextProps === "object" && !Array.isArray(nextProps) ? { ...nextProps } : {};
  if (isJsonSchemaObject(originalSchema)) {
    const out = {
      ...originalSchema,
      type: originalSchema.type || "object",
      properties: cleanProps
    };
    if (Array.isArray(originalSchema.required)) {
      out.required = originalSchema.required.filter(k => Object.prototype.hasOwnProperty.call(cleanProps, k));
    }
    return out;
  }
  return cleanProps;
}

export const GATEWAY_WORKFLOW_TARGETS = new Set([
  "http.gateway.launch",
  "http.gateway.stop",
  "wf_http_gateway_launch",
  "wf_http_gateway_stop"
]);

export function resolveGatewayWorkersFromBus(bus) {
  const byCp = new Map();
  const fromStudio = bus?.getState?.("studioGatewayWorkers", []);
  const fromCatalog = bus?.getState?.("catalogNodes", []);
  const policyByCp = new Map();
  if (Array.isArray(fromCatalog)) {
    for (const node of fromCatalog) {
      if (!node || !node.class_path) continue;
      const d =
        typeof node.data === "string"
          ? (() => { try { return JSON.parse(node.data); } catch (_) { return {}; } })()
          : (node.data || {});
      policyByCp.set(String(node.class_path), d);
    }
  }

  const collect = (list) => {
    if (!Array.isArray(list)) return;
    for (const item of list) {
      if (!item || !item.class_path) continue;
      if (item.kind && item.kind !== "worker") continue;
      if (item.enabled === false) continue;
      const cp = String(item.class_path);
      const dataObj =
        typeof item.data === "string"
          ? (() => { try { return JSON.parse(item.data); } catch (_) { return {}; } })()
          : (item.data || {});
      const extendsCp = String(item.extends_zone_policy || dataObj.extends || "").trim();
      const policyData = extendsCp ? (policyByCp.get(extendsCp) || {}) : {};
      const resolvedZone = String(item.zone || dataObj.zone || policyData.zone || "").trim().toLowerCase();
      if (!resolvedZone && !extendsCp) continue;
      byCp.set(cp, {
        ...item,
        zone: resolvedZone,
        extends_zone_policy: extendsCp,
        data: dataObj
      });
    }
  };
  collect(fromCatalog);
  collect(fromStudio);
  return Array.from(byCp.values()).sort((a, b) =>
    String(a.class_path).localeCompare(String(b.class_path))
  );
}

export function renderGatewayWorkerPickerHtml(targetWf, callInputs, canEdit, bus) {
  if (!GATEWAY_WORKFLOW_TARGETS.has(String(targetWf || "").trim())) return "";
  const workers = resolveGatewayWorkersFromBus(bus);
  const selectedCp = String(callInputs?.worker_class_path || "").trim();
  const matched = workers.find(w => w.class_path === selectedCp) || null;
  const selData = matched?.data || {};
  const selExtends = String(matched?.extends_zone_policy || selData.extends || matched?.parent_class_path || "—");
  const selZone = String(matched?.zone || selData.zone || (selExtends.includes("lan") ? "lan" : matched ? "wan" : "")).toUpperCase();
  const selWww = selData.www_path || "—";
  const selAllowed = Array.isArray(selData.allowed_class_paths)
    ? selData.allowed_class_paths.join(", ")
    : String(selData.allowed_class_paths || "—");

  const optsHtml = workers
    .map(w => {
      const d = w.data || {};
      const ext = String(w.extends_zone_policy || d.extends || w.parent_class_path || "");
      const z = String(w.zone || d.zone || (ext.includes("lan") ? "lan" : "wan")).toUpperCase();
      const ico = d.icon || (z === "LAN" ? "🏠" : "🛡️");
      const portStr = d.port ? `:${d.port}` : "";
      const label = `${ico} [${z}] ${w.class_path}${portStr ? ` (${portStr})` : ""} — ${w.title || w.class_path}`;
      return `<option value="${escapeHtml(w.class_path)}" ${selectedCp === w.class_path ? "selected" : ""}>${escapeHtml(label)}</option>`;
    })
    .join("");

  return `
    <div class="si-box" style="border-color:var(--status-info-border);background:var(--status-info-bg);">
      <label class="si-lbl" style="color:var(--status-info);margin:0;">🌐 Gateway Site (<code>worker_class_path</code>)</label>
      <select id="si-gw-worker-select" class="si-inp" ${canEdit ? "" : "disabled"}>
        <option value="">-- Select HTTP Gateway Worker --</option>
        ${optsHtml}
      </select>
      ${
        matched
          ? `
        <div style="display:flex;flex-direction:column;gap:3px;padding:6px 8px;border-radius:5px;background:var(--bg-code);border:1px solid var(--border);font-size:0.69rem;">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <span style="font-weight:700;padding:1px 6px;border-radius:4px;font-family:monospace;background:${selZone === "WAN" ? "var(--status-info-bg)" : "var(--accent-soft)"};color:${selZone === "WAN" ? "var(--status-info)" : "var(--accent-text)"};">${escapeHtml(selZone)} • extends ${escapeHtml(selExtends)}</span>
            <span style="color:var(--muted);font-family:monospace;">www: <code>${escapeHtml(selWww)}</code></span>
          </div>
          <div style="color:var(--muted);font-family:monospace;word-break:break-word;">
            allowed_class_paths: <code style="color:var(--status-info);">${escapeHtml(selAllowed)}</code>
          </div>
        </div>
      `
          : `<div style="font-size:0.68rem;color:var(--muted);">Select a catalog worker node extending <code>http.wan</code> or <code>http.lan</code> (zone &amp; permissions inherited via <code>extends</code>).</div>`
      }
    </div>
  `;
}

export const STEP_TYPES_T2 = [
  {
    value: "workflow_call",
    label: "⚡ Workflow Call (Subflow)",
    badge: "WORKFLOW CALL",
    color: "#3b82f6"
  },
  {
    value: "transform",
    label: "🔄 Transform / Map Data",
    badge: "TRANSFORM",
    color: "var(--status-success)"
  },
  {
    value: "switch",
    label: "🧭 Switch (Multi-Branch Router)",
    badge: "SWITCH",
    color: "var(--status-warn)"
  },
  {
    value: "condition",
    label: "🔀 Condition (If / Else)",
    badge: "CONDITION",
    color: "var(--status-warn)"
  },
  {
    value: "loop",
    label: "🔁 Loop / Iteration",
    badge: "LOOP",
    color: "#ec4899"
  },
  {
    value: "approval_gate",
    label: "🛑 HITL Approval Gate",
    badge: "HITL GATE",
    color: "var(--status-danger)"
  },
  {
    value: "fail",
    label: "⛔ Fail (Terminal Error)",
    badge: "FAIL",
    color: "var(--status-danger)"
  }
];

export const STEP_TYPES_T1_EXTRA = [
  {
    value: "file_op",
    label: "📁 File Operation (Sandboxed FS)",
    badge: "FILE OP",
    color: "var(--status-warn)"
  },
  {
    value: "service_dispatch",
    label: "🔌 Service Dispatch (IPC)",
    badge: "SERVICE DISPATCH",
    color: "var(--status-success)"
  },
  {
    value: "ephemeral_state",
    label: "💾 EKV State (Redis Op)",
    badge: "EKV STATE",
    color: "var(--status-info)"
  },
  {
    value: "bus_publish",
    label: "📡 Bus Publish (Event Stream)",
    badge: "BUS PUBLISH",
    color: "var(--status-purple)"
  },
  {
    value: "cognitive_turn",
    label: "🧠 Cognitive Turn (LLM)",
    badge: "COGNITIVE TURN",
    color: "var(--status-purple)"
  }
];

export const SUBSTRATE_ACTIONS = {};
export const SUBSTRATE_ACTION_SCHEMAS = {};

export function syncSubstrateActionsFromCatalog(substrates = []) {
  for (const k of Object.keys(SUBSTRATE_ACTIONS)) delete SUBSTRATE_ACTIONS[k];
  for (const k of Object.keys(SUBSTRATE_ACTION_SCHEMAS)) delete SUBSTRATE_ACTION_SCHEMAS[k];
  if (!Array.isArray(substrates)) return SUBSTRATE_ACTIONS;

  for (const subRow of substrates) {
    const slug = String(
      subRow?.substrate ||
        subRow?.domain ||
        (subRow?.class_path ? String(subRow.class_path).replace(/^substrate\./, "") : "") ||
        ""
    ).trim();
    if (!slug) continue;

    let rawActions = subRow?.actions;
    if (!rawActions || typeof rawActions !== "object") {
      rawActions = subRow?.manifest?.actions;
    }
    if (typeof rawActions === "string") {
      try { rawActions = JSON.parse(rawActions); } catch (_) { rawActions = null; }
    }

    const actionNames = [];
    const schemaMap = {};
    if (Array.isArray(rawActions)) {
      for (const act of rawActions) {
        const name = String(act || "").trim();
        if (name) {
          actionNames.push(name);
          schemaMap[name] = { doc: "", arguments: [], parameters: {} };
        }
      }
    } else if (rawActions && typeof rawActions === "object") {
      for (const [actKey, actMeta] of Object.entries(rawActions)) {
        const name = String(actKey || "").trim();
        if (!name) continue;
        actionNames.push(name);
        if (typeof actMeta === "string") {
          schemaMap[name] = { doc: actMeta, description: actMeta, arguments: [], parameters: {} };
        } else if (actMeta && typeof actMeta === "object") {
          schemaMap[name] = actMeta;
        } else {
          schemaMap[name] = { doc: "", arguments: [], parameters: {} };
        }
      }
    }

    if (actionNames.length > 0) {
      const sortedNames = Array.from(new Set([...actionNames, "introspect"])).sort((a, b) =>
        a === "introspect" ? 1 : (b === "introspect" ? -1 : a.localeCompare(b))
      );
      SUBSTRATE_ACTIONS[slug] = sortedNames;
      SUBSTRATE_ACTION_SCHEMAS[slug] = schemaMap;
    }
  }
  return SUBSTRATE_ACTIONS;
}

export const T1_ONLY_STEP_TYPES = new Set([
  "service_dispatch",
  "ephemeral_state",
  "state_op",
  "bus_publish",
  "file_op",
  "fs",
  "cognitive_turn"
]);

export function validateWorkflowStep(step, workflowCatalog = [], substrateCatalog = SUBSTRATE_ACTIONS, wfClassPath = "") {
  if (!step || typeof step !== "object") return { valid: true };

  if (wfClassPath && isUserWorkflowNamespace(wfClassPath) && T1_ONLY_STEP_TYPES.has(String(step.type || "").trim())) {
    return {
      valid: false,
      target: String(step.type || ""),
      reason: "tier_violation",
      message: `Step type '${step.type}' is Tier 1 and forbidden inside identity.user.* workflows`
    };
  }

  const subCat = (substrateCatalog && typeof substrateCatalog === "object") ? substrateCatalog : SUBSTRATE_ACTIONS;
  const wfCat = Array.isArray(workflowCatalog) ? workflowCatalog : [];

  // 1. workflow_call OR service_dispatch with action === 'workflow.trigger_run'
  const isWfCall = step.type === "workflow_call" ||
    (step.type === "service_dispatch" && (step.action === "workflow.trigger_run" || step.action === "trigger_run"));

  if (isWfCall) {
    const rawTarget = resolveWorkflowCallTarget(step).target;
    const targetStr = String(rawTarget).trim();
    if (targetStr && !targetStr.includes("{{")) {
      const cleanTarget = targetStr.replace(/^\/+/, "");
      const found = wfCat.some(w => {
        if (!w || typeof w !== "object") return false;
        if (w.class_path === cleanTarget || w.workflow_id === cleanTarget || w.node_id === cleanTarget) return true;
        const aliases = Array.isArray(w.aliases) ? w.aliases : (Array.isArray(w.data?.aliases) ? w.data.aliases : []);
        return aliases.some(a => String(a).replace(/^\/+/, "") === cleanTarget);
      });
      if (!found) {
        return {
          valid: false,
          target: targetStr,
          reason: "workflow_not_found",
          message: `Unresolved target workflow: ${targetStr}`
        };
      }
    }
  }

  // 2. service_dispatch (when not workflow.trigger_run)
  if (step.type === "service_dispatch" && step.action !== "workflow.trigger_run" && step.action !== "trigger_run") {
    if (Object.keys(subCat).length === 0) return { valid: true };
    const rawSub = String(step.substrate || step.service || "").trim();
    const rawAct = String(step.action || "").trim();

    if (rawSub && !rawSub.includes("{{") && rawAct && !rawAct.includes("{{")) {
      const cleanAct = rawAct.replace(new RegExp("^" + rawSub + "\\."), "");
      const knownActions = subCat[rawSub];
      if (!knownActions || (!knownActions.includes(cleanAct) && !knownActions.includes(rawAct))) {
        return {
          valid: false,
          target: `${rawSub}.${cleanAct || rawAct}`,
          reason: "action_not_found",
          message: `Unresolved action: ${rawSub}.${cleanAct || rawAct}`
        };
      }
    }
  }

  return { valid: true };
}

export function validateWorkflowSteps(
  wf,
  workflowCatalog = [],
  substrateCatalog = SUBSTRATE_ACTIONS
) {
  if (!wf || typeof wf !== "object") return [];
  const steps = Array.isArray(wf.steps_json)
    ? wf.steps_json
    : Array.isArray(wf.steps)
      ? wf.steps
      : [];
  if (steps.length === 0) return [];

  const issues = [];
  const stepIdSet = new Set(steps.map(s => s && s.id).filter(Boolean));

  for (const s of steps) {
    if (!s || typeof s !== "object") continue;
    const sid = s.id || "<unnamed_step>";

    if (!s.id || !String(s.id).trim()) {
      issues.push({
        stepId: sid,
        message: "Step is missing an 'id'",
        target: sid
      });
    }

    const stepVal = validateWorkflowStep(s, workflowCatalog, substrateCatalog, wf.class_path || "");
    if (!stepVal.valid) {
      issues.push({
        stepId: sid,
        message: stepVal.message || "Unresolved action or target workflow",
        target: stepVal.target || sid,
        reason: stepVal.reason
      });
    }

    if (Array.isArray(s.depends_on)) {
      for (const dep of s.depends_on) {
        const cleanDep = String(dep || "").trim();
        if (cleanDep && cleanDep !== "end" && cleanDep !== "__ingress__" && !stepIdSet.has(cleanDep)) {
          issues.push({
            stepId: sid,
            message: `Broken dependency: references non-existent step '${cleanDep}'`,
            target: cleanDep,
            reason: "broken_reference"
          });
        }
      }
    }

    if (s.type === "condition") {
      if (s.on_true && s.on_true !== "end" && !stepIdSet.has(s.on_true)) {
        issues.push({
          stepId: sid,
          message: `Broken on_true branch: targets non-existent step '${s.on_true}'`,
          target: s.on_true,
          reason: "broken_reference"
        });
      }
      if (s.on_false && s.on_false !== "end" && !stepIdSet.has(s.on_false)) {
        issues.push({
          stepId: sid,
          message: `Broken on_false branch: targets non-existent step '${s.on_false}'`,
          target: s.on_false,
          reason: "broken_reference"
        });
      }
    }

    if (s.type === "switch") {
      if (Array.isArray(s.cases)) {
        for (const c of s.cases) {
          if (c && c.target && c.target !== "end" && !stepIdSet.has(c.target)) {
            issues.push({
              stepId: sid,
              message: `Broken switch case: targets non-existent step '${c.target}'`,
              target: c.target,
              reason: "broken_reference"
            });
          }
        }
      }
      if (s.default && s.default !== "end" && !stepIdSet.has(s.default)) {
        issues.push({
          stepId: sid,
          message: `Broken switch default: targets non-existent step '${s.default}'`,
          target: s.default,
          reason: "broken_reference"
        });
      }
    }
  }

  return issues;
}

export function computeWorkflowDiff(currentWf, liveWf) {
  const currentSteps = Array.isArray(currentWf?.steps_json)
    ? currentWf.steps_json
    : Array.isArray(currentWf?.steps)
      ? currentWf.steps
      : [];

  let liveSteps = null;
  if (Array.isArray(liveWf?.steps_json)) {
    liveSteps = liveWf.steps_json;
  } else if (Array.isArray(liveWf?.steps)) {
    liveSteps = liveWf.steps;
  } else if (Array.isArray(currentWf?._liveSteps)) {
    liveSteps = currentWf._liveSteps;
  } else if (Array.isArray(currentWf?._original?.steps_json)) {
    liveSteps = currentWf._original.steps_json;
  }

  // Guard: If no valid live baseline array exists, return null immediately
  if (!Array.isArray(liveSteps)) {
    return null;
  }

  const currentMap = new Map();
  for (const s of currentSteps) {
    if (s && s.id) currentMap.set(s.id, s);
  }

  const liveMap = new Map();
  for (const s of liveSteps) {
    if (s && s.id) liveMap.set(s.id, s);
  }

  const addedStepIds = new Set();
  const removedStepIds = new Set();
  const modifiedStepIds = new Set();
  const fieldDiffs = {};

  for (const [id, curStep] of currentMap.entries()) {
    if (!liveMap.has(id)) {
      addedStepIds.add(id);
    } else {
      const liveStep = liveMap.get(id);
      const stepDiff = {};
      const fieldsToCheck = [
        "type", "name", "action", "substrate", "service", "output_key",
        "depends_on", "expression", "condition", "on_true", "on_false",
        "cases", "default", "params", "mapping", "template", "content",
        "payload", "message", "query", "user_prompt", "system_prompt"
      ];

      for (const field of fieldsToCheck) {
        const curVal = curStep[field];
        const liveVal = liveStep[field];
        if (curVal === undefined && liveVal === undefined) continue;

        const curJson = JSON.stringify(curVal ?? null);
        const liveJson = JSON.stringify(liveVal ?? null);
        if (curJson !== liveJson) {
          stepDiff[field] = {
            currentValue: curVal,
            liveValue: liveVal
          };
        }
      }

      // Deep compare nested params keys (such as query, params, tag_or_id, etc.)
      const curP = (curStep.params && typeof curStep.params === "object") ? curStep.params : {};
      const liveP = (liveStep.params && typeof liveStep.params === "object") ? liveStep.params : {};
      const paramKeys = new Set([...Object.keys(curP), ...Object.keys(liveP)]);
      for (const pk of paramKeys) {
        const cVal = curP[pk];
        const lVal = liveP[pk];
        if (JSON.stringify(cVal ?? null) !== JSON.stringify(lVal ?? null)) {
          stepDiff[`params.${pk}`] = {
            currentValue: cVal,
            liveValue: lVal
          };
        }
      }

      if (Object.keys(stepDiff).length > 0) {
        modifiedStepIds.add(id);
        fieldDiffs[id] = stepDiff;
      }
    }
  }

  for (const id of liveMap.keys()) {
    if (!currentMap.has(id)) {
      removedStepIds.add(id);
    }
  }

  return {
    addedStepIds,
    removedStepIds,
    modifiedStepIds,
    fieldDiffs
  };
}

export function isUserWorkflowNamespace(classPath) {
  const cp = String(classPath || "").trim();
  return /^identity\.user(?:\.|$)/i.test(cp);
}

export function deriveWorkflowTier(steps, classPath = "") {
  if (isUserWorkflowNamespace(classPath)) {
    return {
      tier: "composite",
      label: "T2 Composite",
      reason: "Personal identity.user.* namespace (strictly T2 Composite for all users)"
    };
  }

  return {
    tier: "primitive",
    label: "T1 Primitive",
    reason: "Domain/system namespace (T1 Primitive — allows all step types and workflow_call)"
  };
}

export function getStepMeta(type) {
  const all = [...STEP_TYPES_T2, ...STEP_TYPES_T1_EXTRA];
  return (
    all.find(t => t.value === type) || {
      value: type || "transform",
      label: type || "transform",
      badge: String(type || "STEP").toUpperCase(),
      color: "var(--muted)"
    }
  );
}

export const SYSTEM_WORKFLOW_OWNERS = new Set(["system", "principal_system", "principal_operator"]);

export function getPersonalWorkflowOwner(wf) {
  const owner = String(wf?.owner_principal_id || "").trim();
  if (owner && !SYSTEM_WORKFLOW_OWNERS.has(owner)) return owner;
  const cp = String(wf?.class_path || "").trim();
  const m = cp.match(/^identity\.user\.([^.]+)(?:\.|$)/);
  if (m) return m[1];
  return "";
}

export function isPersonalWorkflow(wf) {
  return Boolean(getPersonalWorkflowOwner(wf));
}

export function isForeignPersonalWorkflow(wf, principalId) {
  const owner = getPersonalWorkflowOwner(wf);
  return Boolean(owner && principalId && owner !== principalId);
}

export function getDraftStorageKey(classPath) {
  return `flock_wf_draft_v2_${classPath}`;
}

function parseJsonMaybe(val, fallback) {
  if (val === undefined || val === null || val === "") return fallback;
  if (typeof val === "string") {
    try {
      return JSON.parse(val);
    } catch (_) {
      return fallback;
    }
  }
  return val;
}

function normalizeStringArray(raw, stripLeadingSlash = false, lowerCase = false) {
  const arr = Array.isArray(raw)
    ? raw
    : (typeof raw === "string"
        ? (() => {
            const trimmed = raw.trim();
            if (!trimmed) return [];
            if (trimmed.startsWith("[")) {
              try {
                const parsed = JSON.parse(trimmed);
                return Array.isArray(parsed) ? parsed : [];
              } catch (_) {}
            }
            return trimmed.split(",");
          })()
        : []);
  const out = [];
  for (const item of arr) {
    let s = String(item || "").trim();
    if (stripLeadingSlash) s = s.replace(/^\/+/, "");
    if (lowerCase) s = s.toLowerCase();
    if (s && !out.includes(s)) out.push(s);
  }
  return out;
}

export function cloneWorkflowSnapshot(rawWf, fallbackWf = null, options = {}) {
  if (!rawWf && !fallbackWf) return null;
  const authoritative = Boolean(options?.authoritativeSnapshot);
  const src = rawWf && typeof rawWf === "object" ? rawWf : {};
  const fb = fallbackWf && typeof fallbackWf === "object" ? fallbackWf : {};
  const srcData = src.data && typeof src.data === "object" && !Array.isArray(src.data) ? src.data : {};
  const fbData = fb.data && typeof fb.data === "object" && !Array.isArray(fb.data) ? fb.data : {};

  const classPath = String(
    src.class_path ?? srcData.class_path ?? fb.class_path ?? ""
  ).trim();
  const cpParts = classPath ? classPath.split(".").filter(Boolean) : [];

  const rawSteps =
    parseJsonMaybe(src.steps_json, null) ??
    parseJsonMaybe(src.steps, null) ??
    parseJsonMaybe(srcData.steps, null) ??
    (authoritative
      ? []
      : (parseJsonMaybe(fb.steps_json, null) ??
          parseJsonMaybe(fb.steps, null) ??
          parseJsonMaybe(fbData.steps, []) ??
          []));
  const stepsArr = Array.isArray(rawSteps) ? JSON.parse(JSON.stringify(rawSteps)) : [];

  const rawInSchema =
    parseJsonMaybe(src.input_schema, null) ??
    parseJsonMaybe(srcData.input_schema, null) ??
    (authoritative
      ? {}
      : (parseJsonMaybe(fb.input_schema, null) ?? parseJsonMaybe(fbData.input_schema, {}) ?? {}));
  const rawOutSchema =
    parseJsonMaybe(src.output_schema, null) ??
    parseJsonMaybe(srcData.output_schema, null) ??
    (authoritative
      ? {}
      : (parseJsonMaybe(fb.output_schema, null) ?? parseJsonMaybe(fbData.output_schema, {}) ?? {}));

  const rawSurfaces =
    src.allowed_surfaces ??
    srcData.allowed_surfaces ??
    (authoritative ? ["edge", "http", "uds"] : (fb.allowed_surfaces ?? fbData.allowed_surfaces ?? ["edge", "http", "uds"]));
  const surfaces = Array.isArray(rawSurfaces)
    ? rawSurfaces.map(s => String(s).trim()).filter(Boolean)
    : ["edge", "http", "uds"];

  const rawAliases =
    src.aliases !== undefined
      ? src.aliases
      : (srcData.aliases !== undefined
          ? srcData.aliases
          : (authoritative ? [] : (fb.aliases !== undefined ? fb.aliases : fbData.aliases)));
  const rawTags =
    src.tags !== undefined
      ? src.tags
      : (srcData.tags !== undefined
          ? srcData.tags
          : (authoritative ? [] : (fb.tags !== undefined ? fb.tags : fbData.tags)));

  const aiInvRaw =
    src.ai_invokable !== undefined
      ? src.ai_invokable
      : (srcData.ai_invokable !== undefined
          ? srcData.ai_invokable
          : (authoritative ? true : (fb.ai_invokable !== undefined ? fb.ai_invokable : fbData.ai_invokable)));
  const isTplRaw =
    src.is_template !== undefined
      ? src.is_template
      : (srcData.is_template !== undefined
          ? srcData.is_template
          : (authoritative ? false : (fb.is_template !== undefined ? fb.is_template : fbData.is_template)));

  const resolvedTitle = src.name ?? src.title ?? srcData.name ?? srcData.title ?? (authoritative ? classPath : (fb.name ?? fb.title ?? classPath));
  const derivedTier = deriveWorkflowTier(stepsArr, classPath).tier;

  return {
    workflow_id: src.workflow_id ?? src.node_id ?? srcData.workflow_id ?? fb.workflow_id ?? fb.node_id ?? (classPath ? `wf_${classPath.replace(/\./g, "_")}` : ""),
    node_id: src.node_id ?? src.workflow_id ?? fb.node_id ?? fb.workflow_id ?? (classPath ? `wf_${classPath.replace(/\./g, "_")}` : ""),
    class_path: classPath,
    parent_class_path: src.parent_class_path ?? fb.parent_class_path ?? (cpParts.length > 1 ? cpParts.slice(0, -1).join(".") : ""),
    domain: src.domain ?? fb.domain ?? (cpParts[0] || "custom"),
    category: src.category ?? srcData.category ?? (authoritative ? (cpParts[1] || "general") : (fb.category ?? fbData.category ?? (cpParts[1] || "general"))),
    tag: src.tag ?? srcData.tag ?? (authoritative ? (cpParts[cpParts.length - 1] || "") : (fb.tag ?? fbData.tag ?? (cpParts[cpParts.length - 1] || ""))),
    tier: src.tier && src.tier === derivedTier ? src.tier : derivedTier,
    name: resolvedTitle,
    title: src.title ?? src.name ?? srcData.title ?? srcData.name ?? (authoritative ? resolvedTitle : (fb.title ?? fb.name ?? resolvedTitle)),
    description: src.description ?? srcData.description ?? (authoritative ? "" : (fb.description ?? fbData.description ?? "")),
    owner_principal_id: src.owner_principal_id ?? fb.owner_principal_id ?? "",
    version_num: Number(src.version_num ?? fb.version_num ?? 1) || 1,
    enabled: src.enabled !== undefined ? src.enabled !== false : (authoritative ? true : fb.enabled !== false),
    is_locked: src.is_locked !== undefined ? Boolean(src.is_locked) : (authoritative ? false : Boolean(fb.is_locked)),
    allowed_surfaces: surfaces,
    aliases: normalizeStringArray(rawAliases, true, false),
    tags: normalizeStringArray(rawTags, false, true),
    event_channel: String(src.event_channel ?? srcData.event_channel ?? (authoritative ? "" : (fb.event_channel ?? fbData.event_channel ?? "")) ?? ""),
    cron_expression: String(src.cron_expression ?? srcData.cron_expression ?? (authoritative ? "" : (fb.cron_expression ?? fbData.cron_expression ?? "")) ?? ""),
    input_schema: rawInSchema && typeof rawInSchema === "object" && !Array.isArray(rawInSchema) ? JSON.parse(JSON.stringify(rawInSchema)) : {},
    output_schema: rawOutSchema && typeof rawOutSchema === "object" && !Array.isArray(rawOutSchema) ? JSON.parse(JSON.stringify(rawOutSchema)) : {},
    ai_invokable: aiInvRaw !== false,
    is_template: Boolean(isTplRaw),
    steps_json: stepsArr,
    pack_seal: (() => {
      const rawSeal = src.pack_seal !== undefined ? src.pack_seal : (authoritative ? null : fb.pack_seal);
      return rawSeal && typeof rawSeal === "object" && !Array.isArray(rawSeal) && Object.keys(rawSeal).length > 0
        ? JSON.parse(JSON.stringify(rawSeal))
        : null;
    })()
  };
}

export function markWorkflowDirty(wf, bus) {
  if (!wf || (!wf.class_path && !wf._original_class_path)) return;
  wf._hasDraft = true;
  wf._isHistoricalPreview = false;
  wf._viewingVersion = null;
  const canonicalCp = wf._original_class_path || wf._server_class_path || wf.class_path;
  const snap = cloneWorkflowSnapshot(wf);
  wf.tier = snap.tier;
  const draftPayload = JSON.stringify({
    ...snap,
    base_version: wf._draftBaseVersion || wf.version_num || 1,
    updated_at: Date.now()
  });
  localStorage.setItem(getDraftStorageKey(canonicalCp), draftPayload);
  bus?.emit?.("workflow:dirty_changed", wf);
}

export function loadWorkflowWithDraft(rawWf) {
  const origCp = rawWf._original_class_path || rawWf._server_class_path || rawWf.class_path;
  const cleanSnap = rawWf._cleanSnapshot
    ? cloneWorkflowSnapshot(rawWf._cleanSnapshot)
    : cloneWorkflowSnapshot(rawWf);
  const wf = cloneWorkflowSnapshot(rawWf);
  wf._original_class_path = origCp;
  wf._server_class_path = origCp;
  wf._cleanSnapshot = cleanSnap;
  wf._original = cloneWorkflowSnapshot(cleanSnap);
  wf._liveSteps = JSON.parse(JSON.stringify(cleanSnap.steps_json || []));

  const draftKey = getDraftStorageKey(origCp);
  const savedDraft = localStorage.getItem(draftKey) || (rawWf.class_path !== origCp ? localStorage.getItem(getDraftStorageKey(rawWf.class_path)) : null);
  if (savedDraft) {
    try {
      const d = JSON.parse(savedDraft);
      if (d && (Array.isArray(d.steps_json) || d.class_path)) {
        const merged = cloneWorkflowSnapshot(d, wf);
        Object.assign(wf, merged);
        wf._original_class_path = origCp;
        wf._server_class_path = origCp;
        wf._cleanSnapshot = cleanSnap;
        wf._original = cloneWorkflowSnapshot(cleanSnap);
        wf._liveSteps = JSON.parse(JSON.stringify(cleanSnap.steps_json || []));
        if (d.base_version) wf._draftBaseVersion = d.base_version;
        wf._hasDraft = true;
        wf._isHistoricalPreview = false;
        wf._viewingVersion = null;
      }
    } catch (_) {}
  } else {
    wf._hasDraft = false;
  }
  return wf;
}

export function getAvailableVariables(wf, currentStepId) {
  const vars = [
    "run.principal.principal_id",
    "run.principal.role_id",
    "run.principal.display_name",
    "run.context.room_id",
    "run.context.content",
    "run.context.author_principal_id",
    "run.context.turn_count"
  ];
  for (const k of Object.keys(wf?.input_schema || {})) {
    if (!vars.includes(`run.context.${k}`)) {
      vars.push(`run.context.${k}`);
    }
  }
  for (const s of wf?.steps_json || wf?.steps || []) {
    if (s.id === currentStepId) break;
    vars.push(`steps.${s.id}.output`);
    if (s.output_key) vars.push(`run.context.${s.output_key}`);
  }
  return vars;
}

let _cachedIntrospectSchema = null;

async function renderSqlSchemaHelper(sqlPanel, { client, textarea, updateStats }) {
  let schema = _cachedIntrospectSchema;
  if (!schema && client && typeof client.call === "function") {
    try {
      sqlPanel.innerHTML = `<div style="padding:10px;color:var(--muted);font-size:0.75rem;">Loading schema &amp; snippets...</div>`;
      const resp = await client.call("system/schema/introspect", {});
      schema = client.unwrapResult(resp) || {};
      _cachedIntrospectSchema = schema;
    } catch (_) {
      schema = null;
    }
  }

  if (!schema || !Array.isArray(schema.virtual_schemas)) {
    schema = {
      virtual_schemas: [
        { kind: "workflow", node_count: 1, fields: [{ key: "steps_json", types: ["array"], present_in: 1 }, { key: "aliases", types: ["array"], present_in: 1 }] },
        { kind: "entity", sub_domain: "household", node_count: 1, fields: [{ key: "state", types: ["object"], present_in: 1 }] },
        { kind: "entity", sub_domain: "cluster", node_count: 1, fields: [{ key: "telemetry", types: ["object"], present_in: 1 }] },
        { kind: "domain", node_count: 1, fields: [] },
        { kind: "class", node_count: 1, fields: [] }
      ],
      edge_types: [
        { rel_type: "contains", edge_count: 1 },
        { rel_type: "invokes", edge_count: 1 },
        { rel_type: "depends_on", edge_count: 1 }
      ],
      columns: [
        { table_role: "runtime", table_name: "catalog_nodes", column_name: "class_path", udt_name: "text", ordinal_position: 1 },
        { table_role: "runtime", table_name: "catalog_nodes", column_name: "node_id", udt_name: "text", ordinal_position: 2 },
        { table_role: "runtime", table_name: "catalog_nodes", column_name: "kind", udt_name: "text", ordinal_position: 3 },
        { table_role: "runtime", table_name: "catalog_nodes", column_name: "data", udt_name: "jsonb", ordinal_position: 4 },
        { table_role: "runtime", table_name: "catalog_edges", column_name: "source_class_path", udt_name: "text", ordinal_position: 1 },
        { table_role: "runtime", table_name: "catalog_edges", column_name: "rel_type", udt_name: "text", ordinal_position: 2 },
        { table_role: "runtime", table_name: "catalog_edges", column_name: "target_class_path", udt_name: "text", ordinal_position: 3 }
      ]
    };
  }

  const insertAtCursor = (txt) => {
    const start = textarea.selectionStart ?? textarea.value.length;
    const end = textarea.selectionEnd ?? textarea.value.length;
    textarea.value = textarea.value.slice(0, start) + txt + textarea.value.slice(end);
    textarea.selectionStart = textarea.selectionEnd = start + txt.length;
    textarea.focus();
    updateStats?.();
  };

  const replaceQuery = async (sql) => {
    if (!textarea.value.trim() || (await uiConfirm({
      title: "Replace Editor Contents",
      message: "Replace current editor contents with query snippet?",
      confirmLabel: "Replace"
    }))) {
      textarea.value = sql;
      textarea.focus();
      updateStats?.();
    }
  };

  const chipStyle = "display:inline-flex;align-items:center;gap:4px;background:var(--bg-code);border:1px solid var(--border);border-radius:4px;padding:2px 6px;font-family:monospace;font-size:0.68rem;cursor:pointer;color:var(--text);";
  const detailsStyle = "margin-bottom:5px;background:var(--bg-code);border:1px solid var(--border);border-radius:4px;padding:3px 6px;";
  const summaryStyle = "cursor:pointer;font-weight:700;font-family:monospace;font-size:0.72rem;display:flex;align-items:center;justify-content:space-between;gap:6px;";
  const btnStyle = "font-size:0.62rem;padding:0 6px;color:var(--status-success);border-color:var(--status-success-border);";

  const kinds = (schema.virtual_schemas || []).filter(v => v.kind !== "instance");
  const graphHtml = kinds.map(v => `
    <details style="${detailsStyle}">
      <summary style="${summaryStyle}color:var(--status-purple);">
        <span>🕸️ ${escapeHtml(schemaLabel(v))}</span>
        <button type="button" class="pnl-btn ltm-kind-select" data-skey="${escapeHtml(schemaKey(v))}" style="${btnStyle}">⚡ Insert SELECT</button>
      </summary>
      <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;padding-top:4px;border-top:1px solid var(--bg-subtle);">
        ${(v.fields || []).map(f => `
          <button type="button" class="ltm-field-chip" data-skey="${escapeHtml(schemaKey(v))}" data-key="${escapeHtml(f.key)}" style="${chipStyle}" title="Insert projection for data->'${escapeHtml(f.key)}'">
            <span>${escapeHtml(f.key)}</span><small style="color:var(--muted);">${escapeHtml((f.types || []).join("|"))}</small>
          </button>`).join("") || `<span style="color:var(--muted);font-size:0.68rem;">no data keys</span>`}
      </div>
    </details>`).join("");

  const edgeTypes = Array.isArray(schema.edge_types) ? schema.edge_types : [];
  const edgesHtml = `
    <details style="${detailsStyle}">
      <summary style="${summaryStyle}color:var(--status-warn);"><span>🔗 catalog_edges</span><span style="font-weight:400;color:var(--muted);font-size:0.65rem;">${edgeTypes.length} types</span></summary>
      <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;">
        ${edgeTypes.map(e => `<button type="button" class="ltm-edge-chip" data-rel="${escapeHtml(e.rel_type)}" style="${chipStyle}"><span>${escapeHtml(e.rel_type)}</span><small style="color:var(--muted);">${e.edge_count || 0}</small></button>`).join("")}
      </div>
    </details>`;

  const runtime = {};
  for (const c of (schema.columns || [])) {
    if (c.table_role !== "runtime") continue;
    (runtime[c.table_name] = runtime[c.table_name] || []).push(c);
  }
  const runtimeHtml = Object.keys(runtime).sort().map(tname => `
    <details style="${detailsStyle}">
      <summary style="${summaryStyle}color:var(--status-info);">
        <span>🗃️ ${escapeHtml(tname)}</span>
        <button type="button" class="pnl-btn ltm-table-select" data-table="${escapeHtml(tname)}" style="${btnStyle}">⚡ Insert SELECT</button>
      </summary>
      <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;padding-top:4px;border-top:1px solid var(--bg-subtle);">
        ${runtime[tname].map(col => `
          <button type="button" class="ltm-col-chip" data-col="${escapeHtml(col.column_name)}" style="${chipStyle}" title="Insert column '${escapeHtml(col.column_name)}'">
            <span>${escapeHtml(col.column_name)}</span><small style="color:var(--muted);">${escapeHtml(col.udt_name || col.data_type || "")}</small>
          </button>`).join("")}
      </div>
    </details>`).join("");

  sqlPanel.innerHTML = `
    <div style="font-size:0.68rem;color:var(--muted);margin-bottom:4px;font-family:sans-serif;">
      Click <b>⚡ Insert SELECT</b> to replace query, or click chips to insert column/field projection at cursor.
    </div>
    <div style="font-size:0.67rem;font-weight:800;color:var(--status-purple);margin:4px 0 2px;">🕸️ DECLARATIVE GRAPH</div>
    ${graphHtml}
    ${edgesHtml}
    <div style="font-size:0.67rem;font-weight:800;color:var(--status-info);margin:6px 0 2px;">⚡ RUNTIME SQL TABLES</div>
    ${runtimeHtml || `<div style="color:var(--muted);font-size:0.68rem;">No runtime tables found.</div>`}
  `;

  const findSchema = (key) => kinds.find(v => schemaKey(v) === key);
  sqlPanel.querySelectorAll(".ltm-kind-select").forEach(btn => {
    btn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const v = findSchema(btn.dataset.skey);
      if (v) replaceQuery(buildSelectSql(v, { byNode: false }));
    });
  });
  sqlPanel.querySelectorAll(".ltm-field-chip").forEach(chip => {
    chip.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      const v = findSchema(chip.dataset.skey);
      const f = v && (v.fields || []).find(x => x.key === chip.dataset.key);
      if (f) insertAtCursor(projectionFor(f.key, f.types));
    });
  });
  sqlPanel.querySelectorAll(".ltm-edge-chip").forEach(chip => {
    chip.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      replaceQuery(buildEdgeSelectSql(chip.dataset.rel));
    });
  });
  sqlPanel.querySelectorAll(".ltm-table-select").forEach(btn => {
    btn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      replaceQuery(buildRuntimeTableSelectSql(btn.dataset.table, runtime[btn.dataset.table]));
    });
  });
  sqlPanel.querySelectorAll(".ltm-col-chip").forEach(chip => {
    chip.addEventListener("mousedown", (ev) => {
      ev.preventDefault();
      if (chip.dataset.col) insertAtCursor(chip.dataset.col);
    });
  });
}

export function openLargeTextEditorModal({
  title = "Code / Text Editor",
  value = "",
  language = "text",
  onSave,
  stepId,
  wf,
  client
}) {
  const existing = document.getElementById("flock-large-text-modal");
  if (existing) existing.remove();

  const modal = document.createElement("div");
  modal.id = "flock-large-text-modal";
  modal.className = "modal-backdrop";
  modal.style.cssText =
    "display:flex;align-items:center;justify-content:center;z-index:100050;background:var(--bg-backdrop);backdrop-filter:blur(6px);";

  let isWordWrap = true;
  const initialText = String(value ?? "");

  modal.innerHTML = `
    <div class="modal" style="width:840px;max-width:95vw;height:80vh;display:flex;flex-direction:column;padding:0;background:var(--bg-panel);border:1px solid var(--accent);border-radius:8px;box-shadow:0 24px 60px rgba(0,0,0,0.85);overflow:hidden;transition:width 0.2s, max-width 0.2s;">
      <div style="display:flex;justify-content:space-between;align-items:center;padding:10px 14px;border-bottom:1px solid var(--border);background:var(--bg-subtle);">
        <div style="display:flex;align-items:center;gap:8px;min-width:0;">
          <span style="font-weight:700;font-size:0.86rem;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">📝 ${escapeHtml(title)}</span>
          <span style="font-family:monospace;font-size:0.68rem;padding:2px 6px;border-radius:4px;background:var(--accent-soft);color:var(--accent-text);border:1px solid var(--accent-border);text-transform:uppercase;">${escapeHtml(language)}</span>
        </div>
        <button type="button" class="pnl-btn modal-close-btn" style="font-size:1.1rem;line-height:1;padding:2px 7px;">×</button>
      </div>

      <div class="editor-toolbar" style="display:flex;align-items:center;gap:6px;padding:6px 12px;border-bottom:1px solid var(--border);background:var(--bg-code);flex-wrap:wrap;">
        <div style="position:relative;display:inline-block;" id="ltm-var-wrap">
          <button type="button" id="ltm-var-btn" class="pnl-btn" style="font-family:monospace;font-size:0.72rem;background:var(--accent);color:#fff;border:none;padding:2px 8px;">+ { } Scoped Var ▾</button>
          <div id="ltm-var-menu" style="display:none;position:absolute;left:0;top:26px;width:260px;max-height:220px;overflow-y:auto;background:var(--bg-panel);border:1px solid var(--accent);border-radius:6px;padding:4px;box-shadow:0 12px 28px rgba(0,0,0,0.8);z-index:100;flex-direction:column;gap:2px;"></div>
        </div>
        <button type="button" id="ltm-toggle-sql-helper" class="pnl-btn" style="font-size:0.72rem;">🗄️ SQL &amp; Schema Helper</button>
        <button type="button" id="ltm-format-json" class="pnl-btn" style="font-size:0.72rem;">✨ Format JSON</button>
        <button type="button" id="ltm-toggle-wrap" class="pnl-btn" style="font-size:0.72rem;">Wrap: ON</button>
        <div style="margin-left:auto;font-family:monospace;font-size:0.7rem;color:var(--muted);" id="ltm-stats">Lines: 1 | Chars: 0</div>
      </div>

      <div style="flex:1;position:relative;display:flex;min-height:0;padding:8px;background:var(--bg-code);gap:8px;">
        <textarea id="ltm-editor-textarea" spellcheck="false" style="flex:1;width:100%;height:100%;resize:none;font-family:'JetBrains Mono',Menlo,Consolas,monospace;font-size:0.82rem;line-height:1.5;background:var(--bg-code);color:var(--text);padding:10px;border:1px solid var(--border);border-radius:4px;outline:none;white-space:pre-wrap;tab-size:2;"></textarea>
        <div id="ltm-sql-panel" style="display:none;width:340px;flex-shrink:0;background:var(--bg-code);border:1px solid var(--border);border-radius:4px;overflow-y:auto;padding:8px;flex-direction:column;gap:6px;"></div>
      </div>

      <div style="display:flex;justify-content:space-between;align-items:center;padding:8px 14px;border-top:1px solid var(--border);background:var(--bg-subtle);">
        <div style="font-size:0.7rem;color:var(--muted);font-family:monospace;">
          <kbd style="background:var(--bg-subtle);padding:1px 4px;border-radius:3px;">Ctrl</kbd>+<kbd style="background:var(--bg-subtle);padding:1px 4px;border-radius:3px;">Enter</kbd> to save • <kbd style="background:var(--bg-subtle);padding:1px 4px;border-radius:3px;">Esc</kbd> to close
        </div>
        <div style="display:flex;gap:8px;">
          <button type="button" class="btn btn-ghost btn-sm modal-cancel-btn">Cancel</button>
          <button type="button" id="ltm-save-btn" class="btn btn-accent btn-sm">💾 Save Changes</button>
        </div>
      </div>
    </div>
  `;

  document.body.appendChild(modal);

  const textarea = modal.querySelector("#ltm-editor-textarea");
  textarea.value = initialText;

  const statsEl = modal.querySelector("#ltm-stats");
  const updateStats = () => {
    const text = textarea.value;
    const lines = text ? text.split("\n").length : 1;
    const chars = text.length;
    statsEl.textContent = `Lines: ${lines} | Chars: ${chars}`;
  };
  updateStats();

  textarea.addEventListener("input", updateStats);

  textarea.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      e.preventDefault();
      const start = textarea.selectionStart;
      const end = textarea.selectionEnd;
      textarea.value = textarea.value.substring(0, start) + "  " + textarea.value.substring(end);
      textarea.selectionStart = textarea.selectionEnd = start + 2;
      updateStats();
    } else if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      doSave();
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeModal();
    }
  });

  const wrapBtn = modal.querySelector("#ltm-toggle-wrap");
  wrapBtn.addEventListener("click", () => {
    isWordWrap = !isWordWrap;
    textarea.style.whiteSpace = isWordWrap ? "pre-wrap" : "pre";
    textarea.style.overflowX = isWordWrap ? "hidden" : "auto";
    wrapBtn.textContent = `Wrap: ${isWordWrap ? "ON" : "OFF"}`;
  });

  const formatBtn = modal.querySelector("#ltm-format-json");
  formatBtn.addEventListener("click", () => {
    try {
      const parsed = JSON.parse(textarea.value);
      textarea.value = JSON.stringify(parsed, null, 2);
      updateStats();
    } catch (err) {
      uiToast("Invalid JSON: " + err.message, "error");
    }
  });

  const varBtn = modal.querySelector("#ltm-var-btn");
  const varMenu = modal.querySelector("#ltm-var-menu");
  varBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (varMenu.style.display === "flex") {
      varMenu.style.display = "none";
      return;
    }
    const vars = getAvailableVariables(wf, stepId);
    varMenu.innerHTML = vars.map(v => `
      <button type="button" class="mod-menu-item" data-var="{{ ${escapeHtml(v)} }}" style="font-family:monospace;font-size:0.7rem;padding:4px 6px;text-align:left;">
        {{ ${escapeHtml(v)} }}
      </button>
    `).join("");
    varMenu.querySelectorAll("[data-var]").forEach(btn => {
      btn.addEventListener("click", (me) => {
        me.stopPropagation();
        const token = btn.dataset.var;
        const start = textarea.selectionStart ?? textarea.value.length;
        const end = textarea.selectionEnd ?? textarea.value.length;
        textarea.value = textarea.value.slice(0, start) + token + textarea.value.slice(end);
        textarea.selectionStart = textarea.selectionEnd = start + token.length;
        varMenu.style.display = "none";
        textarea.focus();
        updateStats();
      });
    });
    varMenu.style.display = "flex";
  });

  const dismissVarMenu = (e) => {
    if (!modal.querySelector("#ltm-var-wrap")?.contains(e.target)) {
      varMenu.style.display = "none";
    }
  };
  modal.addEventListener("click", dismissVarMenu);

  const modalDialog = modal.querySelector(".modal");
  const sqlPanel = modal.querySelector("#ltm-sql-panel");
  const sqlToggleBtn = modal.querySelector("#ltm-toggle-sql-helper");
  let isSqlHelperOpen = false;

  sqlToggleBtn.addEventListener("click", async () => {
    isSqlHelperOpen = !isSqlHelperOpen;
    sqlToggleBtn.classList.toggle("active", isSqlHelperOpen);
    if (isSqlHelperOpen) {
      modalDialog.style.width = "1140px";
      modalDialog.style.maxWidth = "96vw";
      sqlPanel.style.display = "flex";
      await renderSqlSchemaHelper(sqlPanel, { client, textarea, updateStats });
    } else {
      modalDialog.style.width = "840px";
      modalDialog.style.maxWidth = "95vw";
      sqlPanel.style.display = "none";
    }
  });

  function closeModal() {
    modal.remove();
  }

  function doSave() {
    onSave?.(textarea.value);
    closeModal();
  }

  modal.querySelector(".modal-close-btn").addEventListener("click", closeModal);
  modal.querySelector(".modal-cancel-btn").addEventListener("click", closeModal);
  modal.querySelector("#ltm-save-btn").addEventListener("click", doSave);

  textarea.focus();
}

export function applyFieldDiffHighlight(container, stepDiff) {
  if (!stepDiff || typeof stepDiff !== "object" || !container) return;
  const fieldMapping = {
    "action": ["#si-action-select"],
    "substrate": ["#si-sub-select"],
    "service": ["#si-sub-select"],
    "output_key": ["#si-out-key"],
    "type": ["#si-step-type"],
    "expression": ["#si-cond-expr"],
    "condition": ["#si-cond-expr"],
    "on_true": ["#si-cond-true"],
    "on_false": ["#si-cond-false"],
    "default": ["#si-sw-def"],
    "mapping": ["#si-json-mapping"],
    "template": ["#si-tr-template"],
    "content": ["#si-file-content"],
    "payload": ["#si-bus-payload"],
    "message": ["#si-bus-payload"],
    "user_prompt": ["#si-cog-prompt"],
    "system_prompt": ["#si-cog-sys"],
    "query": ["#si-sql-query"],
    "params.query": ["#si-sql-query"],
    "params": ["#si-json-params", "#si-sql-query"],
    "params.params": ["#si-sql-query", "#si-json-params"],
    "params.tag_or_id": ["#si-wf-call-select"],
    "tag_or_id": ["#si-wf-call-select"]
  };

  for (const [fieldKey, diffInfo] of Object.entries(stepDiff)) {
    const selList = fieldMapping[fieldKey] || [];
    for (const sel of selList) {
      container.querySelectorAll(sel).forEach(el => {
        el.style.border = "1px solid var(--status-warn)";
        el.style.boxShadow = "0 0 6px var(--status-warn-border)";

        const wrap = el.closest("div") || el.parentElement;
        const lbl = wrap?.querySelector(".si-lbl") || (wrap?.previousElementSibling?.classList?.contains("si-lbl") ? wrap.previousElementSibling : null);
        if (lbl && !lbl.querySelector(".si-diff-badge")) {
          const liveValStr = typeof diffInfo.liveValue === "object"
            ? JSON.stringify(diffInfo.liveValue)
            : String(diffInfo.liveValue ?? "");
          const badge = document.createElement("span");
          badge.className = "si-diff-badge";
          badge.style.cssText = "color:var(--status-warn);font-size:0.65rem;font-family:monospace;margin-left:6px;font-weight:normal;";
          badge.title = `Live value: ${liveValStr}`;
          badge.textContent = `Δ Modified`;
          lbl.appendChild(badge);
        }
      });
    }
  }
}

export function openModalForInput(inputEl, title, stepId, wf, client) {
  const resolvedClient = client || activeInspectorClient || null;
  let language = "text";
  const id = inputEl?.id || "";
  if (id === "si-sql-query") language = "sql";
  else if (id === "si-json-params" || id === "si-json-mapping" || id.includes("json") || id.includes("schema")) language = "json";
  else if (id === "si-tr-template" || id.includes("prompt")) language = "jinja";

  return openLargeTextEditorModal({
    title: `${stepId ? `[${stepId}] ` : ""}${title || inputEl?.id || "Editor"}`,
    value: inputEl?.value || "",
    language,
    onSave: (newVal) => {
      if (inputEl) {
        inputEl.value = newVal;
        inputEl.dispatchEvent(new Event("input", { bubbles: true }));
        inputEl.dispatchEvent(new Event("change", { bubbles: true }));
      }
    },
    stepId,
    wf,
    client: resolvedClient
  });
}

export function enableExpandableTextareas(container, stepId, wf, client) {
  const step = typeof stepId === "string" ? { id: stepId } : (stepId || null);
  return attachExpandEditorButtons(container, wf, step, true, client);
}

export function attachExpandEditorButtons(container, wf, step, canEdit, client) {
  if (!container) return;
  const resolvedClient = client || activeInspectorClient || null;
  const targetInputs = container.querySelectorAll("textarea.si-inp, input.si-inp[type='text'], input.si-inp:not([type])");
  targetInputs.forEach(inp => {
    const id = inp.id || "";
    let language = "text";
    if (id === "si-sql-query") language = "sql";
    else if (id === "si-json-params" || id === "si-json-mapping" || id.includes("json") || id.includes("schema")) language = "json";
    else if (id === "si-tr-template" || id.includes("prompt")) language = "jinja";

    const wrap = inp.parentElement;
    const lbl = wrap?.querySelector(".si-lbl") || (wrap?.previousElementSibling?.classList?.contains("si-lbl") ? wrap.previousElementSibling : null);
    if (lbl && !lbl.querySelector(".si-expand-trigger-btn")) {
      const expandBtn = document.createElement("button");
      expandBtn.type = "button";
      expandBtn.className = "pnl-btn si-expand-trigger-btn";
      expandBtn.title = "Expand Fullscreen Editor";
      expandBtn.style.cssText = "display:inline-flex;align-items:center;justify-content:center;font-size:0.65rem;padding:2px 4px;line-height:1;color:var(--status-info);border-color:var(--status-info-border);margin-left:auto;";
      expandBtn.replaceChildren(createSvgIcon("maximize-2", { size: 11 }));
      expandBtn.addEventListener("click", (e) => {
        e.preventDefault();
        openModalForInput(inp, lbl.textContent.trim(), language);
      });
      lbl.style.display = "flex";
      lbl.style.alignItems = "center";
      lbl.appendChild(expandBtn);
    }

    function openModalForInput(inputEl, labelTitle, lang) {
      openLargeTextEditorModal({
        title: `${step?.id ? `[${step.id}] ` : ""}${labelTitle || inputEl.id}`,
        value: inputEl.value,
        language: lang,
        onSave: (newVal) => {
          inputEl.value = newVal;
          inputEl.dispatchEvent(new Event("input", { bubbles: true }));
          inputEl.dispatchEvent(new Event("change", { bubbles: true }));
        },
        stepId: step?.id,
        wf,
        client: resolvedClient
      });
    }

    let pill = wrap?.querySelector(".si-expand-auto-pill");
    const updatePillLabel = (el, len) => {
      el.replaceChildren(
        createSvgIcon("maximize-2", { size: 11 }),
        document.createTextNode(` Expand Editor (${len} chars)`)
      );
    };
    const checkLength = () => {
      const len = (inp.value || "").length;
      if (len > 60) {
        if (!pill) {
          pill = document.createElement("button");
          pill.type = "button";
          pill.className = "pnl-btn si-expand-auto-pill";
          pill.style.cssText = "display:inline-flex;align-items:center;gap:4px;margin-top:3px;font-size:0.64rem;padding:1px 6px;color:var(--status-info);border-color:var(--status-info-border);background:var(--status-info-bg);border-radius:3px;cursor:pointer;";
          updatePillLabel(pill, len);
          pill.addEventListener("click", (e) => {
            e.preventDefault();
            const title = lbl ? lbl.textContent.trim() : inp.id;
            openModalForInput(inp, title, language);
          });
          wrap.appendChild(pill);
        } else {
          updatePillLabel(pill, len);
          pill.style.display = "inline-flex";
        }
      } else if (pill) {
        pill.style.display = "none";
      }
    };

    inp.addEventListener("input", checkLength);
    checkLength();
  });
}

export function createWorkflowStepInspectorModule({ client, bus }) {
  activeInspectorClient = client;
  let container = null;
  let activeVarPopover = null;
  let rawInputsMode = false;
  let rawOutputsMode = false;
  let showAllCallTargets = false;
  let lastFocusedField = null;
  let inspectorWorkpools = [];
  let inspectorProfiles = [];
  let unsubs = [];

  function extractCallResult(resp) {
    if (!resp || typeof resp !== "object") return {};
    if (typeof client?.unwrapResult === "function") return client.unwrapResult(resp) || {};
    return resp.declarative_output || resp.result || resp.data || resp || {};
  }

  async function loadInferenceTargets() {
    if (!client || typeof client.call !== "function") return;
    try {
      const [wpResp, profResp] = await Promise.all([
        client.call("cognition/workpool/list", {}).catch(() => null),
        client.call("cognition/profile/list", {}).catch(() => null)
      ]);
      const wpData = extractCallResult(wpResp);
      const profData = extractCallResult(profResp);
      const rawWps = wpData.workpools?.workpools || wpData.workpools || [];
      const rawProfs = profData.profiles?.profiles || profData.profiles || [];
      if (Array.isArray(rawWps)) {
        inspectorWorkpools = rawWps;
        bus.setState("studioWorkpools", inspectorWorkpools);
      }
      if (Array.isArray(rawProfs)) {
        inspectorProfiles = rawProfs;
        bus.setState("studioCognitiveProfiles", inspectorProfiles);
      }
      if (container) render();
    } catch (_) {
      // non-fatal if endpoints are unavailable
    }
  }

  function closeVarPopover() {
    if (activeVarPopover) {
      activeVarPopover.remove();
      activeVarPopover = null;
    }
  }

  function attachScopedVariablePicker(targetInput, wf, stepId) {
    closeVarPopover();
    const wrap = targetInput.parentElement;
    if (!wrap) return;
    wrap.style.position = "relative";

    const pop = document.createElement("div");
    pop.className = "scoped-var-popover";
    pop.style.cssText =
      "position:absolute;right:2px;top:0px;z-index:80;display:flex;";
    pop.innerHTML = `<button type="button" class="pnl-btn" title="Insert variable" style="background:var(--accent);color:#fff;border:none;font-family:monospace;font-size:0.58rem;padding:0px 5px;line-height:1.25;border-radius:3px;">+ { }</button>`;

    pop.querySelector("button").addEventListener("mousedown", (e) => {
      e.preventDefault();
      const existingMenu = pop.querySelector(".var-menu-list");
      if (existingMenu) {
        existingMenu.remove();
        return;
      }

      const vars = getAvailableVariables(wf, stepId);
      const menu = document.createElement("div");
      menu.className = "var-menu-list";
      menu.style.cssText = [
        "position:absolute;right:0;top:20px;width:250px;",
        "max-height:190px;overflow-y:auto;background:var(--bg-panel);",
        "border:1px solid var(--accent);border-radius:6px;padding:4px;",
        "box-shadow:0 12px 28px rgba(0,0,0,0.75);display:flex;",
        "flex-direction:column;gap:2px;"
      ].join("");
      menu.innerHTML = vars
        .map(
          v => `
        <button type="button" class="mod-menu-item" data-var="{{ ${escapeHtml(v)} }}" style="font-family:monospace;font-size:0.7rem;padding:4px 6px;">
          {{ ${escapeHtml(v)} }}
        </button>
      `
        )
        .join("");

      menu.querySelectorAll("[data-var]").forEach(item => {
        item.addEventListener("mousedown", (me) => {
          me.preventDefault();
          const token = item.dataset.var;
          const start =
            targetInput.selectionStart ?? targetInput.value.length;
          const end = targetInput.selectionEnd ?? targetInput.value.length;
          targetInput.value =
            targetInput.value.slice(0, start) +
            token +
            targetInput.value.slice(end);
          targetInput.dispatchEvent(new Event("change", { bubbles: true }));
          closeVarPopover();
        });
      });
      pop.appendChild(menu);
    });

    wrap.appendChild(pop);
    activeVarPopover = pop;
  }

  function renderTelemetryInspector(wf, stepId, runTrace) {
    const rawSteps =
      runTrace.steps_data ||
      runTrace.context_json?.steps ||
      runTrace.output?.steps ||
      runTrace.step_outputs ||
      {};
    const traceSteps = {};
    for (const [k, v] of Object.entries(rawSteps || {})) {
      if (v && typeof v === "object" && !Array.isArray(v)) {
        traceSteps[k] = {
          ...v,
          status: v.status || (v.error ? "failed" : "completed"),
          output: v.output !== undefined ? v.output : v
        };
      } else {
        traceSteps[k] = {
          status: "completed",
          output: v
        };
      }
    }
    const stepLog = Array.isArray(runTrace.step_log)
      ? runTrace.step_log
      : Array.isArray(runTrace.context_json?.step_log)
        ? runTrace.context_json.step_log
        : [];
    for (const entry of stepLog) {
      if (entry && entry.step_id) {
        const existing = traceSteps[entry.step_id];
        traceSteps[entry.step_id] = {
          ...(existing && typeof existing === "object" ? existing : {}),
          status: entry.status || existing?.status || (entry.error ? "failed" : "completed"),
          output: existing?.output !== undefined ? existing.output : entry.output,
          error: entry.error || existing?.error || null,
          reason: entry.reason || existing?.reason || null
        };
      }
    }

    const stepEntry = stepId === "__ingress__" ? null : traceSteps[stepId];
    const stepStatus = stepId === "__ingress__"
      ? "completed"
      : String(stepEntry?.status || (stepEntry ? "completed" : "skipped")).toLowerCase();
    const wasExecuted = stepId === "__ingress__" || (Boolean(stepEntry) && stepStatus !== "skipped");
    const isFailed = stepStatus === "failed" || Boolean(stepEntry?.error);
    const pillClass = isFailed ? "err" : wasExecuted ? "ok" : "";
    const pillLabel = isFailed
      ? "FAILED"
      : wasExecuted
        ? stepStatus.toUpperCase()
        : "SKIPPED";

    const runCtx =
      runTrace.run_context ||
      runTrace.context_json?.run?.context ||
      runTrace.context_json ||
      runTrace.input ||
      {};
    const stepOut =
      stepId === "__ingress__"
        ? runCtx
        : (!wasExecuted || stepStatus === "skipped")
          ? { status: "skipped", reason: stepEntry?.reason || "dead_path" }
          : (stepEntry?.output !== undefined ? stepEntry.output : stepEntry);

    container.innerHTML = `
      <div class="si-wrap">
        <div class="si-hdr">
          <span>📊 STEP TELEMETRY: <code>${escapeHtml(stepId)}</code></span>
          <span class="status-pill ${pillClass}">${escapeHtml(pillLabel)}</span>
        </div>
        <div style="font-size:0.7rem;color:var(--muted);font-family:monospace;">
          Run: <code>${escapeHtml(runTrace.run_id)}</code> • ${formatDateTime(runTrace.updated_at || runTrace.created_at || runTrace.started_at)}
        </div>
        <div>
          <label class="si-lbl">STEP OUTPUT PAYLOAD</label>
          <pre class="si-pre" style="max-height:210px;">${escapeHtml(JSON.stringify(stepOut, null, 2))}</pre>
        </div>
        <div style="flex:1;display:flex;flex-direction:column;min-height:0;">
          <label class="si-lbl">RUN CONTEXT STATE</label>
          <pre class="si-pre" style="flex:1;">${escapeHtml(JSON.stringify(runCtx, null, 2))}</pre>
        </div>
      </div>
    `;
  }

  function renderIngressMetadataInspector(wf, canEdit) {
    const surfaces = Array.isArray(wf.allowed_surfaces)
      ? wf.allowed_surfaces
      : ["edge", "http", "uds"];
    const isAdmin = client.role === "admin";
    const isComposite = deriveWorkflowTier(wf.steps_json || wf.steps, wf.class_path).tier === "composite";
    const unwrappedIn = unwrapSchemaProperties(wf.input_schema);
    const unwrappedOut = unwrapSchemaProperties(wf.output_schema);
    const schemaEntries = unwrappedIn.entries;
    const outEntries = unwrappedOut.entries;
    const STANDARD_WF_TAGS = ["component", "command", "system"];
    const wfTags = Array.isArray(wf.tags)
      ? Array.from(new Set(wf.tags.map(t => String(t).trim().toLowerCase()).filter(Boolean)))
      : [];
    const customWfTags = wfTags.filter(t => !STANDARD_WF_TAGS.includes(t));

    const inputsRowsHtml = rawInputsMode
      ? `<textarea id="si-schema-raw" class="si-inp" rows="4" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(wf.input_schema || {}, null, 2))}</textarea>`
      : `
      <div style="display:flex;flex-direction:column;gap:5px;">
        ${
          schemaEntries.length
            ? schemaEntries
                .map(([k, v], idx) => {
                  const tVal =
                    typeof v === "object" && v !== null
                      ? v.type || "string"
                      : String(v || "string");
                  const defVal =
                    typeof v === "object" && v !== null
                      ? v.default ?? ""
                      : "";
                  const isReq = unwrappedIn.required.has(k);
                  return `
            <div style="display:grid;grid-template-columns:minmax(0,1fr) 76px minmax(0,1fr) auto;gap:4px;align-items:center;">
              <input type="text" class="si-inp si-in-key" data-idx="${idx}" data-orig-key="${escapeHtml(k)}" value="${escapeHtml(k)}" placeholder="key (e.g. room_id)" title="${isReq ? "Required input property" : "Optional input property"}" ${canEdit ? "" : "disabled"} />
              <select class="si-inp si-in-type" data-idx="${idx}" ${canEdit ? "" : "disabled"}>
                ${["string", "integer", "number", "boolean", "object", "array"]
                  .map(
                    tp =>
                      `<option value="${tp}" ${tVal === tp ? "selected" : ""}>${tp}</option>`
                  )
                  .join("")}
              </select>
              <input type="text" class="si-inp si-in-def" data-idx="${idx}" value="${escapeHtml(defVal)}" placeholder="optional default" title="Default value (optional)" ${canEdit ? "" : "disabled"} />
              ${canEdit ? `<button type="button" class="pnl-btn si-in-del" data-key="${escapeHtml(k)}" title="Remove input" style="color:var(--status-danger);">×</button>` : ""}
            </div>
          `;
                })
                .join("")
            : `<div style="font-size:0.72rem;color:var(--muted);font-style:italic;">No declared inputs.</div>`
        }
        ${canEdit ? `<button type="button" id="si-add-input-btn" class="pnl-btn" style="align-self:flex-start;border-style:dashed;margin-top:2px;">+ Add input</button>` : ""}
        <div style="font-size:0.68rem;color:var(--muted);">
          Inputs in <code>run.context</code> (with optional default values for templates, cron, & bus runs).
        </div>
      </div>
    `;

    const outputsRowsHtml = rawOutputsMode
      ? `<textarea id="si-out-schema-raw" class="si-inp" rows="4" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(wf.output_schema || {}, null, 2))}</textarea>`
      : `
      <div style="display:flex;flex-direction:column;gap:5px;">
        ${
          outEntries.length
            ? outEntries
                .map(([k, v], idx) => {
                  const tVal =
                    typeof v === "object" && v !== null
                      ? v.type || "string"
                      : String(v || "string");
                  const descVal =
                    typeof v === "object" && v !== null
                      ? v.description ?? ""
                      : "";
                  return `
            <div style="display:grid;grid-template-columns:1fr 82px 1fr auto;gap:4px;align-items:center;">
              <input type="text" class="si-inp si-out-key" data-idx="${idx}" data-orig-key="${escapeHtml(k)}" value="${escapeHtml(k)}" placeholder="output key (e.g. reply)" ${canEdit ? "" : "disabled"} />
              <select class="si-inp si-out-type" data-idx="${idx}" ${canEdit ? "" : "disabled"}>
                ${["string", "integer", "number", "boolean", "object", "array"]
                  .map(
                    tp =>
                      `<option value="${tp}" ${tVal === tp ? "selected" : ""}>${tp}</option>`
                  )
                  .join("")}
              </select>
              <input type="text" class="si-inp si-out-desc" data-idx="${idx}" value="${escapeHtml(descVal)}" placeholder="description (optional)" ${canEdit ? "" : "disabled"} />
              ${canEdit ? `<button type="button" class="pnl-btn si-out-del" data-key="${escapeHtml(k)}" title="Remove output" style="color:var(--status-danger);">×</button>` : ""}
            </div>
          `;
                })
                .join("")
            : `<div style="font-size:0.72rem;color:var(--muted);font-style:italic;">No declared outputs.</div>`
        }
        ${canEdit ? `<button type="button" id="si-add-output-btn" class="pnl-btn" style="align-self:flex-start;border-style:dashed;margin-top:2px;">+ Add output</button>` : ""}
        <div style="font-size:0.68rem;color:var(--muted);">
          Keys returned in <code>steps.&lt;call&gt;.output</code> for downstream steps & callers.
        </div>
      </div>
    `;

    container.innerHTML = `
      <div class="si-wrap">
        <div class="si-hdr">
          <span title="Name, description, and expected inputs/outputs are returned by workflow.introspect to AI cognition loops and tool catalogs. Renaming class_path automatically updates caller references on save.">
            ⚙️ WORKFLOW SETTINGS <small style="color:var(--status-info);cursor:help;font-weight:400;">ⓘ</small>
          </span>
          ${canEdit ? `<button type="button" id="si-del-wf-btn" class="pnl-btn" style="color:var(--status-danger);border-color:var(--status-danger);">🗑️ Delete Flow</button>` : ""}
        </div>

        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:3px;">
            <label class="si-lbl" style="margin:0;">CLASS PATH</label>
            ${client?.principalId ? `
              <button type="button" id="si-wf-prefix-btn" class="pnl-btn"
                ${(wf.is_locked || !canEdit) ? 'disabled style="font-size:0.65rem;padding:1px 6px;color:var(--status-info);border-color:var(--status-info-border);opacity:0.45;cursor:not-allowed;" title="Unlock or clone this workflow first before changing its class_path"' : 'style="font-size:0.65rem;padding:1px 6px;color:var(--status-info);border-color:var(--status-info-border);" title="Insert your personal workflow namespace prefix"'}
              >
                👤 identity.user.${escapeHtml(client.principalId)}.*
              </button>
            ` : ""}
          </div>
          <input id="si-wf-cp" class="si-inp" type="text" value="${escapeHtml(wf.class_path)}"
            ${canEdit && !wf.is_locked ? "" : "disabled"}
            style="${wf.is_locked ? 'opacity:0.45;cursor:not-allowed;' : ''}"
            title="${wf.is_locked ? 'Unlock or clone this workflow first before changing its class_path' : ''}"
          />
        </div>

        <div>
          <label class="si-lbl">SHORT SLASH ALIASES (comma-separated)</label>
          <input id="si-wf-aliases" class="si-inp" type="text" value="${escapeHtml(Array.isArray(wf.aliases) ? wf.aliases.join(', ') : '')}" placeholder="triage-check, status-report" ${canEdit ? "" : "disabled"} />
        </div>

        <div>
          <label class="si-lbl">WORKFLOW TAGS</label>
          <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;padding:6px;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;">
            ${STANDARD_WF_TAGS.map(tg => {
              const active = wfTags.includes(tg);
              return `<button type="button" class="pnl-btn si-wf-tag-chip ${active ? "active" : ""}" data-tag="${escapeHtml(tg)}" ${canEdit ? "" : "disabled"} style="font-size:0.69rem;padding:2px 7px;${active ? "border-color:var(--status-info);color:var(--status-info);" : ""}">${escapeHtml(tg)}</button>`;
            }).join("")}
            ${customWfTags.map(tg => `
              <span style="display:inline-flex;align-items:center;gap:4px;font-size:0.69rem;padding:2px 6px;border-radius:4px;background:var(--accent-soft);border:1px solid var(--accent-border);color:var(--accent-text);">
                ${escapeHtml(tg)}
                ${canEdit ? `<button type="button" class="si-wf-custom-tag-rm" data-tag="${escapeHtml(tg)}" style="background:none;border:none;color:var(--status-danger);cursor:pointer;padding:0;font-size:0.75rem;line-height:1;">×</button>` : ""}
              </span>
            `).join("")}
            ${canEdit ? `
              <div style="display:flex;gap:4px;align-items:center;margin-left:auto;">
                <input id="si-wf-tag-add-inp" class="si-inp" type="text" placeholder="custom tag" style="width:92px;padding:2px 5px;font-size:0.69rem;" />
                <button type="button" id="si-wf-tag-add-btn" class="pnl-btn" style="font-size:0.68rem;padding:2px 6px;">+ Tag</button>
              </div>
            ` : ""}
          </div>
        </div>

        <div>
          <label class="si-lbl">NAME</label>
          <input id="si-wf-name" class="si-inp" style="font-family:inherit;" type="text" value="${escapeHtml(wf.name || "")}" ${canEdit ? "" : "disabled"} />
        </div>

        <div>
          <label class="si-lbl">DESCRIPTION</label>
          <textarea id="si-wf-desc" class="si-inp" style="font-family:inherit;" rows="3" ${canEdit ? "" : "disabled"}>${escapeHtml(wf.description || "")}</textarea>
        </div>

        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
            <label class="si-lbl" style="margin:0;">EXPECTED INPUTS (RUN.CONTEXT)</label>
            <button type="button" id="si-toggle-raw-schema" class="pnl-btn" style="font-size:0.65rem;">{} Raw JSON</button>
          </div>
          ${inputsRowsHtml}
        </div>

        <div style="border-top:1px solid var(--border);padding-top:8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
            <label class="si-lbl" style="margin:0;">DECLARED OUTPUTS (RESULT CONTRACT)</label>
            <button type="button" id="si-toggle-raw-out-schema" class="pnl-btn" style="font-size:0.65rem;">{} Raw JSON</button>
          </div>
          ${outputsRowsHtml}
        </div>

        <label style="display:inline-flex;align-items:center;gap:7px;font-size:0.75rem;cursor:${canEdit ? "pointer" : "not-allowed"};padding:4px 0;">
          <input id="si-wf-enabled" type="checkbox" ${wf.enabled !== false ? "checked" : ""} ${canEdit ? "" : "disabled"} />
          <span><b>Enabled</b> <span style="color:var(--muted);">(active for execution; uncheck to keep disabled)</span></span>
        </label>

        <label style="display:inline-flex;align-items:center;gap:7px;font-size:0.75rem;cursor:${canEdit ? "pointer" : "not-allowed"};padding:4px 0;">
          <input id="si-wf-ai-invokable" type="checkbox" ${wf.ai_invokable !== false ? "checked" : ""} ${canEdit ? "" : "disabled"} />
          <span><b>AI-invokable</b> <span style="color:var(--muted);">(listed in agent tool catalogs; uncheck for concise prompts)</span></span>
        </label>

        ${(isComposite || isAdmin) ? `
          <label style="display:inline-flex;align-items:center;gap:7px;font-size:0.75rem;cursor:${canEdit ? "pointer" : "not-allowed"};padding:2px 0;">
            <input id="si-wf-tpl" type="checkbox" ${wf.is_template ? "checked" : ""} ${canEdit ? "" : "disabled"} />
            <span><b>Publish as Cloneable Template</b> <span style="color:var(--muted);">(allow other users to clone a copy)</span></span>
          </label>
        ` : ""}

        <div style="border-top:1px solid var(--border);padding-top:8px;">
          <label class="si-lbl">ALLOWED SURFACES</label>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;font-size:0.75rem;padding:6px 8px;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;">
            ${[
              { id: "boot", label: "boot" },
              { id: "http", label: "http" },
              { id: "edge", label: "edge" },
              { id: "uds", label: "uds" },
              { id: "bus", label: "bus" },
              { id: "cron", label: "cron" }
            ]
              .map(
                sf => `
              <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;">
                <input type="checkbox" class="si-surf-cb" value="${sf.id}" ${surfaces.includes(sf.id) ? "checked" : ""} ${canEdit ? "" : "disabled"} />
                <code>${sf.label}</code>
              </label>
            `
              )
              .join("")}
          </div>
        </div>

        <div>
          <label class="si-lbl">EVENT BUS CHANNEL FILTER</label>
          <input id="si-wf-channel" class="si-inp" type="text" value="${escapeHtml(wf.event_channel || "")}" placeholder="room:*:events" ${canEdit ? "" : "disabled"} />
        </div>

        <div>
          <label class="si-lbl">CRON SCHEDULE EXPRESSION</label>
          <input id="si-wf-cron" class="si-inp" type="text" value="${escapeHtml(wf.cron_expression || "")}" placeholder="*/5 * * * *" ${canEdit ? "" : "disabled"} />
        </div>

        ${!canEdit ? `<div style="font-size:0.72rem;color:var(--status-warn);">🔒 Unlock workflow in the top bar to edit settings.</div>` : ""}
      </div>
    `;

    container.querySelector("#si-toggle-raw-schema")?.addEventListener("click", () => {
      rawInputsMode = !rawInputsMode;
      render();
    });

    container.querySelector("#si-toggle-raw-out-schema")?.addEventListener("click", () => {
      rawOutputsMode = !rawOutputsMode;
      render();
    });

    container.querySelector("#si-del-wf-btn")?.addEventListener("click", async () => {
      if (!(await uiConfirm({
        title: "Delete Workflow",
        message: `Delete workflow "${wf.class_path}" permanently?`,
        confirmLabel: "Delete Workflow",
        danger: true
      }))) return;
      try {
        const resp = await client.call("workflow/studio/delete", {
          class_path: wf.class_path
        });
        unwrapClientOrThrow(client, resp);
        localStorage.removeItem(getDraftStorageKey(wf.class_path));
        bus.setState("activeWorkflow", null);
        bus.emit("workflow:catalog:refresh");
        showPortalToast(`Deleted workflow '${wf.class_path}'.`);
      } catch (err) {
        showPortalToast(err?.message || "Failed deleting workflow", true);
      }
    });

    if (!canEdit) return;

    const syncMeta = () => {
      let nextCp =
        container.querySelector("#si-wf-cp").value.trim() || wf.class_path;
      if (client.role !== "admin") {
        const reqPrefix = `identity.user.${client.principalId}.`;
        if (!nextCp.startsWith(reqPrefix)) {
          const slug = nextCp.split(".").pop() || "custom";
          nextCp = `${reqPrefix}${slug}`;
          container.querySelector("#si-wf-cp").value = nextCp;
        }
      }
      wf.class_path = nextCp;
      const cpParts = nextCp.split(".").filter(Boolean);
      if (cpParts[0]) wf.domain = cpParts[0];
      if (cpParts[1]) wf.category = cpParts[1];
      if (cpParts[cpParts.length - 1]) wf.tag = cpParts[cpParts.length - 1];
      wf.title = container.querySelector("#si-wf-name").value;
      const rawAliases = container.querySelector("#si-wf-aliases")?.value || "";
      wf.aliases = rawAliases.split(",").map(s => s.trim().replace(/^\/+/, "")).filter(Boolean);
      wf.name = container.querySelector("#si-wf-name").value;
      wf.description = container.querySelector("#si-wf-desc").value;
      wf.allowed_surfaces = Array.from(
        container.querySelectorAll(".si-surf-cb:checked")
      ).map(cb => cb.value);
      wf.event_channel = container.querySelector("#si-wf-channel").value.trim();
      wf.cron_expression = container.querySelector("#si-wf-cron").value.trim();
      wf.enabled = Boolean(
        container.querySelector("#si-wf-enabled")?.checked
      );
      wf.ai_invokable = Boolean(
        container.querySelector("#si-wf-ai-invokable")?.checked
      );
      wf.is_template =
        (wf.tier === "composite" || client.role === "admin")
          ? Boolean(container.querySelector("#si-wf-tpl")?.checked)
          : false;
      wf.tags = Array.isArray(wf.tags) ? wf.tags : [];
      markWorkflowDirty(wf, bus);
    };

    container.querySelectorAll(".si-wf-tag-chip").forEach(btn => {
      btn.addEventListener("click", () => {
        const tg = String(btn.dataset.tag || "").trim().toLowerCase();
        if (!tg) return;
        const cur = Array.isArray(wf.tags)
          ? wf.tags.map(t => String(t).trim().toLowerCase()).filter(Boolean)
          : [];
        if (cur.includes(tg)) wf.tags = cur.filter(t => t !== tg);
        else wf.tags = [...cur, tg];
        markWorkflowDirty(wf, bus);
        render();
      });
    });

    container.querySelectorAll(".si-wf-custom-tag-rm").forEach(btn => {
      btn.addEventListener("click", () => {
        const tg = String(btn.dataset.tag || "").trim().toLowerCase();
        wf.tags = (Array.isArray(wf.tags) ? wf.tags : []).filter(
          t => String(t).trim().toLowerCase() !== tg
        );
        markWorkflowDirty(wf, bus);
        render();
      });
    });

    const addCustomWfTag = () => {
      const inp = container.querySelector("#si-wf-tag-add-inp");
      if (!inp) return;
      const slug = String(inp.value || "")
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9_-]+/g, "_");
      if (!slug) return;
      const cur = Array.isArray(wf.tags)
        ? wf.tags.map(t => String(t).trim().toLowerCase()).filter(Boolean)
        : [];
      if (!cur.includes(slug)) {
        wf.tags = [...cur, slug];
        markWorkflowDirty(wf, bus);
      }
      render();
    };

    container.querySelector("#si-wf-tag-add-btn")?.addEventListener("click", addCustomWfTag);
    container.querySelector("#si-wf-tag-add-inp")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addCustomWfTag();
      }
    });

    container
      .querySelectorAll(
        "#si-wf-cp, #si-wf-aliases, #si-wf-name, #si-wf-desc, #si-wf-channel, #si-wf-cron, #si-wf-enabled, #si-wf-ai-invokable, #si-wf-tpl, .si-surf-cb"
      )
      .forEach(el => {
        el.addEventListener("change", syncMeta);
        if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
          el.addEventListener("input", syncMeta);
        }
      });

    container.querySelector("#si-wf-prefix-btn")?.addEventListener("click", () => {
      const inp = container.querySelector("#si-wf-cp");
      if (!inp || !canEdit || wf.is_locked) return;
      const prefix = `identity.user.${client.principalId}.`;
      const curVal = inp.value.trim();
      if (!curVal.startsWith(prefix)) {
        const slug = curVal ? curVal.split(".").pop() : "";
        inp.value = `${prefix}${slug}`;
      } else {
        inp.value = prefix;
      }
      inp.focus();
      inp.setSelectionRange(inp.value.length, inp.value.length);
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    });

    // Expected Inputs with Default Values
    container.querySelector("#si-add-input-btn")?.addEventListener("click", () => {
      const cur = unwrapSchemaProperties(wf.input_schema);
      const nextProps = { ...cur.properties };
      const nextKey = `param_${Object.keys(nextProps).length + 1}`;
      nextProps[nextKey] = { type: "string", default: "" };
      wf.input_schema = wrapSchemaProperties(wf.input_schema, nextProps);
      markWorkflowDirty(wf, bus);
      render();
    });

    container.querySelectorAll(".si-in-del").forEach(btn => {
      btn.addEventListener("click", () => {
        const cur = unwrapSchemaProperties(wf.input_schema);
        const nextProps = { ...cur.properties };
        delete nextProps[btn.dataset.key];
        wf.input_schema = wrapSchemaProperties(wf.input_schema, nextProps);
        markWorkflowDirty(wf, bus);
        render();
      });
    });

    const rebuildInputsFromRows = () => {
      const prevProps = unwrapSchemaProperties(wf.input_schema).properties;
      const nextProps = {};
      const keys = container.querySelectorAll(".si-in-key");
      const types = container.querySelectorAll(".si-in-type");
      const defs = container.querySelectorAll(".si-in-def");
      keys.forEach((kEl, i) => {
        const k = kEl.value.trim();
        const origKey = kEl.dataset.origKey || k;
        const base =
          prevProps[origKey] && typeof prevProps[origKey] === "object"
            ? { ...prevProps[origKey] }
            : {};
        const t = types[i]?.value || "string";
        const d = defs[i]?.value ?? "";
        if (k) {
          base.type = t;
          if (d !== "") base.default = d;
          else delete base.default;
          nextProps[k] = base;
          kEl.dataset.origKey = k;
        }
      });
      wf.input_schema = wrapSchemaProperties(wf.input_schema, nextProps);
      markWorkflowDirty(wf, bus);
    };

    container
      .querySelectorAll(".si-in-key, .si-in-type, .si-in-def")
      .forEach(el => {
        el.addEventListener("change", rebuildInputsFromRows);
        if (el.tagName === "INPUT") el.addEventListener("input", rebuildInputsFromRows);
      });

    const rawSchemaEl = container.querySelector("#si-schema-raw");
    rawSchemaEl?.addEventListener("input", (e) => {
      try {
        wf.input_schema = JSON.parse(e.target.value || "{}");
        markWorkflowDirty(wf, bus);
      } catch (_) {}
    });
    rawSchemaEl?.addEventListener("change", (e) => {
      try {
        wf.input_schema = JSON.parse(e.target.value || "{}");
        markWorkflowDirty(wf, bus);
      } catch (err) {
        uiToast("Invalid input_schema JSON: " + err.message, "error");
      }
    });

    // Declared Outputs Contract
    container.querySelector("#si-add-output-btn")?.addEventListener("click", () => {
      const cur = unwrapSchemaProperties(wf.output_schema);
      const nextProps = { ...cur.properties };
      const nextKey = `out_${Object.keys(nextProps).length + 1}`;
      nextProps[nextKey] = { type: "string", description: "" };
      wf.output_schema = wrapSchemaProperties(wf.output_schema, nextProps);
      markWorkflowDirty(wf, bus);
      render();
    });

    container.querySelectorAll(".si-out-del").forEach(btn => {
      btn.addEventListener("click", () => {
        const cur = unwrapSchemaProperties(wf.output_schema);
        const nextProps = { ...cur.properties };
        delete nextProps[btn.dataset.key];
        wf.output_schema = wrapSchemaProperties(wf.output_schema, nextProps);
        markWorkflowDirty(wf, bus);
        render();
      });
    });

    const rebuildOutputsFromRows = () => {
      const prevProps = unwrapSchemaProperties(wf.output_schema).properties;
      const nextProps = {};
      const keys = container.querySelectorAll(".si-out-key");
      const types = container.querySelectorAll(".si-out-type");
      const descs = container.querySelectorAll(".si-out-desc");
      keys.forEach((kEl, i) => {
        const k = kEl.value.trim();
        const origKey = kEl.dataset.origKey || k;
        const base =
          prevProps[origKey] && typeof prevProps[origKey] === "object"
            ? { ...prevProps[origKey] }
            : {};
        const t = types[i]?.value || "string";
        const desc = descs[i]?.value ?? "";
        if (k) {
          base.type = t;
          base.description = desc;
          nextProps[k] = base;
          kEl.dataset.origKey = k;
        }
      });
      wf.output_schema = wrapSchemaProperties(wf.output_schema, nextProps);
      markWorkflowDirty(wf, bus);
    };

    container
      .querySelectorAll(".si-out-key, .si-out-type, .si-out-desc")
      .forEach(el => {
        el.addEventListener("change", rebuildOutputsFromRows);
        if (el.tagName === "INPUT") el.addEventListener("input", rebuildOutputsFromRows);
      });

    const rawOutSchemaEl = container.querySelector("#si-out-schema-raw");
    rawOutSchemaEl?.addEventListener("input", (e) => {
      try {
        wf.output_schema = JSON.parse(e.target.value || "{}");
        markWorkflowDirty(wf, bus);
      } catch (_) {}
    });
    rawOutSchemaEl?.addEventListener("change", (e) => {
      try {
        wf.output_schema = JSON.parse(e.target.value || "{}");
        markWorkflowDirty(wf, bus);
      } catch (err) {
        uiToast("Invalid output_schema JSON: " + err.message, "error");
      }
    });

    attachExpandEditorButtons(container, wf, null, canEdit, client);
  }

  function render() {
    closeVarPopover();
    if (!container) return;

    const wf = bus.getState("activeWorkflow");
    const stepId = bus.getState("activeStepId") || "__ingress__";
    const activeRunTrace = bus.getState("activeRunTrace");

    if (!wf) {
      container.innerHTML = `<div style="padding:14px;color:var(--muted);font-size:0.78rem;">Select a workflow to inspect its Ingress & Steps.</div>`;
      return;
    }

    if (activeRunTrace) {
      renderTelemetryInspector(wf, stepId, activeRunTrace);
      return;
    }

    const isAdmin = client.role === "admin";
    const canEdit =
      !wf.is_locked &&
      (isAdmin || wf.owner_principal_id === client.principalId);

    if (stepId === "__ingress__") {
      renderIngressMetadataInspector(wf, canEdit);
      return;
    }

    const steps = Array.isArray(wf.steps_json) ? wf.steps_json : [];
    const step = steps.find(s => s.id === stepId);
    if (!step) {
      renderIngressMetadataInspector(wf, canEdit);
      return;
    }

    const isT1Allowed = (isAdmin || client.role === "operator") && !isUserWorkflowNamespace(wf.class_path);
    const availableTypes = isT1Allowed
      ? [...STEP_TYPES_T2, ...STEP_TYPES_T1_EXTRA]
      : STEP_TYPES_T2;
    const isStepForbiddenT1 = !isT1Allowed && T1_ONLY_STEP_TYPES.has(String(step.type || "").trim());
    const stepTargetOptions = steps
      .filter(s => s.id !== step.id)
      .map(
        s =>
          `<option value="${escapeHtml(s.id)}">${escapeHtml(s.id)} (${escapeHtml(s.type)})</option>`
      )
      .join("");
    const availVars = getAvailableVariables(wf, step.id);
    const catalog = bus.getState("workflowCatalog", []) || [];
    const stepValidation = validateWorkflowStep(step, catalog, SUBSTRATE_ACTIONS, wf.class_path || "");

    const t = step.type || "transform";
    let typeSpecificHtml = "";

    if (t === "switch") {
      if (!Array.isArray(step.cases)) step.cases = [];
      const casesHtml = step.cases
        .map((c, idx) => {
          const exprVal = c.expression ?? c.match ?? c.condition ?? "";
          return `
          <div class="si-box">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <span style="font-size:0.7rem;font-weight:700;color:var(--status-warn);font-family:monospace;">① Case #${idx + 1}</span>
              ${canEdit ? `<button type="button" class="pnl-btn sw-del-case" data-cidx="${idx}" style="color:var(--status-danger);">🗑️ Remove</button>` : ""}
            </div>
            <div class="si-grid2">
              <div>
                <label class="si-lbl">Case ID</label>
                <input type="text" class="si-inp sw-case-id" data-cidx="${idx}" value="${escapeHtml(c.id || `case_${idx + 1}`)}" ${canEdit ? "" : "disabled"} />
              </div>
              <div>
                <label class="si-lbl">Target Step (Jump To)</label>
                <select class="si-inp sw-case-target" data-cidx="${idx}" ${canEdit ? "" : "disabled"}>
                  <option value="${escapeHtml(c.target || "")}">${escapeHtml(c.target || "-- Select Target --")}</option>
                  ${stepTargetOptions}
                </select>
              </div>
            </div>
            ${
              canEdit
                ? `
              <div>
                <label class="si-lbl" style="color:var(--status-info);">✨ Quick Condition Builder</label>
                <div style="display:grid;grid-template-columns:1fr auto 85px auto;gap:4px;">
                  <select class="si-inp sw-qb-left" data-cidx="${idx}">
                    <option value="">Variable...</option>
                    ${availVars.map(v => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`).join("")}
                  </select>
                  <select class="si-inp sw-qb-op" data-cidx="${idx}">
                    <option value="==">==</option>
                    <option value="!=">!=</option>
                    <option value=">=">&gt;=</option>
                    <option value="<=">&lt;=</option>
                    <option value=">">&gt;</option>
                    <option value="<">&lt;</option>
                    <option value="truthy">is truthy</option>
                  </select>
                  <input type="text" class="si-inp sw-qb-right" data-cidx="${idx}" placeholder="Value..." />
                  <button type="button" class="pnl-btn sw-qb-apply" data-cidx="${idx}" style="background:var(--accent);color:#fff;border:none;">Set</button>
                </div>
              </div>
            `
                : ""
            }
            <div>
              <label class="si-lbl">Boolean Expression</label>
              <input type="text" class="si-inp sw-case-expr si-var-able" data-cidx="${idx}" value="${escapeHtml(exprVal)}" ${canEdit ? "" : "disabled"} />
            </div>
          </div>
        `;
        })
        .join("");

      typeSpecificHtml = `
        <div>
          <label class="si-lbl">Switch Evaluation Mode</label>
          <select id="si-sw-mode" class="si-inp" ${canEdit ? "" : "disabled"}>
            <option value="distinct" ${step.mode !== "classic" ? "selected" : ""}>Distinct (First matching branch only)</option>
            <option value="classic" ${step.mode === "classic" ? "selected" : ""}>Classic (All matching branches)</option>
          </select>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <label class="si-lbl" style="margin:0;">EXIT CASES (${step.cases.length})</label>
            ${canEdit ? `<button type="button" id="si-sw-add-case" class="btn btn-sm">+ Add Case</button>` : ""}
          </div>
          ${casesHtml || `<div style="font-size:0.73rem;color:var(--muted);padding:6px;">No cases defined. Click "+ Add Case".</div>`}
        </div>
        <div>
          <label class="si-lbl">Default / Fallback Target Step</label>
          <select id="si-sw-default" class="si-inp" ${canEdit ? "" : "disabled"}>
            <option value="${escapeHtml(step.default || "")}">${escapeHtml(step.default || "-- None (End Branch) --")}</option>
            <option value="">-- None (End Branch) --</option>
            ${stepTargetOptions}
          </select>
        </div>
      `;
    } else if (t === "condition") {
      typeSpecificHtml = `
        ${
          canEdit
            ? `
          <div class="si-box">
            <label class="si-lbl" style="color:var(--status-info);">✨ Quick Condition Builder</label>
            <div style="display:grid;grid-template-columns:1fr auto 85px auto;gap:4px;">
              <select id="si-cond-qb-left" class="si-inp">
                <option value="">Variable...</option>
                ${availVars.map(v => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`).join("")}
              </select>
              <select id="si-cond-qb-op" class="si-inp">
                <option value="==">==</option>
                <option value="!=">!=</option>
                <option value=">=">&gt;=</option>
                <option value="<=">&lt;=</option>
                <option value=">">&gt;</option>
                <option value="<">&lt;</option>
                <option value="truthy">is truthy</option>
              </select>
              <input id="si-cond-qb-right" class="si-inp" type="text" placeholder="Value..." />
              <button type="button" id="si-cond-qb-set" class="pnl-btn" style="background:var(--accent);color:#fff;border:none;">Set</button>
            </div>
          </div>
        `
            : ""
        }
        <div>
          <label class="si-lbl">Condition Expression</label>
          <input id="si-expr" class="si-inp si-var-able" type="text" value="${escapeHtml(step.expression || "")}" ${canEdit ? "" : "disabled"} />
        </div>
        <div class="si-grid2">
          <div>
            <label class="si-lbl" style="color:var(--status-success);">✓ On True Target Step</label>
            <select id="si-ontrue" class="si-inp" ${canEdit ? "" : "disabled"}>
              <option value="">-- End --</option>
              ${steps
                .filter(s => s.id !== step.id)
                .map(
                  s =>
                    `<option value="${escapeHtml(s.id)}" ${step.on_true === s.id ? "selected" : ""}>${escapeHtml(s.id)} (${escapeHtml(s.type)})</option>`
                )
                .join("")}
            </select>
          </div>
          <div>
            <label class="si-lbl" style="color:var(--status-danger);">✕ On False Target Step</label>
            <select id="si-onfalse" class="si-inp" ${canEdit ? "" : "disabled"}>
              <option value="">-- End --</option>
              ${steps
                .filter(s => s.id !== step.id)
                .map(
                  s =>
                    `<option value="${escapeHtml(s.id)}" ${step.on_false === s.id ? "selected" : ""}>${escapeHtml(s.id)} (${escapeHtml(s.type)})</option>`
                )
                .join("")}
            </select>
          </div>
        </div>
      `;
    } else if (t === "ephemeral_state") {
      const op = (step.op || step.operation || "get").toLowerCase();
      typeSpecificHtml = `
        <div class="si-grid2">
          <div>
            <label class="si-lbl">EKV Operation (op)</label>
            <select id="si-ekv-op" class="si-inp" ${canEdit ? "" : "disabled"}>
              ${[
                ["get", "GET (Read Key)"],
                ["set", "SET (Write Key)"],
                ["incr", "INCR (Increment)"],
                ["del", "DEL (Delete Key)"],
                ["hget", "HGET (Hash Read)"],
                ["hset", "HSET (Hash Write)"],
                ["hdel", "HDEL (Hash Delete)"],
                ["sadd", "SADD (Set Add)"],
                ["srem", "SREM (Set Remove)"],
                ["smembers", "SMEMBERS (Set Members)"],
                ["sismember", "SISMEMBER (Set Exists)"],
                ["expire", "EXPIRE (Set TTL)"]
              ]
                .map(
                  ([val, lbl]) =>
                    `<option value="${val}" ${op === val ? "selected" : ""}>${lbl}</option>`
                )
                .join("")}
            </select>
          </div>
          <div>
            <label class="si-lbl">TTL Seconds (Optional)</label>
            <input id="si-ekv-ttl" class="si-inp" type="number" value="${escapeHtml(step.ttl || "")}" placeholder="No expiry" ${canEdit ? "" : "disabled"} />
          </div>
        </div>
        <div>
          <label class="si-lbl">Storage Key</label>
          <input id="si-ekv-key" class="si-inp si-var-able" type="text" value="${escapeHtml(step.key || "")}" ${canEdit ? "" : "disabled"} />
        </div>
        ${
          ["hget", "hset", "hdel"].includes(op)
            ? `
          <div>
            <label class="si-lbl">Hash Field</label>
            <input id="si-ekv-field" class="si-inp si-var-able" type="text" value="${escapeHtml(step.field || "")}" ${canEdit ? "" : "disabled"} />
          </div>
        `
            : ""
        }
        ${
          ["set", "hset", "sadd", "srem", "sismember"].includes(op)
            ? `
          <div>
            <label class="si-lbl">Value to Write</label>
            <input id="si-ekv-val" class="si-inp si-var-able" type="text" value="${escapeHtml(typeof step.value === "object" ? JSON.stringify(step.value) : step.value ?? "")}" ${canEdit ? "" : "disabled"} />
          </div>
        `
            : ""
        }
        ${
          op === "incr"
            ? `
          <div>
            <label class="si-lbl">Increment Amount</label>
            <input id="si-ekv-amt" class="si-inp" type="number" value="${escapeHtml(step.amount ?? 1)}" ${canEdit ? "" : "disabled"} />
          </div>
        `
            : ""
        }
      `;
    } else if (t === "service_dispatch") {
      const sub = step.substrate || "database";
      const rawAct = (step.action || "query").replace(`${sub}.`, "");
      const subNames = Array.from(new Set([sub, ...Object.keys(SUBSTRATE_ACTIONS)])).filter(Boolean).sort();
      const knownActions = SUBSTRATE_ACTIONS[sub] || [];
      const allActions = Array.from(new Set([rawAct, ...knownActions].filter(Boolean)));
      const actionSchema = SUBSTRATE_ACTION_SCHEMAS[sub]?.[rawAct] || null;
      const actionArgs = Array.isArray(actionSchema?.arguments) ? actionSchema.arguments : [];
      const actionDoc = String(actionSchema?.description || actionSchema?.doc || "").split("\n")[0].trim();
      const isSql =
        sub === "database" && (rawAct === "query" || rawAct === "execute");
      const sqlParams = Array.isArray(step.params?.params)
        ? step.params.params
        : [];

      const isSubInvalid = !stepValidation.valid && (stepValidation.reason === "action_not_found" || stepValidation.reason === "workflow_not_found");
      typeSpecificHtml = `
        <div class="si-grid2">
          <div>
            <label class="si-lbl">Target Substrate</label>
            <select id="si-sub" class="si-inp" style="${isSubInvalid ? "border-color:var(--status-danger)!important;" : ""}" ${canEdit ? "" : "disabled"}>
              ${subNames
                .map(
                  s =>
                    `<option value="${escapeHtml(s)}" ${sub === s ? "selected" : ""}>${escapeHtml(s)}</option>`
                )
                .join("")}
            </select>
          </div>
          <div>
            <label class="si-lbl">Action Method</label>
            <select id="si-act" class="si-inp" style="${isSubInvalid ? "border-color:var(--status-danger)!important;" : ""}" ${canEdit ? "" : "disabled"}>
              ${allActions
                .map(
                  a =>
                    `<option value="${escapeHtml(a)}" ${rawAct === a ? "selected" : ""}>${escapeHtml(a)}</option>`
                )
                .join("")}
            </select>
          </div>
        </div>
        ${(actionArgs.length > 0 || actionDoc) ? `<div style="font-size:0.68rem;color:var(--muted);font-family:monospace;margin-top:2px;"><code>${escapeHtml(rawAct)}(${escapeHtml(actionArgs.join(", "))})</code>${actionDoc ? ` — ${escapeHtml(actionDoc)}` : ""}</div>` : ""}
        ${isSubInvalid ? `<div style="color:var(--status-danger);font-size:0.69rem;font-weight:600;margin-top:3px;">⚠️ ${escapeHtml(stepValidation.message)}</div>` : ""}
        ${
          isSql
            ? `
          <div>
            <label class="si-lbl">SQL Query ($1, $2 positional parameters)</label>
            <textarea id="si-sql-query" class="si-inp si-var-able" rows="5" style="background:var(--bg-code);color:var(--status-success);" ${canEdit ? "" : "disabled"}>${escapeHtml(step.params?.query || "")}</textarea>
              <div style="margin-top:5px;"><button type="button" id="si-db-schema-toggle" class="pnl-btn" style="font-size:0.68rem;color:var(--status-info);border-color:var(--status-info-border);">🗄️ Browse DB Tables & Columns ▾</button><div id="si-db-schema-box" style="display:none;margin-top:6px;padding:8px;background:var(--bg-panel);border:1px solid var(--border);border-radius:6px;max-height:320px;overflow-y:auto;font-size:0.7rem;"></div></div>
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <label class="si-lbl" style="margin:0;">SQL Positional Parameters (${sqlParams.length})</label>
              ${canEdit ? `<button type="button" id="si-sql-add-param" class="pnl-btn">+ Add $ Param</button>` : ""}
            </div>
            ${sqlParams
              .map(
                (p, idx) => `
              <div style="display:flex;align-items:center;gap:4px;">
                <span style="font-family:monospace;font-size:0.72rem;color:var(--accent-text);width:24px;">$${idx + 1}</span>
                <div style="flex:1;position:relative;">
                  <input type="text" class="si-inp si-sql-param si-var-able" data-pidx="${idx}" value="${escapeHtml(p)}" ${canEdit ? "" : "disabled"} />
                </div>
                ${canEdit ? `<button type="button" class="pnl-btn si-sql-del-param" data-pidx="${idx}" style="color:var(--status-danger);">×</button>` : ""}
              </div>
            `
              )
              .join("")}
          </div>
        `
            : `
          ${renderGatewayWorkerPickerHtml(step.params?.tag_or_id || "", step.params || {}, canEdit, bus)}
          ${sub === "inference" && rawAct === "generate" ? `
            <div style="margin-bottom:6px;">
              <label class="si-lbl">Workpool / Cognitive Profile (params.model_profile)</label>
              <select id="si-inf-model-profile" class="si-inp" style="font-family:inherit;" ${canEdit ? "" : "disabled"}>
                ${buildInferenceTargetOptionsHtml(
                  inspectorWorkpools.length ? inspectorWorkpools : (bus.getState("studioWorkpools", []) || []),
                  inspectorProfiles.length ? inspectorProfiles : (bus.getState("studioCognitiveProfiles", []) || []),
                  step.params?.model_profile ?? "",
                  { emptyLabel: "-- Keep JSON / Dynamic Template --" }
                )}
              </select>
            </div>
          ` : ""}
          <div>
            <label class="si-lbl">Dispatch Parameters (JSON)</label>
            <textarea id="si-json-params" class="si-inp si-var-able" rows="6" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(step.params || {}, null, 2))}</textarea>
          </div>
        `
        }
      `;
    } else if (t === "workflow_call") {
      const resolvedTarget = resolveWorkflowCallTarget(step).target;

      const scopedCatalog = catalog.filter(w => {
        if (showAllCallTargets) return true;
        if (isForeignPersonalWorkflow(w, client?.principalId)) return false;
        if (w.class_path === resolvedTarget || w.workflow_id === resolvedTarget) return true;
        const wTags = Array.isArray(w.tags) ? w.tags.map(tg => String(tg).toLowerCase()) : [];
        if (wTags.includes("component") || wTags.includes("command")) return true;
        if (/^identity\.user\.[^.]+\./.test(String(w.class_path || "")) || isPersonalWorkflow(w) || Boolean(w.is_template)) return true;
        return false;
      });
      const byDomain = new Map();
      for (const w of scopedCatalog) {
        const dom = w.domain || String(w.class_path || "").split(".")[0] || "other";
        if (!byDomain.has(dom)) byDomain.set(dom, []);
        byDomain.get(dom).push(w);
      }
      const wfOpts = Array.from(byDomain.entries())
        .sort((a, b) => a[0].localeCompare(b[0]))
        .map(([dom, items]) => {
          const inner = items
            .sort((a, b) => String(a.class_path).localeCompare(String(b.class_path)))
            .map(
              w =>
                `<option value="${escapeHtml(w.class_path)}" ${resolvedTarget === w.class_path ? "selected" : ""}>${escapeHtml(w.name || w.class_path)} (${escapeHtml(w.class_path)})</option>`
            )
            .join("");
          return `<optgroup label="Domain: ${escapeHtml(dom)}">${inner}</optgroup>`;
        })
        .join("");
      const targetWfObj = catalog.find(
        w =>
          w.class_path === resolvedTarget || w.workflow_id === resolvedTarget
      );
      const callInputs = resolveWorkflowCallInputs(step).obj;
      const gatewayPickerHtml = renderGatewayWorkerPickerHtml(resolvedTarget, callInputs, canEdit, bus);
      const schemaUnwrapped = unwrapSchemaProperties(targetWfObj && targetWfObj.input_schema);
      const schemaObj = schemaUnwrapped.properties;
      const paramKeys = Array.from(
        new Set([...Object.keys(schemaObj), ...Object.keys(callInputs)])
      ).filter(k => !["tag_or_id", "class_path"].includes(k));

      const guidedFieldsHtml = paramKeys
        .map(k => {
          const defVal =
            typeof schemaObj[k] === "object" && schemaObj[k] !== null
              ? schemaObj[k].default ?? ""
              : "";
          const val = callInputs[k] ?? defVal;
          const typeHint = schemaObj[k]
            ? typeof schemaObj[k] === "object"
              ? schemaObj[k].type || "string"
              : schemaObj[k]
            : "value";
          return `
          <div>
            <label class="si-lbl">${escapeHtml(k)} <small style="color:var(--muted);font-weight:400;">(${escapeHtml(String(typeHint))})</small></label>
            <input type="text" class="si-inp si-wf-guided-inp si-var-able" data-pkey="${escapeHtml(k)}" value="${escapeHtml(typeof val === "object" ? JSON.stringify(val) : String(val))}" ${canEdit ? "" : "disabled"} />
          </div>
        `;
        })
        .join("");

      const isWfInvalid = !stepValidation.valid && stepValidation.reason === "workflow_not_found";
      typeSpecificHtml = `
        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:2px;gap:6px;">
            <label class="si-lbl" style="margin:0;">Target Utility / Subflow</label>
            <div style="display:flex;align-items:center;gap:6px;">
              <label style="display:inline-flex;align-items:center;gap:4px;font-size:0.66rem;color:var(--muted);cursor:pointer;" title="Include system workflows">
                <input type="checkbox" id="si-wf-call-show-all" ${showAllCallTargets ? "checked" : ""} />
                <span>Show System Workflows</span>
              </label>
              ${resolvedTarget ? `<button type="button" id="si-drill-subflow" class="pnl-btn" style="color:var(--status-info);">↗ Open Subflow</button>` : ""}
            </div>
          </div>
          <select id="si-wf-target" class="si-inp" style="${isWfInvalid ? "border-color:var(--status-danger)!important;" : ""}" ${canEdit ? "" : "disabled"}>
            ${!resolvedTarget ? `<option value="">-- Select Target Workflow --</option>` : (!scopedCatalog.some(w => w.class_path === resolvedTarget) ? `<option value="${escapeHtml(resolvedTarget)}" selected>${escapeHtml(resolvedTarget)}</option>` : "")}
            ${wfOpts}
          </select>
          ${isWfInvalid ? `<div style="color:var(--status-danger);font-size:0.69rem;font-weight:600;margin-top:3px;">⚠️ ${escapeHtml(stepValidation.message)}</div>` : ""}
          ${targetWfObj?.description ? `<div style="font-size:0.69rem;color:var(--muted);margin-top:3px;">${escapeHtml(targetWfObj.description)}</div>` : ""}
        </div>
        ${gatewayPickerHtml}
        <label style="display:inline-flex;align-items:center;gap:6px;font-size:0.74rem;cursor:pointer;">
          <input id="si-wf-detached" type="checkbox" ${step.detached ? "checked" : ""} ${canEdit ? "" : "disabled"} />
          <span>Run Detached (Background execution)</span>
        </label>
        <div class="si-box">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <label class="si-lbl" style="margin:0;color:var(--status-info);">✨ Subflow Inputs (${paramKeys.length})</label>
            ${canEdit ? `<button type="button" id="si-wf-add-inp" class="pnl-btn">+ Add Input</button>` : ""}
          </div>
          ${guidedFieldsHtml || `<div style="font-size:0.71rem;color:var(--muted);">No inputs required, or click "+ Add Input" to pass context variables.</div>`}
        </div>
        <details>
          <summary style="cursor:pointer;font-size:0.69rem;color:var(--muted);">{} Raw JSON Inputs</summary>
          <textarea id="si-json-params" class="si-inp si-var-able" rows="5" style="margin-top:4px;" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(callInputs, null, 2))}</textarea>
        </details>
      `;
    } else if (t === "bus_publish") {
      typeSpecificHtml = `
        <div>
          <label class="si-lbl">Target Event Bus Channel</label>
          <input id="si-bus-chan" class="si-inp si-var-able" type="text" value="${escapeHtml(step.channel || "")}" ${canEdit ? "" : "disabled"} />
        </div>
        <div>
          <label class="si-lbl">Event Payload (JSON)</label>
          <textarea id="si-bus-payload" class="si-inp si-var-able" rows="6" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(step.payload || step.message || {}, null, 2))}</textarea>
        </div>
      `;
    } else if (t === "fail") {
      typeSpecificHtml = `
        <div style="display:grid;grid-template-columns:95px 1fr;gap:6px;">
          <div>
            <label class="si-lbl">Error Code</label>
            <input id="si-errcode" class="si-inp" type="number" value="${escapeHtml(step.error_code || 1003)}" ${canEdit ? "" : "disabled"} />
          </div>
          <div>
            <label class="si-lbl">Error Message</label>
            <input id="si-errmsg" class="si-inp si-var-able" type="text" value="${escapeHtml(step.error_message || step.message || "")}" ${canEdit ? "" : "disabled"} />
          </div>
        </div>
      `;
    } else if (t === "cognitive_turn") {
      const execMode =
        step.execution_mode ||
        step.params?.execution_mode ||
        (step.persona_id ? "persona" : "profile");
      const curProf =
        step.model_profile ||
        step.profile_id ||
        step.params?.model_profile ||
        "default";
      const curPersona =
        step.persona_id || step.params?.persona_id || "ident_robin";
      const usrPrompt =
        step.prompt_template ??
        step.prompt ??
        step.params?.prompt_template ??
        "";

      const dbWorkpools = inspectorWorkpools.length
        ? inspectorWorkpools
        : (bus.getState("studioWorkpools", []) || []);
      const dbProfiles = inspectorProfiles.length
        ? inspectorProfiles
        : (bus.getState("studioCognitiveProfiles", []) || []);

      const dbPersonas = bus.getState("studioPersonas", []) || [
        { principal_id: "ident_robin", display_name: "Robin" },
        { principal_id: "ident_archimedes", display_name: "Archimedes" },
        { principal_id: "ident_goose", display_name: "Goosington" }
      ];

      typeSpecificHtml = `
        <div>
          <label class="si-lbl">EXECUTION MODE</label>
          <select id="si-cog-mode" class="si-inp" style="font-family:inherit;" ${canEdit ? "" : "disabled"}>
            <option value="persona" ${execMode === "persona" ? "selected" : ""}>Persona (Identity)</option>
            <option value="profile" ${execMode !== "persona" ? "selected" : ""}>Workpool / Cognitive Profile (System Agent)</option>
          </select>
        </div>
        ${
          execMode === "persona"
            ? `
          <div>
            <label class="si-lbl">TARGET PERSONA (IDENTITY)</label>
            <select id="si-cog-persona" class="si-inp" style="font-family:inherit;" ${canEdit ? "" : "disabled"}>
              ${dbPersonas
                .map(
                  p =>
                    `<option value="${escapeHtml(p.principal_id)}" ${curPersona === p.principal_id ? "selected" : ""}>${escapeHtml(p.display_name)} (${escapeHtml(p.principal_id)})</option>`
                )
                .join("")}
              <option value="{{ run.context.persona_id }}" ${curPersona.includes("{{") ? "selected" : ""}>Dynamic: {{ run.context.persona_id }}</option>
            </select>
          </div>
        `
            : `
          <div>
            <label class="si-lbl">WORKPOOL / COGNITIVE PROFILE</label>
            <select id="si-cog-prof" class="si-inp" style="font-family:inherit;" ${canEdit ? "" : "disabled"}>
              ${buildInferenceTargetOptionsHtml(dbWorkpools, dbProfiles, curProf)}
            </select>
          </div>
        `
        }
        <div>
          <label class="si-lbl">PROMPT TEMPLATE</label>
          <textarea id="si-cog-prompt" class="si-inp si-var-able" rows="8" ${canEdit ? "" : "disabled"}>${escapeHtml(usrPrompt)}</textarea>
        </div>
      `;
    } else if (t === "loop") {
      typeSpecificHtml = `
        <div>
          <label class="si-lbl">Collection / Items Expression (for_each)</label>
          <input id="si-loop-items" class="si-inp si-var-able" type="text" value="${escapeHtml(step.items || step.over || step.collection || "")}" placeholder="e.g. {{ steps.fetch_rows.output }}" ${canEdit ? "" : "disabled"} />
        </div>
        <div class="si-grid2">
          <div>
            <label class="si-lbl">Loop Item Variable Name</label>
            <input id="si-loop-var" class="si-inp" type="text" value="${escapeHtml(step.item_var || step.as || "item")}" ${canEdit ? "" : "disabled"} />
          </div>
          <div>
            <label class="si-lbl">Max Iterations</label>
            <input id="si-loop-max" class="si-inp" type="number" value="${escapeHtml(step.max_iterations || 25)}" ${canEdit ? "" : "disabled"} />
          </div>
        </div>
      `;
    } else if (t === "approval_gate") {
      typeSpecificHtml = `
        <div>
          <label class="si-lbl">Approval Action / Prompt Description</label>
          <input id="si-hitl-desc" class="si-inp si-var-able" type="text" value="${escapeHtml(step.description || step.action || step.prompt || "")}" placeholder="Describe the action requiring human approval" ${canEdit ? "" : "disabled"} />
        </div>
        <div>
          <label class="si-lbl">Required Approver Role</label>
          <input id="si-hitl-role" class="si-inp" type="text" value="${escapeHtml(step.required_role || "admin")}" ${canEdit ? "" : "disabled"} />
        </div>
      `;
    } else if (t === "file_op" || t === "fs") {
      const op = step.op || "read";
      typeSpecificHtml = `
        <div class="si-grid2">
          <div>
            <label class="si-lbl">File Operation (op)</label>
            <select id="si-file-op" class="si-inp" ${canEdit ? "" : "disabled"}>
              ${["read", "write", "list", "exists", "mkdir", "delete"]
                .map(
                  o =>
                    `<option value="${o}" ${op === o ? "selected" : ""}>${o}</option>`
                )
                .join("")}
            </select>
          </div>
          <div>
            <label class="si-lbl">Path</label>
            <input id="si-file-path" class="si-inp si-var-able" type="text" value="${escapeHtml(step.path || "")}" placeholder="/data/..." ${canEdit ? "" : "disabled"} />
          </div>
        </div>
        ${
          op === "write"
            ? `
          <div>
            <label class="si-lbl">File Content (to write)</label>
            <textarea id="si-file-content" class="si-inp si-var-able" rows="6" ${canEdit ? "" : "disabled"}>${escapeHtml(typeof step.content === "object" ? JSON.stringify(step.content, null, 2) : step.content ?? "")}</textarea>
          </div>
        `
            : ""
        }
      `;
    } else {
      const tmplVal =
        step.template ??
        step.string_template ??
        step.value ??
        step.expression ??
        (step.params?.template || step.params?.string_template || null);
      const opsArr =
        step.operations ??
        step.ops ??
        step.pipeline ??
        step.params?.operations ??
        null;
      const mapObj =
        step.mapping ?? (tmplVal === null && !opsArr && step.params ? step.params : null);
      const tMode =
        step._transformMode ||
        (tmplVal !== null ? "template" : opsArr ? "operations" : "mapping");

      typeSpecificHtml = `
        <div>
          <label class="si-lbl">Transform Mode</label>
          <select id="si-tr-mode" class="si-inp" ${canEdit ? "" : "disabled"}>
            <option value="mapping" ${tMode === "mapping" ? "selected" : ""}>🗂️ Key-Value Output Mapping (mapping)</option>
            <option value="template" ${tMode === "template" ? "selected" : ""}>📝 String / Prompt Template (template)</option>
            <option value="operations" ${tMode === "operations" ? "selected" : ""}>⚙️ Pipeline Operations Array (operations)</option>
          </select>
        </div>
        ${
          tMode === "template"
            ? `
          <div>
            <label class="si-lbl">Template / Expression String (Writes to <code>${escapeHtml(step.output_key || "output")}</code>)</label>
            <textarea id="si-tr-template" class="si-inp si-var-able" rows="7" ${canEdit ? "" : "disabled"}>${escapeHtml(typeof tmplVal === "string" ? tmplVal : tmplVal !== null ? JSON.stringify(tmplVal, null, 2) : "")}</textarea>
          </div>
        `
            : tMode === "operations"
            ? `
          <div>
            <label class="si-lbl">Transform Operations Pipeline (JSON Array)</label>
            <textarea id="si-tr-ops" class="si-inp si-var-able" rows="7" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(opsArr || [], null, 2))}</textarea>
          </div>
        `
            : `
          <div>
            <label class="si-lbl">Output Mapping (JSON Key-Value)</label>
            <textarea id="si-json-mapping" class="si-inp si-var-able" rows="7" ${canEdit ? "" : "disabled"}>${escapeHtml(JSON.stringify(mapObj || {}, null, 2))}</textarea>
          </div>
        `
        }
      `;
    }

    container.innerHTML = `
      <div class="si-wrap">
        <div class="si-hdr">
          <span>🔧 STEP INSPECTOR: <code>${escapeHtml(step.id)}</code></span>
          ${canEdit ? `<button id="si-del-step-btn" class="pnl-btn" type="button" style="color:var(--status-danger);border-color:var(--status-danger);">🗑️ Delete</button>` : ""}
        </div>
        <div class="si-grid2">
          <div>
            <label class="si-lbl">Step ID</label>
            <input id="si-step-id" class="si-inp" type="text" value="${escapeHtml(step.id)}" ${canEdit ? "" : "disabled"} />
          </div>
          <div>
            <label class="si-lbl">Output Key</label>
            <input id="si-out-key" class="si-inp" type="text" value="${escapeHtml(step.output_key || "")}" ${canEdit ? "" : "disabled"} />
          </div>
        </div>
        <div>
          <label class="si-lbl">Step Type</label>
          <select id="si-step-type" class="si-inp" style="font-family:inherit;${isStepForbiddenT1 ? "border-color:var(--status-danger)!important;" : ""}" ${canEdit ? "" : "disabled"}>
            ${isStepForbiddenT1 ? `<option value="${escapeHtml(t)}" selected>⛔ ${escapeHtml(t)} (Forbidden T1 in identity.user.*)</option>` : ""}
            ${availableTypes
              .map(
                opt =>
                  `<option value="${escapeHtml(opt.value)}" ${(opt.value === t || (opt.value === "file_op" && (t === "file_op" || t === "fs"))) ? "selected" : ""}>${escapeHtml(opt.label)}</option>`
              )
              .join("")}
          </select>
          ${isStepForbiddenT1 ? `<div style="color:var(--status-danger);font-size:0.69rem;font-weight:600;margin-top:3px;">⚠️ Tier 1 steps are forbidden inside identity.user.* workflows (even for admins). Switch to a T2 step type.</div>` : ""}
        </div>
        <div>
          <label class="si-lbl">Dependencies (depends_on)</label>
          <input id="si-depends" class="si-inp" type="text" value="${escapeHtml((step.depends_on || []).join(", "))}" placeholder="Comma-separated step IDs" ${canEdit ? "" : "disabled"} />
        </div>
        ${typeSpecificHtml}
        <details ${step.condition ? "open" : ""} style="border-top:1px solid var(--border);padding-top:6px;">
          <summary style="cursor:pointer;font-size:0.7rem;color:var(--muted);">⚡ Optional Step Guard Condition ${step.condition ? "(Active)" : ""}</summary>
          <div style="margin-top:5px;">
            <input id="si-step-cond" class="si-inp si-var-able" type="text" value="${escapeHtml(step.condition || "")}" placeholder="Guard expression before step runs" ${canEdit ? "" : "disabled"} />
          </div>
        </details>
        ${!canEdit ? `<div style="font-size:0.72rem;color:var(--status-warn);">🔒 Unlock workflow in the top bar to modify step settings.</div>` : ""}
      </div>
    `;

    container.querySelector("#si-drill-subflow")?.addEventListener("click", () => {
      const target = resolveWorkflowCallTarget(step).target;
      if (target) {
        bus.emit("workflow:select_by_id", {
          workflowIdOrPath: target,
          preserveTrace: false
        });
      }
    });

    if (!canEdit) return;

    container.querySelectorAll(".si-var-able").forEach(inp => {
      inp.addEventListener("focus", () =>
        attachScopedVariablePicker(inp, wf, step.id)
      );
      inp.addEventListener("blur", () => {
        setTimeout(() => {
          const activeEl = document.activeElement;
          if (
            !activeEl ||
            (activeEl !== inp &&
              !activeEl.classList?.contains("si-var-able") &&
              (!activeVarPopover || !activeVarPopover.contains(activeEl)))
          ) {
            closeVarPopover();
          }
        }, 120);
      });
    });

    const commitDraft = (reRenderInspector = false) => {
      markWorkflowDirty(wf, bus);
      if (reRenderInspector) render();
    };

    container.querySelector("#si-step-id")?.addEventListener("change", (e) => {
      const newId = e.target.value.trim();
      if (!newId || newId === step.id) return;
      const oldId = step.id;
      step.id = newId;
      for (const s of wf.steps_json) {
        if (Array.isArray(s.depends_on)) {
          s.depends_on = s.depends_on.map(d => (d === oldId ? newId : d));
        }
        if (s.on_true === oldId) s.on_true = newId;
        if (s.on_false === oldId) s.on_false = newId;
        if (s.default === oldId) s.default = newId;
        if (Array.isArray(s.cases)) {
          s.cases.forEach(c => {
            if (c.target === oldId) c.target = newId;
          });
        }
      }
      bus.setState("activeStepId", newId);
      commitDraft(true);
    });

    container.querySelector("#si-out-key")?.addEventListener("change", (e) => {
      step.output_key = e.target.value.trim();
      commitDraft(false);
    });

    container.querySelector("#si-depends")?.addEventListener("change", (e) => {
      step.depends_on = e.target.value
        .split(",")
        .map(s => s.trim())
        .filter(Boolean);
      commitDraft(false);
    });

    container
      .querySelector("#si-step-cond")
      ?.addEventListener("change", (e) => {
        const val = e.target.value.trim();
        if (val) step.condition = val;
        else delete step.condition;
        commitDraft(false);
      });

    container
      .querySelector("#si-step-type")
      ?.addEventListener("change", (e) => {
        step.type = e.target.value;
        if (step.type === "switch" && !Array.isArray(step.cases)) {
          step.cases = [];
        }
        if (step.type === "service_dispatch") {
          step.substrate = step.substrate || "database";
          step.action = step.action || "query";
          step.params = step.params || { query: "", params: [] };
        }
        if (step.type === "file_op" || step.type === "fs") {
          step.op = step.op || "read";
          step.path = step.path || "";
        }
        commitDraft(true);
      });

    // Switch bindings
    container.querySelector("#si-sw-mode")?.addEventListener("change", (e) => {
      step.mode = e.target.value;
      commitDraft(false);
    });
    container
      .querySelector("#si-sw-default")
      ?.addEventListener("change", (e) => {
        step.default = e.target.value;
        commitDraft(false);
      });
    container
      .querySelector("#si-sw-add-case")
      ?.addEventListener("click", () => {
        if (!Array.isArray(step.cases)) step.cases = [];
        step.cases.push({
          id: `case_${step.cases.length + 1}`,
          expression: "",
          target: ""
        });
        commitDraft(true);
      });
    container.querySelectorAll(".sw-del-case").forEach(btn => {
      btn.addEventListener("click", () => {
        step.cases.splice(Number(btn.dataset.cidx), 1);
        commitDraft(true);
      });
    });
    container.querySelectorAll(".sw-case-id").forEach(inp => {
      inp.addEventListener("change", () => {
        step.cases[Number(inp.dataset.cidx)].id = inp.value.trim();
        commitDraft(false);
      });
    });
    container.querySelectorAll(".sw-case-target").forEach(sel => {
      sel.addEventListener("change", () => {
        step.cases[Number(sel.dataset.cidx)].target = sel.value;
        commitDraft(false);
      });
    });
    container.querySelectorAll(".sw-case-expr").forEach(inp => {
      inp.addEventListener("change", () => {
        const c = step.cases[Number(inp.dataset.cidx)];
        c.expression = inp.value;
        if (c.match !== undefined) c.match = inp.value;
        commitDraft(false);
      });
    });
    container.querySelectorAll(".sw-qb-apply").forEach(btn => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.cidx);
        const left = container.querySelector(
          `.sw-qb-left[data-cidx="${idx}"]`
        )?.value;
        const op = container.querySelector(
          `.sw-qb-op[data-cidx="${idx}"]`
        )?.value;
        const right = container
          .querySelector(`.sw-qb-right[data-cidx="${idx}"]`)
          ?.value.trim();
        if (!left) return;
        step.cases[idx].expression =
          op === "truthy"
            ? `bool(${left})`
            : `${left} ${op} ${right || "None"}`;
        commitDraft(true);
      });
    });

    // Condition bindings
    container.querySelector("#si-cond-qb-set")?.addEventListener("click", () => {
      const left = container.querySelector("#si-cond-qb-left")?.value;
      const op = container.querySelector("#si-cond-qb-op")?.value;
      const right = container.querySelector("#si-cond-qb-right")?.value.trim();
      if (!left) return;
      step.expression =
        op === "truthy"
          ? `{{ bool(${left}) }}`
          : `{{ ${left} ${op} ${right || "None"} }}`;
      commitDraft(true);
    });
    container.querySelector("#si-expr")?.addEventListener("change", (e) => {
      step.expression = e.target.value;
      commitDraft(false);
    });
    container.querySelector("#si-ontrue")?.addEventListener("change", (e) => {
      step.on_true = e.target.value;
      commitDraft(false);
    });
    container.querySelector("#si-onfalse")?.addEventListener("change", (e) => {
      step.on_false = e.target.value;
      commitDraft(false);
    });

    // EKV bindings
    container.querySelector("#si-ekv-op")?.addEventListener("change", (e) => {
      step.op = e.target.value;
      commitDraft(true);
    });
    container.querySelector("#si-ekv-key")?.addEventListener("change", (e) => {
      step.key = e.target.value.trim();
      commitDraft(false);
    });
    container.querySelector("#si-ekv-ttl")?.addEventListener("change", (e) => {
      const v = Number(e.target.value);
      if (v > 0) step.ttl = v;
      else delete step.ttl;
      commitDraft(false);
    });
    container
      .querySelector("#si-ekv-field")
      ?.addEventListener("change", (e) => {
        step.field = e.target.value.trim();
        commitDraft(false);
      });
    container.querySelector("#si-ekv-val")?.addEventListener("change", (e) => {
      step.value = e.target.value;
      commitDraft(false);
    });
    container.querySelector("#si-ekv-amt")?.addEventListener("change", (e) => {
      step.amount = Number(e.target.value || 1);
      commitDraft(false);
    });

    // File Op bindings
    container.querySelector("#si-file-op")?.addEventListener("change", (e) => {
      step.op = e.target.value;
      commitDraft(true);
    });
    container.querySelector("#si-file-path")?.addEventListener("change", (e) => {
      step.path = e.target.value.trim();
      commitDraft(false);
    });
    container.querySelector("#si-file-content")?.addEventListener("change", (e) => {
      step.content = e.target.value;
      commitDraft(false);
    });

    // Service Dispatch bindings
    container.querySelector("#si-sub")?.addEventListener("change", (e) => {
      step.substrate = e.target.value;
      step.action = (SUBSTRATE_ACTIONS[step.substrate] || ["introspect"])[0];
      commitDraft(true);
    });
    container.querySelector("#si-act")?.addEventListener("change", (e) => {
      step.action = e.target.value;
      commitDraft(true);
    });
    container
      .querySelector("#si-sql-query")
      ?.addEventListener("change", (e) => {
        if (!step.params) step.params = {};
        step.params.query = e.target.value;
        commitDraft(false);
      });
    container
      .querySelector("#si-sql-add-param")
      ?.addEventListener("click", () => {
        if (!step.params) step.params = { query: "", params: [] };
        if (!Array.isArray(step.params.params)) step.params.params = [];
        step.params.params.push("");
        commitDraft(true);
      });
    container.querySelectorAll(".si-sql-param").forEach(inp => {
      inp.addEventListener("change", () => {
        step.params.params[Number(inp.dataset.pidx)] = inp.value;
        commitDraft(false);
      });
    });
    container.querySelectorAll(".si-sql-del-param").forEach(btn => {
      btn.addEventListener("click", () => {
        step.params.params.splice(Number(btn.dataset.pidx), 1);
        commitDraft(true);
      });
    });

    const dbSchemaToggle = container.querySelector("#si-db-schema-toggle");
    const dbSchemaBox = container.querySelector("#si-db-schema-box");
    if (dbSchemaToggle && dbSchemaBox) {
      const sqlInput = () => container.querySelector("#si-sql-query");
      const insertAtCursor = (text) => {
        const sqlInp = sqlInput();
        if (!sqlInp || sqlInp.disabled) return;
        const start = sqlInp.selectionStart ?? sqlInp.value.length;
        const end = sqlInp.selectionEnd ?? sqlInp.value.length;
        sqlInp.value = sqlInp.value.slice(0, start) + text + sqlInp.value.slice(end);
        sqlInp.selectionStart = sqlInp.selectionEnd = start + text.length;
        sqlInp.dispatchEvent(new Event("change", { bubbles: true }));
        sqlInp.focus();
      };
      const replaceQuery = async (text) => {
        const sqlInp = sqlInput();
        if (!sqlInp || sqlInp.disabled) return;
        if (sqlInp.value.trim() && !(await uiConfirm({
          title: "Replace SQL Query",
          message: "Replace the current SQL query with the generated statement?",
          confirmLabel: "Replace Query"
        }))) return;
        sqlInp.value = text;
        sqlInp.dispatchEvent(new Event("change", { bubbles: true }));
        sqlInp.focus();
      };

      dbSchemaToggle.addEventListener("click", async () => {
        const isHidden = dbSchemaBox.style.display === "none" || !dbSchemaBox.style.display;
        if (!isHidden) {
          dbSchemaBox.style.display = "none";
          dbSchemaToggle.textContent = "🗄️ Browse DB Tables & Columns ▾";
          return;
        }
        dbSchemaBox.style.display = "block";
        dbSchemaToggle.textContent = "🗄️ Hide DB Tables & Columns ▴";

        let schema = bus.getState("graphSchema");
        if (!schema || !Array.isArray(schema.virtual_schemas)) {
          dbSchemaBox.innerHTML = `<div style="color:var(--muted);font-style:italic;">Loading graph & database schema...</div>`;
          const resp = await client.call("system/database/schema", {});
          schema = client.unwrapResult(resp);
          if (!schema || !Array.isArray(schema.virtual_schemas) || !Array.isArray(schema.columns)) {
            dbSchemaBox.innerHTML = `<div style="color:var(--status-danger);">Failed loading schema: ${escapeHtml((resp && resp.error) || "system.database.schema returned no virtual_schemas/columns")}</div>`;
            return;
          }
          bus.setState("graphSchema", schema);
          bus.setState("dbSchemaColumns", schema.columns);
        }

        const chipStyle = "background:var(--bg-subtle);border:1px solid var(--border);border-radius:3px;padding:1px 5px;font-family:monospace;font-size:0.65rem;color:var(--text);cursor:pointer;display:inline-flex;align-items:center;gap:3px;";
        const detailsStyle = "margin-bottom:5px;background:var(--bg-code);border:1px solid var(--border);border-radius:4px;padding:3px 6px;";
        const summaryStyle = "cursor:pointer;font-weight:700;font-family:monospace;font-size:0.72rem;display:flex;align-items:center;justify-content:space-between;gap:6px;";
        const btnStyle = "font-size:0.62rem;padding:0 6px;color:var(--status-success);border-color:var(--status-success-border);";

        const kinds = schema.virtual_schemas.filter(v => v.kind !== "instance");
        const graphHtml = kinds.map(v => `
          <details style="${detailsStyle}">
            <summary style="${summaryStyle}color:var(--status-purple);">
              <span>🕸️ kind: ${escapeHtml(schemaLabel(v))}</span>
              <span style="display:flex;align-items:center;gap:5px;">
                <span style="font-weight:400;color:var(--muted);font-size:0.65rem;">${v.node_count} nodes</span>
                <button type="button" class="pnl-btn si-kind-select" data-skey="${escapeHtml(schemaKey(v))}" style="${btnStyle}" title="Insert a complete SELECT ... FROM catalog_nodes WHERE kind = '${escapeHtml(v.kind)}'">⚡ Insert SELECT</button>
              </span>
            </summary>
            <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;padding-top:4px;border-top:1px solid var(--bg-subtle);">
              ${(v.fields || []).map(f => `
                <button type="button" class="si-field-chip" data-skey="${escapeHtml(schemaKey(v))}" data-key="${escapeHtml(f.key)}" title="Insert projection for data->'${escapeHtml(f.key)}' (${escapeHtml((f.types || []).join("|"))}, present in ${f.present_in}/${v.node_count})" style="${chipStyle}">
                  <span>${escapeHtml(f.key)}</span><small style="color:var(--muted);">${escapeHtml((f.types || []).join("|"))}</small>
                </button>`).join("") || `<span style="color:var(--muted);">no data keys</span>`}
            </div>
          </details>`).join("");

        const edgeTypes = Array.isArray(schema.edge_types) ? schema.edge_types : [];
        const edgesHtml = `
          <details style="${detailsStyle}">
            <summary style="${summaryStyle}color:var(--status-warn);"><span>🔗 catalog_edges (rel_type)</span><span style="font-weight:400;color:var(--muted);font-size:0.65rem;">${edgeTypes.length} types</span></summary>
            <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;">
              ${edgeTypes.map(e => `<button type="button" class="si-edge-chip" data-rel="${escapeHtml(e.rel_type)}" title="Insert SELECT ... FROM catalog_edges WHERE rel_type = '${escapeHtml(e.rel_type)}'" style="${chipStyle}"><span>${escapeHtml(e.rel_type)}</span><small style="color:var(--muted);">${e.edge_count}</small></button>`).join("")}
            </div>
          </details>`;

        const runtime = {};
        for (const c of schema.columns) {
          if (c.table_role !== "runtime") continue;
          (runtime[c.table_name] = runtime[c.table_name] || []).push(c);
        }
        const runtimeHtml = Object.keys(runtime).sort().map(tname => `
          <details style="${detailsStyle}">
            <summary style="${summaryStyle}color:var(--status-info);">
              <span>🗃️ ${escapeHtml(tname)}</span>
              <span style="display:flex;align-items:center;gap:5px;">
                <span style="font-weight:400;color:var(--muted);font-size:0.65rem;">${runtime[tname].length} cols</span>
                <button type="button" class="pnl-btn si-table-select" data-table="${escapeHtml(tname)}" style="${btnStyle}">⚡ Insert SELECT</button>
              </span>
            </summary>
            <div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:5px;padding-top:4px;border-top:1px solid var(--bg-subtle);">
              ${runtime[tname].map(col => `
                <button type="button" class="si-col-chip" data-col="${escapeHtml(col.column_name)}" title="Insert column '${escapeHtml(col.column_name)}' (${escapeHtml(col.udt_name || col.data_type || "")})" style="${chipStyle}">
                  <span>${escapeHtml(col.column_name)}</span><small style="color:var(--muted);">${escapeHtml(col.udt_name || col.data_type || "")}</small>
                </button>`).join("")}
            </div>
          </details>`).join("");

        dbSchemaBox.innerHTML = `
          <div style="font-size:0.67rem;color:var(--muted);margin-bottom:6px;">⚡ Insert SELECT fills the SQL Query (asks before replacing); chips insert a typed projection at the cursor. All params are explicitly cast.</div>
          <div style="font-size:0.66rem;font-weight:800;color:var(--status-purple);margin:4px 0;">🕸️ DECLARATIVE GRAPH — catalog_nodes virtual schemas by kind</div>
          ${graphHtml}
          ${edgesHtml}
          <div style="font-size:0.66rem;font-weight:800;color:var(--status-info);margin:8px 0 4px;">⚡ RUNTIME SQL TABLES</div>
          ${runtimeHtml || `<div style="color:var(--muted);">No runtime tables found.</div>`}
        `;

        const findSchema = (key) => kinds.find(v => schemaKey(v) === key);
        dbSchemaBox.querySelectorAll(".si-kind-select").forEach(btn => {
          btn.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            const v = findSchema(btn.dataset.skey);
            if (v) replaceQuery(buildSelectSql(v, { byNode: false }));
          });
        });
        dbSchemaBox.querySelectorAll(".si-field-chip").forEach(chip => {
          chip.addEventListener("mousedown", (ev) => {
            ev.preventDefault();
            const v = findSchema(chip.dataset.skey);
            const f = v && (v.fields || []).find(x => x.key === chip.dataset.key);
            if (f) insertAtCursor(projectionFor(f.key, f.types));
          });
        });
        dbSchemaBox.querySelectorAll(".si-edge-chip").forEach(chip => {
          chip.addEventListener("mousedown", (ev) => {
            ev.preventDefault();
            replaceQuery(buildEdgeSelectSql(chip.dataset.rel));
          });
        });
        dbSchemaBox.querySelectorAll(".si-table-select").forEach(btn => {
          btn.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            replaceQuery(buildRuntimeTableSelectSql(btn.dataset.table, runtime[btn.dataset.table]));
          });
        });
        dbSchemaBox.querySelectorAll(".si-col-chip").forEach(chip => {
          chip.addEventListener("mousedown", (ev) => {
            ev.preventDefault();
            if (chip.dataset.col) insertAtCursor(chip.dataset.col);
          });
        });
      });
    }

    // Workflow Call & Guided Subflow Inputs
    container
      .querySelector("#si-gw-worker-select")
      ?.addEventListener("change", (e) => {
        const val = e.target.value;
        setWorkflowCallInput(step, "worker_class_path", val);
        commitDraft(true);
      });
    container
      .querySelector("#si-wf-call-show-all")
      ?.addEventListener("change", (e) => {
        showAllCallTargets = Boolean(e.target.checked);
        render();
      });
    container
      .querySelector("#si-wf-target")
      ?.addEventListener("change", (e) => {
        setWorkflowCallTarget(step, e.target.value);
        commitDraft(true);
      });
    container.querySelectorAll(".si-wf-guided-inp").forEach(inp => {
      inp.addEventListener("change", () => {
        setWorkflowCallInput(step, inp.dataset.pkey, inp.value === "" ? undefined : inp.value);
        commitDraft(false);
      });
    });
    container.querySelector("#si-wf-add-inp")?.addEventListener("click", async () => {
      const k = await uiPrompt({
        title: "Add Input Parameter",
        message: "Input parameter key name (e.g. room_id):",
        placeholder: "room_id",
        confirmLabel: "Add"
      });
      if (!k || !k.trim()) return;
      setWorkflowCallInput(step, k.trim(), "");
      commitDraft(true);
    });
    container
      .querySelector("#si-wf-detached")
      ?.addEventListener("change", (e) => {
        step.detached = e.target.checked;
        commitDraft(false);
      });
    container.querySelector("#si-inf-model-profile")?.addEventListener("change", (e) => {
      if (!isPlainObject(step.params)) step.params = {};
      const val = String(e.target.value || "").trim();
      if (val) step.params.model_profile = val;
      else delete step.params.model_profile;
      const jsonTa = container.querySelector("#si-json-params");
      if (jsonTa) jsonTa.value = JSON.stringify(step.params, null, 2);
      commitDraft(false);
    });
    container
      .querySelector("#si-json-params")
      ?.addEventListener("change", (e) => {
        try {
          const parsed = JSON.parse(e.target.value || "{}");
          if (step.type === "workflow_call") {
            const { key } = resolveWorkflowCallInputs(step);
            if (key === "params") {
              const keep = {};
              for (const k of WORKFLOW_CALL_META_KEYS) {
                if (isPlainObject(step.params) && k in step.params) keep[k] = step.params[k];
              }
              step.params = { ...keep, ...parsed };
            } else {
              step[key] = parsed;
            }
          } else {
            step.params = parsed;
          }
          commitDraft(false);
        } catch (err) {
          uiToast("Invalid JSON: " + err.message, "error");
        }
      });

    // Transform bindings
    container.querySelector("#si-tr-mode")?.addEventListener("change", (e) => {
      const m = e.target.value;
      step._transformMode = m;
      if (m === "template") {
        step.template = step.template ?? step.string_template ?? "";
        delete step.string_template;
        delete step.mapping;
        delete step.operations;
        delete step.pipeline;
      } else if (m === "operations") {
        step.operations = Array.isArray(step.operations || step.pipeline)
          ? step.operations || step.pipeline
          : [
              {
                type: "regex_findall",
                input: "{{ run.context.content }}",
                pattern: ""
              }
            ];
        delete step.template;
        delete step.string_template;
        delete step.mapping;
        delete step.pipeline;
      } else {
        step.mapping = step.mapping || {};
        delete step.template;
        delete step.string_template;
        delete step.operations;
        delete step.pipeline;
      }
      commitDraft(true);
    });
    container
      .querySelector("#si-tr-template")
      ?.addEventListener("change", (e) => {
        if (step.string_template !== undefined) {
          step.string_template = e.target.value;
        } else {
          step.template = e.target.value;
        }
        commitDraft(false);
      });
    container.querySelector("#si-tr-ops")?.addEventListener("change", (e) => {
      try {
        const parsed = JSON.parse(e.target.value || "[]");
        if (step.pipeline !== undefined) step.pipeline = parsed;
        else step.operations = parsed;
        commitDraft(false);
      } catch (err) {
        uiToast("Invalid operations JSON array: " + err.message, "error");
      }
    });
    container
      .querySelector("#si-json-mapping")
      ?.addEventListener("change", (e) => {
        try {
          step.mapping = JSON.parse(e.target.value || "{}");
          commitDraft(false);
        } catch (err) {
          uiToast("Invalid JSON: " + err.message, "error");
        }
      });

    // Bus, Fail, Cognitive Turn, Loop, Approval Gate bindings
    container.querySelector("#si-bus-chan")?.addEventListener("change", (e) => {
      step.channel = e.target.value.trim();
      commitDraft(false);
    });
    container
      .querySelector("#si-bus-payload")
      ?.addEventListener("change", (e) => {
        try {
          step.payload = JSON.parse(e.target.value || "{}");
          commitDraft(false);
        } catch (err) {
          uiToast("Invalid JSON: " + err.message, "error");
        }
      });
    container.querySelector("#si-errcode")?.addEventListener("change", (e) => {
      step.error_code = Number(e.target.value || 1003);
      commitDraft(false);
    });
    container.querySelector("#si-errmsg")?.addEventListener("change", (e) => {
      step.error_message = e.target.value;
      commitDraft(false);
    });

    container.querySelector("#si-cog-mode")?.addEventListener("change", (e) => {
      step.execution_mode = e.target.value;
      if (step.execution_mode === "persona") {
        step.persona_id = step.persona_id || "ident_robin";
      } else {
        step.model_profile = step.model_profile || "default";
      }
      commitDraft(true);
    });
    container
      .querySelector("#si-cog-persona")
      ?.addEventListener("change", (e) => {
        step.persona_id = e.target.value;
        commitDraft(false);
      });
    container.querySelector("#si-cog-prof")?.addEventListener("change", (e) => {
      step.model_profile = e.target.value;
      if (step.profile_id !== undefined) step.profile_id = e.target.value;
      commitDraft(false);
    });
    container
      .querySelector("#si-cog-prompt")
      ?.addEventListener("change", (e) => {
        step.prompt_template = e.target.value;
        commitDraft(false);
      });

    container
      .querySelector("#si-loop-items")
      ?.addEventListener("change", (e) => {
        step.items = e.target.value;
        commitDraft(false);
      });
    container.querySelector("#si-loop-var")?.addEventListener("change", (e) => {
      step.item_var = e.target.value.trim();
      commitDraft(false);
    });
    container.querySelector("#si-loop-max")?.addEventListener("change", (e) => {
      step.max_iterations = Number(e.target.value || 25);
      commitDraft(false);
    });
    container
      .querySelector("#si-hitl-desc")
      ?.addEventListener("change", (e) => {
        step.description = e.target.value;
        commitDraft(false);
      });
    container
      .querySelector("#si-hitl-role")
      ?.addEventListener("change", (e) => {
        step.required_role = e.target.value.trim();
        commitDraft(false);
      });

    container.querySelector("#si-del-step-btn")?.addEventListener("click", async () => {
      if (!(await uiConfirm({
        title: "Delete Workflow Step",
        message: `Delete step "${step.id}" from this workflow draft?`,
        confirmLabel: "Delete Step",
        danger: true
      }))) return;
      bus.emit("workflow:delete_step", step.id);
    });

    // Apply field-level diff highlights against live baseline
    const liveWf = wf._original || (Array.isArray(catalog) ? catalog.find(w => w.class_path === wf.class_path) : null);
    const diff = computeWorkflowDiff(wf, liveWf);
    const stepDiff = (step && diff?.fieldDiffs?.[step.id]) || null;
    if (stepDiff) {
      applyFieldDiffHighlight(container, stepDiff);
    }

    // Attach expand modal trigger buttons and dynamic pills
    attachExpandEditorButtons(container, wf, step, canEdit, client);

    // Ensure every free-text / JSON input in Step Inspector also persists live on "input" (without stealing focus or alerting prematurely)
    if (canEdit) {
      const safeLiveSelectors = [
        "#si-out-key", "#si-depends", "#si-step-cond", "#si-expr", "#si-ontrue", "#si-onfalse",
        "#si-ekv-key", "#si-ekv-ttl", "#si-ekv-field", "#si-ekv-val", "#si-ekv-amt",
        "#si-file-path", "#si-file-content", "#si-sql-query", ".si-sql-param",
        ".sw-case-id", ".sw-case-expr", ".si-wf-guided-inp",
        "#si-tr-template", "#si-bus-chan", "#si-errcode", "#si-errmsg",
        "#si-cog-prompt", "#si-loop-items", "#si-loop-var", "#si-loop-max",
        "#si-hitl-desc", "#si-hitl-role"
      ];
      container.querySelectorAll(safeLiveSelectors.join(",")).forEach(el => {
        el.addEventListener("input", () => {
          const origAlert = typeof window !== "undefined" ? window.alert : undefined;
          try {
            if (typeof window !== "undefined") window.alert = () => {};
            el.dispatchEvent(new Event("change", { bubbles: false }));
          } finally {
            if (typeof window !== "undefined" && origAlert !== undefined) window.alert = origAlert;
          }
        });
      });
      const jsonLiveSelectors = ["#si-json-params", "#si-tr-ops", "#si-json-mapping", "#si-bus-payload"];
      container.querySelectorAll(jsonLiveSelectors.join(",")).forEach(el => {
        el.addEventListener("input", () => {
          try {
            JSON.parse(el.value || (el.id === "#si-tr-ops" ? "[]" : "{}"));
            el.dispatchEvent(new Event("change", { bubbles: false }));
          } catch (_) {}
        });
      });
    }
  }

  function flushActiveInput() {
    if (!container || typeof document === "undefined") return;
    const origAlert = typeof window !== "undefined" ? window.alert : undefined;
    try {
      if (typeof window !== "undefined") window.alert = () => {};
      const flushed = new Set();
      const dispatchFlush = (el) => {
        if (!el || flushed.has(el) || !container.contains(el)) return;
        flushed.add(el);
        el.dispatchEvent(new Event("change", { bubbles: true }));
      };
      const act = document.activeElement;
      if (act && container.contains(act) && ["INPUT", "TEXTAREA", "SELECT"].includes(act.tagName)) {
        dispatchFlush(act);
      }
      if (lastFocusedField && container.contains(lastFocusedField) && ["INPUT", "TEXTAREA", "SELECT"].includes(lastFocusedField.tagName)) {
        dispatchFlush(lastFocusedField);
      }
      const ingressMetaField =
        container.querySelector("#si-wf-aliases") ||
        container.querySelector("#si-wf-name") ||
        container.querySelector("#si-wf-cp") ||
        container.querySelector("#si-wf-desc") ||
        container.querySelector("#si-wf-channel") ||
        container.querySelector("#si-wf-cron");
      if (ingressMetaField) dispatchFlush(ingressMetaField);
      const rawInEl = container.querySelector("#si-schema-raw") || container.querySelector(".si-in-key");
      if (rawInEl) dispatchFlush(rawInEl);
      const rawOutEl = container.querySelector("#si-out-schema-raw") || container.querySelector(".si-out-key");
      if (rawOutEl) dispatchFlush(rawOutEl);
    } finally {
      if (typeof window !== "undefined" && origAlert !== undefined) window.alert = origAlert;
    }
  }

  return {
    mount(el) {
      container = el;
      const trackFocusedField = (e) => {
        const t = e.target;
        if (t && ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName)) {
          lastFocusedField = t;
        }
      };
      const dismissIfNonVar = (e) => {
        const t = e.target;
        if (!t || !activeVarPopover) return;
        if (
          t.closest?.(".scoped-var-popover") ||
          t.classList?.contains("si-var-able")
        ) {
          return;
        }
        closeVarPopover();
      };
      el.addEventListener("focusin", trackFocusedField);
      el.addEventListener("input", trackFocusedField);
      el.addEventListener("focusin", dismissIfNonVar);
      el.addEventListener("mousedown", dismissIfNonVar);
      unsubs = [
        bus.on("state:activeWorkflow", () => {
          closeVarPopover();
          render();
        }),
        bus.on("workflow:version_switched", () => {
          closeVarPopover();
          render();
        }),
        bus.on("state:activeStepId", () => {
          closeVarPopover();
          render();
        }),
        bus.on("state:activeRunTrace", () => {
          closeVarPopover();
          render();
        }),
        bus.on("cognition:workpools:updated", () => loadInferenceTargets()),
        bus.on("cognition:profiles:updated", () => loadInferenceTargets())
      ];
      render();
      loadInferenceTargets();
    },
    unmount() {
      flushActiveInput();
      for (const off of unsubs) {
        if (typeof off === "function") off();
      }
      unsubs = [];
      lastFocusedField = null;
      closeVarPopover();
      container = null;
    }
  };
}

export function createWorkflowRunMonitorModule({ client, bus }) {
  if (client) activeInspectorClient = client;
  let container = null;
  let runs = [];
  let filterToActiveWf = false;
  let savedScrollTop = 0;

  const TIMESPAN_OPTIONS = [
    { mins: 5, label: "5m" },
    { mins: 15, label: "15m" },
    { mins: 60, label: "1h" },
    { mins: 360, label: "6h" },
    { mins: 1440, label: "24h" },
    { mins: 10080, label: "7d" },
    { mins: 0, label: "All" }
  ];
  const STATUS_OPTIONS = [
    { key: "", label: "All" },
    { key: "failed", label: "❌ Failed" },
    { key: "running_waiting", label: "⏳ Running/Waiting" }
  ];

  function getWindowMins() {
    const raw = bus.getState("runMonWindowMins", null);
    if (raw === undefined || raw === null || raw === "") return 60;
    const n = Number(raw);
    return Number.isFinite(n) && n >= 0 ? n : 60;
  }
  function getStatusFilter() {
    const raw = bus.getState("runMonStatusFilter", "");
    return typeof raw === "string" ? raw : "";
  }
  function getHidePolling() {
    const raw = bus.getState("runMonHidePolling", null);
    if (raw === false || raw === "false") return false;
    return true;
  }

  async function loadRuns() {
    if (!container) return;
    const activeWf = bus.getState("activeWorkflow");
    const wfFilter = filterToActiveWf && activeWf
      ? (activeWf.class_path || activeWf.workflow_id || "")
      : "";
    const effectiveHidePolling = wfFilter ? false : getHidePolling();
    const resp = await client.call("workflow/studio/list_runs", {
      workflow_filter: wfFilter,
      window_minutes: getWindowMins(),
      status_filter: getStatusFilter(),
      hide_polling: effectiveHidePolling ? "true" : "false"
    });
    const data = client.unwrapResult(resp) || {};
    runs = (Array.isArray(data.runs) ? data.runs : []).map(
      r => r.run_data || r
    );
    bus.setState("runMonSnapshot", {
      windowMins: getWindowMins(),
      statusFilter: getStatusFilter(),
      hidePolling: effectiveHidePolling,
      wfFilter,
      runs,
      ts: Date.now()
    });
    render();
  }

  function render() {
    if (!container) return;
    const prevScroll = container.querySelector(".rmon-scroll-area");
    if (prevScroll) savedScrollTop = prevScroll.scrollTop;

    const activeWf = bus.getState("activeWorkflow");
    const activeRunTrace = bus.getState("activeRunTrace");
    const windowMins = getWindowMins();
    const statusFilter = getStatusFilter();
    const hidePolling = getHidePolling();
    const visibleRuns =
      filterToActiveWf && activeWf
        ? runs.filter(r => matchesRunToWorkflow(r, activeWf))
        : runs;

    const timespanHtml = TIMESPAN_OPTIONS.map(opt => {
      const act = windowMins === opt.mins;
      return `<button type="button" class="pnl-btn rmon-win-btn ${act ? "active" : ""}" data-mins="${opt.mins}" style="${act ? "border-color:var(--status-info);color:var(--status-info);background:var(--status-info-bg);" : ""}">${escapeHtml(opt.label)}</button>`;
    }).join("");

    const statusHtml = STATUS_OPTIONS.map(opt => {
      const act = statusFilter === opt.key;
      return `<button type="button" class="pnl-btn rmon-st-btn ${act ? "active" : ""}" data-status="${escapeHtml(opt.key)}" style="${act ? "border-color:var(--accent-text);color:var(--accent-text);background:var(--accent-soft);" : ""}">${escapeHtml(opt.label)}</button>`;
    }).join("");

    const rowsHtml = visibleRuns
      .map(r => {
        const st = String(r.status || "unknown");
        const pillCls =
          st === "completed"
            ? "ok"
            : (st === "waiting_approval" || st === "awaiting_approval" || st === "waiting" || st === "running" || st === "pending")
            ? "waiting"
            : (st === "failed" || st === "error")
            ? "failed"
            : "";
        const isSel = activeRunTrace && activeRunTrace.run_id === r.run_id;
        const requestor =
          r.caller_principal_id ||
          r.principal_id ||
          r.source_surface ||
          "system";
        return `
        <tr class="rmon-row" data-rid="${escapeHtml(r.run_id)}" style="cursor:pointer;background:${isSel ? "var(--status-success-bg)" : "transparent"};">
          <td style="font-family:monospace;font-size:0.72rem;color:var(--accent-text);">${escapeHtml(r.run_id)}</td>
          <td style="font-family:monospace;font-size:0.74rem;"><b>${escapeHtml(r.class_path || r.workflow_id || r.tag || "")}</b></td>
          <td><span class="status-pill ${pillCls}">${escapeHtml(st)}</span></td>
          <td style="font-family:monospace;font-size:0.72rem;">${escapeHtml(requestor)}</td>
          <td style="font-family:monospace;font-size:0.7rem;color:var(--muted);">${formatDateTime(r.updated_at || r.created_at)}</td>
          <td style="text-align:right;white-space:nowrap;"><button type="button" class="pnl-btn rmon-debug-btn" data-rid="${escapeHtml(r.run_id)}" title="Open workflow in Telemetry Playback mode">${iconSpanHtml("activity", { size: 11 })} Debug</button></td>
        </tr>
      `;
      })
      .join("");

    container.innerHTML = `
      <div style="display:flex;flex:1 1 auto;height:100%;min-height:0;overflow:hidden;">
        <div style="flex:1;display:flex;flex-direction:column;min-height:0;min-width:0;overflow:hidden;">
          <div class="flock-page-toolbar" style="flex-direction:column;align-items:stretch;gap:6px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <span class="flock-ws-only-hdr" style="font-size:0.73rem;font-weight:700;color:var(--muted);display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("activity", { size: 13 })} DCG EXECUTION AUDIT (${visibleRuns.length}${filterToActiveWf && activeWf ? ` of ${runs.length}` : ""})</span>
                <span class="cx-badge" style="font-size:0.68rem;">${visibleRuns.length}${filterToActiveWf && activeWf ? ` / ${runs.length}` : ""} runs</span>
                ${
                  activeWf
                    ? `
                  <button id="rmon-toggle-filter" class="pnl-btn ${filterToActiveWf ? "active" : ""}" type="button">
                    ${filterToActiveWf ? `🔗 Workflow: ${escapeHtml(activeWf.class_path)} (Show All ×)` : `Filter to ${escapeHtml(activeWf.class_path)}`}
                  </button>
                `
                    : ""
                }
              </div>
              <div style="display:flex;gap:6px;align-items:center;">
                ${activeRunTrace ? `<button id="rmon-clear-trace" class="pnl-btn" type="button">Exit Trace (${escapeHtml(activeRunTrace.run_id.slice(0, 10))}) ×</button>` : ""}
                <button id="rmon-refresh-btn" class="pnl-btn" type="button">↻ Refresh</button>
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
                <span style="font-size:0.66rem;color:var(--muted);font-weight:700;margin-right:2px;">WINDOW:</span>
                ${timespanHtml}
              </div>
              <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
                ${statusHtml}
                ${
                  !(filterToActiveWf && activeWf)
                    ? `<button id="rmon-hide-polling-btn" class="pnl-btn ${hidePolling ? "active" : ""}" type="button" title="Exclude high-frequency cron & UI polling workflows when viewing unfiltered history" style="${hidePolling ? "border-color:var(--status-success);color:var(--status-success);background:var(--status-success-bg);" : ""}">${hidePolling ? "✓ Hide UI Polling" : "○ Hide UI Polling"}</button>`
                    : `<span style="font-size:0.67rem;color:var(--muted);font-family:monospace;">(All runs for selected workflow)</span>`
                }
              </div>
            </div>
          </div>
          <div class="rmon-scroll-area" style="flex:1;overflow-y:auto;padding:8px 12px;">
            <table class="data-table">
              <thead>
                <tr><th>Run ID</th><th>Workflow</th><th>Status</th><th>Requestor / Surface</th><th>Timestamp</th><th></th></tr>
              </thead>
              <tbody>${rowsHtml || `<tr><td colspan="6" style="color:var(--muted);padding:12px;">No matching runs recorded for this filter.</td></tr>`}</tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    hydrateSvgIcons(container);

    const nextScroll = container.querySelector(".rmon-scroll-area");
    if (nextScroll) nextScroll.scrollTop = savedScrollTop;

    container
      .querySelector("#rmon-refresh-btn")
      ?.addEventListener("click", loadRuns);
    container
      .querySelector("#rmon-toggle-filter")
      ?.addEventListener("click", () => {
        filterToActiveWf = !filterToActiveWf;
        savedScrollTop = 0;
        loadRuns();
      });
    container.querySelectorAll(".rmon-win-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        bus.setState("runMonWindowMins", Number(btn.dataset.mins));
        savedScrollTop = 0;
        loadRuns();
      });
    });
    container.querySelectorAll(".rmon-st-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        bus.setState("runMonStatusFilter", btn.dataset.status || "");
        savedScrollTop = 0;
        loadRuns();
      });
    });
    container
      .querySelector("#rmon-hide-polling-btn")
      ?.addEventListener("click", () => {
        const nextVal = !getHidePolling();
        bus.setState("runMonHidePolling", nextVal ? "true" : "false");
        savedScrollTop = 0;
        loadRuns();
      });
    container
      .querySelector("#rmon-clear-trace")
      ?.addEventListener("click", () => {
        bus.setState("activeRunTrace", null);
      });

    async function selectRunForTrace(runId, forceOpenStudio = false) {
      const picked = runs.find(x => x.run_id === runId) || null;
      if (!picked) return;
      const pickedWfTag = String(picked.workflow_tag || "").trim();
      const targetWfId = String(
        picked.class_path ||
          picked.workflow_id ||
          (pickedWfTag.includes(".") ? pickedWfTag : "") ||
          picked.tag ||
          ""
      ).trim();
      const curWf = bus.getState("activeWorkflow");
      bus.setState("activeRunTrace", picked);
      if (targetWfId && (!curWf || !matchesRunToWorkflow(picked, curWf))) {
        bus.setState("pendingWorkflowSelect", {
          workflowIdOrPath: targetWfId,
          preserveTrace: true,
          run_id: picked.run_id
        });
        bus.setState("activeWorkflowClassPath", targetWfId);
        bus.emit("workflow:select_by_id", {
          workflowIdOrPath: targetWfId,
          preserveTrace: true
        });
      }
      const studioVisible =
        typeof bus.isModuleVisibleInActiveWorkspace === "function" &&
        bus.isModuleVisibleInActiveWorkspace("ui.workflow.dag_canvas");
      if ((forceOpenStudio || !studioVisible) && typeof bus.switchToModuleTab === "function") {
        bus.switchToModuleTab("ui.workflow.dag_canvas", "workflow_studio");
      }

      try {
        const resp = await client.call("workflow/studio/list_runs", {
          workflow_filter: "",
          run_id: runId
        });
        const data = client.unwrapResult(resp) || {};
        const fullList = Array.isArray(data.runs) ? data.runs : [];
        const single = fullList[0]?.run_data || fullList[0];
        if (single && single.run_id === runId) {
          const cur = bus.getState("activeRunTrace");
          if (cur && cur.run_id === runId) {
            const enriched = {
              ...cur,
              ...single,
              steps_data: single.steps_data || single.context_json?.steps || cur.steps_data,
              step_log: single.step_log || single.context_json?.step_log || cur.step_log,
              run_context: single.run_context || single.context_json?.run?.context || cur.run_context
            };
            bus.setState("activeRunTrace", enriched);
            const enrichedTarget = String(enriched.class_path || enriched.workflow_id || "").trim();
            const nowWf = bus.getState("activeWorkflow");
            if (enrichedTarget && (!nowWf || !matchesRunToWorkflow(enriched, nowWf))) {
              bus.setState("pendingWorkflowSelect", {
                workflowIdOrPath: enrichedTarget,
                preserveTrace: true,
                run_id: enriched.run_id
              });
              bus.setState("activeWorkflowClassPath", enrichedTarget);
              bus.emit("workflow:select_by_id", {
                workflowIdOrPath: enrichedTarget,
                preserveTrace: true
              });
            }
          }
        }
      } catch (err) {
        console.warn("Failed to fetch full single-run telemetry:", err);
      }
    }

    container.querySelectorAll(".rmon-debug-btn").forEach(btn => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        selectRunForTrace(btn.dataset.rid, true);
      });
    });
    container.querySelectorAll(".rmon-row").forEach(row => {
      row.addEventListener("click", () => {
        selectRunForTrace(row.dataset.rid, false);
      });
    });
  }

  return {
    mount(el) {
      container = el;
      bus.on("runs:refresh", loadRuns);
      bus.on("state:activeWorkflow", () => {
        if (filterToActiveWf) loadRuns();
        else render();
      });
      bus.on("workflow:version_switched", render);
      bus.on("state:activeRunTrace", render);
      loadRuns();
    },
    unmount() {
      container = null;
    }
  };
}

export function createWorkflowApprovalsModule({ client, bus }) {
  if (client) activeInspectorClient = client;
  let container = null;
  let approvals = [];
  const optimisticDecisions = new Map();
  const busUnsubs = [];

  function syncPendingCount() {
    const pendingCount = approvals.filter(a => {
      const st = String(a?.status || "pending").toLowerCase();
      return st === "pending" || st === "waiting" || st === "waiting_approval";
    }).length;
    bus?.setState?.("pendingApprovalCount", pendingCount);
  }

  async function loadApprovals() {
    if (!container) return;
    const resp = await client.call("workflow/studio/list_approvals", {});
    const data = client.unwrapResult(resp) || {};
    const nowMs = Date.now();
    approvals = (Array.isArray(data.approvals) ? data.approvals : []).map(raw => {
      const a = raw.approval_data || raw;
      const opt = optimisticDecisions.get(a.approval_id);
      if (opt && nowMs - opt.ts < 5000) {
        const st = String(a?.status || "pending").toLowerCase();
        if (st === "pending" || st === "waiting" || st === "waiting_approval") {
          return {
            ...a,
            status: opt.status,
            resolved_at: opt.resolved_at,
            resolved_by_principal: opt.resolved_by_principal
          };
        }
        optimisticDecisions.delete(a.approval_id);
      }
      return a;
    });
    syncPendingCount();
    render();
  }

  async function inspectApprovalRun(wfTarget, runId) {
    if (!runId) return;
    const cleanTarget = String(wfTarget || "").trim();
    const traceStub = {
      run_id: runId,
      workflow_id: cleanTarget,
      class_path: cleanTarget.includes(".") ? cleanTarget : ""
    };
    bus?.setState?.("activeRunTrace", traceStub);
    if (cleanTarget) {
      bus?.setState?.("pendingWorkflowSelect", { workflowIdOrPath: cleanTarget, preserveTrace: true, run_id: runId });
      bus?.setState?.("activeWorkflowClassPath", cleanTarget);
      bus?.emit?.("workflow:select_by_id", {
        workflowIdOrPath: cleanTarget,
        preserveTrace: true
      });
    }
    if (typeof bus?.switchToModuleTab === "function") {
      bus.switchToModuleTab("ui.workflow.dag_canvas", "workflow_studio");
    }
    try {
      const resp = await client.call("workflow/studio/list_runs", {
        workflow_filter: "",
        run_id: runId
      });
      const data = client.unwrapResult(resp) || {};
      const list = Array.isArray(data.runs) ? data.runs : [];
      const single = list[0]?.run_data || list[0] || null;
      if (single && single.run_id === runId) {
        const merged = {
          ...traceStub,
          ...single,
          steps_data: single.steps_data || single.context_json?.steps || traceStub.steps_data,
          step_log: single.step_log || single.context_json?.step_log || traceStub.step_log,
          run_context: single.run_context || single.context_json?.run?.context || traceStub.run_context
        };
        bus?.setState?.("activeRunTrace", merged);
        const resolvedTarget = String(merged.class_path || merged.workflow_id || "").trim();
        const nowWf = bus?.getState?.("activeWorkflow");
        if (resolvedTarget && (!nowWf || !matchesRunToWorkflow(merged, nowWf))) {
          bus?.setState?.("pendingWorkflowSelect", { workflowIdOrPath: resolvedTarget, preserveTrace: true, run_id: runId });
          bus?.setState?.("activeWorkflowClassPath", resolvedTarget);
          bus?.emit?.("workflow:select_by_id", {
            workflowIdOrPath: resolvedTarget,
            preserveTrace: true
          });
        }
      }
    } catch (_) {
    }
  }

  function renderStatusBadge(rawStatus, executedAt) {
    const st = String(rawStatus || "pending").toLowerCase();
    if (st === "approved") {
      const execTxt = executedAt ? " · Executed" : "";
      return `<span class="status-pill ok" style="background:var(--status-success-bg);border:1px solid var(--status-success);color:var(--status-success);">✓ Approved${execTxt}</span>`;
    }
    if (st === "rejected") {
      return `<span class="status-pill failed" style="background:var(--status-danger-bg);border:1px solid var(--status-danger);color:var(--status-danger);">✕ Rejected</span>`;
    }
    if (st === "expired" || st === "cancelled") {
      return `<span class="status-pill" style="background:var(--bg-subtle);border:1px solid var(--muted);color:var(--text-secondary);display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("clock", { size: 11 })} ${escapeHtml(st)}</span>`;
    }
    return `<span class="status-pill waiting" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("alert-triangle", { size: 11 })} ${escapeHtml(st)}</span>`;
  }

  function render() {
    if (!container) return;
    const cardsHtml = approvals
      .map(a => {
        const st = String(a.status || "pending").toLowerCase();
        const isPending =
          st === "pending" || st === "waiting" || st === "waiting_approval";
        const wfCp = a.workflow_class_path || a.workflow_id || "";
        const wfTitle = a.workflow_title || wfCp || "Workflow Run";
        const requestor = a.principal_id || a.requester_principal || "unknown";
        const surface = a.origin_surface || "";
        const roomLabel = a.room_name ? `${a.room_name} (${a.room_id})` : (a.room_id || "");
        const extraMetaParts = [];
        if (surface) extraMetaParts.push(surface);
        if (roomLabel) extraMetaParts.push(`room: ${roomLabel}`);
        const toolName = a.tool_name || a.action || "approval_gate";
        const rawArgs = a.tool_args !== undefined ? a.tool_args : a.invocation_params;
        let argsPretty = "{}";
        try {
          const parsedArgs = typeof rawArgs === "string" ? JSON.parse(rawArgs) : (rawArgs || {});
          argsPretty = JSON.stringify(parsedArgs, null, 2);
        } catch (_) {
          argsPretty = String(rawArgs || "");
        }
        const reasonText = a.reason || a.step_summary || "";
        const borderCol = isPending
          ? "var(--status-warn)"
          : st === "approved"
          ? "var(--status-success-border)"
          : st === "rejected"
          ? "var(--status-danger-border)"
          : "var(--border)";

        return `
        <div class="si-box appr-card" data-aid="${escapeHtml(a.approval_id || "")}" style="border-color:${borderCol};display:flex;flex-direction:column;gap:6px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <b style="font-family:monospace;font-size:0.75rem;color:${isPending ? "var(--status-warn)" : "var(--text)"};display:inline-flex;align-items:center;gap:5px;word-break:break-word;min-width:0;">${iconSpanHtml("shield-check", { size: 13 })} ${escapeHtml(a.approval_id || a.ticket_id || "Ticket")}</b>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              ${renderStatusBadge(st, a.executed_at)}
              ${
                a.run_id
                  ? `<button type="button" class="pnl-btn appr-inspect-btn" data-wf-cp="${escapeHtml(wfCp)}" data-run-id="${escapeHtml(a.run_id)}">${iconSpanHtml("search", { size: 12 })} Inspect Run</button>`
                  : ""
              }
            </div>
          </div>

          <div style="font-size:0.74rem;display:flex;flex-wrap:wrap;align-items:center;gap:6px;">
            <span style="color:var(--muted);">Workflow:</span>
            <b style="color:var(--accent-text);">${escapeHtml(wfTitle)}</b>
            ${wfCp && wfCp !== wfTitle ? `<code style="font-size:0.7rem;color:var(--status-info);">(${escapeHtml(wfCp)})</code>` : ""}
          </div>

          <div style="font-size:0.71rem;color:var(--muted);font-family:monospace;display:flex;align-items:center;flex-wrap:wrap;gap:5px;">
            <span style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("user", { size: 11 })} ${escapeHtml(requestor)}</span>${extraMetaParts.length ? ` <span>• ${escapeHtml(extraMetaParts.join(" • "))}</span>` : ""} <span style="word-break:break-word;">• Run: <code>${escapeHtml(a.run_id || "")}</code></span>
          </div>

          <div style="padding:6px 8px;border-radius:6px;background:var(--bg-subtle);border:1px solid var(--border);display:flex;flex-direction:column;gap:4px;">
            <div style="font-size:0.72rem;font-family:monospace;color:var(--status-warn);display:inline-flex;align-items:center;gap:5px;flex-wrap:wrap;">
              ${iconSpanHtml("zap", { size: 12 })} <span>Action / Tool: <code>${escapeHtml(toolName)}</code></span> <span style="color:var(--muted);">(step: ${escapeHtml(a.step_id || "")})</span>
            </div>
            ${reasonText ? `<div style="font-size:0.71rem;color:var(--text);">${escapeHtml(reasonText)}</div>` : ""}
            <details ${isPending ? "open" : ""} style="margin-top:2px;">
              <summary style="cursor:pointer;font-size:0.69rem;color:var(--status-info);user-select:none;">Parameters / Payload</summary>
              <pre style="margin:4px 0 0 0;padding:6px 8px;border-radius:5px;background:var(--bg-code);border:1px solid var(--bg-subtle);color:var(--text-secondary);font-size:0.69rem;font-family:monospace;max-height:150px;overflow:auto;white-space:pre-wrap;word-break:break-word;">${escapeHtml(argsPretty)}</pre>
            </details>
          </div>

          <div style="font-size:0.67rem;color:var(--muted);font-family:monospace;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
            <span>Created: ${formatDateTime(a.created_at)}</span>
            ${a.resolved_at ? `<span>Resolved: ${formatDateTime(a.resolved_at)}${a.resolved_by_principal ? ` by ${escapeHtml(a.resolved_by_principal)}` : ""}</span>` : ""}
          </div>

          ${
            isPending && client.role === "admin"
              ? `
            <div style="display:flex;gap:6px;margin-top:2px;flex-wrap:wrap;">
              <button class="btn btn-sm hitl-q-btn" data-aid="${escapeHtml(a.approval_id)}" data-rid="${escapeHtml(a.run_id)}" data-dec="approved" style="background:var(--status-success);">✓ Authorize</button>
              <button class="btn btn-sm btn-ghost hitl-q-btn" data-aid="${escapeHtml(a.approval_id)}" data-rid="${escapeHtml(a.run_id)}" data-dec="rejected" style="color:var(--status-danger);border-color:var(--status-danger);">✕ Reject</button>
            </div>
          `
              : ""
          }
        </div>
      `;
      })
      .join("");

    container.innerHTML = `
      <div class="si-wrap" style="padding:0;gap:0;">
        <div class="flock-page-toolbar">
          <div style="display:flex;align-items:center;gap:8px;min-width:0;">
            <span class="flock-ws-only-hdr" style="color:var(--muted);font-size:0.73rem;font-weight:700;display:inline-flex;align-items:center;gap:5px;">${iconSpanHtml("shield-check", { size: 13 })} HITL APPROVAL GATES (${approvals.length})</span>
            <span class="cx-badge" style="font-size:0.68rem;">Pending / Recent: ${approvals.length}</span>
          </div>
          <button id="hitl-q-refresh" class="pnl-btn" type="button" title="Refresh approvals" style="display:inline-flex;align-items:center;gap:4px;">${iconSpanHtml("refresh-cw", { size: 12 })} Refresh</button>
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;flex:1;overflow-y:auto;padding:10px 12px;">
          ${cardsHtml || `<div style="color:var(--muted);font-size:0.78rem;">No pending or recent approval tickets.</div>`}
        </div>
      </div>
    `;
    hydrateSvgIcons(container);

    container
      .querySelector("#hitl-q-refresh")
      ?.addEventListener("click", loadApprovals);

    container.querySelectorAll(".appr-inspect-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        inspectApprovalRun(btn.dataset.wfCp || "", btn.dataset.runId || "");
      });
    });

    container.querySelectorAll(".hitl-q-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const aid = btn.dataset.aid;
        const rid = btn.dataset.rid;
        const dec = btn.dataset.dec;
        const item = approvals.find(x => x.approval_id === aid);
        const prevSnapshot = item
          ? {
              status: item.status,
              resolved_at: item.resolved_at,
              resolved_by_principal: item.resolved_by_principal
            }
          : null;
        if (item) {
          const resolvedTs = Math.floor(Date.now() / 1000);
          const resolvedBy = client.principalId || item.resolved_by_principal;
          item.status = dec;
          item.resolved_at = resolvedTs;
          item.resolved_by_principal = resolvedBy;
          optimisticDecisions.set(aid, {
            status: dec,
            ts: Date.now(),
            resolved_at: resolvedTs,
            resolved_by_principal: resolvedBy
          });
        }
        syncPendingCount();
        render();

        try {
          const resp = await client.call("workflow/public/resolve_approval", {
            approval_id: aid,
            run_id: rid,
            decision: dec
          });
          unwrapClientOrThrow(client, resp);
          bus?.emit?.("workflow:approvals:updated", { approval_id: aid, run_id: rid, decision: dec });
          bus?.emit?.("sdlc:updated", { approval_resolved: true, approval_id: aid, run_id: rid, decision: dec });
          showPortalToast(`Ticket ${aid}: ${dec.toUpperCase()}`);
          void loadApprovals();
        } catch (err) {
          optimisticDecisions.delete(aid);
          if (item && prevSnapshot) {
            item.status = prevSnapshot.status;
            item.resolved_at = prevSnapshot.resolved_at;
            item.resolved_by_principal = prevSnapshot.resolved_by_principal;
          }
          syncPendingCount();
          render();
          showPortalToast(err?.message || "Failed resolving ticket", true);
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      if (bus) {
        busUnsubs.push(bus.on("workflow:approvals:updated", loadApprovals));
        busUnsubs.push(bus.on("WORKFLOW_APPROVAL_REQUIRED", loadApprovals));
        busUnsubs.push(bus.on("workflow:approval:pending", loadApprovals));
        busUnsubs.push(bus.on("workflow:approval:resolved", loadApprovals));
        busUnsubs.push(bus.on("APPROVAL_RESOLVED", loadApprovals));
      }
      loadApprovals();
    },
    unmount() {
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}
