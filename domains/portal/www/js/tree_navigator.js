// SPDX-License-Identifier: Apache-2.0
// FlockV Unified Hierarchy Navigator (Class View <-> System Category View)
// Supports Browse Mode (selectable: false) and Tri-State Checkbox Mode (selectable: true)

import { escapeHtml } from "./crypto_edge.js?v=1796500055";
import { iconSpanHtml, hydrateSvgIcons } from "./svg_icons.js?v=1796500055";

export const SYSTEM_CATEGORIES = {
  workflows: {
    key: "workflows",
    title: "DCG Workflows & Macros",
    shortTitle: "Workflows",
    icon: "⚡",
    order: 10
  },
  ui_modules: {
    key: "ui_modules",
    title: "UI Module Catalog",
    shortTitle: "UI Modules",
    icon: "🧩",
    order: 20
  },
  reports: {
    key: "reports",
    title: "Declarative Reports",
    shortTitle: "Reports",
    icon: "📊",
    order: 25
  },
  identities: {
    key: "identities",
    title: "Identities & Personas",
    shortTitle: "Identities",
    icon: "🪪",
    order: 30
  },
  roles: {
    key: "roles",
    title: "RBAC & CBAC Roles",
    shortTitle: "Roles",
    icon: "🛡️",
    order: 40
  },
  cognitive_engines: {
    key: "cognitive_engines",
    title: "Inference Engines",
    shortTitle: "Inference Engines",
    icon: "⚡",
    order: 45
  },
  cognitive_profiles: {
    key: "cognitive_profiles",
    title: "Cognitive & Embedding Profiles",
    shortTitle: "Cognitive Profiles",
    icon: "🎛️",
    order: 50
  },
  skills: {
    key: "skills",
    title: "Global Agent Skills",
    shortTitle: "Skills",
    icon: "🧠",
    order: 60
  },
  domain_registry: {
    key: "domain_registry",
    title: "Domain Registry & Handlers",
    shortTitle: "Domains",
    icon: "🌐",
    order: 70
  },
  db_schema: {
    key: "db_schema",
    title: "PostgreSQL Tables & Columns",
    shortTitle: "DB Columns",
    icon: "🗄️",
    order: 80
  }
};

