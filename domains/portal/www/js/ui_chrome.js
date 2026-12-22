// Shared Pure-DOM Portal Chrome, Dialogs, Sticky Headers, Large Editor Modal & Chat Markdown
// Strict CSP, zero inline handlers, pure DOM node construction throughout.

import { createSvgIcon } from "./svg_icons.js?v=1796500057";

let _lastActiveFocusEl = null;

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function _setIconBtnLabel(btn, iconName, labelText, size = 13) {
  const ico = createSvgIcon(iconName, { size });
  const span = document.createTextNode(ico && labelText ? ` ${labelText}` : String(labelText || ""));
  if (ico) {
    btn.replaceChildren(ico, span);
  } else {
    btn.textContent = String(labelText || "");
  }
  return btn;
}

function _styleBtn(btn, variant = "ghost") {
  btn.type = "button";
  if (variant === "danger") {
    btn.className = "btn btn-sm";
    btn.style.cssText = "background:var(--status-danger-bg);border:1px solid var(--status-danger-border);color:var(--status-danger);";
  } else if (variant === "accent" || variant === "primary") {
    btn.className = "btn btn-sm";
  } else {
    btn.className = "btn btn-ghost btn-sm";
  }
  return btn;
}

function _hasDom() {
  return typeof document !== "undefined" && typeof document.createElement === "function" && Boolean(document.body);
}

function _rememberFocus() {
  try {
    _lastActiveFocusEl = document.activeElement && typeof document.activeElement.focus === "function"
      ? document.activeElement
      : null;
  } catch {
    _lastActiveFocusEl = null;
  }
}

function _restoreFocus() {
  const prev = _lastActiveFocusEl;
  _lastActiveFocusEl = null;
  if (prev && typeof prev.focus === "function" && (!document.contains || document.contains(prev))) {
    try { prev.focus(); } catch {}
  }
}

// ─── 1. Toast Notifications (z-index: 100300, above all modals) ────────────────
export function uiToast(message, variant = "info", durationMs = 3600) {
  const msgText = String(message || "").trim();
  if (!msgText) return null;
  if (!_hasDom()) return null;

  let stack = document.getElementById("flock-toast-stack");
  if (!stack) {
    stack = _el("div", "flock-toast-stack");
    stack.id = "flock-toast-stack";
    stack.setAttribute("role", "status");
    stack.setAttribute("aria-live", "polite");
    document.body.appendChild(stack);
  }

  const normalized = variant === "error" || variant === "danger"
    ? "error"
    : variant === "warn" || variant === "warning"
      ? "warn"
      : variant === "success"
        ? "success"
        : "info";

  const toast = _el("div", `flock-toast flock-toast-${normalized}`);
  const iconName = normalized === "error"
    ? "alert-circle"
    : normalized === "warn"
      ? "alert-triangle"
      : normalized === "success"
        ? "check"
        : "info";
  const iconSpan = _el("span", "flock-toast-icon");
  const svgIco = createSvgIcon(iconName, { size: 15 });
  if (svgIco) {
    iconSpan.appendChild(svgIco);
  } else {
    iconSpan.textContent = normalized === "error" ? "!" : normalized === "warn" ? "!" : normalized === "success" ? "✓" : "i";
  }
  const bodySpan = _el("span", "flock-toast-msg", msgText);
  const closeBtn = _el("button", "flock-toast-close", "×");
  closeBtn.type = "button";
  closeBtn.title = "Dismiss";
  const removeToast = () => {
    if (toast.parentNode) toast.parentNode.removeChild(toast);
  };
  closeBtn.addEventListener("click", removeToast);

  toast.appendChild(iconSpan);
  toast.appendChild(bodySpan);
  toast.appendChild(closeBtn);
  stack.appendChild(toast);

  const ms = Number.isFinite(Number(durationMs)) && Number(durationMs) > 0 ? Number(durationMs) : 3600;
  if (typeof setTimeout === "function") {
    setTimeout(removeToast, ms);
  }
  return toast;
}

// ─── 2. Pure-DOM Dialog System (z-index: 100200) ─────────────────────────────
export function uiConfirm(optsOrMessage) {
  const opts = (optsOrMessage && typeof optsOrMessage === "object")
    ? optsOrMessage
    : { message: String(optsOrMessage || "") };
  if (typeof globalThis !== "undefined" && typeof globalThis.__flockUiConfirmOverride === "function") {
    return Promise.resolve(Boolean(globalThis.__flockUiConfirmOverride(opts)));
  }
  if (!_hasDom()) {
    return Promise.resolve(true);
  }

  const title = opts.title || (opts.danger ? "Confirm Destructive Action" : "Confirm Action");
  const message = String(opts.message || "");
  const confirmLabel = opts.confirmLabel || (opts.danger ? "Delete" : "Confirm");
  const cancelLabel = opts.cancelLabel || "Cancel";
  const isDanger = Boolean(opts.danger);
  const requireText = (typeof opts.requireText === "string" && opts.requireText.length > 0) ? opts.requireText : "";
  const requirePlaceholder = opts.requirePlaceholder !== undefined ? String(opts.requirePlaceholder) : requireText;

  return new Promise((resolve) => {
    document.getElementById("flock-dialog-backdrop")?.remove();
    _rememberFocus();

    const backdrop = _el("div", "flock-dialog-backdrop");
    backdrop.id = "flock-dialog-backdrop";

    const dialog = _el("div", "flock-dialog card");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");

    const hdr = _el("div", "flock-dialog-hdr");
    const titleEl = _el("div", "flock-dialog-title", title);
    const xBtn = _styleBtn(_el("button", "", "×"), "ghost");
    hdr.appendChild(titleEl);
    hdr.appendChild(xBtn);

    const body = _el("div", "flock-dialog-body");
    const msgEl = _el("div", "flock-dialog-msg", message);
    body.appendChild(msgEl);

    let reqInput = null;
    if (requireText) {
      const reqWrap = _el("div", "flock-dialog-require");
      reqWrap.style.cssText = "display:flex;flex-direction:column;gap:5px;margin-top:10px;";
      const reqLabel = _el("label", "", `Type "${requireText}" to confirm:`);
      reqLabel.htmlFor = "flock-dialog-require-input";
      reqLabel.style.cssText = "font-size:0.74rem;color:var(--muted);";
      reqInput = _el("input", "inp");
      reqInput.id = "flock-dialog-require-input";
      reqInput.type = "text";
      reqInput.autocomplete = "off";
      reqInput.placeholder = requirePlaceholder;
      reqInput.style.cssText = "width:100%;font-family:monospace;font-size:0.78rem;";
      reqWrap.appendChild(reqLabel);
      reqWrap.appendChild(reqInput);
      body.appendChild(reqWrap);
    }

    const ftr = _el("div", "flock-dialog-ftr");
    const cancelBtn = _styleBtn(_el("button", "", cancelLabel), "ghost");
    const okBtn = _styleBtn(_el("button", "", confirmLabel), isDanger ? "danger" : "accent");
    okBtn.id = "flock-dialog-ok";
    cancelBtn.id = "flock-dialog-cancel";
    if (requireText) {
      okBtn.disabled = true;
      okBtn.style.opacity = "0.55";
      okBtn.style.cursor = "not-allowed";
    }
    ftr.appendChild(cancelBtn);
    ftr.appendChild(okBtn);

    dialog.appendChild(hdr);
    dialog.appendChild(body);
    dialog.appendChild(ftr);
    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);

    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      document.removeEventListener("keydown", onKeyDown, true);
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      _restoreFocus();
      resolve(Boolean(val));
    };

    const syncRequireState = () => {
      if (!requireText || !reqInput) return;
      const matched = reqInput.value.trim() === requireText;
      okBtn.disabled = !matched;
      okBtn.style.opacity = matched ? "" : "0.55";
      okBtn.style.cursor = matched ? "" : "not-allowed";
    };
    if (reqInput) {
      reqInput.addEventListener("input", syncRequireState);
    }

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish(false);
      } else if (e.key === "Enter" && document.activeElement !== cancelBtn && document.activeElement !== xBtn) {
        e.preventDefault();
        e.stopPropagation();
        if (okBtn.disabled) return;
        finish(true);
      }
    };

    document.addEventListener("keydown", onKeyDown, true);
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) finish(false);
    });
    xBtn.addEventListener("click", () => finish(false));
    cancelBtn.addEventListener("click", () => finish(false));
    okBtn.addEventListener("click", () => {
      if (okBtn.disabled) return;
      finish(true);
    });

    try { (reqInput || (isDanger ? cancelBtn : okBtn)).focus(); } catch {}
  });
}

