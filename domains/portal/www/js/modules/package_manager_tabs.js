// SPDX-License-Identifier: Apache-2.0
// Pure-DOM Installed Packs, Trusted Publishers, & Pack Registry tabs for ui.system.package_manager.
// Zero innerHTML/outerHTML, zero inline event handlers, zero native dialogs, zero data: SVG URIs.

import { createSvgIcon } from "../svg_icons.js?v=1796500059";

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function _iconBtn(iconName, label, { className = "btn btn-sm btn-ghost", style = "", title = "", disabled = false, handleClick = null } = {}) {
  const btn = _el("button", className);
  btn.type = "button";
  btn.disabled = Boolean(disabled);
  btn.style.cssText = `display:inline-flex;align-items:center;gap:5px;white-space:nowrap;${style}`;
  if (title) btn.title = title;
  if (iconName) {
    const ico = createSvgIcon(iconName, { size: 13 });
    if (ico) btn.appendChild(ico);
  }
  if (label) btn.appendChild(_el("span", "", label));
  if (typeof handleClick === "function") btn.addEventListener("click", handleClick);
  return btn;
}

function _pill(label, { bg = "var(--bg-subtle)", color = "var(--text)", border = "var(--border)", icon = "", title = "" } = {}) {
  const span = _el("span", "mod-badge");
  span.style.cssText = `display:inline-flex;align-items:center;gap:4px;background:${bg};color:${color};border:1px solid ${border};white-space:nowrap;`;
  if (title) span.title = title;
  if (icon) {
    const ico = createSvgIcon(icon, { size: 11 });
    if (ico) span.appendChild(ico);
  }
  span.appendChild(document.createTextNode(String(label || "")));
  return span;
}

function _sectionCard(iconName, titleText, subtitleText, rightEl = null) {
  const card = _el("div", "pkg-section-card");
  card.style.cssText = "padding:12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:10px;";
  const hdr = _el("div");
  hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;";
  const left = _el("div");
  left.style.cssText = "display:flex;flex-direction:column;gap:2px;min-width:0;";
  const tRow = _el("div");
  tRow.style.cssText = "display:flex;align-items:center;gap:6px;font-size:0.82rem;font-weight:700;color:var(--text);";
  if (iconName) {
    const ico = createSvgIcon(iconName, { size: 14 });
    if (ico) tRow.appendChild(ico);
  }
  tRow.appendChild(_el("span", "", titleText));
  left.appendChild(tRow);
  if (subtitleText) {
    const sub = _el("div", "", subtitleText);
    sub.style.cssText = "font-size:0.72rem;color:var(--muted);";
    left.appendChild(sub);
  }
  hdr.appendChild(left);
  if (rightEl) hdr.appendChild(rightEl);
  card.appendChild(hdr);
  return card;
}

function _emptyBox(iconName, message) {
  const box = _el("div");
  box.style.cssText = "display:flex;align-items:center;justify-content:center;gap:8px;padding:18px;background:var(--bg-canvas);border:1px dashed var(--border);border-radius:7px;color:var(--muted);font-size:0.75rem;text-align:center;";
  if (iconName) {
    const ico = createSvgIcon(iconName, { size: 15 });
    if (ico) box.appendChild(ico);
  }
  box.appendChild(_el("span", "", message));
  return box;
}

function _formatEpoch(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return "unknown";
  try {
    return new Date(n * 1000).toISOString().replace("T", " ").slice(0, 19) + " UTC";
  } catch {
    return String(ts);
  }
}

function _isSafeHttpsUrl(raw) {
  const s = String(raw || "").trim();
  if (!s) return false;
  try {
    const u = new URL(s);
    return u.protocol === "https:";
  } catch {
    return s.toLowerCase().startsWith("https://");
  }
}

export function compareSemver(a, b) {
  const parse = (v) => {
    const clean = String(v || "").trim().replace(/^v/i, "").split("-")[0];
    if (!clean) return null;
    const parts = clean.split(".").map((p) => Number.parseInt(p, 10));
    if (parts.some((n) => !Number.isFinite(n) || n < 0)) return null;
    return [parts[0] || 0, parts[1] || 0, parts[2] || 0];
  };
  const pa = parse(a);
  const pb = parse(b);
  if (!pa || !pb) return 0;
  for (let i = 0; i < 3; i += 1) {
    if (pa[i] !== pb[i]) return pa[i] > pb[i] ? 1 : -1;
  }
  return 0;
}

export function buildTrustCliCommand(action, entry = {}) {
  const pubId = String(entry.publisher_id || "<publisher-id>").trim() || "<publisher-id>";
  const keyId = String(entry.key_id || "<key-id>").trim() || "<key-id>";
  if (action === "revoke") {
    return `./fos pack trust revoke --publisher-id ${pubId} --key-id ${keyId}`;
  }
  const prefixes = Array.isArray(entry.allowed_prefixes) && entry.allowed_prefixes.length
    ? entry.allowed_prefixes.map((p) => `--prefix ${String(p).trim()}`).join(" ")
    : "--prefix <domain.>";
  const notAfter = String(entry.not_after || "2028-01-01T00:00:00Z").trim();
  return `./fos pack trust add --publisher-id ${pubId} --key-id ${keyId} --pub-file ./publisher.spki.der ${prefixes} --not-after ${notAfter}`;
}

const CORE_14_DOMAINS = new Set([
  "cognition", "database", "docs", "ekv", "http", "hypervisor", "identity",
  "inference", "room", "sdlc", "system", "tracker", "web", "workflow",
]);

export function resolveRegistryUnsealedDomain(pack) {
  if (!pack || typeof pack !== "object") return "";
  const explicit = String(pack.domain || "").trim().toLowerCase();
  if (explicit) return explicit;
  const packId = String(pack.pack_id || "").trim().toLowerCase();
  if (!packId) return "";
  return packId.includes(".") ? packId.split(".")[0] : packId;
}

