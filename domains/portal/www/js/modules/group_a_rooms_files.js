// SPDX-License-Identifier: Apache-2.0
// Group A Modules (Refined):
// 1. ui.room.artifacts (Personal-first adding, T2 Macro attachments, Class Path selector, Tag Pills, Save to Personal Storage)
// 2. ui.system.file_explorer ("File Explorer": Rich Create/Edit Modal, Personal & Room Quota Bars, Personal -> Room publishing)
// 3. ui.room.moderation (Immutable Room Type badge, Sanctuary-only Default Persona, Active Room Skill Chips, 5-Tier Permissions + Searchable Member Add)
// 4. ui.room.anchors (Episodic Context Anchors Inspector + On-Demand Sift)

import {
  escapeHtml,
  formatDateTime,
  renderSafeMarkdownHtml,
  showPortalToast,
  unwrapAvatarIcon,
  unwrapClientOrThrow
} from "../crypto_edge.js?v=1796500059";
import {
  attachUniversalExpandButton,
  uiConfirm,
  uiPrompt,
  uiToast
} from "../ui_chrome.js?v=1796500059";
import { createSvgIcon, iconSpanHtml, hydrateSvgIcons } from "../svg_icons.js?v=1796500059";
import {
  attachFileDropZone,
  classPathForStaged,
  fitsEdgeRequest,
  readDroppedFile,
  saveStagedFileArtifact,
  saveStagedToRoom,
  showUploadToast
} from "./file_drop_utils.js?v=1796500059";
import {
  artifactNeedsHydration,
  fetchArtifact,
  getCachedArtifact,
  getCachedImageUrl,
  invalidateArtifact,
  invalidateArtifactsForRoom,
  markArtifactDeleted,
  mergeArtifactWithStub,
  primeArtifact,
  primeImageUrl,
  toRenderableMediaUrl
} from "./artifact_cache.js?v=1796500059";

function formatBytes(bytes) {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / 1048576).toFixed(2)} MB`;
}

function copyTextViaTextarea(val) {
  return new Promise((resolve, reject) => {
    try {
      const ta = document.createElement("textarea");
      ta.value = val;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      ta.style.top = "-9999px";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, val.length);
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) resolve();
      else reject(new Error("execCommand copy failed"));
    } catch (err) {
      reject(err);
    }
  });
}

function copyTextToClipboard(text) {
  const val = String(text ?? "");
  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    return navigator.clipboard.writeText(val).catch(() => copyTextViaTextarea(val));
  }
  return copyTextViaTextarea(val);
}

function parseArtifactMeta(raw) {
  if (!raw) return {};
  if (typeof raw === "object" && !Array.isArray(raw)) return raw;
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed;
    } catch (_) {}
  }
  return {};
}

export function normalizeArtifactTypeContract(rawNodeOrDef) {
  if (!rawNodeOrDef || typeof rawNodeOrDef !== "object") return null;
  const d = rawNodeOrDef.data && typeof rawNodeOrDef.data === "object" && !Array.isArray(rawNodeOrDef.data)
    ? rawNodeOrDef.data
    : rawNodeOrDef;
  const cp = String(rawNodeOrDef.class_path || d.class_path || "").trim();
  const cpTail = cp ? cp.split(".").pop() : "";
  const subtypeId = String(d.subtype_id || cpTail || d.artifact_kind || "custom").trim();
  const orderVal = Number(d.order_idx);
  const viewer = String(d.viewer || (subtypeId === "gameserver" ? "container" : subtypeId) || "document").trim().toLowerCase();
  const editableDefault = !["media", "workflow", "container", "feed_subscription", "scheduled_task"].includes(viewer);
  return {
    node_id: rawNodeOrDef.node_id || (cp ? `art_type_${subtypeId}` : ""),
    class_path: cp || `system.${subtypeId}`,
    extends: String(rawNodeOrDef.extends_class_path || d.extends || "").trim(),
    title: String(rawNodeOrDef.title || d.label || subtypeId),
    description: String(rawNodeOrDef.description || d.description || ""),
    subtype_id: subtypeId,
    legacy_mode: String(d.legacy_mode || ""),
    artifact_kind: String(d.artifact_kind || subtypeId || "document").trim(),
    viewer,
    editable: d.editable !== undefined ? d.editable !== false : editableDefault,
    match_kinds: Array.isArray(d.match_kinds) ? d.match_kinds.map(x => String(x).toLowerCase()) : [],
    mime_prefixes: Array.isArray(d.mime_prefixes) ? d.mime_prefixes.map(x => String(x).toLowerCase()) : [],
    extensions: Array.isArray(d.extensions) ? d.extensions.map(x => String(x).toLowerCase().replace(/^\./, "")) : [],
    class_path_prefix: String(d.class_path_prefix || ""),
    personal_class_path_prefix: String(d.personal_class_path_prefix || ""),
    icon: String(d.icon || "📦"),
    label: String(d.label || rawNodeOrDef.title || subtypeId),
    category_tab: String(d.category_tab || "files").toLowerCase(),
    order_idx: Number.isFinite(orderVal) ? orderVal : 100,
    shareable: d.shareable !== false,
    creatable: d.creatable !== undefined ? d.creatable !== false : (d.creatable_in_room !== false || d.creatable_in_personal !== false),
    creatable_in_room: d.creatable_in_room !== false,
    creatable_in_personal: d.creatable_in_personal !== false,
    create_mode: String(d.create_mode || "inline"),
    create_workflow: String(d.create_workflow || "room.artifact.save"),
    submit_label: String(d.submit_label || "Save Artifact"),
    options_query: (d.options_query && typeof d.options_query === "object") ? { ...d.options_query } : {},
    create_fields: Array.isArray(d.create_fields) ? d.create_fields.map(f => ({ ...f })) : [],
    custom_buttons: Array.isArray(d.custom_buttons) ? d.custom_buttons.map(b => ({ ...b })) : []
  };
}

export function normalizeArtifactTypesList(rawList) {
  if (!Array.isArray(rawList) || !rawList.length) return [];
  const byPath = new Map();
  for (const item of rawList) {
    if (!item || typeof item !== "object") continue;
    const cp = String(item.class_path || item.data?.class_path || "").trim();
    if (cp) byPath.set(cp, item);
  }
  const merged = rawList.map(item => {
    if (!item || typeof item !== "object") return item;
    const rawData = item.data && typeof item.data === "object" && !Array.isArray(item.data) ? item.data : item;
    const extPath = String(item.extends_class_path || rawData.extends || "").trim();
    const baseItem = extPath ? byPath.get(extPath) : null;
    if (!baseItem || baseItem === item) return item;
    const baseData = baseItem.data && typeof baseItem.data === "object" && !Array.isArray(baseItem.data) ? baseItem.data : baseItem;
    return {
      ...item,
      data: { ...baseData, ...rawData }
    };
  });
  const list = merged.map(normalizeArtifactTypeContract).filter(Boolean);
  list.sort((a, b) => (a.order_idx - b.order_idx) || a.class_path.localeCompare(b.class_path));
  return list;
}

export function artifactDataUrl(art) {
  if (!art) return "";
  const content = String((art.metadata && art.metadata.content) || "");
  if (DATA_URL_RE.test(content)) return toRenderableMediaUrl(content);
  const uri = String(art.storage_uri || "");
  return DATA_URL_RE.test(uri) ? toRenderableMediaUrl(uri) : "";
}

const DATA_URL_RE = /^(?:data:[\w.+-]+\/[\w.+-]+(?:;[\w.+-]+=[\w.+-]+)*;base64,|blob:)/i;

function cachedRenderableMediaUrl(art, rawUrl) {
  const raw = toRenderableMediaUrl(rawUrl);
  if (!raw) return "";
  if (!art || !art.artifact_id) return raw;
  if (raw.startsWith("blob:")) return raw;
  if (raw.startsWith("data:")) {
    return toRenderableMediaUrl(
      getCachedImageUrl(art.artifact_id, art.updated_at ?? null) ||
      primeImageUrl(art.artifact_id, raw, art.updated_at ?? null) ||
      raw
    );
  }
  return raw;
}

function isFeedSubscriptionArtifact(art, contract = null) {
  if (!art || typeof art !== "object") return false;
  const meta = parseArtifactMeta(art.metadata);
  const kind = String(art.artifact_kind || meta.type || "").toLowerCase();
  const cp = String(art.class_path || "").toLowerCase();
  const viewer = String(contract?.viewer || "").toLowerCase();
  return (
    viewer === "feed_subscription" ||
    kind === "feed_subscription" ||
    String(meta.kind || "").toLowerCase() === "feed_subscription" ||
    String(meta.subtype_id || "").toLowerCase() === "feed_subscription" ||
    cp === "system.feed_subscription" ||
    cp === "room.feed_subscription"
  );
}

function isScheduledTaskArtifact(art, contract = null) {
  if (!art || typeof art !== "object") return false;
  const meta = parseArtifactMeta(art.metadata);
  const kind = String(art.artifact_kind || meta.type || "").toLowerCase();
  const cp = String(art.class_path || "").toLowerCase();
  const viewer = String(contract?.viewer || "").toLowerCase();
  return (
    viewer === "scheduled_task" ||
    kind === "scheduled_task" ||
    String(meta.kind || "").toLowerCase() === "scheduled_task" ||
    String(meta.subtype_id || "").toLowerCase() === "scheduled_task" ||
    cp === "system.scheduled_task"
  );
}

function inferViewerFromArtifact(art) {
  const meta = parseArtifactMeta(art?.metadata);
  const kind = String(art?.artifact_kind || meta.type || "").toLowerCase();
  const cp = String(art?.class_path || "").toLowerCase();
  const mime = String(art?.mime_type || "").toLowerCase();
  const name = String(art?.name || "").toLowerCase();
  const ext = name.includes(".") ? name.split(".").pop() : "";
  if (kind === "gameserver" || kind === "container" || meta.type === "gameserver" || cp === "gameserver.game" || cp.startsWith("gameserver.") || cp.startsWith("artifact.room.gameserver")) {
    return "container";
  }
  if (kind === "canvas" || meta.type === "canvas" || mime === "application/x-flock-canvas" || cp === "system.canvas" || cp.includes(".canvas") || ext === "canvas" || ext === "doodle") {
    return "canvas";
  }
  if (kind === "table" || kind === "csv" || kind === "tsv" || mime === "text/csv" || mime === "text/tab-separated-values" || cp === "system.table" || ext === "csv" || ext === "tsv") {
    return "table";
  }
  if (kind === "workflow" || kind === "macro" || mime === "application/x-flock-workflow" || cp === "system.workflow" || meta.macro_class_path) {
    return "workflow";
  }
  if (
    kind === "image" || kind === "media" || kind === "video" || kind === "audio" || cp === "system.media" ||
    mime.startsWith("image/") || mime.startsWith("video/") || mime.startsWith("audio/") ||
    DATA_URL_RE.test(artifactDataUrl(art))
  ) {
    return "media";
  }
  if (isFeedSubscriptionArtifact(art)) {
    return "feed_subscription";
  }
  if (isScheduledTaskArtifact(art)) {
    return "scheduled_task";
  }
  return "document";
}

function extractGameServerFields(art, context = {}) {
  const meta = parseArtifactMeta(art?.metadata);
  let parsedContent = {};
  if (typeof meta.content === "string" && meta.content.trim().startsWith("{")) {
    try {
      const obj = JSON.parse(meta.content);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) parsedContent = obj;
    } catch (_) {}
  }
  const merged = { ...parsedContent, ...meta };
  const cp = String(art?.class_path || merged.class_path || "").trim();
  const cpParts = cp.startsWith("gameserver.") ? cp.split(".") : [];
  const hasLegacyEngineSlug = cpParts.length >= 3 && !["game", "instance", "engine", "chat"].includes(cpParts[1]);
  const cpEngine = hasLegacyEngineSlug ? cpParts[1] : "";
  const cpSlug = hasLegacyEngineSlug ? cpParts.slice(2).join(".") : "";
  const fieldStr = String(merged.field || "").trim();
  const fieldSlug = fieldStr.startsWith("gameserver:") ? fieldStr.slice("gameserver:".length).trim() : "";
  const artId = String(art?.artifact_id || "").trim();
  const idMatch = artId.match(/_gameserver_(.+)$/);
  const ownerPrefix = art?.owner_id ? `art_gs_${art.owner_id}_` : "";
  const gsIdSlug = ownerPrefix && artId.startsWith(ownerPrefix) ? artId.slice(ownerPrefix.length).trim() : "";
  const idSlug = (idMatch && idMatch[1]) ? String(idMatch[1]).trim() : gsIdSlug;
  const gameSlug = String(context.gameSlug ?? (merged.game_slug || merged.slug || fieldSlug || cpSlug || idSlug || "")).trim();
  const engine = String(context.engine ?? (merged.engine || cpEngine || "")).trim();
  const roomId = String(context.roomId || (art?.owner_type === "room" ? art.owner_id : "") || merged.room_id || "").trim();
  return { meta, merged, gameSlug, engine, roomId };
}

export function resolveArtifactContract(art, rawArtifactTypes = []) {
  const list = normalizeArtifactTypesList(rawArtifactTypes);
  const meta = parseArtifactMeta(art?.metadata);
  const kind = String(art?.artifact_kind || meta.type || "").toLowerCase();
  const cp = String(art?.class_path || "").toLowerCase();
  const mime = String(art?.mime_type || "").toLowerCase();
  const name = String(art?.name || "").toLowerCase();
  const ext = name.includes(".") ? name.split(".").pop() : "";
  const explicitSub = String(meta.subtype_id || art?.subtype_id || "").trim();

  let matched = null;
  if (explicitSub) {
    matched = list.find(t => t.subtype_id === explicitSub || t.class_path === explicitSub) || null;
  }
  if (!matched && cp) {
    matched = list.find(t => t.class_path && t.class_path.toLowerCase() === cp) || null;
  }
  if (!matched && (kind === "gameserver" || meta.type === "gameserver" || cp === "gameserver.game" || cp.startsWith("gameserver.") || cp.startsWith("artifact.room.gameserver"))) {
    matched = list.find(t => t.subtype_id === "gameserver" || t.artifact_kind === "gameserver" || t.class_path === "gameserver.game") || null;
  }
  if (!matched && (kind === "canvas" || meta.type === "canvas" || mime === "application/x-flock-canvas" || cp.includes(".canvas") || ext === "canvas" || ext === "doodle")) {
    matched = list.find(t => t.subtype_id === "canvas" || t.viewer === "canvas" || t.artifact_kind === "canvas") || null;
  }
  if (!matched && (kind === "table" || kind === "csv" || kind === "tsv" || mime === "text/csv" || mime === "text/tab-separated-values" || ext === "csv" || ext === "tsv")) {
    matched = list.find(t => t.subtype_id === "table" || t.viewer === "table" || t.artifact_kind === "table" || (ext && t.extensions.includes(ext))) || null;
  }
  if (!matched && (mime.startsWith("image/") || mime.startsWith("video/") || mime.startsWith("audio/") || kind === "image" || kind === "media" || kind === "video" || kind === "audio")) {
    matched = list.find(t => t.subtype_id === "media" || t.viewer === "media" || t.artifact_kind === "media" || t.match_kinds.includes("image")) || null;
  }
  if (!matched && (kind === "workflow" || kind === "macro" || mime === "application/x-flock-workflow" || meta.macro_class_path)) {
    matched = list.find(t => t.subtype_id === "workflow" || t.viewer === "workflow" || t.artifact_kind === "workflow" || t.match_kinds.includes("macro")) || null;
  }
  if (!matched && (kind === "feed_subscription" || String(meta.kind || "").toLowerCase() === "feed_subscription" || cp === "system.feed_subscription")) {
    matched = list.find(t => t.subtype_id === "feed_subscription" || t.viewer === "feed_subscription" || t.artifact_kind === "feed_subscription") || null;
  }
  if (!matched && kind) {
    matched = list.find(t => t.artifact_kind === kind) || list.find(t => t.match_kinds.includes(kind)) || null;
  }
  if (!matched && cp) {
    matched = list.find(t =>
      (t.class_path_prefix && cp.startsWith(t.class_path_prefix.toLowerCase())) ||
      (t.personal_class_path_prefix && cp.startsWith(t.personal_class_path_prefix.toLowerCase()))
    ) || null;
  }
  if (!matched && mime) {
    matched = list.find(t => t.mime_prefixes.some(p => p && mime.startsWith(p))) || null;
  }
  if (!matched && ext) {
    matched = list.find(t => Array.isArray(t.extensions) && t.extensions.includes(ext)) || null;
  }
  if (!matched) {
    matched = list.find(t => t.subtype_id === "document" || t.viewer === "document" || t.artifact_kind === "document") || list[0] || null;
  }

  const fallbackViewer = inferViewerFromArtifact(art);
  const viewer = matched ? matched.viewer : fallbackViewer;
  const baseButtons = Array.isArray(matched?.custom_buttons) ? matched.custom_buttons.map(b => ({ ...b })) : [];
  // Security (SEC-18): Ignore per-artifact metadata.custom_buttons so arbitrary artifacts cannot inject workflow triggers.
  const customButtons = baseButtons;

  const shareable = meta.shareable !== undefined
    ? Boolean(meta.shareable)
    : (meta.allow_copy === false ? false : Boolean(matched ? matched.shareable !== false : (viewer !== "container" && viewer !== "feed_subscription")));
  const editable = meta.editable !== undefined
    ? Boolean(meta.editable)
    : (matched ? matched.editable !== false : !["media", "workflow", "container", "feed_subscription"].includes(viewer));

  if (!matched) {
    const iconMap = { container: "📦", workflow: "⚡", canvas: "🎨", table: "📊", media: "🖼️", feed_subscription: "📡", document: "📄" };
    return {
      node_id: "",
      class_path: cp || `system.${fallbackViewer}`,
      extends: "",
      title: kind || fallbackViewer,
      description: "",
      subtype_id: kind || fallbackViewer,
      legacy_mode: "",
      artifact_kind: kind || fallbackViewer,
      viewer,
      editable,
      match_kinds: [],
      mime_prefixes: [],
      extensions: [],
      class_path_prefix: "",
      personal_class_path_prefix: "",
      icon: iconMap[viewer] || "📄",
      label: kind || fallbackViewer,
      category_tab: (viewer === "container" || viewer === "feed_subscription") ? "servers" : "files",
      order_idx: 100,
      shareable,
      creatable: false,
      creatable_in_room: false,
      creatable_in_personal: false,
      create_mode: "inline",
      create_workflow: "room.artifact.save",
      submit_label: "Save Artifact",
      options_query: {},
      create_fields: [],
      custom_buttons: customButtons
    };
  }

  return {
    ...matched,
    viewer,
    editable,
    shareable,
    custom_buttons: customButtons
  };
}

function readContractMetaField(art, field, context = {}) {
  const { meta, merged, gameSlug, engine } = extractGameServerFields(art, context);
  if (field === "is_image") {
    const mime = String(art?.mime_type || "").toLowerCase();
    const kind = String(art?.artifact_kind || merged.type || "").toLowerCase();
    const dUrl = artifactDataUrl(art);
    return Boolean(mime.startsWith("image/") || kind === "image" || dUrl.startsWith("data:image/"));
  }
  if (field === "status") {
    const raw = context.status ?? merged.status ?? art?.status ?? (
      (art?.artifact_kind === "gameserver" || merged.type === "gameserver") ? "connected" : ""
    );
    const s = String(raw || "").toLowerCase();
    return (s === "running" || s === "online") ? "connected" : s;
  }
  if (field === "game_slug") return gameSlug;
  if (field === "engine") return engine;
  if (field === "server_name") return context.serverName ?? merged.server_name ?? art?.name ?? "";
  if (field === "server_port") return context.serverPort ?? merged.server_port ?? "";
  if (field === "broadcast_events") return context.broadcastEvents ?? Boolean(merged.broadcast_events);
  if (merged[field] !== undefined) return merged[field];
  return art?.[field];
}

export function evaluateButtonShowWhen(showWhen, art, context = {}) {
  if (!showWhen || typeof showWhen !== "object") return true;
  if (showWhen.scope && context.scope && showWhen.scope !== context.scope) return false;
  if (!showWhen.metadata_field) return true;
  const actual = readContractMetaField(art, showWhen.metadata_field, context);
  const norm = (v) => {
    const s = String(v ?? "").toLowerCase();
    return (showWhen.metadata_field === "status" && (s === "running" || s === "online")) ? "connected" : v;
  };
  if (showWhen.truthy === true) return Boolean(actual);
  if (showWhen.falsy === true) return !actual;
  if (showWhen.equals !== undefined) return norm(actual) === norm(showWhen.equals);
  if (showWhen.not_equals !== undefined) return norm(actual) !== norm(showWhen.not_equals);
  if (Array.isArray(showWhen.in)) return showWhen.in.map(norm).includes(norm(actual));
  if (Array.isArray(showWhen.not_in)) return !showWhen.not_in.map(norm).includes(norm(actual));
  return true;
}

export function resolveButtonParams(paramsMap, art, context = {}) {
  const { merged, roomId } = extractGameServerFields(art, context);
  const out = {};
  for (const [k, expr] of Object.entries(paramsMap || {})) {
    if (typeof expr !== "string") {
      if (expr !== undefined && expr !== null) out[k] = expr;
      continue;
    }
    let val;
    if (expr === "room_id") {
      val = roomId;
    } else if (expr === "artifact_id") {
      val = art?.artifact_id || "";
    } else if (expr === "class_path") {
      val = art?.class_path || merged.class_path || "";
    } else if (expr === "name") {
      val = art?.name || merged.title || "";
    } else if (expr.startsWith("!metadata.")) {
      const f = expr.slice("!metadata.".length);
      val = !Boolean(readContractMetaField(art, f, context));
    } else if (expr.startsWith("metadata.")) {
      const f = expr.slice("metadata.".length);
      val = readContractMetaField(art, f, context);
    } else {
      val = expr;
    }
    if (val === undefined || val === null) continue;
    if (val === "" && (k === "server_port" || k === "server_name" || k === "engine")) continue;
    out[k] = val;
  }
  return out;
}

export function renderContractCustomButtons(art, contract, context = {}) {
  if (!art || !contract || !Array.isArray(contract.custom_buttons)) return "";
  return contract.custom_buttons
    .filter(btn => btn && btn.id && evaluateButtonShowWhen(btn.show_when, art, context))
    .map(btn => {
      const isInvoke = btn.id === "invoke_in_room";
      const idAttr = isInvoke && context.includeInvokeId ? `id="ra-invoke-macro-btn"` : "";
      let styleCss = "";
      if (btn.style === "primary") {
        styleCss = "background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);";
      } else if (btn.style === "danger") {
        styleCss = "background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);";
      }
      const cls = btn.style === "secondary" ? "btn btn-sm btn-ghost contract-custom-btn" : "btn btn-sm contract-custom-btn";
      return `<button ${idAttr} type="button" class="${cls}" data-contract-btn-id="${escapeHtml(btn.id)}" data-art-id="${escapeHtml(art.artifact_id || "")}" style="${styleCss}">${escapeHtml(btn.label || btn.id)}</button>`;
    })
    .join("");
}

function attachContractCustomButtons(container, { art, contract, client, bus, roomId = "", scope = "room", onUpdated } = {}) {
  if (!container || !art || !contract || !Array.isArray(contract.custom_buttons)) return;
  const gsWrap = Array.from(container.querySelectorAll(".gs-card-container"))
    .find(el => el.dataset.artId === String(art.artifact_id || ""));

  container.querySelectorAll(".contract-custom-btn").forEach(btnEl => {
    btnEl.addEventListener("click", async (e) => {
      e.stopPropagation();
      const btnId = btnEl.dataset.contractBtnId;
      const btnDef = contract.custom_buttons.find(b => b.id === btnId);
      if (!btnDef) return;

      const curServerName = gsWrap?.querySelector(".gs-server-name-input")?.value?.trim()
        || gsWrap?.querySelector(".gs-server-name-label")?.textContent?.trim();
      const toggleEl = gsWrap?.querySelector(".gs-broadcast-toggle");
      const curBroadcast = toggleEl ? Boolean(toggleEl.checked) : undefined;
      const ctx = {
        scope,
        roomId: roomId || (art.owner_type === "room" ? art.owner_id : "") || "",
        ...(curServerName !== undefined ? { serverName: curServerName } : {}),
        ...(curBroadcast !== undefined ? { broadcastEvents: curBroadcast } : {})
      };
      const params = resolveButtonParams(btnDef.params_map, art, ctx);

      if (btnDef.ui_action === "expand_media_lightbox") {
        openMediaLightboxModal(art);
        return;
      }

      if (btnDef.ui_action === "open_in_doodle_canvas") {
        openDoodleEditorModal({ art, client, bus, roomId: ctx.roomId, scope, onUpdated });
        return;
      }

      if (btnDef.ui_action === "invoke_room_command") {
        const macroCp = params.macro_class_path || "";
        const targetRoomId = params.room_id || roomId;
        if (!macroCp || !targetRoomId) return;
        const args = await uiPrompt({
          title: "Invoke Workflow",
          message: `Invoke Workflow /${macroCp} in this room with optional arguments:`,
          defaultValue: "",
          confirmLabel: "Run"
        });
        if (args === null) return;
        const cmd = args.trim() ? `/${macroCp} ${args.trim()}` : `/${macroCp}`;
        try {
          const postResp = await client.call("room/public/post", { room_id: targetRoomId, content: cmd });
          unwrapClientOrThrow(client, postResp);
          showPortalToast(`Triggered ${cmd} in room.`);
        } catch (err) {
          showPortalToast(err?.message || `Failed triggering ${cmd}`, true);
        }
        return;
      }

      if (btnDef.ui_action === "open_in_studio") {
        const targetCp = params.class_path || "";
        if (!targetCp) return;
        bus.setState("pendingWorkflowSelect", targetCp);
        if (typeof bus.emit === "function") bus.emit("workspace:switch_module", "ui.workflow.studio");
        if (typeof document !== "undefined") {
          const wfTab = Array.from(document.querySelectorAll("[data-ws-id], .ws-tab"))
            .find(el => /workflow/i.test(el.textContent || "") || /workflow/i.test(el.dataset?.wsId || ""));
          wfTab?.click();
        }
        return;
      }

      if (!btnDef.workflow) return;
      const origLabel = btnEl.innerHTML;
      btnEl.disabled = true;
      btnEl.innerHTML = "⏳ Running...";
      try {
        let callParams = { ...params };
        if (btnDef.workflow === "workflow.studio.clone_template") {
          const srcCp = params.source_class_path || "";
          const defaultSlug = `${srcCp.split(".").pop() || "copy"}_copy`;
          const slug = await uiPrompt({
            title: "Save Personal Workflow Copy",
            message: `Save a personal copy of "${srcCp}" as:`,
            defaultValue: defaultSlug,
            confirmLabel: "Save"
          });
          if (!slug || !slug.trim()) return;
          const cleanSlug = slug.trim().toLowerCase().replace(/[^a-z0-9_.]+/g, "_");
          const personalBase = `identity.user.${client?.principalId || "me"}`;
          const targetCp = cleanSlug.startsWith(`${personalBase}.`) ? cleanSlug : `${personalBase}.${cleanSlug.replace(/^identity\.user\.[^.]+\./, "")}`;
          callParams = { ...params, target_class_path: targetCp };
        }
        const resp = await client.call(btnDef.workflow.replace(/\./g, "/"), callParams);
        unwrapClientOrThrow(client, resp);
        if (btnDef.workflow === "workflow.studio.clone_template") {
          bus.emit("workflow:catalog:refresh");
          showPortalToast(`Saved copy to your personal workflows (${callParams.target_class_path}).`);
        } else {
          if (art?.artifact_id) invalidateArtifact(art.artifact_id);
          if (ctx.roomId) invalidateArtifactsForRoom(ctx.roomId);
          if (typeof onUpdated === "function") await onUpdated();
          bus.emit("artifacts:updated", ctx.roomId ? { room_id: ctx.roomId, artifact_id: art?.artifact_id || "" } : undefined);
          if (btnId === "launch" || btnId === "stop") {
            bus.emit("skills:updated", ctx.roomId ? { room_id: ctx.roomId } : undefined);
          }
        }
      } catch (err) {
        showPortalToast(err?.message || `Failed running ${btnDef.workflow}`, true);
      } finally {
        btnEl.disabled = false;
        btnEl.innerHTML = origLabel;
      }
    });
  });
}

function getTagsList(raw) {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw.map(t => String(t).trim().replace(/^[\[\]"'\s]+|[\[\]"'\s]+$/g, "")).filter(Boolean);
  const s = String(raw).trim();
  if (s.startsWith("[")) {
    try {
      const arr = JSON.parse(s);
      if (Array.isArray(arr)) return arr.map(t => String(t).trim().replace(/^[\[\]"'\s]+|[\[\]"'\s]+$/g, "")).filter(Boolean);
    } catch (_) {}
  }
  return s.split(",").map(t => t.trim().replace(/^[\[\]"'\s]+|[\[\]"'\s]+$/g, "")).filter(Boolean);
}

function parseDelimitedRows(text, delim = ",") {
  const rows = [];
  let row = [];
  let cell = "";
  let inQuotes = false;
  const src = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (inQuotes) {
      if (ch === "\"") {
        if (src[i + 1] === "\"") {
          cell += "\"";
          i++;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
    } else if (ch === "\"") {
      inQuotes = true;
    } else if (ch === delim) {
      row.push(cell);
      cell = "";
    } else if (ch === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += ch;
    }
  }
  if (cell.length > 0 || row.length > 0) {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

export function parseTableData(rawContent, mimeType = "", fileName = "") {
  const raw = String(rawContent ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const txt = raw.trim();
  const mime = String(mimeType || "").toLowerCase();
  const name = String(fileName || "").toLowerCase();
  if (!txt) {
    return {
      headers: ["Column 1", "Column 2", "Column 3"],
      rows: [["", "", ""], ["", "", ""]],
      format: mime === "text/tab-separated-values" || name.endsWith(".tsv") ? "tsv" : "csv"
    };
  }
  if (txt.startsWith("[")) {
    try {
      const parsed = JSON.parse(txt);
      if (Array.isArray(parsed)) {
        if (parsed.length === 0) {
          return { headers: ["Column 1", "Column 2"], rows: [["", ""]], format: "json" };
        }
        if (Array.isArray(parsed[0])) {
          const hdr = parsed[0].map(c => String(c ?? ""));
          const colCount = Math.max(1, hdr.length);
          const rows = parsed.slice(1).map(r => {
            const arr = Array.isArray(r) ? r.map(c => String(c ?? "")) : [String(r ?? "")];
            while (arr.length < colCount) arr.push("");
            return arr.slice(0, colCount);
          });
          return { headers: hdr, rows, format: "json" };
        }
        if (parsed[0] && typeof parsed[0] === "object") {
          const hdrSet = [];
          for (const item of parsed) {
            if (!item || typeof item !== "object") continue;
            for (const k of Object.keys(item)) {
              if (!hdrSet.includes(k)) hdrSet.push(k);
            }
          }
          const headers = hdrSet.length ? hdrSet : ["Column 1"];
          const rows = parsed.map(item => headers.map(h => String(item?.[h] ?? "")));
          return { headers, rows, format: "json" };
        }
      }
    } catch (_) {}
  }
  const firstLine = txt.split(/\r?\n/, 1)[0] || "";
  const isTsv = mime === "text/tab-separated-values" || name.endsWith(".tsv") || (firstLine.includes("\t") && !firstLine.includes(","));
  const delim = isTsv ? "\t" : ",";
  const parsedRows = parseDelimitedRows(raw, delim);
  if (!parsedRows.length) {
    return { headers: ["Column 1", "Column 2", "Column 3"], rows: [["", "", ""]], format: isTsv ? "tsv" : "csv" };
  }
  const maxCols = Math.max(1, ...parsedRows.map(r => r.length));
  const normRow = (r) => {
    const out = r.slice();
    while (out.length < maxCols) out.push("");
    return out;
  };
  const headers = normRow(parsedRows[0]).map((h, i) => h !== "" ? h : `Col ${i + 1}`);
  const rows = parsedRows.slice(1).map(normRow);
  return { headers, rows: rows.length ? rows : [new Array(maxCols).fill("")], format: isTsv ? "tsv" : "csv" };
}

export function serializeTableData(tableObj) {
  const headers = Array.isArray(tableObj?.headers) ? tableObj.headers.map(h => String(h ?? "")) : [];
  const rows = Array.isArray(tableObj?.rows) ? tableObj.rows : [];
  const fmt = String(tableObj?.format || "csv").toLowerCase();
  if (fmt === "json") {
    const objs = rows.map(r => {
      const obj = {};
      headers.forEach((h, idx) => {
        obj[h || `col_${idx + 1}`] = String(r?.[idx] ?? "");
      });
      return obj;
    });
    return JSON.stringify(objs, null, 2);
  }
  const delim = fmt === "tsv" ? "\t" : ",";
  const escCell = (val) => {
    const s = String(val ?? "");
    if (s.includes(delim) || s.includes("\"") || s.includes("\n") || s.includes("\r")) {
      return `"${s.replace(/"/g, "\"\"")}"`;
    }
    return s;
  };
  const lines = [
    headers.map(escCell).join(delim),
    ...rows.map(r => headers.map((_, idx) => escCell(r?.[idx] ?? "")).join(delim))
  ];
  return lines.join("\n");
}

function renderLightweightMarkdownHtml(mdText) {
  return renderSafeMarkdownHtml(mdText);
}

export function openMediaLightboxModal(art) {
  if (typeof document === "undefined" || !art) return null;
  const rawUrl = artifactDataUrl(art) || String(art.storage_uri || "");
  if (!rawUrl) return null;
  const dataUrl = cachedRenderableMediaUrl(art, rawUrl);
  if (!dataUrl) return null;
  const mime = String(art.mime_type || "").toLowerCase();
  const rawLower = rawUrl.toLowerCase();
  const isVideo = mime.startsWith("video/") || rawLower.startsWith("data:video/");
  const isAudio = mime.startsWith("audio/") || rawLower.startsWith("data:audio/");
  const bodyHtml = isVideo
    ? `<video controls autoplay src="${escapeHtml(dataUrl)}" style="max-width:88vw;max-height:76vh;border-radius:8px;background:#000;"></video>`
    : (isAudio
      ? `<audio controls autoplay src="${escapeHtml(dataUrl)}" style="width:420px;max-width:84vw;"></audio>`
      : `<img src="${escapeHtml(dataUrl)}" alt="${escapeHtml(art.name || "Media")}" style="max-width:88vw;max-height:78vh;object-fit:contain;border-radius:8px;background:var(--bg-code);" />`);

  const modal = document.createElement("div");
  modal.className = "modal-backdrop media-lightbox-modal";
  modal.style.display = "flex";
  modal.style.zIndex = "1200";
  modal.innerHTML = `
    <div class="modal" style="width:auto;max-width:94vw;max-height:92vh;padding:12px;display:flex;flex-direction:column;gap:8px;align-items:center;">
      <div style="width:100%;display:flex;justify-content:space-between;align-items:center;gap:12px;">
        <b style="font-size:0.86rem;">🖼️ ${escapeHtml(art.name || "Media Preview")}</b>
        <div style="display:flex;gap:6px;">
          <a href="${escapeHtml(dataUrl)}" download="${escapeHtml(art.name || "media")}" class="btn btn-xs btn-ghost" style="text-decoration:none;">⬇ Download</a>
          <button type="button" class="btn btn-xs btn-ghost lightbox-close-btn">✕ Close</button>
        </div>
      </div>
      ${bodyHtml}
    </div>
  `;
  const cleanup = () => {
    if (typeof window !== "undefined") window.removeEventListener("keydown", onKey);
    modal.remove();
  };
  const onKey = (ev) => {
    if (ev.key === "Escape") cleanup();
  };
  if (typeof window !== "undefined") window.addEventListener("keydown", onKey);
  modal.addEventListener("click", (e) => { if (e.target === modal) cleanup(); });
  modal.querySelector(".lightbox-close-btn")?.addEventListener("click", cleanup);
  document.body.appendChild(modal);
  return modal;
}

const DOODLE_SWATCHES = ["#f8fafc", "#ef4444", "#f59e0b", "#10b981", "#38bdf8", "#6366f1", "#ec4899", "#0f172a"];