export function uiPrompt(optsOrMessage, defaultValArg) {
  const opts = (optsOrMessage && typeof optsOrMessage === "object")
    ? optsOrMessage
    : { message: String(optsOrMessage || ""), defaultValue: defaultValArg };
  if (typeof globalThis !== "undefined" && typeof globalThis.__flockUiPromptOverride === "function") {
    return Promise.resolve(globalThis.__flockUiPromptOverride(opts));
  }
  if (!_hasDom()) {
    return Promise.resolve(opts.defaultValue !== undefined ? String(opts.defaultValue) : "");
  }

  const title = opts.title || "Input Required";
  const message = String(opts.message || "");
  const defaultValue = opts.defaultValue !== undefined && opts.defaultValue !== null ? String(opts.defaultValue) : "";
  const placeholder = String(opts.placeholder || "");
  const multiline = Boolean(opts.multiline);
  const confirmLabel = opts.confirmLabel || "OK";
  const cancelLabel = opts.cancelLabel || "Cancel";
  const validate = typeof opts.validate === "function" ? opts.validate : null;

  return new Promise((resolve) => {
    document.getElementById("flock-dialog-backdrop")?.remove();
    _rememberFocus();

    const backdrop = _el("div", "flock-dialog-backdrop");
    backdrop.id = "flock-dialog-backdrop";

    const dialog = _el("div", "flock-dialog card");
    if (multiline) dialog.style.width = "640px";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");

    const hdr = _el("div", "flock-dialog-hdr");
    const titleEl = _el("div", "flock-dialog-title", title);
    const xBtn = _styleBtn(_el("button", "", "×"), "ghost");
    hdr.appendChild(titleEl);
    hdr.appendChild(xBtn);

    const body = _el("div", "flock-dialog-body");
    if (message) {
      body.appendChild(_el("div", "flock-dialog-msg", message));
    }

    const inputEl = document.createElement(multiline ? "textarea" : "input");
    inputEl.id = "flock-dialog-input";
    inputEl.className = "flock-dialog-input";
    if (!multiline) {
      inputEl.type = opts.inputType || "text";
    } else {
      inputEl.rows = Number(opts.rows || 8);
      inputEl.style.fontFamily = "monospace";
      inputEl.spellcheck = false;
    }
    inputEl.value = defaultValue;
    if (placeholder) inputEl.placeholder = placeholder;
    body.appendChild(inputEl);

    const errEl = _el("div", "flock-dialog-error");
    errEl.style.display = "none";
    body.appendChild(errEl);

    const ftr = _el("div", "flock-dialog-ftr");
    const cancelBtn = _styleBtn(_el("button", "", cancelLabel), "ghost");
    const okBtn = _styleBtn(_el("button", "", confirmLabel), "accent");
    okBtn.id = "flock-dialog-ok";
    cancelBtn.id = "flock-dialog-cancel";
    ftr.appendChild(cancelBtn);
    ftr.appendChild(okBtn);

    dialog.appendChild(hdr);
    dialog.appendChild(body);
    dialog.appendChild(ftr);
    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);

    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      document.removeEventListener("keydown", onKeyDown, true);
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      _restoreFocus();
      resolve(val);
    };

    const trySubmit = () => {
      const val = inputEl.value;
      if (validate) {
        try {
          const errMsg = validate(val);
          if (errMsg) {
            errEl.textContent = String(errMsg);
            errEl.style.display = "block";
            return;
          }
        } catch (err) {
          errEl.textContent = err?.message || String(err);
          errEl.style.display = "block";
          return;
        }
      }
      finish(val);
    };

    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish(null);
      } else if (e.key === "Enter" && (!multiline || e.ctrlKey || e.metaKey)) {
        if (document.activeElement === cancelBtn || document.activeElement === xBtn) return;
        e.preventDefault();
        e.stopPropagation();
        trySubmit();
      }
    };

    inputEl.addEventListener("input", () => {
      if (errEl.style.display !== "none") errEl.style.display = "none";
    });
    document.addEventListener("keydown", onKeyDown, true);
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) finish(null);
    });
    xBtn.addEventListener("click", () => finish(null));
    cancelBtn.addEventListener("click", () => finish(null));
    okBtn.addEventListener("click", trySubmit);

    try {
      inputEl.focus();
      if (typeof inputEl.select === "function" && !multiline) inputEl.select();
    } catch {}
  });
}

