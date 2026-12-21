// SPDX-License-Identifier: Apache-2.0
// Cognitive Inference Engines Modules (Layer 1 of 3-Layer Split: Engine -> Profile -> Workpool)
// 1. ui.cognition.engine_list   (flock.cognitive_engine_list)
// 2. ui.cognition.engine_editor (flock.cognitive_engine_editor)
// Pure DOM construction (zero inline handlers, strict CSP compliant; DOM API only).

import { showPortalToast, unwrapClientOrThrow } from "../crypto_edge.js?v=1796500048";
import { uiConfirm, uiPrompt } from "../ui_chrome.js?v=1796500048";
import { createSvgIcon } from "../svg_icons.js?v=1796500048";

export const LOCAL_INFERENCE_BACKENDS = Object.freeze(["vllm", "llama_cpp", "cpu_onnx"]);
export const CLOUD_INFERENCE_BACKENDS = Object.freeze(["openai_api", "anthropic_api", "gemini_api"]);
export const ALL_INFERENCE_BACKENDS = Object.freeze([...LOCAL_INFERENCE_BACKENDS, ...CLOUD_INFERENCE_BACKENDS]);
export const LLAMA_KV_CACHE_TYPES = Object.freeze(["f32", "f16", "bf16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1"]);
export const REASONING_EFFORT_LEVELS = Object.freeze(["", "off", "low", "medium", "high", "xhigh", "default"]);

const LLAMA_LOAD_MODES = new Set(["", "auto", "mmap", "mlock", "mmap+mlock"]);
const LLAMA_LAZY_MODES = new Set(["", "on", "off", "auto"]);
const LLAMA_FLASH_ATTN_MODES = new Set(["on", "off", "auto"]);
const LLAMA_SPEC_TYPES = new Set(["", "none", "draft-mtp", "draft-simple", "draft-eagle3", "ngram-simple", "ngram-cache"]);
const LLAMA_REASONING_FORMATS = new Set(["", "auto", "deepseek", "none"]);
const LLAMA_REASONING_MODES = new Set(["", "on", "off", "auto"]);
const FORBIDDEN_EXTRA_ARGS = new Set([
  "-m", "--model", "-hf", "-hfr", "--hf-repo", "-hff", "--hf-file",
  "-mu", "--model-url", "--host", "--port", "--api-key", "--api-key-file",
  "--slot-save-path", "--ssl-key-file", "--ssl-cert-file", "--path", "--public-path"
]);