function renderDoodleCanvasHtml(art, { initialDataUrl = "", showSave = true, showExpand = true, height = 340, width = 640 } = {}) {
  const artId = String(art?.artifact_id || "");
  const swatchesHtml = DOODLE_SWATCHES.map(col =>
    `<button type="button" class="doodle-swatch-btn" data-color="${col}" title="${col}" style="width:16px;height:16px;border-radius:3px;border:1px solid var(--border-strong);background:${col};cursor:pointer;padding:0;"></button>`
  ).join("");
  return `
    <div class="doodle-canvas-wrap" data-art-id="${escapeHtml(artId)}" data-initial-url="${escapeHtml(initialDataUrl)}" style="display:flex;flex-direction:column;gap:6px;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;">
      <div class="doodle-toolbar" style="display:flex;flex-wrap:wrap;gap:5px;align-items:center;padding-bottom:6px;border-bottom:1px solid var(--border);">
        <button type="button" class="btn btn-xs doodle-tool-btn active" data-tool="brush" title="Freehand Brush">✏️ Brush</button>
        <button type="button" class="btn btn-xs btn-ghost doodle-tool-btn" data-tool="eraser" title="Eraser">🧽 Eraser</button>
        <button type="button" class="btn btn-xs btn-ghost doodle-tool-btn" data-tool="line" title="Line">📏 Line</button>
        <button type="button" class="btn btn-xs btn-ghost doodle-tool-btn" data-tool="rect" title="Rectangle">▭ Rect</button>
        <button type="button" class="btn btn-xs btn-ghost doodle-tool-btn" data-tool="circle" title="Circle">◯ Circle</button>
        <button type="button" class="btn btn-xs btn-ghost doodle-tool-btn" data-tool="fill" title="Bucket Fill">🪣 Fill</button>
        <span style="border-left:1px solid var(--border);height:18px;margin:0 2px;"></span>
        <input type="color" class="doodle-color-inp" value="#38bdf8" title="Stroke / Fill Color" style="width:26px;height:22px;padding:0;border:none;background:transparent;cursor:pointer;" />
        ${swatchesHtml}
        <span style="border-left:1px solid var(--border);height:18px;margin:0 2px;"></span>
        <label style="display:inline-flex;align-items:center;gap:4px;font-size:0.69rem;color:var(--muted);margin:0;">
          <span>Size</span>
          <input type="range" class="doodle-width-inp" min="1" max="24" value="4" style="width:68px;" />
          <span class="doodle-width-val" style="font-family:monospace;min-width:22px;">4px</span>
        </label>
        <span style="flex:1;"></span>
        <button type="button" class="btn btn-xs btn-ghost doodle-undo-btn" title="Undo">↩ Undo</button>
        <button type="button" class="btn btn-xs btn-ghost doodle-clear-btn" title="Clear Canvas">🗑 Clear</button>
        ${showExpand ? `<button type="button" class="btn btn-xs btn-ghost doodle-expand-btn" title="Fullscreen Canvas">⛶ Expand</button>` : ""}
        ${showSave ? `<button type="button" class="btn btn-xs doodle-save-btn" style="background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);">${iconSpanHtml("save", { size: 13 })} Save Doodle</button>` : ""}
      </div>
      <div style="overflow:auto;display:flex;justify-content:center;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;padding:4px;">
        <canvas class="doodle-canvas-el" width="${width}" height="${height}" style="max-width:100%;height:auto;cursor:crosshair;touch-action:none;background:var(--bg-code);border-radius:4px;"></canvas>
      </div>
    </div>
  `;
}

function floodFillCanvas(ctx, startX, startY, fillHex) {
  const w = ctx.canvas.width;
  const h = ctx.canvas.height;
  if (startX < 0 || startY < 0 || startX >= w || startY >= h) return;
  const img = ctx.getImageData(0, 0, w, h);
  const data = img.data;
  const idx0 = (startY * w + startX) * 4;
  const tr = data[idx0], tg = data[idx0 + 1], tb = data[idx0 + 2], ta = data[idx0 + 3];
  const hex = fillHex.replace("#", "");
  const fr = parseInt(hex.slice(0, 2), 16) || 0;
  const fg = parseInt(hex.slice(2, 4), 16) || 0;
  const fb = parseInt(hex.slice(4, 6), 16) || 0;
  if (Math.abs(tr - fr) < 4 && Math.abs(tg - fg) < 4 && Math.abs(tb - fb) < 4 && ta === 255) return;
  const tol = 28;
  const seen = new Uint8Array(w * h);
  const stack = [startX, startY];
  while (stack.length) {
    const y = stack.pop();
    const x = stack.pop();
    const p = y * w + x;
    if (seen[p]) continue;
    const o = p * 4;
    if (Math.abs(data[o] - tr) > tol || Math.abs(data[o + 1] - tg) > tol || Math.abs(data[o + 2] - tb) > tol || Math.abs(data[o + 3] - ta) > tol) continue;
    seen[p] = 1;
    data[o] = fr;
    data[o + 1] = fg;
    data[o + 2] = fb;
    data[o + 3] = 255;
    if (x > 0) stack.push(x - 1, y);
    if (x + 1 < w) stack.push(x + 1, y);
    if (y > 0) stack.push(x, y - 1);
    if (y + 1 < h) stack.push(x, y + 1);
  }
  ctx.putImageData(img, 0, 0);
}

function attachDoodleCanvasController(wrapEl, { art, client, bus, roomId = "", scope = "room", onUpdated, initialImageUrl = "", onDataChange } = {}) {
  if (!wrapEl || typeof document === "undefined") return null;
  const canvas = wrapEl.querySelector(".doodle-canvas-el");
  if (!canvas || typeof canvas.getContext !== "function") return null;
  let ctx = null;
  try {
    ctx = canvas.getContext("2d");
  } catch (_) {
    return null;
  }
  if (!ctx) return null;

  const BG = "#0b0f19";
  let activeTool = "brush";
  let strokeColor = "#38bdf8";
  let strokeWidth = 4;
  let drawing = false;
  let startX = 0, startY = 0;
  let shapeSnap = null;
  const undoStack = [];
  const pushUndo = () => {
    try {
      undoStack.push(ctx.getImageData(0, 0, canvas.width, canvas.height));
      if (undoStack.length > 30) undoStack.shift();
    } catch (_) {}
  };

  ctx.fillStyle = BG;
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  const seedUrl = initialImageUrl || wrapEl.dataset.initialUrl || "";
  if (seedUrl && typeof Image !== "undefined") {
    const img = new Image();
    img.onload = () => {
      const scale = Math.min(canvas.width / (img.width || canvas.width), canvas.height / (img.height || canvas.height));
      const dw = (img.width || canvas.width) * scale;
      const dh = (img.height || canvas.height) * scale;
      const dx = (canvas.width - dw) / 2;
      const dy = (canvas.height - dh) / 2;
      ctx.fillStyle = BG;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, dx, dy, dw, dh);
      if (typeof onDataChange === "function") onDataChange(canvas.toDataURL("image/png"));
    };
    img.src = seedUrl;
  }

  const getCoords = (ev) => {
    const rect = canvas.getBoundingClientRect();
    const scaleX = canvas.width / Math.max(1, rect.width);
    const scaleY = canvas.height / Math.max(1, rect.height);
    const pt = ev.touches?.[0] || ev;
    return {
      x: Math.round((pt.clientX - rect.left) * scaleX),
      y: Math.round((pt.clientY - rect.top) * scaleY)
    };
  };

  const applyCtxStyle = () => {
    ctx.strokeStyle = activeTool === "eraser" ? BG : strokeColor;
    ctx.fillStyle = strokeColor;
    ctx.lineWidth = activeTool === "eraser" ? Math.max(8, strokeWidth * 2) : strokeWidth;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
  };

  canvas.addEventListener("pointerdown", (e) => {
    const { x, y } = getCoords(e);
    pushUndo();
    if (activeTool === "fill") {
      floodFillCanvas(ctx, x, y, strokeColor);
      if (typeof onDataChange === "function") onDataChange(canvas.toDataURL("image/png"));
      return;
    }
    drawing = true;
    startX = x;
    startY = y;
    applyCtxStyle();
    if (activeTool === "brush" || activeTool === "eraser") {
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.lineTo(x + 0.01, y + 0.01);
      ctx.stroke();
    } else {
      shapeSnap = ctx.getImageData(0, 0, canvas.width, canvas.height);
    }
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!drawing) return;
    const { x, y } = getCoords(e);
    applyCtxStyle();
    if (activeTool === "brush" || activeTool === "eraser") {
      ctx.lineTo(x, y);
      ctx.stroke();
    } else if (shapeSnap) {
      ctx.putImageData(shapeSnap, 0, 0);
      ctx.beginPath();
      if (activeTool === "line") {
        ctx.moveTo(startX, startY);
        ctx.lineTo(x, y);
      } else if (activeTool === "rect") {
        ctx.rect(Math.min(startX, x), Math.min(startY, y), Math.abs(x - startX), Math.abs(y - startY));
      } else if (activeTool === "circle") {
        const r = Math.hypot(x - startX, y - startY);
        ctx.arc(startX, startY, r, 0, Math.PI * 2);
      }
      ctx.stroke();
    }
  });

  const endStroke = () => {
    if (!drawing) return;
    drawing = false;
    shapeSnap = null;
    if (typeof onDataChange === "function") {
      try { onDataChange(canvas.toDataURL("image/png")); } catch (_) {}
    }
  };
  canvas.addEventListener("pointerup", endStroke);
  canvas.addEventListener("pointerleave", endStroke);

  wrapEl.querySelectorAll(".doodle-tool-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      activeTool = btn.dataset.tool || "brush";
      wrapEl.querySelectorAll(".doodle-tool-btn").forEach(b => {
        b.classList.toggle("active", b === btn);
        b.classList.toggle("btn-ghost", b !== btn);
      });
    });
  });

  const colorInp = wrapEl.querySelector(".doodle-color-inp");
  colorInp?.addEventListener("input", () => { strokeColor = colorInp.value; });
  wrapEl.querySelectorAll(".doodle-swatch-btn").forEach(sw => {
    sw.addEventListener("click", () => {
      strokeColor = sw.dataset.color || "var(--status-info)";
      if (colorInp) colorInp.value = strokeColor;
    });
  });

  const widthInp = wrapEl.querySelector(".doodle-width-inp");
  const widthVal = wrapEl.querySelector(".doodle-width-val");
  widthInp?.addEventListener("input", () => {
    strokeWidth = Math.max(1, Number(widthInp.value) || 4);
    if (widthVal) widthVal.textContent = `${strokeWidth}px`;
  });

  wrapEl.querySelector(".doodle-undo-btn")?.addEventListener("click", () => {
    const snap = undoStack.pop();
    if (snap) ctx.putImageData(snap, 0, 0);
    if (typeof onDataChange === "function") onDataChange(canvas.toDataURL("image/png"));
  });

  wrapEl.querySelector(".doodle-clear-btn")?.addEventListener("click", () => {
    pushUndo();
    ctx.fillStyle = BG;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (typeof onDataChange === "function") onDataChange(canvas.toDataURL("image/png"));
  });

  wrapEl.querySelector(".doodle-expand-btn")?.addEventListener("click", () => {
    openDoodleEditorModal({
      art,
      client,
      bus,
      roomId,
      scope,
      onUpdated,
      overrideImageUrl: canvas.toDataURL("image/png")
    });
  });

  const saveBtn = wrapEl.querySelector(".doodle-save-btn");
  if (saveBtn && client && art) {
    saveBtn.addEventListener("click", async () => {
      const dataUrl = canvas.toDataURL("image/png");
      const meta = parseArtifactMeta(art.metadata);
      const isRoom = art.owner_type === "room" || (scope === "room" && Boolean(roomId));
      const rId = isRoom ? (art.owner_id || roomId || "") : "";
      const artKind = (art.artifact_kind === "image" || art.artifact_kind === "media") ? art.artifact_kind : "canvas";
      const origTxt = saveBtn.innerHTML;
      saveBtn.disabled = true;
      saveBtn.innerHTML = "⏳ Saving...";
      try {
        const resp = await client.call("room/artifact/save", {
          artifact_id: art.artifact_id || "",
          owner_type: art.owner_type || (isRoom ? "room" : "principal"),
          owner_id: art.owner_id || (isRoom ? rId : client.principalId),
          ...(rId ? { room_id: rId } : {}),
          class_path: art.class_path || (artKind === "canvas" ? "system.canvas" : "system.media"),
          name: art.name || "doodle.png",
          artifact_kind: artKind,
          mime_type: "image/png",
          storage_uri: dataUrl,
          tags: getTagsList(meta.tags).join(", "),
          description: meta.description || "",
          allow_copy: String(meta.allow_copy !== false),
          macro_class_path: meta.macro_class_path || "",
          content: dataUrl,
          metadata: { ...meta, content: dataUrl, type: artKind }
        });
        unwrapClientOrThrow(client, resp);
        if (art.artifact_id) invalidateArtifact(art.artifact_id);
        saveBtn.innerHTML = "✓ Saved!";
        if (typeof onUpdated === "function") await onUpdated();
        bus?.emit("artifacts:updated", rId ? { room_id: rId } : undefined);
        setTimeout(() => { saveBtn.innerHTML = origTxt; saveBtn.disabled = false; }, 1200);
      } catch (err) {
        saveBtn.disabled = false;
        saveBtn.innerHTML = origTxt;
        showPortalToast(err?.message || "Failed saving doodle", true);
      }
    });
  }
  return { getDataUrl: () => canvas.toDataURL("image/png") };
}

function openDoodleEditorModal({ art, client, bus, roomId = "", scope = "room", onUpdated, overrideImageUrl = "" } = {}) {
  if (typeof document === "undefined" || !art) return null;
  const seedUrl = toRenderableMediaUrl(overrideImageUrl || artifactDataUrl(art) || String(art.storage_uri || ""));
  const modal = document.createElement("div");
  modal.className = "modal-backdrop doodle-editor-modal";
  modal.style.display = "flex";
  modal.style.zIndex = "1150";
  modal.innerHTML = `
    <div class="modal" style="width:920px;max-width:95vw;max-height:94vh;display:flex;flex-direction:column;gap:8px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <b style="font-size:0.88rem;">🎨 Doodle Canvas Editor — ${escapeHtml(art.name || "Canvas")}</b>
        <button type="button" class="btn btn-xs btn-ghost doodle-modal-close-btn">✕ Close</button>
      </div>
      ${renderDoodleCanvasHtml(art, { initialDataUrl: seedUrl, showSave: true, showExpand: false, width: 860, height: 500 })}
    </div>
  `;
  modal.querySelector(".doodle-modal-close-btn")?.addEventListener("click", () => modal.remove());
  modal.addEventListener("click", (e) => { if (e.target === modal) modal.remove(); });
  document.body.appendChild(modal);
  attachDoodleCanvasController(modal.querySelector(".doodle-canvas-wrap"), {
    art, client, bus, roomId, scope, initialImageUrl: seedUrl,
    onUpdated: async () => {
      if (typeof onUpdated === "function") await onUpdated();
    }
  });
  return modal;
}