export function openUninstallDomainModal({
  domain = "",
  nodeCount = 0,
  dataRecordCount = 0,
  workerCount = 0,
} = {}) {
  const cleanDom = String(domain || "").trim().toLowerCase();
  const nodesN = Number.isFinite(Number(nodeCount)) ? Number(nodeCount) : 0;
  const recsN = Number.isFinite(Number(dataRecordCount)) ? Number(dataRecordCount) : 0;
  const workersN = Number.isFinite(Number(workerCount)) ? Number(workerCount) : 0;

  if (typeof globalThis !== "undefined" && typeof globalThis.__flockUninstallDomainModalOverride === "function") {
    return Promise.resolve(globalThis.__flockUninstallDomainModalOverride({
      domain: cleanDom,
      nodeCount: nodesN,
      dataRecordCount: recsN,
      workerCount: workersN,
    }));
  }
  if (typeof document === "undefined" || !document.body) {
    return Promise.resolve({ confirmed: false, purgeDataRecords: false });
  }

  return new Promise((resolve) => {
    const existing = document.getElementById("pkg-uninstall-domain-backdrop");
    if (existing && existing.parentNode) existing.parentNode.removeChild(existing);

    const backdrop = _el("div", "flock-dialog-backdrop");
    backdrop.id = "pkg-uninstall-domain-backdrop";

    const dialog = _el("div", "flock-dialog card");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.style.cssText = "max-width:480px;width:94%;";

    const hdr = _el("div", "flock-dialog-hdr");
    const titleWrap = _el("div", "flock-dialog-title");
    titleWrap.style.cssText = "display:flex;align-items:center;gap:6px;color:var(--status-danger);";
    const tIco = createSvgIcon("alert-triangle", { size: 15 });
    if (tIco) titleWrap.appendChild(tIco);
    titleWrap.appendChild(_el("span", "", `Uninstall Unsealed Domain "${cleanDom}"`));
    const xBtn = _el("button", "btn btn-ghost btn-sm", "×");
    xBtn.type = "button";
    xBtn.setAttribute("aria-label", "Close");
    hdr.appendChild(titleWrap);
    hdr.appendChild(xBtn);

    const body = _el("div", "flock-dialog-body");
    body.style.cssText = "display:flex;flex-direction:column;gap:10px;font-size:0.78rem;color:var(--text);line-height:1.45;";

    const summary = _el("div");
    summary.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;";
    summary.appendChild(_pill(`${nodesN} catalog nodes`, { bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)" }));
    summary.appendChild(_pill(`${recsN} saved data records`, recsN > 0
      ? { bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn-border)", icon: "database" }
      : { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)", icon: "database" }));
    if (workersN > 0) {
      summary.appendChild(_pill(`${workersN} worker def${workersN === 1 ? "" : "s"}`, {
        bg: "var(--status-info-bg)", color: "var(--status-info)", border: "var(--status-info)", icon: "server"
      }));
    }
    body.appendChild(summary);

    const diskNote = _el("div", "", `Host files on disk (domains/${cleanDom}/ or packs/${cleanDom}/) are never deleted by database uninstall.`);
    diskNote.style.cssText = "font-size:0.73rem;color:var(--muted);";
    body.appendChild(diskNote);

    if (workersN > 0) {
      const workerNote = _el("div", "", "Running containers for this domain's workers are not stopped automatically. Stop them manually in Containers & Hosts or via CLI if needed.");
      workerNote.style.cssText = "padding:7px 9px;background:var(--status-info-bg);border:1px solid var(--status-info);border-radius:6px;color:var(--status-info);font-size:0.72rem;";
      body.appendChild(workerNote);
    }

    let purgeCb = null;
    if (recsN > 0) {
      const restrictBox = _el("div", "pkg-uninst-restrict-note");
      restrictBox.style.cssText = "display:flex;flex-direction:column;gap:6px;padding:9px 10px;background:var(--status-warn-bg);border:1px solid var(--status-warn-border);border-radius:6px;font-size:0.73rem;color:var(--status-warn);";
      restrictBox.appendChild(_el("div", "", `ON DELETE RESTRICT protection: this domain has ${recsN} saved data record${recsN === 1 ? "" : "s"} in public.data_records. Back them up first or confirm deletion below to proceed.`));
      const cbLabel = _el("label");
      cbLabel.style.cssText = "display:flex;align-items:flex-start;gap:7px;cursor:pointer;color:var(--text);font-weight:600;margin:0;";
      purgeCb = _el("input", "pkg-uninst-purge-cb");
      purgeCb.type = "checkbox";
      purgeCb.checked = false;
      cbLabel.appendChild(purgeCb);
      cbLabel.appendChild(_el("span", "", `Also delete ${recsN} saved data records for "${cleanDom}"`));
      restrictBox.appendChild(cbLabel);
      body.appendChild(restrictBox);
    }

    const reqWrap = _el("div");
    reqWrap.style.cssText = "display:flex;flex-direction:column;gap:5px;";
    const reqLbl = _el("label", "", `Type "${cleanDom}" to confirm uninstall:`);
    reqLbl.htmlFor = "pkg-uninst-domain-confirm-inp";
    reqLbl.style.cssText = "font-size:0.74rem;color:var(--muted);";
    const confirmInp = _el("input", "inp pkg-uninst-domain-confirm-inp");
    confirmInp.id = "pkg-uninst-domain-confirm-inp";
    confirmInp.type = "text";
    confirmInp.autocomplete = "off";
    confirmInp.placeholder = cleanDom;
    confirmInp.style.cssText = "width:100%;font-family:monospace;font-size:0.78rem;";
    reqWrap.appendChild(reqLbl);
    reqWrap.appendChild(confirmInp);
    body.appendChild(reqWrap);

    const ftr = _el("div", "flock-dialog-ftr");
    const cancelBtn = _el("button", "btn btn-ghost btn-sm", "Cancel");
    cancelBtn.type = "button";
    const okBtn = _el("button", "btn btn-sm btn-danger pkg-uninst-domain-submit-btn", "Uninstall Domain");
    okBtn.type = "button";
    okBtn.disabled = true;
    okBtn.style.cssText = "background:var(--status-danger);color:#ffffff;border-color:var(--status-danger);opacity:0.55;cursor:not-allowed;";
    ftr.appendChild(cancelBtn);
    ftr.appendChild(okBtn);

    dialog.appendChild(hdr);
    dialog.appendChild(body);
    dialog.appendChild(ftr);
    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);

    let settled = false;
    const syncState = () => {
      const nameOk = confirmInp.value.trim().toLowerCase() === cleanDom;
      const purgeOk = recsN === 0 || Boolean(purgeCb && purgeCb.checked);
      const ready = Boolean(cleanDom) && nameOk && purgeOk;
      okBtn.disabled = !ready;
      okBtn.style.opacity = ready ? "1" : "0.55";
      okBtn.style.cursor = ready ? "pointer" : "not-allowed";
    };
    const finish = (confirmed) => {
      if (settled) return;
      settled = true;
      if (typeof document.removeEventListener === "function") {
        document.removeEventListener("keydown", onKeyDown, true);
      }
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      resolve({
        confirmed: Boolean(confirmed),
        purgeDataRecords: Boolean(confirmed && recsN > 0 && purgeCb && purgeCb.checked),
      });
    };
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish(false);
      }
    };
    if (typeof document.addEventListener === "function") {
      document.addEventListener("keydown", onKeyDown, true);
    }
    confirmInp.addEventListener("input", syncState);
    if (purgeCb) purgeCb.addEventListener("change", syncState);
    backdrop.addEventListener("click", (e) => { if (e.target === backdrop) finish(false); });
    xBtn.addEventListener("click", () => finish(false));
    cancelBtn.addEventListener("click", () => finish(false));
    okBtn.addEventListener("click", () => {
      if (!okBtn.disabled) finish(true);
    });
    try { confirmInp.focus(); } catch (_) {}
  });
}

export function computeRegistryPackStatus(pack, installedSealed, installedUnsealedDomains) {
  if (!pack || typeof pack !== "object") return "not_installed";
  const packId = String(pack.pack_id || "").trim();
  const sealedMap = (installedSealed && typeof installedSealed === "object") ? installedSealed : {};
  if (packId && sealedMap[packId]) {
    const instSeq = Number(sealedMap[packId].pack_seq || 0);
    const regSeq = Number(pack.pack_seq || 0);
    return regSeq > instSeq ? "update_available" : "installed";
  }
  const domPrefix = resolveRegistryUnsealedDomain(pack);
  const unsealedSet = new Set(Array.isArray(installedUnsealedDomains) ? installedUnsealedDomains : []);
  if (!pack.sealed && domPrefix && unsealedSet.has(domPrefix)) {
    return "installed";
  }
  return "not_installed";
}

function _statusTone(status) {
  switch (String(status || "").toLowerCase()) {
    case "active":
    case "installed":
      return { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "shield-check" };
    case "update_available":
    case "expired":
      return { bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn)", icon: "alert-triangle" };
    case "revoked":
    case "invalid":
      return { bg: "var(--status-error-bg)", color: "var(--status-error)", border: "var(--status-error)", icon: "x" };
    default:
      return { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)", icon: "info" };
  }
}

export function renderLicenseAlertBanner(bannerEl, licenseStatus, handleOpenPacks = null) {
  if (!bannerEl) return;
  const items = Array.isArray(licenseStatus?.licenses) ? licenseStatus.licenses : [];
  const attn = items.filter(
    (x) => x && x.requires_license === true && ["grace_amber", "grace_red", "expired", "missing", "invalid"].includes(String(x.state || ""))
  );
  bannerEl.classList?.remove?.("is-amber", "is-red");
  if (attn.length === 0) {
    bannerEl.style.display = "none";
    bannerEl.replaceChildren?.();
    return;
  }
  const hasRed = attn.some((x) => ["grace_red", "expired", "missing", "invalid"].includes(String(x.state || "")));
  bannerEl.classList?.add?.(hasRed ? "is-red" : "is-amber");
  bannerEl.style.display = "flex";

  const msgWrap = _el("div", "ent-license-banner-msg");
  const ico = createSvgIcon("alert-triangle", { size: 14 });
  if (ico) msgWrap.appendChild(ico);

  let text = "";
  if (attn.length === 1) {
    const item = attn[0];
    const st = String(item.state || "");
    if (st === "grace_amber") {
      text = `License grace period: ${item.grace_days_left ?? 0} day${Number(item.grace_days_left) === 1 ? "" : "s"} left to renew ${item.pack_id}.`;
    } else if (st === "grace_red") {
      text = `Urgent: ${item.grace_days_left ?? 0} day${Number(item.grace_days_left) === 1 ? "" : "s"} left before ${item.pack_id} enters read-only mode.`;
    } else if (st === "expired") {
      text = `License expired: ${item.pack_id} operational workflows are locked (reports remain read-only).`;
    } else if (st === "invalid") {
      text = `Invalid license lease for ${item.pack_id}: operational workflows are locked.`;
    } else {
      text = `License required: activate a valid FLK1 lease for ${item.pack_id}.`;
    }
  } else {
    text = `${attn.length} commercial packs require license attention (${hasRed ? "action required" : "renewal due soon"}).`;
  }
  msgWrap.appendChild(_el("span", "", text));

  const actionBtn = _iconBtn("key", "Manage License", {
    className: "btn btn-sm btn-ghost ent-license-banner-btn",
    handleClick: () => {
      if (typeof handleOpenPacks === "function") handleOpenPacks();
    },
  });
  bannerEl.replaceChildren(msgWrap, actionBtn);
}

export function openLicenseActivateModal({
  packId = "",
  packVersion = "",
  publisherId = "",
  licenseServerUrl = "",
  instanceId = "",
  currentState = "missing",
  handleSubmit = null,
} = {}) {
  const cleanPackId = String(packId || "").trim();
  const cleanServerUrl = String(licenseServerUrl || "").trim();
  const hasOnline = Boolean(cleanServerUrl);

  if (typeof globalThis !== "undefined" && typeof globalThis.__flockLicenseActivateModalOverride === "function") {
    return Promise.resolve(globalThis.__flockLicenseActivateModalOverride({
      packId: cleanPackId,
      licenseServerUrl: cleanServerUrl,
      instanceId,
      currentState,
    }));
  }
  if (typeof document === "undefined" || !document.body) {
    return Promise.resolve({ submitted: false });
  }

  return new Promise((resolve) => {
    const existing = document.getElementById("pkg-license-activate-backdrop");
    if (existing && existing.parentNode) existing.parentNode.removeChild(existing);

    const backdrop = _el("div", "flock-dialog-backdrop");
    backdrop.id = "pkg-license-activate-backdrop";

    const dialog = _el("div", "flock-dialog card");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.style.cssText = "max-width:520px;width:94%;";

    const hdr = _el("div", "flock-dialog-hdr");
    const titleWrap = _el("div", "flock-dialog-title");
    titleWrap.style.cssText = "display:flex;align-items:center;gap:6px;";
    const tIco = createSvgIcon("key", { size: 15 });
    if (tIco) titleWrap.appendChild(tIco);
    titleWrap.appendChild(_el("span", "", `Activate License — ${cleanPackId}`));
    const xBtn = _el("button", "btn btn-ghost btn-sm", "×");
    xBtn.type = "button";
    xBtn.setAttribute("aria-label", "Close");
    hdr.appendChild(titleWrap);
    hdr.appendChild(xBtn);

    const body = _el("div", "flock-dialog-body");
    body.style.cssText = "display:flex;flex-direction:column;gap:10px;font-size:0.78rem;color:var(--text);";

    const metaRow = _el("div");
    metaRow.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;";
    if (packVersion) metaRow.appendChild(_pill(`v${packVersion}`, { bg: "var(--accent-subtle)", color: "var(--accent)", border: "var(--accent)" }));
    if (publisherId) metaRow.appendChild(_pill(`publisher: ${publisherId}`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
    metaRow.appendChild(_pill(`state: ${currentState}`, { bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)" }));
    body.appendChild(metaRow);

    const instBox = _el("div");
    instBox.style.cssText = "padding:8px 10px;background:var(--bg-canvas);border:1px solid var(--border);border-radius:6px;display:flex;flex-direction:column;gap:3px;";
    instBox.appendChild(_el("span", "", "Node Instance ID (provide to publisher when requesting an offline lease):"));
    const instCode = _el("code", "pkg-lic-modal-inst", instanceId || "(instance_id secret unavailable)");
    instCode.style.cssText = "font-size:0.75rem;font-weight:700;color:var(--text);word-break:break-all;";
    instBox.appendChild(instCode);
    body.appendChild(instBox);

    const modeWrap = _el("div");
    modeWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;";
    const modeLbl = _el("label", "", "Activation Mode");
    modeLbl.htmlFor = "pkg-lic-mode-sel";
    modeLbl.style.cssText = "font-size:0.73rem;color:var(--muted);font-weight:600;";
    const modeSel = _el("select", "inp pkg-lic-mode-sel");
    modeSel.id = "pkg-lic-mode-sel";
    if (hasOnline) {
      const optOnline = _el("option", "", "Online License Key (HTTPS auto-refresh)");
      optOnline.value = "online";
      optOnline.selected = true;
      modeSel.appendChild(optOnline);
    }
    const optOffline = _el("option", "", "Offline Lease Token (FLK1... air-gapped)");
    optOffline.value = "offline";
    if (!hasOnline) optOffline.selected = true;
    modeSel.appendChild(optOffline);
    modeSel.value = hasOnline ? "online" : "offline";
    modeWrap.appendChild(modeLbl);
    modeWrap.appendChild(modeSel);
    if (!hasOnline) {
      const agNote = _el("div", "", "This pack manifest has no license_server_url configured; offline FLK1 lease mode only.");
      agNote.style.cssText = "font-size:0.7rem;color:var(--muted);";
      modeWrap.appendChild(agNote);
    }
    body.appendChild(modeWrap);

    const leaseWrap = _el("div");
    leaseWrap.style.cssText = "display:flex;flex-direction:column;gap:4px;";
    const leaseLbl = _el("label", "", "Signed Lease Token (FLK1.<payload>.<signature>)");
    leaseLbl.htmlFor = "pkg-lic-lease-inp";
    leaseLbl.style.cssText = "font-size:0.73rem;color:var(--muted);font-weight:600;";
    const leaseInp = _el("textarea", "inp pkg-lic-lease-inp");
    leaseInp.id = "pkg-lic-lease-inp";
    leaseInp.rows = 4;
    leaseInp.placeholder = "FLK1....";
    leaseInp.style.cssText = "width:100%;font-family:monospace;font-size:0.72rem;resize:vertical;";
    leaseWrap.appendChild(leaseLbl);
    leaseWrap.appendChild(leaseInp);
    body.appendChild(leaseWrap);

    const keyWrap = _el("div");
    keyWrap.style.cssText = "display:none;flex-direction:column;gap:4px;";
    const keyLbl = _el("label", "", `Online License Key (posted over HTTPS to ${cleanServerUrl || "publisher"})`);
    keyLbl.htmlFor = "pkg-lic-key-inp";
    keyLbl.style.cssText = "font-size:0.73rem;color:var(--muted);font-weight:600;";
    const keyInp = _el("input", "inp pkg-lic-key-inp");
    keyInp.id = "pkg-lic-key-inp";
    keyInp.type = "password";
    keyInp.autocomplete = "off";
    keyInp.placeholder = "Enter license key...";
    keyInp.style.cssText = "width:100%;font-family:monospace;font-size:0.75rem;";
    keyWrap.appendChild(keyLbl);
    keyWrap.appendChild(keyInp);
    body.appendChild(keyWrap);

    const errBox = _el("div", "pkg-lic-modal-err");
    errBox.style.cssText = "display:none;padding:7px 9px;background:var(--status-danger-bg);border:1px solid var(--status-danger-border);border-radius:6px;color:var(--status-danger);font-size:0.72rem;";
    body.appendChild(errBox);

    const ftr = _el("div", "flock-dialog-ftr");
    const cancelBtn = _el("button", "btn btn-ghost btn-sm", "Cancel");
    cancelBtn.type = "button";
    const submitBtn = _el("button", "btn btn-sm pkg-lic-submit-btn", "Activate License");
    submitBtn.type = "button";
    ftr.appendChild(cancelBtn);
    ftr.appendChild(submitBtn);

    dialog.appendChild(hdr);
    dialog.appendChild(body);
    dialog.appendChild(ftr);
    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);

    const syncMode = () => {
      const m = modeSel.value;
      leaseWrap.style.display = m === "offline" ? "flex" : "none";
      keyWrap.style.display = m === "online" ? "flex" : "none";
      errBox.style.display = "none";
      errBox.textContent = "";
    };
    syncMode();

    let settled = false;
    let busy = false;
    const closeWith = (result) => {
      if (settled) return;
      settled = true;
      if (typeof document.removeEventListener === "function") {
        document.removeEventListener("keydown", handleKeydown, true);
      }
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      resolve(result);
    };
    const handleKeydown = (e) => {
      if (e.key === "Escape" && !busy) {
        e.preventDefault();
        e.stopPropagation();
        closeWith({ submitted: false });
      }
    };
    if (typeof document.addEventListener === "function") {
      document.addEventListener("keydown", handleKeydown, true);
    }
    modeSel.addEventListener("change", syncMode);
    backdrop.addEventListener("click", (e) => { if (e.target === backdrop && !busy) closeWith({ submitted: false }); });
    xBtn.addEventListener("click", () => { if (!busy) closeWith({ submitted: false }); });
    cancelBtn.addEventListener("click", () => { if (!busy) closeWith({ submitted: false }); });
    submitBtn.addEventListener("click", async () => {
      if (busy) return;
      const mode = modeSel.value;
      const leaseToken = mode === "offline" ? leaseInp.value.trim() : "";
      const licenseKey = mode === "online" ? keyInp.value.trim() : "";
      if (mode === "offline" && !leaseToken) {
        errBox.textContent = "Paste a signed FLK1 lease token.";
        errBox.style.display = "block";
        return;
      }
      if (mode === "online" && !licenseKey) {
        errBox.textContent = "Enter your online license key.";
        errBox.style.display = "block";
        return;
      }
      if (typeof handleSubmit !== "function") {
        closeWith({ submitted: true, pack_id: cleanPackId, mode, lease_token: leaseToken, license_key: licenseKey });
        return;
      }
      busy = true;
      submitBtn.disabled = true;
      submitBtn.textContent = "Activating...";
      errBox.style.display = "none";
      try {
        const out = await handleSubmit({
          pack_id: cleanPackId,
          mode,
          lease_token: leaseToken,
          license_key: licenseKey,
        });
        closeWith({ submitted: true, output: out });
      } catch (err) {
        errBox.textContent = err?.message || "License activation failed.";
        errBox.style.display = "block";
        busy = false;
        submitBtn.disabled = false;
        submitBtn.textContent = "Activate License";
      }
    });
    try { leaseInp.focus(); } catch (_) {}
  });
}

function _licenseTone(state) {
  switch (String(state || "").toLowerCase()) {
    case "active":
      return { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "shield-check" };
    case "grace_amber":
      return { bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn-border, var(--status-warn))", icon: "alert-triangle" };
    case "grace_red":
    case "expired":
    case "missing":
    case "invalid":
      return { bg: "var(--status-danger-bg)", color: "var(--status-danger)", border: "var(--status-danger-border)", icon: "alert-triangle" };
    default:
      return { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)", icon: "info" };
  }
}

export function renderInstalledTrustTab(host, {
  data = null,
  licenseStatus = null,
  licenseLoading = false,
  loading = false,
  error = "",
  onRefresh = null,
  onUninstallPack = null,
  onUninstallDomain = null,
  onQuickExportDomain = null,
  onCopyCommand = null,
  handleRefreshLicenses = null,
  handleActivateLicense = null,
  handleCopyInstanceId = null,
} = {}) {
  if (!host) return;
  const frag = document.createDocumentFragment();
  const wrap = _el("div", "pkg-installed-tab");
  wrap.style.cssText = "display:flex;flex-direction:column;gap:12px;padding:12px;";

  if (error) {
    const errBox = _el("div", "pkg-error-banner");
    errBox.style.cssText = "display:flex;align-items:center;gap:8px;padding:9px 12px;background:var(--status-error-bg);border:1px solid var(--status-error);border-radius:7px;color:var(--status-error);font-size:0.75rem;";
    errBox.appendChild(createSvgIcon("alert-triangle", { size: 14 }));
    errBox.appendChild(_el("span", "", error));
    wrap.appendChild(errBox);
  }

  if (loading && !data) {
    wrap.appendChild(_emptyBox("refresh-cw", "Loading installed packs, unsealed domains, and publisher trust store..."));
    frag.appendChild(wrap);
    host.replaceChildren(frag);
    return;
  }

  const sealedPacks = Array.isArray(data?.sealed_packs) ? data.sealed_packs : [];
  const unsealedDomains = Array.isArray(data?.unsealed_domains) ? data.unsealed_domains : [];
  const trustStore = (data?.trust_store && typeof data.trust_store === "object") ? data.trust_store : {};
  const publishers = Array.isArray(trustStore.publishers) ? trustStore.publishers : [];
  const coreVer = String(data?.core_version || trustStore.core_version || "").trim();
  const licItems = Array.isArray(licenseStatus?.licenses) ? licenseStatus.licenses : [];
  const licByPackId = new Map(licItems.map((item) => [String(item?.pack_id || ""), item]));
  const licSummary = (licenseStatus?.summary && typeof licenseStatus.summary === "object") ? licenseStatus.summary : null;
  const nodeInstanceId = String(licenseStatus?.instance_id || "").trim();

  // Section 0 — Node Instance ID & Commercial License Summary
  const licRight = _el("div");
  licRight.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
  if (licSummary) {
    if (Number(licSummary.total_licensed || 0) === 0) {
      licRight.appendChild(_pill("No licensed packs", { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)", icon: "shield-check" }));
    } else {
      if (Number(licSummary.active_count || 0) > 0) {
        licRight.appendChild(_pill(`${licSummary.active_count} active`, _licenseTone("active")));
      }
      const graceCnt = Number(licSummary.grace_amber_count || 0) + Number(licSummary.grace_red_count || 0);
      if (graceCnt > 0) {
        licRight.appendChild(_pill(`${graceCnt} grace`, _licenseTone(Number(licSummary.grace_red_count || 0) > 0 ? "grace_red" : "grace_amber")));
      }
      const badCnt = Number(licSummary.expired_count || 0) + Number(licSummary.missing_count || 0) + Number(licSummary.invalid_count || 0);
      if (badCnt > 0) {
        licRight.appendChild(_pill(`${badCnt} action req.`, _licenseTone("expired")));
      }
    }
  }
  if (typeof handleRefreshLicenses === "function") {
    licRight.appendChild(_iconBtn("refresh-cw", licenseLoading ? "Refreshing..." : "Refresh Licenses", {
      className: "btn btn-sm btn-ghost pkg-refresh-licenses-btn",
      disabled: licenseLoading,
      title: "Renew online-keyed pack leases (zero outbound calls when none exist)",
      handleClick: () => handleRefreshLicenses(),
    }));
  }
  const instCard = _sectionCard(
    "key",
    "Node Licensing & Instance ID",
    "Share this persistent instance_id with a commercial pack publisher to receive an instance-bound ML-DSA-87 FLK1 license lease.",
    licRight
  );
  const instRow = _el("div", "pkg-instance-id-row");
  instRow.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:8px 10px;background:var(--bg-canvas);border:1px solid var(--border);border-radius:6px;";
  const instVal = _el("code", "pkg-instance-id-value", nodeInstanceId || (licenseStatus?.instance_id_error || "Unavailable"));
  instVal.style.cssText = "font-size:0.76rem;font-weight:700;color:var(--text);word-break:break-all;";
  instRow.appendChild(instVal);
  if (nodeInstanceId) {
    instRow.appendChild(_iconBtn("copy", "Copy Instance ID", {
      className: "btn btn-sm btn-ghost pkg-copy-instance-id-btn",
      title: nodeInstanceId,
      handleClick: () => {
        if (typeof handleCopyInstanceId === "function") handleCopyInstanceId(nodeInstanceId);
        else if (typeof onCopyCommand === "function") onCopyCommand(nodeInstanceId, "Node Instance ID");
      },
    }));
  }
  instCard.appendChild(instRow);
  wrap.appendChild(instCard);

  // Section A — Installed Sealed Packs
  const sealedRight = _pill(`${sealedPacks.length} installed`, {
    bg: "var(--bg-subtle)",
    color: "var(--muted)",
    border: "var(--border)",
    icon: "lock",
  });
  const sealedCard = _sectionCard(
    "lock",
    "Installed Sealed Packs",
    "Cryptographically signed commercial packs recorded in public.pack_installs with live catalog_nodes integrity verification.",
    sealedRight
  );
  if (sealedPacks.length === 0) {
    sealedCard.appendChild(_emptyBox("package", "No sealed commercial packs are currently installed."));
  } else {
    const list = _el("div", "pkg-sealed-list");
    list.style.cssText = "display:flex;flex-direction:column;gap:8px;";
    for (const pk of sealedPacks) {
      const row = _el("div", "pkg-sealed-row");
      row.dataset.packId = String(pk.pack_id || "");
      row.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:10px 12px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:7px;";

      const info = _el("div");
      info.style.cssText = "display:flex;flex-direction:column;gap:4px;min-width:220px;flex:1 1 auto;";
      const topLine = _el("div");
      topLine.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
      const idEl = _el("code", "", pk.pack_id || "unknown");
      idEl.style.cssText = "font-size:0.8rem;font-weight:700;color:var(--text);";
      topLine.appendChild(idEl);
      topLine.appendChild(_pill(`v${pk.pack_version || "?"}`, { bg: "var(--accent-subtle)", color: "var(--accent)", border: "var(--accent)" }));
      topLine.appendChild(_pill(`seq ${pk.pack_seq ?? "?"}`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
      const integrityOk = pk.integrity_ok === true;
      topLine.appendChild(_pill(
        integrityOk
          ? `Verified ${pk.live_owned_count ?? 0}/${pk.expected_node_count ?? 0}`
          : `Drift ${pk.live_owned_count ?? 0}/${pk.expected_node_count ?? 0}`,
        integrityOk
          ? { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "shield-check" }
          : { bg: "var(--status-error-bg)", color: "var(--status-error)", border: "var(--status-error)", icon: "alert-triangle" }
      ));
      const pkUiCnt = Number(pk.ui_asset_count || 0);
      if (pkUiCnt > 0) {
        topLine.appendChild(_pill(`${pkUiCnt} UI asset${pkUiCnt === 1 ? "" : "s"}`, {
          bg: "var(--bg-subtle)",
          color: "var(--text)",
          border: "var(--border)",
          icon: "code",
        }));
      }
      const licInfo = licByPackId.get(String(pk.pack_id || "")) || null;
      const needsLic = pk.requires_license === true || licInfo?.requires_license === true;
      if (needsLic) {
        const licState = String(licInfo?.state || "missing");
        let licLabel = "Unlicensed";
        if (licState === "active") {
          licLabel = `Licensed (${licInfo?.tier || "active"} · ${licInfo?.days_until_renewal ?? 0}d)`;
        } else if (licState === "grace_amber") {
          licLabel = `Grace (${licInfo?.grace_days_left ?? 0}d left)`;
        } else if (licState === "grace_red") {
          licLabel = `Grace Urgent (${licInfo?.grace_days_left ?? 0}d left)`;
        } else if (licState === "expired") {
          licLabel = "Expired (Read-Only)";
        } else if (licState === "invalid") {
          licLabel = "Invalid Lease";
        }
        topLine.appendChild(_pill(licLabel, _licenseTone(licState)));
      }
      info.appendChild(topLine);

      const metaLine = _el("div");
      metaLine.style.cssText = "font-size:0.71rem;color:var(--muted);display:flex;gap:10px;flex-wrap:wrap;";
      metaLine.appendChild(_el("span", "", `Publisher: ${pk.publisher_id || "-"} / ${pk.key_id || "-"}`));
      metaLine.appendChild(_el("span", "", `Installed: ${_formatEpoch(pk.installed_at)}`));
      if (pk.manifest_digest) {
        metaLine.appendChild(_el("span", "", `Digest: ${String(pk.manifest_digest).slice(0, 16)}...`));
      }
      if (needsLic && licInfo?.customer) {
        metaLine.appendChild(_el("span", "", `Licensee: ${licInfo.customer}`));
      }
      if (needsLic && licInfo?.effective_end) {
        metaLine.appendChild(_el("span", "", `Lease End: ${licInfo.effective_end}`));
      }
      info.appendChild(metaLine);
      if (needsLic && licInfo?.last_refresh_error) {
        const rErr = _el("div", "pkg-lic-refresh-err", `Last refresh error: ${licInfo.last_refresh_error}`);
        rErr.style.cssText = "font-size:0.69rem;color:var(--status-warn);";
        info.appendChild(rErr);
      }

      const actions = _el("div");
      actions.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
      if (needsLic && typeof handleActivateLicense === "function") {
        const actBtn = _iconBtn("key", licInfo?.state === "active" ? "Renew / Update" : "Activate License", {
          className: "btn btn-sm btn-ghost pkg-activate-license-btn",
          title: `Activate or update FLK1 license lease for ${pk.pack_id}`,
          handleClick: () => handleActivateLicense(pk, licInfo),
        });
        actBtn.dataset.packId = String(pk.pack_id || "");
        actions.appendChild(actBtn);
      }
      const uninstBtn = _iconBtn("trash", "Uninstall", {
        className: "btn btn-sm btn-danger pkg-uninstall-btn",
        style: "background:var(--status-error);color:#ffffff;border-color:var(--status-error);",
        title: `Uninstall sealed pack ${pk.pack_id}`,
        handleClick: () => {
          if (typeof onUninstallPack === "function") onUninstallPack(pk);
        },
      });
      uninstBtn.dataset.packId = String(pk.pack_id || "");
      actions.appendChild(uninstBtn);

      row.appendChild(info);
      row.appendChild(actions);
      list.appendChild(row);
    }
    sealedCard.appendChild(list);
  }
  wrap.appendChild(sealedCard);

  // Section B — Unsealed Non-Core Domains
  const unsealedCard = _sectionCard(
    "layers",
    "Unsealed Non-Core Domains",
    "Read-only inventory of optional or custom unsealed domains in catalog_nodes outside the 14 Core domains. Use Export to back them up safely.",
    _pill(`${unsealedDomains.length} domains`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" })
  );
  if (unsealedDomains.length === 0) {
    unsealedCard.appendChild(_emptyBox("check", "Only Core-14 domains are present (no unsealed optional domains)."));
  } else {
    const tblWrap = _el("div");
    tblWrap.style.cssText = "overflow-x:auto;";
    const tbl = _el("table", "pkg-unsealed-table");
    tbl.style.cssText = "width:100%;border-collapse:collapse;font-size:0.74rem;";
    const thead = _el("thead");
    const htr = _el("tr");
    for (const h of ["Domain", "Status", "Nodes", "Workflows", "Settings", "UI Modules", "Records", "Action"]) {
      const th = _el("th", "", h);
      th.style.cssText = "text-align:left;padding:6px 8px;border-bottom:1px solid var(--border);color:var(--muted);font-weight:600;white-space:nowrap;";
      htr.appendChild(th);
    }
    thead.appendChild(htr);
    tbl.appendChild(thead);

    const tbody = _el("tbody");
    for (const dom of unsealedDomains) {
      const tr = _el("tr");
      tr.dataset.domain = String(dom.domain || "");
      const tdDom = _el("td");
      tdDom.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
      const codeEl = _el("code", "", dom.domain || "");
      codeEl.style.fontWeight = "700";
      tdDom.appendChild(codeEl);
      if (Number(dom.worker_count || 0) > 0) {
        tdDom.appendChild(document.createTextNode(" "));
        tdDom.appendChild(_pill(`${dom.worker_count} worker${Number(dom.worker_count) === 1 ? "" : "s"}`, {
          bg: "var(--status-info-bg)", color: "var(--status-info)", border: "var(--status-info)"
        }));
      }
      const domUiCnt = Number(dom.ui_asset_count || 0);
      if (domUiCnt > 0) {
        tdDom.appendChild(document.createTextNode(" "));
        tdDom.appendChild(_pill(`${domUiCnt} UI asset${domUiCnt === 1 ? "" : "s"}`, {
          bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)", icon: "code"
        }));
      }
      tr.appendChild(tdDom);

      const tdStatus = _el("td");
      tdStatus.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
      tdStatus.appendChild(_pill("Unsealed", { bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn)", icon: "unlock" }));
      tr.appendChild(tdStatus);

      for (const val of [dom.node_count, dom.workflow_count, dom.setting_count, dom.ui_module_count, dom.data_record_count]) {
        const td = _el("td", "", String(val ?? 0));
        td.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);font-variant-numeric:tabular-nums;";
        tr.appendChild(td);
      }

      const tdAct = _el("td");
      tdAct.style.cssText = "padding:7px 8px;border-bottom:1px solid var(--border-subtle);";
      const actRow = _el("div");
      actRow.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
      const expBtn = _iconBtn("download", "Export Domain", {
        className: "btn btn-sm btn-ghost pkg-quick-export-btn",
        title: `Open Bundles & Sync pre-filtered to domain '${dom.domain}'`,
        handleClick: () => {
          if (typeof onQuickExportDomain === "function") onQuickExportDomain(dom.domain);
        },
      });
      expBtn.dataset.domain = String(dom.domain || "");
      actRow.appendChild(expBtn);
      const uninstDomBtn = _iconBtn("trash", "Uninstall", {
        className: "btn btn-sm btn-danger pkg-uninstall-domain-btn",
        style: "background:var(--status-error);color:#ffffff;border-color:var(--status-error);",
        title: `Uninstall unsealed domain '${dom.domain}'`,
        handleClick: () => {
          if (typeof onUninstallDomain === "function") onUninstallDomain(dom);
        },
      });
      uninstDomBtn.dataset.domain = String(dom.domain || "");
      actRow.appendChild(uninstDomBtn);
      tdAct.appendChild(actRow);
      tr.appendChild(tdAct);
      tbody.appendChild(tr);
    }
    tbl.appendChild(tbody);
    tblWrap.appendChild(tbl);
    unsealedCard.appendChild(tblWrap);
  }
  wrap.appendChild(unsealedCard);

  // Section C — Trusted Publishers (Read-Only)
  const addCmd = buildTrustCliCommand("add", {});
  const trustRight = _el("div");
  trustRight.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
  if (coreVer) {
    trustRight.appendChild(_pill(`Core v${coreVer}`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
  }
  trustRight.appendChild(_pill(`${trustStore.active_count ?? 0}/${publishers.length} active`, {
    bg: "var(--status-info-bg)",
    color: "var(--status-info)",
    border: "var(--status-info)",
    icon: "shield",
  }));
  const trustCard = _sectionCard(
    "shield",
    "Trusted Publishers (Read-Only)",
    "Loaded from /run/secrets/pack_publishers.json mounted strictly read-only (:ro) inside workflow and database containers.",
    trustRight
  );

  const note = _el("div", "pkg-trust-ro-note");
  note.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:8px 10px;background:var(--status-info-bg);border:1px solid var(--status-info);border-radius:6px;font-size:0.72rem;color:var(--status-info);";
  const noteLeft = _el("div");
  noteLeft.style.cssText = "display:flex;align-items:center;gap:6px;flex:1 1 260px;";
  noteLeft.appendChild(createSvgIcon("lock", { size: 13 }));
  noteLeft.appendChild(_el("span", "", "Read-only trust boundary: manage publisher keys strictly on the host CLI so compromised container code cannot forge trust."));
  note.appendChild(noteLeft);
  note.appendChild(_iconBtn("copy", "Copy Add CLI", {
    className: "btn btn-sm btn-ghost pkg-copy-add-trust-btn",
    title: addCmd,
    handleClick: () => {
      if (typeof onCopyCommand === "function") onCopyCommand(addCmd, "trust add command");
    },
  }));
  trustCard.appendChild(note);

  if (publishers.length === 0) {
    trustCard.appendChild(_emptyBox("shield", "No publisher public keys are trusted yet. Add one via host CLI: ./fos pack trust add ..."));
  } else {
    const pubList = _el("div", "pkg-publishers-list");
    pubList.style.cssText = "display:flex;flex-direction:column;gap:8px;";
    for (const pub of publishers) {
      const tone = _statusTone(pub.status);
      const row = _el("div", "pkg-publisher-row");
      row.style.cssText = "display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 12px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:7px;";

      const left = _el("div");
      left.style.cssText = "display:flex;flex-direction:column;gap:4px;flex:1 1 260px;min-width:0;";
      const line1 = _el("div");
      line1.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
      const nameEl = _el("code", "", `${pub.publisher_id || "-"} / ${pub.key_id || "-"}`);
      nameEl.style.cssText = "font-size:0.78rem;font-weight:700;color:var(--text);";
      line1.appendChild(nameEl);
      line1.appendChild(_pill(String(pub.status || "unknown"), tone));
      const keyUsage = String(pub.key_usage || "pack_seal").trim();
      line1.appendChild(_pill(
        keyUsage,
        keyUsage === "license_lease"
          ? { bg: "var(--accent-subtle)", color: "var(--accent)", border: "var(--accent)", icon: "key" }
          : { bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)", icon: "lock" }
      ));
      if (pub.source === "pinned") {
        line1.appendChild(_pill("Pinned", {
          bg: "var(--status-info-bg)",
          color: "var(--status-info)",
          border: "var(--status-info)",
          icon: "shield",
          title: "Pre-pinned publisher root shipped with FlockV Core",
        }));
      } else if (pub.source === "local_override") {
        line1.appendChild(_pill("Local Override", {
          bg: "var(--status-warn-bg)",
          color: "var(--status-warn)",
          border: "var(--status-warn)",
          icon: "alert-triangle",
        }));
      }
      if (pub.suite) {
        line1.appendChild(_pill(pub.suite, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
      }
      left.appendChild(line1);

      const line2 = _el("div");
      line2.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:0.71rem;color:var(--muted);";
      line2.appendChild(_el("span", "", "Prefixes:"));
      const prefs = Array.isArray(pub.allowed_prefixes) ? pub.allowed_prefixes : [];
      if (prefs.length === 0) {
        line2.appendChild(_el("span", "", "none"));
      } else {
        for (const pref of prefs) {
          line2.appendChild(_pill(pref, { bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)" }));
        }
      }
      left.appendChild(line2);

      const line3 = _el("div");
      line3.style.cssText = "display:flex;align-items:center;gap:12px;flex-wrap:wrap;font-size:0.7rem;color:var(--muted);";
      line3.appendChild(_el("span", "", `Expires: ${pub.not_after || "-"}`));
      line3.appendChild(_el("span", "", `SPKI FP: ${pub.spki_fingerprint || "invalid"}`));
      left.appendChild(line3);

      if (pub.status_reason) {
        const rsn = _el("div", "", pub.status_reason);
        rsn.style.cssText = "font-size:0.7rem;color:var(--status-error);";
        left.appendChild(rsn);
      }

      const revokeCmd = buildTrustCliCommand("revoke", pub);
      const revBtn = _iconBtn("copy", "Copy Revoke CLI", {
        className: "btn btn-sm btn-ghost pkg-copy-revoke-trust-btn",
        title: revokeCmd,
        handleClick: () => {
          if (typeof onCopyCommand === "function") onCopyCommand(revokeCmd, "trust revoke command");
        },
      });
      row.appendChild(left);
      row.appendChild(revBtn);
      pubList.appendChild(row);
    }
    trustCard.appendChild(pubList);
  }

  const cmdPreview = _el("pre", "", addCmd);
  cmdPreview.style.cssText = "margin:0;padding:8px 10px;background:var(--bg-canvas);border:1px solid var(--border);border-radius:6px;font-size:0.69rem;color:var(--muted);overflow-x:auto;";
  trustCard.appendChild(cmdPreview);
  if (typeof onRefresh === "function") {
    // Refresh stays available in main toolbar; no duplicate button required here.
  }
  wrap.appendChild(trustCard);

  frag.appendChild(wrap);
  host.replaceChildren(frag);
}

function _buildRegistryUrlBar({ currentUrl = "", saving = false, onSave = null } = {}) {
  const cleanCurrent = String(currentUrl || "").trim();
  const interactive = typeof onSave === "function";
  const bar = _el("div", "pkg-registry-url-bar");
  bar.style.cssText = "padding:10px 12px;background:var(--bg-surface);border:1px solid var(--border);border-radius:8px;display:flex;flex-direction:column;gap:6px;";

  const topRow = _el("div");
  topRow.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;";
  const lblWrap = _el("div");
  lblWrap.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:0.75rem;color:var(--text);font-weight:600;";
  const globeIco = createSvgIcon("globe", { size: 13 });
  if (globeIco) lblWrap.appendChild(globeIco);
  lblWrap.appendChild(_el("span", "", "Registry Index URL"));
  const codeEl = _el("code", "", "system.pack_registry_url");
  codeEl.style.cssText = "font-size:0.69rem;color:var(--muted);font-weight:400;";
  lblWrap.appendChild(codeEl);
  topRow.appendChild(lblWrap);
  topRow.appendChild(_pill(
    cleanCurrent ? "Configured" : "Air-Gapped",
    cleanCurrent
      ? { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "shield-check" }
      : { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)", icon: "shield-check" }
  ));
  bar.appendChild(topRow);

  const inpRow = _el("div");
  inpRow.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
  const urlInp = _el("input", "inp pkg-registry-url-input");
  urlInp.type = "url";
  urlInp.placeholder = "https://.../index.json (leave blank for air-gap)";
  urlInp.value = cleanCurrent;
  urlInp.disabled = Boolean(saving || !interactive);
  urlInp.style.cssText = "flex:1 1 280px;height:28px;font-family:monospace;font-size:0.73rem;";

  const errEl = _el("div", "pkg-registry-url-err");
  errEl.style.cssText = "display:none;font-size:0.71rem;color:var(--status-error);";

  const triggerSave = () => {
    if (!interactive || saving) return;
    const val = String(urlInp.value || "").trim();
    if (val && !/^https:\/\//i.test(val)) {
      errEl.textContent = "Registry URL must start with https:// (or leave blank for air-gapped mode).";
      errEl.style.display = "block";
      return;
    }
    errEl.textContent = "";
    errEl.style.display = "none";
    onSave(val);
  };

  urlInp.addEventListener("keydown", (e) => {
    if (e && e.key === "Enter") {
      if (typeof e.preventDefault === "function") e.preventDefault();
      triggerSave();
    }
  });

  const saveBtn = _iconBtn("save", saving ? "Saving..." : "Save", {
    className: "btn btn-sm pkg-registry-url-save-btn",
    disabled: Boolean(saving || !interactive),
    title: "Save system.pack_registry_url and refresh registry index",
    handleClick: triggerSave,
  });

  const clearBtn = _iconBtn("x", "Clear (Air-Gap)", {
    className: "btn btn-sm btn-ghost pkg-registry-url-clear-btn",
    disabled: Boolean(saving || !interactive || !cleanCurrent),
    title: "Clear registry URL to disable outbound registry fetches",
    handleClick: () => {
      if (!interactive || saving) return;
      errEl.textContent = "";
      errEl.style.display = "none";
      urlInp.value = "";
      onSave("");
    },
  });

  inpRow.appendChild(urlInp);
  inpRow.appendChild(saveBtn);
  inpRow.appendChild(clearBtn);
  bar.appendChild(inpRow);
  bar.appendChild(errEl);
  return bar;
}

export function renderRegistryTab(host, {
  data = null,
  registryUrl = "",
  savingRegistryUrl = false,
  loading = false,
  error = "",
  searchText = "",
  tierFilter = "all",
  fetchingPackId = "",
  onSearchChange = null,
  onTierChange = null,
  onRefresh = null,
  onOpenSettings = null,
  onSaveRegistryUrl = null,
  onFetchAndPreview = null,
  onUninstallPack = null,
  onUninstallDomain = null,
  onManageInstalled = null,
} = {}) {
  if (!host) return;
  const frag = document.createDocumentFragment();
  const wrap = _el("div", "pkg-registry-tab");
  wrap.style.cssText = "display:flex;flex-direction:column;gap:12px;padding:12px;";

  const effRegistryUrl = String(registryUrl || data?.registry_url || "").trim();
  wrap.appendChild(_buildRegistryUrlBar({
    currentUrl: effRegistryUrl,
    saving: savingRegistryUrl,
    onSave: onSaveRegistryUrl,
  }));

  if (error) {
    const errBox = _el("div", "pkg-error-banner");
    errBox.style.cssText = "display:flex;align-items:center;gap:8px;padding:9px 12px;background:var(--status-error-bg);border:1px solid var(--status-error);border-radius:7px;color:var(--status-error);font-size:0.75rem;";
    errBox.appendChild(createSvgIcon("alert-triangle", { size: 14 }));
    errBox.appendChild(_el("span", "", error));
    wrap.appendChild(errBox);
  }

  if (loading && !data) {
    wrap.appendChild(_emptyBox("refresh-cw", "Loading static HTTPS pack registry index..."));
    frag.appendChild(wrap);
    host.replaceChildren(frag);
    return;
  }

  if (!data || data.configured === false) {
    const card = _sectionCard(
      "globe",
      "Air-Gapped Mode — No Pack Registry Configured",
      "FlockV makes zero outbound registry requests until system.pack_registry_url is set to an HTTPS static index.json URL.",
      _pill("Zero Outbound I/O", { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "shield-check" })
    );
    const body = _el("div");
    body.style.cssText = "display:flex;flex-direction:column;gap:10px;padding:10px 12px;background:var(--bg-canvas);border:1px dashed var(--border);border-radius:7px;font-size:0.74rem;color:var(--muted);";
    const settingRow = _el("div");
    settingRow.style.cssText = "display:flex;align-items:center;gap:8px;flex-wrap:wrap;";
    settingRow.appendChild(_el("span", "", "Configure setting:"));
    const cp = _el("code", "", "system.pack_registry_url");
    cp.style.cssText = "color:var(--text);font-weight:700;";
    settingRow.appendChild(cp);
    body.appendChild(settingRow);
    body.appendChild(_el("div", "", "Fetched bundles are SHA-256 verified against the registry index and routed strictly into Dry-Run Preview before any write."));
    const actRow = _el("div");
    actRow.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;";
    actRow.appendChild(_iconBtn("settings", "Open Setting in Explorer", {
      className: "btn btn-sm pkg-open-registry-setting-btn",
      handleClick: () => {
        if (typeof onOpenSettings === "function") onOpenSettings("system.pack_registry_url");
      },
    }));
    if (typeof onRefresh === "function") {
      actRow.appendChild(_iconBtn("refresh-cw", "Recheck", {
        className: "btn btn-sm btn-ghost",
        handleClick: onRefresh,
      }));
    }
    body.appendChild(actRow);
    card.appendChild(body);
    wrap.appendChild(card);
    frag.appendChild(wrap);
    host.replaceChildren(frag);
    return;
  }

  const coreVer = String(data.core_version || "").trim();
  const allPacks = Array.isArray(data.packs) ? data.packs : [];
  const installedSealed = data.installed_sealed || {};
  const installedUnsealed = data.installed_unsealed_domains || [];
  const installedUnsealedSet = new Set(Array.isArray(installedUnsealed) ? installedUnsealed : []);
  const installedUnsealedMeta = (data.installed_unsealed_meta && typeof data.installed_unsealed_meta === "object") ? data.installed_unsealed_meta : {};

  const q = String(searchText || "").trim().toLowerCase();
  const tierNorm = String(tierFilter || "all").toLowerCase();
  const filtered = allPacks.filter((pk) => {
    if (tierNorm !== "all" && String(pk.tier || "").toLowerCase() !== tierNorm) return false;
    if (!q) return true;
    const hay = `${pk.pack_id || ""} ${pk.title || ""} ${pk.description || ""} ${pk.publisher_id || ""}`.toLowerCase();
    return hay.includes(q);
  });

  const rightMeta = _el("div");
  rightMeta.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";
  if (coreVer) {
    rightMeta.appendChild(_pill(`Core v${coreVer}`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
  }
  rightMeta.appendChild(_pill(`${filtered.length}/${allPacks.length} packs`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));

  const card = _sectionCard(
    "globe",
    "Static HTTPS Pack Registry",
    `Index: ${data.registry_url || ""}${data.index_sha256 ? ` (sha256 ${String(data.index_sha256).slice(0, 12)}...)` : ""}`,
    rightMeta
  );

  // Filter bar
  const bar = _el("div");
  bar.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;";
  const searchWrap = _el("div");
  searchWrap.style.cssText = "display:flex;align-items:center;gap:6px;flex:1 1 240px;max-width:420px;";
  const searchInp = _el("input", "inp pkg-registry-search");
  searchInp.type = "search";
  searchInp.placeholder = "Search packs by title, id, publisher, or description...";
  searchInp.value = String(searchText || "");
  searchInp.style.cssText = "width:100%;height:28px;font-size:0.74rem;";
  searchInp.addEventListener("input", (e) => {
    if (typeof onSearchChange === "function") onSearchChange(e.target.value);
  });
  searchWrap.appendChild(createSvgIcon("search", { size: 13 }));
  searchWrap.appendChild(searchInp);
  bar.appendChild(searchWrap);

  const pills = _el("div");
  pills.style.cssText = "display:flex;align-items:center;gap:4px;flex-wrap:wrap;";
  for (const [val, label] of [["all", "All"], ["community", "Community"], ["commercial", "Commercial"]]) {
    const active = tierNorm === val;
    const b = _el("button", active ? "btn btn-sm" : "btn btn-sm btn-ghost", label);
    b.type = "button";
    b.dataset.tier = val;
    if (active) {
      b.style.cssText = "background:var(--accent-subtle);color:var(--accent);border:1px solid var(--accent);";
    }
    b.addEventListener("click", () => {
      if (typeof onTierChange === "function") onTierChange(val);
    });
    pills.appendChild(b);
  }
  bar.appendChild(pills);
  card.appendChild(bar);

  if (filtered.length === 0) {
    card.appendChild(_emptyBox("search", "No registry packs match the current filter."));
  } else {
    const grid = _el("div", "pkg-registry-grid");
    grid.style.cssText = "display:grid;grid-template-columns:repeat(auto-fill, minmax(min(100%, 260px), 1fr));gap:10px;";
    for (const pk of filtered) {
      const pCard = _el("div", "pkg-registry-card");
      pCard.dataset.packId = String(pk.pack_id || "");
      pCard.style.cssText = "display:flex;flex-direction:column;gap:8px;padding:12px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:8px;";

      const titleRow = _el("div");
      titleRow.style.cssText = "display:flex;align-items:flex-start;justify-content:space-between;gap:8px;";
      const tCol = _el("div");
      tCol.style.cssText = "display:flex;flex-direction:column;gap:2px;min-width:0;";
      const tEl = _el("div", "", pk.title || pk.pack_id);
      tEl.style.cssText = "font-size:0.84rem;font-weight:700;color:var(--text);";
      const idEl = _el("code", "", pk.pack_id || "");
      idEl.style.cssText = "font-size:0.69rem;color:var(--muted);";
      tCol.appendChild(tEl);
      tCol.appendChild(idEl);
      titleRow.appendChild(tCol);

      const instStatus = computeRegistryPackStatus(pk, installedSealed, installedUnsealed);
      if (instStatus === "installed") {
        titleRow.appendChild(_pill("Installed", _statusTone("installed")));
      } else if (instStatus === "update_available") {
        titleRow.appendChild(_pill("Update", _statusTone("update_available")));
      }
      pCard.appendChild(titleRow);

      const badgeRow = _el("div");
      badgeRow.style.cssText = "display:flex;align-items:center;gap:5px;flex-wrap:wrap;";
      badgeRow.appendChild(_pill(`v${pk.version || "?"}`, { bg: "var(--bg-subtle)", color: "var(--text)", border: "var(--border)" }));
      badgeRow.appendChild(_pill(`seq ${pk.pack_seq ?? "?"}`, { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }));
      badgeRow.appendChild(_pill(
        pk.tier === "commercial" ? "Commercial" : "Community",
        pk.tier === "commercial"
          ? { bg: "var(--accent-subtle)", color: "var(--accent)", border: "var(--accent)" }
          : { bg: "var(--status-info-bg)", color: "var(--status-info)", border: "var(--status-info)" }
      ));
      badgeRow.appendChild(_pill(
        pk.sealed ? "Sealed (ML-DSA-87)" : "Unsealed",
        pk.sealed
          ? { bg: "var(--status-success-bg)", color: "var(--status-success)", border: "var(--status-success)", icon: "lock" }
          : { bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn)", icon: "unlock" }
      ));
      if (pk.requires_core_min) {
        const tooNew = Boolean(coreVer) && compareSemver(pk.requires_core_min, coreVer) > 0;
        badgeRow.appendChild(_pill(
          tooNew ? `Requires Core >= ${pk.requires_core_min}` : `Core >= ${pk.requires_core_min}`,
          tooNew
            ? { bg: "var(--status-warn-bg)", color: "var(--status-warn)", border: "var(--status-warn)", icon: "alert-triangle", title: `Running Core v${coreVer}` }
            : { bg: "var(--bg-subtle)", color: "var(--muted)", border: "var(--border)" }
        ));
      }
      pCard.appendChild(badgeRow);

      const desc = _el("div", "", pk.description || "");
      desc.style.cssText = "font-size:0.73rem;color:var(--muted);line-height:1.4;flex:1 1 auto;";
      pCard.appendChild(desc);

      if (pk.publisher_id) {
        const pubEl = _el("div", "", `Publisher: ${pk.publisher_id}`);
        pubEl.style.cssText = "font-size:0.69rem;color:var(--muted);";
        pCard.appendChild(pubEl);
      }

      const ftr = _el("div");
      ftr.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:4px;flex-wrap:wrap;";
      const docsWrap = _el("div");
      if (_isSafeHttpsUrl(pk.docs_url)) {
        const a = _el("a", "pkg-registry-docs-link");
        a.href = pk.docs_url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.style.cssText = "display:inline-flex;align-items:center;gap:4px;font-size:0.72rem;color:var(--accent);text-decoration:none;";
        a.appendChild(createSvgIcon("external-link", { size: 12 }));
        a.appendChild(_el("span", "", "Docs"));
        docsWrap.appendChild(a);
      }
      ftr.appendChild(docsWrap);

      const busy = fetchingPackId === pk.pack_id;
      const actGroup = _el("div", "pkg-registry-actions");
      actGroup.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end;";
      const isSealed = Boolean(pk.sealed);

      if (instStatus === "installed" && isSealed) {
        const uninstBtn = _iconBtn("trash", "Uninstall", {
          className: "btn btn-sm btn-danger pkg-registry-uninstall-btn",
          style: "background:var(--status-error);color:#ffffff;border-color:var(--status-error);",
          disabled: Boolean(fetchingPackId),
          title: `Uninstall sealed pack ${pk.pack_id}`,
          handleClick: () => {
            if (typeof onUninstallPack === "function") onUninstallPack(installedSealed[pk.pack_id] || pk);
          },
        });
        uninstBtn.dataset.packId = String(pk.pack_id || "");
        uninstBtn.dataset.action = "uninstall";
        actGroup.appendChild(uninstBtn);

        const prevBtn = _iconBtn("eye", busy ? "Fetching..." : "Preview", {
          className: "btn btn-sm btn-ghost pkg-registry-fetch-btn",
          disabled: Boolean(fetchingPackId),
          title: "Downloads bundle via HTTPS, verifies SHA-256, and opens Dry-Run Preview without applying.",
          handleClick: () => {
            if (typeof onFetchAndPreview === "function") onFetchAndPreview(pk);
          },
        });
        prevBtn.dataset.packId = String(pk.pack_id || "");
        prevBtn.dataset.action = "preview";
        actGroup.appendChild(prevBtn);
      } else if (instStatus === "installed" && !isSealed) {
        const domSlug = resolveRegistryUnsealedDomain(pk);
        const canUninstallDom = Boolean(
          typeof onUninstallDomain === "function"
          && domSlug
          && !CORE_14_DOMAINS.has(domSlug)
          && installedUnsealedSet.has(domSlug)
        );
        if (canUninstallDom) {
          const uninstDomBtn = _iconBtn("trash", "Uninstall", {
            className: "btn btn-sm btn-danger pkg-registry-uninstall-domain-btn",
            style: "background:var(--status-error);color:#ffffff;border-color:var(--status-error);",
            disabled: Boolean(fetchingPackId),
            title: `Uninstall unsealed domain '${domSlug}'`,
            handleClick: () => {
              onUninstallDomain(installedUnsealedMeta[domSlug] || { domain: domSlug });
            },
          });
          uninstDomBtn.dataset.packId = String(pk.pack_id || "");
          uninstDomBtn.dataset.domain = domSlug;
          uninstDomBtn.dataset.action = "uninstall";
          actGroup.appendChild(uninstDomBtn);
        }

        const resyncBtn = _iconBtn("refresh-cw", busy ? "Fetching..." : "Re-sync", {
          className: "btn btn-sm btn-ghost pkg-registry-fetch-btn",
          disabled: Boolean(fetchingPackId),
          title: "Downloads bundle via HTTPS, verifies SHA-256, and opens Dry-Run Preview to compare changes.",
          handleClick: () => {
            if (typeof onFetchAndPreview === "function") onFetchAndPreview(pk);
          },
        });
        resyncBtn.dataset.packId = String(pk.pack_id || "");
        resyncBtn.dataset.action = "resync";
        actGroup.appendChild(resyncBtn);

        if (!canUninstallDom) {
          const manageBtn = _iconBtn("layers", "Manage", {
            className: "btn btn-sm btn-ghost pkg-registry-manage-btn",
            title: "Open Installed Packs & Trust to inspect or back up this domain.",
            handleClick: () => {
              if (typeof onManageInstalled === "function") onManageInstalled(pk);
            },
          });
          manageBtn.dataset.packId = String(pk.pack_id || "");
          manageBtn.dataset.action = "manage";
          actGroup.appendChild(manageBtn);
        }
      } else if (instStatus === "update_available") {
        const upgBtn = _iconBtn("download", busy ? "Fetching..." : "Upgrade", {
          className: "btn btn-sm pkg-registry-fetch-btn",
          disabled: Boolean(fetchingPackId),
          title: "Downloads updated bundle via HTTPS, verifies SHA-256, and opens Dry-Run Preview.",
          handleClick: () => {
            if (typeof onFetchAndPreview === "function") onFetchAndPreview(pk);
          },
        });
        upgBtn.dataset.packId = String(pk.pack_id || "");
        upgBtn.dataset.action = "upgrade";
        actGroup.appendChild(upgBtn);
      } else {
        const instBtn = _iconBtn("download", busy ? "Fetching..." : "Install", {
          className: "btn btn-sm pkg-registry-fetch-btn",
          disabled: Boolean(fetchingPackId),
          title: "Downloads bundle via HTTPS, verifies SHA-256, and opens Dry-Run Preview without applying.",
          handleClick: () => {
            if (typeof onFetchAndPreview === "function") onFetchAndPreview(pk);
          },
        });
        instBtn.dataset.packId = String(pk.pack_id || "");
        instBtn.dataset.action = "install";
        actGroup.appendChild(instBtn);
      }
      ftr.appendChild(actGroup);

      pCard.appendChild(ftr);
      grid.appendChild(pCard);
    }
    card.appendChild(grid);
  }

  wrap.appendChild(card);
  frag.appendChild(wrap);
  host.replaceChildren(frag);
}
