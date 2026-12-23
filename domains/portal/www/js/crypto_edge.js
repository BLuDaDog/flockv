// SPDX-License-Identifier: Apache-2.0
// Pure-JS secp256k1 + BIP-340 Schnorr + Bech32 + Edge RPC Client + Date Formatter (Fixes Tracker ID #11)

export const FlockCrypto = (() => {
  const P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2Fn;
  const N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141n;
  const GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798n;
  const GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8n;
  const G = [GX, GY];
  const BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l";

  const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
  ]);

  function rotr(n, x) { return (x >>> n) | (x << (32 - n)); }

  function sha256(msgBytes) {
    const l = msgBytes.length;
    const bitLenHi = Math.floor((l * 8) / 0x100000000);
    const bitLenLo = (l * 8) >>> 0;
    const padLen = ((l + 9 + 63) & ~63);
    const buf = new Uint8Array(padLen);
    buf.set(msgBytes, 0);
    buf[l] = 0x80;
    const dv = new DataView(buf.buffer);
    dv.setUint32(padLen - 8, bitLenHi, false);
    dv.setUint32(padLen - 4, bitLenLo, false);

    let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
    let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    const w = new Uint32Array(64);

    for (let off = 0; off < padLen; off += 64) {
      for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
      for (let i = 16; i < 64; i++) {
        const s0 = rotr(7, w[i - 15]) ^ rotr(18, w[i - 15]) ^ (w[i - 15] >>> 3);
        const s1 = rotr(17, w[i - 2]) ^ rotr(19, w[i - 2]) ^ (w[i - 2] >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (let i = 0; i < 64; i++) {
        const S1 = rotr(6, e) ^ rotr(11, e) ^ rotr(25, e);
        const ch = (e & f) ^ (~e & g);
        const temp1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
        const S0 = rotr(2, a) ^ rotr(13, a) ^ rotr(22, a);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const temp2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }
    const out = new Uint8Array(32);
    const outDv = new DataView(out.buffer);
    [h0, h1, h2, h3, h4, h5, h6, h7].forEach((v, i) => outDv.setUint32(i * 4, v, false));
    return out;
  }

  function utf8ToBytes(str) { return new TextEncoder().encode(str); }
  function bytesToHex(bytes) {
    return Array.from(bytes).map(b => b.toString(16).padStart(2, "0")).join("");
  }
  function hexToBytes(hex) {
    const clean = hex.trim().toLowerCase();
    const out = new Uint8Array(clean.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
    return out;
  }
  function concatBytes(...arrays) {
    const total = arrays.reduce((acc, a) => acc + a.length, 0);
    const res = new Uint8Array(total);
    let off = 0;
    for (const a of arrays) { res.set(a, off); off += a.length; }
    return res;
  }
  function bytesToBigInt(bytes) {
    return BigInt("0x" + (bytesToHex(bytes) || "0"));
  }
  function bigIntTo32Bytes(num) {
    return hexToBytes(num.toString(16).padStart(64, "0"));
  }

  function mod(a, m = P) { const r = a % m; return r >= 0n ? r : r + m; }
  function modPow(base, exp, m = P) {
    let res = 1n, b = mod(base, m), e = exp;
    while (e > 0n) {
      if (e & 1n) res = (res * b) % m;
      b = (b * b) % m;
      e >>= 1n;
    }
    return res;
  }
  function modInv(a, m = P) { return modPow(mod(a, m), m - 2n, m); }

  function pointAdd(p1, p2) {
    if (!p1) return p2;
    if (!p2) return p1;
    const [x1, y1] = p1, [x2, y2] = p2;
    if (x1 === x2 && y1 !== y2) return null;
    const lam = (x1 === x2)
      ? mod(3n * x1 * x1 * modInv(2n * y1, P), P)
      : mod((y2 - y1) * modInv(x2 - x1, P), P);
    const x3 = mod(lam * lam - x1 - x2, P);
    const y3 = mod(lam * (x1 - x3) - y1, P);
    return [x3, y3];
  }

  function pointMul(pt, scalar) {
    let res = null, addend = pt, n = mod(scalar, N);
    while (n > 0n) {
      if (n & 1n) res = pointAdd(res, addend);
      addend = pointAdd(addend, addend);
      n >>= 1n;
    }
    return res;
  }

  function taggedHash(tag, msgBytes) {
    const tagHash = sha256(utf8ToBytes(tag));
    return sha256(concatBytes(tagHash, tagHash, msgBytes));
  }

  function bech32Polymod(values) {
    const GEN = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3];
    let chk = 1;
    for (const v of values) {
      const top = chk >> 25;
      chk = ((chk & 0x1ffffff) << 5) ^ v;
      for (let i = 0; i < 5; i++) if ((top >> i) & 1) chk ^= GEN[i];
    }
    return chk;
  }

  function bech32HrpExpand(hrp) {
    const ret = [];
    for (let i = 0; i < hrp.length; i++) ret.push(hrp.charCodeAt(i) >> 5);
    ret.push(0);
    for (let i = 0; i < hrp.length; i++) ret.push(hrp.charCodeAt(i) & 31);
    return ret;
  }

  function convertBits(data, fromBits, toBits, pad = true) {
    let acc = 0, bits = 0;
    const ret = [], maxv = (1 << toBits) - 1;
    for (const value of data) {
      if (value < 0 || (value >> fromBits) !== 0) return null;
      acc = (acc << fromBits) | value;
      bits += fromBits;
      while (bits >= toBits) {
        bits -= toBits;
        ret.push((acc >> bits) & maxv);
      }
    }
    if (pad) {
      if (bits > 0) ret.push((acc << (toBits - bits)) & maxv);
    } else if (bits >= fromBits || ((acc << (toBits - bits)) & maxv)) {
      return null;
    }
    return ret;
  }

  function bech32Encode(hrp, bytes) {
    const data5 = convertBits(bytes, 8, 5, true);
    const values = bech32HrpExpand(hrp).concat(data5);
    const polymod = bech32Polymod(values.concat([0, 0, 0, 0, 0, 0])) ^ 1;
    const checksum = [];
    for (let i = 0; i < 6; i++) checksum.push((polymod >> (5 * (5 - i))) & 31);
    return hrp + "1" + data5.concat(checksum).map(d => BECH32_CHARSET[d]).join("");
  }

  function bech32Decode(str) {
    if (typeof str !== "string") return null;
    const trimmed = str.trim();
    if (trimmed.length < 8 || trimmed.length > 90) return null;
    let hasLower = false, hasUpper = false;
    for (let i = 0; i < trimmed.length; i++) {
      const code = trimmed.charCodeAt(i);
      if (code < 33 || code > 126) return null;
      if (code >= 97 && code <= 122) hasLower = true;
      if (code >= 65 && code <= 90) hasUpper = true;
    }
    if (hasLower && hasUpper) return null;
    const s = trimmed.toLowerCase();
    const pos = s.lastIndexOf("1");
    if (pos < 1 || pos + 7 > s.length) return null;
    const hrp = s.slice(0, pos), data = [];
    for (let i = pos + 1; i < s.length; i++) {
      const idx = BECH32_CHARSET.indexOf(s[i]);
      if (idx === -1) return null;
      data.push(idx);
    }
    if (bech32Polymod(bech32HrpExpand(hrp).concat(data)) !== 1) return null;
    const decoded = convertBits(data.slice(0, -6), 5, 8, false);
    return decoded ? { hrp, bytes: new Uint8Array(decoded) } : null;
  }

  function deriveFromPrivHex(privHex) {
    const clean = privHex.trim().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(clean)) throw new Error("Invalid 32-byte private key hex");
    const d = BigInt("0x" + clean);
    if (d <= 0n || d >= N) throw new Error("Private scalar out of range");
    const [px] = pointMul(G, d);
    const pubBytes = bigIntTo32Bytes(px);
    const privBytes = bigIntTo32Bytes(d);
    return {
      privHex: bytesToHex(privBytes),
      pubHex: bytesToHex(pubBytes),
      nsec: bech32Encode("nsec", privBytes),
      npub: bech32Encode("npub", pubBytes)
    };
  }

  function generateKeypair() {
    while (true) {
      const rand = new Uint8Array(32);
      crypto.getRandomValues(rand);
      let d = bytesToBigInt(rand);
      if (d >= 1n && d < N) {
        const [, py] = pointMul(G, d);
        if ((py & 1n) !== 0n) d = N - d;
        return deriveFromPrivHex(d.toString(16).padStart(64, "0"));
      }
    }
  }

  function schnorrSign(privHex, msgHashBytes) {
    let d = BigInt("0x" + privHex);
    const [px, py] = pointMul(G, d);
    if ((py & 1n) !== 0n) d = N - d;
    const aux = new Uint8Array(32);
    crypto.getRandomValues(aux);
    const t = d ^ bytesToBigInt(taggedHash("BIP0340/aux", aux));
    const pxBytes = bigIntTo32Bytes(px);
    const tBytes = bigIntTo32Bytes(t);
    const rand = taggedHash("BIP0340/nonce", concatBytes(tBytes, pxBytes, msgHashBytes));
    let k = mod(bytesToBigInt(rand), N);
    if (k === 0n) throw new Error("Schnorr nonce zero");
    const [rx, ry] = pointMul(G, k);
    if ((ry & 1n) !== 0n) k = N - k;
    const rxBytes = bigIntTo32Bytes(rx);
    const eBytes = taggedHash("BIP0340/challenge", concatBytes(rxBytes, pxBytes, msgHashBytes));
    const e = mod(bytesToBigInt(eBytes), N);
    const s = mod(k + e * d, N);
    return bytesToHex(concatBytes(rxBytes, bigIntTo32Bytes(s)));
  }

  return {
    sha256, utf8ToBytes, bytesToHex, hexToBytes,
    bech32Encode, bech32Decode, deriveFromPrivHex, generateKeypair, schnorrSign
  };
})();