export function mountTableSpreadsheetEditor(hostEl, initialState = {}, { editable = true, showSave = true, onSave = null } = {}) {
  if (!hostEl || typeof document === "undefined") return null;
  const format = String(initialState?.format || hostEl.dataset?.format || "csv").toLowerCase();
  const normHeaders = Array.isArray(initialState?.headers) && initialState.headers.length > 0
    ? initialState.headers.map(h => String(h ?? ""))
    : ["Column 1"];
  const normRows = Array.isArray(initialState?.rows) && initialState.rows.length > 0
    ? initialState.rows.map(r => normHeaders.map((_, ci) => String(r?.[ci] ?? "")))
    : [new Array(normHeaders.length).fill("")];

  const state = { headers: normHeaders, rows: normRows, format };
  let sortDir = "";
  let hdrInputs = [];
  let rowInputs = [];

  const syncFromDom = () => {
    if (hdrInputs.length === state.headers.length) {
      hdrInputs.forEach((inp, ci) => {
        if (inp) state.headers[ci] = String(inp.value ?? "");
      });
    }
    if (rowInputs.length === state.rows.length) {
      rowInputs.forEach((cols, ri) => {
        if (!Array.isArray(state.rows[ri])) state.rows[ri] = new Array(state.headers.length).fill("");
        cols.forEach((inp, ci) => {
          if (inp && ci < state.headers.length) state.rows[ri][ci] = String(inp.value ?? "");
        });
      });
    }
  };

  const getState = () => {
    syncFromDom();
    return {
      format: state.format,
      headers: state.headers.slice(),
      rows: state.rows.map(r => state.headers.map((_, ci) => String(r?.[ci] ?? "")))
    };
  };

  const mkBtn = (cls, label, handleClick) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = cls;
    b.textContent = label;
    if (typeof handleClick === "function" && typeof b.addEventListener === "function") {
      b.addEventListener("click", handleClick);
    }
    return b;
  };

  const rebuildDom = () => {
    hostEl.dataset = hostEl.dataset || {};
    hostEl.dataset.format = state.format;
    hostEl.dataset.sortDir = sortDir;

    const toolbar = document.createElement("div");
    toolbar.style.cssText = "display:flex;flex-wrap:wrap;gap:5px;align-items:center;";

    const badge = document.createElement("span");
    badge.className = "tbl-dim-badge";
    badge.style.cssText = "font-size:0.68rem;font-family:monospace;color:var(--status-info);padding:2px 6px;background:var(--status-info-bg);border-radius:4px;";
    badge.textContent = `${state.format.toUpperCase()} • ${state.rows.length}×${state.headers.length}`;
    toolbar.appendChild(badge);

    if (editable) {
      toolbar.appendChild(mkBtn("btn btn-xs btn-ghost tbl-add-row-btn", "+ Row", () => {
        syncFromDom();
        state.rows.push(new Array(state.headers.length).fill(""));
        rebuildDom();
      }));
      toolbar.appendChild(mkBtn("btn btn-xs btn-ghost tbl-add-col-btn", "+ Column", () => {
        syncFromDom();
        state.headers.push(`Column ${state.headers.length + 1}`);
        state.rows.forEach(r => r.push(""));
        rebuildDom();
      }));
      const delRowBtn = mkBtn("btn btn-xs btn-ghost tbl-del-row-btn", "- Row", () => {
        syncFromDom();
        if (state.rows.length > 1) {
          state.rows.pop();
          rebuildDom();
        }
      });
      if (state.rows.length <= 1) delRowBtn.disabled = true;
      toolbar.appendChild(delRowBtn);

      const delColBtn = mkBtn("btn btn-xs btn-ghost tbl-del-col-btn", "- Col", () => {
        syncFromDom();
        if (state.headers.length > 1) {
          state.headers.pop();
          state.rows.forEach(r => { r.length = state.headers.length; });
          rebuildDom();
        }
      });
      if (state.headers.length <= 1) delColBtn.disabled = true;
      toolbar.appendChild(delColBtn);
    }

    const spacer = document.createElement("span");
    spacer.style.flex = "1";
    toolbar.appendChild(spacer);

    if (showSave && editable) {
      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn btn-xs tbl-save-btn";
      saveBtn.style.cssText = "display:inline-flex;align-items:center;gap:4px;background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);";
      const ico = typeof createSvgIcon === "function" ? createSvgIcon("save", { size: 12 }) : null;
      if (ico) saveBtn.appendChild(ico);
      const lblSpan = document.createElement("span");
      lblSpan.textContent = "Save Table";
      saveBtn.appendChild(lblSpan);
      if (typeof saveBtn.addEventListener === "function") {
        saveBtn.addEventListener("click", () => {
          const snapshot = getState();
          if (typeof onSave === "function") onSave(snapshot, serializeTableData(snapshot), saveBtn);
        });
      }
      toolbar.appendChild(saveBtn);
    }

    const scroller = document.createElement("div");
    scroller.style.cssText = "max-height:280px;overflow:auto;border:1px solid var(--border);border-radius:4px;background:var(--bg-code);";

    const table = document.createElement("table");
    table.className = "artifact-spreadsheet-table";
    table.style.cssText = "width:100%;border-collapse:collapse;";

    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    const cornerTh = document.createElement("th");
    cornerTh.style.cssText = "border:1px solid var(--border);padding:2px 5px;color:var(--muted);font-size:0.66rem;background:var(--bg-code);width:28px;";
    cornerTh.textContent = "#";
    htr.appendChild(cornerTh);

    hdrInputs = [];
    state.headers.forEach((hText, ci) => {
      const th = document.createElement("th");
      th.style.cssText = "background:var(--accent-soft);border:1px solid var(--border);padding:3px 4px;min-width:92px;";
      const hWrap = document.createElement("div");
      hWrap.style.cssText = "display:flex;align-items:center;gap:3px;";
      const inp = document.createElement("input");
      inp.type = "text";
      inp.className = "tbl-hdr-inp";
      inp.dataset = inp.dataset || {};
      inp.dataset.colIdx = String(ci);
      inp.value = String(hText ?? "");
      if (!editable) inp.readOnly = true;
      inp.style.cssText = "width:100%;background:transparent;border:none;color:var(--accent-text);font-weight:700;font-size:0.73rem;outline:none;";
      if (typeof inp.addEventListener === "function") {
        inp.addEventListener("input", () => { state.headers[ci] = inp.value; });
      }
      hdrInputs.push(inp);
      hWrap.appendChild(inp);

      const sortBtn = mkBtn("btn btn-xs btn-ghost tbl-sort-btn", "↕", () => {
        syncFromDom();
        const asc = sortDir !== `asc_${ci}`;
        state.rows.sort((a, b) => {
          const av = String(a[ci] ?? "");
          const bv = String(b[ci] ?? "");
          const an = Number(av);
          const bn = Number(bv);
          if (av !== "" && bv !== "" && !Number.isNaN(an) && !Number.isNaN(bn)) {
            return asc ? an - bn : bn - an;
          }
          return asc ? av.localeCompare(bv) : bv.localeCompare(av);
        });
        sortDir = asc ? `asc_${ci}` : `desc_${ci}`;
        rebuildDom();
      });
      sortBtn.dataset = sortBtn.dataset || {};
      sortBtn.dataset.colIdx = String(ci);
      sortBtn.title = "Sort column";
      sortBtn.style.cssText = "padding:0 3px;font-size:0.65rem;";
      hWrap.appendChild(sortBtn);

      th.appendChild(hWrap);
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    rowInputs = [];
    state.rows.forEach((r, ri) => {
      const tr = document.createElement("tr");
      const numTd = document.createElement("td");
      numTd.style.cssText = "border:1px solid var(--border);padding:2px 5px;color:var(--muted);font-family:monospace;font-size:0.67rem;text-align:right;background:var(--bg-code);";
      numTd.textContent = String(ri + 1);
      tr.appendChild(numTd);

      const rInps = [];
      state.headers.forEach((_, ci) => {
        const td = document.createElement("td");
        td.style.cssText = "border:1px solid var(--border);padding:2px;";
        const inp = document.createElement("input");
        inp.type = "text";
        inp.className = "tbl-cell-inp";
        inp.dataset = inp.dataset || {};
        inp.dataset.r = String(ri);
        inp.dataset.c = String(ci);
        inp.value = String(r?.[ci] ?? "");
        if (!editable) inp.readOnly = true;
        inp.style.cssText = "width:100%;background:transparent;border:none;color:var(--text);font-size:0.74rem;padding:2px 4px;outline:none;";
        if (typeof inp.addEventListener === "function") {
          inp.addEventListener("input", () => {
            if (!Array.isArray(state.rows[ri])) state.rows[ri] = new Array(state.headers.length).fill("");
            state.rows[ri][ci] = inp.value;
          });
        }
        rInps.push(inp);
        td.appendChild(inp);
        tr.appendChild(td);
      });
      rowInputs.push(rInps);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroller.appendChild(table);

    if (typeof hostEl.replaceChildren === "function") {
      hostEl.replaceChildren(toolbar, scroller);
    } else if (typeof hostEl.appendChild === "function") {
      hostEl.children = [];
      hostEl.appendChild(toolbar);
      hostEl.appendChild(scroller);
    } else {
      hostEl.children = [toolbar, scroller];
    }
  };

  rebuildDom();
  const ctrl = {
    getState,
    serialize: () => serializeTableData(getState()),
    destroy: () => {}
  };
  hostEl._tableEditorCtrl = ctrl;
  return ctrl;
}

function renderTableSpreadsheetHtml(art, { editable = true, showSave = true } = {}) {
  const meta = parseArtifactMeta(art?.metadata);
  const parsed = parseTableData(meta.content ?? "", art?.mime_type, art?.name);
  const hdrs = parsed.headers;
  const rows = parsed.rows;
  const thCells = hdrs.map((h, ci) => `
    <th style="background:var(--accent-soft);border:1px solid var(--border);padding:3px 4px;min-width:92px;">
      <div style="display:flex;align-items:center;gap:3px;">
        <input type="text" class="tbl-hdr-inp" data-col-idx="${ci}" value="${escapeHtml(h)}" ${editable ? "" : "readonly"} style="width:100%;background:transparent;border:none;color:var(--accent-text);font-weight:700;font-size:0.73rem;outline:none;" />
        <button type="button" class="btn btn-xs btn-ghost tbl-sort-btn" data-col-idx="${ci}" title="Sort column" style="padding:0 3px;font-size:0.65rem;">↕</button>
      </div>
    </th>
  `).join("");
  const bodyRows = rows.map((r, ri) => `
    <tr>
      <td style="border:1px solid var(--border);padding:2px 5px;color:var(--muted);font-family:monospace;font-size:0.67rem;text-align:right;background:var(--bg-code);">${ri + 1}</td>
      ${hdrs.map((_, ci) => `
        <td style="border:1px solid var(--border);padding:2px;">
          <input type="text" class="tbl-cell-inp" data-r="${ri}" data-c="${ci}" value="${escapeHtml(r[ci] ?? "")}" ${editable ? "" : "readonly"} style="width:100%;background:transparent;border:none;color:var(--text);font-size:0.74rem;padding:2px 4px;outline:none;" />
        </td>
      `).join("")}
    </tr>
  `).join("");

  return `
    <div class="table-editor-wrap" data-art-id="${escapeHtml(art?.artifact_id || "")}" data-format="${escapeHtml(parsed.format)}" style="display:flex;flex-direction:column;gap:6px;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;">
      <div style="display:flex;flex-wrap:wrap;gap:5px;align-items:center;">
        <span style="font-size:0.68rem;font-family:monospace;color:var(--status-info);padding:2px 6px;background:var(--status-info-bg);border-radius:4px;">${escapeHtml(parsed.format.toUpperCase())} • ${rows.length}×${hdrs.length}</span>
        ${editable ? `
          <button type="button" class="btn btn-xs btn-ghost tbl-add-row-btn">+ Row</button>
          <button type="button" class="btn btn-xs btn-ghost tbl-add-col-btn">+ Column</button>
          <button type="button" class="btn btn-xs btn-ghost tbl-del-row-btn">- Row</button>
          <button type="button" class="btn btn-xs btn-ghost tbl-del-col-btn">- Col</button>
        ` : ""}
        <span style="flex:1;"></span>
        ${showSave && editable ? `<button type="button" class="btn btn-xs tbl-save-btn" style="background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);">💾 Save Table</button>` : ""}
      </div>
      <div style="max-height:280px;overflow:auto;border:1px solid var(--border);border-radius:4px;background:var(--bg-code);">
        <table class="artifact-spreadsheet-table" style="width:100%;border-collapse:collapse;">
          <thead><tr><th style="border:1px solid var(--border);padding:2px 5px;color:var(--muted);font-size:0.66rem;background:var(--bg-code);width:28px;">#</th>${thCells}</tr></thead>
          <tbody>${bodyRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

export function renderArtifactBodyPreview(art, contract = null) {
  if (!art) return "";
  const resolved = contract || resolveArtifactContract(art, []);
  const meta = parseArtifactMeta(art.metadata);
  const viewer = String(resolved?.viewer || inferViewerFromArtifact(art)).toLowerCase();
  if (isFeedSubscriptionArtifact(art, resolved)) {
    return `<div class="feed-sub-preview-host" data-art-id="${escapeHtml(art.artifact_id || "")}"></div>`;
  }
  if (isScheduledTaskArtifact(art, resolved)) {
    return `<div class="sched-task-preview-host" data-art-id="${escapeHtml(art.artifact_id || "")}"></div>`;
  }

  const isGameserver =
    art?.artifact_kind === "gameserver" ||
    meta.type === "gameserver" ||
    String(art?.class_path || "").startsWith("gameserver.") ||
    String(art?.class_path || "").startsWith("artifact.room.gameserver");

  if (viewer === "container" || isGameserver) {
    if (isGameserver) {
      const { merged: gs, gameSlug, engine: resolvedEngine, roomId: gsRoomId } = extractGameServerFields(art);
      const serverName = gs.server_name || gs.title || art?.name || "Game Server";
      const engine = resolvedEngine || "";
      const slug = gameSlug || "";
      const port = gs.server_port || "";
      const host = gs.server_ip || gs.host || (typeof window !== "undefined" && window.location?.hostname) || "localhost";
      const joinAddress = gs.join_address || (port ? `${host}:${port}` : host);
      const containerName = gs.container_name || "—";
      const status = String(gs.status || "connected").toLowerCase();
      const isOnline = status === "connected" || status === "running" || status === "online";
      const players = Array.isArray(gs.players) ? gs.players : (Array.isArray(gs.active_players) ? gs.active_players : []);
      const playersText = players.length ? players.map(p => escapeHtml(String(p))).join(", ") : "None online";
      const broadcastEvents = gs.broadcast_events === true || String(gs.broadcast_events || "").toLowerCase() === "true";
      const cardClassPath = art.class_path || "gameserver.game";
      const cardArtName = art.name || gs.title || "Game Server";
      const cardOwnerId = gsRoomId || art.owner_id || gs.room_id || "";
      return `
        <div class="gs-card-container" data-art-id="${escapeHtml(art.artifact_id || '')}" data-class-path="${escapeHtml(cardClassPath)}" data-engine="${escapeHtml(engine)}" data-slug="${escapeHtml(slug)}" data-art-name="${escapeHtml(cardArtName)}" data-owner-id="${escapeHtml(cardOwnerId)}" style="display:grid;grid-template-columns:110px 1fr;gap:5px 10px;padding:9px 10px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;font-size:0.74rem;align-items:center;">
          <span style="color:var(--muted);">Server Name:</span>
          <div style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;">
            <b class="gs-server-name-label" style="color:var(--text);font-family:monospace;">${escapeHtml(String(serverName))}</b>
            <button type="button" class="btn btn-xs btn-ghost gs-edit-name-btn" data-art-id="${escapeHtml(art.artifact_id || '')}" data-slug="${escapeHtml(slug)}" title="Edit server name & port" style="padding:1px 6px;font-size:0.68rem;line-height:1.2;">✏️</button>
          </div>
          <div class="gs-edit-name-row" style="display:none;grid-column:1 / -1;margin-bottom:4px;background:var(--bg-hover);padding:8px;border-radius:4px;border:1px dashed var(--border);">
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              <input type="text" class="gs-server-name-input" value="${escapeHtml(String(serverName))}" placeholder="Server display name" style="flex:2;min-width:140px;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:4px 6px;border-radius:4px;font-size:0.75rem;" />
              <input type="number" min="1024" max="65535" class="gs-server-port-input" value="${escapeHtml(String(port))}" placeholder="Port" style="width:92px;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:4px 6px;border-radius:4px;font-size:0.75rem;font-family:monospace;" />
              <button type="button" class="btn btn-xs gs-save-name-btn" data-art-id="${escapeHtml(art.artifact_id || '')}" data-slug="${escapeHtml(slug)}" style="padding:3px 9px;font-size:0.72rem;">Save Config</button>
              <button type="button" class="btn btn-xs btn-ghost gs-cancel-name-btn" style="padding:3px 7px;font-size:0.72rem;">Cancel</button>
            </div>
            <div style="font-size:0.66rem;color:var(--muted);margin-top:4px;">* Server name and port changes will take effect on next server restart.</div>
          </div>
          <span style="color:var(--muted);">Game / Engine:</span>
          <span style="font-family:monospace;color:var(--status-info);">${escapeHtml(String(engine))}${slug ? ` (${escapeHtml(String(slug))})` : ""}</span>
          <span style="color:var(--muted);">Join Address:</span>
          <span style="display:inline-flex;align-items:center;gap:6px;">
            <code style="color:var(--status-success);font-weight:700;background:var(--status-success-bg);padding:2px 6px;border-radius:4px;border:1px solid var(--status-success-bg);">${escapeHtml(String(joinAddress))}</code>
            <button type="button" class="btn btn-xs btn-ghost gs-copy-join-btn" data-clipboard="${escapeHtml(String(joinAddress))}" title="Copy join address" style="padding:1px 6px;font-size:0.68rem;line-height:1.2;">📋 Copy</button>
          </span>
          <span style="color:var(--muted);">Server Port:</span>
          <span class="gs-server-port-label" style="font-family:monospace;color:var(--status-warn);">${port ? `UDP/TCP ${escapeHtml(String(port))}` : "Dynamic"}</span>
          <span style="color:var(--muted);">Container:</span>
          <span style="font-family:monospace;color:var(--muted);font-size:0.69rem;">${escapeHtml(String(containerName))}</span>
          <span style="color:var(--muted);">Status:</span>
          <span><span class="status-pill ${isOnline ? "ok" : ""}" style="font-size:0.64rem;padding:1px 6px;">${escapeHtml(status.toUpperCase())}</span></span>
          <span style="color:var(--muted);">Active Players (${players.length}):</span>
          <span style="font-family:monospace;color:${players.length ? "var(--status-success)" : "var(--muted)"};">${playersText}</span>
          <span style="color:var(--muted);">Chat Alerts:</span>
          <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:0.72rem;color:var(--text);margin:0;">
            <input type="checkbox" class="gs-broadcast-toggle" data-art-id="${escapeHtml(art.artifact_id || '')}" data-slug="${escapeHtml(slug)}" ${broadcastEvents ? "checked" : ""} style="cursor:pointer;" />
            <span>Broadcast game events to chat</span>
          </label>
        </div>
      `;
    }
    const status = String(meta.status || "active").toLowerCase();
    const endpoint = String(meta.join_address || meta.endpoint || meta.url || "");
    return `
      <div class="container-artifact-card" style="display:grid;grid-template-columns:110px 1fr;gap:5px 10px;padding:9px 10px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;font-size:0.74rem;">
        <span style="color:var(--muted);">Service:</span><b>${escapeHtml(art.name || "Container")}</b>
        <span style="color:var(--muted);">Status:</span><span><span class="status-pill ok" style="font-size:0.64rem;padding:1px 6px;">${escapeHtml(status.toUpperCase())}</span></span>
        ${endpoint ? `<span style="color:var(--muted);">Endpoint:</span><code>${escapeHtml(endpoint)}</code>` : ""}
      </div>
    `;
  }

  if (viewer === "workflow") {
    const macroCp = String(meta.macro_class_path || meta.workflow || "");
    const slashCmd = macroCp ? `/${macroCp}` : "";
    return `
      <div class="wf-artifact-card" style="display:flex;flex-direction:column;gap:6px;padding:9px 10px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;font-size:0.74rem;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <span>⚡ <b>${escapeHtml(art.name || macroCp || "Shared Workflow")}</b></span>
          ${slashCmd ? `<span style="display:inline-flex;align-items:center;gap:5px;"><code style="color:var(--accent-text);background:var(--accent-soft);padding:2px 6px;border-radius:4px;">${escapeHtml(slashCmd)}</code><button type="button" class="btn btn-xs btn-ghost wf-copy-btn" data-clipboard="${escapeHtml(slashCmd)}" style="padding:1px 6px;font-size:0.68rem;">📋 Copy</button></span>` : ""}
        </div>
        ${meta.description ? `<div style="color:var(--muted);font-size:0.72rem;">${escapeHtml(meta.description)}</div>` : ""}
      </div>
    `;
  }

  if (viewer === "canvas") {
    const initUrl = toRenderableMediaUrl(artifactDataUrl(art) || (String(meta.content || "").startsWith("data:image/") ? String(meta.content) : ""));
    return renderDoodleCanvasHtml(art, { initialDataUrl: initUrl, showSave: resolved?.editable !== false, showExpand: true });
  }

  if (viewer === "table") {
    return renderTableSpreadsheetHtml(art, { editable: resolved?.editable !== false, showSave: true });
  }

  const dataUrl = artifactDataUrl(art);
  const rawMediaUri = dataUrl || String(art.storage_uri || "");
  if (viewer === "media" || dataUrl) {
    const mime = String(art.mime_type || "").toLowerCase();
    const renderUrl = cachedRenderableMediaUrl(art, rawMediaUri);
    if (!renderUrl) {
      return `
        <div style="display:flex;align-items:center;gap:8px;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.75rem;color:var(--muted);">
          <span>🚫 Blocked unsafe or unsupported media URI (${escapeHtml(art.mime_type || "unknown")})</span>
        </div>
      `;
    }
    if (mime.startsWith("image/") || dataUrl.startsWith("data:image/")) {
      return `
        <div class="media-viewer-wrap" style="display:flex;flex-direction:column;gap:6px;align-items:flex-start;">
          <img src="${escapeHtml(renderUrl)}" alt="${escapeHtml(art.name)}" data-lightbox-art-id="${escapeHtml(art.artifact_id || "")}" title="Click to expand fullscreen" style="max-width:100%;max-height:240px;border-radius:6px;border:1px solid var(--border);object-fit:contain;background:var(--bg-code);cursor:zoom-in;" />
          <div style="display:flex;gap:6px;align-items:center;">
            <a href="${escapeHtml(renderUrl)}" download="${escapeHtml(art.name)}" class="btn btn-xs btn-ghost" style="text-decoration:none;">⬇ Download</a>
          </div>
        </div>
      `;
    }
    if (mime.startsWith("video/") || dataUrl.startsWith("data:video/")) {
      return `
        <div class="media-viewer-wrap" style="display:flex;flex-direction:column;gap:6px;align-items:flex-start;">
          <video controls src="${escapeHtml(renderUrl)}" style="max-width:100%;max-height:240px;border-radius:6px;border:1px solid var(--border);background:#000;"></video>
          <a href="${escapeHtml(renderUrl)}" download="${escapeHtml(art.name)}" class="btn btn-xs btn-ghost" style="text-decoration:none;">⬇ Download</a>
        </div>
      `;
    }
    if (mime.startsWith("audio/") || dataUrl.startsWith("data:audio/")) {
      return `
        <div class="media-viewer-wrap" style="display:flex;flex-direction:column;gap:6px;align-items:flex-start;">
          <audio controls src="${escapeHtml(renderUrl)}" style="width:100%;"></audio>
          <a href="${escapeHtml(renderUrl)}" download="${escapeHtml(art.name)}" class="btn btn-xs btn-ghost" style="text-decoration:none;">⬇ Download</a>
        </div>
      `;
    }
    return `
      <div style="display:flex;align-items:center;gap:8px;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.75rem;">
        <span>📎 Binary file (${escapeHtml(art.mime_type || "application/octet-stream")})</span>
        <a href="${escapeHtml(renderUrl)}" download="${escapeHtml(art.name)}" class="btn btn-sm btn-ghost" style="text-decoration:none;">⬇ Download</a>
      </div>
    `;
  }

  const rawBody = String(meta.content || "");
  const nameLower = String(art.name || "").toLowerCase();
  const ext = nameLower.includes(".") ? nameLower.split(".").pop() : "";
  const syntax = String(meta.syntax || (ext === "md" || ext === "markdown" ? "markdown" : (ext || "text"))).toLowerCase();
  const isMd = syntax === "markdown" || ext === "md" || ext === "markdown";
  const bodyBlock = rawBody
    ? (isMd
      ? `<div class="doc-md-preview" style="padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.76rem;max-height:210px;overflow:auto;line-height:1.45;">${renderLightweightMarkdownHtml(rawBody)}</div>`
      : `<pre style="margin:0;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.75rem;max-height:190px;overflow:auto;white-space:pre-wrap;">${escapeHtml(rawBody)}</pre>`)
    : `<pre style="margin:0;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.75rem;color:var(--muted);">(Empty content)</pre>`;
  return `
    <div class="doc-viewer-wrap" style="display:flex;flex-direction:column;gap:4px;">
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span style="font-size:0.66rem;font-family:monospace;color:var(--muted);">${escapeHtml(syntax.toUpperCase())}</span>
        ${rawBody ? `<button type="button" class="btn btn-xs btn-ghost doc-copy-btn" data-clipboard="${escapeHtml(rawBody)}" style="padding:1px 6px;font-size:0.67rem;">📋 Copy</button>` : ""}
      </div>
      ${bodyBlock}
    </div>
  `;
}

export function renderScheduledTaskPreviewNode(art) {
  if (!art || typeof document === "undefined") return null;
  const meta = parseArtifactMeta(art.metadata);
  const status = String(meta.status || "active").toLowerCase();
  const statusColors = {
    active: { bg: "var(--status-success-bg)", fg: "var(--status-success)", border: "var(--status-success-border)", label: "ACTIVE" },
    paused: { bg: "var(--status-warn-bg)", fg: "var(--status-warn)", border: "var(--status-warn-border)", label: "PAUSED" },
    completed: { bg: "var(--status-info-bg)", fg: "var(--status-info)", border: "var(--status-info-border)", label: "COMPLETED" },
    failed: { bg: "var(--status-danger-bg)", fg: "var(--status-danger)", border: "var(--status-danger-border)", label: "FAILED" }
  };
  const stStyle = statusColors[status] || statusColors.active;

  const card = domEl("div", {
    className: "sched-task-preview-card",
    style: "padding:10px;background:var(--bg-code);border:1px solid var(--status-info-border);border-radius:6px;display:flex;flex-direction:column;gap:8px;"
  });

  const hdr = domEl("div", {
    style: "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;"
  });
  const titleWrap = domEl("div", {
    style: "display:flex;align-items:center;gap:6px;min-width:0;"
  });
  const clkIco = createSvgIcon("clock", { size: 15 }); if (clkIco) titleWrap.appendChild(clkIco);
  titleWrap.appendChild(domEl("b", { style: "font-size:0.8rem;color:var(--text);" }, art.name || meta.task_id || "Scheduled Task"));
  if (meta.task_id) {
    titleWrap.appendChild(domEl("span", {
      style: "font-size:0.65rem;font-family:monospace;padding:1px 6px;border-radius:4px;background:var(--bg-subtle);color:var(--text-secondary);"
    }, String(meta.task_id)));
  }
  hdr.appendChild(titleWrap);
  hdr.appendChild(domEl("span", {
    className: "status-pill",
    style: `font-size:0.64rem;padding:2px 8px;border-radius:999px;font-weight:700;background:${stStyle.bg};color:${stStyle.fg};border:1px solid ${stStyle.border};`
  }, stStyle.label));
  card.appendChild(hdr);

  const grid = domEl("div", {
    style: "display:grid;grid-template-columns:130px 1fr;gap:4px 10px;font-size:0.72rem;align-items:baseline;"
  });
  const addRow = (label, valueText, isMono = false) => {
    grid.appendChild(domEl("div", { style: "color:var(--muted);font-weight:600;" }, label));
    grid.appendChild(domEl("div", {
      style: isMono ? "font-family:monospace;color:var(--text-secondary);overflow-wrap:anywhere;" : "color:var(--text);overflow-wrap:anywhere;"
    }, String(valueText || "—")));
  };

  const schedKind = String(meta.schedule_kind || "once").toLowerCase();
  addRow("Workflow", meta.workflow_class_path || "—", true);
  addRow("Schedule", schedKind === "cron" ? `Cron: ${meta.cron_expression || "—"}` : `Once: ${meta.run_at || "—"}`, true);
  addRow("Timezone", meta.timezone || "UTC", true);
  addRow("Next Run", meta.next_run_at || "None", true);
  addRow("Last Run", meta.last_run_at ? `${meta.last_run_at} (${meta.last_status || "ok"})` : "Never", true);
  if (meta.last_run_id) addRow("Last Run ID", meta.last_run_id, true);
  const maxRuns = (meta.max_runs !== undefined && meta.max_runs !== null) ? ` / ${meta.max_runs}` : "";
  addRow("Run Count", `${Number(meta.run_count || 0)}${maxRuns}`, true);
  addRow("Owner", meta.owner_principal_id || art.created_by || "—", true);
  card.appendChild(grid);

  if (meta.last_error) {
    card.appendChild(domEl("div", {
      style: "padding:6px 8px;border-radius:4px;font-size:0.7rem;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);overflow-wrap:anywhere;"
    }, `Last Error: ${String(meta.last_error)}`));
  }

  const ctxObj = (meta.context_json && typeof meta.context_json === "object") ? meta.context_json : null;
  if (ctxObj && Object.keys(ctxObj).length > 0) {
    card.appendChild(domEl("div", { style: "font-size:0.68rem;color:var(--muted);font-weight:600;" }, "Context Payload"));
    card.appendChild(domEl("pre", {
      style: "margin:0;padding:6px 8px;border-radius:4px;background:var(--bg-code);border:1px solid var(--border);font-size:0.68rem;color:var(--status-info);max-height:110px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;"
    }, JSON.stringify(ctxObj, null, 2)));
  }

  return card;
}

export function renderFeedSubscriptionPreviewNode(art) {
  if (!art || typeof document === "undefined") return null;
  const meta = parseArtifactMeta(art.metadata);
  let parsedContent = {};
  if (typeof meta.content === "string" && meta.content.trim().startsWith("{")) {
    try {
      const obj = JSON.parse(meta.content);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) parsedContent = obj;
    } catch (_) {}
  }
  const data = { ...parsedContent, ...meta };
  const rawUri = String(art.storage_uri || "").trim();
  const feedChannel =
    String(data.feed_channel || "").trim() ||
    (rawUri.startsWith("feed://") ? rawUri.slice("feed://".length) : "—");
  const sourceDomain = String(data.source_domain || "").trim();
  const feedClassPath = String(data.feed_class_path || "").trim();
  const rawStatus = String(data.status || "active").trim().toLowerCase();
  const isActive =
    rawStatus === "active" ||
    rawStatus === "running" ||
    rawStatus === "connected" ||
    rawStatus === "online";
  const statusLabel = isActive ? "ACTIVE" : "PAUSED";
  const description = String(data.description || "").trim();
  const rawFilters = parseArtifactMeta(data.filters);
  const filterEntries = Object.entries(rawFilters).filter(
    ([, v]) => v !== undefined && v !== null && v !== "" && !(Array.isArray(v) && v.length === 0)
  );
  const associatedSkills = Array.isArray(data.associated_skills)
    ? data.associated_skills.map(s => String(s || "").trim()).filter(Boolean)
    : [];

  const card = domEl("div", {
    className: "feed-sub-preview-card",
    style: "display:flex;flex-direction:column;gap:8px;padding:10px 12px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;font-size:0.74rem;"
  });

  const headerRow = domEl("div", {
    style: "display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;"
  });
  headerRow.appendChild(
    domEl("span", {
      style: "font-weight:700;color:var(--text);display:inline-flex;align-items:center;gap:5px;white-space:nowrap;"
    }, "📡 Feed Subscription")
  );
  headerRow.appendChild(
    domEl("span", {
      className: "tag-pill",
      style: "font-size:0.62rem;padding:1px 6px;background:var(--accent-soft);color:var(--accent-text);white-space: nowrap; flex-shrink: 0; display: inline-flex; align-items: center; gap: 4px;"
    }, "📡 FEED")
  );
  card.appendChild(headerRow);

  if (description) {
    card.appendChild(
      domEl("div", {
        className: "feed-sub-description",
        style: "color:var(--muted);font-size:0.71rem;line-height:1.4;"
      }, description)
    );
  }

  const grid = domEl("div", {
    className: "feed-sub-details-grid",
    style: "display:grid;grid-template-columns:130px 1fr;gap:6px 10px;align-items:start;"
  });

  grid.appendChild(domEl("span", { style: "color:var(--muted);" }, "Channel:"));
  const chValWrap = domEl("div");
  chValWrap.appendChild(
    domEl("code", {
      className: "feed-sub-channel",
      style: "color:var(--accent-text);background:var(--accent-soft);padding:2px 6px;border-radius:4px;font-family:monospace;word-break:break-all;"
    }, feedChannel)
  );
  grid.appendChild(chValWrap);

  grid.appendChild(domEl("span", { style: "color:var(--muted);" }, "Source / Feed Node:"));
  const srcValWrap = domEl("div", {
    className: "feed-sub-source",
    style: "display:flex;flex-wrap:wrap;align-items:center;gap:5px;"
  });
  if (sourceDomain) {
    srcValWrap.appendChild(
      domEl("span", {
        className: "tag-pill feed-sub-domain",
        style: "font-size:0.68rem;padding:1px 6px;font-family:monospace;white-space:nowrap;"
      }, sourceDomain)
    );
  }
  if (sourceDomain && feedClassPath) {
    srcValWrap.appendChild(domEl("span", { style: "color:var(--muted);" }, "/"));
  }
  if (feedClassPath) {
    srcValWrap.appendChild(
      domEl("code", {
        className: "feed-sub-class-path",
        style: "font-family:monospace;color:var(--status-info);font-size:0.71rem;word-break:break-all;"
      }, feedClassPath)
    );
  }
  if (!sourceDomain && !feedClassPath) {
    srcValWrap.appendChild(domEl("span", { style: "color:var(--muted);" }, "—"));
  }
  grid.appendChild(srcValWrap);

  grid.appendChild(domEl("span", { style: "color:var(--muted);" }, "Status:"));
  const statusValWrap = domEl("div");
  statusValWrap.appendChild(
    domEl("span", {
      className: isActive ? "status-pill ok feed-sub-status" : "status-pill feed-sub-status",
      style: `font-size:0.64rem;padding:1px 7px;white-space: nowrap; flex-shrink: 0;${isActive ? "" : "opacity:0.75;"}`
    }, statusLabel)
  );
  grid.appendChild(statusValWrap);

  grid.appendChild(domEl("span", { style: "color:var(--muted);" }, "Per-Room Filters:"));
  const filtersValWrap = domEl("div", {
    className: "feed-sub-filters",
    style: "display:flex;flex-wrap:wrap;gap:5px;align-items:center;"
  });
  if (filterEntries.length === 0) {
    filtersValWrap.appendChild(
      domEl("span", {
        className: "feed-sub-filters-empty",
        style: "color:var(--muted);font-style:italic;"
      }, "None (receives all events on this feed)")
    );
  } else {
    for (const [key, val] of filterEntries) {
      let formattedVal;
      if (Array.isArray(val)) {
        formattedVal = val.map(x => String(x)).join(", ");
      } else if (typeof val === "object") {
        formattedVal = JSON.stringify(val);
      } else if (String(key).startsWith("min_")) {
        formattedVal = `>= ${String(val)}`;
      } else {
        formattedVal = String(val);
      }
      filtersValWrap.appendChild(
        domEl("span", {
          className: "tag-pill feed-sub-filter-pill",
          "data-filter-key": key,
          style: "display:inline-flex;align-items:center;gap:4px;white-space:nowrap;font-family:monospace;font-size:0.69rem;padding:2px 7px;background:var(--bg-subtle);border:1px solid var(--border);color:var(--text);"
        }, `${key}: ${formattedVal}`)
      );
    }
  }
  grid.appendChild(filtersValWrap);

  if (associatedSkills.length > 0) {
    grid.appendChild(domEl("span", { style: "color:var(--muted);" }, "Associated Skills:"));
    const skillsValWrap = domEl("div", {
      className: "feed-sub-skills",
      style: "display:flex;flex-wrap:wrap;gap:5px;align-items:center;"
    });
    for (const skill of associatedSkills) {
      skillsValWrap.appendChild(
        domEl("span", {
          className: "tag-pill feed-sub-skill-pill",
          style: "font-family:monospace;font-size:0.69rem;padding:2px 7px;background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);white-space:nowrap;"
        }, skill)
      );
    }
    grid.appendChild(skillsValWrap);
  }

  card.appendChild(grid);
  return card;
}

function attachFunctionalViewerHandlers(container, { art, contract, client, bus, roomId = "", scope = "room", onUpdated } = {}) {
  if (!container || !art) return;

  if (isFeedSubscriptionArtifact(art, contract)) {
    const feedHost = container.querySelector(".feed-sub-preview-host");
    if (feedHost && typeof feedHost.appendChild === "function") {
      while (feedHost.firstChild) feedHost.removeChild(feedHost.firstChild);
      const card = renderFeedSubscriptionPreviewNode(art);
      if (card) feedHost.appendChild(card);
    }
  }
  if (isScheduledTaskArtifact(art, contract)) {
    const schedHost = container.querySelector(".sched-task-preview-host");
    if (schedHost && typeof schedHost.appendChild === "function") {
      while (schedHost.firstChild) schedHost.removeChild(schedHost.firstChild);
      const card = renderScheduledTaskPreviewNode(art);
      if (card) schedHost.appendChild(card);
    }
  }

  container.querySelectorAll("[data-lightbox-art-id]").forEach(el => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      openMediaLightboxModal(art);
    });
  });

  container.querySelectorAll(".doc-copy-btn, .wf-copy-btn").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const text = btn.dataset.clipboard || "";
      if (text && (await copyTextToClipboard(text))) {
        const prev = btn.innerHTML;
        btn.innerHTML = "✓ Copied";
        setTimeout(() => { btn.innerHTML = prev; }, 1200);
      }
    });
  });

  const tblWrap = container.querySelector(".table-editor-wrap");
  if (tblWrap) {
    const meta = parseArtifactMeta(art?.metadata);
    const parsedInit = parseTableData(meta.content ?? "", art?.mime_type, art?.name);
    mountTableSpreadsheetEditor(tblWrap, parsedInit, {
      editable: contract?.editable !== false,
      showSave: true,
      onSave: async (st, serialized, saveTblBtn) => {
        const format = st.format || "csv";
        const isRoom = art.owner_type === "room" || (scope === "room" && Boolean(roomId));
        const rId = isRoom ? (art.owner_id || roomId || "") : "";
        const artKind = art.artifact_kind || "table";
        const setBtnLabel = (txt) => {
          if (!saveTblBtn) return;
          saveTblBtn.textContent = txt;
        };
        const origLabel = saveTblBtn?.textContent || "Save Table";
        if (saveTblBtn) saveTblBtn.disabled = true;
        setBtnLabel("Saving...");
        try {
          const resp = await client.call("room/artifact/save", {
            artifact_id: art.artifact_id || "",
            owner_type: art.owner_type || (isRoom ? "room" : "principal"),
            owner_id: art.owner_id || (isRoom ? rId : client.principalId),
            ...(rId ? { room_id: rId } : {}),
            class_path: art.class_path || "system.table",
            name: art.name || "table.csv",
            artifact_kind: artKind,
            mime_type: art.mime_type || (format === "tsv" ? "text/tab-separated-values" : (format === "json" ? "application/json" : "text/csv")),
            storage_uri: art.storage_uri || "",
            tags: getTagsList(meta.tags).join(", "),
            description: meta.description || "",
            allow_copy: String(meta.allow_copy !== false),
            macro_class_path: meta.macro_class_path || "",
            content: serialized,
            metadata: { ...meta, content: serialized, type: artKind }
          });
          unwrapClientOrThrow(client, resp);
          if (art.artifact_id) invalidateArtifact(art.artifact_id);
          setBtnLabel("Saved!");
          if (typeof onUpdated === "function") await onUpdated();
          bus?.emit("artifacts:updated", rId ? { room_id: rId } : undefined);
          setTimeout(() => {
            if (saveTblBtn) {
              saveTblBtn.disabled = false;
              setBtnLabel(origLabel);
            }
          }, 1200);
        } catch (err) {
          if (saveTblBtn) saveTblBtn.disabled = false;
          setBtnLabel(origLabel);
          showPortalToast(err?.message || "Failed saving table", true);
        }
      }
    });
  }

  const doodleWrap = container.querySelector(".doodle-canvas-wrap");
  if (doodleWrap) {
    attachDoodleCanvasController(doodleWrap, {
      art,
      client,
      bus,
      roomId,
      scope,
      onUpdated
    });
  }
}

async function resolveEngineNode(client, engineSlug, catalogEntities = []) {
  if (!engineSlug) return null;
  if (Array.isArray(catalogEntities) && catalogEntities.length) {
    const local = catalogEntities.find(
      n => n.parent_class_path === "gameserver.engine" && n.enabled !== false && n.data?.engine_slug === engineSlug
    );
    if (local) return local;
  }
  try {
    const resp = await client.call("system/graph/query", { domain: "gameserver", kind: "entity", limit: 50 });
    const res = client.unwrapResult(resp) || {};
    const nodes = Array.isArray(res.nodes) ? res.nodes : (Array.isArray(res.nodes_out) ? res.nodes_out : []);
    return nodes.find(
      n => n.parent_class_path === "gameserver.engine" && n.enabled !== false && n.data?.engine_slug === engineSlug
    ) || null;
  } catch (_) {
    return null;
  }
}

function attachGameServerCardHandlers(container, { client, bus, onUpdated, currentRoomId, catalogEntities = [] }) {
  if (!container) return;

  function resolveGsContext(el, fallbackSlug) {
    const wrap = el?.closest(".gs-card-container") || el?.parentElement;
    const artId = el?.dataset?.artId || wrap?.dataset?.artId || "";
    const roomId = wrap?.dataset?.ownerId || bus.getState("activeRoomId") || currentRoomId;
    const rooms = bus.getState("rooms", []) || [];
    const roomObj = rooms.find(r => r.room_id === roomId) || bus.getState("activeRoom") || {};
    let slug = el?.dataset?.slug || wrap?.dataset?.slug || fallbackSlug || "";
    if (!slug && artId) {
      const m = artId.match(/_gameserver_(.+)$/);
      if (m && m[1]) slug = m[1];
    }
    const manifestArt = (slug && roomObj.artifacts && roomObj.artifacts[`gameserver:${slug}`]) || {};
    const engine = el?.dataset?.engine || wrap?.dataset?.engine || manifestArt.engine || "";
    const classPath = wrap?.dataset?.classPath || manifestArt.class_path || "gameserver.game";
    const prevTitle = wrap?.dataset?.artName || manifestArt.name || manifestArt.title || "Game Server";
    return { wrap, slug, engine, roomId, roomObj, manifestArt, classPath, prevTitle };
  }

  container.querySelectorAll(".gs-card-container, .gs-edit-name-row, .gs-server-name-input, .gs-server-port-input").forEach(el => {
    el.addEventListener("click", (e) => e.stopPropagation());
  });

  container.querySelectorAll(".gs-card-container label").forEach(lbl => {
    lbl.addEventListener("click", (e) => e.stopPropagation());
  });

  container.querySelectorAll(".gs-copy-join-btn").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const text = btn.dataset.clipboard || "";
      if (!text) return;
      try {
        await copyTextToClipboard(text);
        const orig = btn.innerHTML;
        btn.innerHTML = "✓ Copied!";
        btn.style.color = "var(--status-success)";
        setTimeout(() => {
          btn.innerHTML = orig;
          btn.style.color = "";
        }, 1800);
      } catch (_) {
        const orig = btn.innerHTML;
        btn.innerHTML = "Copy failed";
        setTimeout(() => { btn.innerHTML = orig; }, 1600);
      }
    });
  });

  container.querySelectorAll(".gs-edit-name-btn").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const wrap = btn.closest(".gs-card-container") || btn.parentElement?.parentElement;
      const row = wrap?.querySelector(".gs-edit-name-row");
      if (row) {
        row.style.display = row.style.display === "none" ? "block" : "none";
        if (row.style.display !== "none") {
          const inp = row.querySelector(".gs-server-name-input");
          inp?.focus();
          inp?.select();
        }
      }
    });
  });

  container.querySelectorAll(".gs-server-name-input, .gs-server-port-input").forEach(input => {
    input.addEventListener("keydown", (e) => {
      e.stopPropagation();
      const row = input.closest(".gs-edit-name-row");
      if (e.key === "Enter") {
        e.preventDefault();
        row?.querySelector(".gs-save-name-btn")?.click();
      } else if (e.key === "Escape") {
        e.preventDefault();
        row?.querySelector(".gs-cancel-name-btn")?.click();
      }
    });
  });

  container.querySelectorAll(".gs-cancel-name-btn").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const row = btn.closest(".gs-edit-name-row");
      if (row) {
        row.style.display = "none";
        const wrap = btn.closest(".gs-card-container") || row.parentElement;
        const label = wrap?.querySelector(".gs-server-name-label");
        const input = row.querySelector(".gs-server-name-input");
        const portLabel = wrap?.querySelector(".gs-server-port-label");
        const portInput = row.querySelector(".gs-server-port-input");
        if (label && input) input.value = label.textContent.trim();
        if (portInput && portLabel) {
          const m = portLabel.textContent.match(/\d+/);
          portInput.value = m ? m[0] : "";
        }
      }
    });
  });

  container.querySelectorAll(".gs-save-name-btn").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const row = btn.closest(".gs-edit-name-row");
      const input = row?.querySelector(".gs-server-name-input");
      const portInput = row?.querySelector(".gs-server-port-input");
      const newName = (input?.value || "").trim();
      const newPortRaw = (portInput?.value || "").trim();
      if (!newName) {
        uiToast("Server Name cannot be empty.", "error");
        return;
      }
      if (newPortRaw) {
        const portNum = Number(newPortRaw);
        if (!Number.isInteger(portNum) || portNum < 1024 || portNum > 65535) {
          uiToast("Server Port must be an integer between 1024 and 65535.", "error");
          return;
        }
      }
      const artId = btn.dataset.artId || "";
      const { wrap, slug, engine, roomId, roomObj, manifestArt, classPath, prevTitle } = resolveGsContext(btn, btn.dataset.slug);
      if (!roomId || !slug) {
        uiToast("Missing room_id or game_slug on game server artifact.", "error");
        return;
      }

      const toggleEl = wrap?.querySelector(".gs-broadcast-toggle");
      const broadcastEvents = toggleEl ? Boolean(toggleEl.checked) : Boolean(manifestArt.broadcast_events);

      const origText = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = "⏳ Saving...";

      try {
        let cfgWf = manifestArt.config_workflow || "gameserver.instance.configure";
        if (engine) {
          const engNode = await resolveEngineNode(client, engine, catalogEntities);
          if (engNode?.data?.config_workflow) cfgWf = engNode.data.config_workflow;
        }
        const cfgResp = await client.call(cfgWf.replace(/\./g, "/"), {
          room_id: roomId,
          game_slug: slug,
          ...(engine ? { engine } : {}),
          server_name: newName,
          ...(newPortRaw ? { server_port: newPortRaw } : {}),
          broadcast_events: broadcastEvents
        });
        unwrapClientOrThrow(client, cfgResp);

        if (artId) {
          const saveArtResp = await client.call("room/artifact/save", {
            artifact_id: artId,
            owner_type: "room",
            owner_id: roomId,
            room_id: roomId,
            class_path: classPath === "gameserver" || classPath.startsWith("artifact.room.") ? "gameserver.game" : classPath,
            name: prevTitle,
            artifact_kind: "gameserver",
            allow_copy: "false",
            tags: "gameserver",
            metadata: {
              ...manifestArt,
              slug,
              game_slug: slug,
              ...(engine ? { engine } : {}),
              field: `gameserver:${slug}`,
              type: "gameserver",
              server_name: newName,
              ...(newPortRaw ? { server_port: newPortRaw } : {}),
              title: prevTitle,
              broadcast_events: broadcastEvents
            }
          });
          unwrapClientOrThrow(client, saveArtResp);
        }

        const manResp = await client.call("room/manifest/update", {
          room_id: roomId,
          artifact: {
            ...manifestArt,
            room_id: roomId,
            slug,
            game_slug: slug,
            ...(engine ? { engine } : {}),
            field: `gameserver:${slug}`,
            type: "gameserver",
            class_path: "gameserver.game",
            server_name: newName,
            ...(newPortRaw ? { server_port: newPortRaw } : {}),
            title: prevTitle,
            broadcast_events: broadcastEvents
          }
        });
        unwrapClientOrThrow(client, manResp);

        if (roomObj && roomObj.artifacts && roomObj.artifacts[`gameserver:${slug}`]) {
          roomObj.artifacts[`gameserver:${slug}`].server_name = newName;
          if (newPortRaw) roomObj.artifacts[`gameserver:${slug}`].server_port = newPortRaw;
          roomObj.artifacts[`gameserver:${slug}`].broadcast_events = broadcastEvents;
        }

        const label = wrap?.querySelector(".gs-server-name-label");
        if (label) label.textContent = newName;
        const portLabel = wrap?.querySelector(".gs-server-port-label");
        if (portLabel && newPortRaw) portLabel.textContent = `UDP/TCP ${newPortRaw}`;
        if (row) row.style.display = "none";
        btn.innerHTML = origText;
        btn.disabled = false;

        if (typeof onUpdated === "function") await onUpdated();
        bus.emit("artifacts:updated", { room_id: roomId });
        showPortalToast(`Updated ${newName}`);
      } catch (err) {
        btn.disabled = false;
        btn.innerHTML = origText;
        showPortalToast(`Failed saving server config: ${err.message || String(err)}`, true);
      }
    });
  });

  container.querySelectorAll(".gs-broadcast-toggle").forEach(toggle => {
    toggle.addEventListener("click", (e) => e.stopPropagation());
    toggle.addEventListener("change", async (e) => {
      e.stopPropagation();
      const enabled = toggle.checked;
      const { slug, engine, roomId, roomObj } = resolveGsContext(toggle, toggle.dataset.slug);
      if (!roomId || !slug) {
        toggle.checked = !enabled;
        uiToast("Missing room_id or game_slug on game server artifact.", "error");
        return;
      }

      try {
        const resp = await client.call("gameserver/instance/telemetry", {
          room_id: roomId,
          game_slug: slug,
          ...(engine ? { engine } : {}),
          enabled
        });
        unwrapClientOrThrow(client, resp);
        if (roomObj && roomObj.artifacts && roomObj.artifacts[`gameserver:${slug}`]) {
          roomObj.artifacts[`gameserver:${slug}`].broadcast_events = enabled;
        }
        if (typeof onUpdated === "function") await onUpdated();
        bus.emit("artifacts:updated", { room_id: roomId });
      } catch (err) {
        toggle.checked = !enabled;
        console.error("Failed toggling broadcast events:", err);
        showPortalToast(`Failed updating telemetry toggle: ${err.message || String(err)}`, true);
      }
    });
  });
}

// Reusable Tag Pill Input Builder (Typing ',' or Enter turns text into [ #tag × ] pills)
function mountTagPillController(wrapperEl, initialTagsStr = "") {
  let tags = getTagsList(initialTagsStr);

  function renderPills() {
    const pillsHtml = tags.map((t, idx) => `
      <span class="tag-pill">#${escapeHtml(t)} <button type="button" data-idx="${idx}">×</button></span>
    `).join("");
    wrapperEl.innerHTML = `
      ${pillsHtml}
      <input type="text" class="tag-pill-input" placeholder="${tags.length ? "Add tag..." : "Type tag + comma..."}" style="flex:1;min-width:95px;background:transparent;border:none;color:var(--text);font-size:0.76rem;outline:none;padding:2px;" />
    `;
    const input = wrapperEl.querySelector(".tag-pill-input");
    wrapperEl.querySelectorAll("button[data-idx]").forEach(btn => {
      btn.addEventListener("click", () => {
        tags.splice(Number(btn.dataset.idx), 1);
        renderPills();
      });
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "," || e.key === "Enter") {
        e.preventDefault();
        const val = input.value.replace(/,/g, "").trim();
        if (val && !tags.includes(val)) {
          tags.push(val);
          renderPills();
          wrapperEl.querySelector(".tag-pill-input")?.focus();
        } else {
          input.value = "";
        }
      } else if (e.key === "Backspace" && !input.value && tags.length > 0) {
        tags.pop();
        renderPills();
        wrapperEl.querySelector(".tag-pill-input")?.focus();
      }
    });
    input.addEventListener("blur", () => {
      const val = input.value.replace(/,/g, "").trim();
      if (val && !tags.includes(val)) {
        tags.push(val);
        renderPills();
      }
    });
  }

  renderPills();
  return {
    getTagsString: () => tags.join(", "),
    getTagsArray: () => [...tags]
  };
}

function domEl(tag, attrs = {}, text = null) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null) continue;
    if (k === "className") node.className = v;
    else if (k === "style" && typeof v === "string") node.setAttribute("style", v);
    else if (k in node && k !== "list") {
      try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); }
    } else {
      node.setAttribute(k, String(v));
    }
  }
  if (text !== null && text !== undefined) node.textContent = String(text);
  return node;
}

function formatFeedFilterTitle(key) {
  const acronyms = new Set(["us", "uk", "eu", "id", "url", "api", "eo"]);
  return String(key || "")
    .split("_")
    .filter(Boolean)
    .map(w => {
      const lw = w.toLowerCase();
      return acronyms.has(lw) ? lw.toUpperCase() : (lw.charAt(0).toUpperCase() + lw.slice(1));
    })
    .join(" ");
}

export function mountFeedSubscriptionFields({ container, client } = {}) {
  if (!container || typeof document === "undefined") return null;
  while (container.firstChild) container.removeChild(container.firstChild);

  const feedLabel = domEl("label", { style: "display:flex;flex-direction:column;gap:4px;font-size:0.76rem;color:var(--muted);" });
  feedLabel.appendChild(document.createTextNode("Feed Source (room.feed.list_available)"));
  const feedSelect = domEl("select", {
    id: "am-feed-select",
    style: "background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;"
  });
  feedSelect.appendChild(domEl("option", { value: "" }, "Loading available domain feeds..."));
  feedLabel.appendChild(feedSelect);
  container.appendChild(feedLabel);

  const feedDescEl = domEl("div", {
    id: "am-feed-desc",
    style: "font-size:0.72rem;color:var(--muted);background:var(--bg-code);border:1px solid var(--border);border-radius:5px;padding:6px 8px;"
  }, "Fetching discoverable domain feeds...");
  container.appendChild(feedDescEl);

  const filterTitle = domEl("div", { style: "font-size:0.72rem;font-weight:700;color:var(--text-secondary);display:none;" }, "Optional Delivery Filters (leave blank for all events)");
  container.appendChild(filterTitle);

  const filtersBody = domEl("div", {
    id: "am-feed-filters-body",
    style: "display:flex;flex-direction:column;gap:8px;"
  });
  container.appendChild(filtersBody);

  const errEl = domEl("div", {
    id: "am-feed-err",
    style: "display:none;font-size:0.73rem;color:var(--status-danger);background:var(--status-danger-bg);border:1px solid var(--status-danger-border);border-radius:5px;padding:6px 8px;"
  });
  container.appendChild(errEl);

  let loadedFeeds = [];
  let loadedOnce = false;
  let activeControls = [];

  const setError = (msg) => {
    if (!msg) {
      errEl.textContent = "";
      errEl.style.display = "none";
      return;
    }
    errEl.textContent = String(msg);
    errEl.style.display = "block";
  };

  const renderFiltersForFeed = (matched) => {
    while (filtersBody.firstChild) filtersBody.removeChild(filtersBody.firstChild);
    activeControls = [];
    if (!matched) {
      filterTitle.style.display = "none";
      return;
    }
    const ff = Array.isArray(matched.filter_fields) ? matched.filter_fields.map(x => String(x || "").trim()).filter(Boolean) : [];
    const fopts = (matched.filter_options && typeof matched.filter_options === "object" && !Array.isArray(matched.filter_options)) ? matched.filter_options : {};
    if (ff.length === 0) {
      filterTitle.style.display = "none";
      return;
    }
    filterTitle.style.display = "block";

    const numericKeys = ff.filter(k => k.startsWith("min_"));
    const otherKeys = ff.filter(k => !k.startsWith("min_"));

    if (numericKeys.length > 0) {
      const numRow = domEl("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:8px;" });
      for (const key of numericKeys) {
        const title = `${formatFeedFilterTitle(key)} (0–100)`;
        const wrap = domEl("label", { style: "display:flex;flex-direction:column;gap:3px;font-size:0.72rem;color:var(--muted);" });
        wrap.appendChild(document.createTextNode(title));
        const input = domEl("input", {
          id: `am-feed-filter-${key}`,
          type: "number",
          min: "0",
          max: "100",
          placeholder: "0–100",
          "data-filter-field": key,
          style: "background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 7px;border-radius:5px;font-size:0.76rem;"
        });
        wrap.appendChild(input);
        numRow.appendChild(wrap);
        activeControls.push({ key, kind: "number", input, label: formatFeedFilterTitle(key) });
      }
      filtersBody.appendChild(numRow);
    }

    for (const key of otherKeys) {
      const opts = Array.isArray(fopts[key]) ? fopts[key].map(x => String(x || "").trim()).filter(Boolean) : [];
      const title = formatFeedFilterTitle(key);
      if (opts.length > 0) {
        const grpWrap = domEl("div", { style: "display:flex;flex-direction:column;gap:4px;font-size:0.72rem;color:var(--muted);" });
        grpWrap.appendChild(document.createTextNode(title));
        const checksRow = domEl("div", {
          "data-filter-field": key,
          style: "display:flex;gap:10px;align-items:center;color:var(--text);flex-wrap:wrap;"
        });
        const checks = [];
        for (const optVal of opts) {
          const chk = domEl("input", {
            id: `am-feed-filter-${key}-${optVal}`,
            type: "checkbox",
            value: optVal,
            "data-filter-field": key,
            style: "width:auto;"
          });
          const lbl = domEl("label", { style: "display:inline-flex;align-items:center;gap:5px;cursor:pointer;" });
          lbl.appendChild(chk);
          lbl.appendChild(document.createTextNode(`${formatFeedFilterTitle(optVal)} (${optVal})`));
          checksRow.appendChild(lbl);
          checks.push({ value: optVal, input: chk });
        }
        grpWrap.appendChild(checksRow);
        filtersBody.appendChild(grpWrap);
        activeControls.push({ key, kind: "options", checks, label: title });
      } else {
        const txtWrap = domEl("label", { style: "display:flex;flex-direction:column;gap:3px;font-size:0.72rem;color:var(--muted);" });
        txtWrap.appendChild(document.createTextNode(title));
        const input = domEl("input", {
          id: `am-feed-filter-${key}`,
          type: "text",
          placeholder: `Filter by ${key}`,
          "data-filter-field": key,
          style: "background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 7px;border-radius:5px;font-size:0.76rem;"
        });
        txtWrap.appendChild(input);
        filtersBody.appendChild(txtWrap);
        activeControls.push({ key, kind: "text", input, label: title });
      }
    }
  };

  const syncSelectedFeedMeta = () => {
    const ch = feedSelect.value;
    const matched = loadedFeeds.find(f => f.feed_channel === ch) || null;
    if (!matched) {
      feedDescEl.textContent = "Select a registered domain feed stream above.";
      renderFiltersForFeed(null);
      return;
    }
    feedDescEl.textContent = matched.description || `${matched.title || matched.feed_channel} — ${matched.feed_channel}`;
    renderFiltersForFeed(matched);
  };

  feedSelect.addEventListener("change", () => {
    setError("");
    syncSelectedFeedMeta();
  });

  async function loadFeeds() {
    if (loadedOnce) return loadedFeeds;
    loadedOnce = true;
    try {
      const resp = await client.call("room/feed/list_available", {});
      const data = unwrapClientOrThrow(client, resp) || {};
      loadedFeeds = Array.isArray(data.feeds) ? data.feeds : [];
      while (feedSelect.firstChild) feedSelect.removeChild(feedSelect.firstChild);
      if (loadedFeeds.length === 0) {
        feedSelect.appendChild(domEl("option", { value: "" }, "-- No enabled domain feeds found --"));
        feedDescEl.textContent = "No enabled domain feeds are currently registered.";
        renderFiltersForFeed(null);
        return loadedFeeds;
      }
      for (const f of loadedFeeds) {
        const label = `[${f.domain || "domain"}] ${f.title || f.feed_channel} — ${f.feed_channel}`;
        feedSelect.appendChild(domEl("option", { value: f.feed_channel }, label));
      }
      feedSelect.value = loadedFeeds[0].feed_channel;
      syncSelectedFeedMeta();
      return loadedFeeds;
    } catch (err) {
      loadedOnce = false;
      while (feedSelect.firstChild) feedSelect.removeChild(feedSelect.firstChild);
      feedSelect.appendChild(domEl("option", { value: "" }, "-- Failed loading domain feeds --"));
      renderFiltersForFeed(null);
      setError(err?.message || "Could not load available feeds.");
      return [];
    }
  }

  function readAndValidate() {
    setError("");
    const ch = String(feedSelect.value || "").trim();
    if (!ch) {
      setError("Select a domain feed source first.");
      return { ok: false, error: "Select a domain feed source first." };
    }
    const filters = {};
    for (const ctrl of activeControls) {
      if (ctrl.kind === "number") {
        const raw = String(ctrl.input.value ?? "").trim();
        if (raw !== "") {
          const n = Number(raw);
          if (!Number.isFinite(n) || n < 0 || n > 100) {
            const msg = `${ctrl.label} must be between 0 and 100.`;
            setError(msg);
            return { ok: false, error: msg };
          }
          filters[ctrl.key] = n;
        }
      } else if (ctrl.kind === "options") {
        const chosen = ctrl.checks.filter(c => Boolean(c.input.checked)).map(c => c.value);
        if (chosen.length > 0) filters[ctrl.key] = chosen;
      } else if (ctrl.kind === "text") {
        const raw = String(ctrl.input.value ?? "").trim();
        if (raw !== "") filters[ctrl.key] = raw;
      }
    }
    return { ok: true, feed_channel: ch, filters };
  }

  return { loadFeeds, readAndValidate, setError, syncSelectedFeedMeta };
}

// Shared Rich Artifact Create/Edit Modal (Used by both File Explorer and Room Artifacts)
export function openRichArtifactModal({
  client,
  bus,
  mode = "personal", // "personal" or "room"
  roomId = "",
  roomName = "",
  existingArt = null,
  personalArtifacts = [],
  ownedMacros = [],
  classCatalog = [],
  artifactTypes = [],
  catalogEntities = [],
  onComplete
}) {
  const meta = parseArtifactMeta(existingArt?.metadata);
  const isEditing = Boolean(existingArt);
  const contracts = normalizeArtifactTypesList(artifactTypes);
  const entitiesList = Array.isArray(catalogEntities) ? catalogEntities : [];
  const creatableContracts = contracts.filter(c =>
    c.creatable !== false && (mode === "room" ? c.creatable_in_room !== false : c.creatable_in_personal !== false)
  );
  const modalContracts = creatableContracts.length ? creatableContracts : contracts;

  const shareablePersonal = personalArtifacts.filter(a => resolveArtifactContract(a, contracts).shareable !== false);

  const modal = document.createElement("div");
  modal.className = "modal-backdrop";
  modal.style.display = "flex";

  const personalOptions = shareablePersonal.map(a =>
    `<option value="${escapeHtml(a.artifact_id)}">${escapeHtml(resolveArtifactContract(a, contracts).icon || "📄")} ${escapeHtml(a.name)} (${escapeHtml(a.class_path)})</option>`
  ).join("");

  const macroOptions = ownedMacros.map(m =>
    `<option value="${escapeHtml(m.class_path)}" data-name="${escapeHtml(m.name)}" data-desc="${escapeHtml(m.description || "")}">⚡ ${escapeHtml(m.name)} (${escapeHtml(m.class_path)})</option>`
  ).join("");

  const sourceModeOptionsHtml = modalContracts.map(c =>
    `<option value="${escapeHtml(c.subtype_id)}" data-create-mode="${escapeHtml(c.create_mode)}" data-viewer="${escapeHtml(c.viewer)}">${escapeHtml(c.icon)} ${escapeHtml(c.label)}</option>`
  ).join("");

  const initialContract = modalContracts[0] || resolveArtifactContract(existingArt || {}, contracts);
  const existingContract = isEditing ? resolveArtifactContract(existingArt, contracts) : null;
  const isEditingMediaOrCanvas = isEditing && (existingContract?.viewer === "canvas" || existingContract?.viewer === "media");

  modal.innerHTML = `
    <div class="modal" style="width:610px;max-width:95vw;max-height:92vh;overflow-y:auto;">
      <div style="font-weight:700;font-size:0.92rem;">
        ${isEditing ? `✏️ Edit Artifact (${escapeHtml(existingArt.name)})` : (mode === "room" ? `📦 Add Artifact to Room (${escapeHtml(roomName || roomId)})` : `📁 New Personal Artifact`)}
      </div>

      ${!isEditing ? `
        <div id="am-ingest-tabs" style="display:flex;gap:6px;flex-wrap:wrap;padding:4px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:7px;">
          <button type="button" class="btn btn-xs am-ingest-tab active" data-ingest="create_new">✨ Create New</button>
          <button type="button" class="btn btn-xs btn-ghost am-ingest-tab" data-ingest="upload_file">📤 Upload File</button>
          ${mode === "room" ? `<button type="button" class="btn btn-xs btn-ghost am-ingest-tab" data-ingest="from_personal">📁 From Personal Storage (${shareablePersonal.length})</button>` : ""}
        </div>

        <div id="am-source-mode-wrap">
          <label>Artifact Type</label>
          <select id="am-source-mode">
            ${sourceModeOptionsHtml || `<option value="document">📄 Document / Code</option>`}
          </select>
        </div>
      ` : ""}

      <div id="am-personal-picker-wrap" style="display:none;">
        <label>My Personal Storage Artifacts (Shareable artifacts you own)</label>
        <select id="am-personal-select">
          ${personalOptions || `<option value="">-- No shareable Personal Artifacts yet (use Create New or Upload File) --</option>`}
        </select>
      </div>

      <div id="am-macro-picker-wrap" style="display:none;">
        <label>Select Owned Workflow / Template to Publish to Room</label>
        <select id="am-macro-select">
          ${macroOptions || `<option value="">-- No owned workflows found --</option>`}
        </select>
      </div>

      <div id="am-gameserver-wrap" style="display:none;flex-direction:column;gap:8px;padding:10px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:6px;">
        <div>
          <label>Game Engine (<span style="font-family:monospace;font-size:0.7rem;">gameserver.engine.*</span>)</label>
          <select id="am-gs-engine">
            <option value="">Loading registered game engines...</option>
          </select>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
          <div>
            <label>Instance Slug (Required)</label>
            <input id="am-gs-slug" type="text" placeholder="e.g. my-server-1" style="font-family:monospace;" />
          </div>
          <div>
            <label>Port Override (Optional)</label>
            <input id="am-gs-port" type="number" min="1024" max="65535" placeholder="Engine default" />
          </div>
        </div>
        <div>
          <label>Server Display Name (Optional)</label>
          <input id="am-gs-name" type="text" placeholder="Uses engine default_server_name if blank" />
        </div>
        <label style="display:flex;align-items:center;gap:8px;font-size:0.75rem;color:var(--text);cursor:pointer;">
          <input id="am-gs-broadcast" type="checkbox" checked style="width:auto;" />
          <span>Broadcast joins, leaves, chat, and death telemetry to room</span>
        </label>
        <div id="am-gs-engine-hint" style="font-size:0.71rem;color:var(--muted);">Select an engine and enter a unique instance slug (zero defaults applied).</div>
      </div>

      <div id="am-custom-workflow-wrap" style="display:none;flex-direction:column;gap:8px;padding:10px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:6px;"></div>

      <div id="am-feed-sub-wrap" style="display:none;flex-direction:column;gap:8px;padding:10px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:6px;"></div>

      <div id="am-sched-task-wrap" style="display:none;flex-direction:column;gap:8px;padding:10px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:6px;"></div>

      <div id="am-upload-wrap" style="display:none;flex-direction:column;gap:6px;padding:10px;background:var(--bg-subtle);border:1px dashed var(--border);border-radius:6px;">
        <label style="margin:0;">Select or Drop Local File (Auto-detected from MIME / Extension)</label>
        <input id="am-file-input" type="file" style="font-size:0.74rem;" />
        <div id="am-detected-type-badge" style="font-size:0.71rem;color:var(--status-info);">Choose a file to auto-detect Document, Table (CSV/TSV), or Media contract.</div>
      </div>

      <div id="am-fields-wrap" style="display:flex;flex-direction:column;gap:10px;">
        <div>
          <label>Artifact Name</label>
          <input id="am-name" type="text" value="${escapeHtml(existingArt ? existingArt.name : "")}" placeholder="e.g. lesson_plan_week4.md" />
        </div>

        <div id="am-doc-syntax-wrap" style="display:none;">
          <label>Format / Syntax</label>
          <select id="am-doc-syntax">
            ${["markdown", "plaintext", "json", "python", "javascript", "sql", "yaml", "shell"].map(s =>
              `<option value="${s}" ${(meta.syntax || "markdown") === s ? "selected" : ""}>${s}</option>`
            ).join("")}
          </select>
        </div>

        <div>
          <label>Tags (Type comma or Enter to create pill)</label>
          <div id="am-tag-pills" class="tag-pill-box"></div>
        </div>

        <div id="am-starter-table-wrap" style="display:none;"></div>
        <div id="am-starter-canvas-wrap" style="display:none;"></div>

        <div id="am-content-wrap" style="display:${isEditingMediaOrCanvas ? "none" : "block"};">
          <label>Content / Body</label>
          <textarea id="am-content" rows="6" style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:8px;border-radius:6px;font-family:monospace;font-size:0.78rem;">${escapeHtml(meta.content || "")}</textarea>
        </div>
      </div>

      ${mode === "room" ? `
        <label id="am-allow-copy-wrap" style="display:${initialContract?.shareable === false && !isEditing ? "none" : "flex"};align-items:center;gap:8px;font-size:0.76rem;color:var(--text);cursor:pointer;">
          <input id="am-allow-copy" type="checkbox" ${meta.allow_copy === false ? "" : "checked"} style="width:auto;" />
          <span>Allow room members to save a copy of this artifact to their Personal Storage</span>
        </label>
      ` : ""}

      <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px;">
        <button id="am-cancel" class="btn btn-ghost btn-sm" type="button">Cancel</button>
        <button id="am-submit" class="btn btn-sm" type="button">${isEditing ? "Save Changes" : escapeHtml(initialContract?.submit_label || "Save Artifact")}</button>
      </div>
    </div>
  `;

  document.body.appendChild(modal);

  const tagCtrl = mountTagPillController(modal.querySelector("#am-tag-pills"), meta.tags || "");

  const findContractByMode = (modeVal) => {
    if (!modeVal) return modalContracts[0] || contracts[0] || null;
    return contracts.find(
      c => c.subtype_id === modeVal || c.legacy_mode === modeVal || c.create_mode === modeVal || c.class_path === modeVal
    ) || modalContracts[0] || contracts[0] || null;
  };

  async function queryCatalogEntities({ domain = "", parentClassPath = "", kind = "entity", valueField = "" } = {}) {
    const local = entitiesList.filter(n =>
      n &&
      (!domain || !n.domain || n.domain === domain) &&
      (!parentClassPath || n.parent_class_path === parentClassPath) &&
      n.enabled !== false &&
      (!valueField || valueField === "class_path" || n.data?.[valueField] || n[valueField])
    );
    if (local.length) return local;
    const resp = await client.call("system/graph/query", { domain, kind: kind || "entity", limit: 50 });
    const res = client.unwrapResult(resp) || {};
    const nodes = Array.isArray(res.nodes) ? res.nodes : (Array.isArray(res.nodes_out) ? res.nodes_out : []);
    return nodes.filter(n =>
      (!parentClassPath || n.parent_class_path === parentClassPath) &&
      n.enabled !== false &&
      (!valueField || valueField === "class_path" || n.data?.[valueField] || n[valueField])
    );
  }

  const gsEngineSel = modal.querySelector("#am-gs-engine");
  const gsEngineHint = modal.querySelector("#am-gs-engine-hint");
  let gsEnginesLoaded = false;
  let gsEnginesCache = [];
  async function ensureGameServerEngines() {
    if (gsEnginesLoaded || !gsEngineSel) return;
    gsEnginesLoaded = true;
    const gsContract = findContractByMode("gameserver");
    const oq = gsContract?.options_query || {};
    const qDomain = oq.domain || "gameserver";
    const qParent = oq.parent_class_path || "gameserver.engine";
    const valField = oq.value_field || "engine_slug";
    try {
      gsEnginesCache = await queryCatalogEntities({
        domain: qDomain,
        parentClassPath: qParent,
        kind: oq.kind || "entity",
        valueField: valField
      });
      if (gsEnginesCache.length === 0) {
        gsEngineSel.innerHTML = `<option value="">-- No registered game engines found --</option>`;
        if (gsEngineHint) gsEngineHint.textContent = `Register an enabled ${qParent}.* entity node first.`;
        return;
      }
      gsEngineSel.innerHTML = `<option value="">-- Select a Game Engine --</option>` + gsEnginesCache.map(n => {
        const d = n.data || {};
        const label = d[oq.label_field || "title"] || d.display_name || n.title || n.class_path || d[valField];
        const portTxt = d.default_port ? ` (port ${d.default_port})` : "";
        return `<option value="${escapeHtml(d[valField])}">${escapeHtml(label)}${escapeHtml(portTxt)}</option>`;
      }).join("");
      const syncEngineHint = () => {
        const eng = gsEnginesCache.find(n => n.data?.[valField] === gsEngineSel.value);
        const portEl = modal.querySelector("#am-gs-port");
        const nameEl = modal.querySelector("#am-gs-name");
        if (eng && eng.data) {
          const parts = [];
          if (eng.data.default_port) parts.push(`Default port: ${eng.data.default_port}`);
          if (eng.data.default_server_name) parts.push(`Default name: ${eng.data.default_server_name}`);
          if (eng.data.image) parts.push(`Image: ${eng.data.image}`);
          if (gsEngineHint) gsEngineHint.textContent = parts.join(" · ");
          if (portEl && !portEl.value && eng.data.default_port) portEl.placeholder = String(eng.data.default_port);
          if (nameEl && !nameEl.value && eng.data.default_server_name) nameEl.placeholder = eng.data.default_server_name;
        } else {
          if (portEl) portEl.placeholder = "Engine default";
          if (nameEl) nameEl.placeholder = "Uses engine default_server_name if blank";
          if (gsEngineHint) gsEngineHint.textContent = "Select an engine and enter a unique instance slug (zero defaults applied).";
        }
      };
      gsEngineSel.addEventListener("change", syncEngineHint);
      syncEngineHint();
    } catch (err) {
      gsEnginesLoaded = false;
      gsEngineSel.innerHTML = `<option value="">-- Failed loading engines --</option>`;
      if (gsEngineHint) gsEngineHint.textContent = err?.message || String(err);
    }
  }

  const customWfWrap = modal.querySelector("#am-custom-workflow-wrap");
  async function renderCustomWorkflowFields(contract) {
    if (!customWfWrap || !contract) return;
    const fields = Array.isArray(contract.create_fields) ? contract.create_fields : [];
    customWfWrap.innerHTML = fields.map(f => {
      const fKey = escapeHtml(f.key || "");
      const fLabel = escapeHtml(f.label || f.key || "");
      const reqSuffix = f.required ? " (Required)" : "";
      const ph = escapeHtml(f.placeholder || "");
      if (f.type === "checkbox") {
        return `
          <label style="display:flex;align-items:center;gap:8px;font-size:0.75rem;color:var(--text);cursor:pointer;">
            <input type="checkbox" class="am-cf-inp" data-cf-key="${fKey}" data-cf-type="checkbox" ${f.default !== false ? "checked" : ""} style="width:auto;" />
            <span>${fLabel}</span>
          </label>`;
      }
      if (f.type === "textarea") {
        return `<div><label>${fLabel}${reqSuffix}</label><textarea class="am-cf-inp" data-cf-key="${fKey}" data-cf-type="textarea" rows="3" placeholder="${ph}" style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px;border-radius:6px;font-family:monospace;font-size:0.76rem;"></textarea></div>`;
      }
      if (f.type === "catalog_select") {
        return `<div><label>${fLabel}${reqSuffix}</label><select class="am-cf-inp am-cf-cat-select" data-cf-key="${fKey}" data-cf-type="catalog_select"><option value="">Loading options...</option></select></div>`;
      }
      if (f.type === "number") {
        return `<div><label>${fLabel}${reqSuffix}</label><input type="number" class="am-cf-inp" data-cf-key="${fKey}" data-cf-type="number" placeholder="${ph}" /></div>`;
      }
      return `<div><label>${fLabel}${reqSuffix}</label><input type="text" class="am-cf-inp" data-cf-key="${fKey}" data-cf-type="text" placeholder="${ph}" /></div>`;
    }).join("") || `<div style="font-size:0.73rem;color:var(--muted);">Triggers workflow <code>${escapeHtml(contract.create_workflow)}</code> in this room.</div>`;

    const catSelects = customWfWrap.querySelectorAll(".am-cf-cat-select");
    if (catSelects.length && contract.options_query && contract.options_query.domain) {
      try {
        const oq = contract.options_query;
        const nodes = await queryCatalogEntities({
          domain: oq.domain,
          parentClassPath: oq.parent_class_path || "",
          kind: oq.kind || "entity"
        });
        const vKey = oq.value_field || "class_path";
        const lKey = oq.label_field || "title";
        const optsHtml = `<option value="">-- Select --</option>` + nodes.map(n => {
          const d = n.data || {};
          const v = vKey === "class_path" ? n.class_path : (d[vKey] || n[vKey] || n.class_path);
          const l = d[lKey] || n[lKey] || n.title || n.class_path;
          return `<option value="${escapeHtml(String(v))}">${escapeHtml(String(l))}</option>`;
        }).join("");
        catSelects.forEach(sel => { sel.innerHTML = optsHtml; });
      } catch (err) {
        catSelects.forEach(sel => { sel.innerHTML = `<option value="">-- Failed loading options --</option>`; });
      }
    }
  }

  let selectedFileMime = meta.mime_type || existingArt?.mime_type || "";
  let selectedStorageUri = existingArt?.storage_uri || "";
  let selectedFileKind = existingArt?.artifact_kind || "";
  let detectedUploadContract = null;
  let pendingFileRead = null;
  let ingestMode = "create_new";
  let starterCanvasCtrl = null;
  let starterCanvasDataUrl = "";
  let starterTableCtrl = null;
  let feedCtrl = null;
  let schedCtrl = null;

  function mountStarterTable() {
    const tblHost = modal.querySelector("#am-starter-table-wrap");
    if (!tblHost || starterTableCtrl) return;
    const lbl = document.createElement("label");
    lbl.style.cssText = "display:block;margin-bottom:4px;";
    lbl.textContent = "Starter Spreadsheet Grid";
    const wrap = document.createElement("div");
    wrap.className = "table-editor-wrap";
    wrap.dataset.format = "csv";
    wrap.style.cssText = "display:flex;flex-direction:column;gap:6px;padding:8px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;";
    tblHost.replaceChildren(lbl, wrap);
    starterTableCtrl = mountTableSpreadsheetEditor(
      wrap,
      parseTableData("", "text/csv", "table.csv"),
      { editable: true, showSave: false }
    );
  }

  function mountStarterCanvas() {
    const cHost = modal.querySelector("#am-starter-canvas-wrap");
    if (!cHost || starterCanvasCtrl) return;
    cHost.innerHTML = `<label style="display:block;margin-bottom:4px;">Starter Doodle Canvas</label>` +
      renderDoodleCanvasHtml({ artifact_id: "" }, { showSave: false, showExpand: false, width: 510, height: 260 });
    starterCanvasCtrl = attachDoodleCanvasController(cHost.querySelector(".doodle-canvas-wrap"), {
      onDataChange: (url) => { starterCanvasDataUrl = url; }
    });
    if (starterCanvasCtrl) {
      try { starterCanvasDataUrl = starterCanvasCtrl.getDataUrl(); } catch (_) {}
    }
  }

  const srcModeSel = modal.querySelector("#am-source-mode");
  function syncSourceModeView() {
    const pWrap = modal.querySelector("#am-personal-picker-wrap");
    const mWrap = modal.querySelector("#am-macro-picker-wrap");
    const gsWrap = modal.querySelector("#am-gameserver-wrap");
    const feedWrap = modal.querySelector("#am-feed-sub-wrap");
    const schedWrap = modal.querySelector("#am-sched-task-wrap");
    const srcWrap = modal.querySelector("#am-source-mode-wrap");
    const upWrap = modal.querySelector("#am-upload-wrap");
    const fieldsWrap = modal.querySelector("#am-fields-wrap");
    const syntaxWrap = modal.querySelector("#am-doc-syntax-wrap");
    const tblWrap = modal.querySelector("#am-starter-table-wrap");
    const cnvWrap = modal.querySelector("#am-starter-canvas-wrap");
    const amContentEl = modal.querySelector("#am-content");
  if (amContentEl && amContentEl.parentElement && typeof document !== "undefined" && typeof document.createElement === "function") {
    attachUniversalExpandButton(amContentEl, { title: "Artifact Content", language: "markdown" });
  }
  const contentWrap = modal.querySelector("#am-content-wrap");
    const allowCopyWrap = modal.querySelector("#am-allow-copy-wrap");
    const submitBtn = modal.querySelector("#am-submit");

    modal.querySelectorAll(".am-ingest-tab").forEach(btn => {
      const act = btn.dataset.ingest === ingestMode;
      btn.classList.toggle("active", act);
      btn.classList.toggle("btn-ghost", !act);
    });

    if (isEditing) {
      if (pWrap) pWrap.style.display = "none";
      if (mWrap) mWrap.style.display = "none";
      if (gsWrap) gsWrap.style.display = "none";
      if (feedWrap) feedWrap.style.display = "none";
      if (schedWrap) schedWrap.style.display = "none";
      if (customWfWrap) customWfWrap.style.display = "none";
      if (upWrap) upWrap.style.display = "none";
      if (fieldsWrap) fieldsWrap.style.display = "flex";
      if (syntaxWrap) syntaxWrap.style.display = existingContract?.viewer === "document" ? "block" : "none";
      if (tblWrap) tblWrap.style.display = "none";
      if (cnvWrap) cnvWrap.style.display = "none";
      return;
    }

    if (srcWrap) srcWrap.style.display = ingestMode === "create_new" ? "block" : "none";
    if (upWrap) upWrap.style.display = ingestMode === "upload_file" ? "flex" : "none";
    if (pWrap) pWrap.style.display = ingestMode === "from_personal" ? "block" : "none";

    if (ingestMode === "from_personal") {
      if (mWrap) mWrap.style.display = "none";
      if (gsWrap) gsWrap.style.display = "none";
      if (feedWrap) feedWrap.style.display = "none";
      if (schedWrap) schedWrap.style.display = "none";
      if (customWfWrap) customWfWrap.style.display = "none";
      if (fieldsWrap) fieldsWrap.style.display = "none";
      if (allowCopyWrap) allowCopyWrap.style.display = "flex";
      if (submitBtn) submitBtn.textContent = "📥 Copy Selected to Room";
      return;
    }

    if (ingestMode === "upload_file") {
      if (mWrap) mWrap.style.display = "none";
      if (gsWrap) gsWrap.style.display = "none";
      if (feedWrap) feedWrap.style.display = "none";
      if (schedWrap) schedWrap.style.display = "none";
      if (customWfWrap) customWfWrap.style.display = "none";
      if (fieldsWrap) fieldsWrap.style.display = "flex";
      if (syntaxWrap) syntaxWrap.style.display = "none";
      if (tblWrap) tblWrap.style.display = "none";
      if (cnvWrap) cnvWrap.style.display = "none";
      if (contentWrap) contentWrap.style.display = selectedFileMime.startsWith("image/") || selectedFileMime.startsWith("video/") || selectedFileMime.startsWith("audio/") ? "none" : "block";
      if (allowCopyWrap) allowCopyWrap.style.display = detectedUploadContract?.shareable === false ? "none" : "flex";
      if (submitBtn) submitBtn.textContent = detectedUploadContract?.submit_label || "📤 Upload Artifact";
      return;
    }

    const activeContract = srcModeSel ? findContractByMode(srcModeSel.value) : initialContract;
    const createMode = activeContract?.create_mode || "inline";
    const viewer = activeContract?.viewer || "document";
    const isGs = activeContract?.subtype_id === "gameserver" || activeContract?.legacy_mode === "launch_gameserver";
    const isFeedSub = !isGs && (activeContract?.subtype_id === "feed_subscription" || activeContract?.artifact_kind === "feed_subscription" || activeContract?.create_workflow === "room.feed.subscribe");
    const isSchedTask = !isGs && !isFeedSub && (activeContract?.subtype_id === "scheduled_task" || activeContract?.artifact_kind === "scheduled_task" || activeContract?.create_workflow === "room.schedule.create");
    const isWorkflow = !isGs && !isFeedSub && !isSchedTask && (createMode === "attach_workflow" || createMode === "attach_macro");
    const isCustomWf = !isGs && !isFeedSub && !isSchedTask && !isWorkflow && createMode === "workflow";
    const isInlineFields = !isGs && !isFeedSub && !isSchedTask && !isWorkflow && !isCustomWf;

    if (mWrap) mWrap.style.display = isWorkflow ? "block" : "none";
    if (gsWrap) gsWrap.style.display = isGs ? "flex" : "none";
    if (feedWrap) {
      feedWrap.style.display = isFeedSub ? "flex" : "none";
      if (isFeedSub) {
        if (!feedCtrl) feedCtrl = mountFeedSubscriptionFields({ container: feedWrap, client });
        if (feedCtrl) void feedCtrl.loadFeeds();
      }
    }
    if (schedWrap) {
      schedWrap.style.display = isSchedTask ? "flex" : "none";
      if (isSchedTask) {
        if (!schedCtrl) schedCtrl = mountScheduledTaskFields({ container: schedWrap, client, roomId });
        if (schedCtrl) void schedCtrl.loadWorkflows();
      }
    }
    if (customWfWrap) {
      customWfWrap.style.display = isCustomWf ? "flex" : "none";
      if (isCustomWf) void renderCustomWorkflowFields(activeContract);
    }
    if (fieldsWrap) fieldsWrap.style.display = isInlineFields ? "flex" : "none";
    if (syntaxWrap) syntaxWrap.style.display = (isInlineFields && viewer === "document") ? "block" : "none";
    if (tblWrap) {
      tblWrap.style.display = (isInlineFields && viewer === "table") ? "block" : "none";
      if (isInlineFields && viewer === "table") mountStarterTable();
    }
    if (cnvWrap) {
      cnvWrap.style.display = (isInlineFields && viewer === "canvas") ? "block" : "none";
      if (isInlineFields && viewer === "canvas") mountStarterCanvas();
    }
    if (contentWrap) {
      contentWrap.style.display = (isInlineFields && viewer !== "table" && viewer !== "canvas") ? "block" : "none";
    }
    const nameInp = modal.querySelector("#am-name");
    if (nameInp && !nameInp.value.trim()) {
      const nameField = (activeContract?.create_fields || []).find(f => f.key === "name");
      if (nameField?.placeholder) nameInp.placeholder = nameField.placeholder;
    }

    if (allowCopyWrap) allowCopyWrap.style.display = activeContract?.shareable === false ? "none" : "flex";
    if (submitBtn) submitBtn.textContent = activeContract?.submit_label || "Save Artifact";
    if (isGs) void ensureGameServerEngines();
  }

  modal.querySelectorAll(".am-ingest-tab").forEach(btn => {
    btn.addEventListener("click", () => {
      ingestMode = btn.dataset.ingest || "create_new";
      syncSourceModeView();
    });
  });

  if (srcModeSel) {
    srcModeSel.addEventListener("change", syncSourceModeView);
  }
  syncSourceModeView();

  const fileInput = modal.querySelector("#am-file-input");
  const detectBadge = modal.querySelector("#am-detected-type-badge");
  if (fileInput) {
    fileInput.addEventListener("change", () => {
      const f = fileInput.files && fileInput.files[0];
      if (!f) return;
      const nameEl = modal.querySelector("#am-name");
      if (!nameEl.value.trim()) nameEl.value = f.name;
      pendingFileRead = (async () => {
        try {
          const staged = await readDroppedFile(f);
          if (staged.name && nameEl.value.trim() === f.name && staged.name !== f.name) {
            nameEl.value = staged.name;
          }
          const bodyText = staged.kind === "image" ? staged.data_url : String(staged.content ?? "");
          modal.querySelector("#am-content").value = bodyText;
          selectedFileMime = staged.mime_type || f.type || "";
          selectedStorageUri = staged.kind === "image" ? staged.data_url : "";
          selectedFileKind = staged.kind === "image" ? "image" : "";

          detectedUploadContract = resolveArtifactContract(
            { name: f.name, mime_type: selectedFileMime, artifact_kind: selectedFileKind },
            contracts
          );
          if (detectedUploadContract?.artifact_kind && !selectedFileKind) {
            selectedFileKind = detectedUploadContract.artifact_kind;
          }
          if (detectBadge && detectedUploadContract) {
            detectBadge.textContent = `Detected Type: ${detectedUploadContract.icon} ${detectedUploadContract.label} (${selectedFileMime || f.name})`;
          }
          syncSourceModeView();
        } catch (err) {
          fileInput.value = "";
          uiToast(err?.message || `Failed reading "${f.name}"`, "error");
        } finally {
          pendingFileRead = null;
        }
      })();
    });
  }

  modal.querySelector("#am-cancel").addEventListener("click", () => {
    schedCtrl?.destroy?.();
    modal.remove();
  });

  modal.querySelector("#am-submit").addEventListener("click", async () => {
    const activeContract = (!isEditing && ingestMode === "create_new" && srcModeSel) ? findContractByMode(srcModeSel.value) : null;
    const createMode = !isEditing && activeContract ? activeContract.create_mode : "direct";
    const allowCopyVal = activeContract?.shareable === false
      ? "false"
      : (modal.querySelector("#am-allow-copy") ? String(modal.querySelector("#am-allow-copy").checked) : "true");

    // Branch 1: Copy existing owned Personal Artifact into Room (from_personal)
    if (!isEditing && mode === "room" && (ingestMode === "from_personal" || createMode === "vault_pick")) {
      const artId = modal.querySelector("#am-personal-select").value;
      if (!artId) { uiToast("Select a shareable personal artifact first, or switch to Create New / Upload File.", "warn"); return; }
      const targetWf = (activeContract?.create_workflow || "room.artifact.copy_to_room").replace(/\./g, "/");
      const resp = await client.call(targetWf, {
        artifact_id: artId,
        target_room_id: roomId,
        allow_copy: allowCopyVal
      });
      if (resp && resp.status === "ok") {
        modal.remove();
        bus.emit("artifacts:updated", { room_id: roomId });
        if (onComplete) onComplete();
      } else {
        uiToast((resp && resp.error) || "Failed adding personal artifact to room", "error");
      }
      return;
    }

    // Branch 2: Attach an owned Workflow / Template to Room (attach_workflow / attach_macro)
    if (!isEditing && ingestMode === "create_new" && mode === "room" && (createMode === "attach_workflow" || createMode === "attach_macro")) {
      const macroSel = modal.querySelector("#am-macro-select");
      const macroCp = macroSel.value;
      if (!macroCp) { uiToast("Select a workflow/template to attach.", "warn"); return; }
      const opt = macroSel.selectedOptions[0];
      const mName = opt ? opt.dataset.name : macroCp;
      const mDesc = opt ? opt.dataset.desc : "";
      const targetWf = (activeContract?.create_workflow || "room.artifact.save").replace(/\./g, "/");
      const resp = await client.call(targetWf, {
        artifact_id: "",
        owner_type: "room",
        owner_id: roomId,
        class_path: activeContract?.class_path || "system.workflow",
        name: mName,
        artifact_kind: activeContract?.artifact_kind || "workflow",
        storage_uri: `workflow://${macroCp}`,
        mime_type: "application/x-flock-workflow",
        tags: "workflow",
        description: mDesc,
        allow_copy: allowCopyVal,
        macro_class_path: macroCp,
        metadata: {
          subtype_id: activeContract?.subtype_id || "workflow",
          macro_class_path: macroCp,
          name: mName,
          description: mDesc
        },
        content: JSON.stringify({ macro_class_path: macroCp, name: mName, description: mDesc }, null, 2)
      });
      if (resp && resp.status === "ok") {
        modal.remove();
        bus.emit("artifacts:updated", { room_id: roomId });
        if (onComplete) onComplete();
      } else {
        uiToast((resp && resp.error) || "Failed attaching workflow to room", "error");
      }
      return;
    }

    // Branch 2b: Launch Game Server container via gameserver.instance.launch (zero defaults)
    if (!isEditing && ingestMode === "create_new" && mode === "room" && createMode === "workflow" && (activeContract?.subtype_id === "gameserver" || activeContract?.legacy_mode === "launch_gameserver")) {
      const engine = (modal.querySelector("#am-gs-engine")?.value || "").trim();
      const gameSlug = (modal.querySelector("#am-gs-slug")?.value || "").trim();
      const serverName = (modal.querySelector("#am-gs-name")?.value || "").trim();
      const portRaw = (modal.querySelector("#am-gs-port")?.value || "").trim();
      const broadcastEvents = Boolean(modal.querySelector("#am-gs-broadcast")?.checked);
      if (!engine) { uiToast("Select a Game Engine first.", "warn"); return; }
      if (!gameSlug) { uiToast("Instance Slug is required.", "warn"); return; }
      if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(gameSlug)) {
        uiToast("Instance Slug must start with a letter/digit and contain only letters, digits, '-' or '_'.", "error");
        return;
      }
      const payload = {
        room_id: roomId,
        engine,
        game_slug: gameSlug,
        broadcast_events: broadcastEvents
      };
      if (serverName) payload.server_name = serverName;
      if (portRaw) {
        const portNum = Number(portRaw);
        if (!Number.isInteger(portNum) || portNum < 1024 || portNum > 65535) {
          uiToast("Port Override must be an integer between 1024 and 65535.", "error");
          return;
        }
        payload.server_port = String(portNum);
        payload.port = portNum;
      }
      const submitBtn = modal.querySelector("#am-submit");
      const origTxt = submitBtn.textContent;
      submitBtn.disabled = true;
      submitBtn.textContent = "⏳ Launching...";
      try {
        const targetWf = (activeContract.create_workflow || "gameserver.instance.launch").replace(/\./g, "/");
        const resp = await client.call(targetWf, payload);
        if (resp && resp.status === "ok") {
          modal.remove();
          bus.emit("artifacts:updated", { room_id: roomId });
          if (onComplete) onComplete();
        } else {
          uiToast((resp && resp.error) || "Failed launching game server container", "error");
        }
      } catch (err) {
        uiToast("Failed launching game server container: " + (err.message || String(err)), "error");
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = origTxt;
      }
      return;
    }

    // Branch 2b-feed: Subscribe Room to Domain Pub/Sub Feed via room.feed.subscribe
    if (!isEditing && ingestMode === "create_new" && mode === "room" && createMode === "workflow" && (activeContract?.subtype_id === "feed_subscription" || activeContract?.artifact_kind === "feed_subscription" || activeContract?.create_workflow === "room.feed.subscribe")) {
      const v = feedCtrl ? feedCtrl.readAndValidate() : { ok: false, error: "Select a domain feed source first." };
      if (!v.ok) {
        showPortalToast(v.error || "Invalid feed subscription inputs.", true);
        return;
      }
      const subPayload = {
        room_id: roomId,
        feed_channel: v.feed_channel,
        status: "active",
        ...(Object.keys(v.filters || {}).length > 0 ? { filters: v.filters } : {})
      };
      const submitBtn = modal.querySelector("#am-submit");
      const origTxt = submitBtn.textContent;
      submitBtn.disabled = true;
      submitBtn.textContent = "⏳ Subscribing...";
      try {
        const targetWf = (activeContract.create_workflow || "room.feed.subscribe").replace(/\./g, "/");
        const resp = await client.call(targetWf, subPayload);
        unwrapClientOrThrow(client, resp);
        schedCtrl?.destroy?.();
        modal.remove();
        bus.emit("artifacts:updated", { room_id: roomId });
        if (onComplete) await onComplete();
        showPortalToast(`Subscribed room to ${v.feed_channel}.`);
      } catch (err) {
        const msg = err?.message || "Failed subscribing room feed.";
        if (feedCtrl && typeof feedCtrl.setError === "function") feedCtrl.setError(msg);
        showPortalToast(msg, true);
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = origTxt;
      }
      return;
    }

    // Branch 2b-sched: Create Scheduled Task Artifact via room.schedule.create
    if (!isEditing && ingestMode === "create_new" && mode === "room" && createMode === "workflow" && (activeContract?.subtype_id === "scheduled_task" || activeContract?.artifact_kind === "scheduled_task" || activeContract?.create_workflow === "room.schedule.create")) {
      const v = schedCtrl ? schedCtrl.readAndValidate() : { ok: false, error: "Schedule form not initialized." };
      if (!v.ok) {
        if (schedCtrl && typeof schedCtrl.setError === "function") schedCtrl.setError(v.error || "Invalid scheduled task inputs.");
        showPortalToast(v.error || "Invalid scheduled task inputs.", true);
        return;
      }
      const submitBtn = modal.querySelector("#am-submit");
      const origTxt = submitBtn.textContent;
      submitBtn.disabled = true;
      submitBtn.textContent = "⏳ Scheduling...";
      try {
        const targetWf = (activeContract.create_workflow || "room.schedule.create").replace(/\./g, "/");
        const resp = await client.call(targetWf, v.payload);
        unwrapClientOrThrow(client, resp);
        schedCtrl?.destroy?.();
        modal.remove();
        bus.emit("artifacts:updated", { room_id: roomId });
        if (onComplete) await onComplete();
        showPortalToast(`Scheduled "${v.payload.title}" created.`);
      } catch (err) {
        const msg = err?.message || "Failed creating scheduled task.";
        if (schedCtrl && typeof schedCtrl.setError === "function") schedCtrl.setError(msg);
        showPortalToast(msg, true);
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = origTxt;
      }
      return;
    }

    // Branch 2c: Generic declarative create_mode = "workflow" artifact subtype node
    if (!isEditing && ingestMode === "create_new" && createMode === "workflow" && activeContract) {
      const fields = Array.isArray(activeContract.create_fields) ? activeContract.create_fields : [];
      const payload = {
        ...(mode === "room" && roomId ? { room_id: roomId, owner_type: "room", owner_id: roomId } : { owner_type: "principal", owner_id: client.principalId }),
        subtype_id: activeContract.subtype_id,
        artifact_kind: activeContract.artifact_kind,
        class_path: activeContract.class_path || activeContract.class_path_prefix || "system.custom",
        allow_copy: allowCopyVal
      };
      for (const f of fields) {
        const el = customWfWrap?.querySelector(`.am-cf-inp[data-cf-key="${f.key}"]`);
        if (!el) continue;
        let val;
        if (f.type === "checkbox") {
          val = Boolean(el.checked);
        } else if (f.type === "number") {
          const raw = el.value.trim();
          if (!raw) {
            if (f.required) { uiToast(`${f.label || f.key} is required.`, "warn"); return; }
            continue;
          }
          val = Number(raw);
        } else {
          val = el.value.trim();
          if (f.required && !val) {
            uiToast(`${f.label || f.key} is required.`, "warn");
            return;
          }
        }
        if (val !== "" && val !== undefined) payload[f.key] = val;
      }
      const submitBtn = modal.querySelector("#am-submit");
      const origTxt = submitBtn.textContent;
      submitBtn.disabled = true;
      submitBtn.textContent = "⏳ Running...";
      try {
        const resp = await client.call(activeContract.create_workflow.replace(/\./g, "/"), payload);
        if (resp && resp.status === "ok") {
          modal.remove();
          bus.emit("artifacts:updated", mode === "room" ? { room_id: roomId } : undefined);
          if (onComplete) onComplete();
        } else {
          uiToast((resp && resp.error) || `Failed running ${activeContract.create_workflow}`, "error");
        }
      } catch (err) {
        uiToast((err && err.message) || `Failed running ${activeContract.create_workflow}`, "error");
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = origTxt;
      }
      return;
    }

    // Branch 3: Inline Create (Document / Table / Canvas), Upload File, or Edit
    if (pendingFileRead) {
      await pendingFileRead;
    }
    const name = modal.querySelector("#am-name").value.trim();
    if (!name) { uiToast("Artifact name is required.", "warn"); return; }

    const effectiveContract = isEditing
      ? existingContract
      : (ingestMode === "upload_file"
        ? (detectedUploadContract || resolveArtifactContract({ name, mime_type: selectedFileMime, artifact_kind: selectedFileKind }, contracts))
        : (activeContract || initialContract));
    const effectiveViewer = effectiveContract?.viewer || "document";

    const canonicalCp = (effectiveContract?.class_path && effectiveContract.class_path.includes("."))
      ? effectiveContract.class_path
      : `system.${effectiveViewer}`;
    const class_path = isEditing ? (existingArt.class_path || canonicalCp) : canonicalCp;

    let content = modal.querySelector("#am-content").value;
    let resolvedMime = selectedFileMime || meta.mime_type || existingArt?.mime_type || "";
    let resolvedKind = selectedFileKind || effectiveContract?.artifact_kind || existingArt?.artifact_kind || "document";
    let resolvedStorageUri = selectedStorageUri || "";

    if (!isEditing && ingestMode === "create_new" && effectiveViewer === "canvas") {
      const cUrl = (starterCanvasCtrl && starterCanvasCtrl.getDataUrl()) || starterCanvasDataUrl || "";
      content = cUrl;
      resolvedMime = "image/png";
      resolvedKind = effectiveContract?.artifact_kind || "canvas";
      resolvedStorageUri = cUrl;
    } else if (!isEditing && ingestMode === "create_new" && effectiveViewer === "table") {
      if (starterTableCtrl) {
        content = starterTableCtrl.serialize();
      } else {
        const tblWrapEl = modal.querySelector("#am-starter-table-wrap .table-editor-wrap");
        if (tblWrapEl?._tableEditorCtrl) {
          content = tblWrapEl._tableEditorCtrl.serialize();
        } else if (tblWrapEl) {
          const hdrs = Array.from(tblWrapEl.querySelectorAll(".tbl-hdr-inp")).map(i => i.value);
          const rMap = new Map();
          tblWrapEl.querySelectorAll(".tbl-cell-inp").forEach(inp => {
            const r = Number(inp.dataset.r), c = Number(inp.dataset.c);
            if (!rMap.has(r)) rMap.set(r, []);
            rMap.get(r)[c] = inp.value;
          });
          const rRows = Array.from(rMap.keys()).sort((a, b) => a - b).map(r => hdrs.map((_, ci) => String(rMap.get(r)?.[ci] ?? "")));
          content = serializeTableData({ headers: hdrs, rows: rRows, format: "csv" });
        }
      }
      resolvedMime = "text/csv";
      resolvedKind = effectiveContract?.artifact_kind || "table";
    } else if (isEditing && (existingContract?.viewer === "canvas" || existingContract?.viewer === "media") && !selectedStorageUri.startsWith("data:")) {
      content = meta.content || "";
      resolvedStorageUri = existingArt.storage_uri || "";
    }

    if (content.includes("\u0000")) {
      uiToast("Null bytes (\\x00) cannot be stored in text artifacts. Re-select as a supported file type or upload via media mode.", "error");
      return;
    }
    const dataUrlMimeMatch = String(content || "").match(/^data:([^;]+);base64,/);
    if (!resolvedMime) {
      resolvedMime = (dataUrlMimeMatch ? dataUrlMimeMatch[1] : "") || (effectiveViewer === "table" ? "text/csv" : "text/markdown");
    }
    if (!selectedFileKind && !isEditing && ingestMode === "upload_file") {
      resolvedKind = resolvedMime.startsWith("image/") ? "image" : (effectiveContract?.artifact_kind || "document");
    }
    resolvedStorageUri = resolvedStorageUri || (String(content || "").startsWith("data:") ? content : (isEditing ? existingArt.storage_uri : `${mode}://${roomId || client.principalId}/${name}`));
    const tags = tagCtrl.getTagsString();
    const docSyntax = modal.querySelector("#am-doc-syntax")?.value || meta.syntax || "";

    const basePayload = {
      artifact_id: "",
      name,
      artifact_kind: resolvedKind,
      mime_type: resolvedMime,
      tags,
      description: meta.description || "",
      allow_copy: allowCopyVal,
      macro_class_path: meta.macro_class_path || "",
      content,
      metadata: {
        ...meta,
        ...(docSyntax ? { syntax: docSyntax } : {}),
        ...(effectiveContract?.subtype_id ? { subtype_id: effectiveContract.subtype_id } : {}),
        content
      }
    };
    if (!fitsEdgeRequest({ ...basePayload, owner_id: roomId || client.principalId, room_id: roomId || "", storage_uri: resolvedStorageUri })) {
      uiToast(`"${name}" exceeds the 32 MB edge request limit (16 MB per payload).`, "error");
      return;
    }

    // If creating a brand-new shareable file inside a Room, also save the master copy in Personal Storage so the user owns it
    if (!isEditing && mode === "room" && effectiveContract?.shareable !== false) {
      const personalPayload = {
        ...basePayload,
        owner_type: "principal",
        owner_id: client.principalId,
        class_path,
        storage_uri: selectedStorageUri || (String(content || "").startsWith("data:") ? content : `personal://${client.principalId}/${name}`),
        allow_copy: "true",
        macro_class_path: ""
      };
      try {
        const personalResp = await client.call("room/artifact/save", personalPayload);
        unwrapClientOrThrow(client, personalResp);
      } catch (err) {
        showPortalToast(err?.message || "Failed saving personal copy of artifact", true);
        return;
      }
    }

    const saveWf = (!isEditing && effectiveContract?.create_workflow && effectiveContract?.create_mode === "workflow" ? effectiveContract.create_workflow : "room.artifact.save").replace(/\./g, "/");
    try {
      const resp = await client.call(saveWf, {
        ...basePayload,
        artifact_id: isEditing ? existingArt.artifact_id : "",
        owner_type: isEditing ? existingArt.owner_type : (mode === "room" ? "room" : "principal"),
        owner_id: isEditing ? existingArt.owner_id : (mode === "room" ? roomId : client.principalId),
        ...(mode === "room" ? { room_id: roomId } : {}),
        class_path,
        storage_uri: resolvedStorageUri
      });
      const unwrapped = unwrapClientOrThrow(client, resp);
      if (isEditing && existingArt?.artifact_id) invalidateArtifact(existingArt.artifact_id);
      const savedOut = unwrapped?.artifact;
      if (savedOut && savedOut.artifact_id) primeArtifact(savedOut);
      modal.remove();
      bus.emit("artifacts:updated", mode === "room" ? { room_id: roomId } : undefined);
      if (onComplete) onComplete();
    } catch (err) {
      showPortalToast(err?.message || "Failed saving artifact", true);
    }
  });
}