export function uiAlert(optsOrMessage) {
  const opts = (optsOrMessage && typeof optsOrMessage === "object")
    ? optsOrMessage
    : { message: String(optsOrMessage || "") };
  if (typeof globalThis !== "undefined" && typeof globalThis.__flockUiAlertOverride === "function") {
    return Promise.resolve(globalThis.__flockUiAlertOverride(opts));
  }
  if (!_hasDom()) {
    return Promise.resolve();
  }

  const variant = opts.variant || "info";
  const defaultTitle = variant === "error" ? "Notice / Error" : variant === "warn" ? "Warning" : "Information";
  const title = opts.title || defaultTitle;
  const message = String(opts.message || "");
  const okLabel = opts.okLabel || "Close";
  const copyValue = opts.copyValue !== undefined && opts.copyValue !== null ? String(opts.copyValue) : "";

  return new Promise((resolve) => {
    document.getElementById("flock-dialog-backdrop")?.remove();
    _rememberFocus();

    const backdrop = _el("div", "flock-dialog-backdrop");
    backdrop.id = "flock-dialog-backdrop";

    const dialog = _el("div", "flock-dialog card");
    if (message.length > 260 || copyValue) dialog.style.width = "640px";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");

    const hdr = _el("div", "flock-dialog-hdr");
    const titleEl = _el("div", "flock-dialog-title", title);
    const xBtn = _styleBtn(_el("button", "", "×"), "ghost");
    hdr.appendChild(titleEl);
    hdr.appendChild(xBtn);

    const body = _el("div", "flock-dialog-body");
    if (message) {
      const msgNode = message.includes("\n") || message.length > 260
        ? _el("pre", "flock-dialog-pre", message)
        : _el("div", "flock-dialog-msg", message);
      body.appendChild(msgNode);
    }

    if (copyValue) {
      const copyBoxWrap = _el("div", "flock-dialog-copy-wrap");
      const copyInput = document.createElement("input");
      copyInput.type = "text";
      copyInput.readOnly = true;
      copyInput.value = copyValue;
      copyInput.className = "flock-dialog-input";
      copyInput.style.fontFamily = "monospace";
      const copyBtn = _styleBtn(_el("button", "", "Copy"), "ghost");
      _setIconBtnLabel(copyBtn, "copy", "Copy");
      copyBtn.addEventListener("click", async () => {
        try {
          if (navigator?.clipboard?.writeText) {
            await navigator.clipboard.writeText(copyValue);
            _setIconBtnLabel(copyBtn, "check", "Copied");
            setTimeout(() => { _setIconBtnLabel(copyBtn, "copy", "Copy"); }, 1400);
            return;
          }
        } catch {}
        try {
          copyInput.focus();
          copyInput.select();
          uiToast("Selected text — press Ctrl+C / Cmd+C to copy.", "info");
        } catch {}
      });
      copyBoxWrap.appendChild(copyInput);
      copyBoxWrap.appendChild(copyBtn);
      body.appendChild(copyBoxWrap);
    }

    const ftr = _el("div", "flock-dialog-ftr");
    const okBtn = _styleBtn(_el("button", "", okLabel), "accent");
    okBtn.id = "flock-dialog-ok";
    ftr.appendChild(okBtn);

    dialog.appendChild(hdr);
    dialog.appendChild(body);
    dialog.appendChild(ftr);
    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);

    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      document.removeEventListener("keydown", onKeyDown, true);
      if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      _restoreFocus();
      resolve();
    };

    const onKeyDown = (e) => {
      if (e.key === "Escape" || e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        finish();
      }
    };

    document.addEventListener("keydown", onKeyDown, true);
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) finish();
    });
    xBtn.addEventListener("click", finish);
    okBtn.addEventListener("click", finish);

    try { okBtn.focus(); } catch {}
  });
}

// ─── 3. Standardized Sticky Module Header Chrome (#106) ────────────────────────
export function createStickyModuleHeader({ title = "", subtitle = "", badge = "", actions = [] } = {}) {
  const hdr = _el("div", "flock-sticky-hdr");
  const left = _el("div", "flock-sticky-hdr-main");
  const titleRow = _el("div", "flock-sticky-hdr-title-row");
  if (title) titleRow.appendChild(_el("span", "flock-sticky-hdr-title", title));
  if (badge) titleRow.appendChild(_el("span", "flock-sticky-hdr-badge", badge));
  left.appendChild(titleRow);
  if (subtitle) left.appendChild(_el("div", "flock-sticky-hdr-sub", subtitle));

  const right = _el("div", "flock-sticky-hdr-actions");
  for (const act of actions || []) {
    if (!act) continue;
    if (act instanceof Node) {
      right.appendChild(act);
    } else if (typeof act === "object") {
      const btn = _styleBtn(_el("button", act.className || "", act.label || "Action"), act.variant || "ghost");
      if (act.id) btn.id = act.id;
      if (act.disabled) btn.disabled = true;
      if (act.title) btn.title = act.title;
      if (typeof act.onClick === "function") btn.addEventListener("click", act.onClick);
      right.appendChild(btn);
    }
  }

  hdr.appendChild(left);
  hdr.appendChild(right);
  return hdr;
}