// Global Date + Time formatter (Fixes Tracker ID #11: always show YYYY-MM-DD HH:MM:SS)
// Supports numeric epoch (seconds or ms) and ISO-8601 strings (including Docker nanosecond timestamps).
export function formatDateTime(val) {
  if (val === null || val === undefined || val === "") return "";
  let ms = NaN;
  if (typeof val === "number") {
    if (!Number.isFinite(val) || val <= 0) return "";
    ms = val > 1e12 ? val : val * 1000;
  } else {
    const raw = String(val).trim();
    if (!raw || raw.startsWith("0001-01-01")) return "";
    if (/^-?\d+(?:\.\d+)?$/.test(raw)) {
      const n = Number(raw);
      if (!Number.isFinite(n) || n <= 0) return "";
      ms = n > 1e12 ? n : n * 1000;
    } else {
      const normalizedIso = raw.replace(/(\.\d{3})\d+/, "$1");
      ms = Date.parse(normalizedIso);
      if (!Number.isFinite(ms) || ms <= 0) return "";
    }
  }
  const d = new Date(ms);
  if (isNaN(d.getTime())) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** Escape untrusted text and render safe Markdown subset (headings, bullets, numbered lists, bold, inline code, fenced code blocks). */
export function renderSafeMarkdownHtml(mdText) {
  const escaped = escapeHtml(String(mdText ?? ""));
  if (!escaped) return "";
  const formatInline = (line) => String(line ?? "")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`\n]+)`/g, `<code style="background:rgba(148,163,184,0.16);padding:1px 4px;border-radius:3px;font-size:0.73rem;">$1</code>`);
  const blocks = escaped.split(/```[\w-]*\n([\s\S]*?)```/g);
  return blocks.map((part, idx) => {
    if (idx % 2 === 1) {
      return `<pre style="margin:6px 0;padding:8px;background:#070b14;border:1px solid var(--border);border-radius:5px;font-family:monospace;font-size:0.74rem;overflow:auto;white-space:pre;">${part}</pre>`;
    }
    return part
      .split("\n")
      .map((line) => {
        if (!line.trim()) return `<div style="height:5px;"></div>`;
        if (/^###\s+/.test(line)) return `<div style="font-size:0.86rem;font-weight:700;color:#e2e8f0;margin:6px 0 2px;">${formatInline(line.replace(/^###\s+/, ""))}</div>`;
        if (/^##\s+/.test(line)) return `<div style="font-size:0.94rem;font-weight:700;color:#93c5fd;margin:7px 0 3px;">${formatInline(line.replace(/^##\s+/, ""))}</div>`;
        if (/^#\s+/.test(line)) return `<div style="font-size:1.02rem;font-weight:700;color:#f8fafc;margin:8px 0 4px;">${formatInline(line.replace(/^#\s+/, ""))}</div>`;
        if (/^\s*[-*]\s+/.test(line)) return `<div style="padding-left:12px;margin:2px 0;">• ${formatInline(line.replace(/^\s*[-*]\s+/, ""))}</div>`;
        const numMatch = line.match(/^\s*(\d+)\.\s+(.*)$/);
        if (numMatch) return `<div style="padding-left:12px;margin:2px 0;">${numMatch[1]}. ${formatInline(numMatch[2])}</div>`;
        return `<div style="margin:2px 0;">${formatInline(line)}</div>`;
      })
      .join("");
  }).join("");
}

/** Validate hex or rgb/rgba color strings before inline CSS/SVG interpolation. */
export function sanitizeCssColor(val, fallback = "#64748b") {
  const safeFallback = /^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{5})?$/.test(String(fallback || ""))
    ? String(fallback)
    : "#64748b";
  const s = String(val ?? "").trim();
  if (/^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{5})?$/.test(s)) {
    return s;
  }
  if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*(?:0|1|0?\.\d+))?\s*\)$/.test(s)) {
    return s;
  }
  return safeFallback;
}

