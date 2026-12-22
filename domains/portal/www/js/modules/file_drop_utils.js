// SPDX-License-Identifier: Apache-2.0
// Shared OS File / Image Drag-and-Drop + Artifact Upload helpers used by:
// - ui.room.artifacts        (group_a_rooms_files.js)
// - ui.system.file_explorer  (group_a_rooms_files.js)
// - ui.room.chat             (core_rooms_admin.js)
// - ui.room.wingman          (core_rooms_admin.js)
//
// Workflow contracts (verified against PostgreSQL `workflows`):
// - room.artifact.upload_image { room_id, name, mime_type, size_bytes, data_url } -> { artifact: { artifact_id, name, mime_type, size_bytes } }
//   (room-owned image; data URL stored in artifacts.storage_uri; enforces the 100 MB room quota)
// - room.artifact.save { artifact_id, owner_type, owner_id, class_path, name, artifact_kind, storage_uri, mime_type,
//   content, tags, description, allow_copy, macro_class_path } -> { artifact: {...} }
//   (owner_type "principal" => personal storage of the caller; owner_type "room" => requires Participant+ in that room)

import { unwrapClientOrThrow } from "../crypto_edge.js?v=1796500056";
import { createSvgIcon } from "../svg_icons.js?v=1796500056";

// Mirrors `client_max_size` of the edge gateway (sdk/edge_gateway.py = 32 MiB). EdgeClient sends every payload twice:
// once at the top level and once JSON-encoded inside nostr_event.content; each side stays under the 16 MiB UDS frame cap.
export const EDGE_MAX_REQUEST_BYTES = 32 * 1024 * 1024;
const EDGE_REQUEST_HEADROOM_BYTES = 128 * 1024;
export const MAX_INLINE_DATA_CHARS = Math.floor(EDGE_MAX_REQUEST_BYTES / 2 - EDGE_REQUEST_HEADROOM_BYTES);

const TEXT_EXTENSIONS = new Set([
  "txt", "md", "markdown", "rst", "json", "jsonl", "ndjson", "js", "mjs", "cjs", "ts", "tsx", "jsx", "py", "rb", "go", "rs",
  "java", "kt", "kts", "swift", "c", "h", "cc", "cpp", "hpp", "cs", "php", "lua", "pl", "r", "sh", "bash", "zsh", "fish",
  "ps1", "bat", "yml", "yaml", "toml", "ini", "cfg", "conf", "env", "properties", "csv", "tsv", "xml", "html", "htm", "css",
  "scss", "sass", "less", "sql", "graphql", "gql", "log", "diff", "patch", "gradle", "dockerfile", "makefile", "vue", "svelte"
]);
const CODE_EXTENSIONS = new Set([
  "js", "mjs", "cjs", "ts", "tsx", "jsx", "py", "rb", "go", "rs", "java", "kt", "kts", "swift", "c", "h", "cc", "cpp", "hpp",
  "cs", "php", "lua", "pl", "r", "sh", "bash", "zsh", "fish", "ps1", "bat", "html", "htm", "css", "scss", "sass", "less",
  "sql", "graphql", "gql", "gradle", "dockerfile", "makefile", "vue", "svelte", "diff", "patch"
]);
const DATA_EXTENSIONS = new Set(["json", "jsonl", "ndjson", "csv", "tsv", "xml", "yml", "yaml", "toml", "ini", "cfg", "conf", "env", "properties"]);
const MIME_BY_EXTENSION = {
  md: "text/markdown", markdown: "text/markdown", txt: "text/plain", json: "application/json", csv: "text/csv",
  tsv: "text/tab-separated-values", yml: "application/yaml", yaml: "application/yaml", xml: "application/xml",
  html: "text/html", htm: "text/html", css: "text/css", js: "text/javascript", mjs: "text/javascript", py: "text/x-python",
  sh: "application/x-sh", sql: "application/sql", toml: "application/toml"
};

export function fileExtension(name) {
  const base = String(name || "").toLowerCase();
  if (base === "dockerfile" || base === "makefile") return base;
  const idx = base.lastIndexOf(".");
  return idx >= 0 ? base.slice(idx + 1) : "";
}

export function isImageFile(file) {
  return Boolean(file && String(file.type || "").startsWith("image/"));
}

export function isTextLikeFile(file) {
  if (!file) return false;
  const type = String(file.type || "").toLowerCase();
  if (type.startsWith("text/")) return true;
  if (/(json|xml|yaml|toml|javascript|ecmascript|typescript|x-sh|sql|csv|markdown|graphql)/.test(type)) return true;
  return TEXT_EXTENSIONS.has(fileExtension(file.name));
}

