// SPDX-License-Identifier: Apache-2.0
// Session-persistent bounded LRU cache for Room/Personal Artifacts and Chat Inline Images.
// Survives workspace tab switches and room toggles without re-downloading payloads.

export const MAX_ARTIFACT_ENTRIES = 64;
export const MAX_ARTIFACT_BYTES = 24 * 1024 * 1024;
export const MAX_IMAGE_ENTRIES = 128;
export const MAX_IMAGE_BYTES = 32 * 1024 * 1024;

const _artifactCache = new Map(); // artifact_id -> { artifact, bytes, updatedAt }
let _artifactBytes = 0;
const _inFlightArtifacts = new Map(); // artifact_id -> Promise<object|null>

const _imageCache = new Map(); // artifact_id -> { url, isBlob, deleted, bytes, updatedAt }
let _imageBytes = 0;
const _inFlightImages = new Map(); // artifact_id -> Promise<string|null>

function parseMeta(raw) {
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

export function artifactNeedsHydration(art) {
  if (!art || typeof art !== "object" || !art.artifact_id) return false;
  const meta = parseMeta(art.metadata);
  const kindLower = String(art.artifact_kind || meta.kind || meta.type || "").toLowerCase();
  if (kindLower === "feed_subscription" || kindLower === "gameserver" || kindLower === "scheduled_task") {
    return false;
  }
  const hasInlineContent = meta.content !== undefined && meta.content !== null && meta.content !== "";
  const expectsContent = Boolean(
    art.has_content ||
    Number(art.content_length || 0) > 0 ||
    Number(art.size_bytes || 0) > 0
  );
  const missingContent = expectsContent && !hasInlineContent;
  const missingDataUri = Boolean(art.has_data_uri) && !String(art.storage_uri || "");
  return missingContent || missingDataUri;
}

function estimateArtifactBytes(art) {
  const meta = parseMeta(art?.metadata);
  const contentLen = typeof meta.content === "string" ? meta.content.length : 0;
  const uriLen = typeof art?.storage_uri === "string" ? art.storage_uri.length : 0;
  const declared = Number(art?.size_bytes || 0);
  return Math.max(256, contentLen + uriLen, declared);
}

function maybeRevokeUrl(url, isBlob) {
  if (isBlob && url && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
    try { URL.revokeObjectURL(url); } catch (_) {}
  }
}

export const SAFE_MEDIA_MIMES = new Set([
  "image/png",
  "image/jpeg",
  "image/jpg",
  "image/gif",
  "image/webp",
  "image/avif",
  "image/bmp",
  "image/x-icon",
  "audio/mpeg",
  "audio/mp3",
  "audio/ogg",
  "audio/wav",
  "audio/webm",
  "audio/aac",
  "audio/flac",
  "video/mp4",
  "video/webm",
  "video/ogg",
  "application/pdf"
]);

export function isSafeMediaMime(mime) {
  const clean = String(mime || "").split(";")[0].trim().toLowerCase();
  return Boolean(clean && SAFE_MEDIA_MIMES.has(clean));
}

export function toRenderableMediaUrl(rawUrl) {
  const raw = String(rawUrl || "").trim();
  if (!raw) return "";
  if (raw.startsWith("blob:")) return raw;
  if (raw.startsWith("https://") || raw.startsWith("http://")) return raw;
  if (raw.startsWith("/") && !raw.startsWith("//")) return raw;
  const dm = raw.match(/^data:([^;,]+)(?:;[^,]*)?;base64,([A-Za-z0-9+/=\s]+)$/i);
  if (dm && isSafeMediaMime(dm[1])) {
    return raw;
  }
  return "";
}

export function dataUrlToBlobUrl(dataUrl) {
  const raw = String(dataUrl || "").trim();
  if (!raw || raw.startsWith("blob:")) return raw;
  const match = raw.match(/^data:([^;,]+)?(?:;[^,]*)?;base64,([A-Za-z0-9+/=\s]+)$/i);
  if (!match) return toRenderableMediaUrl(raw);
  const mime = (match[1] || "").split(";")[0].trim().toLowerCase();
  if (!isSafeMediaMime(mime)) return "";
  if (
    typeof Blob === "undefined" ||
    typeof URL === "undefined" ||
    typeof URL.createObjectURL !== "function" ||
    typeof atob !== "function"
  ) {
    return raw;
  }
  try {
    const bin = atob(match[2].replace(/\s+/g, ""));
    const len = bin.length;
    const bytes = new Uint8Array(len);
    for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i);
    const blob = new Blob([bytes], { type: mime });
    return URL.createObjectURL(blob);
  } catch (_) {
    return raw;
  }
}