export function unwrapAvatarIcon(v) {
  if (!v) return "";
  if (typeof v === "object") {
    return typeof v.value === "string" ? v.value.trim() : "";
  }
  if (typeof v === "string") {
    const s = v.trim();
    if (!s || s === "[object Object]") return "";
    if (s.startsWith("{")) {
      try {
        const parsed = JSON.parse(s);
        return parsed && typeof parsed.value === "string" ? parsed.value.trim() : "";
      } catch (_) {
        return "";
      }
    }
    return s;
  }
  return "";
}

// Wildcard capability stem matcher (matches hierarchical dot-delimited stems)
export function hasCapability(capabilities, requiredCap) {
  if (!requiredCap) return true;
  if (!Array.isArray(capabilities)) return false;
  if (capabilities.includes("*")) return true;
  for (const cap of capabilities) {
    if (cap === requiredCap) return true;
    if (cap.endsWith(".*")) {
      const prefix = cap.slice(0, -1); // keep trailing dot
      if (requiredCap.startsWith(prefix) || requiredCap === cap.slice(0, -2)) return true;
    }
  }
  return false;
}

export const FAILURE_STATUSES = new Set([
  "error",
  "failed",
  "denied",
  "forbidden",
  "rejected",
  "throttled",
  "cancelled"
]);

/**
 * Unwraps an Edge/RPC response envelope and throws on top-level or nested failures
 * (including HTTP 200 envelopes containing nested `{status: "failed", error: "..."}`).
 */
export function unwrapEdgeResult(resp, unwrapOrClient = null) {
  if (!resp || typeof resp !== "object") {
    throw new Error("Empty or invalid response from server.");
  }

  const unwrapFn = typeof unwrapOrClient === "function"
    ? unwrapOrClient
    : (unwrapOrClient && typeof unwrapOrClient.unwrapResult === "function"
      ? (r) => unwrapOrClient.unwrapResult(r)
      : null);

  const normStatus = (st) => (typeof st === "string" ? st.trim().toLowerCase() : "");
  const isFailureStatus = (st) => FAILURE_STATUSES.has(normStatus(st));
  const pickStr = (obj, keys) => {
    if (!obj || typeof obj !== "object") return "";
    for (const k of keys) {
      if (typeof obj[k] === "string" && obj[k].trim()) return obj[k].trim();
    }
    return "";
  };
  const extractStrictErr = (obj) => pickStr(obj, ["error", "error_message"]);
  const extractAnyErr = (obj) => pickStr(obj, ["error", "error_message", "message", "detail"]);

  const topStatus = normStatus(resp.status);
  if (isFailureStatus(topStatus) || (topStatus !== "" && topStatus !== "ok" && topStatus !== "completed")) {
    throw new Error(
      extractAnyErr(resp) ||
      extractAnyErr(resp.data) ||
      extractAnyErr(resp.result) ||
      `Request failed (status: ${resp.status})`
    );
  }

  const topStrictErr = extractStrictErr(resp);
  if (topStrictErr) {
    throw new Error(topStrictErr);
  }

  const nestedLayers = [
    resp.data,
    resp.result,
    resp.data && typeof resp.data === "object" ? resp.data.result : null,
    resp.result && typeof resp.result === "object" ? resp.result.result : null
  ];
  for (const layer of nestedLayers) {
    if (!layer || typeof layer !== "object") continue;
    if (isFailureStatus(layer.status)) {
      throw new Error(
        extractAnyErr(layer) ||
        extractAnyErr(resp) ||
        `Workflow failed (status: ${layer.status})`
      );
    }
    const layerErr = extractStrictErr(layer);
    if (layerErr) {
      throw new Error(layerErr);
    }
  }

  const unwrapped = typeof unwrapFn === "function"
    ? unwrapFn(resp)
    : (resp.result && typeof resp.result === "object" && resp.result.result !== undefined
      ? resp.result.result
      : (resp.result !== undefined ? resp.result : resp.data));

  if (unwrapped === null || unwrapped === undefined) {
    throw new Error(extractAnyErr(resp) || "Operation failed: empty response result.");
  }

  if (typeof unwrapped === "object") {
    if (isFailureStatus(unwrapped.status)) {
      throw new Error(
        extractAnyErr(unwrapped) ||
        extractAnyErr(resp) ||
        `Workflow failed (status: ${unwrapped.status})`
      );
    }
    const unwrappedErr = extractStrictErr(unwrapped);
    if (unwrappedErr) {
      throw new Error(unwrappedErr);
    }
  }

  return unwrapped;
}