// Tags such as [img_artifact:<id>:<name>:<size>] are colon/bracket delimited
export function sanitizeTagName(name) {
  return String(name || "file").replace(/[:\[\]\s]+/g, "_").slice(0, 120) || "file";
}

export function formatByteSize(bytes) {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / 1048576).toFixed(2)} MB`;
}

function utf8Length(str) {
  return new TextEncoder().encode(String(str ?? "")).length;
}

export function estimateEdgeRequestBytes(payload) {
  const s = JSON.stringify(payload || {});
  const escapes = (s.match(/["\\]/g) || []).length;
  return utf8Length(s) * 2 + escapes + 2048;
}

export function fitsEdgeRequest(payload) {
  return estimateEdgeRequestBytes(payload) <= EDGE_MAX_REQUEST_BYTES;
}

function dataUrlDecodedBytes(dataUrl) {
  const s = String(dataUrl || "");
  const comma = s.indexOf(",");
  if (comma < 0) return s.length;
  const b64 = s.slice(comma + 1);
  const padding = b64.endsWith("==") ? 2 : (b64.endsWith("=") ? 1 : 0);
  return Math.max(0, Math.floor((b64.length * 3) / 4) - padding);
}

function readFileAs(file, method) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error(`Failed reading ${file.name}`));
    reader[method](file);
  });
}

function loadImageElement(dataUrl) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Could not decode image"));
    img.src = dataUrl;
  });
}

// Re-encodes an oversized image so its data URL fits inside one edge gateway request
async function shrinkImageDataUrl(dataUrl, maxChars) {
  const img = await loadImageElement(dataUrl);
  const srcW = img.naturalWidth || img.width;
  const srcH = img.naturalHeight || img.height;
  if (!srcW || !srcH) return null;
  const canvas = document.createElement("canvas");
  const probe = canvas.toDataURL("image/webp");
  const outType = probe.startsWith("data:image/webp") ? "image/webp" : "image/jpeg";
  for (const maxDim of [4096, 3072, 2048, 1600, 1280, 1024, 800, 640]) {
    const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
    canvas.width = Math.max(1, Math.round(srcW * scale));
    canvas.height = Math.max(1, Math.round(srcH * scale));
    const ctx = canvas.getContext("2d");
    if (outType === "image/jpeg") {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
    } else {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    }
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.86, 0.74, 0.62, 0.5]) {
      const out = canvas.toDataURL(outType, quality);
      if (out.length <= maxChars) return { data_url: out, mime_type: outType };
    }
  }
  return null;
}

function replaceExtension(name, mimeType) {
  const ext = mimeType === "image/webp" ? "webp" : (mimeType === "image/jpeg" ? "jpg" : "");
  if (!ext) return name;
  const base = String(name || "image");
  const idx = base.lastIndexOf(".");
  return `${idx > 0 ? base.slice(0, idx) : base}.${ext}`;
}

// Reads a dropped/pasted File into a staged descriptor:
// { kind: "image" | "text" | "binary", name, mime_type, size_bytes, data_url?, content? }
export async function readDroppedFile(file) {
  if (!file) throw new Error("No file provided");
  const ext = fileExtension(file.name);
  const rawName = file.name && file.name !== "image.png"
    ? file.name
    : `pasted_${new Date().toISOString().replace(/[:.]/g, "-")}.${(String(file.type).split("/")[1] || "png").replace(/[^a-z0-9]/gi, "")}`;

  if (isImageFile(file)) {
    let dataUrl = await readFileAs(file, "readAsDataURL");
    let mimeType = file.type || "image/png";
    let name = rawName;
    let resized = false;
    if (dataUrl.length > MAX_INLINE_DATA_CHARS) {
      const shrunk = await shrinkImageDataUrl(dataUrl, MAX_INLINE_DATA_CHARS);
      if (!shrunk) {
        throw new Error(`"${file.name}" (${formatByteSize(file.size)}) is too large to upload through the edge gateway, even after downscaling.`);
      }
      dataUrl = shrunk.data_url;
      mimeType = shrunk.mime_type;
      name = replaceExtension(rawName, mimeType);
      resized = true;
    }
    return {
      kind: "image",
      name,
      mime_type: mimeType,
      size_bytes: resized ? dataUrlDecodedBytes(dataUrl) : file.size,
      original_size_bytes: file.size,
      resized,
      data_url: dataUrl
    };
  }

  if (isTextLikeFile(file)) {
    const content = await readFileAs(file, "readAsText");
    if (utf8Length(content) > MAX_INLINE_DATA_CHARS) {
      throw new Error(`"${file.name}" (${formatByteSize(file.size)}) exceeds the ~${formatByteSize(MAX_INLINE_DATA_CHARS)} per-file edge upload limit.`);
    }
    return {
      kind: "text",
      name: rawName,
      mime_type: file.type || MIME_BY_EXTENSION[ext] || "text/plain",
      size_bytes: file.size,
      content
    };
  }

  const dataUrl = await readFileAs(file, "readAsDataURL");
  if (dataUrl.length > MAX_INLINE_DATA_CHARS) {
    throw new Error(`"${file.name}" (${formatByteSize(file.size)}) exceeds the ~${formatByteSize(Math.floor(MAX_INLINE_DATA_CHARS * 0.75))} per-file edge upload limit for binary files.`);
  }
  return {
    kind: "binary",
    name: rawName,
    mime_type: file.type || "application/octet-stream",
    size_bytes: file.size,
    content: dataUrl
  };
}

export function classPathForStaged(staged, scope) {
  const ext = fileExtension(staged.name);
  const mime = String(staged.mime_type || "");
  if (staged.kind === "image" || /^(image|audio|video)\//.test(mime)) return "system.media";
  if (ext === "csv" || ext === "tsv" || mime === "text/csv" || mime === "text/tab-separated-values") return "system.table";
  if (ext === "canvas" || ext === "doodle" || mime === "application/x-flock-canvas") return "system.canvas";
  return "system.document";
}

function artifactKindForClassPath(classPath, staged) {
  if (staged.kind === "image") return "image";
  const tail = String(classPath).split(".").pop() || "document";
  if (tail === "media") return "media";
  if (tail === "table") return "table";
  if (tail === "canvas") return "canvas";
  return "document";
}

function unwrapArtifact(client, resp, fallbackError) {
  const out = unwrapClientOrThrow(client, resp);
  if (out && out.artifact && out.artifact.artifact_id) return out.artifact;
  throw new Error(fallbackError);
}

// room.artifact.upload_image (room-owned images, shown inline in chat via [img_artifact:...])
export async function uploadRoomImage(client, roomId, staged) {
  if (!roomId) throw new Error("Select a room first.");
  const payload = {
    room_id: roomId,
    name: staged.name,
    mime_type: staged.mime_type,
    size_bytes: Number(staged.size_bytes || 0),
    data_url: staged.data_url
  };
  if (!fitsEdgeRequest(payload)) throw new Error(`"${staged.name}" is too large for a single edge request.`);
  const resp = await client.call("room/artifact/upload_image", payload);
  return unwrapArtifact(client, resp, `Failed uploading image "${staged.name}" to room artifacts`);
}

// room.artifact.save (owner_type "principal" => Personal Storage, owner_type "room" => Room Artifacts)
export async function saveStagedFileArtifact(client, { ownerType, ownerId, staged, tags = "dropped" }) {
  const scope = ownerType === "room" ? "room" : "personal";
  const owner_id = scope === "room" ? ownerId : client.principalId;
  if (!owner_id) throw new Error(scope === "room" ? "Select a room first." : "Missing principal identity.");
  const class_path = classPathForStaged(staged, scope);
  const content = staged.kind === "image" ? staged.data_url : String(staged.content ?? "");
  const payload = {
    artifact_id: "",
    owner_type: scope === "room" ? "room" : "principal",
    owner_id,
    class_path,
    name: staged.name,
    artifact_kind: artifactKindForClassPath(class_path, staged),
    storage_uri: `${scope}://${owner_id}/${staged.name}`,
    mime_type: staged.mime_type,
    tags,
    description: staged.resized ? `Dropped file (downscaled from ${formatByteSize(staged.original_size_bytes)})` : "Dropped file",
    allow_copy: "true",
    macro_class_path: "",
    content
  };
  if (!fitsEdgeRequest(payload)) throw new Error(`"${staged.name}" is too large for a single edge request.`);
  const resp = await client.call("room/artifact/save", payload);
  return unwrapArtifact(client, resp, `Failed saving "${staged.name}" as an artifact`);
}