function evictArtifactsIfNeeded(incomingBytes) {
  while (
    _artifactCache.size > 0 &&
    (_artifactCache.size >= MAX_ARTIFACT_ENTRIES || (_artifactBytes + incomingBytes) > MAX_ARTIFACT_BYTES)
  ) {
    const oldestKey = _artifactCache.keys().next().value;
    const evicted = _artifactCache.get(oldestKey);
    _artifactCache.delete(oldestKey);
    if (evicted) _artifactBytes = Math.max(0, _artifactBytes - evicted.bytes);
  }
}

function evictImagesIfNeeded(incomingBytes) {
  while (
    _imageCache.size > 0 &&
    (_imageCache.size >= MAX_IMAGE_ENTRIES || (_imageBytes + incomingBytes) > MAX_IMAGE_BYTES)
  ) {
    const oldestKey = _imageCache.keys().next().value;
    const evicted = _imageCache.get(oldestKey);
    _imageCache.delete(oldestKey);
    if (evicted) {
      _imageBytes = Math.max(0, _imageBytes - evicted.bytes);
      maybeRevokeUrl(evicted.url, evicted.isBlob);
    }
  }
}

export function expandMirroredArtifact(art) {
  if (!art || typeof art !== "object") return art;
  const meta = parseMeta(art.metadata);
  if (meta._content_mirrors_storage_uri !== true) return art;
  const nextMeta = { ...meta };
  delete nextMeta._content_mirrors_storage_uri;
  if (art.storage_uri) {
    nextMeta.content = String(art.storage_uri);
  }
  return { ...art, metadata: nextMeta };
}

export function mergeArtifactWithStub(stub, fullArt) {
  const expandedFull = expandMirroredArtifact(fullArt);
  if (!stub) return expandedFull;
  if (!expandedFull) return stub;
  const stubMeta = parseMeta(stub.metadata);
  const fullMeta = parseMeta(expandedFull.metadata);
  const mergedMeta = {
    ...fullMeta,
    ...stubMeta,
    ...(fullMeta.content !== undefined && (stubMeta.content === undefined || stubMeta.content === "") ? { content: fullMeta.content } : {})
  };
  return {
    ...expandedFull,
    ...stub,
    storage_uri: String(stub.storage_uri || expandedFull.storage_uri || ""),
    metadata: mergedMeta,
    has_content: Boolean(stub.has_content && mergedMeta.content === undefined),
    has_data_uri: Boolean(stub.has_data_uri && !String(stub.storage_uri || expandedFull.storage_uri || ""))
  };
}

export function getCachedArtifact(artId, expectedUpdatedAt = null) {
  if (!artId || !_artifactCache.has(artId)) return null;
  const entry = _artifactCache.get(artId);
  if (
    expectedUpdatedAt !== null &&
    expectedUpdatedAt !== undefined &&
    entry.updatedAt !== null &&
    entry.updatedAt !== undefined &&
    String(entry.updatedAt) !== String(expectedUpdatedAt)
  ) {
    _artifactCache.delete(artId);
    _artifactBytes = Math.max(0, _artifactBytes - entry.bytes);
    return null;
  }
  _artifactCache.delete(artId);
  _artifactCache.set(artId, entry);
  return entry.artifact;
}