export const unwrapEdgeMutation = unwrapEdgeResult;

/** Delegates to client.unwrapOrThrow(resp) when present, falling back to unwrapEdgeResult for lightweight test mocks. */
export function unwrapClientOrThrow(client, resp) {
  if (client && typeof client.unwrapOrThrow === "function") {
    return client.unwrapOrThrow(resp);
  }
  return unwrapEdgeResult(resp, client);
}

/** Renders a non-blocking portal toast notification using safe textContent. */
export function showPortalToast(message, isError = false) {
  if (typeof document === "undefined" || !document.body) return null;
  const el = document.createElement("div");
  el.textContent = String(message || "");
  el.className = isError ? "cx-toast cx-toast-error" : "cx-toast cx-toast-success";
  if (el.dataset) el.dataset.toastType = isError ? "error" : "success";
  el.style.cssText = `position:fixed;bottom:22px;left:50%;transform:translateX(-50%);z-index:99999;max-width:min(640px,92vw);padding:7px 14px;border-radius:8px;font-size:0.76rem;font-family:monospace;background:${isError ? "#7f1d1d" : "#064e3b"};color:#f8fafc;border:1px solid ${isError ? "#ef4444" : "#10b981"};box-shadow:0 10px 30px rgba(0,0,0,0.6);white-space:pre-wrap;word-break:break-word;`;
  document.body.appendChild(el);
  const timer = setTimeout(() => {
    try { el.remove(); } catch (_) {}
  }, isError ? 4500 : 2000);
  if (timer && typeof timer.unref === "function") timer.unref();
  return el;
}

const CLIENT_ERROR_BUFFER_MAX = 20;
const _clientErrorBuffer = [];

export function scrubErrorText(raw) {
  let s = raw == null ? "" : String(raw);
  s = s.replace(/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/g, "[REDACTED]");
  s = s.replace(/\bnsec1[0-9a-z]{20,}\b/gi, "[REDACTED]");
  s = s.replace(/\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/gi, "Bearer [REDACTED]");
  s = s.replace(/\bFLOCK_([A-Z0-9_]*(?:SECRET|TOKEN|KEY|PASSWORD))\s*[:=]\s*[^\s",}]+/gi, "FLOCK_$1=[REDACTED]");
  s = s.replace(/\b((?:postgres|postgresql|redis|rediss):\/\/)[^/\s:@]+:[^@\s]+@/gi, "$1[REDACTED]@");
  s = s.replace(/\b((?:password|passwd|secret|api_key|apikey|token|nsec)\s*[:=]\s*)("[^"\\]*"|'[^'\\]*'|[^\s",}]+)/gi, "$1[REDACTED]");
  return s;
}

export function recordClientError(entry = {}) {
  const src = String(entry.source || "portal").slice(0, 32);
  const endpoint = scrubErrorText(entry.endpoint || "").slice(0, 120);
  const statusVal = entry.status !== undefined && entry.status !== null ? entry.status : null;
  const rawMsg = entry.message !== undefined && entry.message !== null ? String(entry.message) : "Unknown client error";
  const cleanMsg = scrubErrorText(rawMsg).replace(/\s+/g, " ").trim().slice(0, 240);
  const cleanStack = entry.stack
    ? scrubErrorText(String(entry.stack)).split("\n").slice(0, 2).join(" | ").slice(0, 240)
    : "";
  const rec = {
    ts: entry.ts || new Date().toISOString(),
    source: src,
    endpoint,
    status: statusVal,
    message: cleanMsg || "Error",
    ...(cleanStack ? { stack: cleanStack } : {})
  };
  _clientErrorBuffer.push(rec);
  while (_clientErrorBuffer.length > CLIENT_ERROR_BUFFER_MAX) {
    _clientErrorBuffer.shift();
  }
  return rec;
}

export function getClientErrorBuffer(limit = 10) {
  const n = Math.max(0, Math.min(CLIENT_ERROR_BUFFER_MAX, Number.isFinite(Number(limit)) ? Math.floor(Number(limit)) : 10));
  if (n === 0) return [];
  return _clientErrorBuffer.slice(-n).map(item => ({ ...item }));
}

export function clearClientErrorBuffer() {
  _clientErrorBuffer.length = 0;
}