export function mountScheduledTaskFields({ container, client, roomId = "" } = {}) {
  if (!container || typeof document === "undefined") return null;
  const clearDomChildren = (el) => {
    if (!el) return;
    if (typeof el.replaceChildren === "function") {
      el.replaceChildren();
      return;
    }
    while (el.firstChild || el.firstElementChild) {
      el.removeChild(el.firstChild || el.firstElementChild);
    }
  };
  clearDomChildren(container);

  const PINNED_WORKFLOWS = ["room.reminder.post", "room.agent.prompt"];
  let workflowList = [];
  let loaded = false;
  let selectedWfCp = "";
  let filterQuery = "";
  let isOpen = false;
  let highlightIdx = -1;
  let visibleOptions = [];
  let optionButtons = [];

  const titleLabel = domEl("label", {}, "Task Title");
  const titleInput = domEl("input", {
    type: "text",
    className: "am-st-title",
    placeholder: "e.g. Daily Standup Reminder"
  });

  const wfLabel = domEl("label", {}, "Target Workflow");
  const wfComboWrap = domEl("div", {
    className: "am-st-wf-combo",
    style: "position:relative;display:flex;flex-direction:column;gap:4px;"
  });
  const wfInputRow = domEl("div", {
    style: "position:relative;display:flex;align-items:center;"
  });
  const wfInput = domEl("input", {
    type: "text",
    className: "am-st-wf-input am-st-workflow",
    role: "combobox",
    "aria-autocomplete": "list",
    "aria-expanded": "false",
    placeholder: "Loading authorized workflows...",
    autocomplete: "off",
    style: "width:100%;padding-right:28px;"
  });
  const wfToggleBtn = domEl("button", {
    type: "button",
    className: "am-st-wf-toggle",
    title: "Show / filter workflows",
    "aria-label": "Toggle workflows list",
    style: "position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;padding:2px 4px;font-size:0.74rem;"
  }, "▾");
  wfInputRow.appendChild(wfInput);
  wfInputRow.appendChild(wfToggleBtn);

  const wfListbox = domEl("div", {
    className: "am-st-wf-listbox",
    role: "listbox",
    style: "display:none;max-height:220px;overflow-y:auto;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;padding:4px;flex-direction:column;gap:2px;"
  });
  wfComboWrap.appendChild(wfInputRow);
  wfComboWrap.appendChild(wfListbox);

  const kindRow = domEl("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:8px;" });
  const kindCol = domEl("div");
  kindCol.appendChild(domEl("label", {}, "Schedule Kind"));
  const kindSelect = domEl("select", { className: "am-st-kind" });
  kindSelect.appendChild(domEl("option", { value: "once" }, "One-Time (Run At)"));
  kindSelect.appendChild(domEl("option", { value: "cron" }, "Recurring (5-Field Cron)"));
  kindCol.appendChild(kindSelect);

  const tzCol = domEl("div");
  tzCol.appendChild(domEl("label", {}, "Timezone (IANA)"));
  let defaultTz = "UTC";
  try {
    defaultTz = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch (_) {}
  const tzInput = domEl("input", {
    type: "text",
    className: "am-st-tz",
    value: defaultTz,
    placeholder: "e.g. America/Los_Angeles"
  });
  tzCol.appendChild(tzInput);
  kindRow.appendChild(kindCol);
  kindRow.appendChild(tzCol);

  const onceWrap = domEl("div", { className: "am-st-once-wrap" });
  onceWrap.appendChild(domEl("label", {}, "Run At (Local Time)"));
  const runAtInput = domEl("input", {
    type: "datetime-local",
    className: "am-st-run-at"
  });
  onceWrap.appendChild(runAtInput);

  const cronWrap = domEl("div", {
    className: "am-st-cron-wrap",
    style: "display:none;flex-direction:column;gap:6px;"
  });
  const cronGrid = domEl("div", { style: "display:grid;grid-template-columns:1fr 110px;gap:8px;" });
  const cronExprCol = domEl("div");
  cronExprCol.appendChild(domEl("label", {}, "Cron Expression (min hour dom month dow)"));
  const cronInput = domEl("input", {
    type: "text",
    className: "am-st-cron",
    placeholder: "e.g. 0 9 * * 1-5",
    style: "font-family:monospace;"
  });
  cronExprCol.appendChild(cronInput);

  const maxRunsCol = domEl("div");
  maxRunsCol.appendChild(domEl("label", {}, "Max Runs (Opt.)"));
  const maxRunsInput = domEl("input", {
    type: "number",
    className: "am-st-max-runs",
    min: "1",
    placeholder: "Unlimited"
  });
  maxRunsCol.appendChild(maxRunsInput);
  cronGrid.appendChild(cronExprCol);
  cronGrid.appendChild(maxRunsCol);
  cronWrap.appendChild(cronGrid);

  const presetRow = domEl("div", { style: "display:flex;flex-wrap:wrap;gap:4px;" });
  const presets = [
    { label: "Every 15m", expr: "*/15 * * * *" },
    { label: "Hourly", expr: "0 * * * *" },
    { label: "Daily 09:00", expr: "0 9 * * *" },
    { label: "Weekdays 09:00", expr: "0 9 * * 1-5" }
  ];
  for (const p of presets) {
    const pBtn = domEl("button", {
      type: "button",
      className: "btn btn-xs btn-ghost",
      style: "font-size:0.68rem;padding:2px 7px;"
    }, p.label);
    pBtn.addEventListener("click", () => { cronInput.value = p.expr; });
    presetRow.appendChild(pBtn);
  }
  cronWrap.appendChild(presetRow);

  const paramsWrap = domEl("div", { className: "am-st-params-wrap", style: "display:flex;flex-direction:column;gap:6px;" });
  const errBox = domEl("div", {
    className: "am-st-error",
    style: "display:none;font-size:0.72rem;color:var(--status-danger);background:var(--status-danger-bg);border:1px solid var(--status-danger-border);padding:6px 8px;border-radius:5px;"
  });

  function setError(msg) {
    if (!msg) {
      errBox.style.display = "none";
      errBox.textContent = "";
    } else {
      errBox.style.display = "block";
      errBox.textContent = String(msg);
    }
  }

  function formatWfDisplay(w) {
    if (!w) return "";
    const cp = String(w.class_path || "").trim();
    const title = String(w.title || "").trim();
    return title ? `${title} (${cp})` : cp;
  }

  function selectedLabel() {
    if (!selectedWfCp) return "";
    const w = workflowList.find(item => item && item.class_path === selectedWfCp);
    return w ? formatWfDisplay(w) : selectedWfCp;
  }

  function matchesFilter(w, q) {
    const tokens = String(q || "").toLowerCase().trim().split(/\s+/).filter(Boolean);
    if (tokens.length === 0) return true;
    const hay = `${w.title || ""} ${w.class_path || ""} ${w.domain || ""}`.toLowerCase();
    return tokens.every(tok => hay.includes(tok));
  }

  function syncHighlightStyles() {
    optionButtons.forEach((btn, idx) => {
      const active = idx === highlightIdx;
      const isSelected = btn.getAttribute("data-wf-cp") === selectedWfCp;
      btn.setAttribute("aria-selected", active || isSelected ? "true" : "false");
      btn.style.background = active
        ? "var(--status-info-bg)"
        : (isSelected ? "var(--status-info-bg)" : "transparent");
      btn.style.borderColor = active ? "var(--status-info-border)" : "transparent";
    });
    const activeBtn = highlightIdx >= 0 ? optionButtons[highlightIdx] : null;
    if (activeBtn && typeof activeBtn.scrollIntoView === "function") {
      try { activeBtn.scrollIntoView({ block: "nearest" }); } catch (_) {}
    }
  }

  function openListbox() {
    isOpen = true;
    wfListbox.style.display = "flex";
    wfInput.setAttribute("aria-expanded", "true");
    renderWorkflowOptions();
  }

  function closeListbox({ restoreLabel = true } = {}) {
    isOpen = false;
    wfListbox.style.display = "none";
    wfInput.setAttribute("aria-expanded", "false");
    if (restoreLabel && selectedWfCp) {
      filterQuery = "";
      wfInput.value = selectedLabel();
    }
  }

  function selectWorkflow(cp) {
    const cleanCp = String(cp || "").trim();
    selectedWfCp = cleanCp;
    filterQuery = "";
    wfInput.value = selectedLabel();
    closeListbox({ restoreLabel: false });
    renderParamsForWorkflow();
  }

  function renderWorkflowOptions() {
    clearDomChildren(wfListbox);
    visibleOptions = [];
    optionButtons = [];

    const filtered = workflowList.filter(w => w && w.class_path && matchesFilter(w, filterQuery));
    if (filtered.length === 0) {
      highlightIdx = -1;
      wfListbox.appendChild(domEl("div", {
        className: "am-st-wf-empty",
        style: "padding:8px;font-size:0.72rem;color:var(--muted);"
      }, workflowList.length === 0 ? "No authorized HTTP workflows available." : "No workflows match your filter."));
      return;
    }

    const pinnedList = [];
    const byDomain = new Map();
    for (const cpPin of PINNED_WORKFLOWS) {
      const hit = filtered.find(w => w.class_path === cpPin);
      if (hit) pinnedList.push(hit);
    }
    for (const w of filtered) {
      if (PINNED_WORKFLOWS.includes(w.class_path)) continue;
      const dom = String(w.domain || w.class_path.split(".")[0] || "other").toLowerCase();
      if (!byDomain.has(dom)) byDomain.set(dom, []);
      byDomain.get(dom).push(w);
    }

    const appendSection = (heading, items) => {
      wfListbox.appendChild(domEl("div", {
        className: "am-st-wf-group-hdr",
        style: "padding:4px 8px 2px 8px;font-size:0.64rem;font-weight:700;text-transform:uppercase;letter-spacing:0.04em;color:var(--muted);"
      }, heading));
      for (const w of items) {
        const idx = visibleOptions.length;
        visibleOptions.push(w);
        const btn = domEl("button", {
          type: "button",
          role: "option",
          className: "am-st-wf-option",
          "data-wf-cp": w.class_path,
          style: "display:flex;justify-content:space-between;align-items:center;gap:8px;width:100%;text-align:left;padding:5px 8px;border:1px solid transparent;border-radius:4px;background:transparent;color:var(--text);cursor:pointer;font-size:0.74rem;"
        });
        const left = domEl("div", { style: "display:flex;flex-direction:column;min-width:0;" });
        left.appendChild(domEl("span", { style: "font-weight:600;color:var(--text);" }, String(w.title || w.class_path)));
        left.appendChild(domEl("span", { style: "font-family:monospace;font-size:0.67rem;color:var(--status-info);" }, String(w.class_path)));
        btn.appendChild(left);
        btn.appendChild(domEl("span", {
          style: "font-size:0.62rem;font-family:monospace;padding:1px 6px;border-radius:4px;background:var(--bg-subtle);color:var(--text-secondary);flex-shrink:0;"
        }, String(w.domain || w.class_path.split(".")[0] || "room")));
        btn.addEventListener("mouseenter", () => {
          highlightIdx = idx;
          syncHighlightStyles();
        });
        btn.addEventListener("click", (e) => {
          e.stopPropagation?.();
          selectWorkflow(w.class_path);
        });
        optionButtons.push(btn);
        wfListbox.appendChild(btn);
      }
    };

    if (pinnedList.length > 0) appendSection("Recommended", pinnedList);
    for (const dom of Array.from(byDomain.keys()).sort()) {
      const items = byDomain.get(dom).slice().sort((a, b) => String(a.class_path).localeCompare(String(b.class_path)));
      appendSection(dom, items);
    }

    if (highlightIdx < 0 || highlightIdx >= visibleOptions.length) {
      const curIdx = visibleOptions.findIndex(w => w.class_path === selectedWfCp);
      highlightIdx = curIdx >= 0 ? curIdx : 0;
    }
    syncHighlightStyles();
  }

  function syncScheduleInputs() {
    const isCron = kindSelect.value === "cron";
    onceWrap.style.display = isCron ? "none" : "block";
    cronWrap.style.display = isCron ? "flex" : "none";
  }

  function renderParamsForWorkflow() {
    clearDomChildren(paramsWrap);
    const wfCp = String(selectedWfCp || "").trim();
    if (wfCp === "room.reminder.post") {
      paramsWrap.appendChild(domEl("label", {}, "Reminder Message"));
      paramsWrap.appendChild(domEl("textarea", {
        className: "am-st-msg",
        rows: 3,
        placeholder: "What reminder message should be posted to the room?",
        style: "width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px;border-radius:6px;font-size:0.76rem;"
      }));
    } else if (wfCp === "room.agent.prompt") {
      paramsWrap.appendChild(domEl("label", {}, "Agent Prompt"));
      paramsWrap.appendChild(domEl("textarea", {
        className: "am-st-prompt",
        rows: 3,
        placeholder: "Instruction sent to the room assistant when triggered...",
        style: "width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px;border-radius:6px;font-size:0.76rem;"
      }));
    } else {
      const wfObj = workflowList.find(w => w && w.class_path === wfCp);
      const reqFields = Array.isArray(wfObj?.input_schema?.required) ? wfObj.input_schema.required : [];
      const propKeys = wfObj?.input_schema?.properties ? Object.keys(wfObj.input_schema.properties) : [];
      paramsWrap.appendChild(domEl("label", {}, "Context JSON"));
      if (propKeys.length > 0) {
        paramsWrap.appendChild(domEl("div", { style: "font-size:0.68rem;color:var(--muted);" }, `Schema keys: ${propKeys.join(", ")}${reqFields.length ? ` (required: ${reqFields.join(", ")})` : ""}`));
      }
      const starterObj = {};
      if (propKeys.includes("room_id") && roomId) starterObj.room_id = roomId;
      paramsWrap.appendChild(domEl("textarea", {
        className: "am-st-ctx-json",
        rows: 4,
        style: "width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px;border-radius:6px;font-family:monospace;font-size:0.74rem;"
      }, JSON.stringify(starterObj, null, 2)));
    }
  }

  wfInput.addEventListener("focus", () => {
    if (selectedWfCp && wfInput.value.trim() === selectedLabel()) {
      filterQuery = "";
    } else {
      filterQuery = wfInput.value;
    }
    highlightIdx = -1;
    openListbox();
  });

  wfInput.addEventListener("input", () => {
    filterQuery = wfInput.value;
    highlightIdx = 0;
    openListbox();
  });

  wfInput.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault?.();
      if (!isOpen) {
        openListbox();
      } else if (visibleOptions.length > 0) {
        highlightIdx = (highlightIdx + 1) % visibleOptions.length;
        syncHighlightStyles();
      }
    } else if (e.key === "ArrowUp") {
      e.preventDefault?.();
      if (!isOpen) {
        openListbox();
      } else if (visibleOptions.length > 0) {
        highlightIdx = highlightIdx <= 0 ? (visibleOptions.length - 1) : (highlightIdx - 1);
        syncHighlightStyles();
      }
    } else if (e.key === "Enter") {
      if (isOpen && visibleOptions.length > 0) {
        e.preventDefault?.();
        const pick = visibleOptions[Math.max(0, highlightIdx)] || visibleOptions[0];
        if (pick) selectWorkflow(pick.class_path);
      } else {
        const typed = String(wfInput.value || "").trim();
        const exact = workflowList.find(w => w && w.class_path === typed);
        if (exact) {
          e.preventDefault?.();
          selectWorkflow(exact.class_path);
        }
      }
    } else if (e.key === "Escape") {
      if (isOpen) {
        e.preventDefault?.();
        closeListbox({ restoreLabel: true });
      }
    }
  });

  wfToggleBtn.addEventListener("click", (e) => {
    e.stopPropagation?.();
    if (isOpen) {
      closeListbox({ restoreLabel: true });
    } else {
      filterQuery = "";
      wfInput.focus?.();
      openListbox();
    }
  });

  const isTargetInsideCombo = (target) => {
    if (!target) return false;
    if (typeof wfComboWrap.contains === "function") {
      try { if (wfComboWrap.contains(target)) return true; } catch (_) {}
    }
    let cur = target;
    while (cur) {
      if (cur === wfComboWrap) return true;
      cur = cur.parentNode;
    }
    return false;
  };

  const onDocClick = (e) => {
    if (!isOpen) return;
    if (!isTargetInsideCombo(e?.target)) {
      closeListbox({ restoreLabel: true });
    }
  };
  document.addEventListener?.("click", onDocClick);
  document.body?.addEventListener?.("click", onDocClick);

  kindSelect.addEventListener("change", syncScheduleInputs);

  container.appendChild(titleLabel);
  container.appendChild(titleInput);
  container.appendChild(wfLabel);
  container.appendChild(wfComboWrap);
  container.appendChild(kindRow);
  container.appendChild(onceWrap);
  container.appendChild(cronWrap);
  container.appendChild(paramsWrap);
  container.appendChild(errBox);
  syncScheduleInputs();
  renderParamsForWorkflow();

  async function loadWorkflows() {
    if (loaded) return;
    loaded = true;
    try {
      const resp = await client.call("room/schedule/list_workflows", {});
      const data = unwrapClientOrThrow(client, resp);
      const raw = data?.workflows || data?.result?.workflows || [];
      workflowList = Array.isArray(raw) ? raw.filter(w => w && w.class_path) : [];
      wfInput.placeholder = "Search workflows by title, class_path, or domain...";
      if (workflowList.length > 0) {
        const pinnedFirst = PINNED_WORKFLOWS.map(cp => workflowList.find(w => w.class_path === cp)).find(Boolean);
        selectedWfCp = String((pinnedFirst || workflowList[0]).class_path).trim();
        wfInput.value = selectedLabel();
      } else {
        selectedWfCp = "";
        wfInput.value = "";
        wfInput.placeholder = "-- No authorized HTTP workflows available --";
      }
      renderWorkflowOptions();
      renderParamsForWorkflow();
    } catch (err) {
      loaded = false;
      workflowList = [];
      selectedWfCp = "";
      wfInput.placeholder = "-- Failed loading workflows --";
      setError(err?.message || "Failed loading schedulable workflows.");
    }
  }

  function readAndValidate() {
    setError("");
    const title = String(titleInput.value || "").trim();
    const typed = String(wfInput.value || "").trim();
    const exactMatch = workflowList.find(w => w && (w.class_path === typed || formatWfDisplay(w) === typed));
    const wfCp = exactMatch ? String(exactMatch.class_path).trim() : (typed === selectedLabel() ? selectedWfCp : "");
    const schedKind = kindSelect.value === "cron" ? "cron" : "once";
    const tz = String(tzInput.value || "").trim();
    if (!title) return { ok: false, error: "Task title is required." };
    if (!wfCp) return { ok: false, error: "Select a valid target workflow." };
    if (!tz) return { ok: false, error: "Timezone is required." };

    let contextJson = {};
    if (wfCp === "room.reminder.post") {
      const msgEl = paramsWrap.querySelector(".am-st-msg");
      const msg = String(msgEl?.value || "").trim();
      if (!msg) return { ok: false, error: "Reminder message is required." };
      contextJson = { room_id: roomId, message: msg };
    } else if (wfCp === "room.agent.prompt") {
      const promptEl = paramsWrap.querySelector(".am-st-prompt");
      const pr = String(promptEl?.value || "").trim();
      if (!pr) return { ok: false, error: "Agent prompt is required." };
      contextJson = { room_id: roomId, prompt: pr };
    } else {
      const rawCtx = String(paramsWrap.querySelector(".am-st-ctx-json")?.value || "{}").trim();
      try {
        const parsed = rawCtx ? JSON.parse(rawCtx) : {};
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          return { ok: false, error: "Context JSON must be a JSON object." };
        }
        contextJson = parsed;
      } catch (_) {
        return { ok: false, error: "Invalid JSON syntax in Context JSON." };
      }
    }

    const payload = {
      room_id: roomId,
      title,
      schedule_kind: schedKind,
      timezone: tz,
      workflow_class_path: wfCp,
      context_json: contextJson
    };

    if (schedKind === "once") {
      const rawRunAt = String(runAtInput.value || "").trim();
      if (!rawRunAt) return { ok: false, error: "Run At date/time is required for One-Time schedules." };
      const d = new Date(rawRunAt);
      if (Number.isNaN(d.getTime())) return { ok: false, error: "Invalid Run At date/time." };
      payload.run_at = d.toISOString();
    } else {
      const expr = String(cronInput.value || "").trim();
      if (!expr || expr.split(/\s+/).length !== 5) {
        return { ok: false, error: "Valid 5-field cron expression is required." };
      }
      payload.cron_expression = expr;
      const rawMax = String(maxRunsInput.value || "").trim();
      if (rawMax) {
        const nMax = Number(rawMax);
        if (!Number.isInteger(nMax) || nMax < 1) {
          return { ok: false, error: "Max runs must be an integer >= 1." };
        }
        payload.max_runs = nMax;
      }
    }

    return { ok: true, payload };
  }

  function destroy() {
    document.removeEventListener?.("click", onDocClick);
    document.body?.removeEventListener?.("click", onDocClick);
  }

  return { loadWorkflows, readAndValidate, setError, destroy };
}