// Saves a staged file into a room: images via room.artifact.upload_image, everything else via room.artifact.save.
// Returns { artifact, tag } where tag is the chat reference ([img_artifact:...] or [file_artifact:...]).
export async function saveStagedToRoom(client, roomId, staged) {
  if (staged.kind === "image") {
    const artifact = await uploadRoomImage(client, roomId, staged);
    return {
      artifact,
      tag: `[img_artifact:${artifact.artifact_id}:${sanitizeTagName(artifact.name || staged.name)}:${Number(artifact.size_bytes || staged.size_bytes || 0)}]`
    };
  }
  const artifact = await saveStagedFileArtifact(client, { ownerType: "room", ownerId: roomId, staged });
  return {
    artifact,
    tag: `[file_artifact:${artifact.artifact_id}:${sanitizeTagName(artifact.name || staged.name)}:${Number(staged.size_bytes || artifact.size_bytes || 0)}]`
  };
}

export function dataTransferHasFiles(e) {
  return Boolean(e && e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files"));
}

// Binds dragenter/dragover/dragleave/drop on one or more targets with a shared highlight overlay rendered inside `host`.
// Only OS file drags (dataTransfer.types includes "Files") are intercepted; text drags keep native behaviour.
// Returns a detach() function.
export function attachFileDropZone({ host, targets = [], label = "Drop files to upload", onFiles }) {
  const allTargets = Array.from(new Set([host, ...targets].filter(Boolean)));
  let overlay = null;
  const cleanLabel = String(label || "Drop files to upload").replace(/^[^\w\s]+\s*/, "").trim() || "Drop files to upload";

  function ensureOverlay() {
    if (overlay && overlay.isConnected && overlay.parentElement === host) return overlay;
    if (getComputedStyle(host).position === "static") host.style.position = "relative";
    overlay = document.createElement("div");
    overlay.className = "file-drop-overlay";
    overlay.style.cssText = "position:absolute;inset:4px;z-index:60;pointer-events:none;display:flex;align-items:center;justify-content:center;border:2px dashed var(--accent);border-radius:10px;background:var(--bg-backdrop);backdrop-filter:blur(2px);";
    const pill = document.createElement("span");
    pill.style.cssText = "display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border-radius:999px;background:var(--bg-panel);border:1px solid var(--accent-border);color:var(--accent-text);font-weight:800;font-size:0.82rem;font-family:monospace;box-shadow:var(--shadow-md);";
    const ico = createSvgIcon("upload", { size: 15 });
    if (ico) pill.appendChild(ico);
    pill.appendChild(document.createTextNode(cleanLabel));
    overlay.appendChild(pill);
    host.appendChild(overlay);
    return overlay;
  }

  function show() {
    ensureOverlay().style.display = "flex";
    host.classList.add("is-file-drag-over");
  }

  function hide() {
    if (overlay) overlay.style.display = "none";
    host.classList.remove("is-file-drag-over");
  }

  const onEnterOrOver = (e) => {
    if (!dataTransferHasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    show();
  };
  const onLeave = (e) => {
    if (!dataTransferHasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    const next = e.relatedTarget;
    if (next && host.contains(next)) return;
    hide();
  };
  const onDrop = (e) => {
    if (!dataTransferHasFiles(e)) return;
    e.preventDefault();
    e.stopPropagation();
    hide();
    const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
    if (files.length && typeof onFiles === "function") onFiles(files);
  };
  const onWindowReset = () => hide();

  for (const t of allTargets) {
    t.addEventListener("dragenter", onEnterOrOver);
    t.addEventListener("dragover", onEnterOrOver);
    t.addEventListener("dragleave", onLeave);
    t.addEventListener("drop", onDrop);
  }
  window.addEventListener("drop", onWindowReset);
  window.addEventListener("dragend", onWindowReset);

  return function detach() {
    for (const t of allTargets) {
      t.removeEventListener("dragenter", onEnterOrOver);
      t.removeEventListener("dragover", onEnterOrOver);
      t.removeEventListener("dragleave", onLeave);
      t.removeEventListener("drop", onDrop);
    }
    window.removeEventListener("drop", onWindowReset);
    window.removeEventListener("dragend", onWindowReset);
    if (overlay && overlay.parentElement) overlay.remove();
    overlay = null;
  };
}

// Small transient toast used to report upload progress/errors without blocking alert() loops
export function showUploadToast(message, tone = "info") {
  const colors = tone === "error"
    ? "background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);"
    : (tone === "ok"
        ? "background:var(--status-success-bg);border:1px solid var(--status-success-border);color:var(--status-success);"
        : "background:var(--status-info-bg);border:1px solid var(--status-info-border);color:var(--status-info);");
  const el = document.createElement("div");
  el.style.cssText = `position:fixed;right:16px;bottom:16px;z-index:10000;max-width:420px;padding:9px 13px;border-radius:8px;font-size:0.78rem;box-shadow:var(--shadow-md);${colors}`;
  el.textContent = message;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), tone === "error" ? 7000 : 3500);
  return el;
}