export function primeArtifact(artifact) {
  if (!artifact || !artifact.artifact_id || artifactNeedsHydration(artifact)) return;
  const artId = String(artifact.artifact_id);
  const existing = _artifactCache.get(artId);
  if (existing) {
    _artifactCache.delete(artId);
    _artifactBytes = Math.max(0, _artifactBytes - existing.bytes);
  }
  const bytes = estimateArtifactBytes(artifact);
  if (bytes > MAX_ARTIFACT_BYTES) return;
  evictArtifactsIfNeeded(bytes);
  _artifactCache.set(artId, {
    artifact,
    bytes,
    updatedAt: artifact.updated_at !== undefined ? artifact.updated_at : null
  });
  _artifactBytes += bytes;
}

export async function fetchArtifact(client, stubOrId, { forceRefresh = false } = {}) {
  const stub = (typeof stubOrId === "object" && stubOrId !== null) ? stubOrId : null;
  const artId = String(stub ? (stub.artifact_id || "") : (stubOrId || "")).trim();
  if (!artId) return stub;

  if (!forceRefresh && stub && !artifactNeedsHydration(stub)) {
    primeArtifact(stub);
    return stub;
  }

  if (!forceRefresh) {
    const cached = getCachedArtifact(artId, stub ? stub.updated_at : null);
    if (cached) {
      return stub ? mergeArtifactWithStub(stub, cached) : cached;
    }
  }

  const versionTag = stub && stub.updated_at !== undefined && stub.updated_at !== null
    ? String(stub.updated_at)
    : "";
  const inflightKey = `${artId}::${versionTag}`;
  if (_inFlightArtifacts.has(inflightKey)) {
    const full = await _inFlightArtifacts.get(inflightKey);
    return stub ? mergeArtifactWithStub(stub, full) : full;
  }

  if (!client || typeof client.call !== "function") return stub;

  const reqPromise = (async () => {
    try {
      const resp = await client.call("room/artifact/get", { artifact_id: artId });
      const out = typeof client.unwrapResult === "function" ? (client.unwrapResult(resp) || {}) : (resp || {});
      const full = expandMirroredArtifact(out.artifact || null);
      if (full && full.artifact_id) {
        primeArtifact(full);
        return full;
      }
      return null;
    } finally {
      _inFlightArtifacts.delete(inflightKey);
    }
  })();

  _inFlightArtifacts.set(inflightKey, reqPromise);
  const resolved = await reqPromise;
  return stub ? mergeArtifactWithStub(stub, resolved) : resolved;
}

export function getCachedImageUrl(artId, expectedUpdatedAt = null) {
  if (!artId || !_imageCache.has(artId)) return null;
  const entry = _imageCache.get(artId);
  if (
    expectedUpdatedAt !== null &&
    expectedUpdatedAt !== undefined &&
    entry.updatedAt !== null &&
    entry.updatedAt !== undefined &&
    String(entry.updatedAt) !== String(expectedUpdatedAt)
  ) {
    _imageCache.delete(artId);
    _imageBytes = Math.max(0, _imageBytes - entry.bytes);
    maybeRevokeUrl(entry.url, entry.isBlob);
    return null;
  }
  _imageCache.delete(artId);
  _imageCache.set(artId, entry);
  return entry.deleted ? "DELETED" : entry.url;
}