/** Rejects non-https logout redirect targets (e.g. javascript:, data:, http:). */
export function isSafeHttpsLogoutUrl(rawUrl) {
  if (typeof rawUrl !== "string") return false;
  const trimmed = rawUrl.trim();
  if (!trimmed) return false;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "https:";
  } catch (_) {
    return false;
  }
}

export class EdgeClient {
  constructor() {
    this.privHex = localStorage.getItem("flock_edge_nsec_hex") || "";
    this.pubHex = "";
    this.npub = "";
    this.nsec = "";
    this.displayName = localStorage.getItem("flock_edge_name") || "";
    this.principalId = "guest";
    this.role = "guest";
    this.avatarIcon = "👤";
    this.identityMetadata = {};
    this.identityType = "user";
    this.instance = null; // Resolved from system.public.bootstrap_workspace (catalog_nodes kind='instance'); never guessed
    this.surface = "edge";
    this.capabilities = [];
    this.uiModules = [];
    this.domains = [];
    this.workerPortals = [];
    this.domainMap = {};
    this._inflightReads = new Map();
    this.authMode = "schnorr";
    this.serverAuthMode = "schnorr";
    this.oidcEnabled = false;
    this.disableLegacySchnorr = false;
    this.csrfToken = "";
    this.sessionSuite = "";
    this.uiPrefs = null;
    this.portalConfig = { default_shell: "workspace", default_theme: "light", brand_accent: "teal" };
    this._authInitialized = false;
    this._onSessionExpired = null;
  }

  _applyPortalConfig(rawCfg) {
    let row = rawCfg;
    if (Array.isArray(row)) row = row[0] || null;
    if (!row || typeof row !== "object") return;
    const shell = row.default_shell === "enterprise" ? "enterprise" : (row.default_shell === "workspace" ? "workspace" : this.portalConfig.default_shell);
    const theme = (row.default_theme === "dark" || row.default_theme === "light") ? row.default_theme : this.portalConfig.default_theme;
    const accent = ["teal", "blue", "indigo", "emerald"].includes(row.brand_accent) ? row.brand_accent : this.portalConfig.brand_accent;
    this.portalConfig = { default_shell: shell, default_theme: theme, brand_accent: accent };
  }