// ─── SHARED HYDRATION HELPERS FOR LIST -> DETAIL REFRESH ──────────────────
function resolveRefreshedArtifactSelection(prevArt, nextStub) {
  if (!nextStub) {
    return { artifact: null, needsHydration: false, forceRefresh: false };
  }
  if (!artifactNeedsHydration(nextStub)) {
    primeArtifact(nextStub);
    return { artifact: nextStub, needsHydration: false, forceRefresh: false };
  }
  const sameArtifact = Boolean(prevArt && prevArt.artifact_id === nextStub.artifact_id);
  const prevHasTs = sameArtifact && prevArt.updated_at !== undefined && prevArt.updated_at !== null;
  const nextHasTs = nextStub.updated_at !== undefined && nextStub.updated_at !== null;
  const updatedAtChanged = Boolean(
    sameArtifact && prevHasTs && nextHasTs && String(prevArt.updated_at) !== String(nextStub.updated_at)
  );
  const cached = !updatedAtChanged ? getCachedArtifact(nextStub.artifact_id, nextStub.updated_at) : null;
  if (cached) {
    return {
      artifact: mergeArtifactWithStub(nextStub, cached),
      needsHydration: false,
      forceRefresh: false
    };
  }
  if (sameArtifact && !updatedAtChanged && !artifactNeedsHydration(prevArt)) {
    const merged = mergeArtifactWithStub(nextStub, prevArt);
    primeArtifact(merged);
    return { artifact: merged, needsHydration: false, forceRefresh: false };
  }
  if (updatedAtChanged) {
    return { artifact: nextStub, needsHydration: true, forceRefresh: true };
  }
  const mergedStub = (sameArtifact && prevArt) ? mergeArtifactWithStub(nextStub, prevArt) : nextStub;
  return {
    artifact: mergedStub,
    needsHydration: artifactNeedsHydration(mergedStub),
    forceRefresh: false
  };
}

function createArtifactHydrator({ client, hasContainer, applyArtifact, render }) {
  let loadingId = null;
  let loadingForce = false;
  let hydrateSeq = 0;
  let inFlightKey = null;
  let inFlightPromise = null;

  return {
    isLoading(art) {
      return Boolean(
        art &&
        loadingId === art.artifact_id &&
        (loadingForce || artifactNeedsHydration(art))
      );
    },
    reset() {
      loadingId = null;
      loadingForce = false;
      inFlightKey = null;
      inFlightPromise = null;
      hydrateSeq++;
    },
    async ensureHydrated(art, { forceRefresh = false } = {}) {
      if (!art || !art.artifact_id) return art;
      const targetId = art.artifact_id;
      const versionTag = (art.updated_at !== undefined && art.updated_at !== null) ? String(art.updated_at) : "";
      const reqKey = `${targetId}::${versionTag}`;

      if (!forceRefresh) {
        const cached = getCachedArtifact(targetId, art.updated_at);
        if (cached) {
          const merged = mergeArtifactWithStub(art, cached);
          applyArtifact(merged);
          if (hasContainer()) render();
          return merged;
        }
        if (!artifactNeedsHydration(art)) {
          primeArtifact(art);
          return art;
        }
      }

      if (inFlightKey === reqKey && inFlightPromise) {
        return inFlightPromise;
      }

      loadingId = targetId;
      loadingForce = Boolean(forceRefresh);
      const seq = ++hydrateSeq;
      if (hasContainer()) render();

      inFlightKey = reqKey;
      inFlightPromise = (async () => {
        try {
          const full = await fetchArtifact(client, art, { forceRefresh });
          if (!hasContainer()) return full || art;
          if (full && full.artifact_id) {
            applyArtifact(full);
          }
          if (seq === hydrateSeq) {
            loadingId = null;
            loadingForce = false;
          }
          render();
          return full || art;
        } catch (_) {
          if (loadingId === targetId) {
            loadingId = null;
            loadingForce = false;
          }
          if (hasContainer() && seq === hydrateSeq) render();
          return art;
        } finally {
          if (inFlightKey === reqKey) {
            inFlightKey = null;
            inFlightPromise = null;
          }
        }
      })();
      return inFlightPromise;
    }
  };
}