// ─── 4. Universal Large Text / JSON Editor Modal (#106) ───────────────────────
export function openUniversalTextModal({
  title = "Large Text / JSON Editor",
  value = "",
  language = "text",
  readOnly = false,
  onApply,
  onSave,
  extraToolbarNodes = [],
  sidePanelEl = null,
} = {}) {
  if (!_hasDom()) return null;
  document.getElementById("flock-universal-text-modal")?.remove();
  _rememberFocus();

  const applyCb = typeof onApply === "function" ? onApply : (typeof onSave === "function" ? onSave : null);
  const langLower = String(language || "text").toLowerCase();

  const backdrop = _el("div", "modal-backdrop flock-utm-backdrop");
  backdrop.id = "flock-universal-text-modal";
  backdrop.style.cssText = "display:flex;align-items:center;justify-content:center;z-index:100050;background:var(--bg-backdrop);backdrop-filter:blur(6px);";

  const dialog = _el("div", "modal flock-utm-dialog");
  dialog.style.cssText = "width:920px;max-width:95vw;height:82vh;max-height:92vh;display:flex;flex-direction:column;gap:0;padding:0;overflow:hidden;border:1px solid var(--border);box-shadow:var(--shadow-lg);";

  const hdr = _el("div", "flock-utm-hdr");
  hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;padding:10px 14px;background:var(--bg-panel);border-bottom:1px solid var(--border);gap:10px;";
  const hdrLeft = _el("div", "");
  hdrLeft.style.cssText = "display:flex;align-items:center;gap:8px;min-width:0;";
  const titleEl = _el("span", "", title);
  titleEl.style.cssText = "font-weight:700;font-size:0.84rem;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;";
  const langPill = _el("span", "", langLower.toUpperCase());
  langPill.style.cssText = "font-size:0.65rem;padding:2px 7px;border-radius:4px;background:var(--accent-soft);color:var(--accent-text);font-family:monospace;border:1px solid var(--accent-border);flex-shrink:0;";
  const jsonStatusPill = _el("span", "", "");
  jsonStatusPill.style.cssText = "font-size:0.66rem;padding:2px 7px;border-radius:4px;font-family:monospace;display:none;flex-shrink:0;";
  const titleIco = createSvgIcon("edit", { size: 14 });
  if (titleIco) hdrLeft.appendChild(titleIco);
  hdrLeft.appendChild(titleEl);
  hdrLeft.appendChild(langPill);
  hdrLeft.appendChild(jsonStatusPill);

  const closeBtn = _el("button", "pnl-btn modal-close-btn", "×");
  closeBtn.type = "button";
  closeBtn.style.cssText = "font-size:1rem;padding:2px 8px;line-height:1;";
  hdr.appendChild(hdrLeft);
  hdr.appendChild(closeBtn);

  const toolbar = _el("div", "editor-toolbar");
  toolbar.style.cssText = "display:flex;align-items:center;justify-content:space-between;padding:6px 14px;background:var(--bg-subtle);border-bottom:1px solid var(--border);gap:8px;flex-wrap:wrap;";
  const tbLeft = _el("div", "");
  tbLeft.style.cssText = "display:flex;align-items:center;gap:6px;flex-wrap:wrap;";

  for (const extraNode of extraToolbarNodes || []) {
    if (extraNode) tbLeft.appendChild(extraNode);
  }

  let fmtBtn = null;
  let minBtn = null;
  if (!readOnly && langLower === "json") {
    fmtBtn = _styleBtn(_el("button", "", "Format JSON"), "ghost");
    _setIconBtnLabel(fmtBtn, "sparkles", "Format JSON");
    fmtBtn.id = "utm-format-json";
    minBtn = _styleBtn(_el("button", "", "Minify"), "ghost");
    minBtn.id = "utm-minify-json";
    tbLeft.appendChild(fmtBtn);
    tbLeft.appendChild(minBtn);
  }

  const copyBtn = _styleBtn(_el("button", "", "Copy"), "ghost");
  _setIconBtnLabel(copyBtn, "copy", "Copy");
  copyBtn.id = "utm-copy-btn";
  const wrapBtn = _styleBtn(_el("button", "", "Wrap: ON"), "ghost");
  wrapBtn.id = "utm-wrap-btn";
  tbLeft.appendChild(copyBtn);
  tbLeft.appendChild(wrapBtn);

  const statsEl = _el("span", "", "Lines: 1 | Chars: 0");
  statsEl.id = "utm-stats";
  statsEl.style.cssText = "font-size:0.7rem;color:var(--muted);font-family:monospace;";
  toolbar.appendChild(tbLeft);
  toolbar.appendChild(statsEl);

  const errBanner = _el("div", "flock-dialog-error");
  errBanner.style.cssText = "display:none;margin:0;border-radius:0;border-left:none;border-right:none;";

  const body = _el("div", "");
  body.style.cssText = "flex:1;display:flex;min-height:0;overflow:hidden;";
  const ta = document.createElement("textarea");
  ta.id = "utm-editor-textarea";
  ta.spellcheck = false;
  ta.readOnly = Boolean(readOnly);
  ta.value = String(value ?? "");
  ta.style.cssText = "flex:1;width:100%;height:100%;resize:none;border:none;border-radius:0;background:var(--bg-code);color:var(--code-text);padding:12px 14px;font-family:'Fira Code','JetBrains Mono',monospace;font-size:0.8rem;line-height:1.5;tab-size:2;white-space:pre-wrap;outline:none;overflow:auto;";
  body.appendChild(ta);

  if (sidePanelEl) {
    body.appendChild(sidePanelEl);
  }

  const ftr = _el("div", "");
  ftr.style.cssText = "display:flex;align-items:center;justify-content:space-between;padding:8px 14px;background:var(--bg-panel);border-top:1px solid var(--border);gap:10px;";
  const hint = _el("span", "", readOnly ? "Press Esc to close" : "Tab: 2 spaces · Ctrl+Enter: Apply · Esc: Cancel");
  hint.style.cssText = "font-size:0.68rem;color:var(--muted);";
  const ftrBtns = _el("div", "");
  ftrBtns.style.cssText = "display:flex;gap:8px;";
  const cancelBtn = _styleBtn(_el("button", "modal-cancel-btn", readOnly ? "Close" : "Cancel"), "ghost");
  ftrBtns.appendChild(cancelBtn);

  let saveBtn = null;
  if (!readOnly && applyCb) {
    saveBtn = _styleBtn(_el("button", "", "Apply Changes"), "accent");
    _setIconBtnLabel(saveBtn, "save", "Apply Changes");
    saveBtn.id = "utm-save-btn";
    ftrBtns.appendChild(saveBtn);
  }
  ftr.appendChild(hint);
  ftr.appendChild(ftrBtns);

  dialog.appendChild(hdr);
  dialog.appendChild(toolbar);
  dialog.appendChild(errBanner);
  dialog.appendChild(body);
  dialog.appendChild(ftr);
  backdrop.appendChild(dialog);
  document.body.appendChild(backdrop);

  const updateMeta = () => {
    const val = ta.value || "";
    const lines = val.length === 0 ? 1 : val.split(/\r\n|\r|\n/).length;
    statsEl.textContent = `Lines: ${lines} | Chars: ${val.length}`;
    if (langLower === "json") {
      jsonStatusPill.style.display = "inline-block";
      const trimmed = val.trim();
      if (!trimmed) {
        jsonStatusPill.textContent = "JSON: EMPTY";
        jsonStatusPill.style.background = "var(--bg-subtle)";
        jsonStatusPill.style.color = "var(--muted)";
        jsonStatusPill.style.border = "1px solid var(--border)";
      } else {
        try {
          JSON.parse(val);
          jsonStatusPill.textContent = "JSON: VALID";
          jsonStatusPill.style.background = "var(--status-success-bg)";
          jsonStatusPill.style.color = "var(--status-success)";
          jsonStatusPill.style.border = "1px solid var(--status-success-border)";
        } catch (err) {
          jsonStatusPill.textContent = "JSON: INVALID";
          jsonStatusPill.style.background = "var(--status-danger-bg)";
          jsonStatusPill.style.color = "var(--status-danger)";
          jsonStatusPill.style.border = "1px solid var(--status-danger-border)";
        }
      }
    }
  };
  updateMeta();

  let wrapOn = true;
  wrapBtn.addEventListener("click", () => {
    wrapOn = !wrapOn;
    ta.style.whiteSpace = wrapOn ? "pre-wrap" : "pre";
    ta.style.overflowX = wrapOn ? "hidden" : "auto";
    wrapBtn.textContent = wrapOn ? "Wrap: ON" : "Wrap: OFF";
  });

  copyBtn.addEventListener("click", async () => {
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(ta.value);
        _setIconBtnLabel(copyBtn, "check", "Copied");
        setTimeout(() => { _setIconBtnLabel(copyBtn, "copy", "Copy"); }, 1400);
        return;
      }
    } catch {}
    uiToast("Clipboard API unavailable; press Ctrl+C / Cmd+C in editor.", "info");
  });

  if (fmtBtn) {
    fmtBtn.addEventListener("click", () => {
      try {
        const parsed = JSON.parse(ta.value);
        ta.value = JSON.stringify(parsed, null, 2);
        errBanner.style.display = "none";
        updateMeta();
      } catch (err) {
        errBanner.textContent = "Invalid JSON: " + (err?.message || String(err));
        errBanner.style.display = "block";
      }
    });
  }

  if (minBtn) {
    minBtn.addEventListener("click", () => {
      try {
        const parsed = JSON.parse(ta.value);
        ta.value = JSON.stringify(parsed);
        errBanner.style.display = "none";
        updateMeta();
      } catch (err) {
        errBanner.textContent = "Invalid JSON: " + (err?.message || String(err));
        errBanner.style.display = "block";
      }
    });
  }

  const cleanup = () => {
    document.removeEventListener("keydown", onKeyDown, true);
    if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
    _restoreFocus();
  };

  const applyAndClose = async () => {
    if (readOnly || !applyCb) {
      cleanup();
      return;
    }
    if (langLower === "json" && ta.value.trim()) {
      try {
        JSON.parse(ta.value);
      } catch (err) {
        errBanner.textContent = "Invalid JSON: " + (err?.message || String(err));
        errBanner.style.display = "block";
        return;
      }
    }
    try {
      const ok = await applyCb(ta.value);
      if (ok === false) return;
      cleanup();
    } catch (err) {
      errBanner.textContent = err?.message || String(err);
      errBanner.style.display = "block";
    }
  };

  const onKeyDown = (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      cleanup();
    } else if (!readOnly && (e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      applyAndClose();
    }
  };

  ta.addEventListener("input", () => {
    if (errBanner.style.display !== "none") errBanner.style.display = "none";
    updateMeta();
  });
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && !readOnly) {
      e.preventDefault();
      const start = ta.selectionStart || 0;
      const end = ta.selectionEnd || 0;
      ta.value = ta.value.slice(0, start) + "  " + ta.value.slice(end);
      ta.selectionStart = ta.selectionEnd = start + 2;
      updateMeta();
    }
  });

  document.addEventListener("keydown", onKeyDown, true);
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) cleanup();
  });
  closeBtn.addEventListener("click", cleanup);
  cancelBtn.addEventListener("click", cleanup);
  if (saveBtn) saveBtn.addEventListener("click", applyAndClose);

  try { ta.focus(); } catch {}
  return backdrop;
}