export function createTreeNavigator({
  selectable = false,
  defaultViewMode = "class", // "class" | "system"
  defaultExpanded = false,
  searchPlaceholder = "Filter hierarchy...",
  showViewToggle = true,
  showDepsButton = false,
  onResolveDeps = null,
  onSelectionChange = null,
  onItemClick = null,
  renderItemActions = null
} = {}) {
  let hostEl = null;
  let items = []; // Normalized items: { key, id, collection, classPath, label, sublabel, badge, badgeColor, statusTag, raw }
  let selectedKeys = new Set();
  let viewMode = defaultViewMode; // "class" | "system"
  let searchQuery = "";
  let collapsedNodes = new Set();
  let hasInitializedCollapse = false;
  let activeItemKey = null;
  let savedScrollTop = 0;
  let selectionLocked = false;

  function updateActiveLeafHighlight(key) {
    activeItemKey = key;
    if (!hostEl) return;
    hostEl.querySelectorAll(".tree-nav-leaf").forEach(el => {
      const isAct = el.dataset.leafKey === key;
      el.classList.toggle("active", isAct);
      el.style.background = isAct ? "var(--accent-soft)" : "transparent";
      el.style.borderColor = isAct ? "var(--accent-border)" : "transparent";
    });
  }

  function makeNode(id, label, icon = "folder", kind = "folder", meta = {}) {
    return {
      id,
      label,
      icon,
      kind,
      meta,
      children: new Map(),
      leaves: [],
      allLeafKeys: []
    };
  }

  function getPathSegments(item) {
    const cp = String(item.classPath || "").trim();
    if (!cp) return ["general"];
    const parts = cp.split(".").filter(Boolean);
    if (parts.length <= 1) return [parts[0] || "general"];
    return parts.slice(0, -1);
  }

  function buildHierarchy(filteredItems) {
    const root = makeNode("__root__", "Root", "🌳", "root");

    if (viewMode === "system") {
      // Top-level: System Categories -> Domain/Class segments -> Leaves
      const byCat = new Map();
      for (const it of filteredItems) {
        if (!byCat.has(it.collection)) byCat.set(it.collection, []);
        byCat.get(it.collection).push(it);
      }
      const sortedCats = Array.from(byCat.keys()).sort((a, b) => {
        const oa = SYSTEM_CATEGORIES[a]?.order ?? 999;
        const ob = SYSTEM_CATEGORIES[b]?.order ?? 999;
        return oa - ob || a.localeCompare(b);
      });

      for (const col of sortedCats) {
        const catMeta = SYSTEM_CATEGORIES[col] || { title: col, icon: "📦" };
        const catNodeId = `sys:${col}`;
        const catNode = makeNode(catNodeId, catMeta.title, catMeta.icon, "category", { collection: col });
        root.children.set(catNodeId, catNode);

        for (const it of byCat.get(col)) {
          const segs = getPathSegments(it);
          // For flat collections whose classPath starts with the collection prefix, skip redundant first segment
          const cleanSegs = (segs.length > 1 && segs[0] === col) ? segs.slice(1) : segs;
          let curr = catNode;
          let pathAcc = catNodeId;
          for (const seg of cleanSegs) {
            pathAcc += `.${seg}`;
            if (!curr.children.has(pathAcc)) {
              curr.children.set(pathAcc, makeNode(pathAcc, seg, "folder", "class"));
            }
            curr = curr.children.get(pathAcc);
          }
          curr.leaves.push(it);
        }
      }
    } else {
      // Class View: Domain/Class segments -> Type Category bucket (if multiple types or leaf level) -> Leaves
      for (const it of filteredItems) {
        const segs = getPathSegments(it);
        let curr = root;
        let pathAcc = "cls";
        for (const seg of segs) {
          pathAcc += `.${seg}`;
          if (!curr.children.has(pathAcc)) {
            curr.children.set(pathAcc, makeNode(pathAcc, seg, "folder", "class"));
          }
          curr = curr.children.get(pathAcc);
        }
        const catMeta = SYSTEM_CATEGORIES[it.collection] || { shortTitle: it.collection, icon: "📦" };
        const typeNodeId = `${pathAcc}#type:${it.collection}`;
        if (!curr.children.has(typeNodeId)) {
          curr.children.set(typeNodeId, makeNode(typeNodeId, catMeta.shortTitle || catMeta.title, catMeta.icon, "type_bucket", { collection: it.collection }));
        }
        curr.children.get(typeNodeId).leaves.push(it);
      }
    }

    function finalizeNode(node) {
      // Simplify single-type class nodes if desired, or keep clean type buckets
      const keys = [];
      for (const lf of node.leaves) {
        keys.push(lf.key);
      }
      for (const child of node.children.values()) {
        finalizeNode(child);
        for (const k of child.allLeafKeys) keys.push(k);
      }
      node.allLeafKeys = keys;
    }

    finalizeNode(root);
    return root;
  }

  function collectAllFolderIds(node, out = []) {
    if (node.id !== "__root__") out.push(node.id);
    for (const child of node.children.values()) {
      collectAllFolderIds(child, out);
    }
    return out;
  }

  function getTriState(leafKeys) {
    if (!leafKeys || leafKeys.length === 0) {
      return { state: "unchecked", checkedCount: 0, total: 0 };
    }
    let checkedCount = 0;
    for (const k of leafKeys) {
      if (selectedKeys.has(k)) checkedCount++;
    }
    if (checkedCount === 0) return { state: "unchecked", checkedCount: 0, total: leafKeys.length };
    if (checkedCount === leafKeys.length) return { state: "checked", checkedCount, total: leafKeys.length };
    return { state: "indeterminate", checkedCount, total: leafKeys.length };
  }

  function renderTriStateCheckbox(attrs, triState) {
    const isChecked = triState === "checked";
    const isIndet = triState === "indeterminate";
    const borderCol = (isChecked || isIndet) ? "var(--accent)" : "var(--border-strong)";
    const bgCol = isChecked ? "var(--accent)" : (isIndet ? "var(--accent-soft)" : "var(--bg-input)");
    const innerGlyph = isChecked
      ? `<span style="color:var(--accent-fg);font-size:0.65rem;font-weight:900;line-height:1;">✓</span>`
      : (isIndet ? `<span style="width:7px;height:7px;background:var(--accent);border-radius:1.5px;display:inline-block;"></span>` : "");

    return `
      <span class="flock-tri-cb" ${attrs} role="checkbox" aria-checked="${isIndet ? "mixed" : (isChecked ? "true" : "false")}" tabindex="0"
        style="width:15px;height:15px;min-width:15px;border:1.5px solid ${borderCol};background:${bgCol};border-radius:3.5px;display:inline-flex;align-items:center;justify-content:center;cursor:pointer;user-select:none;transition:all 0.1s ease;">
        ${innerGlyph}
      </span>
    `;
  }

  function render(resetScroll = false) {
    if (!hostEl) return;
    if (resetScroll) {
      savedScrollTop = 0;
    } else {
      const prevScrollEl = hostEl.querySelector(".tree-nav-scroll");
      if (prevScrollEl) savedScrollTop = prevScrollEl.scrollTop;
    }
    const q = searchQuery.trim().toLowerCase();
    const filtered = items.filter(it => {
      if (!q) return true;
      return (
        String(it.label || "").toLowerCase().includes(q) ||
        String(it.classPath || "").toLowerCase().includes(q) ||
        String(it.id || "").toLowerCase().includes(q) ||
        String(it.sublabel || "").toLowerCase().includes(q)
      );
    });

    const root = buildHierarchy(filtered);
    if (!hasInitializedCollapse && !defaultExpanded) {
      for (const fid of collectAllFolderIds(root)) {
        collapsedNodes.add(fid);
      }
      hasInitializedCollapse = true;
    }

    function renderNode(node, depth = 0) {
      const isCollapsed = !q && collapsedNodes.has(node.id);
      const tri = selectable ? getTriState(node.allLeafKeys) : null;
      const padLeft = 6 + depth * 14;

      const badgeText = selectable
        ? `${tri.checkedCount}/${tri.total}`
        : `${node.allLeafKeys.length}`;
      const badgeColor = selectable
        ? (tri.state === "checked" ? "var(--status-success)" : (tri.state === "indeterminate" ? "var(--status-warn)" : "var(--muted)"))
        : "var(--muted)";

      let childrenHtml = "";
      if (!isCollapsed) {
        const sortedFolders = Array.from(node.children.values()).sort((a, b) => {
          if (a.kind === "type_bucket" && b.kind !== "type_bucket") return 1;
          if (a.kind !== "type_bucket" && b.kind === "type_bucket") return -1;
          return a.label.localeCompare(b.label);
        });
        const folderParts = sortedFolders.map(ch => renderNode(ch, depth + 1));

        const sortedLeaves = [...node.leaves].sort((a, b) => String(a.label).localeCompare(String(b.label)));
        const leafParts = sortedLeaves.map(lf => {
          const lfChecked = selectedKeys.has(lf.key);
          const isAct = activeItemKey === lf.key;
          const leafPad = 8 + (depth + 1) * 14;
          const customActions = typeof renderItemActions === "function" ? (renderItemActions(lf) || "") : "";
          return `
            <div class="tree-nav-leaf ${isAct ? "active" : ""}" data-leaf-key="${escapeHtml(lf.key)}"
              style="display:flex;align-items:center;justify-content:space-between;gap:6px;padding:3px 8px 3px ${leafPad}px;border-radius:5px;cursor:pointer;background:${isAct ? "var(--accent-soft)" : "transparent"};border:1px solid ${isAct ? "var(--accent-border)" : "transparent"};">
              <div style="display:flex;align-items:center;gap:7px;min-width:0;flex:1;">
                ${selectable ? renderTriStateCheckbox(`data-check-leaf="${escapeHtml(lf.key)}"`, lfChecked ? "checked" : "unchecked") : ""}
                <span style="font-size:0.74rem;font-family:monospace;color:${(!selectable || lfChecked) ? "var(--text)" : "var(--muted)"};overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(lf.classPath || lf.label)}">${escapeHtml(lf.label)}</span>
                ${lf.sublabel ? `<span style="font-size:0.66rem;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(lf.sublabel)}</span>` : ""}
              </div>
              <div style="display:flex;align-items:center;gap:5px;flex-shrink:0;">
                ${lf.statusTag ? `<span style="font-size:0.62rem;font-family:monospace;padding:1px 5px;border-radius:4px;background:${lf.statusColor || "var(--status-success-bg)"};color:${lf.statusTextColor || "var(--status-success)"};">${escapeHtml(lf.statusTag)}</span>` : ""}
                ${lf.badge ? `<span class="mod-badge stub" style="font-size:0.6rem;padding:0 5px;">${escapeHtml(lf.badge)}</span>` : ""}
                ${customActions}
              </div>
            </div>
          `;
        });

        childrenHtml = `<div style="display:flex;flex-direction:column;gap:1px;">${folderParts.join("")}${leafParts.join("")}</div>`;
      }

      const isCat = node.kind === "category";
      const isTypeBucket = node.kind === "type_bucket";
      const rowBg = isCat ? "var(--bg-elevated)" : "transparent";
      const rowBorder = isCat ? "1px solid var(--border)" : "none";

      return `
        <div style="display:flex;flex-direction:column;gap:1px;${isCat ? "margin-bottom:4px;" : ""}">
          <div class="tree-nav-folder" data-folder-id="${escapeHtml(node.id)}"
            style="display:flex;align-items:center;justify-content:space-between;gap:6px;padding:${isCat ? "5px 8px" : "3px 8px"} 3px ${padLeft}px;background:${rowBg};border:${rowBorder};border-radius:5px;cursor:pointer;user-select:none;">
            <div style="display:flex;align-items:center;gap:6px;min-width:0;flex:1;">
              <span class="tree-caret" style="font-size:0.65rem;color:var(--muted);width:10px;display:inline-block;">${isCollapsed ? "▸" : "▾"}</span>
              ${selectable ? renderTriStateCheckbox(`data-check-folder="${escapeHtml(node.id)}"`, tri.state) : ""}
              <span style="display:inline-flex;align-items:center;color:var(--muted);">${node.icon === "folder" ? iconSpanHtml("folder", { size: 12 }) : node.icon}</span>
              <span style="font-size:${isCat ? "0.77rem" : "0.74rem"};font-weight:${isCat ? "700" : (isTypeBucket ? "600" : "600")};color:${isTypeBucket ? "var(--status-info)" : "var(--text)"};font-family:${node.kind === "class" ? "monospace" : "inherit"};overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(node.label)}</span>
            </div>
            <span style="font-size:0.66rem;font-family:monospace;color:${badgeColor};padding:0 5px;">${badgeText}</span>
          </div>
          ${childrenHtml}
        </div>
      `;
    }

    const topNodes = Array.from(root.children.values());
    if (viewMode === "class") {
      topNodes.sort((a, b) => a.label.localeCompare(b.label));
    }
    const treeHtml = topNodes.map(n => renderNode(n, 0)).join("");
    const totalTri = selectable ? getTriState(items.map(i => i.key)) : null;

    hostEl.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:7px;flex:1 1 auto;height:100%;min-height:0;">
        <!-- Navigator Toolbar -->
        <div style="display:flex;flex-direction:column;gap:6px;">
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
            <div style="position:relative;flex:1;min-width:140px;display:flex;align-items:center;">
              <input type="text" class="inp tree-nav-search" placeholder="${escapeHtml(searchPlaceholder)}" value="${escapeHtml(searchQuery)}"
                style="width:100%;height:26px;font-size:0.73rem;padding:2px 24px 2px 8px;" />
              ${searchQuery ? `<button type="button" class="tree-nav-search-clear" title="Clear search" style="position:absolute;right:5px;background:none;border:none;color:var(--muted);cursor:pointer;font-size:0.9rem;line-height:1;padding:0 3px;">×</button>` : ""}
            </div>
            ${showViewToggle ? `
              <div style="display:inline-flex;border:1px solid var(--border);border-radius:6px;overflow:hidden;background:var(--bg-elevated);">
                <button type="button" class="tree-view-btn" data-view="class" title="Hierarchical Class Hierarchy View"
                  style="padding:2px 8px;font-size:0.68rem;font-weight:700;border:none;cursor:pointer;background:${viewMode === "class" ? "var(--accent)" : "transparent"};color:${viewMode === "class" ? "var(--accent-fg)" : "var(--muted)"};">🌳 Class</button>
                <button type="button" class="tree-view-btn" data-view="system" title="System Category / Record Type View"
                  style="padding:2px 8px;font-size:0.68rem;font-weight:700;border:none;cursor:pointer;background:${viewMode === "system" ? "var(--accent)" : "transparent"};color:${viewMode === "system" ? "var(--accent-fg)" : "var(--muted)"};">🗂️ System</button>
              </div>
            ` : ""}
            <button type="button" class="pnl-btn tree-exp-all" title="Expand All Folders" style="display:inline-flex;align-items:center;justify-content:center;padding:2px 6px;">${iconSpanHtml("maximize-2", { size: 12 })}</button>
            <button type="button" class="pnl-btn tree-col-all" title="Collapse All Folders" style="display:inline-flex;align-items:center;justify-content:center;padding:2px 6px;">${iconSpanHtml("minimize-2", { size: 12 })}</button>
          </div>

          ${selectable ? `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;padding:4px 8px;background:var(--bg-elevated);border:1px solid var(--border);color:var(--text);border-radius:6px;flex-wrap:wrap;">
              <label style="display:inline-flex;align-items:center;gap:7px;font-size:0.72rem;font-weight:600;cursor:pointer;color:var(--text);" id="tree-nav-master-toggle">
                ${renderTriStateCheckbox(`data-check-master="1"`, totalTri.state)}
                <span>Select All ${q ? "Filtered" : "Records"}</span>
                <span class="mod-badge ${totalTri.checkedCount > 0 ? "live" : "stub"}" style="font-family:monospace;">${totalTri.checkedCount} / ${totalTri.total}</span>
              </label>
              <div style="display:flex;align-items:center;gap:5px;">
                <button type="button" class="pnl-btn tree-check-all-btn" style="font-size:0.68rem;padding:1px 6px;">☑ All</button>
                <button type="button" class="pnl-btn tree-uncheck-all-btn" style="font-size:0.68rem;padding:1px 6px;">☐ None</button>
                ${showDepsButton ? `<button type="button" class="pnl-btn tree-deps-btn" style="font-size:0.68rem;padding:1px 7px;border-color:var(--status-info-border);color:var(--status-info);" title="Auto-select sub-workflows, personas, and cognitive profiles referenced by selected workflows">🔗 + Deps</button>` : ""}
              </div>
            </div>
          ` : ""}
        </div>

        <!-- Tree Viewport -->
        <div class="tree-nav-scroll" style="flex:1 1 auto;min-height:0;overflow-y:auto;padding:4px;background:var(--bg-canvas);border:1px solid var(--border);border-radius:6px;display:flex;flex-direction:column;gap:2px;">
          ${treeHtml || `<div style="padding:14px;color:var(--muted);font-size:0.75rem;text-align:center;">No matching records in hierarchy.</div>`}
        </div>
      </div>
    `;

    const nextScrollEl = hostEl.querySelector(".tree-nav-scroll");
    hydrateSvgIcons(hostEl);
    if (nextScrollEl && savedScrollTop > 0) {
      nextScrollEl.scrollTop = savedScrollTop;
      requestAnimationFrame(() => {
        if (nextScrollEl && savedScrollTop > 0) {
          nextScrollEl.scrollTop = savedScrollTop;
        }
      });
    }

    // Build folder lookup map for fast tri-state toggle
    const folderMap = new Map();
    function indexFolders(n) {
      folderMap.set(n.id, n);
      for (const ch of n.children.values()) indexFolders(ch);
    }
    indexFolders(root);

    // Search input & clear (×)
    const sInp = hostEl.querySelector(".tree-nav-search");
    if (sInp) {
      sInp.addEventListener("input", (e) => {
        searchQuery = e.target.value;
        const pos = e.target.selectionStart;
        render(true);
        const nextInp = hostEl.querySelector(".tree-nav-search");
        if (nextInp) {
          nextInp.focus();
          nextInp.setSelectionRange(pos, pos);
        }
      });
    }
    hostEl.querySelector(".tree-nav-search-clear")?.addEventListener("click", () => {
      searchQuery = "";
      render(true);
      hostEl.querySelector(".tree-nav-search")?.focus();
    });

    // View mode buttons (Class vs System)
    hostEl.querySelectorAll(".tree-view-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        if (viewMode !== btn.dataset.view) {
          viewMode = btn.dataset.view;
          collapsedNodes.clear();
          hasInitializedCollapse = false;
          render(true);
        }
      });
    });

    // Expand / Collapse All
    hostEl.querySelector(".tree-exp-all")?.addEventListener("click", () => {
      collapsedNodes.clear();
      hasInitializedCollapse = true;
      render(false);
    });
    hostEl.querySelector(".tree-col-all")?.addEventListener("click", () => {
      for (const fid of collectAllFolderIds(root)) collapsedNodes.add(fid);
      hasInitializedCollapse = true;
      render(false);
    });

    // Master Check All / Uncheck All
    const toggleKeysList = (keysList, forceState = null) => {
      if (selectionLocked) return;
      const tri = getTriState(keysList);
      const shouldCheck = forceState !== null ? forceState : (tri.state !== "checked");
      for (const k of keysList) {
        if (shouldCheck) selectedKeys.add(k);
        else selectedKeys.delete(k);
      }
      if (typeof onSelectionChange === "function") onSelectionChange(new Set(selectedKeys));
      render(false);
    };

    hostEl.querySelector("#tree-nav-master-toggle")?.addEventListener("click", (e) => {
      e.preventDefault();
      toggleKeysList(filtered.map(i => i.key));
    });
    hostEl.querySelector(".tree-check-all-btn")?.addEventListener("click", () => {
      toggleKeysList(filtered.map(i => i.key), true);
    });
    hostEl.querySelector(".tree-uncheck-all-btn")?.addEventListener("click", () => {
      toggleKeysList(filtered.map(i => i.key), false);
    });
    hostEl.querySelector(".tree-deps-btn")?.addEventListener("click", () => {
      if (typeof onResolveDeps === "function") onResolveDeps(selectedKeys);
    });

    // Folder row click (expand/collapse vs folder checkbox cascade)
    hostEl.querySelectorAll(".tree-nav-folder").forEach(row => {
      row.addEventListener("click", (e) => {
        const fid = row.dataset.folderId;
        const cbEl = e.target.closest("[data-check-folder]");
        if (cbEl) {
          e.stopPropagation();
          const fNode = folderMap.get(fid);
          if (fNode) toggleKeysList(fNode.allLeafKeys);
          return;
        }
        if (collapsedNodes.has(fid)) collapsedNodes.delete(fid);
        else collapsedNodes.add(fid);
        render(false);
      });
    });

    // Leaf row click (checkbox toggle vs item click)
    hostEl.querySelectorAll(".tree-nav-leaf").forEach(row => {
      row.addEventListener("click", (e) => {
        if (e.target.closest(".tree-leaf-action")) return;
        const lKey = row.dataset.leafKey;
        const cbEl = e.target.closest("[data-check-leaf]");
        if (cbEl || selectable) {
          if (selectionLocked) return;
          if (selectedKeys.has(lKey)) selectedKeys.delete(lKey);
          else selectedKeys.add(lKey);
          if (typeof onSelectionChange === "function") onSelectionChange(new Set(selectedKeys));
          render(false);
          return;
        }
        updateActiveLeafHighlight(lKey);
        const found = items.find(i => i.key === lKey);
        if (found && typeof onItemClick === "function") onItemClick(found);
      });
    });
  }

  return {
    mount(el) {
      hostEl = el;
      render(true);
    },
    setItems(nextItems, nextSelectedKeys = null) {
      items = Array.isArray(nextItems) ? nextItems : [];
      if (nextSelectedKeys instanceof Set) {
        selectedKeys = new Set(nextSelectedKeys);
      }
      render(false);
    },
    getSelectedKeys() {
      return new Set(selectedKeys);
    },
    setSelectionLocked(flag) {
      selectionLocked = Boolean(flag);
      if (hostEl) hostEl.classList.toggle("tree-nav-selection-locked", selectionLocked);
    },
    setSelectedKeys(nextSet) {
      selectedKeys = new Set(nextSet);
      render(false);
    },
    setActiveKey(key) {
      updateActiveLeafHighlight(key);
    },
    getActiveKey() {
      return activeItemKey;
    },
    setViewMode(mode) {
      viewMode = mode;
      render(true);
    },
    refresh: (resetScroll = false) => render(resetScroll)
  };
}