// ─── 1. ROOM ARTIFACTS MODULE (ui.room.artifacts) ───────────────────────────
export function createRoomArtifactsModule({ client, bus }) {
  let container = null;
  let roomArtifacts = [];
  let personalArtifacts = [];
  let ownedMacros = [];
  let classCatalog = [];
  let artifactTypes = [];
  let catalogEntities = [];
  let selectedArtifact = null;
  let searchQuery = "";
  let categoryFilter = "all";
  let detachDropZone = null;
  let uploadingDrop = false;
  let currentRoomId = null;
  let loadedRoomId = null;
  let loadSeq = 0;
  let isLoadingRoom = false;
  const busUnsubs = [];

  const getLiveRoomId = () => bus.getState("activeRoomId") || bus.getState("activeRoom")?.room_id || null;

  const hydrator = createArtifactHydrator({
    client,
    hasContainer: () => Boolean(container),
    applyArtifact: (merged) => {
      const idx = roomArtifacts.findIndex(x => x.artifact_id === merged.artifact_id);
      if (idx >= 0) roomArtifacts[idx] = merged;
      if (selectedArtifact && selectedArtifact.artifact_id === merged.artifact_id) {
        selectedArtifact = merged;
      }
    },
    render: () => render()
  });

  function ensureRoomArtifactHydrated(art, opts) {
    return hydrator.ensureHydrated(art, opts);
  }

  function selectArtifactById(targetId) {
    if (!targetId) return false;
    const match = roomArtifacts.find(a =>
      String(a.artifact_id || "") === String(targetId) ||
      String(a.id || "") === String(targetId) ||
      a.class_path === targetId ||
      a.name === targetId
    );
    if (match) {
      const resolved = resolveRefreshedArtifactSelection(null, match);
      selectedArtifact = resolved.artifact;
      if (selectedArtifact) {
        const idx = roomArtifacts.findIndex(x => x.artifact_id === selectedArtifact.artifact_id);
        if (idx >= 0) roomArtifacts[idx] = selectedArtifact;
      }
      render();
      if (container) {
        const activeEl = Array.from(container.querySelectorAll("[data-art-id]")).find(el => el.dataset.artId === match.artifact_id);
        activeEl?.scrollIntoView({ block: "nearest" });
      }
      if (resolved.needsHydration) {
        void ensureRoomArtifactHydrated(selectedArtifact, { forceRefresh: resolved.forceRefresh });
      }
      return true;
    }
    return false;
  }

  // OS drag-and-drop: attach dropped files to the active room
  // (images -> room.artifact.upload_image, all other files -> room.artifact.save with owner_type "room")
  async function handleDroppedFiles(files) {
    const roomId = bus.getState("activeRoomId");
    if (!roomId) {
      showUploadToast("Select a room first, then drop files to attach them to its artifacts.", "error");
      return;
    }
    if (client.principalId === "guest" || client.role === "guest") {
      showUploadToast("Guests cannot upload artifacts.", "error");
      return;
    }
    if (uploadingDrop) {
      showUploadToast("An upload is already in progress — please wait.", "error");
      return;
    }
    uploadingDrop = true;
    const saved = [];
    const errors = [];
    showUploadToast(`⏳ Uploading ${files.length} file(s) to room artifacts...`);
    try {
      for (const file of files) {
        try {
          const staged = await readDroppedFile(file);
          const { artifact } = await saveStagedToRoom(client, roomId, staged);
          saved.push(artifact);
        } catch (err) {
          errors.push(err.message || `Failed uploading ${file.name}`);
        }
      }
    } finally {
      uploadingDrop = false;
    }
    if (saved.length) {
      // artifacts:refresh re-renders Room Artifacts / File Explorer / Chat listeners; the concurrent
      // room/artifact/list reads are de-duplicated by EdgeClient.call()
      bus.emit("artifacts:refresh");
      await loadArtifacts();
      const prevSelected = selectedArtifact;
      const last = saved[saved.length - 1];
      const lastMatch = roomArtifacts.find(a => a.artifact_id === last.artifact_id) || selectedArtifact;
      const resolved = resolveRefreshedArtifactSelection(prevSelected, lastMatch);
      selectedArtifact = resolved.artifact;
      if (resolved.needsHydration) {
        await ensureRoomArtifactHydrated(selectedArtifact, { forceRefresh: resolved.forceRefresh });
      } else {
        render();
      }
      showUploadToast(`✅ Uploaded ${saved.length} file(s) to room artifacts.`, "ok");
    }
    if (errors.length) showUploadToast(`⚠️ ${errors.join(" • ")}`, "error");
  }

  async function loadArtifacts(explicitRoomId = undefined) {
    const roomId = explicitRoomId !== undefined ? explicitRoomId : getLiveRoomId();
    const mySeq = ++loadSeq;
    const prevLoaded = loadedRoomId;
    const isRoomSwitch = Boolean(roomId && roomId !== prevLoaded);
    currentRoomId = roomId || null;
    if (!container) return;
    if (!roomId) {
      loadedRoomId = null;
      isLoadingRoom = false;
      roomArtifacts = [];
      selectedArtifact = null;
      hydrator.reset();
      render();
      return;
    }
    if (isRoomSwitch) {
      roomArtifacts = [];
      selectedArtifact = null;
      hydrator.reset();
      isLoadingRoom = true;
      render();
    }
    if (client.principalId === "guest" || client.role === "guest") {
      isLoadingRoom = false;
      loadedRoomId = roomId;
      personalArtifacts = [];
      ownedMacros = [];
      classCatalog = [];
      artifactTypes = [];
      catalogEntities = [];
      roomArtifacts = [];
      render();
      return;
    }
    const resp = await client.call("room/artifact/list", { room_id: roomId || "" });
    if (!container || mySeq !== loadSeq || roomId !== getLiveRoomId()) return;
    const data = client.unwrapResult(resp) || {};
    isLoadingRoom = false;
    loadedRoomId = roomId;
    personalArtifacts = Array.isArray(data.personal_artifacts) ? data.personal_artifacts : [];
    ownedMacros = Array.isArray(data.owned_macros) ? data.owned_macros : [];
    classCatalog = Array.isArray(data.class_catalog) ? data.class_catalog : [];
    artifactTypes = normalizeArtifactTypesList(data.artifact_types);
    catalogEntities = Array.isArray(data.entities) ? data.entities : [];
    const allRoomArts = Array.isArray(data.room_artifacts) ? data.room_artifacts : [];
    const baseRoomArts = roomId ? allRoomArts.filter(a => a.owner_id === roomId) : [];

    const activeRoom = bus.getState("activeRoom");
    const rawManifest = (typeof data.room_manifest === "object" && data.room_manifest !== null)
      ? data.room_manifest
      : (activeRoom && activeRoom.artifacts && typeof activeRoom.artifacts === "object" ? activeRoom.artifacts : {});

    const manifestArts = {};
    for (const [k, rawV] of Object.entries(rawManifest)) {
      let v = rawV;
      if (typeof v === "string") {
        try {
          v = JSON.parse(v);
        } catch (_) {}
      }
      if (v && typeof v === "object" && !v.remove) {
        manifestArts[k] = v;
      }
    }

    if (activeRoom && activeRoom.room_id === roomId) {
      activeRoom.artifacts = manifestArts;
    }

    const mergedRoomArts = baseRoomArts.map(a => {
      if (a.artifact_kind === "gameserver" || a.metadata?.type === "gameserver") {
        const slug = a.metadata?.slug || a.metadata?.game_slug || "";
        const engine = a.metadata?.engine || "";
        const mEntry = (slug && manifestArts[`gameserver:${slug}`]) ||
                       (a.metadata?.game_slug && manifestArts[`gameserver:${a.metadata.game_slug}`]) ||
                       (engine && manifestArts[`gameserver:${engine}`]) ||
                       null;
        if (mEntry && typeof mEntry === "object") {
          return {
            ...a,
            metadata: { ...a.metadata, ...mEntry }
          };
        }
      }
      return a;
    });
    for (const [fieldKey, mVal] of Object.entries(manifestArts)) {
      if (!fieldKey.startsWith("gameserver:") || !mVal || typeof mVal !== "object" || mVal.remove) continue;
      const slug = mVal.slug || fieldKey.slice("gameserver:".length);
      const alreadyPresent = mergedRoomArts.some(
        a =>
          (a.artifact_kind === "gameserver" || a.metadata?.type === "gameserver") &&
          (a.metadata?.slug === slug || a.metadata?.game_slug === slug || a.artifact_id === `art_gs_${roomId}_${slug}`)
      );
      if (!alreadyPresent) {
        mergedRoomArts.push({
          artifact_id: `art_gs_${roomId}_${slug}`,
          owner_type: "room",
          owner_id: roomId,
          created_by: "system",
          class_path: mVal.class_path || "gameserver.game",
          name: mVal.title || mVal.server_name || `Game Server (${slug})`,
          artifact_kind: "gameserver",
          storage_uri: `gameserver://${roomId}/${slug}`,
          mime_type: "application/x-flock-gameserver",
          size_bytes: 0,
          metadata: {
            ...mVal,
            type: "gameserver",
            slug,
            game_slug: mVal.game_slug || slug,
            allow_copy: false,
            tags: "gameserver"
          }
        });
      }
    }
    const isActiveItem = (item) => {
      const st = String(item?.metadata?.status || "active").toLowerCase();
      return st === "running" || st === "connected" || st === "online" || st === "active";
    };
    mergedRoomArts.sort((a, b) => Number(isActiveItem(b)) - Number(isActiveItem(a)));
    roomArtifacts = mergedRoomArts;
    const pendingArt = bus.getState("pendingArtifactSelect");
    if (pendingArt && pendingArt.artifactId) {
      if (!pendingArt.roomId || pendingArt.roomId === roomId) {
        if (selectArtifactById(pendingArt.artifactId)) {
          bus.setState("pendingArtifactSelect", null);
          return;
        }
      }
    }
    const prevSelected = selectedArtifact;
    let matchedStub = null;
    if (prevSelected) {
      const prevId = prevSelected.artifact_id;
      const prevSlug = prevSelected.metadata?.slug || prevSelected.metadata?.game_slug || "";
      matchedStub = roomArtifacts.find(a =>
        a.artifact_id === prevId ||
        (prevSlug && a.artifact_kind === "gameserver" && (a.metadata?.slug === prevSlug || a.metadata?.game_slug === prevSlug))
      ) || null;
    } else {
      const stickyAid = bus.getState("activeRoomArtifactId");
      if (stickyAid) {
        matchedStub = roomArtifacts.find(a => a.artifact_id === stickyAid) || null;
      }
    }
    const resolved = resolveRefreshedArtifactSelection(prevSelected, matchedStub);
    selectedArtifact = resolved.artifact;
    if (selectedArtifact) {
      const selIdx = roomArtifacts.findIndex(x => x.artifact_id === selectedArtifact.artifact_id);
      if (selIdx >= 0) roomArtifacts[selIdx] = selectedArtifact;
    }
    if (selectedArtifact && resolved.needsHydration) {
      await ensureRoomArtifactHydrated(selectedArtifact, { forceRefresh: resolved.forceRefresh });
      if (!container || mySeq !== loadSeq || roomId !== getLiveRoomId()) return;
    } else {
      render();
    }
  }

  function render() {
    if (!container) return;
    const prevOuter = container.querySelector(".ra-outer-scroller") || container.firstElementChild;
    const prevList = container.querySelector(".ra-list-scroller");
    const prevOuterScroll = prevOuter ? prevOuter.scrollTop : 0;
    const prevListScroll = prevList ? prevList.scrollTop : 0;
    const roomId = getLiveRoomId();
    const rawActive = bus.getState("activeRoom");
    const room = (rawActive && rawActive.room_id === roomId)
      ? rawActive
      : ((bus.getState("rooms", []) || []).find(r => r && r.room_id === roomId) || rawActive);

    const usedBytes = roomArtifacts.reduce((acc, a) => acc + Number(a.size_bytes || 0), 0);
    const quotaBytes = Number(roomArtifacts[0]?.room_quota_bytes || 104857600);
    const pct = Math.min(100, Math.round((usedBytes / Math.max(1, quotaBytes)) * 100));

    const isArtifactActive = (a) => {
      const st = String(a?.metadata?.status || "active").toLowerCase();
      return st === "running" || st === "connected" || st === "online" || st === "active";
    };
    const filtered = roomArtifacts.filter(a => {
      const contract = resolveArtifactContract(a, artifactTypes);
      const isServer = contract.category_tab === "servers";
      if (categoryFilter === "active" && !isArtifactActive(a)) return false;
      if (categoryFilter === "apps" && !isServer) return false;
      if (categoryFilter === "files" && isServer) return false;
      if (!searchQuery) return true;
      const q = searchQuery.toLowerCase();
      const tags = getTagsList(a.metadata?.tags).join(" ").toLowerCase();
      return a.name.toLowerCase().includes(q) || a.class_path.toLowerCase().includes(q) || tags.includes(q);
    });

    const listHtml = filtered.map(a => {
      const artContract = resolveArtifactContract(a, artifactTypes);
      const isGs = a.artifact_kind === "gameserver" || a.metadata?.type === "gameserver";
      const isFeed = a.artifact_kind === "feed_subscription" || a.metadata?.kind === "feed_subscription";
      const isSched = isScheduledTaskArtifact(a, artContract);
      const icon = isFeed ? "📡" : (isSched ? "⏰" : (artContract.icon || "📄"));
      const isSel = selectedArtifact && selectedArtifact.artifact_id === a.artifact_id;
      const isActive = isArtifactActive(a);
      const schedStatus = String(a.metadata?.status || "active").toUpperCase();
      const statusBadge = isFeed
        ? `<span class="tag-pill ra-feed-badge" style="font-size:0.59rem;padding:1px 6px;background:var(--accent-soft);color:var(--accent-text);white-space: nowrap; flex-shrink: 0; display: inline-flex; align-items: center; gap: 4px;">📡 FEED</span><span class="status-pill ${isActive ? "ok" : ""}" style="font-size:0.59rem;padding:1px 6px;white-space: nowrap; flex-shrink: 0;${isActive ? "" : "opacity:0.7;"}">${isActive ? "ACTIVE" : "PAUSED"}</span>`
        : (isSched
          ? `<span class="tag-pill ra-sched-badge" style="font-size:0.59rem;padding:1px 6px;background:var(--status-info-bg);color:var(--status-info);white-space: nowrap; flex-shrink: 0; display: inline-flex; align-items: center; gap: 4px;">⏰ SCHEDULE</span><span class="status-pill ${schedStatus === "ACTIVE" ? "ok" : (schedStatus === "FAILED" ? "err" : "")}" style="font-size:0.59rem;padding:1px 6px;white-space: nowrap; flex-shrink: 0;${schedStatus === "ACTIVE" ? "" : "opacity:0.8;"}">${escapeHtml(schedStatus)}</span>`
          : ((isGs || a.metadata?.status)
            ? `<span class="status-pill ${isActive ? "ok" : ""}" style="font-size:0.59rem;padding:0 5px;white-space: nowrap; flex-shrink: 0;${isActive ? "" : "opacity:0.7;"}">${isActive ? "ONLINE" : "STOPPED"}</span>`
            : ""));
      const tagPills = getTagsList(a.metadata?.tags)
        .map(t => `<span class="tag-pill" style="font-size:0.63rem;padding:0 5px;">#${escapeHtml(t)}</span>`)
        .join(" ");
      return `
        <div class="room-btn ra-art-item ${isSel ? "active" : ""}" draggable="true" data-art-id="${escapeHtml(a.artifact_id)}" style="flex-direction:column;align-items:flex-start;gap:4px;padding:7px 9px;">
          <div style="display:flex;width:100%;justify-content:space-between;align-items:center;gap:6px;">
            <span style="min-width:0;overflow-wrap:anywhere;">${icon} <b>${escapeHtml(a.name)}</b></span>
            <div style="display:inline-flex;align-items:center;gap:5px;flex-shrink:0;white-space:nowrap;">
              ${statusBadge}
              <small style="color:var(--muted);font-family:monospace;white-space:nowrap;flex-shrink:0;">${formatBytes(a.size_bytes)}</small>
            </div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center;">
            <span style="font-size:0.67rem;color:var(--accent-text);font-family:monospace;">${escapeHtml(a.class_path)}</span>
            ${tagPills}
          </div>
        </div>
      `;
    }).join("");

    const selMeta = parseArtifactMeta(selectedArtifact?.metadata);
    const selContract = selectedArtifact ? resolveArtifactContract(selectedArtifact, artifactTypes) : null;
    const isSelShareable = Boolean(selContract && selContract.shareable !== false);
    const canCopyPersonal = isSelShareable && (selMeta.allow_copy !== false || selectedArtifact?.created_by === client.principalId || client.role === "admin");
    const canEditOrDel = selectedArtifact && (selectedArtifact.created_by === client.principalId || client.role === "admin");
    const selIsGameserver = Boolean(selectedArtifact && (selectedArtifact.artifact_kind === "gameserver" || selMeta.type === "gameserver"));
    const selIsFeed = Boolean(selectedArtifact && (selectedArtifact.artifact_kind === "feed_subscription" || selMeta.kind === "feed_subscription"));
    const selIsSchedTask = Boolean(selectedArtifact && isScheduledTaskArtifact(selectedArtifact, selContract));
    const customButtonsHtml = selectedArtifact
      ? renderContractCustomButtons(selectedArtifact, selContract, { scope: "room", roomId: roomId || "", includeInvokeId: true })
      : "";

    const detailHtml = selectedArtifact ? `
      <div id="ra-detail-card" style="margin-top:6px;padding:10px;background:var(--bg-card);border:1px solid var(--border);border-radius:7px;display:flex;flex-direction:column;gap:6px;">
        <div class="flock-sticky-hdr" style="margin:-10px -10px 4px -10px;padding:8px 10px;">
          <b style="font-size:0.81rem;">${escapeHtml(selectedArtifact.name)}</b>
          <div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center;">
            ${customButtonsHtml}
            ${!isSelShareable ? "" : (canCopyPersonal ? `<button id="ra-save-personal-btn" class="btn btn-sm btn-ghost" type="button" style="display:inline-flex;align-items:center;gap:4px;" title="Save a copy of this room artifact into your Personal Storage">${iconSpanHtml("download", { size: 12 })} Save to My Storage</button>` : `<span style="font-size:0.68rem;color:var(--muted);display:inline-flex;align-items:center;gap:3px;">${iconSpanHtml("lock", { size: 11 })} Copy disabled</span>`)}
            ${canEditOrDel ? `${(selContract?.editable !== false && !selIsGameserver && !selIsFeed && !selIsSchedTask) ? `<button id="ra-edit-btn" class="btn btn-sm btn-ghost" type="button" style="display:inline-flex;align-items:center;" title="Edit artifact">${iconSpanHtml("edit", { size: 12 })}</button>` : ""}<button id="ra-del-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);display:inline-flex;align-items:center;" title="Delete artifact">${iconSpanHtml("trash", { size: 12 })}</button>` : ""}
            <button id="ra-close-preview-btn" class="btn btn-sm btn-ghost" type="button" title="Close preview">✕</button>
          </div>
        </div>
        <div style="font-size:0.69rem;color:var(--muted);font-family:monospace;">
          Owner: ${escapeHtml(selectedArtifact.created_by)} • Type: ${escapeHtml(selContract?.title || selectedArtifact.artifact_kind || "artifact")} • Shared Copy: ${!isSelShareable ? "Restricted (Subtype)" : (selMeta.allow_copy !== false ? "Allowed" : "Restricted")}
        </div>
        ${hydrator.isLoading(selectedArtifact)
          ? `<div style="padding:10px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.74rem;font-family:monospace;color:var(--muted);">⏳ Loading artifact payload...</div>`
          : renderArtifactBodyPreview(selectedArtifact, selContract)}
      </div>
    ` : "";

    const filterBtnsHtml = [
      { id: "all", label: "All" },
      { id: "active", label: `${iconSpanHtml("activity", { size: 11 })} Active` },
      { id: "apps", label: `${iconSpanHtml("cpu", { size: 11 })} Servers & Apps` },
      { id: "files", label: `${iconSpanHtml("folder", { size: 11 })} Files` },
    ].map(f => `<button type="button" class="btn btn-xs ${categoryFilter === f.id ? "" : "btn-ghost"}" data-ra-filter="${f.id}" style="padding:2px 8px;font-size:0.69rem;display:inline-flex;align-items:center;gap:4px;white-space:nowrap;">${f.label}</button>`).join("");

    container.innerHTML = `
      <div class="ra-outer-scroller" style="display:flex;flex-direction:column;height:100%;padding:0;gap:0;overflow-y:auto;overflow-x:hidden;min-width:0;box-sizing:border-box;">
        <div class="flock-sticky-hdr" style="margin:0;top:0;padding:10px 12px;background:var(--bg-panel);gap:8px;box-sizing:border-box;">
          <div style="min-width:0;flex:1;overflow:hidden;">
            <div style="font-size:0.74rem;font-weight:700;color:var(--text);display:flex;align-items:center;gap:5px;min-width:0;">${iconSpanHtml("box", { size: 13 })}<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${room ? escapeHtml(room.name.toUpperCase()) : "ROOM"} ARTIFACTS (${filtered.length})</span></div>
            <div style="font-size:0.67rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Storage: ${formatBytes(usedBytes)} / ${formatBytes(quotaBytes)} (${100 - pct}% free)</div>
          </div>
          <button id="ra-add-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ Add to Room</button>
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;padding:10px 12px;flex:1 1 auto;min-height:0;min-width:0;box-sizing:border-box;">
          <div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center;">
            ${filterBtnsHtml}
          </div>
          <div style="position:relative;display:flex;align-items:center;">
            <input id="ra-search" type="text" value="${escapeHtml(searchQuery)}" placeholder="Search room artifacts by name, class, or #tag..." style="width:100%;box-sizing:border-box;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 24px 5px 8px;border-radius:6px;font-size:0.76rem;" />
            ${searchQuery ? `<button type="button" id="ra-search-clear" title="Clear search" style="position:absolute;right:6px;background:transparent;border:none;color:var(--muted);cursor:pointer;font-size:0.88rem;padding:0 3px;">×</button>` : ""}
          </div>
          <div class="ra-list-scroller" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:4px;min-width:0;">
            ${listHtml || `<div style="color:var(--muted);font-size:0.77rem;padding:8px;">${isLoadingRoom ? "Loading room artifacts..." : 'No artifacts in this room yet. Click "+ Add to Room" to attach a file from your Personal Storage or publish a Workflow.'}</div>`}
          </div>
          ${detailHtml}
        </div>
      </div>
    `;
    hydrateSvgIcons(container);
    const nextOuter = container.querySelector(".ra-outer-scroller");
    const nextList = container.querySelector(".ra-list-scroller");
    if (nextOuter) nextOuter.scrollTop = prevOuterScroll;
    if (nextList) nextList.scrollTop = prevListScroll;

    container.querySelector("#ra-add-btn").addEventListener("click", () => {
      if (!roomId) { uiToast("Select a room first.", "warn"); return; }
      openRichArtifactModal({
        client, bus, mode: "room", roomId, roomName: room ? room.name : roomId,
        existingArt: null, personalArtifacts, ownedMacros, classCatalog, artifactTypes, catalogEntities,
        onComplete: loadArtifacts
      });
    });

    container.querySelectorAll("[data-ra-filter]").forEach(btn => {
      btn.addEventListener("click", () => {
        categoryFilter = btn.dataset.raFilter || "all";
        render();
      });
    });

    container.querySelector("#ra-search-clear")?.addEventListener("click", () => { searchQuery = ""; render(); });
    const sInput = container.querySelector("#ra-search");
    sInput.addEventListener("input", () => {
      searchQuery = sInput.value;
      render();
      const next = container.querySelector("#ra-search");
      if (next) { next.focus(); next.setSelectionRange(next.value.length, next.value.length); }
    });

    container.querySelectorAll(".ra-art-item[data-art-id]").forEach(el => {
      el.addEventListener("click", () => {
        if (selectedArtifact && selectedArtifact.artifact_id === el.dataset.artId) {
          selectedArtifact = null;
          hydrator.reset();
          bus.setState("activeRoomArtifactId", null);
          render();
        } else {
          const match = roomArtifacts.find(a => a.artifact_id === el.dataset.artId) || null;
          const resolved = resolveRefreshedArtifactSelection(null, match);
          selectedArtifact = resolved.artifact;
          bus.setState("activeRoomArtifactId", selectedArtifact ? selectedArtifact.artifact_id : null);
          if (selectedArtifact && resolved.needsHydration) {
            void ensureRoomArtifactHydrated(selectedArtifact, { forceRefresh: resolved.forceRefresh });
          } else {
            render();
          }
        }
      });
    });

    container.querySelector("#ra-detail-card")?.addEventListener("click", (e) => {
      e.stopPropagation();
    });

    container.querySelector("#ra-close-preview-btn")?.addEventListener("click", () => {
      selectedArtifact = null;
      bus.setState("activeRoomArtifactId", null);
      render();
    });

    const savePersonalBtn = container.querySelector("#ra-save-personal-btn");
    if (savePersonalBtn && selectedArtifact) {
      savePersonalBtn.addEventListener("click", async () => {
        try {
          const resp = await client.call("room/artifact/save_to_personal", { artifact_id: selectedArtifact.artifact_id });
          unwrapClientOrThrow(client, resp);
          bus.emit("artifacts:updated");
          showPortalToast(`Saved a copy of "${selectedArtifact.name}" to Personal Storage.`);
        } catch (err) {
          showPortalToast(err?.message || "Could not copy artifact to Personal Storage", true);
        }
      });
    }

    const editBtn = container.querySelector("#ra-edit-btn");
    if (editBtn && selectedArtifact) {
      editBtn.addEventListener("click", async () => {
        const hydrated = await ensureRoomArtifactHydrated(selectedArtifact);
        openRichArtifactModal({
          client, bus, mode: "room", roomId, roomName: room ? room.name : roomId,
          existingArt: hydrated || selectedArtifact, personalArtifacts, ownedMacros, classCatalog, artifactTypes, catalogEntities,
          onComplete: loadArtifacts
        });
      });
    }

    const delBtn = container.querySelector("#ra-del-btn");
    if (delBtn && selectedArtifact) {
      delBtn.addEventListener("click", async () => {
        const okDel = await uiConfirm({
          title: "Remove Room Artifact",
          message: `Remove "${selectedArtifact.name}" from this room?`,
          confirmLabel: "Remove",
          danger: true
        });
        if (!okDel) return;
        const { meta, gameSlug: slug, roomId: gsRoom } = extractGameServerFields(selectedArtifact, { roomId });
        const isGs = selectedArtifact.artifact_kind === "gameserver" || meta.type === "gameserver";
        const st = String(meta.status || "").toLowerCase();
        const rId = gsRoom || selectedArtifact.owner_id || roomId;
        if (isGs && slug && (st === "running" || st === "connected" || st === "online")) {
          try {
            const stopResp = await client.call("gameserver/instance/stop", { room_id: rId, game_slug: slug });
            unwrapClientOrThrow(client, stopResp);
          } catch (stopErr) {
            console.warn("gameserver pre-delete stop warning:", stopErr);
          }
        }
        const delId = selectedArtifact.artifact_id;
        try {
          const delResp = await client.call("room/artifact/delete", { artifact_id: delId, room_id: rId });
          unwrapClientOrThrow(client, delResp);
          markArtifactDeleted(delId);
          selectedArtifact = null;
          await loadArtifacts();
          bus.emit("artifacts:deleted", { artifact_id: delId, room_id: rId });
          bus.emit("artifacts:updated");
          bus.emit("skills:updated");
          showPortalToast("Removed artifact.");
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting artifact", true);
        }
      });
    }

    attachGameServerCardHandlers(container, { client, bus, onUpdated: loadArtifacts, currentRoomId, catalogEntities });
    attachContractCustomButtons(container, {
      art: selectedArtifact,
      contract: selContract,
      client,
      bus,
      roomId: roomId || "",
      scope: "room",
      onUpdated: loadArtifacts
    });
    attachFunctionalViewerHandlers(container, {
      art: selectedArtifact,
      contract: selContract,
      client,
      bus,
      roomId: roomId || "",
      scope: "room",
      onUpdated: loadArtifacts
    });
  }

  return {
    mount(el) {
      container = el;
      busUnsubs.push(bus.on("state:activeRoomId", (newId) => {
        const targetId = newId !== undefined ? (newId || null) : getLiveRoomId();
        if (!targetId) {
          currentRoomId = null;
          loadArtifacts(null);
        } else if (targetId !== currentRoomId) {
          currentRoomId = targetId;
          loadArtifacts(targetId);
        }
      }));
      busUnsubs.push(bus.on("state:activeRoom", (newRoom) => {
        const targetId = newRoom?.room_id || getLiveRoomId();
        if (targetId && targetId !== currentRoomId) {
          currentRoomId = targetId;
          loadArtifacts(targetId);
        }
      }));
      const onArtifactRefreshEv = (ev) => {
        const liveId = getLiveRoomId();
        if (ev?.room_id && liveId && ev.room_id !== liveId) return;
        if (ev?.artifact_id) invalidateArtifact(ev.artifact_id);
        if (liveId) invalidateArtifactsForRoom(liveId);
        loadArtifacts(liveId);
      };
      busUnsubs.push(bus.on("artifacts:updated", onArtifactRefreshEv));
      busUnsubs.push(bus.on("artifacts:refresh", onArtifactRefreshEv));
      busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED", onArtifactRefreshEv));
      busUnsubs.push(bus.on("room:manifest_updated", onArtifactRefreshEv));
      busUnsubs.push(bus.on("artifact:select_by_id", (payload) => {
        const artId = (typeof payload === "object" && payload !== null) ? (payload.artifactId || payload.id || "") : String(payload || "");
        const targetRoomId = (typeof payload === "object" && payload !== null) ? payload.roomId : null;
        const curRoomId = bus.getState("activeRoomId");
        if (targetRoomId && targetRoomId !== curRoomId) {
          bus.setState("pendingArtifactSelect", { artifactId: artId, roomId: targetRoomId });
          bus.setState("activeRoomId", targetRoomId);
          bus.emit("state:activeRoomId", targetRoomId);
          return;
        }
        if (selectArtifactById(artId)) {
          bus.setState("pendingArtifactSelect", null);
        } else {
          bus.setState("pendingArtifactSelect", { artifactId: artId, roomId: targetRoomId });
        }
      }));
      detachDropZone = attachFileDropZone({
        host: container,
        label: "📥 Drop files to upload to artifacts",
        onFiles: handleDroppedFiles
      });
      loadArtifacts();
    },
    unmount() {
      ++loadSeq;
      hydrator.reset();
      if (detachDropZone) detachDropZone();
      detachDropZone = null;
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}

// ─── 2. FILE EXPLORER MODULE (ui.system.file_explorer) ──────────────────────
export function createFileExplorerModule({ client, bus }) {
  let container = null;
  let personalArtifacts = [];
  let personalQuota = { used_bytes: 0, quota_bytes: 52428800 };
  let roomArtifacts = [];
  let ownedMacros = [];
  let classCatalog = [];
  let artifactTypes = [];
  let catalogEntities = [];
  let activeScope = bus.getState("feActiveScope") || bus.getState("activeArtifactScope") || "personal";
  const savedFeFolders = bus.getState("feExpandedFolders");
  const expandedFeFolders = new Set(Array.isArray(savedFeFolders) ? savedFeFolders : ["personal", "rooms"]);
  let selectedArt = null;
  let detachDropZone = null;
  let uploadingDrop = false;
  let savedFeedbackAid = null;
  let savedFeedbackTimer = null;
  const busUnsubs = [];

  const feHydrator = createArtifactHydrator({
    client,
    hasContainer: () => Boolean(container),
    applyArtifact: (merged) => {
      const pIdx = personalArtifacts.findIndex(x => x.artifact_id === merged.artifact_id);
      if (pIdx >= 0) personalArtifacts[pIdx] = merged;
      const rIdx = roomArtifacts.findIndex(x => x.artifact_id === merged.artifact_id);
      if (rIdx >= 0) roomArtifacts[rIdx] = merged;
      if (selectedArt && selectedArt.artifact_id === merged.artifact_id) selectedArt = merged;
    },
    render: () => render()
  });

  function ensureFeArtifactHydrated(art, opts) {
    return feHydrator.ensureHydrated(art, opts);
  }

  function persistFeFolders() {
    bus.setState("feExpandedFolders", Array.from(expandedFeFolders));
  }

  function setActiveScope(nextScope) {
    activeScope = nextScope || "personal";
    bus.setState("feActiveScope", activeScope);
    bus.setState("activeArtifactScope", activeScope);
  }

  function markSavedFeedback(aid) {
    savedFeedbackAid = aid || null;
    if (savedFeedbackTimer) clearTimeout(savedFeedbackTimer);
    savedFeedbackTimer = setTimeout(() => {
      savedFeedbackAid = null;
      savedFeedbackTimer = null;
      const btn = container?.querySelector("#fe-save-edit-btn");
      if (btn && btn.isConnected && selectedArt) {
        const selMetaObj = (typeof selectedArt.metadata === "string")
          ? (() => { try { return JSON.parse(selectedArt.metadata); } catch (_) { return {}; } })()
          : (selectedArt.metadata || {});
        const selIsGs = selectedArt.artifact_kind === "gameserver" || selMetaObj.type === "gameserver";
        btn.innerHTML = selIsGs ? "💾 Save Metadata" : "💾 Save Content";
        btn.style.color = "";
        btn.style.borderColor = "";
        btn.disabled = false;
      }
    }, 1800);
  }

  // OS drag-and-drop: Personal scope -> caller's Personal Storage (owner_type "principal");
  // a Room Repository folder -> attach to that room (images via room.artifact.upload_image, files via room.artifact.save)
  async function handleDroppedFiles(files) {
    if (client.principalId === "guest" || client.role === "guest") {
      showUploadToast("Guests cannot upload artifacts.", "error");
      return;
    }
    if (uploadingDrop) {
      showUploadToast("An upload is already in progress — please wait.", "error");
      return;
    }
    const scope = activeScope;
    const isPersonal = scope === "personal";
    const rooms = bus.getState("rooms", []) || [];
    const room = isPersonal ? null : rooms.find(r => r.room_id === scope);
    const destLabel = isPersonal ? "My Personal Storage" : `room "${room ? room.name : scope}"`;
    uploadingDrop = true;
    const saved = [];
    const errors = [];
    let projectedUsed = Number(personalQuota.used_bytes || 0);
    const personalLimit = Number(personalQuota.quota_bytes || 52428800);
    showUploadToast(`⏳ Uploading ${files.length} file(s) to ${destLabel}...`);
    try {
      for (const file of files) {
        try {
          const staged = await readDroppedFile(file);
          if (isPersonal) {
            const approxBytes = staged.kind === "image" ? staged.data_url.length : String(staged.content || "").length;
            if (projectedUsed + approxBytes > personalLimit) {
              throw new Error(`"${file.name}" would exceed your personal storage quota (${formatBytes(personalLimit)}).`);
            }
            saved.push(await saveStagedFileArtifact(client, { ownerType: "principal", ownerId: client.principalId, staged }));
            projectedUsed += approxBytes;
          } else {
            const { artifact } = await saveStagedToRoom(client, scope, staged);
            saved.push(artifact);
          }
        } catch (err) {
          errors.push(err.message || `Failed uploading ${file.name}`);
        }
      }
    } finally {
      uploadingDrop = false;
    }
    if (saved.length) {
      bus.emit("artifacts:refresh");
      await refreshAll();
      const prevSelectedArt = selectedArt;
      const last = saved[saved.length - 1];
      const lastMatch = getActiveList().find(a => a.artifact_id === last.artifact_id) || selectedArt;
      const resolved = resolveRefreshedArtifactSelection(prevSelectedArt, lastMatch);
      selectedArt = resolved.artifact;
      if (resolved.needsHydration) {
        await ensureFeArtifactHydrated(selectedArt, { forceRefresh: resolved.forceRefresh });
      } else {
        render();
      }
      showUploadToast(`✅ Uploaded ${saved.length} file(s) to ${destLabel}.`, "ok");
    }
    if (errors.length) showUploadToast(`⚠️ ${errors.join(" • ")}`, "error");
  }

  function selectArtifactById(targetId, scope = null) {
    if (!targetId) return false;
    if (scope) {
      if (scope.startsWith("room:")) setActiveScope(scope.slice(5));
      else if (scope.startsWith("user:") || scope.startsWith("principal:")) setActiveScope("personal");
      else setActiveScope(scope);
    }
    const isMatch = (a) =>
      String(a.artifact_id || "") === String(targetId) ||
      String(a.id || "") === String(targetId) ||
      a.class_path === targetId ||
      a.name === targetId;

    let match = getActiveList().find(isMatch);
    if (!match) {
      const all = personalArtifacts.concat(roomArtifacts);
      match = all.find(isMatch);
      if (match) {
        setActiveScope(match.owner_type === "room" ? match.owner_id : "personal");
      }
    }
    if (match) {
      const resolved = resolveRefreshedArtifactSelection(null, match);
      selectedArt = resolved.artifact;
      bus.setState("activeArtifactId", match.artifact_id);
      render();
      if (container) {
        const activeRow = Array.from(container.querySelectorAll(".fe-row")).find(el => el.dataset.aid === match.artifact_id);
        activeRow?.scrollIntoView({ block: "nearest" });
      }
      if (resolved.needsHydration) {
        void ensureFeArtifactHydrated(selectedArt, { forceRefresh: resolved.forceRefresh });
      }
      return true;
    }
    return false;
  }

  async function refreshAll() {
    if (!container) return;
    if (client.principalId === "guest" || client.role === "guest") {
      personalArtifacts = [];
      personalQuota = { used_bytes: 0, quota_bytes: 52428800 };
      roomArtifacts = [];
      ownedMacros = [];
      classCatalog = [];
      artifactTypes = [];
      catalogEntities = [];
      selectedArt = null;
      render();
      return;
    }
    const resp = await client.call("room/artifact/list", { room_id: "" });
    const data = client.unwrapResult(resp) || {};
    personalArtifacts = Array.isArray(data.personal_artifacts) ? data.personal_artifacts : [];
    personalQuota = data.personal_quota || { used_bytes: 0, quota_bytes: 52428800 };
    roomArtifacts = Array.isArray(data.room_artifacts) ? data.room_artifacts : [];
    ownedMacros = Array.isArray(data.owned_macros) ? data.owned_macros : [];
    classCatalog = Array.isArray(data.class_catalog) ? data.class_catalog : [];
    artifactTypes = normalizeArtifactTypesList(data.artifact_types);
    catalogEntities = Array.isArray(data.entities) ? data.entities : [];

    const pendingArt = bus.getState("pendingArtifactSelect");
    if (pendingArt && pendingArt.artifactId) {
      if (selectArtifactById(pendingArt.artifactId, pendingArt.scope || (pendingArt.roomId ? `room:${pendingArt.roomId}` : null))) {
        bus.setState("pendingArtifactSelect", null);
        return;
      }
    }

    const currentList = getActiveList();
    const prevSelectedArt = selectedArt;
    let matchedStub = null;
    if (prevSelectedArt) {
      const prevId = prevSelectedArt.artifact_id;
      const prevSlug = prevSelectedArt.metadata?.slug || prevSelectedArt.metadata?.game_slug || "";
      matchedStub = currentList.find(a =>
        a.artifact_id === prevId ||
        (prevSlug && (a.artifact_kind === "gameserver" || a.metadata?.type === "gameserver") && (a.metadata?.slug === prevSlug || a.metadata?.game_slug === prevSlug))
      ) || null;
    } else {
      const stickyAid = bus.getState("activeArtifactId");
      if (stickyAid) {
        matchedStub =
          currentList.find(a => a.artifact_id === stickyAid) ||
          personalArtifacts.concat(roomArtifacts).find(a => a.artifact_id === stickyAid) ||
          null;
      }
    }
    const resolved = resolveRefreshedArtifactSelection(prevSelectedArt, matchedStub);
    selectedArt = resolved.artifact;
    if (selectedArt) {
      const pIdx = personalArtifacts.findIndex(x => x.artifact_id === selectedArt.artifact_id);
      if (pIdx >= 0) personalArtifacts[pIdx] = selectedArt;
      const rIdx = roomArtifacts.findIndex(x => x.artifact_id === selectedArt.artifact_id);
      if (rIdx >= 0) roomArtifacts[rIdx] = selectedArt;
    }
    if (selectedArt && resolved.needsHydration) {
      await ensureFeArtifactHydrated(selectedArt, { forceRefresh: resolved.forceRefresh });
    } else {
      render();
    }
  }

  function getActiveList() {
    if (activeScope === "personal") return personalArtifacts;
    return roomArtifacts.filter(a => a.owner_id === activeScope);
  }

  function getActiveQuotaStats() {
    if (activeScope === "personal") {
      const used = Number(personalQuota.used_bytes || 0);
      const quota = Number(personalQuota.quota_bytes || 52428800);
      return { used, quota, remaining: Math.max(0, quota - used) };
    }
    const list = getActiveList();
    const used = list.reduce((acc, a) => acc + Number(a.size_bytes || 0), 0);
    const quota = Number(list[0]?.room_quota_bytes || 104857600);
    return { used, quota, remaining: Math.max(0, quota - used) };
  }

  function render() {
    if (!container) return;
    const prevSidebar = container.querySelector(".fe-sidebar-scroller");
    const prevTable = container.querySelector(".fe-table-scroller");
    const prevSidebarScroll = prevSidebar ? prevSidebar.scrollTop : 0;
    const prevTableScroll = prevTable ? prevTable.scrollTop : 0;
    const rooms = bus.getState("rooms", []) || [];
    const list = getActiveList();
    const qStats = getActiveQuotaStats();
    const pct = Math.min(100, Math.round((qStats.used / Math.max(1, qStats.quota)) * 100));

    const roomFoldersHtml = rooms.map(r => {
      const count = roomArtifacts.filter(a => a.owner_id === r.room_id).length;
      const isAct = activeScope === r.room_id;
      return `
        <button class="room-btn ${isAct ? "active" : ""}" data-scope="${escapeHtml(r.room_id)}">
          <span style="display:inline-flex;align-items:center;gap:5px;min-width:0;overflow:hidden;"><span style="flex-shrink:0;display:inline-flex;">${iconSpanHtml("folder", { size: 13 })}</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(r.name)}</span></span>
          <small style="color:var(--muted);">${count}</small>
        </button>
      `;
    }).join("");

    const filesHtml = list.map(a => {
      const isSel = selectedArt && selectedArt.artifact_id === a.artifact_id;
      const artContract = resolveArtifactContract(a, artifactTypes);
      const icon = artContract.icon || "📄";
      const tags = getTagsList(a.metadata?.tags)
        .map(t => `<span class="tag-pill" style="font-size:0.63rem;padding:0 5px;">#${escapeHtml(t)}</span>`)
        .join(" ");
      return `
        <tr class="fe-row ${isSel ? "active" : ""}" data-aid="${escapeHtml(a.artifact_id)}" draggable="true" style="cursor:pointer;background:${isSel ? "var(--accent-soft)" : "transparent"};">
          <td>${icon} <b>${escapeHtml(a.name)}</b></td>
          <td style="font-family:monospace;font-size:0.73rem;color:var(--accent-text);">${escapeHtml(a.class_path)}</td>
          <td>${tags || `<span style="color:var(--muted);font-size:0.7rem;">—</span>`}</td>
          <td style="font-family:monospace;font-size:0.72rem;color:var(--muted);">${formatBytes(a.size_bytes)}</td>
          <td style="font-family:monospace;font-size:0.71rem;color:var(--muted);">${formatDateTime(a.updated_at)}</td>
        </tr>
      `;
    }).join("");

    const roomOptions = rooms.map(r => `<option value="${escapeHtml(r.room_id)}">${escapeHtml(r.name)}</option>`).join("");

    const selMeta = selectedArt ? parseArtifactMeta(selectedArt.metadata) : {};
    const selContract = selectedArt ? resolveArtifactContract(selectedArt, artifactTypes) : null;
    const selShareable = Boolean(selContract && selContract.shareable !== false);
    const canShareCopy = selShareable && (selMeta.allow_copy !== false || selectedArt?.created_by === client.principalId || client.role === "admin");

    // Sharing controls depend on whether viewing Personal Storage vs Room Repository and contract shareable flag
    const shareActionHtml = !selectedArt
      ? ""
      : (!selShareable
        ? `<span style="font-size:0.68rem;color:var(--muted);">🔒 Not shareable</span>`
        : (activeScope === "personal" ? `
            <select id="fe-copy-target" style="background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:3px 6px;border-radius:5px;font-size:0.73rem;">
              ${roomOptions}
            </select>
            <button id="fe-copy-room-btn" class="btn btn-sm btn-ghost" type="button" title="Add a copy of your personal artifact to the selected room">📤 Add to Room</button>
          ` : (canShareCopy ? `
            <button id="fe-save-personal-btn" class="btn btn-sm btn-ghost" type="button" title="Save a copy of this room artifact to your Personal Storage">📥 Save to My Personal Storage</button>
          ` : `<span style="font-size:0.68rem;color:var(--muted);">🔒 Copy disabled</span>`)));

    const selIsGameserver = selectedArt && (selectedArt.artifact_kind === "gameserver" || selMeta.type === "gameserver");
    const selIsImage = selectedArt && ((String(selectedArt.mime_type || "").startsWith("image/")) || selectedArt.artifact_kind === "image");
    const selViewer = selContract?.viewer || "document";
    const showFeTextEditor = Boolean(
      selectedArt && !selIsImage &&
      (selIsGameserver || (selViewer === "document" && selContract?.editable !== false))
    );
    const isJustSaved = Boolean(selectedArt && savedFeedbackAid && savedFeedbackAid === selectedArt.artifact_id);
    const feContractButtonsHtml = selectedArt
      ? renderContractCustomButtons(selectedArt, selContract, {
          scope: activeScope === "personal" ? "personal" : "room",
          roomId: activeScope === "personal" ? "" : activeScope
        })
      : "";

    const selIsHydrating = feHydrator.isLoading(selectedArt);
    const inspectorHtml = selectedArt ? `
      <div style="border-top:1px solid var(--border);padding:10px;background:var(--bg-card);display:flex;flex-direction:column;gap:8px;">
        <div class="flock-sticky-hdr" style="margin:-10px -10px 0 -10px;padding:8px 10px;">
          <div>
            <b>${escapeHtml(selectedArt.name)}</b>
            <span style="font-family:monospace;font-size:0.72rem;color:var(--muted);margin-left:8px;">(${escapeHtml(selectedArt.class_path)})</span>
          </div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            ${feContractButtonsHtml ? `<span id="fe-contract-actions" style="display:inline-flex;gap:4px;align-items:center;flex-wrap:wrap;">${feContractButtonsHtml}</span>` : ""}
            ${shareActionHtml}
            <button id="fe-edit-meta-btn" class="btn btn-sm btn-ghost" type="button">✏️ Metadata / Tags</button>
            ${showFeTextEditor ? `<button id="fe-save-edit-btn" class="btn btn-sm" type="button" ${selIsHydrating ? "disabled" : ""} style="${isJustSaved ? "color:var(--status-success);border-color:var(--status-success);" : ""}">${isJustSaved ? "✓ Saved!" : (selIsGameserver ? "💾 Save Metadata" : "💾 Save Content")}</button>` : ""}
            <button id="fe-del-btn" class="btn btn-sm btn-ghost" type="button" style="color:var(--status-danger);">🗑️</button>
            <button id="fe-close-preview-btn" class="btn btn-sm btn-ghost" type="button" title="Close preview">✕</button>
          </div>
        </div>
        ${selIsHydrating
          ? `<div style="padding:10px;background:var(--bg-code);border:1px solid var(--border);border-radius:5px;font-size:0.75rem;font-family:monospace;color:var(--muted);">⏳ Loading artifact payload...</div>`
          : renderArtifactBodyPreview(selectedArt, selContract)}
        ${(!showFeTextEditor || selIsHydrating) ? "" : `
          <div style="font-size:0.68rem;color:var(--muted);margin-top:2px;">${selIsGameserver ? "Edit Game Server Metadata (JSON):" : "Edit Content / Body:"}</div>
          <textarea id="fe-editor" rows="${selIsGameserver ? 6 : 6}" style="width:100%;background:var(--bg-code);border:1px solid var(--border);color:var(--text);padding:8px;border-radius:6px;font-family:monospace;font-size:0.78rem;">${escapeHtml(selIsGameserver ? JSON.stringify(selMeta, null, 2) : (selMeta.content || ""))}</textarea>
        `}
      </div>
    ` : "";

    container.innerHTML = `
      <div style="display:flex;flex:1 1 auto;height:100%;min-height:0;min-width:0;overflow:hidden;">
        <div class="fe-sidebar-scroller" style="width:215px;flex-shrink:0;border-right:1px solid var(--border);padding:0;display:flex;flex-direction:column;gap:0;overflow:hidden;">
          <div class="flock-pane-hdr--rail">
            <span class="flock-pane-hdr-label">${iconSpanHtml("folder", { size: 14 })} STORAGE</span>
          </div>
          <div style="flex:1;min-height:0;overflow-y:auto;padding:8px 10px;display:flex;flex-direction:column;gap:6px;">
          <details class="fe-folder" data-folder="personal" ${expandedFeFolders.has("personal") ? "open" : ""}>
            <summary class="sec-hdr" style="cursor:pointer;user-select:none;list-style:none;"><span>${expandedFeFolders.has("personal") ? "▾" : "▸"} PERSONAL STORAGE</span></summary>
            <div style="display:flex;flex-direction:column;gap:4px;margin-top:4px;">
              <button class="room-btn ${activeScope === "personal" ? "active" : ""}" data-scope="personal">
                <span>${iconSpanHtml("folder", { size: 13 })} My Personal Artifacts</span>
                <small style="color:var(--muted);">${personalArtifacts.length}</small>
              </button>
            </div>
          </details>
          <details class="fe-folder" data-folder="rooms" ${expandedFeFolders.has("rooms") ? "open" : ""} style="margin-top:8px;">
            <summary class="sec-hdr" style="cursor:pointer;user-select:none;list-style:none;"><span>${expandedFeFolders.has("rooms") ? "▾" : "▸"} ROOM REPOSITORIES</span></summary>
            <div style="display:flex;flex-direction:column;gap:4px;margin-top:4px;">
              ${roomFoldersHtml}
            </div>
          </details>
          </div>
        </div>
        <div style="flex:1;display:flex;flex-direction:column;min-width:0;min-height:0;overflow:hidden;">
          <div class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:0;top:0;padding:8px 14px;">
            <div>
              <div class="flock-pane-hdr-title">
                ${iconSpanHtml("folder", { size: 15 })} ${activeScope === "personal" ? "My Personal Storage" : "Room Artifact Repository"}
              </div>
              <div class="quota-bar-wrap" style="margin-top:3px;">
                <div style="font-size:0.68rem;color:var(--muted);font-family:monospace;">
                  Used: ${formatBytes(qStats.used)} / ${formatBytes(qStats.quota)} (${formatBytes(qStats.remaining)} remaining)
                </div>
                <div class="quota-track"><div class="quota-fill" style="width:${pct}%;"></div></div>
              </div>
            </div>
            <div style="display:flex;gap:6px;">
              <button id="fe-new-file-btn" class="btn btn-sm" type="button">+ New Artifact</button>
              <button id="fe-refresh-btn" class="btn btn-sm btn-ghost" type="button" title="Refresh">${iconSpanHtml("refresh-cw", { size: 13 })}</button>
            </div>
          </div>
          <div class="fe-table-scroller" style="flex:1;min-height:0;overflow-y:auto;overflow-x:auto;padding:8px 12px;">
            <table class="data-table">
              <thead>
                <tr><th>Name</th><th>Class Path</th><th>Tags</th><th>Size</th><th>Updated</th></tr>
              </thead>
              <tbody>
                ${filesHtml || `<tr><td colspan="5" style="color:var(--muted);padding:14px;">No artifacts in this location yet. Click "+ New Artifact" to open the creation dialog.</td></tr>`}
              </tbody>
            </table>
          </div>
          ${inspectorHtml}
        </div>
      </div>
    `;
    hydrateSvgIcons(container);
    const nextSidebar = container.querySelector(".fe-sidebar-scroller");
    const nextTable = container.querySelector(".fe-table-scroller");
    if (nextSidebar) nextSidebar.scrollTop = prevSidebarScroll;
    if (nextTable) nextTable.scrollTop = prevTableScroll;
    const feEditorEl = container.querySelector("#fe-editor");
    if (feEditorEl && feEditorEl.parentElement && typeof document !== "undefined" && typeof document.createDocumentFragment === "function") {
      attachUniversalExpandButton(feEditorEl, {
        title: selectedArt ? `${selectedArt.name || "Artifact"} — Full Editor` : "Artifact Editor",
        language: selIsGameserver ? "json" : "markdown"
      });
    }

    container.querySelectorAll(".fe-folder").forEach(det => {
      det.addEventListener("toggle", () => {
        const f = det.dataset.folder;
        if (!f) return;
        if (det.open) expandedFeFolders.add(f);
        else expandedFeFolders.delete(f);
        persistFeFolders();
        const hdrSpan = det.querySelector("summary span");
        if (hdrSpan) {
          const base = hdrSpan.textContent.replace(/^[▾▸]\s*/, "");
          hdrSpan.textContent = `${det.open ? "▾" : "▸"} ${base}`;
        }
      });
    });

    container.querySelectorAll("[data-scope]").forEach(btn => {
      btn.addEventListener("click", () => {
        setActiveScope(btn.dataset.scope);
        selectedArt = null;
        bus.setState("activeArtifactId", null);
        render();
      });
    });

    container.querySelectorAll(".fe-row").forEach(row => {
      row.addEventListener("dragstart", (e) => {
        const aid = row.dataset.aid || row.dataset.artId;
        const found = getActiveList().find(x => x.artifact_id === aid);
        if (found && e.dataTransfer) {
          const meta = (typeof found.metadata === "string") ? (() => { try { return JSON.parse(found.metadata); } catch (_) { return {}; } })() : (found.metadata || {});
          const artPayload = JSON.stringify({
            __flock_artifact: true,
            artifact_id: found.artifact_id,
            name: found.name || found.title,
            class_path: found.class_path,
            content: meta.content || found.content || ""
          });
          e.dataTransfer.effectAllowed = "copy";
          e.dataTransfer.setData("application/x-flock-artifact", artPayload);
          e.dataTransfer.setData("text/plain", artPayload);
        }
      });
      row.addEventListener("click", () => {
        const aid = row.dataset.aid;
        if (selectedArt && selectedArt.artifact_id === aid) {
          selectedArt = null;
          feHydrator.reset();
          bus.setState("activeArtifactId", null);
          render();
        } else {
          const match = list.find(x => x.artifact_id === aid) || null;
          const resolved = resolveRefreshedArtifactSelection(null, match);
          selectedArt = resolved.artifact;
          bus.setState("activeArtifactId", selectedArt ? selectedArt.artifact_id : null);
          if (selectedArt && resolved.needsHydration) {
            void ensureFeArtifactHydrated(selectedArt, { forceRefresh: resolved.forceRefresh });
          } else {
            render();
          }
        }
      });
    });

    container.querySelector("#fe-close-preview-btn")?.addEventListener("click", () => {
      selectedArt = null;
      bus.setState("activeArtifactId", null);
      render();
    });

    attachGameServerCardHandlers(container, { client, bus, onUpdated: refreshAll, currentRoomId: activeScope, catalogEntities });
    attachContractCustomButtons(container, {
      art: selectedArt,
      contract: selContract,
      client,
      bus,
      roomId: activeScope === "personal" ? "" : activeScope,
      scope: activeScope === "personal" ? "personal" : "room",
      onUpdated: refreshAll
    });
    attachFunctionalViewerHandlers(container, {
      art: selectedArt,
      contract: selContract,
      client,
      bus,
      roomId: activeScope === "personal" ? "" : activeScope,
      scope: activeScope === "personal" ? "personal" : "room",
      onUpdated: refreshAll
    });

    container.querySelector("#fe-refresh-btn").addEventListener("click", refreshAll);

    // Rich Modal Dialog
    container.querySelector("#fe-new-file-btn").addEventListener("click", () => {
      const isRoom = activeScope !== "personal";
      const rObj = rooms.find(r => r.room_id === activeScope);
      openRichArtifactModal({
        client,
        bus,
        mode: isRoom ? "room" : "personal",
        roomId: isRoom ? activeScope : "",
        roomName: rObj ? rObj.name : "",
        existingArt: null,
        personalArtifacts,
        ownedMacros,
        classCatalog,
        artifactTypes,
        catalogEntities,
        onComplete: refreshAll
      });
    });

    const editMetaBtn = container.querySelector("#fe-edit-meta-btn");
    if (editMetaBtn && selectedArt) {
      editMetaBtn.addEventListener("click", async () => {
        const hydrated = await ensureFeArtifactHydrated(selectedArt);
        const targetArt = hydrated || selectedArt;
        const isRoom = targetArt.owner_type === "room";
        openRichArtifactModal({
          client,
          bus,
          mode: isRoom ? "room" : "personal",
          roomId: isRoom ? targetArt.owner_id : "",
          roomName: "",
          existingArt: targetArt,
          personalArtifacts,
          ownedMacros,
          classCatalog,
          artifactTypes,
          catalogEntities,
          onComplete: refreshAll
        });
      });
    }

    const saveBtn = container.querySelector("#fe-save-edit-btn");
    if (saveBtn && selectedArt) {
      saveBtn.addEventListener("click", async () => {
        const origText = saveBtn.innerHTML;
        saveBtn.disabled = true;
        saveBtn.innerHTML = "⏳ Saving...";

        const meta = (typeof selectedArt.metadata === "string")
          ? (() => { try { return JSON.parse(selectedArt.metadata); } catch (_) { return {}; } })()
          : (selectedArt.metadata || {});

        const isGameserver = selectedArt.artifact_kind === "gameserver" || meta.type === "gameserver";

        if (isGameserver) {
          let parsedMeta = {};
          try {
            parsedMeta = JSON.parse(container.querySelector("#fe-editor")?.value ?? "{}");
          } catch (jsonErr) {
            saveBtn.disabled = false;
            saveBtn.innerHTML = origText;
            uiToast("Invalid JSON metadata: " + (jsonErr.message || String(jsonErr)), "error");
            return;
          }

          const prevTitle = selectedArt.name || parsedMeta.title || "Game Server";
          const newServerName = parsedMeta.server_name || meta.server_name || "";
          const newServerPort = parsedMeta.server_port || meta.server_port || "";
          const broadcastEvents = Boolean(parsedMeta.broadcast_events);
          const { gameSlug: fallbackSlug, engine: fallbackEngine } = extractGameServerFields(selectedArt, { roomId: selectedArt.owner_id || activeScope });
          const slug = parsedMeta.game_slug || parsedMeta.slug || fallbackSlug || "";
          const engine = parsedMeta.engine || meta.engine || fallbackEngine || "";
          const rId = selectedArt.owner_id || activeScope;
          if (!rId || !slug) {
            uiToast("Missing room_id or game_slug on game server artifact.", "error");
            return;
          }
          const classPath = "gameserver.game";

          let cfgWf = parsedMeta.config_workflow || meta.config_workflow || "gameserver.instance.configure";
          if (engine) {
            const engNode = await resolveEngineNode(client, engine, catalogEntities);
            if (engNode?.data?.config_workflow) cfgWf = engNode.data.config_workflow;
          }
          if (cfgWf) {
            try {
              const cfgPreResp = await client.call(cfgWf.replace(/\./g, "/"), {
                room_id: rId,
                game_slug: slug,
                ...(engine ? { engine } : {}),
                ...(newServerName ? { server_name: newServerName } : {}),
                ...(newServerPort ? { server_port: String(newServerPort) } : {}),
                broadcast_events: broadcastEvents
              });
              unwrapClientOrThrow(client, cfgPreResp);
            } catch (cfgErr) {
              console.warn("gameserver configure warning:", cfgErr);
            }
          }
          try {
            const telResp = await client.call("gameserver/instance/telemetry", {
              room_id: rId,
              game_slug: slug,
              ...(engine ? { engine } : {}),
              enabled: broadcastEvents
            });
            unwrapClientOrThrow(client, telResp);
          } catch (telErr) {
            console.warn("gameserver telemetry warning:", telErr);
          }

          try {
            const resp = await client.call("room/artifact/save", {
              artifact_id: selectedArt.artifact_id,
              owner_type: selectedArt.owner_type || "room",
              owner_id: rId,
              room_id: rId,
              class_path: classPath,
              name: prevTitle,
              artifact_kind: "gameserver",
              storage_uri: selectedArt.storage_uri,
              mime_type: selectedArt.mime_type,
              tags: parsedMeta.tags ? (Array.isArray(parsedMeta.tags) ? parsedMeta.tags.join(", ") : String(parsedMeta.tags)) : "gameserver",
              description: parsedMeta.description || "",
              allow_copy: String(parsedMeta.allow_copy === true),
              macro_class_path: parsedMeta.macro_class_path || "",
              metadata: {
                ...parsedMeta,
                slug,
                game_slug: slug,
                ...(engine ? { engine } : {}),
                field: `gameserver:${slug}`,
                type: "gameserver",
                server_name: newServerName,
                ...(newServerPort ? { server_port: String(newServerPort) } : {}),
                broadcast_events: broadcastEvents
              },
              content: ""
            });

            const unwrappedSave = unwrapClientOrThrow(client, resp);

            const manResp = await client.call("room/manifest/update", {
              room_id: rId,
              artifact: {
                ...parsedMeta,
                room_id: rId,
                slug,
                game_slug: slug,
                ...(engine ? { engine } : {}),
                field: `gameserver:${slug}`,
                type: "gameserver",
                class_path: classPath,
                title: prevTitle,
                server_name: newServerName,
                ...(newServerPort ? { server_port: String(newServerPort) } : {}),
                broadcast_events: broadcastEvents
              }
            });
            unwrapClientOrThrow(client, manResp);

            invalidateArtifact(selectedArt.artifact_id);
            const savedArt = unwrappedSave?.artifact;
            if (savedArt && savedArt.artifact_id === selectedArt.artifact_id) {
              selectedArt = { ...selectedArt, ...savedArt };
              primeArtifact(selectedArt);
            }
            markSavedFeedback(selectedArt.artifact_id);
            saveBtn.innerHTML = "✓ Saved!";
            saveBtn.style.color = "var(--status-success)";
            saveBtn.style.borderColor = "var(--status-success)";
            await refreshAll();
            bus.emit("artifacts:updated");
          } catch (err) {
            saveBtn.disabled = false;
            saveBtn.innerHTML = origText;
            showPortalToast(err?.message || "Failed saving artifact metadata", true);
          }
          return;
        }

        const newContent = container.querySelector("#fe-editor")?.value ?? "";
        const isRoom = selectedArt.owner_type === "room";
        const roomId = isRoom ? (selectedArt.owner_id || activeScope || "") : "";
        const scope = isRoom ? `room:${roomId}` : "personal";
        const artType = selectedArt.artifact_kind || meta.type || "document";
        const updatedMeta = {
          ...meta,
          content: newContent,
          type: artType,
          scope
        };
        try {
          const resp = await client.call("room/artifact/save", {
            artifact_id: selectedArt.artifact_id,
            owner_type: selectedArt.owner_type || (isRoom ? "room" : "principal"),
            owner_id: selectedArt.owner_id || (isRoom ? roomId : client.principalId),
            room_id: roomId,
            scope,
            class_path: selectedArt.class_path || selContract?.class_path || "system.document",
            name: selectedArt.name,
            type: artType,
            artifact_kind: artType,
            storage_uri: selectedArt.storage_uri,
            mime_type: selectedArt.mime_type,
            tags: Array.isArray(meta.tags) ? meta.tags.join(", ") : (meta.tags || ""),
            description: meta.description || "",
            allow_copy: String(meta.allow_copy !== false),
            macro_class_path: meta.macro_class_path || "",
            content: newContent,
            metadata: updatedMeta
          });
          const unwrappedTextSave = unwrapClientOrThrow(client, resp);
          invalidateArtifact(selectedArt.artifact_id);
          const savedArt = unwrappedTextSave?.artifact;
          const patched = {
            ...selectedArt,
            ...(savedArt || {}),
            metadata: (savedArt && savedArt.metadata) ? savedArt.metadata : updatedMeta,
            size_bytes: (savedArt && savedArt.size_bytes != null) ? savedArt.size_bytes : newContent.length,
            updated_at: (savedArt && savedArt.updated_at) ? savedArt.updated_at : (Date.now() / 1000)
          };
          primeArtifact(patched);
          selectedArt = patched;
          if (isRoom) {
            const rIdx = roomArtifacts.findIndex(a => a.artifact_id === patched.artifact_id);
            if (rIdx >= 0) roomArtifacts[rIdx] = patched;
          } else {
            const pIdx = personalArtifacts.findIndex(a => a.artifact_id === patched.artifact_id);
            if (pIdx >= 0) personalArtifacts[pIdx] = patched;
          }
          markSavedFeedback(patched.artifact_id);
          saveBtn.innerHTML = "✓ Saved!";
          saveBtn.style.color = "var(--status-success)";
          saveBtn.style.borderColor = "var(--status-success)";
          await refreshAll();
          bus.emit("artifacts:updated");
        } catch (err) {
          saveBtn.disabled = false;
          saveBtn.innerHTML = origText;
          showPortalToast(err?.message || "Failed saving artifact content", true);
        }
      });
    }

    const copyBtn = container.querySelector("#fe-copy-room-btn");
    if (copyBtn && selectedArt) {
      copyBtn.addEventListener("click", async () => {
        const targetRoomId = container.querySelector("#fe-copy-target").value;
        if (!targetRoomId) return;
        try {
          const resp = await client.call("room/artifact/copy_to_room", {
            artifact_id: selectedArt.artifact_id,
            target_room_id: targetRoomId,
            allow_copy: "true"
          });
          unwrapClientOrThrow(client, resp);
          await refreshAll();
          bus.emit("artifacts:updated");
          showPortalToast(`Added copy of "${selectedArt.name}" to room.`);
        } catch (err) {
          showPortalToast(err?.message || "Could not add artifact to room", true);
        }
      });
    }

    const savePersonalBtn = container.querySelector("#fe-save-personal-btn");
    if (savePersonalBtn && selectedArt) {
      savePersonalBtn.addEventListener("click", async () => {
        try {
          const resp = await client.call("room/artifact/save_to_personal", {
            artifact_id: selectedArt.artifact_id
          });
          unwrapClientOrThrow(client, resp);
          await refreshAll();
          bus.emit("artifacts:updated");
          showPortalToast(`Saved copy of "${selectedArt.name}" to Personal Storage.`);
        } catch (err) {
          showPortalToast(err?.message || "Copying disabled for this artifact", true);
        }
      });
    }

    const delBtn = container.querySelector("#fe-del-btn");
    if (delBtn && selectedArt) {
      delBtn.addEventListener("click", async () => {
        const okDel = await uiConfirm({
          title: "Delete Artifact",
          message: `Delete "${selectedArt.name}"?`,
          confirmLabel: "Delete",
          danger: true
        });
        if (!okDel) return;
        const meta = (typeof selectedArt.metadata === "string")
          ? (() => { try { return JSON.parse(selectedArt.metadata); } catch (_) { return {}; } })()
          : (selectedArt.metadata || {});
        const isGs = selectedArt.artifact_kind === "gameserver" || meta.type === "gameserver";
        const slug = meta.slug || meta.game_slug || "";
        const st = String(meta.status || "").toLowerCase();
        const rId = selectedArt.owner_id || activeScope;
        if (isGs && slug && (st === "running" || st === "connected" || st === "online")) {
          try {
            const stopResp = await client.call("gameserver/instance/stop", { room_id: rId, game_slug: slug });
            unwrapClientOrThrow(client, stopResp);
          } catch (stopErr) {
            console.warn("gameserver pre-delete stop warning:", stopErr);
          }
        }
        const delId = selectedArt.artifact_id;
        try {
          const delResp = await client.call("room/artifact/delete", { artifact_id: delId, room_id: rId });
          unwrapClientOrThrow(client, delResp);
          markArtifactDeleted(delId);
          selectedArt = null;
          bus.setState("activeArtifactId", null);
          await refreshAll();
          bus.emit("artifacts:deleted", { artifact_id: delId, room_id: rId });
          bus.emit("artifacts:updated");
          bus.emit("skills:updated");
          showPortalToast("Deleted artifact.");
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting artifact", true);
        }
      });
    }
  }

  return {
    mount(el) {
      container = el;
      container.addEventListener("dragstart", (e) => {
        const row = e.target.closest("[data-art-id], [data-id], tr[draggable='true']");
        if (!row || !e.dataTransfer) return;
        const aid = row.dataset.artId || row.dataset.id;
        const allList = [...(typeof personalArtifacts !== "undefined" ? personalArtifacts : []), ...(typeof roomArtifacts !== "undefined" ? roomArtifacts : [])];
        const found = allList.find(x => x.artifact_id === aid) || (typeof selectedArtifact !== "undefined" ? selectedArtifact : null);
        if (found) {
          const meta = (typeof found.metadata === "string") ? (() => { try { return JSON.parse(found.metadata); } catch (_) { return {}; } })() : (found.metadata || {});
          const artPayload = JSON.stringify({
            __flock_artifact: true,
            artifact_id: found.artifact_id,
            name: found.name || found.title,
            class_path: found.class_path,
            content: meta.content || found.content || ""
          });
          e.dataTransfer.effectAllowed = "copy";
          e.dataTransfer.setData("application/x-flock-artifact", artPayload);
          e.dataTransfer.setData("text/plain", artPayload);
        }
      });
      busUnsubs.push(bus.on("artifacts:updated", refreshAll));
      busUnsubs.push(bus.on("artifacts:refresh", refreshAll));
      busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED", refreshAll));
      busUnsubs.push(bus.on("room:manifest_updated", refreshAll));
      busUnsubs.push(bus.on("artifact:select_by_id", (payload) => {
        const artId = (typeof payload === "object" && payload !== null) ? (payload.artifactId || payload.id || "") : String(payload || "");
        const scope = (typeof payload === "object" && payload !== null) ? (payload.scope || (payload.roomId ? `room:${payload.roomId}` : null)) : null;
        if (selectArtifactById(artId, scope)) {
          bus.setState("pendingArtifactSelect", null);
        } else {
          bus.setState("pendingArtifactSelect", { artifactId: artId, scope });
        }
      }));
      detachDropZone = attachFileDropZone({
        host: container,
        label: "📥 Drop files to upload to artifacts",
        onFiles: handleDroppedFiles
      });
      refreshAll();
    },
    unmount() {
      feHydrator.reset();
      if (savedFeedbackTimer) clearTimeout(savedFeedbackTimer);
      savedFeedbackTimer = null;
      savedFeedbackAid = null;
      if (detachDropZone) detachDropZone();
      detachDropZone = null;
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}

// ─── 3. ROOM MODERATION & SKILLS MODULE (ui.room.moderation) ────────────────
// - Room Type is IMMUTABLE (read-only security badge)
// - Default AI Persona ONLY shown for Sanctuary rooms
// - Active Room Skill Chips (click to toggle ON/OFF, × to detach, + Attach Skill dropdown)
// - 5-Tier Room Permission Levels (Observer, Member, Participant, Moderator, Owner) + Kick/Mute/Ban + Searchable Add Member Modal
export function createRoomModerationModule({ client, bus }) {
  let container = null;
  let busUnsubs = [];
  let currentRoomId = null;
  let selectedSkillToAttach = "";
  let isSkillMenuOpen = false;
  let roomData = {};
  let roomSkills = [];
  let globalSkills = [];
  let identities = [];
  let recentAuthors = [];

  let docCloseHandler = null;
  let loadSeq = 0;
  let isLoadingRoom = false;

  const getSkillKey = (s) => (s ? String(s.skill_id || s.node_id || s.class_path || "") : "");
  const getLiveRoomId = () => bus.getState("activeRoomId") || bus.getState("activeRoom")?.room_id || null;

  async function loadModerationState(preservePicker = true, explicitRoomId = undefined) {
    const requestedRoomId = explicitRoomId !== undefined ? explicitRoomId : getLiveRoomId();
    const mySeq = ++loadSeq;
    const isRoomSwitch = Boolean(requestedRoomId && requestedRoomId !== roomData?.room_id);
    if (!preservePicker || isRoomSwitch) {
      selectedSkillToAttach = "";
      isSkillMenuOpen = false;
    }
    currentRoomId = requestedRoomId || null;
    if (!container) return;
    if (!requestedRoomId) {
      isLoadingRoom = false;
      roomData = {};
      roomSkills = [];
      recentAuthors = [];
      render();
      return;
    }
    if (isRoomSwitch) {
      roomData = {};
      roomSkills = [];
      recentAuthors = [];
      isLoadingRoom = true;
      render();
    }
    const resp = await client.call("room/moderation/get_state", { room_id: requestedRoomId });
    if (!container || mySeq !== loadSeq || requestedRoomId !== getLiveRoomId()) return;
    const data = client.unwrapResult(resp) || {};
    isLoadingRoom = false;
    roomData = data.room || {};
    roomSkills = Array.isArray(data.room_skills) ? data.room_skills : (Array.isArray(data.skills) ? data.skills : []);
    globalSkills = Array.isArray(data.global_skills) ? data.global_skills : (Array.isArray(data.available_skills) ? data.available_skills : []);
    identities = Array.isArray(data.identities) ? data.identities : [];
    recentAuthors = Array.isArray(data.recent_authors) ? data.recent_authors : [];
    render();
  }

  function getRoomMeta() {
    const m = (typeof roomData.metadata === "string")
      ? (() => { try { return JSON.parse(roomData.metadata); } catch (_) { return {}; } })()
      : (roomData.metadata || {});
    return {
      room_roles: m.room_roles || {},
      muted: Array.isArray(m.muted) ? m.muted : [],
      banned: Array.isArray(m.banned) ? m.banned : [],
      mute_all: Boolean(m.mute_all),
      memory_context_mode: m.memory_context_mode || "full",
      scoped_room_ids: Array.isArray(m.scoped_room_ids) ? m.scoped_room_ids : []
    };
  }

  async function persistRoomState(patchMeta = {}, newName = null, newPersona = null, newInvited = null) {
    const currentMeta = getRoomMeta();
    const mergedMeta = { ...currentMeta, ...patchMeta };
    const invitedList = newInvited !== null ? newInvited : (Array.isArray(roomData.invited) ? roomData.invited : []);
    try {
      const resp = await client.call("room/moderation/save_state", {
        room_id: roomData.room_id,
        name: newName !== null ? newName : roomData.name,
        default_persona_id: newPersona !== null ? newPersona : (roomData.default_persona_id || ""),
        invited_json: JSON.stringify(invitedList),
        metadata_patch_json: JSON.stringify(mergedMeta)
      });
      unwrapClientOrThrow(client, resp);
      await loadModerationState();
      bus.emit("rooms:refresh");
    } catch (err) {
      showPortalToast(err?.message || "Failed updating room moderation state", true);
    }
  }

  function openAddMemberModal(currentRosterIds, roomRoles, invitedList) {
    const nonMembers = identities.filter(i => i.type !== "persona" && !currentRosterIds.has(i.principal_id));
    const modal = document.createElement("div");
    modal.className = "modal-backdrop";
    modal.style.display = "flex";

    modal.innerHTML = `
      <div class="modal" style="width:460px;">
        <div style="font-weight:700;font-size:0.9rem;">➕ Add / Invite User to Room</div>
        <input id="am-user-search" type="text" placeholder="Search user by handle or principal_id..." />
        <div id="am-user-list" style="max-height:240px;overflow-y:auto;display:flex;flex-direction:column;gap:4px;"></div>
        <div>
          <label>Initial Room Permission Level</label>
          <select id="am-initial-role">
            <option value="observer">👁️ Observer (Read-only: no chat, no artifact upload)</option>
            <option value="member">💬 Member (Chat only: no artifact upload)</option>
            <option value="participant" selected>📦 Participant (Chat + Artifact upload)</option>
            <option value="moderator">🛡️ Moderator (Chat + Upload + Moderate)</option>
          </select>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:8px;">
          <button id="am-user-close" class="btn btn-ghost btn-sm" type="button">Close</button>
        </div>
      </div>
    `;
    document.body.appendChild(modal);

    const listEl = modal.querySelector("#am-user-list");
    const searchEl = modal.querySelector("#am-user-search");

    function renderUsers(q = "") {
      const matches = nonMembers.filter(u =>
        !q || (u.display_name || "").toLowerCase().includes(q) || u.principal_id.toLowerCase().includes(q)
      );
      listEl.innerHTML = matches.map(u => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 8px;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;font-size:0.77rem;">
          <span><b>${escapeHtml(u.display_name)}</b> <small style="font-family:monospace;color:var(--muted);">(${escapeHtml(u.principal_id)})</small></span>
          <button class="btn btn-sm am-pick-user" data-pid="${escapeHtml(u.principal_id)}" type="button">+ Add</button>
        </div>
      `).join("") || `<div style="color:var(--muted);font-size:0.76rem;padding:8px;">No matching users found.</div>`;

      listEl.querySelectorAll(".am-pick-user").forEach(btn => {
        btn.addEventListener("click", async () => {
          const pid = btn.dataset.pid;
          const chosenRole = modal.querySelector("#am-initial-role").value;
          const nextInvited = Array.from(new Set([...invitedList, pid]));
          const nextRoles = { ...roomRoles, [pid]: chosenRole };
          modal.remove();
          await persistRoomState({ room_roles: nextRoles }, null, null, nextInvited);
        });
      });
    }

    searchEl.addEventListener("input", () => renderUsers(searchEl.value.trim().toLowerCase()));
    modal.querySelector("#am-user-close").addEventListener("click", () => modal.remove());
    renderUsers();
  }

  function renderRoomControlsShellMessage(targetEl, messageText, onRefresh) {
    if (!targetEl) return;
    if (typeof document !== "undefined" && typeof targetEl.replaceChildren === "function") {
      const scroller = document.createElement("div");
      scroller.className = "rm-outer-scroller";
      scroller.style.cssText = "display:flex;flex-direction:column;height:100%;padding:12px;gap:11px;overflow-y:auto;";
      const hdr = document.createElement("div");
      hdr.className = "flock-sticky-hdr";
      hdr.style.cssText = "margin:-12px -12px 0 -12px;padding:10px 12px;";
      const titleSpan = document.createElement("span");
      titleSpan.style.cssText = "font-weight:700;font-size:0.84rem;";
      titleSpan.textContent = "🛡️ ROOM CONTROLS & SKILLS";
      const refBtn = document.createElement("button");
      refBtn.id = "rm-refresh-btn";
      refBtn.className = "pnl-btn";
      refBtn.type = "button";
      refBtn.textContent = "↻";
      if (typeof onRefresh === "function") {
        refBtn.addEventListener("click", onRefresh);
      }
      hdr.append(titleSpan, refBtn);
      const bodyMsg = document.createElement("div");
      bodyMsg.style.cssText = "padding:14px;color:var(--muted);font-size:0.8rem;";
      bodyMsg.textContent = String(messageText || "");
      scroller.append(hdr, bodyMsg);
      targetEl.replaceChildren(scroller);
      return;
    }
    targetEl.innerHTML = `<div class="rm-outer-scroller" style="display:flex;flex-direction:column;height:100%;padding:12px;gap:11px;overflow-y:auto;"><div class="flock-sticky-hdr" style="margin:-12px -12px 0 -12px;padding:10px 12px;"><span style="font-weight:700;font-size:0.84rem;">🛡️ ROOM CONTROLS &amp; SKILLS</span><button id="rm-refresh-btn" class="pnl-btn" type="button">↻</button></div><div style="padding:14px;color:var(--muted);font-size:0.8rem;">${escapeHtml(String(messageText || ""))}</div></div>`;
    const refBtn = targetEl.querySelector?.("#rm-refresh-btn");
    if (refBtn && typeof onRefresh === "function") {
      refBtn.addEventListener("click", onRefresh);
    }
  }

  function render() {
    if (!container) return;
    if (isLoadingRoom && (!roomData || !roomData.room_id)) {
      renderRoomControlsShellMessage(container, "Loading room controls...", loadModerationState);
      return;
    }
    if (!roomData || !roomData.room_id) {
      renderRoomControlsShellMessage(
        container,
        "Select a room to manage skills, roster permissions, and moderation.",
        loadModerationState
      );
      return;
    }

    const rMeta = getRoomMeta();
    const isSanctuary = roomData.type === "sanctuary";
    const callerRoomRole = (roomData.owner_principal_id === client.principalId || client.role === "admin")
      ? "owner"
      : (rMeta.room_roles[client.principalId] || "participant");
    const canModerate = ["owner", "moderator"].includes(callerRoomRole) || client.role === "admin";

    // 1. Canonical Room Skills & Global Skills from PostgreSQL entities (Zero Hardcoded Catalogs)
    const attachedIds = new Set(roomSkills.map(s => getSkillKey(s)).filter(Boolean));
    const attachableSkills = globalSkills.filter(gs => !attachedIds.has(getSkillKey(gs)));

    if (selectedSkillToAttach && !attachableSkills.some(s => getSkillKey(s) === selectedSkillToAttach)) {
      selectedSkillToAttach = "";
    }

    const activeSkillsHtml = roomSkills.map(s => {
      const isEnabled = s.enabled !== false;
      const sKey = getSkillKey(s);
      return `
        <div class="tag-pill rm-active-skill-chip" style="background:${isEnabled ? "var(--status-success-bg)" : "var(--bg-subtle)"};border-color:${isEnabled ? "var(--status-success)" : "var(--border)"};color:${isEnabled ? "var(--status-success)" : "var(--muted)"};cursor:${canModerate ? "pointer" : "default"};" data-skill-id="${escapeHtml(sKey)}" title="${canModerate ? "Click to toggle skill ON/OFF" : ""}">
          <span>● ${escapeHtml(s.name || sKey)}${isEnabled ? "" : " (OFF)"}</span>
          ${canModerate ? `<button type="button" class="rm-skill-del" data-del-skill-id="${escapeHtml(sKey)}" title="Detach skill from room">×</button>` : ""}
        </div>
      `;
    }).join("");

    // 2. Active Room Roster
    const invitedList = Array.isArray(roomData.invited) ? roomData.invited : [];
    const rosterSet = new Set([
      roomData.owner_principal_id,
      ...invitedList,
      ...Object.keys(rMeta.room_roles),
      ...recentAuthors.map(a => a.author_principal_id)
    ].filter(Boolean));
    for (const b of rMeta.banned) rosterSet.delete(b);

    const rosterRowsHtml = Array.from(rosterSet).map(pid => {
      const ident = identities.find(i => i.principal_id === pid) || { principal_id: pid, display_name: pid, type: "user" };
      if (ident.type === "persona") return "";
      const isOwner = pid === roomData.owner_principal_id;
      const memberRole = isOwner ? "owner" : (rMeta.room_roles[pid] || "participant");
      const isMuted = rMeta.muted.includes(pid);

      const identIcon = unwrapAvatarIcon(ident.avatar_icon);
      return `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;padding:6px 8px;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;font-size:0.76rem;flex-wrap:wrap;">
          <div style="min-width:110px;">
            <b>${escapeHtml(identIcon ? identIcon + " " : "")}${escapeHtml(ident.display_name || pid)}</b>
            <small style="color:var(--muted);font-family:monospace;display:block;">${escapeHtml(pid)}</small>
          </div>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
            <select class="rm-role-sel" data-pid="${escapeHtml(pid)}" ${(canModerate && !isOwner) ? "" : "disabled"} style="background:var(--bg-panel);border:1px solid var(--border);color:var(--text);padding:2px 5px;border-radius:4px;font-size:0.71rem;">
              <option value="observer" ${memberRole === "observer" ? "selected" : ""}>👁️ Observer</option>
              <option value="member" ${memberRole === "member" ? "selected" : ""}>💬 Member</option>
              <option value="participant" ${memberRole === "participant" ? "selected" : ""}>📦 Participant</option>
              <option value="moderator" ${memberRole === "moderator" ? "selected" : ""}>🛡️ Moderator</option>
              ${isOwner ? `<option value="owner" selected>👑 Owner</option>` : ""}
            </select>
            ${(canModerate && !isOwner) ? `
              <button type="button" class="pnl-btn rm-mute-btn ${isMuted ? "active" : ""}" data-pid="${escapeHtml(pid)}">${isMuted ? "Unmute" : "Mute"}</button>
              <button type="button" class="pnl-btn rm-kick-btn" data-pid="${escapeHtml(pid)}">Kick</button>
              <button type="button" class="pnl-btn rm-ban-btn" data-pid="${escapeHtml(pid)}" style="color:var(--status-danger);border-color:var(--status-danger);">Ban</button>
            ` : ""}
          </div>
        </div>
      `;
    }).join("");

    const bannedHtml = rMeta.banned.map(pid => `
      <span class="tag-pill" style="border-color:var(--status-danger);color:var(--status-danger);">🚫 ${escapeHtml(pid)} <button type="button" class="rm-unban-btn" data-pid="${escapeHtml(pid)}">×</button></span>
    `).join("");

    const personas = identities.filter(i => i.type === "persona");
    const personaOpts = personas.map(p => {
      const pIcon = unwrapAvatarIcon(p.avatar_icon);
      return `<option value="${escapeHtml(p.principal_id)}" ${roomData.default_persona_id === p.principal_id ? "selected" : ""}>${escapeHtml(pIcon ? pIcon + " " : "")}${escapeHtml(p.display_name || p.principal_id)} (${escapeHtml(p.principal_id)})</option>`;
    }).join("");

    const typeIcon = isSanctuary
      ? "🏛️ Personal Sanctuary"
      : (roomData.type === "private"
        ? "🔒 Private (Invite-Only)"
        : (roomData.type === "whisper" ? "🦉 Whisper" : "🌐 Public Room"));

    const isOwner = Boolean(client.principalId && roomData.owner_principal_id === client.principalId);
    const isAdmin = client.role === "admin";
    const isLocked = Boolean(roomData.is_locked);
    const showDangerZone = isOwner || (!isSanctuary && isAdmin);
    const canDeleteRoom = !isLocked && (isSanctuary ? isOwner : (isOwner || isAdmin));

    const prevOuter = container.querySelector(".rm-outer-scroller") || container.firstElementChild;
    const prevScrollTop = prevOuter ? prevOuter.scrollTop : 0;

    container.innerHTML = `
      <div class="rm-outer-scroller" style="display:flex;flex-direction:column;height:100%;padding:12px;gap:11px;overflow-y:auto;">
        <div class="flock-sticky-hdr" style="margin:-12px -12px 0 -12px;padding:10px 12px;">
          <span style="font-weight:700;font-size:0.84rem;display:inline-flex;align-items:center;gap:6px;">${iconSpanHtml("sliders", { size: 14 })} ROOM CONTROLS & SKILLS</span>
          <button id="rm-refresh-btn" class="pnl-btn" type="button" title="Refresh Room Controls">${iconSpanHtml("refresh-cw", { size: 13 })}</button>
        </div>

        <div style="display:grid;grid-template-columns:1fr auto;gap:8px;align-items:end;">
          <div>
            <label style="font-size:0.7rem;color:var(--muted);">Room Display Name</label>
            <div style="display:flex;gap:6px;margin-top:3px;">
              <input id="rm-name" type="text" value="${escapeHtml(roomData.name || "")}" ${canModerate ? "" : "disabled"} style="flex:1;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:5px 8px;border-radius:6px;font-size:0.78rem;" />
              ${canModerate ? `<button id="rm-save-name-btn" class="btn btn-sm" type="button">Save</button>` : ""}
            </div>
          </div>
          <div>
            <label style="font-size:0.7rem;color:var(--muted);display:block;">Room Type (Immutable)</label>
            <div style="margin-top:3px;padding:5px 10px;background:var(--bg-code);border:1px solid var(--border);border-radius:6px;font-size:0.75rem;font-family:monospace;color:var(--accent-text);">
              ${typeIcon} 🔒
            </div>
          </div>
        </div>

        ${isSanctuary ? `
          <div style="display:flex;flex-direction:column;gap:10px;padding:10px;background:var(--accent-soft);border:1px solid var(--accent-border);border-radius:7px;">
            <div style="font-size:0.72rem;color:var(--accent-text);font-weight:600;">🏛️ Sanctuary Isolation Active — Strictly Private 1:1 Principal ↔ Agent Space</div>
            <div>
              <label style="font-size:0.7rem;color:var(--muted);">Default AI Persona (Responds without @mention)</label>
              <select id="rm-persona" ${canModerate ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;">
                ${personaOpts}
              </select>
            </div>
            <div>
              <label style="font-size:0.7rem;color:var(--muted);">Sanctuary Memory & Context Scope</label>
              <select id="rm-mem-mode" ${canModerate ? "" : "disabled"} style="width:100%;background:var(--bg-card);border:1px solid var(--border);color:var(--text);padding:6px 8px;border-radius:6px;font-size:0.78rem;margin-top:3px;">
                <option value="full" ${rMeta.memory_context_mode === "full" ? "selected" : ""}>🌐 Full (Context of all active rooms across all room types)</option>
                <option value="scoped" ${rMeta.memory_context_mode === "scoped" ? "selected" : ""}>🎯 Scoped (Select specific rooms & sanctuaries to include)</option>
                <option value="none" ${rMeta.memory_context_mode === "none" ? "selected" : ""}>⚡ None (Stateless raw inference with no history or memory)</option>
              </select>
            </div>
            <div id="rm-scoped-rooms-wrap" style="display:${rMeta.memory_context_mode === "scoped" ? "flex" : "none"};flex-direction:column;gap:4px;">
              <label style="font-size:0.69rem;color:var(--muted);">Included Rooms in Scoped Context:</label>
              <div style="max-height:130px;overflow-y:auto;display:flex;flex-direction:column;gap:3px;padding:6px;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;">
                ${(bus.getState("rooms", []) || []).map(r => `
                  <label style="display:flex;align-items:center;gap:6px;font-size:0.75rem;cursor:pointer;">
                    <input type="checkbox" class="rm-scoped-room-cb" value="${escapeHtml(r.room_id)}" ${rMeta.scoped_room_ids.includes(r.room_id) ? "checked" : ""} />
                    <span>${r.type === "sanctuary" ? "🏛️" : r.type === "private" ? "🔒" : "#"} ${escapeHtml(r.name)} <small style="color:var(--muted);font-family:monospace;">(${escapeHtml(r.type)})</small></span>
                  </label>
                `).join("")}
              </div>
            </div>
          </div>
        ` : ""}

        <div style="padding-top:4px;border-top:1px solid var(--border);">
          <div class="sec-hdr"><span>ACTIVE ROOM SKILLS</span><span>${roomSkills.length} ATTACHED</span></div>
          <div style="display:flex;flex-wrap:wrap;gap:6px;margin:6px 0;">
            ${activeSkillsHtml || `<span style="font-size:0.75rem;color:var(--muted);">No active room skills attached.</span>`}
          </div>
          ${canModerate ? (() => {
            const selectedSkillObj = selectedSkillToAttach ? attachableSkills.find(s => getSkillKey(s) === selectedSkillToAttach) : null;
            const pickerLabelText = selectedSkillObj
              ? (selectedSkillObj.icon ? selectedSkillObj.icon + " " : "") + (selectedSkillObj.name || selectedSkillToAttach)
              : "+ Attach skill to room...";
            return `
            <div class="rm-skill-picker-wrap" style="max-width:320px;width:100%;margin-top:4px;position:relative;">
              <div style="display:flex;gap:6px;align-items:center;">
                <button type="button" id="rm-skill-picker-btn" class="pnl-btn" style="flex:1;min-width:0;text-align:left;padding:5px 8px;font-size:0.75rem;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;color:var(--text);display:flex;justify-content:space-between;align-items:center;">
                  <span id="rm-skill-picker-label" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;">${escapeHtml(pickerLabelText)}</span>
                  <span style="font-size:0.65rem;color:var(--muted);margin-left:4px;flex-shrink:0;">▾</span>
                </button>
                <select id="rm-skill-select" style="display:none;">
                  <option value="">+ Attach skill to room...</option>
                  ${attachableSkills.map(s => {
                    const sKey = getSkillKey(s);
                    return `<option value="${escapeHtml(sKey)}" ${sKey === selectedSkillToAttach ? "selected" : ""} title="${escapeHtml(s.class_path || sKey)}">${escapeHtml(s.icon ? s.icon + " " : "")}${escapeHtml(s.name || sKey)} — ${escapeHtml(sKey)}</option>`;
                  }).join("")}
                </select>
                <button id="rm-skill-attach-btn" class="btn btn-sm rm-skill-add-btn" type="button" style="flex-shrink:0;">+ Attach</button>
              </div>
              <div id="rm-skill-dropdown-menu" style="display:${isSkillMenuOpen ? "block" : "none"};position:absolute;top:calc(100% + 4px);left:0;right:0;max-height:220px;overflow-y:auto;background:var(--bg-card);border:1px solid var(--border);border-radius:6px;z-index:100;box-shadow:0 8px 24px rgba(0,0,0,0.5);">
                ${attachableSkills.length ? attachableSkills.map(s => {
                  const sKey = getSkillKey(s);
                  const isSel = sKey === selectedSkillToAttach;
                  return `
                  <div class="rm-skill-menu-item" data-skill-id="${escapeHtml(sKey)}" style="padding:6px 10px;cursor:pointer;border-bottom:1px solid var(--bg-subtle);${isSel ? "background:var(--accent-soft);" : ""}">
                    <div style="font-size:0.76rem;font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                      ${escapeHtml(s.icon ? s.icon + " " : "")}${escapeHtml(s.name || sKey)}
                    </div>
                    <div style="font-size:0.68rem;color:var(--muted);font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:1px;">
                      ${escapeHtml(s.class_path || (sKey.includes(".") ? sKey : `cognition.skill.${sKey}`))}
                    </div>
                  </div>
                `;
                }).join("") : `<div style="padding:10px;font-size:0.74rem;color:var(--muted);">All available skills already attached.</div>`}
              </div>
            </div>
            `;
          })() : ""}
        </div>

        <div style="padding-top:4px;border-top:1px solid var(--border);display:${isSanctuary ? "none" : "flex"};flex-direction:column;gap:6px;">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <span class="sec-hdr" style="margin:0;">MODERATION & ROSTER</span>
            <div style="display:flex;align-items:center;gap:8px;">
              <label style="display:inline-flex;align-items:center;gap:4px;font-size:0.73rem;cursor:pointer;">
                <input id="rm-mute-all-cb" type="checkbox" ${rMeta.mute_all ? "checked" : ""} ${canModerate ? "" : "disabled"} />
                <span>Mute All</span>
              </label>
              ${canModerate ? `<button id="rm-add-member-btn" class="btn btn-sm" type="button">+ Add Member</button>` : ""}
            </div>
          </div>
          <div style="display:flex;flex-direction:column;gap:5px;max-height:240px;overflow-y:auto;">
            ${rosterRowsHtml}
          </div>
          ${rMeta.banned.length ? `
            <div style="margin-top:4px;">
              <div class="sec-hdr"><span>BANNED PRINCIPALS</span></div>
              <div style="display:flex;flex-wrap:wrap;gap:5px;margin-top:4px;">${bannedHtml}</div>
            </div>
          ` : ""}
        </div>

        ${showDangerZone ? `
          <div id="rm-danger-zone" style="margin-top:4px;padding:10px;border:1px solid var(--status-danger-border);background:var(--status-danger-bg);border-radius:7px;display:flex;flex-direction:column;gap:6px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div>
                <div style="font-size:0.76rem;font-weight:700;color:var(--status-danger);">${iconSpanHtml("alert-triangle", { size: 14 })} Danger Zone — Delete Room</div>
                <div style="font-size:0.7rem;color:var(--muted);">
                  ${isLocked
                    ? "Unlock this room in Class Explorer before deleting it."
                    : `Permanently delete "${escapeHtml(roomData.name || roomData.room_id)}" and all of its messages, pins, memberships, and artifacts.`}
                </div>
              </div>
              <button id="rm-delete-room-btn" type="button" class="btn btn-sm" ${canDeleteRoom ? "" : "disabled"} style="background:${canDeleteRoom ? "var(--status-danger)" : "var(--muted)"};border-color:${canDeleteRoom ? "var(--status-danger)" : "var(--muted)"};color:#ffffff;">${iconSpanHtml("trash", { size: 13 })} Delete Room</button>
            </div>
          </div>
        ` : ""}
      </div>
    `;

    hydrateSvgIcons(container);
    container.querySelector("#rm-refresh-btn").addEventListener("click", loadModerationState);

    const saveNameBtn = container.querySelector("#rm-save-name-btn");
    if (saveNameBtn) {
      saveNameBtn.addEventListener("click", async () => {
        const newName = container.querySelector("#rm-name").value.trim();
        if (!newName) return;
        await persistRoomState({}, newName, null, null);
      });
    }

    const personaSel = container.querySelector("#rm-persona");
    if (personaSel) {
      personaSel.addEventListener("change", async () => {
        await persistRoomState({}, null, personaSel.value, null);
      });
    }

    const memModeSel = container.querySelector("#rm-mem-mode");
    if (memModeSel) {
      memModeSel.addEventListener("change", async () => {
        const mode = memModeSel.value;
        const wrap = container.querySelector("#rm-scoped-rooms-wrap");
        if (wrap) wrap.style.display = mode === "scoped" ? "flex" : "none";
        await persistRoomState({ memory_context_mode: mode }, null, null, []);
      });
    }

    container.querySelectorAll(".rm-scoped-room-cb").forEach(cb => {
      cb.addEventListener("change", async () => {
        const checkedIds = Array.from(container.querySelectorAll(".rm-scoped-room-cb:checked")).map(el => el.value);
        await persistRoomState({ scoped_room_ids: checkedIds }, null, null, []);
      });
    });

    // Canonical Entity Skill Operations: Toggle, Detach, and Attach
    container.querySelectorAll(".rm-active-skill-chip").forEach(pill => {
      pill.addEventListener("click", async (e) => {
        if (e.target.closest(".rm-skill-del") || !canModerate) return;
        const skill_id = pill.dataset.skillId;
        try {
          const resp = await client.call("room/skill/toggle", { room_id: roomData.room_id, skill_id });
          unwrapClientOrThrow(client, resp);
          bus.emit("skills:updated", { room_id: roomData.room_id });
          await loadModerationState();
        } catch (err) {
          showPortalToast(err?.message || "Failed toggling room skill", true);
        }
      });
    });

    container.querySelectorAll(".rm-skill-del").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!canModerate) return;
        const skill_id = btn.dataset.delSkillId;
        const okDetach = await uiConfirm({
          title: "Detach Skill",
          message: `Detach skill "${skill_id}" from this room?`,
          confirmLabel: "Detach",
          danger: true
        });
        if (!okDetach) return;
        try {
          const resp = await client.call("room/skill/detach", { room_id: roomData.room_id, skill_id });
          unwrapClientOrThrow(client, resp);
          bus.emit("skills:updated", { room_id: roomData.room_id });
          await loadModerationState();
        } catch (err) {
          showPortalToast(err?.message || "Failed detaching room skill", true);
        }
      });
    });

    const pickerBtn = container.querySelector("#rm-skill-picker-btn");
    const menuEl = container.querySelector("#rm-skill-dropdown-menu");
    const labelEl = container.querySelector("#rm-skill-picker-label");
    const selEl = container.querySelector("#rm-skill-select");

    if (selEl && selectedSkillToAttach) {
      selEl.value = selectedSkillToAttach;
    }

    if (typeof document !== "undefined" && docCloseHandler) {
      document.removeEventListener("click", docCloseHandler);
      docCloseHandler = null;
    }
    if (pickerBtn && menuEl) {
      pickerBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        isSkillMenuOpen = menuEl.style.display === "none";
        menuEl.style.display = isSkillMenuOpen ? "block" : "none";
      });
      if (typeof document !== "undefined") {
        docCloseHandler = () => {
          isSkillMenuOpen = false;
          if (menuEl) menuEl.style.display = "none";
        };
        document.addEventListener("click", docCloseHandler);
      }
    }

    function applySelectedSkill(skillKey) {
      selectedSkillToAttach = skillKey;
      if (selEl) selEl.value = skillKey;
      const skillObj = attachableSkills.find(s => getSkillKey(s) === skillKey);
      if (labelEl) {
        labelEl.textContent = skillObj
          ? (skillObj.icon ? skillObj.icon + " " : "") + (skillObj.name || skillKey)
          : (skillKey ? skillKey : "+ Attach skill to room...");
      }
      container.querySelectorAll(".rm-skill-menu-item").forEach(item => {
        const isMatch = item.dataset.skillId === skillKey;
        item.style.background = isMatch ? "var(--accent-soft)" : "";
      });
    }

    container.querySelectorAll(".rm-skill-menu-item").forEach(item => {
      item.addEventListener("click", (e) => {
        e.stopPropagation();
        const skillId = item.dataset.skillId || "";
        applySelectedSkill(skillId);
        isSkillMenuOpen = false;
        if (menuEl) menuEl.style.display = "none";
      });
    });

    if (selEl) {
      selEl.addEventListener("change", () => {
        applySelectedSkill(selEl.value || "");
      });
    }

    const attachSkillBtn = container.querySelector("#rm-skill-attach-btn, #rm-skill-add-btn");
    if (attachSkillBtn) {
      attachSkillBtn.addEventListener("click", async () => {
        const sel = container.querySelector("#rm-skill-select");
        const skill_id = selectedSkillToAttach || (sel ? sel.value : "");
        if (!skill_id) return;
        try {
          const resp = await client.call("room/skill/attach", {
            room_id: roomData.room_id,
            skill_id,
            attached_by: client.principalId
          });
          unwrapClientOrThrow(client, resp);
          selectedSkillToAttach = "";
          bus.emit("skills:updated", { room_id: roomData.room_id });
          await loadModerationState();
        } catch (err) {
          showPortalToast(err?.message || "Failed attaching skill to room", true);
        }
      });
    }

    const muteAllCb = container.querySelector("#rm-mute-all-cb");
    if (muteAllCb) {
      muteAllCb.addEventListener("change", async () => {
        await persistRoomState({ mute_all: muteAllCb.checked });
      });
    }

    const addMemBtn = container.querySelector("#rm-add-member-btn");
    if (addMemBtn) {
      addMemBtn.addEventListener("click", () => {
        openAddMemberModal(rosterSet, rMeta.room_roles, invitedList);
      });
    }

    container.querySelectorAll(".rm-role-sel").forEach(sel => {
      sel.addEventListener("change", async () => {
        const pid = sel.dataset.pid;
        const nextRoles = { ...rMeta.room_roles, [pid]: sel.value };
        await persistRoomState({ room_roles: nextRoles });
      });
    });

    container.querySelectorAll(".rm-mute-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.pid;
        const nextMuted = rMeta.muted.includes(pid)
          ? rMeta.muted.filter(x => x !== pid)
          : [...rMeta.muted, pid];
        await persistRoomState({ muted: nextMuted });
      });
    });

    container.querySelectorAll(".rm-kick-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.pid;
        const nextInvited = invitedList.filter(x => x !== pid);
        const nextRoles = { ...rMeta.room_roles };
        delete nextRoles[pid];
        await persistRoomState({ room_roles: nextRoles }, null, null, nextInvited);
      });
    });

    container.querySelectorAll(".rm-ban-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.pid;
        const nextBanned = Array.from(new Set([...rMeta.banned, pid]));
        const nextInvited = invitedList.filter(x => x !== pid);
        const nextRoles = { ...rMeta.room_roles };
        delete nextRoles[pid];
        await persistRoomState({ banned: nextBanned, room_roles: nextRoles }, null, null, nextInvited);
      });
    });

    container.querySelectorAll(".rm-unban-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.pid;
        const nextBanned = rMeta.banned.filter(x => x !== pid);
        await persistRoomState({ banned: nextBanned });
      });
    });

    const delRoomBtn = container.querySelector("#rm-delete-room-btn");
    if (delRoomBtn && canDeleteRoom) {
      delRoomBtn.addEventListener("click", async () => {
        const delRoomId = roomData.room_id;
        const delRoomName = roomData.name || delRoomId;
        const okDelRoom = await uiConfirm({
          title: "Delete Room Permanently",
          message: `Permanently delete "${delRoomName}" (${delRoomId})? This removes all messages, pins, memberships, and room artifacts.`,
          confirmLabel: "Delete Room",
          danger: true
        });
        if (!okDelRoom) return;
        delRoomBtn.disabled = true;
        delRoomBtn.textContent = "⏳ Deleting...";
        try {
          const resp = await client.call("room/public/delete", { room_id: delRoomId });
          unwrapClientOrThrow(client, resp);
          uiToast(`Deleted room "${delRoomName}".`, "success");
          if (bus.getState("activeRoomId") === delRoomId) {
            bus.setState("activeRoom", null);
            bus.setState("activeRoomId", null);
          }
          try {
            if (typeof localStorage !== "undefined" && localStorage.getItem("flockv_active_room_id") === delRoomId) {
              localStorage.removeItem("flockv_active_room_id");
            }
          } catch (_) {}
          roomData = {};
          bus.emit("room:deleted", { room_id: delRoomId });
          bus.emit("rooms:refresh");
          bus.emit("ws:resync");
          render();
        } catch (err) {
          delRoomBtn.disabled = false;
          const delIco = createSvgIcon("trash", { size: 13 });
          if (delIco) {
            delRoomBtn.replaceChildren(delIco, document.createTextNode(" Delete Room"));
          } else {
            delRoomBtn.textContent = "Delete Room";
          }
          uiToast(err?.message || "Failed deleting room", "error");
        }
      });
    }

    const nextOuter = container.querySelector(".rm-outer-scroller");
    if (nextOuter) nextOuter.scrollTop = prevScrollTop;
  }

  return {
    mount(el) {
      container = el;
      busUnsubs.push(bus.on("state:activeRoomId", (newId) => {
        const targetId = newId !== undefined ? (newId || null) : getLiveRoomId();
        if (!targetId) {
          currentRoomId = null;
          loadModerationState(false, null);
        } else if (targetId !== currentRoomId) {
          currentRoomId = targetId;
          selectedSkillToAttach = "";
          loadModerationState(false, targetId);
        }
      }));
      busUnsubs.push(bus.on("state:activeRoom", (newRoom) => {
        const targetId = newRoom?.room_id || getLiveRoomId();
        if (targetId && targetId !== currentRoomId) {
          currentRoomId = targetId;
          selectedSkillToAttach = "";
          loadModerationState(false, targetId);
        }
      }));
      busUnsubs.push(bus.on("room:deleted", (ev) => {
        if (ev?.room_id && ev.room_id === currentRoomId) {
          currentRoomId = null;
          loadModerationState(false, null);
        }
      }));
      const onSkillUpdated = (ev) => {
        const activeId = getLiveRoomId();
        if (!ev?.room_id || !activeId || ev.room_id === activeId) {
          loadModerationState(true, activeId);
        }
      };
      busUnsubs.push(bus.on("skills:updated", onSkillUpdated));
      busUnsubs.push(bus.on("ROOM_SKILLS_UPDATED", onSkillUpdated));
      busUnsubs.push(bus.on("room:skills_updated", onSkillUpdated));
      const onModUpdated = (ev) => {
        const activeId = getLiveRoomId();
        if (!ev?.room_id || !activeId || ev.room_id === activeId) {
          loadModerationState(true, activeId);
        }
      };
      busUnsubs.push(bus.on("ROOM_MODERATION_UPDATED", onModUpdated));
      busUnsubs.push(bus.on("room:moderation_updated", onModUpdated));
      loadModerationState(false);
    },
    unmount() {
      ++loadSeq;
      isLoadingRoom = false;
      if (typeof document !== "undefined" && docCloseHandler) {
        document.removeEventListener("click", docCloseHandler);
        docCloseHandler = null;
      }
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}


// ─── 4. CONTEXT ANCHORS & EPISODIC WORKING MEMORY (ui.room.anchors) ──────────
export function createContextAnchorsModule({ client, bus }) {
  let container = null;
  let anchors = [];
  let sifting = false;
  let savedScrollTop = 0;
  let loadSeq = 0;
  let loadedRoomId = null;
  let isLoadingRoom = false;
  const busUnsubs = [];

  const getLiveRoomId = () => bus.getState("activeRoomId") || bus.getState("activeRoom")?.room_id || null;

  async function loadAnchors(explicitRoomId = undefined) {
    if (!container) return;
    const roomId = explicitRoomId !== undefined ? explicitRoomId : getLiveRoomId();
    const mySeq = ++loadSeq;
    const isRoomSwitch = Boolean(roomId && roomId !== loadedRoomId);
    if (!roomId) {
      loadedRoomId = null;
      isLoadingRoom = false;
      anchors = [];
      render();
      return;
    }
    if (isRoomSwitch) {
      anchors = [];
      isLoadingRoom = true;
      savedScrollTop = 0;
      render();
    } else {
      const scrollEl = container.querySelector("#ca-scroll-list");
      if (scrollEl) savedScrollTop = scrollEl.scrollTop;
    }

    const resp = await client.call("room/context/list", { room_id: roomId });
    if (!container || mySeq !== loadSeq || roomId !== getLiveRoomId()) return;
    const data = client.unwrapResult(resp) || {};
    isLoadingRoom = false;
    loadedRoomId = roomId;
    anchors = Array.isArray(data.anchors)
      ? data.anchors
      : (Array.isArray(data.entities) ? data.entities : []);
    render();
  }

  async function triggerSift() {
    const roomId = bus.getState("activeRoomId");
    if (!roomId || sifting) return;
    sifting = true;
    render();
    try {
      const resp = await client.call("room/context/sift", { room_id: roomId });
      unwrapClientOrThrow(client, resp);
      bus.emit("anchors:updated", { room_id: roomId });
      await loadAnchors();
      showPortalToast("Context sift completed.");
    } catch (err) {
      showPortalToast(err?.message || "Failed running context sift", true);
    } finally {
      sifting = false;
      render();
    }
  }

  function render() {
    if (!container) return;
    const prevScroll = container.querySelector("#ca-scroll-list");
    if (prevScroll) savedScrollTop = prevScroll.scrollTop;

    const roomId = getLiveRoomId();
    const rawActive = bus.getState("activeRoom");
    const activeRoom = (rawActive && rawActive.room_id === roomId)
      ? rawActive
      : ((bus.getState("rooms", []) || []).find(r => r && r.room_id === roomId) || null);
    const canDelete = client.role === "admin" || (activeRoom && activeRoom.owner_principal_id === client.principalId);

    const cardsHtml = anchors.map(a => {
      const d = (typeof a.data === "string")
        ? (() => { try { return JSON.parse(a.data); } catch (_) { return {}; } })()
        : (a.data || a);
      const id = a.entity_id || a.anchor_id || d.anchor_id || "";
      const title = d.topic || d.title || a.name || id;
      const summary = d.summary || d.content || d.description || a.description || "";
      const rawSaliency = d.saliency_weight ?? d.saliency ?? d.salience ?? a.saliency_weight ?? a.saliency ?? a.salience ?? 0;
      const numSaliency = Number(rawSaliency);
      const saliency = Number.isFinite(numSaliency) ? numSaliency.toFixed(2) : "0.00";
      const refs = d.deictic_referents || d.referents || {};
      const refPairs = (refs && typeof refs === "object")
        ? Object.entries(refs).map(([k, v]) => `${escapeHtml(k)}->"${escapeHtml(String(v))}"`).join(" | ")
        : "";
      const ts = formatDateTime(a.updated_at || d.updated_at || a.created_at);

      return `
        <div style="padding:9px 10px;background:var(--bg-card);border:1px solid var(--border);border-left:3px solid var(--status-info);border-radius:7px;display:flex;flex-direction:column;gap:4px;font-size:0.74rem;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span style="font-weight:700;color:var(--status-info);">⚓ ${escapeHtml(title)}</span>
            <div style="display:flex;align-items:center;gap:6px;font-family:monospace;font-size:0.68rem;">
              <span style="color:var(--status-success);">Saliency: ${saliency} ★</span>
              ${canDelete && id ? `<button type="button" class="pnl-btn ca-del-btn" data-aid="${escapeHtml(id)}" title="Delete anchor" style="color:var(--status-danger);padding:0 5px;">×</button>` : ""}
            </div>
          </div>
          ${summary ? `<div style="color:var(--text);line-height:1.4;">${escapeHtml(summary)}</div>` : ""}
          ${refPairs ? `<div style="font-size:0.68rem;font-family:monospace;color:var(--accent-text);">Referents: ${refPairs}</div>` : ""}
          <div style="font-size:0.66rem;font-family:monospace;color:var(--muted);">Updated: ${escapeHtml(ts)}</div>
        </div>
      `;
    }).join("");

    container.innerHTML = `
      <div style="display:flex;flex-direction:column;height:100%;padding:12px;gap:8px;overflow:hidden;">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
          <span style="font-weight:700;font-size:0.82rem;">⚓ EPISODIC ANCHORS (${anchors.length})</span>
          <div style="display:flex;gap:5px;">
            ${client.role !== "guest" ? `<button id="ca-sift-btn" class="btn btn-sm" type="button" ${sifting ? "disabled" : ""}>${sifting ? "⏳ Sifting..." : "⚡ Sift Memory"}</button>` : ""}
            <button id="ca-refresh-btn" class="pnl-btn" type="button" title="Refresh Anchors">↻</button>
          </div>
        </div>
        <div style="font-size:0.71rem;color:var(--muted);">Active Room: <b style="color:var(--text);">${escapeHtml((activeRoom && activeRoom.name) || roomId || "")}</b></div>
        <div id="ca-scroll-list" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:6px;">
          ${cardsHtml || `<div style="padding:10px;color:var(--muted);font-size:0.76rem;">${isLoadingRoom ? "Loading episodic anchors..." : "No episodic anchors extracted for this room yet."}</div>`}
        </div>
      </div>
    `;

    const nextScroll = container.querySelector("#ca-scroll-list");
    if (nextScroll) nextScroll.scrollTop = savedScrollTop;

    container.querySelector("#ca-refresh-btn")?.addEventListener("click", loadAnchors);
    container.querySelector("#ca-sift-btn")?.addEventListener("click", triggerSift);
    
    container.querySelectorAll(".ca-del-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const aid = btn.dataset.aid;
        if (!aid || !roomId) return;
        const okDelAnchor = await uiConfirm({
          title: "Delete Context Anchor",
          message: "Delete this episodic context anchor permanently?",
          confirmLabel: "Delete",
          danger: true
        });
        if (!okDelAnchor) return;
        try {
          const resp = await client.call("room/context/delete", {
            room_id: roomId,
            scope: `room:${roomId}`,
            anchor_id: aid,
            entity_id: aid
          });
          unwrapClientOrThrow(client, resp);
          bus.emit("anchors:updated", { room_id: roomId });
          await loadAnchors();
          showPortalToast("Deleted episodic anchor.");
        } catch (err) {
          showPortalToast(err?.message || "Failed deleting anchor", true);
        }
      });
    });
  }

  return {
    mount(el) {
      container = el;
      const onAnchorEvent = (ev) => {
        const activeId = bus.getState("activeRoomId");
        if (!ev?.room_id || !activeId || ev.room_id === activeId) {
          loadAnchors();
        }
      };
      busUnsubs.push(bus.on("state:activeRoomId", () => loadAnchors()));
      busUnsubs.push(bus.on("anchors:updated", onAnchorEvent));
      busUnsubs.push(bus.on("ANCHORS_UPDATED", onAnchorEvent));
      busUnsubs.push(bus.on("CONTEXT_UPDATED", onAnchorEvent));
      loadAnchors();
    },
    unmount() {
      ++loadSeq;
      isLoadingRoom = false;
      while (busUnsubs.length) {
        try { busUnsubs.pop()(); } catch (_) {}
      }
      container = null;
    }
  };
}

export {
  createRoomModerationModule as createRoomModerationSkillsModule,
  createRoomArtifactsModule as createRoomFilesModule
};