export function attachUniversalExpandButton(inputEl, {
  title = "Expanded Editor",
  language = "text",
  readOnly = false,
  onApply = null,
} = {}) {
  if (!_hasDom() || !inputEl) return null;
  if (inputEl.dataset && inputEl.dataset.flockExpandAttached === "true") {
    return null;
  }
  if (inputEl.dataset) inputEl.dataset.flockExpandAttached = "true";

  const btn = _el("button", "flock-expand-btn");
  const expIco = createSvgIcon("maximize-2", { size: 12 });
  if (expIco) btn.appendChild(expIco); else btn.textContent = "⤢";
  btn.type = "button";
  btn.title = `Expand ${title}`;
  btn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    const isReadOnly = Boolean(readOnly || inputEl.readOnly || inputEl.disabled);
    openUniversalTextModal({
      title,
      value: inputEl.value ?? "",
      language,
      readOnly: isReadOnly,
      onApply: (nextVal) => {
        if (!isReadOnly) {
          inputEl.value = nextVal;
          try {
            inputEl.dispatchEvent(new Event("input", { bubbles: true }));
            inputEl.dispatchEvent(new Event("change", { bubbles: true }));
          } catch {}
          if (typeof onApply === "function") return onApply(nextVal);
        }
        return true;
      },
    });
  });

  const parent = inputEl.parentNode;
  if (parent) {
    const labelAncestor = typeof inputEl.closest === "function" ? inputEl.closest("label") : null;
    if (labelAncestor && labelAncestor.contains(inputEl)) {
      labelAncestor.style.position = labelAncestor.style.position || "relative";
    }
    const wrap = _el("div", "flock-expand-wrap");
    if (
      String(inputEl.tagName || "").toUpperCase() === "TEXTAREA" &&
      (Boolean(inputEl.style?.flex) ||
        Boolean(inputEl.style?.flexGrow) ||
        inputEl.dataset?.expandFlex === "1")
    ) {
      wrap.style.flex = "1 1 auto";
      wrap.style.minHeight = "0";
      wrap.style.height = "100%";
    }
    parent.insertBefore(wrap, inputEl);
    wrap.appendChild(inputEl);
    wrap.appendChild(btn);
  }
  return btn;
}

// ─── 5. Pure-DOM Safe Chat Markdown Renderer (#114) ──────────────────────────
function _validateSafeHttpUrl(rawUrl) {
  const s = String(rawUrl || "").trim();
  if (!s) return null;
  try {
    const u = new URL(s);
    if (u.protocol === "https:" || u.protocol === "http:") {
      return u.href;
    }
  } catch {}
  return null;
}

function _buildMentionSpan(tokenText, {
  currentPrincipalId = "",
  currentDisplayName = "",
  roomType = "",
  roomMentions = null,
} = {}) {
  const handle = String(tokenText || "").slice(1).toLowerCase();
  const isSanctuary = String(roomType || "").toLowerCase() === "sanctuary";
  const serverMentions = Array.isArray(roomMentions)
    ? roomMentions.map((x) => String(x || "").toLowerCase())
    : null;

  if (handle === "all") {
    const allowedAll = !isSanctuary && serverMentions !== null && serverMentions.includes("all");
    if (!allowedAll) {
      return document.createTextNode(tokenText);
    }
    return _el("span", "chat-mention-pill chat-mention-broadcast", tokenText);
  }
  if (handle === "here") {
    const allowedHere = !isSanctuary && (serverMentions === null || serverMentions.includes("here"));
    if (!allowedHere) {
      return document.createTextNode(tokenText);
    }
    return _el("span", "chat-mention-pill chat-mention-broadcast", tokenText);
  }

  const pid = String(currentPrincipalId || "").trim().toLowerCase();
  const dname = String(currentDisplayName || "").trim().toLowerCase();
  const compact = dname.replace(/\s+/g, "");
  const isSelf = Boolean((pid && handle === pid) || (dname && handle === dname) || (compact && handle === compact));
  const pill = _el("span", isSelf ? "chat-mention-pill chat-mention-self" : "chat-mention-pill", tokenText);
  return pill;
}

function _appendFormattedInlineSegment(targetEl, text, opts, depth = 0) {
  if (!text) return;
  if (depth > 5) {
    targetEl.appendChild(document.createTextNode(text));
    return;
  }

  // Order carefully: inline code > markdown links > bold > strike > italic > bare http(s) URL > @mentions
  const tokenRe = /`([^`\n]+)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*(?!\s)([^*\n]+?)(?<!\s)\*\*|~~(?!\s)([^~\n]+?)(?<!\s)~~|(?<![A-Za-z0-9\\])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![A-Za-z0-9])|(?<![A-Za-z0-9_])_(?!\s)([^_\n]+?)(?<!\s)_(?![A-Za-z0-9_])|(https?:\/\/[^\s<>()]+[^\s<>().,;!?'"\]])|(^|[^A-Za-z0-9_.-])(@[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*)/g;

  let lastIdx = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIdx) {
      targetEl.appendChild(document.createTextNode(text.slice(lastIdx, match.index)));
    }

    if (match[1] !== undefined) {
      // Inline code — completely literal, zero nesting
      const codeEl = _el("code", "chat-inline-code", match[1]);
      targetEl.appendChild(codeEl);
    } else if (match[2] !== undefined && match[3] !== undefined) {
      // Markdown link [label](url)
      const safeHref = _validateSafeHttpUrl(match[3]);
      if (safeHref) {
        const a = document.createElement("a");
        a.className = "chat-md-link";
        a.href = safeHref;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = match[2];
        targetEl.appendChild(a);
      } else {
        targetEl.appendChild(document.createTextNode(match[0]));
      }
    } else if (match[4] !== undefined) {
      // **bold**
      const strong = document.createElement("strong");
      _appendFormattedInlineSegment(strong, match[4], opts, depth + 1);
      targetEl.appendChild(strong);
    } else if (match[5] !== undefined) {
      // ~~strike~~
      const del = document.createElement("del");
      _appendFormattedInlineSegment(del, match[5], opts, depth + 1);
      targetEl.appendChild(del);
    } else if (match[6] !== undefined || match[7] !== undefined) {
      // *italic* or word-safe _italic_
      const em = document.createElement("em");
      _appendFormattedInlineSegment(em, match[6] !== undefined ? match[6] : match[7], opts, depth + 1);
      targetEl.appendChild(em);
    } else if (match[8] !== undefined) {
      // Bare https:// or http:// URL
      const safeHref = _validateSafeHttpUrl(match[8]);
      if (safeHref) {
        const a = document.createElement("a");
        a.className = "chat-md-link";
        a.href = safeHref;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = match[8];
        targetEl.appendChild(a);
      } else {
        targetEl.appendChild(document.createTextNode(match[0]));
      }
    } else if (match[10] !== undefined) {
      // @mention
      if (match[9]) targetEl.appendChild(document.createTextNode(match[9]));
      targetEl.appendChild(_buildMentionSpan(match[10], opts));
    }
    lastIdx = tokenRe.lastIndex;
  }

  if (lastIdx < text.length) {
    targetEl.appendChild(document.createTextNode(text.slice(lastIdx)));
  }
}

