// SPDX-License-Identifier: Apache-2.0
// FlockV Universal Client Auth SDK (BIP-340 Schnorr + Auto-Fetch Signer + PIN Pairing)
(function (global) {
  "use strict";

  const P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2Fn;
  const N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141n;
  const GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798n;
  const GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8n;
  const G = [GX, GY];
  const BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l";

  function isSafeHttpsLogoutUrl(rawUrl) {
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

  const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5,
    0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3,
    0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
    0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
    0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13,
    0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
    0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5,
    0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
    0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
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
        const t1 = (h + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
        const S0 = rotr(2, a) ^ rotr(13, a) ^ rotr(22, a);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0;
        d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0;
      h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0;
      h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }
    const out = new Uint8Array(32);
    const outDv = new DataView(out.buffer);
    [h0, h1, h2, h3, h4, h5, h6, h7].forEach((v, i) =>
      outDv.setUint32(i * 4, v, false)
    );
    return out;
  }

  function utf8ToBytes(str) { return new TextEncoder().encode(str); }
  function bytesToHex(bytes) {
    return Array.from(bytes).map(b => b.toString(16).padStart(2, "0")).join("");
  }
  function hexToBytes(hex) {
    const clean = hex.trim().toLowerCase();
    const out = new Uint8Array(clean.length / 2);
    for (let i = 0; i < out.length; i++) {
      out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
    }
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
      acc = (acc << fromBits) | value;
      bits += fromBits;
      while (bits >= toBits) {
        bits -= toBits;
        ret.push((acc >> bits) & maxv);
      }
    }
    if (pad && bits > 0) ret.push((acc << (toBits - bits)) & maxv);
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

  function deriveFromPrivHex(privHex) {
    const clean = privHex.trim().toLowerCase();
    const d = BigInt("0x" + clean);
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
    const [rx, ry] = pointMul(G, k);
    if ((ry & 1n) !== 0n) k = N - k;
    const rxBytes = bigIntTo32Bytes(rx);
    const eBytes = taggedHash("BIP0340/challenge", concatBytes(rxBytes, pxBytes, msgHashBytes));
    const e = mod(bytesToBigInt(eBytes), N);
    const s = mod(k + e * d, N);
    return bytesToHex(concatBytes(rxBytes, bigIntTo32Bytes(s)));
  }

  function openDomDialog({ title, message, inputLabel = "", initialValue = "", inputPlaceholder = "", confirmLabel = "OK", cancelLabel = "" }) {
    return new Promise((resolve) => {
      const prev = document.getElementById("flock-sdk-dialog-backdrop");
      if (prev) prev.remove();

      const backdrop = document.createElement("div");
      backdrop.id = "flock-sdk-dialog-backdrop";
      backdrop.style.cssText = [
        "position:fixed;inset:0;z-index:10050;background:rgba(9,13,22,0.82);",
        "display:flex;align-items:center;justify-content:center;padding:16px;",
        "font-family:system-ui,-apple-system,sans-serif;"
      ].join("");

      const card = document.createElement("div");
      card.style.cssText = [
        "max-width:440px;width:100%;background:#0f172a;border:1px solid #334155;",
        "border-radius:10px;padding:18px;color:#f8fafc;",
        "box-shadow:0 20px 50px rgba(0,0,0,0.75);display:flex;flex-direction:column;gap:12px;"
      ].join("");

      const titleEl = document.createElement("div");
      titleEl.style.cssText = "font-size:0.95rem;font-weight:700;color:#f8fafc;";
      titleEl.textContent = String(title || "FlockV Authentication");
      card.appendChild(titleEl);

      const msgEl = document.createElement("div");
      msgEl.style.cssText = "font-size:0.84rem;color:#cbd5e1;white-space:pre-wrap;line-height:1.45;word-break:break-word;";
      msgEl.textContent = String(message || "");
      card.appendChild(msgEl);

      let inputEl = null;
      if (inputLabel) {
        const lblEl = document.createElement("label");
        lblEl.style.cssText = "display:flex;flex-direction:column;gap:6px;font-size:0.78rem;color:#94a3b8;";
        lblEl.textContent = String(inputLabel);
        inputEl = document.createElement("input");
        inputEl.type = "text";
        inputEl.value = String(initialValue || "");
        inputEl.placeholder = String(inputPlaceholder || "");
        inputEl.style.cssText = [
          "width:100%;box-sizing:border-box;padding:8px 10px;border-radius:6px;",
          "border:1px solid #475569;background:#090d16;color:#f8fafc;font-family:monospace;font-size:0.82rem;"
        ].join("");
        lblEl.appendChild(inputEl);
        card.appendChild(lblEl);
      }

      const btnRow = document.createElement("div");
      btnRow.style.cssText = "display:flex;justify-content:flex-end;gap:8px;margin-top:4px;";
      const finish = (val) => {
        backdrop.remove();
        resolve(val);
      };
      if (cancelLabel) {
        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.textContent = cancelLabel;
        cancelBtn.style.cssText = "background:transparent;border:1px solid #475569;color:#cbd5e1;padding:6px 12px;border-radius:6px;font-size:0.8rem;cursor:pointer;";
        cancelBtn.addEventListener("click", () => finish(null));
        btnRow.appendChild(cancelBtn);
      }
      const okBtn = document.createElement("button");
      okBtn.type = "button";
      okBtn.textContent = confirmLabel;
      okBtn.style.cssText = "background:#6366f1;border:none;color:#fff;padding:6px 14px;border-radius:6px;font-size:0.8rem;font-weight:600;cursor:pointer;";
      okBtn.addEventListener("click", () => finish(inputEl ? inputEl.value : true));
      btnRow.appendChild(okBtn);
      card.appendChild(btnRow);

      backdrop.appendChild(card);
      document.body.appendChild(backdrop);
      if (inputEl) inputEl.focus();
      else okBtn.focus();
    });
  }

  class FlockAuthSession {
    constructor() {
      this.privHex = localStorage.getItem("flock_edge_nsec_hex") || "";
      this.pubHex = "";
      this.npub = "";
      this.nsec = "";
      this.authMode = "schnorr";
      this.oidcEnabled = false;
      this.disableLegacySchnorr = false;
      this.csrfToken = "";
      this.principalId = "";
      this.displayName = "";
      this._authPromise = null;
      this._rawFetch = global.fetch.bind(global);
    }

    async initAuth() {
      if (this._authPromise) return this._authPromise;
      this._authPromise = (async () => {
        try {
          const res = await this._rawFetch("/auth/oidc/session", {
            method: "GET",
            credentials: "same-origin",
            cache: "no-store"
          });
          if (res && res.status === 404) {
            this.authMode = "schnorr";
            this.oidcEnabled = false;
            this.disableLegacySchnorr = false;
            this.csrfToken = "";
            this.initKeypair();
            return this.authMode;
          }
          if (res && res.ok) {
            const data = await res.json();
            this.oidcEnabled = Boolean(data && data.oidc_enabled);
            this.disableLegacySchnorr = Boolean(data && data.disable_legacy_schnorr);
            if (data && data.authenticated) {
              this.authMode = "oidc";
              this.csrfToken = String(data.csrf_token || "");
              this.principalId = String(data.principal_id || "");
              this.displayName = String(data.display_name || this.principalId);
              return this.authMode;
            }
            if (this.disableLegacySchnorr) {
              this.authMode = "unauthenticated";
              this.csrfToken = "";
              return this.authMode;
            }
            this.authMode = "schnorr";
            this.csrfToken = "";
            this.initKeypair();
            return this.authMode;
          }
        } catch (_) {}
        this.authMode = "unauthenticated";
        this.csrfToken = "";
        this._authPromise = null;
        return this.authMode;
      })();
      return this._authPromise;
    }

    initKeypair() {
      if (this.privHex && /^[0-9a-fA-F]{64}$/.test(this.privHex)) {
        try {
          this.applyKeypair(deriveFromPrivHex(this.privHex));
          return;
        } catch (_) {}
      }
      this.applyKeypair(generateKeypair());
    }

    applyKeypair(kp) {
      this.privHex = kp.privHex;
      this.pubHex = kp.pubHex;
      this.npub = kp.npub;
      this.nsec = kp.nsec;
      localStorage.setItem("flock_edge_nsec_hex", this.privHex);
      localStorage.setItem("flock_edge_npub", this.npub);
    }

    signRequestPayload(target, payloadObj) {
      if (!this.privHex || !this.pubHex) {
        this.initKeypair();
      }
      const contentStr = JSON.stringify(payloadObj || {});
      const created_at = Math.floor(Date.now() / 1000);
      const kind = 27235;
      const payloadHash = bytesToHex(sha256(utf8ToBytes(contentStr)));
      const tags = [["target", target], ["payload", payloadHash]];
      const serialized = JSON.stringify([
        0, this.pubHex, created_at, kind, tags, contentStr
      ]);
      const idBytes = sha256(utf8ToBytes(serialized));
      const idHex = bytesToHex(idBytes);
      const sigHex = schnorrSign(this.privHex, idBytes);
      return {
        id: idHex,
        pubkey: this.pubHex,
        created_at,
        kind,
        tags,
        content: contentStr,
        sig: sigHex
      };
    }

    installFetchInterceptor() {
      if (global._flockFetchIntercepted) return;
      global._flockFetchIntercepted = true;
      const origFetch = this._rawFetch;
      const self = this;

      global.fetch = async function (input, init) {
        const urlStr = typeof input === "string" ? input : (input.url || "");
        const m = urlStr.match(/\/api\/(?:apps|edge)\/([^?#]+)/);
        if (m && (!init || (init.method || "GET").toUpperCase() === "POST")) {
          await self.initAuth();
          if (self.authMode === "unauthenticated") {
            throw new Error("Authentication required: sign in with SSO.");
          }
          const target = m[1].replace(/\//g, ".");
          let bodyObj = {};
          if (init && typeof init.body === "string" && init.body.trim()) {
            try { bodyObj = JSON.parse(init.body); } catch (_) {}
          }
          if (self.authMode === "oidc") {
            const headers = new Headers((init && init.headers) || {});
            headers.set("Content-Type", "application/json");
            headers.set("X-Flock-CSRF", self.csrfToken);
            const cleanBody = Object.assign({}, bodyObj);
            delete cleanBody.npub;
            delete cleanBody.nostr_event;
            init = Object.assign({}, init || {}, {
              method: "POST",
              credentials: "same-origin",
              headers,
              body: JSON.stringify(cleanBody)
            });
          } else if (!bodyObj.nostr_event) {
            const nostr_event = self.signRequestPayload(target, bodyObj);
            const headers = new Headers((init && init.headers) || {});
            headers.set("Content-Type", "application/json");
            headers.set("X-Flock-Npub", self.npub);
            init = Object.assign({}, init || {}, {
              method: "POST",
              credentials: "omit",
              headers,
              body: JSON.stringify(Object.assign({}, bodyObj, {
                npub: self.npub,
                nostr_event
              }))
            });
          }
        }
        const resp = await origFetch(input, init);
        if (self.authMode === "oidc" && resp && resp.status === 401) {
          self.authMode = "unauthenticated";
          self.csrfToken = "";
          self.principalId = "";
          self._authPromise = null;
        }
        return resp;
      };
    }

    async mountFloatingLinkBar() {
      if (document.getElementById("flock-sdk-auth-pill")) return;
      await this.initAuth();
      const bar = document.createElement("div");
      bar.id = "flock-sdk-auth-pill";
      bar.style.cssText = [
        "position:fixed;bottom:10px;right:10px;z-index:9999;",
        "display:flex;align-items:center;gap:6px;padding:5px 10px;",
        "background:rgba(17,24,39,0.92);border:1px solid #334155;",
        "border-radius:999px;color:#f8fafc;font-family:monospace;",
        "font-size:11px;box-shadow:0 8px 20px rgba(0,0,0,0.5);"
      ].join("");

      if (this.authMode === "oidc") {
        const ssoSpan = document.createElement("span");
        ssoSpan.textContent = `🔐 ${this.displayName || this.principalId}`;
        const outBtn = document.createElement("button");
        outBtn.id = "flock-sdk-logout-btn";
        outBtn.type = "button";
        outBtn.style.cssText = "background:#334155;border:none;color:#f8fafc;padding:2px 8px;border-radius:999px;font-size:11px;cursor:pointer;font-weight:600;";
        outBtn.textContent = "Sign Out";
        outBtn.addEventListener("click", async () => {
          try {
            const resp = await this._rawFetch("/auth/oidc/logout", {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json", "X-Flock-CSRF": this.csrfToken },
              body: "{}"
            });
            const data = await resp.json().catch(() => ({}));
            if (isSafeHttpsLogoutUrl(data && data.end_session_url)) {
              location.assign(String(data.end_session_url).trim());
            } else {
              location.reload();
            }
          } catch (_) {
            location.reload();
          }
        });
        bar.appendChild(ssoSpan);
        bar.appendChild(outBtn);
        document.body.appendChild(bar);
        return;
      }

      if (this.authMode === "unauthenticated") {
        const lockSpan = document.createElement("span");
        lockSpan.textContent = "🔒 Sign In Required";
        const inBtn = document.createElement("button");
        inBtn.id = "flock-sdk-sso-btn";
        inBtn.type = "button";
        inBtn.style.cssText = "background:#4f46e5;border:none;color:#fff;padding:2px 8px;border-radius:999px;font-size:11px;cursor:pointer;font-weight:600;";
        inBtn.textContent = "Sign In with SSO";
        inBtn.addEventListener("click", () => {
          const ret = (location.pathname || "/") + (location.search || "");
          location.assign(`/auth/oidc/login?return_to=${encodeURIComponent(ret)}`);
        });
        bar.appendChild(lockSpan);
        bar.appendChild(inBtn);
        document.body.appendChild(bar);
        return;
      }

      const shortNpub = this.npub.slice(0, 10) + "…";
      const npubSpan = document.createElement("span");
      npubSpan.setAttribute("title", this.npub);
      npubSpan.textContent = `🔑 ${shortNpub}`;
      const linkBtn = document.createElement("button");
      linkBtn.id = "flock-sdk-link-btn";
      linkBtn.type = "button";
      linkBtn.style.cssText = "background:#6366f1;border:none;color:#fff;padding:2px 8px;border-radius:999px;font-size:11px;cursor:pointer;font-weight:600;";
      linkBtn.textContent = "📱 Link PIN";
      bar.appendChild(npubSpan);
      bar.appendChild(linkBtn);
      document.body.appendChild(bar);

      linkBtn.addEventListener("click", async () => {
        const normalizePin = (raw) => String(raw || "").trim().toUpperCase().replace(/[-\s]+/g, "");
        const claimEnteredPin = async (rawEntered) => {
          const claimPin = normalizePin(rawEntered);
          if (!claimPin) return;
          const resp = await global.fetch("/api/apps/identity/public/claim_pairing_code", {
            method: "POST",
            body: JSON.stringify({ pin: claimPin })
          });
          const data = await resp.json();
          const claimOut = (data && data.result && data.result.result !== undefined)
            ? data.result.result
            : (data && data.result ? data.result : null);
          if (data && data.status === "ok" && claimOut && claimOut.linked) {
            await openDomDialog({
              title: "Device Linked",
              message: `Device (${(claimOut.device_npub || "").slice(0, 12)}…) linked to ${claimOut.display_name} (${claimOut.principal_id} • ${claimOut.role})!`,
              confirmLabel: "Done"
            });
          } else {
            await openDomDialog({
              title: "Pairing Error",
              message: (data && data.error) || "Failed claiming pairing PIN",
              confirmLabel: "Close"
            });
          }
        };
        try {
          const genResp = await global.fetch("/api/apps/identity/public/create_pairing_code", {
            method: "POST",
            body: JSON.stringify({})
          });
          let genData = null;
          try { genData = await genResp.json(); } catch (_) { genData = null; }
          const out = (genData && genData.result && genData.result.result !== undefined)
            ? genData.result.result
            : (genData && genData.result ? genData.result : null);
          const pin = out && out.pin ? String(out.pin) : "";
          if (genResp.ok && genData && genData.status === "ok" && pin) {
            const entered = await openDomDialog({
              title: "Device Pairing Code",
              message: `Enter this pairing code on your logged-in FlockV Portal (Link PIN -> Approve Device):\n\n${pin}`,
              inputLabel: "Optional: paste another device's pairing code to approve it instead, or leave blank to reload:",
              inputPlaceholder: "XXXX-XXXX-XXXX-XXXX",
              confirmLabel: "Continue",
              cancelLabel: "Close"
            });
            if (entered === null) return;
            if (entered.trim()) {
              await claimEnteredPin(entered);
            } else {
              location.reload();
            }
            return;
          }
          const errMsg = String((genData && genData.error) || "");
          const isNonGuest =
            genResp.status === 403 ||
            errMsg.includes("1003") ||
            /guest|unlinked|already linked/i.test(errMsg);
          if (isNonGuest) {
            const entered = await openDomDialog({
              title: "Approve Another Device",
              message: "Your device is already linked! Paste another unlinked device's pairing code below to approve & link it to your account:",
              inputLabel: "Pairing Code",
              inputPlaceholder: "XXXX-XXXX-XXXX-XXXX",
              confirmLabel: "Approve & Link",
              cancelLabel: "Cancel"
            });
            if (entered === null || !entered.trim()) return;
            await claimEnteredPin(entered);
            return;
          }
          await openDomDialog({
            title: "Pairing Error",
            message: errMsg || "Failed generating pairing PIN",
            confirmLabel: "Close"
          });
        } catch (err) {
          await openDomDialog({
            title: "Pairing Error",
            message: "Pairing failed: " + (err && err.message ? err.message : String(err)),
            confirmLabel: "Close"
          });
        }
      });
    }
  }

  const session = new FlockAuthSession();
  session.installFetchInterceptor();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => session.mountFloatingLinkBar());
  } else {
    session.mountFloatingLinkBar();
  }
  global.FlockAuth = session;
})(window);