export function primeImageUrl(artId, dataUrl, updatedAt = null) {
  if (!artId || !dataUrl) return null;
  const key = String(artId);
  const existing = _imageCache.get(key);
  if (existing) {
    _imageCache.delete(key);
    _imageBytes = Math.max(0, _imageBytes - existing.bytes);
    if (existing.isBlob && existing.url !== dataUrl) {
      maybeRevokeUrl(existing.url, true);
    }
  }
  const bytes = Math.max(256, String(dataUrl).length);
  if (bytes <= MAX_IMAGE_BYTES) {
    evictImagesIfNeeded(bytes);
  }
  const url = dataUrlToBlobUrl(dataUrl);
  if (!url) return "";
  const isBlob = typeof url === "string" && url.startsWith("blob:");
  _imageCache.set(key, {
    url,
    isBlob,
    deleted: false,
    bytes: Math.min(bytes, MAX_IMAGE_BYTES),
    updatedAt
  });
  _imageBytes += Math.min(bytes, MAX_IMAGE_BYTES);
  return url;
}

export async function fetchImageUrl(client, artId) {
  const key = String(artId || "").trim();
  if (!key) return null;
  const cached = getCachedImageUrl(key);
  if (cached) return cached;

  if (_inFlightImages.has(key)) {
    return await _inFlightImages.get(key);
  }

  if (!client || typeof client.call !== "function") return null;

  const reqPromise = (async () => {
    try {
      const resp = await client.call("room/artifact/get_image", { artifact_id: key });
      const out = typeof client.unwrapResult === "function" ? (client.unwrapResult(resp) || {}) : (resp || {});
      if (out.image && out.image.data_url) {
        return primeImageUrl(key, out.image.data_url, out.image.updated_at ?? null);
      }
      if (!resp || resp.status === "ok") {
        markArtifactDeleted(key);
        return "DELETED";
      }
      return null;
    } finally {
      _inFlightImages.delete(key);
    }
  })();

  _inFlightImages.set(key, reqPromise);
  return await reqPromise;
}

export function invalidateArtifact(artId) {
  const key = String(artId || "").trim();
  if (!key) return;
  const aEntry = _artifactCache.get(key);
  if (aEntry) {
    _artifactCache.delete(key);
    _artifactBytes = Math.max(0, _artifactBytes - aEntry.bytes);
  }
  for (const fk of Array.from(_inFlightArtifacts.keys())) {
    if (fk.startsWith(`${key}::`)) _inFlightArtifacts.delete(fk);
  }
  const iEntry = _imageCache.get(key);
  if (iEntry) {
    _imageCache.delete(key);
    _imageBytes = Math.max(0, _imageBytes - iEntry.bytes);
    maybeRevokeUrl(iEntry.url, iEntry.isBlob);
  }
}

export function invalidateArtifactsForRoom(roomId) {
  const rid = String(roomId || "").trim();
  if (!rid) return;
  for (const [k, entry] of Array.from(_artifactCache.entries())) {
    const art = entry?.artifact;
    if (art && art.owner_type === "room" && String(art.owner_id || "") === rid) {
      _artifactCache.delete(k);
      _artifactBytes = Math.max(0, _artifactBytes - (entry.bytes || 0));
      for (const fk of Array.from(_inFlightArtifacts.keys())) {
        if (fk.startsWith(`${k}::`)) _inFlightArtifacts.delete(fk);
      }
    }
  }
}

export function markArtifactDeleted(artId) {
  const key = String(artId || "").trim();
  if (!key) return;
  invalidateArtifact(key);
  evictImagesIfNeeded(64);
  _imageCache.set(key, { url: "DELETED", isBlob: false, deleted: true, bytes: 64, updatedAt: null });
  _imageBytes += 64;
}

export function clearArtifactCaches() {
  for (const entry of _imageCache.values()) {
    maybeRevokeUrl(entry.url, entry.isBlob);
  }
  _imageCache.clear();
  _imageBytes = 0;
  _inFlightImages.clear();
  _artifactCache.clear();
  _artifactBytes = 0;
  _inFlightArtifacts.clear();
}

export function getArtifactCacheStats() {
  return {
    artifactCount: _artifactCache.size,
    artifactBytes: _artifactBytes,
    imageCount: _imageCache.size,
    imageBytes: _imageBytes
  };
}