  async initAuth(opts = {}) {
    this._authInitialized = true;
    const retryDelays = Array.isArray(opts?.retryDelaysMs) ? opts.retryDelaysMs : [250, 600];
    const maxAttempts = retryDelays.length + 1;
    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
      try {
        const res = await fetch("/auth/oidc/session", {
          method: "GET",
          credentials: "same-origin",
          cache: "no-store"
        });
        if (res.status === 404) {
          this.authMode = "schnorr";
          this.serverAuthMode = "schnorr";
          this.oidcEnabled = false;
          this.disableLegacySchnorr = false;
          this.csrfToken = "";
          this.sessionSuite = "";
          this.initOrRestoreKeypair();
          return { authMode: this.authMode, authenticated: true };
        }
        if (res.status === 502 || res.status === 503 || res.status === 504) {
          if (attempt < retryDelays.length) {
            const delayMs = Number(retryDelays[attempt]) || 0;
            if (delayMs > 0) {
              await new Promise((resolve) => setTimeout(resolve, delayMs));
            }
            continue;
          }
          break;
        }
        if (res.ok) {
          const data = await res.json();
          this.serverAuthMode = String(data?.auth_mode || "schnorr").trim().toLowerCase();
          this.oidcEnabled = Boolean(data?.oidc_enabled);
          this.disableLegacySchnorr = Boolean(data?.disable_legacy_schnorr);
          this._applyPortalConfig(data);
          if (data?.authenticated) {
            this.authMode = "oidc";
            this.csrfToken = String(data.csrf_token || "");
            this.sessionSuite = String(data.suite || "");
            if (data.principal_id) this.principalId = data.principal_id;
            if (data.role) this.role = data.role;
            if (data.display_name) this.displayName = data.display_name;
            if (data.ui_prefs && typeof data.ui_prefs === "object" && !Array.isArray(data.ui_prefs)) {
              this.uiPrefs = data.ui_prefs;
            } else {
              this.uiPrefs = null;
            }
            return {
              authMode: this.authMode,
              authenticated: true,
              principalId: this.principalId,
              role: this.role,
              displayName: this.displayName,
              suite: this.sessionSuite,
              uiPrefs: this.uiPrefs,
              portalConfig: this.portalConfig
            };
          }
          this.uiPrefs = null;
          if (this.disableLegacySchnorr) {
            this.authMode = "unauthenticated";
            this.csrfToken = "";
            this.sessionSuite = "";
            this.principalId = "guest";
            this.role = "guest";
            return { authMode: this.authMode, authenticated: false };
          }
          this.authMode = "schnorr";
          this.csrfToken = "";
          this.sessionSuite = "";
          this.initOrRestoreKeypair();
          return { authMode: this.authMode, authenticated: true };
        }
        break;
      } catch (_) {
        if (attempt < retryDelays.length) {
          const delayMs = Number(retryDelays[attempt]) || 0;
          if (delayMs > 0) {
            await new Promise((resolve) => setTimeout(resolve, delayMs));
          }
          continue;
        }
      }
    }
    this.authMode = "unauthenticated";
    this.csrfToken = "";
    this.sessionSuite = "";
    this.principalId = "guest";
    this.role = "guest";
    return { authMode: this.authMode, authenticated: false, authProbeFailed: true };
  }

  canAuthenticateWs() {
    if (this.authMode === "oidc") return Boolean(this.csrfToken);
    if (this.authMode === "unauthenticated") return false;
    if (!this._authInitialized && !this.privHex) this.initOrRestoreKeypair();
    return Boolean(this.privHex);
  }

  buildWsAuthFrame(target = "ws.connect") {
    const frameType = target === "ws.resync" ? "resync" : "auth";
    if (this.authMode === "oidc") {
      if (!this.csrfToken) {
        throw new Error("Active session CSRF token missing for WebSocket authentication.");
      }
      return { type: frameType, mode: "session", csrf_token: this.csrfToken };
    }
    if (this.authMode === "unauthenticated") {
      throw new Error("Authentication required: sign in with SSO before connecting WebSocket.");
    }
    return { type: frameType, ...this.signWsHandshake(target) };
  }

  loginOidc(returnTo = null, inviteToken = null) {
    if (typeof window === "undefined") return;
    const rawRet = returnTo || ((window.location.pathname || "/") + (window.location.search || "") + (window.location.hash || ""));
    let safeRet = rawRet.startsWith("/") && !rawRet.startsWith("//") && !rawRet.startsWith("/\\") ? rawRet : "/";
    try {
      const parsed = new URL(safeRet, "https://local.invalid");
      if (parsed.searchParams.has("invite")) {
        parsed.searchParams.delete("invite");
      }
      if (parsed.searchParams.has("auth_error")) {
        parsed.searchParams.delete("auth_error");
      }
      safeRet = `${parsed.pathname || "/"}${parsed.search || ""}${parsed.hash || ""}`;
    } catch (_) {}
    const cleanInvite = typeof inviteToken === "string" ? inviteToken.trim() : "";
    let loginUrl = `/auth/oidc/login?return_to=${encodeURIComponent(safeRet)}`;
    if (cleanInvite) {
      loginUrl += `&invite=${encodeURIComponent(cleanInvite)}`;
    }
    window.location.assign(loginUrl);
  }

  async logoutOidc(opts = {}) {
    const skipIdpRedirect = Boolean(opts && opts.skipIdpRedirect);
    const res = await fetch("/auth/oidc/logout", {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(this.csrfToken ? { "X-Flock-CSRF": this.csrfToken } : {})
      },
      body: "{}"
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    this.csrfToken = "";
    this.sessionSuite = "";
    this.authMode = this.disableLegacySchnorr ? "unauthenticated" : "schnorr";
    this.principalId = "guest";
    this.role = "guest";
    if (typeof window !== "undefined") {
      if (!skipIdpRedirect && isSafeHttpsLogoutUrl(data?.end_session_url)) {
        window.location.assign(String(data.end_session_url).trim());
      } else if (typeof window.location?.reload === "function") {
        window.location.reload();
      }
    }
    return data;
  }

  initOrRestoreKeypair() {
    if (this.privHex && /^[0-9a-fA-F]{64}$/.test(this.privHex)) {
      try {
        const kp = FlockCrypto.deriveFromPrivHex(this.privHex);
        this._applyKeypair(kp);
        return;
      } catch (_) {}
    }
    const kp = FlockCrypto.generateKeypair();
    this._applyKeypair(kp);
  }

  _applyKeypair(kp) {
    this.privHex = kp.privHex;
    this.pubHex = kp.pubHex;
    this.npub = kp.npub;
    this.nsec = kp.nsec;
    localStorage.setItem("flock_edge_nsec_hex", this.privHex);
    localStorage.setItem("flock_edge_npub", this.npub);
    if (!this.displayName) {
      this.displayName = "Visitor-" + this.npub.slice(5, 9);
      localStorage.setItem("flock_edge_name", this.displayName);
    }
  }

  importPrivateKey(rawInput) {
    const clean = (rawInput || "").trim();
    if (clean.startsWith("nsec1")) {
      const dec = FlockCrypto.bech32Decode(clean);
      if (!dec || dec.hrp !== "nsec" || dec.bytes.length !== 32) {
        throw new Error("Invalid nsec1 key.");
      }
      this._applyKeypair(FlockCrypto.deriveFromPrivHex(FlockCrypto.bytesToHex(dec.bytes)));
      return true;
    }
    if (/^[0-9a-fA-F]{64}$/.test(clean)) {
      this._applyKeypair(FlockCrypto.deriveFromPrivHex(clean));
      return true;
    }
    throw new Error("Provide a valid nsec1... or 64-char hex private key.");
  }

  setDisplayName(name) {
    const clean = (name || "").trim();
    if (clean) {
      this.displayName = clean;
      localStorage.setItem("flock_edge_name", clean);
    }
  }

  async call(path, body = {}) {
    const isReadOnly = /(?:^|\/)(?:list|list_runs|list_directory|list_roles|query|snapshot|explore|bootstrap_workspace|discover_models)$/.test(path);
    const dedupKey = isReadOnly ? `${path}::${JSON.stringify(body || {})}` : null;
    if (dedupKey && this._inflightReads.has(dedupKey)) {
      return this._inflightReads.get(dedupKey);
    }
    const execPromise = this._callInternal(path, body);
    if (dedupKey) {
      this._inflightReads.set(dedupKey, execPromise);
      execPromise.finally(() => this._inflightReads.delete(dedupKey)).catch(() => {});
    }
    return execPromise;
  }

  /**
   * Sign a short-lived NIP-98 handshake envelope for Edge WebSocket auth/resync.
   * @param {string} target "ws.connect" or "ws.resync"
   * @returns {{npub: string, nostr_event: Object}}
   */
  signWsHandshake(target = "ws.connect") {
    if (!this.privHex || !this.pubHex) {
      this.initOrRestoreKeypair();
    }
    const contentStr = "{}";
    const created_at = Math.floor(Date.now() / 1000);
    const kind = 27235;
    const payloadHash = FlockCrypto.bytesToHex(FlockCrypto.sha256(FlockCrypto.utf8ToBytes(contentStr)));
    const tags = [["target", target], ["payload", payloadHash]];
    const serialized = JSON.stringify([0, this.pubHex, created_at, kind, tags, contentStr]);
    const idBytes = FlockCrypto.sha256(FlockCrypto.utf8ToBytes(serialized));
    const idHex = FlockCrypto.bytesToHex(idBytes);
    const sigHex = FlockCrypto.schnorrSign(this.privHex, idBytes);
    return {
      npub: this.npub,
      nostr_event: {
        id: idHex,
        pubkey: this.pubHex,
        created_at,
        kind,
        tags,
        content: contentStr,
        sig: sigHex
      }
    };
  }

  async _callInternal(path, body = {}, _csrfRetried = false) {
    const cleanPath = path.replace(/^\//, "").replace(/\./g, "/");
    const target = cleanPath.replace(/\//g, ".");
    if (this.authMode === "unauthenticated") {
      throw new Error("Authentication required: sign in with SSO.");
    }
    const payload = { ...body };
    let res;
    let preParsed = null;
    let hasPreParsed = false;
    if (this.authMode === "oidc") {
      res = await fetch(`/api/edge/${cleanPath}`, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-Flock-CSRF": this.csrfToken
        },
        body: JSON.stringify(payload)
      });
      if (res.status === 401) {
        this.authMode = "unauthenticated";
        this.csrfToken = "";
        this.principalId = "guest";
        this.role = "guest";
        if (typeof this._onSessionExpired === "function") {
          try { this._onSessionExpired(); } catch (_) {}
        }
      } else if (res.status === 403 && !_csrfRetried) {
        try {
          preParsed = await res.json();
          hasPreParsed = true;
        } catch (_) {
          preParsed = null;
        }
        if (String(preParsed?.error || "").toLowerCase().includes("csrf")) {
          await this.initAuth();
          if (this.authMode === "oidc" && Boolean(this.csrfToken)) {
            return this._callInternal(path, body, true);
          }
        }
      }
    } else {
      if (!this.privHex || !this.pubHex) {
        this.initOrRestoreKeypair();
      }
      if (this.displayName && !payload.display_name) {
        payload.display_name = this.displayName;
      }

      const contentStr = JSON.stringify(payload);
      const created_at = Math.floor(Date.now() / 1000);
      const kind = 27235;
      const payloadHash = FlockCrypto.bytesToHex(FlockCrypto.sha256(FlockCrypto.utf8ToBytes(contentStr)));
      const tags = [["target", target], ["payload", payloadHash]];

      const serialized = JSON.stringify([0, this.pubHex, created_at, kind, tags, contentStr]);
      const idBytes = FlockCrypto.sha256(FlockCrypto.utf8ToBytes(serialized));
      const idHex = FlockCrypto.bytesToHex(idBytes);
      const sigHex = FlockCrypto.schnorrSign(this.privHex, idBytes);

      const nostr_event = {
        id: idHex,
        pubkey: this.pubHex,
        created_at,
        kind,
        tags,
        content: contentStr,
        sig: sigHex
      };

      res = await fetch(`/api/edge/${cleanPath}`, {
        method: "POST",
        credentials: "omit",
        headers: {
          "Content-Type": "application/json",
          "X-Flock-Npub": this.npub
        },
        body: JSON.stringify({ ...payload, nostr_event })
      });
    }

    if (!res.ok && res.status === 429) {
      const out = { status: "throttled", error: "Rate limit exceeded" };
      recordClientError({ source: "edge", endpoint: cleanPath, status: res.status, message: out.error });
      return out;
    }
    if (!res.ok && res.status === 413) {
      const out = { status: "error", error: "Request too large for the edge gateway (max 32 MB per request)." };
      recordClientError({ source: "edge", endpoint: cleanPath, status: res.status, message: out.error });
      return out;
    }
    try {
      const parsed = hasPreParsed ? preParsed : await res.json();
      if (!res.ok || (parsed && (parsed.status === "error" || parsed.status === "failed" || parsed.error))) {
        const msg = parsed?.error || parsed?.message || `Edge call failed (${res.status})`;
        recordClientError({ source: "edge", endpoint: cleanPath, status: res.status, message: msg });
      }
      return parsed;
    } catch (_) {
      const out = { status: "error", error: `Edge gateway returned HTTP ${res.status}` };
      recordClientError({ source: "edge", endpoint: cleanPath, status: res.status, message: out.error });
      return out;
    }
  }

  unwrapResult(resp) {
    if (!resp || resp.status !== "ok") return null;
    if (resp.result && resp.result.result !== undefined) return resp.result.result;
    return resp.result;
  }

  /** Unwraps an Edge response and throws on any top-level or nested failure envelope. */
  unwrapOrThrow(resp) {
    return unwrapEdgeResult(resp, (r) => this.unwrapResult(r));
  }


  getDomainMeta(domainSlug) {
    const slug = String(domainSlug || "").split(".")[0].toLowerCase();
    return (this.domainMap && this.domainMap[slug]) ? this.domainMap[slug] : null;
  }

  async bootstrapWorkspace() {
    // Ensure guest or known principal is hydrated via room/public/list first if brand-new npub
    const roomResp = await this.call("room/public/list", {});
    const roomData = this.unwrapResult(roomResp) || {};
    if (roomData.principal_id) this.principalId = roomData.principal_id;
    if (roomData.role) this.role = roomData.role;
    if (roomData.display_name) this.displayName = roomData.display_name;

    const bootResp = await this.call("system/public/bootstrap_workspace", {});
    const boot = this.unwrapResult(bootResp);
    if (boot) {
      this.principalId = boot.principal_id || this.principalId;
      this.role = boot.role || this.role;
      this.displayName = boot.display_name || this.displayName;
      this.capabilities = Array.isArray(boot.capabilities) ? boot.capabilities : [];
      this.uiModules = Array.isArray(boot.ui_modules) ? boot.ui_modules : [];
      this.domains = Array.isArray(boot.domains) ? boot.domains : [];
      this.workerPortals = Array.isArray(boot.worker_portals) ? boot.worker_portals : [];
      this.domainMap = {};
      for (const domItem of this.domains) {
        const key = String(domItem?.domain || domItem?.class_path || "").split(".")[0].toLowerCase();
        if (key) this.domainMap[key] = domItem;
      }
      this.instance = (typeof boot.instance === "string" && boot.instance) ? boot.instance : null;
      if (typeof boot.surface === "string" && boot.surface.trim()) {
        this.surface = boot.surface.trim().toLowerCase();
      }
      this._applyPortalConfig(boot.portal_config);
      this._applyCallerIdentity(boot.caller_identity);
    }
    return {
      principalId: this.principalId,
      role: this.role,
      displayName: this.displayName,
      avatarIcon: this.avatarIcon,
      identityMetadata: this.identityMetadata,
      uiPrefs: this.uiPrefs,
      portalConfig: this.portalConfig,
      capabilities: this.capabilities,
      uiModules: this.uiModules,
      surface: this.surface,
      initialRooms: roomData.rooms || []
    };
  }

  // system.public.bootstrap_workspace returns `caller_identity` as the raw row list from the
  // fetch_caller_identity query step: [{ principal_id, display_name, type, role, avatar_icon, ui_prefs, metadata }]
  _applyCallerIdentity(rawCaller) {
    let row = rawCaller;
    if (typeof row === "string") {
      try { row = JSON.parse(row); } catch (_) { row = null; }
    }
    if (Array.isArray(row)) {
      row = row.find(r => r && r.principal_id === this.principalId) || row[0] || null;
    }
    if (!row || typeof row !== "object" || (row.principal_id && row.principal_id !== this.principalId)) {
      this.avatarIcon = "👤";
      this.identityMetadata = {};
      this.uiPrefs = null;
      return;
    }
    let meta = row.metadata;
    if (typeof meta === "string") {
      try { meta = JSON.parse(meta); } catch (_) { meta = {}; }
    }
    meta = (meta && typeof meta === "object" && !Array.isArray(meta)) ? meta : {};
    this.identityMetadata = meta;
    let rawPrefs = row.ui_prefs !== undefined ? row.ui_prefs : meta.ui_prefs;
    if (typeof rawPrefs === "string") {
      try { rawPrefs = JSON.parse(rawPrefs); } catch (_) { rawPrefs = null; }
    }
    this.uiPrefs = (rawPrefs && typeof rawPrefs === "object" && !Array.isArray(rawPrefs)) ? rawPrefs : null;
    if (row.type) this.identityType = row.type;
    const icon = (
      unwrapAvatarIcon(meta.avatar) ||
      unwrapAvatarIcon(meta.avatar_icon) ||
      unwrapAvatarIcon(row.avatar_icon)
    );
    this.avatarIcon = icon || "👤";
    if (row.display_name) this.displayName = row.display_name;
  }
}