function _buildCodeBlockElement(lang, codeText, onCopy) {
  const cleanLang = String(lang || "code").toUpperCase();
  const cleanCode = String(codeText || "").replace(/^\n+|\n+$/g, "");
  const wrap = _el("div", "chat-code-block");
  const hdr = _el("div", "chat-code-hdr");
  const lbl = _el("span", "chat-code-lang", cleanLang);
  const copyBtn = _el("button", "chat-code-copy-btn", "Copy");
  copyBtn.type = "button";
  copyBtn.addEventListener("click", async () => {
    if (typeof onCopy === "function") {
      try { await onCopy(cleanCode, copyBtn); } catch {}
      return;
    }
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(cleanCode);
        copyBtn.textContent = "Copied!";
        setTimeout(() => { copyBtn.textContent = "Copy"; }, 1400);
      }
    } catch {}
  });
  hdr.appendChild(lbl);
  hdr.appendChild(copyBtn);

  const pre = _el("pre", "chat-code-pre", cleanCode);
  wrap.appendChild(hdr);
  wrap.appendChild(pre);
  return wrap;
}

function _splitPipeTableRow(line) {
  const trimmed = String(line || "").trim();
  if (!trimmed || !trimmed.includes("|")) return null;
  const parts = [];
  let cur = "";
  let inCodeTicks = 0;
  let sawSeparator = false;
  let endedWithSeparator = false;

  for (let idx = 0; idx < trimmed.length; idx++) {
    const ch = trimmed[idx];
    if (ch === "`") {
      let tickCount = 1;
      while (idx + tickCount < trimmed.length && trimmed[idx + tickCount] === "`") {
        tickCount++;
      }
      const tickStr = trimmed.slice(idx, idx + tickCount);
      if (inCodeTicks === 0) {
        if (trimmed.indexOf(tickStr, idx + tickCount) !== -1) {
          inCodeTicks = tickCount;
        }
      } else if (tickCount === inCodeTicks) {
        inCodeTicks = 0;
      }
      cur += tickStr;
      idx += tickCount - 1;
      endedWithSeparator = false;
      continue;
    }

    if (inCodeTicks === 0 && ch === "\\" && idx + 1 < trimmed.length) {
      const nextCh = trimmed[idx + 1];
      if (nextCh === "|") {
        cur += "|";
        idx++;
        endedWithSeparator = false;
        continue;
      }
      if (nextCh === "\\") {
        cur += "\\\\";
        idx++;
        endedWithSeparator = false;
        continue;
      }
    }

    if (inCodeTicks === 0 && ch === "|") {
      parts.push(cur);
      cur = "";
      sawSeparator = true;
      endedWithSeparator = idx === trimmed.length - 1;
      continue;
    }

    cur += ch;
    endedWithSeparator = false;
  }

  if (!sawSeparator) return null;
  parts.push(cur);
  if (trimmed.startsWith("|")) parts.shift();
  if (endedWithSeparator && parts.length > 0) parts.pop();
  return parts.map((cell) => cell.trim());
}

function _parseTableDelimiterRow(line) {
  const cells = _splitPipeTableRow(line);
  if (!cells || cells.length === 0) return null;
  const aligns = [];
  for (const cell of cells) {
    if (!/^:?-{1,}:?$/.test(cell)) return null;
    const left = cell.startsWith(":");
    const right = cell.endsWith(":");
    aligns.push(left && right ? "center" : right ? "right" : left ? "left" : "");
  }
  return aligns;
}

function _isPipeTableStart(lines, idx) {
  if (idx + 1 >= lines.length) return false;
  const headerCells = _splitPipeTableRow(lines[idx]);
  if (!headerCells || headerCells.length === 0) return false;
  const delimAligns = _parseTableDelimiterRow(lines[idx + 1]);
  return Boolean(delimAligns && delimAligns.length === headerCells.length);
}

function _appendTableCellContent(tagName, text, align, opts) {
  const cellEl = document.createElement(tagName);
  if (align === "left" || align === "center" || align === "right") {
    cellEl.className = `md-align-${align}`;
  }
  _appendFormattedInlineSegment(cellEl, text, opts);
  return cellEl;
}