function parseMeta(raw) {
  if (!raw) return {};
  if (typeof raw === "object" && !Array.isArray(raw)) return { ...raw };
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch (_) {
    return {};
  }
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

export function isCloudBackend(backend) {
  return CLOUD_INFERENCE_BACKENDS.includes(String(backend || "").trim().toLowerCase());
}

export function getBackendBadgeLabel(backend) {
  const backendKey = String(backend || "").trim().toLowerCase();
  if (!backendKey) return "";
  if (backendKey === "llama_cpp") return "LLAMA";
  if (backendKey === "cpu_onnx") return "ONNX";
  if (backendKey === "vllm") return "vLLM";
  return isCloudBackend(backendKey) ? "CLOUD" : backendKey.toUpperCase();
}

export function filterDiscoveredModelsForBackend(discoveredModels, backend) {
  const items = Array.isArray(discoveredModels) ? discoveredModels : [];
  const seen = new Set();
  const clean = [];
  for (const item of items) {
    const rawVal = typeof item === "string" ? item : (item?.path || item?.id || item?.name || "");
    const val = String(rawVal || "").trim();
    if (!val) continue;
    const parts = val.replace(/\\/g, "/").split("/");
    if (parts.some((seg) => seg.startsWith("."))) continue;
    if (seen.has(val)) continue;
    seen.add(val);
    clean.push(val);
  }

  const classify = (val) => {
    const isGguf = val.toLowerCase().endsWith(".gguf");
    const isGeminiCloud = /^(?:models\/)?gemini(?:[-_.\d]|$)/i.test(val);
    const isOpenAiCloud = /^(?:gpt-|o1(?:$|[-_.])|o3(?:$|[-_.])|o4(?:$|[-_.])|chatgpt-)/i.test(val);
    const isAnthropicCloud = /^claude(?:[-_.\d]|$)/i.test(val);
    const isCloudId = isGeminiCloud || isOpenAiCloud || isAnthropicCloud;
    const isHfRepoPath = !isGguf && !isCloudId && val.includes("/");
    return { isGguf, isGeminiCloud, isOpenAiCloud, isAnthropicCloud, isCloudId, isHfRepoPath };
  };

  const bVal = String(backend || "").trim().toLowerCase();
  if (!bVal) return clean;
  if (bVal === "llama_cpp") {
    return clean.filter((val) => classify(val).isGguf);
  }
  if (bVal === "vllm") {
    return clean.filter((val) => classify(val).isHfRepoPath);
  }
  if (bVal === "cpu_onnx") {
    return clean.filter((val) => {
      const c = classify(val);
      return !c.isGguf && !c.isCloudId;
    });
  }
  if (bVal === "openai_api") {
    return clean.filter((val) => {
      const c = classify(val);
      return !c.isGguf && !c.isHfRepoPath && c.isOpenAiCloud;
    });
  }
  if (bVal === "anthropic_api") {
    return clean.filter((val) => {
      const c = classify(val);
      return !c.isGguf && !c.isHfRepoPath && c.isAnthropicCloud;
    });
  }
  if (bVal === "gemini_api") {
    return clean.filter((val) => {
      const c = classify(val);
      return !c.isGguf && c.isGeminiCloud;
    });
  }
  return clean;
}

function parseExtraArgsTokens(rawExtra) {
  let items = [];
  if (rawExtra === null || rawExtra === undefined || rawExtra === "") {
    return [];
  }
  if (Array.isArray(rawExtra)) {
    items = rawExtra;
  } else if (typeof rawExtra === "string") {
    const trimmed = rawExtra.trim();
    if (!trimmed) return [];
    if (trimmed.startsWith("[")) {
      let parsed;
      try {
        parsed = JSON.parse(trimmed);
      } catch (err) {
        throw new Error(`Invalid extra_args JSON array: ${err.message}`);
      }
      if (!Array.isArray(parsed)) {
        throw new Error("extra_args JSON value must be an array of CLI tokens.");
      }
      items = parsed;
    } else {
      items = trimmed.split(/\s+/).filter(Boolean);
    }
  } else {
    throw new Error("extra_args must be an array or whitespace-separated token string.");
  }

  if (items.length > 32) {
    throw new Error("extra_args cannot exceed 32 CLI tokens.");
  }
  const out = [];
  for (const rawTok of items) {
    if (typeof rawTok !== "string" || !rawTok) {
      throw new Error("extra_args entries must be non-empty strings.");
    }
    if (/[\x00-\x1f\x7f\s;&|$`()<>"'\\]/.test(rawTok)) {
      throw new Error(`extra_args token '${rawTok}' contains forbidden whitespace or shell characters.`);
    }
    if (rawTok.includes("..")) {
      throw new Error(`extra_args token '${rawTok}' cannot contain '..'.`);
    }
    const stem = rawTok.split("=", 1)[0].trim().toLowerCase();
    if (FORBIDDEN_EXTRA_ARGS.has(stem)) {
      throw new Error(`extra_args cannot override reserved flag '${stem}'.`);
    }
    out.push(rawTok);
  }
  return out;
}

function parseLlamaKvCacheDtype(rawKv) {
  const cleaned = String(rawKv || "").trim().toLowerCase();
  if (!cleaned || cleaned === "none" || cleaned === "null") return "";
  const parts = cleaned.split(":");
  if (parts.length > 2 || parts.some(p => !LLAMA_KV_CACHE_TYPES.includes(p))) {
    throw new Error(`Invalid kv_cache_dtype '${rawKv}' for llama_cpp (allowed: ${LLAMA_KV_CACHE_TYPES.join(", ")}, or K:V pair).`);
  }
  return cleaned;
}

function validateAndNormalizeLlamaEngineArgs(rawEa) {
  const ea = (rawEa && typeof rawEa === "object" && !Array.isArray(rawEa)) ? rawEa : null;
  if (!ea) {
    throw new Error("llama_cpp engines require an explicit engine_args object.");
  }
  if ("model_source" in ea || "hf_cache_mount_mode" in ea) {
    throw new Error("engine_args.model_source and hf_cache_mount_mode are unsupported (pre-staged :ro GGUF only).");
  }
  const rawNgl = ea.n_gpu_layers;
  if (rawNgl === null || rawNgl === undefined || rawNgl === "" || typeof rawNgl === "boolean") {
    throw new Error("llama_cpp engine_args.n_gpu_layers is required (integer 0..999).");
  }
  const ngl = Number(rawNgl);
  if (!Number.isInteger(ngl) || ngl < 0 || ngl > 999) {
    throw new Error("llama_cpp engine_args.n_gpu_layers must be an integer between 0 and 999.");
  }
  const flashAttn = String(ea.flash_attn || "").trim().toLowerCase();
  if (!LLAMA_FLASH_ATTN_MODES.has(flashAttn)) {
    throw new Error("llama_cpp engine_args.flash_attn must be 'on', 'off', or 'auto'.");
  }
  if (typeof ea.jinja !== "boolean") {
    throw new Error("llama_cpp engine_args.jinja must be an explicit boolean.");
  }

  const out = {
    n_gpu_layers: ngl,
    flash_attn: flashAttn,
    jinja: ea.jinja
  };

  const modelAlias = String(ea.model_alias || "").trim();
  if (modelAlias) {
    if (!/^[A-Za-z0-9._:/-]{1,128}$/.test(modelAlias)) {
      throw new Error("llama_cpp engine_args.model_alias contains invalid characters.");
    }
    out.model_alias = modelAlias;
  }

  const loadMode = String(ea.load_mode || "").trim().toLowerCase();
  if (loadMode) {
    if (!LLAMA_LOAD_MODES.has(loadMode)) {
      throw new Error("llama_cpp engine_args.load_mode must be auto, mmap, mlock, or mmap+mlock.");
    }
    out.load_mode = loadMode;
  }

  const lazyMode = String(ea.lazy_mode || "").trim().toLowerCase();
  if (lazyMode) {
    if (!LLAMA_LAZY_MODES.has(lazyMode)) {
      throw new Error("llama_cpp engine_args.lazy_mode must be on, off, or auto.");
    }
    out.lazy_mode = lazyMode;
  }

  let otList = [];
  if (Array.isArray(ea.override_tensors)) {
    otList = ea.override_tensors.map(x => String(x || "").trim()).filter(Boolean);
  } else if (typeof ea.override_tensors === "string" && ea.override_tensors.trim()) {
    otList = ea.override_tensors.split(/[\n,]+/).map(x => x.trim()).filter(Boolean);
  }
  if (otList.length > 0) {
    for (const ot of otList) {
      if (!/^[A-Za-z0-9_.*^$\[\]()|+-]+=[A-Za-z0-9_]+$/.test(ot)) {
        throw new Error(`Invalid llama_cpp override_tensors entry '${ot}' (expected pattern=BUFFER).`);
      }
    }
    out.override_tensors = otList;
  }

  const specType = String(ea.spec_type || "").trim().toLowerCase();
  if (specType) {
    if (!LLAMA_SPEC_TYPES.has(specType)) {
      throw new Error(`Unsupported llama_cpp engine_args.spec_type '${specType}'.`);
    }
    out.spec_type = specType;
  }

  if (ea.spec_draft_n_max !== null && ea.spec_draft_n_max !== undefined && ea.spec_draft_n_max !== "") {
    if (!specType || specType === "none") {
      throw new Error("llama_cpp engine_args.spec_draft_n_max requires an active spec_type.");
    }
    const nMax = Number(ea.spec_draft_n_max);
    if (!Number.isInteger(nMax) || nMax < 1 || nMax > 64) {
      throw new Error("llama_cpp engine_args.spec_draft_n_max must be an integer between 1 and 64.");
    }
    out.spec_draft_n_max = nMax;
  }

  if (ea.parallel !== null && ea.parallel !== undefined && ea.parallel !== "") {
    const par = Number(ea.parallel);
    if (!Number.isInteger(par) || par < 1 || par > 64) {
      throw new Error("llama_cpp engine_args.parallel must be an integer between 1 and 64.");
    }
    out.parallel = par;
  }

  const rFmt = String(ea.reasoning_format || "").trim().toLowerCase();
  if (rFmt) {
    if (!LLAMA_REASONING_FORMATS.has(rFmt)) {
      throw new Error("llama_cpp engine_args.reasoning_format must be auto, deepseek, or none.");
    }
    out.reasoning_format = rFmt;
  }

  const rMode = String(ea.reasoning || "").trim().toLowerCase();
  if (rMode) {
    if (!LLAMA_REASONING_MODES.has(rMode)) {
      throw new Error("llama_cpp engine_args.reasoning must be on, off, or auto.");
    }
    out.reasoning = rMode;
  }

  return out;
}

export function hostMatchesAllowedHosts(apiBaseUrl, allowedHosts) {
  let u;
  try {
    u = new URL(String(apiBaseUrl || "").trim());
  } catch (_) {
    return false;
  }
  const reqHost = String(u.hostname || "").toLowerCase();
  if (!reqHost) return false;
  const reqPort = String(u.port || (u.protocol === "https:" ? "443" : "80"));
  const list = Array.isArray(allowedHosts)
    ? allowedHosts.map(h => String(h || "").trim()).filter(Boolean)
    : String(allowedHosts || "").split(",").map(h => h.trim()).filter(Boolean);
  if (!list.length) return false;
  return list.some(raw => {
    const cleaned = String(raw || "").trim().toLowerCase();
    if (!cleaned || /[\s/@]/.test(cleaned)) return false;
    const colonIdx = cleaned.indexOf(":");
    const patHost = colonIdx >= 0 ? cleaned.slice(0, colonIdx) : cleaned;
    const patPort = colonIdx >= 0 ? cleaned.slice(colonIdx + 1) : "";
    if (!patHost) return false;
    if (patPort && patPort !== reqPort) return false;
    if (patHost === reqHost) return true;
    if (patHost.startsWith("*.") && patHost.length > 2) {
      const suffix = patHost.slice(1);
      return reqHost.endsWith(suffix) && reqHost !== patHost.slice(2);
    }
    return false;
  });
}

export function buildCognitiveEngineSavePayload(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const backend = String(src.backend || "").trim().toLowerCase();
  if (!ALL_INFERENCE_BACKENDS.includes(backend)) {
    throw new Error(`Unsupported or missing backend '${backend || ""}'; expected one of ${ALL_INFERENCE_BACKENDS.join(", ")}.`);
  }
  const isCloud = isCloudBackend(backend);
  const engine_id = String(src.engine_id || "").trim().toLowerCase();
  const name = String(src.name || "").trim();
  const model_name = String(src.model_name || "").trim();
  if (!engine_id) throw new Error("Engine ID is required.");
  if (!/^[a-z0-9_]+$/.test(engine_id)) {
    throw new Error("Engine ID must match lowercase ^[a-z0-9_]+$.");
  }
  if (!name) throw new Error("Engine Display Name is required.");
  if (!model_name) throw new Error("Model identifier is required.");

  const rawMaxLen = src.max_model_len;
  const max_model_len = Number(rawMaxLen);
  if (
    rawMaxLen === null || rawMaxLen === undefined || rawMaxLen === "" ||
    typeof rawMaxLen === "boolean" || !Number.isInteger(max_model_len) || max_model_len < 256
  ) {
    throw new Error("Max context length must be an integer >= 256.");
  }

  const base = {
    engine_id,
    name,
    model_name,
    backend,
    max_model_len
  };

  if (isCloud) {
    const endpoint_class_path = String(src.endpoint_class_path || "").trim();
    const api_base_url = String(src.api_base_url || "").trim();
    const secret_env_key = String(src.secret_env_key || "").trim();
    const allowed_hosts = Array.isArray(src.allowed_hosts)
      ? src.allowed_hosts.map(h => String(h || "").trim()).filter(Boolean)
      : String(src.allowed_hosts || "").split(",").map(h => h.trim()).filter(Boolean);
    if (/^(sk-|AIza|gsk_|xai-|hf_|Bearer\s)/i.test(secret_env_key)) {
      throw new Error("Enter the secret env key NAME (in secrets/outbound.env), never a raw API key literal.");
    }
    if (!endpoint_class_path) {
      if (!/^https:\/\/[^\s/@][^\s@]*$/i.test(api_base_url)) {
        throw new Error("Cloud API Base URL must start with https:// (or select an outbound endpoint_class_path).");
      }
      if (!allowed_hosts.length) {
        throw new Error("Allowed Hosts must list at least one clean hostname when endpoint_class_path is omitted.");
      }
      if (!hostMatchesAllowedHosts(api_base_url, allowed_hosts)) {
        let hName = "";
        try { hName = new URL(api_base_url).hostname; } catch (_) {}
        throw new Error(
          `[1004] Host '${hName || api_base_url}' does not match allowed_hosts; use exact host or '*.domain'.`
        );
      }
      if (!/^[A-Za-z_][A-Za-z0-9_]{1,63}$/.test(secret_env_key)) {
        throw new Error("Secret Env Key Name must be a valid env identifier (e.g. OPENAI_API_KEY).");
      }
    } else if (secret_env_key && !/^[A-Za-z_][A-Za-z0-9_]{1,63}$/.test(secret_env_key)) {
      throw new Error("Secret Env Key Name must be a valid env identifier.");
    }
    return {
      ...base,
      device_id: "cloud",
      port: null,
      gpu_memory_utilization: 0,
      quantization: "",
      kv_cache_dtype: "",
      image: "",
      is_boot_preset: false,
      enable_prefix_caching: false,
      enforce_eager: false,
      engine_args: {},
      extra_args: [],
      api_base_url,
      endpoint_class_path,
      allowed_hosts,
      secret_env_key
    };
  }

  const device_id = String(src.device_id || "").trim();
  const rawPort = src.port;
  const portNum = Number(rawPort);
  const image = String(src.image || "").trim();
  if (!device_id) throw new Error("Accelerator device_id is required for local engines.");
  if (rawPort === null || rawPort === undefined || rawPort === "" || typeof rawPort === "boolean" || !Number.isInteger(portNum) || portNum < 1024 || portNum > 65535) {
    throw new Error("Local container port must be an integer between 1024 and 65535.");
  }
  if (!image) throw new Error("Runtime container image is required for local engines.");

  const extra_args = parseExtraArgsTokens(src.extra_args);

  if (backend === "llama_cpp") {
    if (
      model_name.startsWith("/") || model_name.startsWith("\\") ||
      model_name.includes("\\") || model_name.includes("//") ||
      model_name.split("/").includes("..") ||
      /[\x00-\x1f\x7f\s;&|$`()<>"'\\]/.test(model_name) ||
      !/^[A-Za-z0-9][A-Za-z0-9._/+-]*\.gguf$/.test(model_name)
    ) {
      throw new Error("llama_cpp model_name must be a pre-staged relative *.gguf path under gguf/ (no leading slash, .., whitespace, or shell characters).");
    }
    const kv_cache_dtype = parseLlamaKvCacheDtype(src.kv_cache_dtype);
    const engine_args = validateAndNormalizeLlamaEngineArgs(src.engine_args);
    return {
      ...base,
      device_id,
      port: portNum,
      gpu_memory_utilization: 0,
      quantization: "",
      kv_cache_dtype,
      image,
      is_boot_preset: Boolean(src.is_boot_preset),
      enable_prefix_caching: false,
      enforce_eager: false,
      engine_args,
      extra_args,
      api_base_url: "",
      endpoint_class_path: "",
      allowed_hosts: [],
      secret_env_key: ""
    };
  }

  const gpuUtil = Number(src.gpu_memory_utilization);
  if (!Number.isFinite(gpuUtil) || gpuUtil < 0 || gpuUtil > 0.99) {
    throw new Error("GPU memory utilization must be between 0.0 and 0.99.");
  }

  return {
    ...base,
    device_id,
    port: portNum,
    gpu_memory_utilization: gpuUtil,
    quantization: String(src.quantization || "").trim(),
    kv_cache_dtype: String(src.kv_cache_dtype || "").trim(),
    image,
    is_boot_preset: Boolean(src.is_boot_preset),
    enable_prefix_caching: Boolean(src.enable_prefix_caching),
    enforce_eager: Boolean(src.enforce_eager),
    engine_args: {},
    extra_args,
    api_base_url: "",
    endpoint_class_path: "",
    allowed_hosts: [],
    secret_env_key: ""
  };
}

function domEl(tag, opts = {}, children = []) {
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
  if (opts.title !== undefined) el.title = String(opts.title);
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

function clearElement(el) {
  while (el && el.firstChild) el.removeChild(el.firstChild);
}

const FIELD_STYLE = "width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;";
const MONO_FIELD_STYLE = `${FIELD_STYLE}font-family:monospace;`;
const LBL_STYLE = "font-size:0.72rem;color:var(--muted);";

function makeLabeledInput(labelText, opts) {
  return domEl("div", {}, [
    domEl("label", { style: LBL_STYLE, text: labelText }),
    domEl("input", opts)
  ]);
}

function makeLabeledSelect(labelText, opts, optionsList, selectedVal) {
  const sel = domEl("select", opts);
  const normSel = String(selectedVal ?? "");
  for (const [val, txt] of optionsList) {
    const o = domEl("option", { value: val, text: txt });
    if (String(val) === normSel) {
      o.selected = true;
      sel.value = String(val);
    }
    sel.appendChild(o);
  }
  return domEl("div", {}, [
    domEl("label", { style: LBL_STYLE, text: labelText }),
    sel
  ]);
}

function makeCheckbox(id, labelText, checked, canEdit) {
  const inp = domEl("input", { id, type: "checkbox", checked, disabled: !canEdit });
  return domEl("label", { style: "display:flex;align-items:center;gap:6px;cursor:pointer;" }, [
    inp,
    domEl("span", { text: labelText })
  ]);
}

function getEngineCloudHostLabel(e) {
  const hosts = parseJsonArray(e?.allowed_hosts);
  if (hosts.length > 0) return String(hosts[0]);
  if (e?.api_base_url) {
    try { return new URL(e.api_base_url).host; } catch (_) { return String(e.api_base_url); }
  }
  return String(e?.endpoint_class_path || "egress");
}

function makeBadge(text, bg, fg, border = "var(--border)") {
  return domEl("span", {
    style: `font-size:0.64rem;padding:1px 5px;border-radius:4px;background:${bg};color:${fg};border:1px solid ${border};font-family:monospace;white-space:nowrap;flex-shrink:0;`,
    text
  });
}

// ─── 1. COGNITIVE ENGINE LIST (ui.cognition.engine_list) ─────────────────────
export function createCognitiveEngineListModule({ client, bus }) {
  let container = null;
  let engines = [];
  let searchQuery = "";
  let savedScrollTop = 0;

  async function loadEngines(preferId = null) {
    if (!container) return;
    const prevList = container.querySelector("#ce-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;

    try {
      const resp = await client.call("cognition/engine/list", {});
      const data = client.unwrapResult(resp) || {};
      const list = data.engines?.engines || data.engines || [];
      engines = Array.isArray(list) ? list : [];
    } catch (err) {
      engines = [];
      showPortalToast(err?.message || "Failed loading inference engines", true);
    }
    bus.setState("allCognitiveEngines", engines);

    const cur = bus.getState("activeCognitiveEngine");
    const targetId = preferId || (cur && cur.engine_id) || bus.getState("activeCognitiveEngineId") || "default";
    const nextEng = engines.find(e => e.engine_id === targetId) || engines[0] || null;
    bus.setState("activeCognitiveEngine", nextEng);
    render();
  }

  async function createNewEngine() {
    const eid = await uiPrompt({
      title: "New Inference Engine",
      message: "New Inference Engine ID (e.g. gpu0_coder or cloud_claude):",
      placeholder: "gpu0_coder",
      confirmLabel: "Create"
    });
    if (!eid || !eid.trim()) return;
    const cleanId = eid.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
    if (!cleanId) {
      showPortalToast("Engine ID must contain alphanumeric characters.", true);
      return;
    }
    const base = bus.getState("activeCognitiveEngine") || engines[0] || {};
    let payload;
    try {
      payload = buildCognitiveEngineSavePayload({
        engine_id: cleanId,
        name: cleanId.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase()),
        model_name: base.model_name || "",
        backend: base.backend || "vllm",
        device_id: isCloudBackend(base.backend) ? "cloud" : (base.device_id || "0"),
        port: isCloudBackend(base.backend) ? null : Number(base.port || 8000),
        max_model_len: Number(base.max_model_len || 8192),
        gpu_memory_utilization: Number(base.gpu_memory_utilization ?? 0.85),
        quantization: base.quantization || "",
        kv_cache_dtype: base.kv_cache_dtype || "",
        is_boot_preset: false,
        image: base.image || "",
        enable_prefix_caching: base.enable_prefix_caching !== false,
        enforce_eager: Boolean(base.enforce_eager),
        engine_args: parseMeta(base.engine_args),
        extra_args: parseJsonArray(base.extra_args),
        api_base_url: base.api_base_url || "",
        endpoint_class_path: base.endpoint_class_path || "",
        allowed_hosts: parseJsonArray(base.allowed_hosts),
        secret_env_key: base.secret_env_key || ""
      });
    } catch (err) {
      showPortalToast(err?.message || "Select an existing valid engine as baseline first", true);
      return;
    }
    try {
      const resp = await client.call("cognition/engine/save", payload);
      unwrapClientOrThrow(client, resp);
      await loadEngines(cleanId);
      bus.emit("cognition:engines:updated");
      showPortalToast(`Created inference engine '${cleanId}'.`);
    } catch (err) {
      showPortalToast(err?.message || "Failed creating inference engine", true);
    }
  }

  function render() {
    if (!container) return;
    const prevList = container.querySelector("#ce-list-scroll");
    if (prevList) savedScrollTop = prevList.scrollTop;
    clearElement(container);

    const active = bus.getState("activeCognitiveEngine");
    const filtered = engines.filter(e => {
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      return (
        String(e.engine_id || "").toLowerCase().includes(q) ||
        String(e.name || "").toLowerCase().includes(q) ||
        String(e.model_name || "").toLowerCase().includes(q) ||
        String(e.backend || "").toLowerCase().includes(q)
      );
    });

    const headerBtns = domEl("div", { style: "display:flex;gap:4px;align-items:center;flex-shrink:0;" });
    if (client.role === "admin") {
      const newBtn = domEl("button", { id: "ce-new-btn", className: "btn btn-sm", type: "button", style: "white-space:nowrap;flex-shrink:0;", text: "+ Engine" });
      newBtn.addEventListener("click", createNewEngine);
      headerBtns.appendChild(newBtn);
    }
    const refreshBtn = domEl("button", { id: "ce-refresh-btn", className: "btn btn-sm btn-ghost", type: "button", style: "white-space:nowrap;flex-shrink:0;", title: "Refresh engines" }, [
      createSvgIcon("refresh-cw", { size: 12 })
    ]);
    refreshBtn.addEventListener("click", () => loadEngines());
    headerBtns.appendChild(refreshBtn);

    const searchInp = domEl("input", {
      id: "ce-search",
      type: "text",
      value: searchQuery,
      placeholder: "Filter engine, model, backend...",
      style: "width:100%;background:var(--bg-input);border:1px solid var(--border-strong);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.76rem;"
    });
    searchInp.addEventListener("input", () => {
      searchQuery = searchInp.value;
      savedScrollTop = 0;
      render();
      const next = container?.querySelector("#ce-search");
      if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
    });
    const searchRow = domEl("div", { style: "position:relative;display:flex;align-items:center;" }, [searchInp]);
    if (searchQuery) {
      const clrBtn = domEl("button", {
        id: "ce-clear",
        type: "button",
        style: "position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;",
        text: "×"
      });
      clrBtn.addEventListener("click", () => { searchQuery = ""; savedScrollTop = 0; render(); });
      searchRow.appendChild(clrBtn);
    }

    const listEl = domEl("div", {
      id: "ce-list-scroll",
      style: "flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px;"
    });
    if (filtered.length === 0) {
      listEl.appendChild(domEl("div", {
        style: "color:var(--muted);font-size:0.76rem;padding:8px;",
        text: "No inference engines found."
      }));
    } else {
      for (const e of filtered) {
        const isSel = Boolean(active && active.engine_id === e.engine_id);
        const backendKey = String(e.backend || "").trim().toLowerCase();
        const isCloud = isCloudBackend(backendKey);
        const isOnnx = backendKey === "cpu_onnx";
        const backendTag = getBackendBadgeLabel(e.backend);
        const tagBg = backendKey === "llama_cpp"
          ? "var(--status-warn-bg)"
          : (isCloud ? "var(--status-purple-bg)" : "var(--bg-subtle)");
        const tagFg = backendKey === "llama_cpp"
          ? "var(--status-warn)"
          : (isCloud ? "var(--status-purple)" : "var(--text-secondary)");
        const tagBorder = backendKey === "llama_cpp"
          ? "var(--status-warn-border)"
          : (isCloud ? "var(--status-purple-border)" : "var(--border)");
        const pCount = Number(e.profile_count || (Array.isArray(e.profile_ids) ? e.profile_ids.length : 0));

        const badges = domEl("div", { style: "display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end;" });
        if (backendTag) badges.appendChild(makeBadge(backendTag, tagBg, tagFg, tagBorder));
        if (!isCloud && e.is_boot_preset) badges.appendChild(makeBadge("BOOT", "var(--status-info-bg)", "var(--status-info)", "var(--status-info-border)"));
        badges.appendChild(makeBadge(`${pCount}p`, "var(--status-success-bg)", "var(--status-success)", "var(--status-success-border)"));

        const metaLeft = isCloud
          ? `${backendKey || "cloud"} • ${getEngineCloudHostLabel(e)}`
          : `${e.device_id || "gpu0"} :${Number(e.port || 8000)}`;

        const engIcon = createSvgIcon(isCloud ? "cloud" : (isOnnx ? "database" : "cpu"), { size: 13 });
        const btn = domEl("button", {
          type: "button",
          className: `room-btn ${isSel ? "active" : ""}`,
          style: "display:flex;flex-direction:column;align-items:stretch;gap:3px;padding:8px 10px;text-align:left;",
          attrs: { "data-engine-id": e.engine_id }
        }, [
          domEl("div", { style: "display:flex;justify-content:space-between;align-items:center;gap:6px;min-width:0;" }, [
            domEl("span", {
              style: "font-weight:700;font-size:0.8rem;display:inline-flex;align-items:center;gap:5px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
            }, [engIcon, e.name || e.engine_id]),
            badges
          ]),
          domEl("div", {
            style: "font-size:0.69rem;color:var(--accent-text);font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;",
            text: e.model_name || ""
          }),
          domEl("div", {
            style: "display:flex;justify-content:space-between;font-size:0.67rem;color:var(--muted);font-family:monospace;"
          }, [
            domEl("span", { text: metaLeft }),
            domEl("span", { text: `ctx: ${Number(e.max_model_len || 8192)}` })
          ])
        ]);

        btn.addEventListener("click", () => {
          listEl.querySelectorAll("[data-engine-id]").forEach(b => {
            b.classList.toggle("active", b.dataset.engineId === e.engine_id);
          });
          bus.setState("activeCognitiveEngine", e);
          bus.emit("cognition:engine:selected", e);
        });
        listEl.appendChild(btn);
      }
    }

    const ceHeaderIco = createSvgIcon("cpu", { size: 14 });
    if (ceHeaderIco) ceHeaderIco.style.flexShrink = "0";
    container.appendChild(
      domEl("div", { style: "display:flex;flex-direction:column;height:100%;padding:0;gap:0;overflow:hidden;" }, [
        domEl("div", { className: "flock-pane-hdr--rail" }, [
          domEl("span", { className: "flock-pane-hdr-label" }, [
            ceHeaderIco,
            domEl("span", {
              style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;",
              text: `ENGINES (${engines.length})`
            })
          ]),
          headerBtns
        ]),
        domEl("div", { style: "display:flex;flex-direction:column;gap:8px;padding:8px 10px;flex:1;min-height:0;overflow:hidden;" }, [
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
      bus.on("cognition:engines:updated", () => loadEngines());
      bus.on("cognition:profiles:updated", () => loadEngines());
      loadEngines();
    },
    unmount() {
      container = null;
    }
  };
}

// ─── 2. COGNITIVE ENGINE EDITOR (ui.cognition.engine_editor) ──────────────────
export function createCognitiveEngineEditorModule({ client, bus }) {
  let container = null;
  let discoveredModels = [];

  async function discoverLocalModels() {
    try {
      const resp = await client.call("cognition/profile/discover_models", {});
      const data = client.unwrapResult(resp) || {};
      const m = data.models?.models || data.models || [];
      discoveredModels = Array.isArray(m) ? m : [];
    } catch (_) {
      discoveredModels = [];
    }
    render();
  }

  function render() {
    if (!container) return;
    clearElement(container);
    const eng = bus.getState("activeCognitiveEngine");
    if (!eng) {
      container.appendChild(
        domEl("div", {
          style: "padding:16px;color:var(--muted);font-size:0.8rem;",
          text: "Select an engine from Inference Engines to configure container placement, model weights, context window, llama.cpp flags, or cloud API egress."
        })
      );
      return;
    }

    const canEdit = client.role === "admin";
    const curBackend = String(eng.backend || "").trim().toLowerCase();
    const isCloud = isCloudBackend(curBackend);
    const isLlama = curBackend === "llama_cpp";
    const ea = parseMeta(eng.engine_args);
    const extraArr = parseJsonArray(eng.extra_args);
    const hostsArr = parseJsonArray(eng.allowed_hosts);
    const hostsStr = hostsArr.length ? hostsArr.join(", ") : (typeof eng.allowed_hosts === "string" ? eng.allowed_hosts : "");
    const otStr = Array.isArray(ea.override_tensors)
      ? ea.override_tensors.join(", ")
      : String(ea.override_tensors || "");
    const boundProfiles = Array.isArray(eng.profile_ids) ? eng.profile_ids : [];

    const root = domEl("div", {
      style: "display:flex;flex-direction:column;height:100%;padding:14px;gap:10px;overflow-y:auto;"
    });

    const headerBtns = domEl("div", { style: "display:flex;gap:6px;" });
    if (canEdit && eng.engine_id !== "default") {
      headerBtns.appendChild(domEl("button", {
        id: "cee-del-btn",
        className: "btn btn-sm btn-ghost",
        type: "button",
        style: "color:var(--status-danger);"
      }, [createSvgIcon("trash", { size: 12 }), " Delete"]));
    }
    if (canEdit) {
      headerBtns.appendChild(domEl("button", {
        id: "cee-save-btn",
        className: "btn btn-sm",
        type: "button"
      }, [createSvgIcon("save", { size: 12 }), " Save Engine"]));
    }

    root.appendChild(
      domEl("div", {
        className: "flock-sticky-hdr flock-pane-hdr--detail",
        style: "margin:-14px -14px 4px -14px;padding:10px 14px;"
      }, [
        domEl("div", { className: "flock-sticky-hdr-main" }, [
          domEl("div", { style: "font-weight:700;font-size:0.9rem;display:flex;align-items:center;gap:6px;" }, [
            createSvgIcon("cpu", { size: 14 }),
            "Inference Engine Editor — ",
            domEl("code", { style: "color:var(--accent-text);", text: eng.engine_id })
          ]),
          domEl("div", {
            style: "font-size:0.72rem;color:var(--muted);",
            text: "Hardware Deployment, Model Weights, Context Window & Runtime Configuration (shared by bound Profiles)"
          })
        ]),
        headerBtns
      ])
    );

    const boundBanner = domEl("div", {
      style: "display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:7px 10px;border-radius:6px;border:1px solid var(--status-success-border);background:var(--status-success-bg);font-size:0.74rem;"
    }, [
      domEl("span", { style: "font-weight:700;color:var(--status-success);", text: `Bound Profiles (${boundProfiles.length}):` }),
      domEl("span", {
        style: "font-family:monospace;color:var(--text);",
        text: boundProfiles.length ? boundProfiles.join(", ") : "(none yet — safe to delete)"
      })
    ]);
    root.appendChild(boundBanner);

    function getImagePlaceholder(bVal) {
      const nb = String(bVal || "").trim().toLowerCase();
      if (nb === "llama_cpp") return "e.g. ghcr.io/ggml-org/llama.cpp:server-cuda";
      if (nb === "vllm") return "e.g. vllm/vllm-openai:latest";
      if (nb === "cpu_onnx") return "e.g. flock-core-python:latest";
      return "e.g. container-registry/inference-server:tag";
    }

    const DEFAULT_MODEL_PLACEHOLDER = "e.g. provider/model-identifier";
    const GGUF_MODEL_PLACEHOLDER = "e.g. folder/model-00001-of-00002.gguf";
    const datalist = domEl("datalist", { id: "cee-model-list" });
    const modelWrap = makeLabeledInput("Model Identifier / Pre-staged GGUF Path", {
      id: "cee-model",
      type: "text",
      value: eng.model_name || "",
      placeholder: isLlama ? GGUF_MODEL_PLACEHOLDER : DEFAULT_MODEL_PLACEHOLDER,
      disabled: !canEdit,
      style: MONO_FIELD_STYLE,
      attrs: { list: "cee-model-list" }
    });
    modelWrap.appendChild(datalist);

    root.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:8px;" }, [
        makeLabeledInput("Engine Display Name", {
          id: "cee-name",
          type: "text",
          value: eng.name || eng.engine_id,
          disabled: !canEdit,
          style: FIELD_STYLE
        }),
        modelWrap
      ])
    );

    root.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:8px;" }, [
        makeLabeledSelect("Backend", {
          id: "cee-backend",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["", "-- Select Explicit Backend --"],
          ["vllm", "vLLM (Local GPU)"],
          ["llama_cpp", "llama.cpp Server (Local GPU / GGUF)"],
          ["cpu_onnx", "CPU ONNX (Local Embeddings)"],
          ["openai_api", "OpenAI-Compatible Cloud API"],
          ["anthropic_api", "Anthropic Messages Cloud API"],
          ["gemini_api", "Google Gemini Cloud API"]
        ], curBackend),
        makeLabeledInput("Max Context Length (Tokens)", {
          id: "cee-maxlen",
          type: "number",
          step: 512,
          value: Number(eng.max_model_len || 8192),
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        })
      ])
    );

    // Local Container Placement Section
    const localSec = domEl("div", {
      id: "cee-local-section",
      style: `display:${isCloud ? "none" : "flex"};flex-direction:column;gap:8px;padding:10px;border-radius:8px;border:1px solid var(--border);background:var(--bg-subtle);`
    });
    localSec.appendChild(domEl("div", {
      style: "font-size:0.74rem;font-weight:700;color:var(--accent-text);display:flex;align-items:center;gap:5px;"
    }, [createSvgIcon("server", { size: 13 }), "Local Container Placement"]));
    localSec.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;" }, [
        makeLabeledInput("Accelerator Device", {
          id: "cee-device",
          type: "text",
          value: (isCloud ? "" : eng.device_id) || "",
          placeholder: "e.g. 0, 1, or cpu",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        }),
        makeLabeledInput("Container Port", {
          id: "cee-port",
          type: "number",
          value: Number((isCloud ? 8000 : eng.port) || 8000),
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        }),
        makeLabeledInput("Runtime Container Image", {
          id: "cee-image",
          type: "text",
          value: isCloud ? "" : String(eng.image || ""),
          placeholder: getImagePlaceholder(curBackend),
          disabled: !canEdit,
          style: `${FIELD_STYLE}font-size:0.75rem;font-family:monospace;`
        }),
        makeLabeledInput("KV Cache Dtype", {
          id: "cee-kv",
          type: "text",
          value: eng.kv_cache_dtype || "",
          placeholder: "q8_0, q8_0:q4_0, fp8, or blank",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        })
      ])
    );

    const vllmSec = domEl("div", {
      id: "cee-vllm-section",
      style: `display:${(!isCloud && !isLlama) ? "flex" : "none"};flex-direction:column;gap:8px;padding:8px;border-radius:6px;border:1px solid var(--status-info-border);background:var(--bg-panel);`
    });
    vllmSec.appendChild(domEl("div", {
      style: "font-size:0.71rem;font-weight:700;color:var(--status-info);display:flex;align-items:center;gap:5px;"
    }, [createSvgIcon("zap", { size: 12 }), "vLLM / ONNX Options"]));
    vllmSec.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;" }, [
        makeLabeledInput("GPU Memory Util (0.0–0.99)", {
          id: "cee-gpu-util",
          type: "number",
          step: 0.05,
          min: 0,
          max: 0.99,
          value: Number(eng.gpu_memory_utilization ?? 0.85),
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        }),
        makeLabeledInput("Quantization", {
          id: "cee-quant",
          type: "text",
          value: eng.quantization || "",
          placeholder: "awq_marlin, fp8, or blank",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        })
      ])
    );
    vllmSec.appendChild(
      domEl("div", { style: "display:flex;flex-wrap:wrap;gap:14px;padding-top:2px;font-size:0.77rem;" }, [
        makeCheckbox("cee-prefix", "Enable Prefix Caching", eng.enable_prefix_caching !== false, canEdit),
        makeCheckbox("cee-eager", "Enforce Eager Execution", Boolean(eng.enforce_eager), canEdit)
      ])
    );
    localSec.appendChild(vllmSec);

    const llamaSec = domEl("div", {
      id: "cee-llamacpp-section",
      style: `display:${isLlama ? "flex" : "none"};flex-direction:column;gap:8px;padding:8px;border-radius:6px;border:1px solid var(--status-warn-border);background:var(--status-warn-bg);`
    });
    llamaSec.appendChild(domEl("div", {
      style: "font-size:0.71rem;font-weight:700;color:var(--status-warn);display:flex;align-items:center;gap:5px;"
    }, [createSvgIcon("cpu", { size: 12 }), "llama.cpp Server Options (Pre-staged :ro GGUF under /models)"]));
    llamaSec.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:8px;" }, [
        makeLabeledInput("GPU Layers (-ngl)", {
          id: "cee-llama-ngl",
          type: "number",
          min: 0,
          max: 999,
          step: 1,
          value: ea.n_gpu_layers !== undefined && ea.n_gpu_layers !== null ? Number(ea.n_gpu_layers) : 99,
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        }),
        makeLabeledSelect("Flash Attention (-fa)", {
          id: "cee-llama-fa",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["on", "on"],
          ["auto", "auto"],
          ["off", "off"]
        ], String(ea.flash_attn || "on").toLowerCase()),
        makeLabeledInput("Parallel Slots (-np)", {
          id: "cee-llama-parallel",
          type: "number",
          min: 1,
          max: 64,
          step: 1,
          value: ea.parallel !== undefined && ea.parallel !== null ? String(ea.parallel) : "",
          placeholder: "e.g. 1",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        })
      ])
    );
    llamaSec.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:2fr 1fr;gap:8px;align-items:end;" }, [
        makeLabeledInput("Override Tensors (-ot, comma-separated)", {
          id: "cee-llama-ot",
          type: "text",
          value: otStr,
          placeholder: "e.g. per_layer_token_embd=CPU",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        }),
        domEl("div", { style: "padding-bottom:6px;font-size:0.77rem;" }, [
          makeCheckbox("cee-llama-jinja", "Enable Jinja (--jinja)", ea.jinja !== false, canEdit)
        ])
      ])
    );
    const hasAdvancedLlama = Boolean(
      String(ea.load_mode || "").trim() ||
      String(ea.lazy_mode || "").trim() ||
      String(ea.spec_type || "").trim() ||
      (ea.spec_draft_n_max !== undefined && ea.spec_draft_n_max !== null && String(ea.spec_draft_n_max).trim() !== "") ||
      String(ea.reasoning_format || "").trim() ||
      String(ea.reasoning || "").trim() ||
      String(ea.model_alias || "").trim()
    );
    const llamaAdvDetails = domEl("details", {
      id: "cee-llama-advanced",
      style: "border:1px solid var(--status-warn-border);border-radius:6px;padding:6px 8px;background:var(--bg-panel);",
      attrs: hasAdvancedLlama ? { open: "" } : undefined
    }, [
      domEl("summary", {
        style: "cursor:pointer;font-size:0.72rem;font-weight:600;color:var(--status-warn);user-select:none;",
        text: "Advanced llama.cpp Flags"
      }),
      domEl("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:8px;margin-top:8px;" }, [
        makeLabeledSelect("Load Mode (--load-mode)", {
          id: "cee-llama-load-mode",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["", "(default)"],
          ["mmap", "mmap"],
          ["auto", "auto"],
          ["mlock", "mlock"],
          ["mmap+mlock", "mmap+mlock"]
        ], String(ea.load_mode || "").toLowerCase()),
        makeLabeledSelect("Lazy Mode (--lazy-mode)", {
          id: "cee-llama-lazy-mode",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["", "(default)"],
          ["on", "on"],
          ["off", "off"],
          ["auto", "auto"]
        ], String(ea.lazy_mode || "").toLowerCase()),
        makeLabeledSelect("Speculative Type", {
          id: "cee-llama-spec-type",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["", "(none)"],
          ["none", "none"],
          ["draft-mtp", "draft-mtp"],
          ["draft-simple", "draft-simple"],
          ["draft-eagle3", "draft-eagle3"],
          ["ngram-simple", "ngram-simple"],
          ["ngram-cache", "ngram-cache"]
        ], String(ea.spec_type || "").toLowerCase()),
        makeLabeledInput("Draft Max Tokens", {
          id: "cee-llama-spec-nmax",
          type: "number",
          min: 1,
          max: 64,
          step: 1,
          value: ea.spec_draft_n_max !== undefined && ea.spec_draft_n_max !== null ? String(ea.spec_draft_n_max) : "",
          placeholder: "e.g. 1",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        }),
        makeLabeledSelect("Reasoning Format", {
          id: "cee-llama-reasoning-format",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["", "(default)"],
          ["auto", "auto"],
          ["deepseek", "deepseek"],
          ["none", "none"]
        ], String(ea.reasoning_format || "").toLowerCase()),
        makeLabeledSelect("Reasoning Mode (--reasoning)", {
          id: "cee-llama-reasoning",
          disabled: !canEdit,
          style: FIELD_STYLE
        }, [
          ["", "(default)"],
          ["auto", "auto"],
          ["on", "on"],
          ["off", "off"]
        ], String(ea.reasoning || "").toLowerCase()),
        makeLabeledInput("Model Alias (-a)", {
          id: "cee-llama-alias",
          type: "text",
          value: ea.model_alias || "",
          placeholder: "Optional OpenAI model alias",
          disabled: !canEdit,
          style: MONO_FIELD_STYLE
        })
      ])
    ]);
    llamaAdvDetails.open = hasAdvancedLlama;
    llamaSec.appendChild(llamaAdvDetails);
    localSec.appendChild(llamaSec);

    localSec.appendChild(
      makeLabeledInput("Extra CLI Args (optional whitespace-separated flags; reserved flags blocked)", {
        id: "cee-extra-args",
        type: "text",
        value: extraArr.join(" "),
        placeholder: "e.g. --cache-ram 0",
        disabled: !canEdit,
        style: MONO_FIELD_STYLE
      })
    );
    localSec.appendChild(
      domEl("div", { style: "display:flex;flex-wrap:wrap;gap:14px;padding-top:2px;font-size:0.77rem;" }, [
        makeCheckbox("cee-boot", "Auto-Launch on Boot", Boolean(eng.is_boot_preset), canEdit)
      ])
    );
    root.appendChild(localSec);

    // Cloud Section
    const cloudSec = domEl("div", {
      id: "cee-cloud-section",
      style: `display:${isCloud ? "flex" : "none"};flex-direction:column;gap:8px;padding:10px;border-radius:8px;border:1px solid var(--status-purple-border);background:var(--status-purple-bg);`
    });
    cloudSec.appendChild(domEl("div", {
      style: "font-size:0.74rem;font-weight:700;color:var(--status-purple);display:flex;align-items:center;gap:5px;"
    }, [createSvgIcon("cloud", { size: 13 }), "Governed Cloud API Egress (Workflow Egress Net + Outbound Secrets Vault)"]));
    const hostsWrap = makeLabeledInput("Allowed Hosts (comma-separated SSRF whitelist)", {
      id: "cee-allowed-hosts",
      type: "text",
      value: hostsStr,
      placeholder: "api.openai.com",
      disabled: !canEdit,
      style: `${FIELD_STYLE}font-size:0.76rem;font-family:monospace;`
    });
    const hostHintEl = domEl("div", {
      id: "cee-host-hint",
      style: "font-size:0.68rem;color:var(--status-warn);margin-top:3px;min-height:14px;"
    });
    hostsWrap.appendChild(hostHintEl);
    cloudSec.appendChild(
      domEl("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:8px;" }, [
        makeLabeledInput("API Base URL (HTTPS)", {
          id: "cee-api-base-url",
          type: "text",
          value: eng.api_base_url || "",
          placeholder: "https://api.openai.com/v1 or https://api.anthropic.com/v1",
          disabled: !canEdit,
          style: `${FIELD_STYLE}font-size:0.76rem;font-family:monospace;`
        }),
        hostsWrap,
        makeLabeledInput("Secret Env Key Name (in secrets/outbound.env — NEVER paste raw key)", {
          id: "cee-secret-key",
          type: "text",
          value: eng.secret_env_key || "",
          placeholder: "e.g. OPENAI_API_KEY or ANTHROPIC_API_KEY",
          disabled: !canEdit,
          style: `${FIELD_STYLE}font-size:0.76rem;font-family:monospace;`
        }),
        makeLabeledInput("Endpoint Class Path (optional)", {
          id: "cee-endpoint-cp",
          type: "text",
          value: eng.endpoint_class_path || "",
          placeholder: "Optional kind='endpoint' ref",
          disabled: !canEdit,
          style: `${FIELD_STYLE}font-size:0.76rem;font-family:monospace;`
        })
      ])
    );
    cloudSec.appendChild(
      domEl("div", { style: "font-size:0.7rem;color:var(--muted);display:flex;align-items:center;gap:5px;flex-wrap:wrap;" }, [
        createSvgIcon("lock", { size: 11 }),
        "API keys are never stored in PostgreSQL; ",
        domEl("code", { text: "workflow" }),
        " resolves ",
        domEl("code", { text: "FLOCK_SECRET_<KEY>" }),
        " server-side from ",
        domEl("code", { text: "secrets/outbound.env" }),
        " while keeping the ",
        domEl("code", { text: "inference" }),
        " container air-gapped."
      ])
    );
    root.appendChild(cloudSec);

    container.appendChild(root);

    const backendSel = container.querySelector("#cee-backend");
    const modelInp = container.querySelector("#cee-model");
    const imageInp = container.querySelector("#cee-image");
    const urlInp = container.querySelector("#cee-api-base-url");
    const hostsInp = container.querySelector("#cee-allowed-hosts");
    const epInp = container.querySelector("#cee-endpoint-cp");

    function syncModelPicker(bVal, { fromToggle = false } = {}) {
      const normBackend = String(bVal || "").trim().toLowerCase();
      const llamaNow = normBackend === "llama_cpp";
      if (modelInp) {
        modelInp.placeholder = llamaNow ? GGUF_MODEL_PLACEHOLDER : DEFAULT_MODEL_PLACEHOLDER;
        if (fromToggle) {
          const curVal = String(modelInp.value || "").trim();
          const curIsGguf = curVal.toLowerCase().endsWith(".gguf");
          if (llamaNow && curVal && !curIsGguf) modelInp.value = "";
          else if (!llamaNow && curIsGguf) modelInp.value = "";
        }
      }
      const filteredModels = filterDiscoveredModelsForBackend(discoveredModels, normBackend);
      clearElement(datalist);
      for (const val of filteredModels) {
        datalist.appendChild(domEl("option", { value: val }));
      }
    }

    function syncImageInput(bVal, { fromToggle = false } = {}) {
      if (!imageInp) return;
      const nb = String(bVal || "").trim().toLowerCase();
      imageInp.placeholder = getImagePlaceholder(nb);
      if (!fromToggle) return;
      const curImg = String(imageInp.value || "").trim().toLowerCase();
      if (!curImg) return;
      if (nb === "llama_cpp" && (curImg.includes("vllm") || curImg.includes("onnx"))) imageInp.value = "";
      else if (nb === "vllm" && (curImg.includes("llama") || curImg.includes("onnx"))) imageInp.value = "";
      else if (nb === "cpu_onnx" && (curImg.includes("vllm") || curImg.includes("llama"))) imageInp.value = "";
    }

    function updateHostHint() {
      if (!hostHintEl) return;
      const cloudNow = isCloudBackend(backendSel?.value || eng.backend);
      const urlVal = String(urlInp?.value || "").trim();
      const hostsVal = String(hostsInp?.value || "").trim();
      const epVal = String(epInp?.value || "").trim();
      if (!cloudNow || epVal || !urlVal || !hostsVal) {
        hostHintEl.textContent = "";
        return;
      }
      if (!hostMatchesAllowedHosts(urlVal, hostsVal)) {
        let h = "";
        try { h = new URL(urlVal).hostname; } catch (_) {}
        hostHintEl.textContent = `Host '${h || urlVal}' does not match allowed_hosts; use exact host or '*.domain'.`;
      } else {
        hostHintEl.textContent = "";
      }
    }

    function updateBackendVisibility({ fromToggle = false } = {}) {
      const bVal = String(backendSel?.value || "").trim().toLowerCase();
      const cloudNow = isCloudBackend(bVal);
      const llamaNow = bVal === "llama_cpp";
      localSec.style.display = cloudNow ? "none" : "flex";
      cloudSec.style.display = cloudNow ? "flex" : "none";
      vllmSec.style.display = (!cloudNow && !llamaNow) ? "flex" : "none";
      llamaSec.style.display = llamaNow ? "flex" : "none";
      syncModelPicker(bVal, { fromToggle });
      syncImageInput(bVal, { fromToggle });
      updateHostHint();
    }

    syncModelPicker(curBackend, { fromToggle: false });
    syncImageInput(curBackend, { fromToggle: false });

    if (backendSel) {
      backendSel.addEventListener("change", () => updateBackendVisibility({ fromToggle: true }));
    }
    if (urlInp && hostsInp) {
      const autoPopulateHost = () => {
        const urlVal = String(urlInp.value || "").trim();
        if (!String(hostsInp.value || "").trim() && /^https:\/\//i.test(urlVal)) {
          try {
            const parsedHost = new URL(urlVal).hostname;
            if (parsedHost) hostsInp.value = parsedHost;
          } catch (_) {}
        }
        updateHostHint();
      };
      urlInp.addEventListener("blur", autoPopulateHost);
      urlInp.addEventListener("change", autoPopulateHost);
      hostsInp.addEventListener("input", updateHostHint);
      if (epInp) epInp.addEventListener("input", updateHostHint);
      updateHostHint();
    }

    if (!canEdit) return;

    const saveBtn = container.querySelector("#cee-save-btn");
    if (saveBtn) {
      saveBtn.addEventListener("click", async () => {
        let payload;
        try {
          const bVal = String(container.querySelector("#cee-backend").value || "").trim().toLowerCase();
          const rawNgl = container.querySelector("#cee-llama-ngl")?.value;
          const rawSpecN = container.querySelector("#cee-llama-spec-nmax")?.value;
          const rawPar = container.querySelector("#cee-llama-parallel")?.value;
          const rawOt = container.querySelector("#cee-llama-ot")?.value || "";
          const llamaEa = bVal === "llama_cpp"
            ? {
                n_gpu_layers: rawNgl === "" || rawNgl === undefined ? "" : Number(rawNgl),
                flash_attn: container.querySelector("#cee-llama-fa")?.value || "",
                jinja: Boolean(container.querySelector("#cee-llama-jinja")?.checked),
                model_alias: container.querySelector("#cee-llama-alias")?.value || "",
                load_mode: container.querySelector("#cee-llama-load-mode")?.value || "",
                lazy_mode: container.querySelector("#cee-llama-lazy-mode")?.value || "",
                override_tensors: rawOt.split(/[\n,]+/).map(s => s.trim()).filter(Boolean),
                spec_type: container.querySelector("#cee-llama-spec-type")?.value || "",
                spec_draft_n_max: rawSpecN === "" || rawSpecN === undefined ? "" : Number(rawSpecN),
                parallel: rawPar === "" || rawPar === undefined ? "" : Number(rawPar),
                reasoning_format: container.querySelector("#cee-llama-reasoning-format")?.value || "",
                reasoning: container.querySelector("#cee-llama-reasoning")?.value || ""
              }
            : {};

          payload = buildCognitiveEngineSavePayload({
            engine_id: eng.engine_id,
            name: container.querySelector("#cee-name").value,
            model_name: container.querySelector("#cee-model").value,
            backend: bVal,
            max_model_len: container.querySelector("#cee-maxlen").value,
            device_id: container.querySelector("#cee-device").value,
            port: container.querySelector("#cee-port").value,
            gpu_memory_utilization: container.querySelector("#cee-gpu-util").value,
            quantization: container.querySelector("#cee-quant").value,
            kv_cache_dtype: container.querySelector("#cee-kv").value,
            image: container.querySelector("#cee-image").value,
            is_boot_preset: container.querySelector("#cee-boot").checked,
            enable_prefix_caching: container.querySelector("#cee-prefix").checked,
            enforce_eager: container.querySelector("#cee-eager").checked,
            engine_args: llamaEa,
            extra_args: container.querySelector("#cee-extra-args")?.value || "",
            api_base_url: container.querySelector("#cee-api-base-url").value,
            endpoint_class_path: container.querySelector("#cee-endpoint-cp").value,
            allowed_hosts: container.querySelector("#cee-allowed-hosts").value,
            secret_env_key: container.querySelector("#cee-secret-key").value
          });
        } catch (valErr) {
          showPortalToast(valErr?.message || "Invalid inference engine configuration", true);
          return;
        }
        try {
          const resp = await client.call("cognition/engine/save", payload);
          const out = unwrapClientOrThrow(client, resp);
          if (!out || !out.engine) {
            throw new Error("Save inference engine returned no engine record.");
          }
          bus.setState("activeCognitiveEngine", out.engine);
          bus.emit("cognition:engines:updated", out.engine);
          bus.emit("cognition:profiles:updated");
          showPortalToast(`Saved inference engine "${payload.engine_id}".`);
        } catch (err) {
          showPortalToast(err?.message || "Failed saving inference engine", true);
        }
      });
    }

    const delBtn = container.querySelector("#cee-del-btn");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        if (!(await uiConfirm({
          title: "Delete Inference Engine",
          message: `Delete inference engine "${eng.engine_id}"? (Blocked if bound by any profile)`,
          confirmLabel: "Delete Engine",
          danger: true
        }))) return;
        try {
          const resp = await client.call("cognition/engine/delete", { engine_id: eng.engine_id });
          unwrapClientOrThrow(client, resp);
          bus.setState("activeCognitiveEngine", null);
          bus.emit("cognition:engines:updated");
          bus.emit("cognition:profiles:updated");
          showPortalToast(`Deleted inference engine '${eng.engine_id}'.`);
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting inference engine", true);
        }
      });
    }
  }

  return {
    mount(el) {
      container = el;
      bus.on("state:activeCognitiveEngine", render);
      bus.on("cognition:engine:selected", render);
      discoverLocalModels();
    },
    unmount() {
      container = null;
    }
  };
}