export async function copyTextWithFallback(text) {
  const val = String(text ?? "");
  if (!val) return false;
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(val);
      return true;
    }
  } catch (_) {}
  if (typeof document === "undefined" || !document.body || typeof document.createElement !== "function") {
    return false;
  }
  const ta = document.createElement("textarea");
  ta.value = val;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:-9999px;left:-9999px;opacity:0;";
  document.body.appendChild(ta);
  try {
    ta.select?.();
    return Boolean(typeof document.execCommand === "function" && document.execCommand("copy"));
  } catch (_) {
    return false;
  } finally {
    ta.remove?.();
  }
}

export function renderPairingCodeActions(hostEl, pin, { copyFn = copyTextWithFallback, resetMs = 1500, notifyFn = showPortalToast } = {}) {
  if (!hostEl || typeof document === "undefined") return null;
  const cleanPin = String(pin || "").trim();
  if (typeof hostEl.replaceChildren === "function") hostEl.replaceChildren();
  else hostEl.children = [];
  if (!cleanPin) {
    if (hostEl.style) hostEl.style.display = "none";
    return null;
  }

  const mkCopyBtn = (className, kind, label, copyValue) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = className;
    btn.dataset.copyKind = kind;
    btn.textContent = label;
    let resetTimer = null;
    btn.addEventListener("click", async () => {
      let ok = false;
      try {
        ok = Boolean(await copyFn(copyValue));
      } catch (_) {
        ok = false;
      }
      if (!ok) {
        if (typeof notifyFn === "function") notifyFn("Clipboard unavailable", true);
        return;
      }
      if (resetTimer !== null && typeof clearTimeout === "function") {
        clearTimeout(resetTimer);
      }
      btn.textContent = "Copied";
      if (typeof setTimeout === "function") {
        resetTimer = setTimeout(() => {
          resetTimer = null;
          btn.textContent = label;
        }, resetMs);
      }
    });
    return btn;
  };

  const codeBtn = mkCopyBtn("btn btn-sm btn-ghost pair-copy-code-btn", "code", "Copy Code", cleanPin);
  const cliBtn = mkCopyBtn("btn btn-sm btn-ghost pair-copy-cli-btn", "cli", "Copy CLI Command", `./fos pair-admin ${cleanPin}`);
  if (hostEl.style) hostEl.style.display = "flex";
  hostEl.appendChild(codeBtn);
  hostEl.appendChild(cliBtn);
  return { codeBtn, cliBtn };
}