function _renderMarkdownProseInto(containerEl, proseText, opts) {
  const normalized = String(proseText || "").replace(/\r\n?/g, "\n");
  const lines = normalized.split("\n");
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Skip leading blank lines between blocks gently
    if (line.trim() === "") {
      i++;
      continue;
    }

    // Horizontal rule
    if (/^\s*(?:---+|\*\*\*+|___+)\s*$/.test(line)) {
      const hr = _el("hr", "chat-md-hr");
      containerEl.appendChild(hr);
      i++;
      continue;
    }

    // ATX heading (# .. ####)
    const hMatch = line.match(/^\s*(#{1,4})\s+(.+?)\s*$/);
    if (hMatch) {
      const lvl = hMatch[1].length;
      const hEl = _el("div", `chat-md-block chat-md-h chat-md-h${lvl}`);
      _appendFormattedInlineSegment(hEl, hMatch[2], opts);
      containerEl.appendChild(hEl);
      i++;
      continue;
    }

    // Blockquote (> ...)
    if (/^\s*>\s?/.test(line)) {
      const quoteEl = _el("blockquote", "chat-md-block chat-md-quote");
      const qLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        qLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      qLines.forEach((ql, qIdx) => {
        if (qIdx > 0) quoteEl.appendChild(document.createElement("br"));
        _appendFormattedInlineSegment(quoteEl, ql, opts);
      });
      containerEl.appendChild(quoteEl);
      continue;
    }

    // Unordered list (- item / * item)
    if (/^\s*[-*]\s+/.test(line)) {
      const ul = _el("ul", "chat-md-block chat-md-list");
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        const li = document.createElement("li");
        _appendFormattedInlineSegment(li, lines[i].replace(/^\s*[-*]\s+/, ""), opts);
        ul.appendChild(li);
        i++;
      }
      containerEl.appendChild(ul);
      continue;
    }

    // Ordered list (1. item)
    if (/^\s*\d+\.\s+/.test(line)) {
      const ol = _el("ol", "chat-md-block chat-md-list");
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const li = document.createElement("li");
        _appendFormattedInlineSegment(li, lines[i].replace(/^\s*\d+\.\s+/, ""), opts);
        ol.appendChild(li);
        i++;
      }
      containerEl.appendChild(ol);
      continue;
    }

    // GFM pipe table
    if (_isPipeTableStart(lines, i)) {
      const headerCells = _splitPipeTableRow(lines[i]) || [];
      const aligns = _parseTableDelimiterRow(lines[i + 1]) || [];
      i += 2;

      const wrap = _el("div", "chat-md-block md-table-wrap");
      const table = _el("table", "md-table");
      const thead = document.createElement("thead");
      const headTr = document.createElement("tr");
      for (let c = 0; c < headerCells.length; c++) {
        headTr.appendChild(_appendTableCellContent("th", headerCells[c], aligns[c] || "", opts));
      }
      thead.appendChild(headTr);
      table.appendChild(thead);

      const tbody = document.createElement("tbody");
      while (i < lines.length) {
        const rowLine = lines[i];
        if (rowLine.trim() === "") break;
        if (
          /^\s*(?:---+|\*\*\*+|___+)\s*$/.test(rowLine)
          || /^\s*(#{1,4})\s+/.test(rowLine)
          || /^\s*>\s?/.test(rowLine)
          || /^\s*[-*]\s+/.test(rowLine)
          || /^\s*\d+\.\s+/.test(rowLine)
        ) {
          break;
        }
        const rowCells = _splitPipeTableRow(rowLine);
        if (!rowCells) break;
        const bodyTr = document.createElement("tr");
        for (let c = 0; c < headerCells.length; c++) {
          bodyTr.appendChild(_appendTableCellContent("td", rowCells[c] || "", aligns[c] || "", opts));
        }
        tbody.appendChild(bodyTr);
        i++;
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      containerEl.appendChild(wrap);
      continue;
    }

    // Paragraph (consecutive non-block lines joined with <br>)
    const pEl = _el("div", "chat-md-block chat-md-p");
    const pLines = [];
    while (
      i < lines.length
      && lines[i].trim() !== ""
      && !/^\s*(?:---+|\*\*\*+|___+)\s*$/.test(lines[i])
      && !/^\s*(#{1,4})\s+/.test(lines[i])
      && !/^\s*>\s?/.test(lines[i])
      && !/^\s*[-*]\s+/.test(lines[i])
      && !/^\s*\d+\.\s+/.test(lines[i])
      && !_isPipeTableStart(lines, i)
    ) {
      pLines.push(lines[i]);
      i++;
    }
    pLines.forEach((pl, pIdx) => {
      if (pIdx > 0) pEl.appendChild(document.createElement("br"));
      _appendFormattedInlineSegment(pEl, pl, opts);
    });
    containerEl.appendChild(pEl);
  }
}

export function renderChatMarkdownToFragment(rawText, options = {}) {
  const frag = document.createDocumentFragment();
  const src = String(rawText || "");
  if (!src) return frag;

  // Split out both multi-line ```lang\n...``` and single-line ```...``` blocks cleanly
  const fenceRe = /```([a-zA-Z0-9_+-]*)[ \t]*\r?\n([\s\S]*?)```|```([^\n`]+)```/g;
  let lastIdx = 0;
  let match;

  while ((match = fenceRe.exec(src)) !== null) {
    if (match.index > lastIdx) {
      _renderMarkdownProseInto(frag, src.slice(lastIdx, match.index), options);
    }
    if (match[2] !== undefined) {
      frag.appendChild(_buildCodeBlockElement(match[1] || "code", match[2], options.onCopy));
    } else if (match[3] !== undefined) {
      frag.appendChild(_buildCodeBlockElement("code", match[3], options.onCopy));
    }
    lastIdx = fenceRe.lastIndex;
  }

  if (lastIdx < src.length) {
    _renderMarkdownProseInto(frag, src.slice(lastIdx), options);
  }
  return frag;
}

export function isPackNodeSealed(node) {
  return Boolean(
    node &&
      node.pack_seal &&
      typeof node.pack_seal === "object" &&
      Object.keys(node.pack_seal).length > 0
  );
}

export function createPackSealBadgeEl(packSeal, isTampered = false) {
  const hasSeal = Boolean(
    packSeal && typeof packSeal === "object" && Object.keys(packSeal).length > 0
  );
  if (!isTampered && !hasSeal) {
    return null;
  }
  const badge = document.createElement("span");
  badge.className = isTampered
    ? "status-pill pack-seal-badge pack-tampered"
    : "status-pill pack-seal-badge";
  const packId = hasSeal && packSeal.pack_id ? String(packSeal.pack_id) : "";
  const packVersion =
    hasSeal && packSeal.pack_version ? ` v${String(packSeal.pack_version)}` : "";
  const publisher =
    hasSeal && packSeal.publisher_id ? String(packSeal.publisher_id) : "Verified Publisher";
  const suite =
    hasSeal && packSeal.suite_id ? String(packSeal.suite_id) : "CNSA 2.0 ML-DSA-87";

  badge.dataset.packStatus = isTampered ? "tampered" : "verified";
  if (packId) {
    badge.dataset.packId = packId;
  }
  badge.style.display = "inline-flex";
  badge.style.alignItems = "center";
  badge.style.gap = "4px";
  badge.style.fontSize = "0.72rem";
  badge.style.fontWeight = "600";

  if (isTampered) {
    badge.style.borderColor = "var(--status-danger-border)";
    badge.style.color = "var(--status-danger)";
    badge.style.background = "var(--status-danger-bg)";
    badge.textContent = packId ? `Tampered: ${packId}` : "Pack Tampered";
    badge.title =
      `[1005] Cryptographic integrity verification failed${packId ? ` for ${packId}${packVersion}` : ""}. Execution and edits are blocked.`;
  } else {
    badge.style.borderColor = "var(--status-info-border)";
    badge.style.color = "var(--status-info)";
    badge.style.background = "var(--status-info-bg)";
    badge.textContent = packId ? `Sealed (${packId})` : "Sealed Pack";
    badge.title =
      `Sealed commercial pack${packId ? ` ${packId}${packVersion}` : ""} · Publisher: ${publisher} · Suite: ${suite} · Read-only protected`;
  }
  return badge;
}

const _EXTERNAL_ID_KEY_RE = /^[a-z0-9_.-]{1,40}$/;
const _EXTERNAL_ID_PRESETS = ["slack", "teams", "github", "steam", "eos", "handle", "jira", "pagerduty"];

/** Returns true whenever Schnorr/nsec controls in My Profile must stay strictly hidden. */
export function shouldHideSchnorrProfileControls(client) {
  if (!client || typeof client !== "object") return false;
  return Boolean(
    client.authMode === "oidc" ||
    String(client.serverAuthMode || "").trim().toLowerCase() === "oidc" ||
    client.disableLegacySchnorr === true
  );
}

/** Extracts normalized KV rows from metadata.external_ids (falling back to non-empty metadata.platforms without duplication). */
export function extractExternalIdRows(meta) {
  const m = (meta && typeof meta === "object" && !Array.isArray(meta)) ? meta : {};
  const externalIdsObj = (m.external_ids && typeof m.external_ids === "object" && !Array.isArray(m.external_ids))
    ? m.external_ids
    : {};
  const platformsObj = (m.platforms && typeof m.platforms === "object" && !Array.isArray(m.platforms))
    ? m.platforms
    : {};
  const rows = [];
  const seen = new Set();
  for (const [k, v] of Object.entries(externalIdsObj)) {
    const ck = String(k || "").trim().toLowerCase();
    if (!ck || seen.has(ck)) continue;
    seen.add(ck);
    rows.push({ key: ck, value: String(v ?? "") });
  }
  for (const [k, v] of Object.entries(platformsObj)) {
    const ck = String(k || "").trim().toLowerCase();
    const sv = String(v ?? "").trim();
    if (!ck || !sv || seen.has(ck)) continue;
    if (ck === "epic" && seen.has("eos") && String(externalIdsObj.eos ?? platformsObj.eos ?? "").trim() === sv) continue;
    seen.add(ck);
    rows.push({ key: ck, value: sv });
  }
  return rows;
}

/** Validates editable KV rows and produces structured `{ external_ids, platforms }` payloads. */
export function buildExternalIdsPayload(rows, existingPlatforms = {}) {
  const external_ids = {};
  const list = Array.isArray(rows) ? rows : [];
  for (const row of list) {
    const ck = String(row?.key || "").trim().toLowerCase();
    const cv = String(row?.value || "").trim();
    if (!ck && !cv) continue;
    if (!ck) throw new Error("External ID key is required when a value is set.");
    if (!_EXTERNAL_ID_KEY_RE.test(ck)) {
      throw new Error(`Invalid external ID key '${ck}' (use lowercase letters, digits, _, ., -).`);
    }
    if (!cv) continue;
    external_ids[ck] = cv;
  }
  const platforms = (existingPlatforms && typeof existingPlatforms === "object" && !Array.isArray(existingPlatforms))
    ? { ...existingPlatforms }
    : {};
  for (const gk of ["steam", "handle", "eos", "epic"]) {
    if (Object.prototype.hasOwnProperty.call(external_ids, gk)) platforms[gk] = external_ids[gk];
    else delete platforms[gk];
  }
  if (external_ids.eos && !external_ids.epic) platforms.epic = external_ids.eos;
  return { external_ids, platforms };
}

/** Renders the pure-DOM key-value External Identifiers section inside `#ident-modal`. */
export function renderProfileExternalIdsSlot(slotEl, rows, { isAdmin = false, notifyChange = null } = {}) {
  if (!slotEl) return;
  const list = Array.isArray(rows) ? rows : [];
  const box = _el("div");
  box.style.cssText = "padding:9px 10px;background:var(--bg-subtle);border:1px solid var(--border);border-radius:7px;display:flex;flex-direction:column;gap:7px;";

  const hdr = _el("div");
  hdr.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:6px;";
  const titleText = isAdmin ? "External Identifiers" : "External Identifiers (Admin-managed)";
  const titleEl = _el("span", "", titleText);
  titleEl.style.cssText = "font-size:0.75rem;font-weight:600;color:var(--text);";
  hdr.appendChild(titleEl);

  if (isAdmin) {
    const addBtn = _el("button", "btn btn-sm btn-ghost", "+ Add ID");
    addBtn.type = "button";
    addBtn.id = "ident-ext-add-btn";
    addBtn.style.cssText = "padding:2px 8px;font-size:0.7rem;white-space:nowrap;";
    addBtn.addEventListener("click", () => {
      list.push({ key: "", value: "" });
      renderProfileExternalIdsSlot(slotEl, list, { isAdmin, notifyChange });
      if (typeof notifyChange === "function") notifyChange(list);
    });
    hdr.appendChild(addBtn);
  }
  box.appendChild(hdr);

  if (!isAdmin) {
    const nonEmpty = list.filter((r) => String(r?.key || "").trim() && String(r?.value || "").trim());
    if (!nonEmpty.length) {
      const empty = _el("div", "", "No external identifiers linked.");
      empty.style.cssText = "font-size:0.74rem;color:var(--muted);";
      box.appendChild(empty);
    } else {
      const chipsWrap = _el("div");
      chipsWrap.style.cssText = "display:flex;flex-wrap:wrap;gap:6px;";
      for (const item of nonEmpty) {
        const chip = _el("span", "tag-pill ident-ext-chip");
        chip.style.cssText = "font-family:monospace;font-size:0.72rem;display:inline-flex;align-items:center;gap:4px;";
        chip.textContent = `${String(item.key).trim().toLowerCase()}: ${String(item.value).trim()}`;
        chipsWrap.appendChild(chip);
      }
      box.appendChild(chipsWrap);
    }
    slotEl.replaceChildren(box);
    return;
  }

  const dl = document.createElement("datalist");
  dl.id = "ident-ext-key-presets";
  for (const preset of _EXTERNAL_ID_PRESETS) {
    const opt = document.createElement("option");
    opt.value = preset;
    dl.appendChild(opt);
  }
  box.appendChild(dl);

  if (!list.length) {
    const empty = _el("div", "", "No external identifiers linked. Click + Add ID (e.g. slack, teams, github, steam, eos).");
    empty.style.cssText = "font-size:0.73rem;color:var(--muted);";
    box.appendChild(empty);
  } else {
    list.forEach((row, idx) => {
      const rEl = _el("div", "ident-ext-id-row");
      rEl.style.cssText = "display:grid;grid-template-columns:120px minmax(0,1fr) auto;gap:6px;align-items:center;";
      const kInp = document.createElement("input");
      kInp.type = "text";
      kInp.className = "ident-ext-key";
      kInp.setAttribute("list", "ident-ext-key-presets");
      kInp.placeholder = "provider (slack)";
      kInp.value = String(row?.key || "");
      kInp.style.cssText = "width:100%;box-sizing:border-box;font-family:monospace;font-size:0.74rem;padding:5px 7px;";
      kInp.addEventListener("input", () => {
        row.key = kInp.value;
        if (typeof notifyChange === "function") notifyChange(list);
      });
      const vInp = document.createElement("input");
      vInp.type = "text";
      vInp.className = "ident-ext-val";
      vInp.placeholder = "external user ID or handle";
      vInp.value = String(row?.value || "");
      vInp.style.cssText = "width:100%;box-sizing:border-box;font-family:monospace;font-size:0.74rem;padding:5px 7px;";
      vInp.addEventListener("input", () => {
        row.value = vInp.value;
        if (typeof notifyChange === "function") notifyChange(list);
      });
      const rmBtn = _el("button", "btn btn-sm btn-ghost ident-ext-del", "×");
      rmBtn.type = "button";
      rmBtn.setAttribute("aria-label", `Remove external ID ${row?.key || idx + 1}`);
      rmBtn.style.cssText = "padding:3px 7px;color:var(--status-danger);";
      rmBtn.addEventListener("click", () => {
        list.splice(idx, 1);
        renderProfileExternalIdsSlot(slotEl, list, { isAdmin, notifyChange });
        if (typeof notifyChange === "function") notifyChange(list);
      });
      rEl.appendChild(kInp);
      rEl.appendChild(vInp);
      rEl.appendChild(rmBtn);
      box.appendChild(rEl);
    });
  }
  slotEl.replaceChildren(box);
}
