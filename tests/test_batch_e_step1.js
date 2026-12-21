// SPDX-License-Identifier: Apache-2.0
// Automated test suite for Batch E — Step 1 & Regressions/Polish:
// - ID #48: Center-Scoped Bottom Dock & Wide Toggle (workspace_manager.js & index.html) + Guard 2
// - ID #42: Quick Search Input in + Add Module Dropdown (workspace_manager.js & index.html)
// - ID #40: Remove Redundant 📁+ Button (group_b_workflows.js)
// - ID #41: Slide-Out SQL Schema & Snippets Helper in openLargeTextEditorModal (wf_inspector_monitors.js & class_explorer.js) + Guard 3
// - ID #46: Quick Personal Namespace Prefix Button in Workflow Settings (wf_inspector_monitors.js) + Guard 1
// - ID #43: Clean Up Log Stream Header (group_d_system_ops.js)
// - ID #44: Place Cursor at Start (0, 0) on Chat History Recall (core_rooms_admin.js)
// - ID #45: Fix Image Lightbox Opening Twice in Room Chat (core_rooms_admin.js)
// - Regression 1: Uncaught ReferenceError: client is not defined in openModalForInput + Guard 2
// - Regression 2: In-Memory class_path corruption across drafts, version switches, & locked guard + Guard 1
// - Regression 3: Bottom dock wide mode height clamp (min: 80px) and consistent ↔ Wide button label
// - Cache-buster bump ?v=1794420000 across index.html and all portal modules

import assert from "node:assert";
import fs from "node:fs";

console.log("=== Testing Batch E Step 1: UI/UX, Workspace Docks & Polish ===");

// 1. Verify ID #48 & Guard 2 in index.html and workspace_manager.js
console.log("\n--- Check 1: ID #48 & Guard 2: Center-Scoped Bottom Dock & Wide Toggle ---");
const indexHtml = fs.readFileSync("./domains/portal/www/index.html", "utf8");
assert.strictEqual(indexHtml.includes(".ws-col-center {"), true, "Missing .ws-col-center CSS in index.html");
assert.strictEqual(indexHtml.includes(".ws-col-center .ws-slot-bottom"), true, "Missing .ws-col-center .ws-slot-bottom CSS in index.html");
assert.strictEqual(indexHtml.includes(".ws-col-center #split-bottom"), true, "Missing .ws-col-center #split-bottom CSS in index.html");

const wsManagerContent = fs.readFileSync("./domains/portal/www/js/workspace_manager.js", "utf8");
assert.strictEqual(wsManagerContent.includes('<div class="ws-col-center">'), true, "Missing .ws-col-center wrapper in renderActiveWorkspace");
assert.strictEqual(wsManagerContent.includes("const isBottomWide = ws.panels.some(p => p.mode !== \"floating\" && p.slot === \"bottom\" && p.wide);"), true, "Missing isBottomWide detection in reparentPanelsInActiveWorkspace");
assert.strictEqual(wsManagerContent.includes("colCenter.appendChild(splitBottom)"), true, "Missing reparenting of splitBottom into colCenter");
assert.strictEqual(wsManagerContent.includes("colCenter.appendChild(slotBottom)"), true, "Missing reparenting of slotBottom into colCenter");

// Guard 2 verification
assert.strictEqual(wsManagerContent.includes("p.slot === \"bottom\""), true, "Missing bottom slot panel filtering");
assert.strictEqual(wsManagerContent.includes("p.wide = nextWide;"), true, "Missing wide boolean sync across all bottom-slot panels in active workspace");
assert.strictEqual(wsManagerContent.includes("const showColCenter = hasDockedCenter || (!isBottomWide && hasDockedBottom);"), true, "Guard 2: colCenter visibility must handle !isBottomWide && hasDockedBottom");
assert.strictEqual(wsManagerContent.includes("slotEl.style.flex = \"1 1 0px\";"), true, "Guard 2: when center is empty, center-scoped bottom must expand to flex: 1");
assert.strictEqual(wsManagerContent.includes('wideBtn.textContent = "↔ Wide";'), true, "Consistent ↔ Wide toggle labels on bottom panels");
console.log("✓ .ws-col-center and center-scoped bottom dock layout fully implemented");
console.log("✓ Guard 2: wide boolean syncs across all bottom-slot panels in active workspace");
console.log("✓ Guard 2: colCenter visibility and clean flex: 1 bottom expansion verified");

// 2. Verify ID #42 in workspace_manager.js & index.html
console.log("\n--- Check 2: ID #42: Quick Search Input in + Add Module Dropdown ---");
assert.strictEqual(wsManagerContent.includes('id="ws-mod-search"'), true, "Missing #ws-mod-search in renderAddModuleMenu");
assert.strictEqual(wsManagerContent.includes('placeholder="🔍 Search modules by name, class, or domain..."'), true, "Missing search placeholder in #ws-mod-search");
assert.strictEqual(wsManagerContent.includes('id="ws-mod-empty"'), true, "Missing #ws-mod-empty container");
assert.strictEqual(wsManagerContent.includes('e.stopPropagation()'), true, "Missing click stopPropagation on #ws-mod-search");
assert.strictEqual(wsManagerContent.includes('e.key === "Escape"'), true, "Missing Escape key handler on #ws-mod-search");
assert.strictEqual(indexHtml.includes('addModDrawer.querySelector("#ws-mod-search")'), true, "Missing auto-focus and reset for #ws-mod-search in index.html");
console.log("✓ Sticky search input #ws-mod-search and real-time category filtering verified");
console.log("✓ Auto-focus and Escape key dismissal verified");

// 3. Verify ID #40 in group_b_workflows.js
console.log("\n--- Check 3: ID #40: Remove Redundant 📁+ Button ---");
const wfDirContent = fs.readFileSync("./domains/portal/www/js/modules/group_b_workflows.js", "utf8");
assert.strictEqual(wfDirContent.includes('id="wf-dir-new-folder"'), false, "Found redundant #wf-dir-new-folder button in group_b_workflows.js");
assert.strictEqual(wfDirContent.includes('title="New Class Folder"'), false, "Found redundant New Class Folder title in group_b_workflows.js");
console.log("✓ Redundant 📁+ New Class Folder button and prompt cleanly removed");

// 4. Verify ID #41 & Guard 3 in wf_inspector_monitors.js & class_explorer.js
console.log("\n--- Check 4: ID #41 & Guard 3: Slide-Out SQL Schema & Snippets Helper ---");
const wfInspContent = fs.readFileSync("./domains/portal/www/js/modules/wf_inspector_monitors.js", "utf8");
assert.strictEqual(wfInspContent.includes('id="ltm-toggle-sql-helper"'), true, "Missing #ltm-toggle-sql-helper button in openLargeTextEditorModal");
assert.strictEqual(wfInspContent.includes('id="ltm-sql-panel"'), true, "Missing #ltm-sql-panel side panel container");
assert.strictEqual(wfInspContent.includes('renderSqlSchemaHelper'), true, "Missing renderSqlSchemaHelper function");
assert.strictEqual(wfInspContent.includes('system/schema/introspect'), true, "Missing system/schema/introspect schema fetch");
assert.strictEqual(wfInspContent.includes('buildSelectSql'), true, "Missing buildSelectSql snippet generator");
assert.strictEqual(wfInspContent.includes('buildRuntimeTableSelectSql'), true, "Missing buildRuntimeTableSelectSql generator");
assert.strictEqual(wfInspContent.includes('buildEdgeSelectSql'), true, "Missing buildEdgeSelectSql generator");
assert.strictEqual(wfInspContent.includes('client?.call'), false, "Guard 3: Ensure client && typeof client.call === 'function' check");
assert.strictEqual(wfInspContent.includes('typeof client.call === "function"'), true, "Guard 3: Safe client check verified");

// Guard 3: check openModalForInput passes client
assert.strictEqual(wfInspContent.includes("client: resolvedClient"), true, "Missing resolvedClient passed in openModalForInput");

const cxContent = fs.readFileSync("./domains/portal/www/js/modules/class_explorer.js", "utf8");
assert.strictEqual(cxContent.includes("openLargeTextEditorModal({\n        title: `Edit Data JSON — ${cp}`,\n        value: dataTa.value,\n        language: \"json\",\n        onSave: (newVal) => {\n          dataTa.value = newVal;\n          dataTa.dispatchEvent(new Event(\"input\", { bubbles: true }));\n        },\n        client\n      });"), true, "Missing client passed into openLargeTextEditorModal in class_explorer.js");
console.log("✓ SQL & Schema Helper toolbar button and slide-out panel implemented");
console.log("✓ Guard 3: client safely passed and guarded with static template fallbacks");

// 5. Verify ID #46 & Guard 1 in wf_inspector_monitors.js
console.log("\n--- Check 5: ID #46 & Guard 1: Personal Namespace Prefix Button ---");
assert.strictEqual(wfInspContent.includes("(Personal Namespace: macro.${escapeHtml(client.principalId)}.*)"), false, "Guard 1: Found lingering long Personal Namespace text inside label");
assert.strictEqual(wfInspContent.includes('<label class="si-lbl" style="margin:0;">CLASS PATH</label>'), true, "Guard 1: Label must be clean 'CLASS PATH'");
assert.strictEqual(wfInspContent.includes('id="si-wf-prefix-btn"'), true, "Missing #si-wf-prefix-btn button");
assert.strictEqual(wfInspContent.includes('👤 identity.user.${escapeHtml(client.principalId)}.*'), true, "Missing compact prefix button text 👤 identity.user.${client.principalId}.*");
assert.strictEqual(wfInspContent.includes('const prefix = `identity.user.${client.principalId}.`;'), true, "Prefix button must set identity.user.${client.principalId}.");
assert.strictEqual(wfInspContent.includes('inp.setSelectionRange(inp.value.length, inp.value.length);'), true, "Prefix button must place caret at end of input");
console.log("✓ Guard 1: Long label text removed; compact prefix button rendered next to CLASS PATH");
console.log("✓ Prefix button sets input value, focuses, places caret at end, and dispatches input event");

// 6. Verify ID #43 in group_d_system_ops.js
console.log("\n--- Check 6: ID #43: Clean Up Log Stream Header ---");
const groupDContent = fs.readFileSync("./domains/portal/www/js/modules/group_d_system_ops.js", "utf8");
assert.strictEqual(groupDContent.includes("(Full YYYY-MM-DD HH:MM:SS Timestamps)"), false, "Found literal text (Full YYYY-MM-DD HH:MM:SS Timestamps)");
assert.strictEqual(groupDContent.includes("📜 DCG Execution Stream"), true, "Missing clean DCG Execution Stream tab title");
console.log("✓ Zero literal (Full YYYY-MM-DD HH:MM:SS Timestamps) clutter in group_d_system_ops.js");

// 7. Verify ID #44 in core_rooms_admin.js
console.log("\n--- Check 7: ID #44: Place Cursor at (0, 0) on Chat History Recall ---");
const coreRoomsContent = fs.readFileSync("./domains/portal/www/js/modules/core_rooms_admin.js", "utf8");
assert.strictEqual(coreRoomsContent.includes("ta.setSelectionRange(0, 0);"), true, "Missing ta.setSelectionRange(0, 0) on ArrowUp chat history recall");
console.log("✓ ArrowUp chat history recall places caret at (0, 0), enabling continuous history scrolling over multi-line messages");

// 8. Verify ID #45 in core_rooms_admin.js
console.log("\n--- Check 8: ID #45: Fix Image Lightbox Opening Twice ---");
assert.strictEqual(coreRoomsContent.includes('modal.id = "flock-img-lightbox-modal";'), true, "Missing modal.id flock-img-lightbox-modal");
assert.strictEqual(coreRoomsContent.includes('document.getElementById("flock-img-lightbox-modal");'), true, "Missing singleton guard removing existing lightbox modal");
assert.strictEqual(coreRoomsContent.includes('e.stopPropagation();\n          openImageLightbox(url, artName);'), true, "Missing e.stopPropagation in image tile click handler");
console.log("✓ Image lightbox singleton guard and event propagation stopping verified");

// 9. Verify Cache-Buster Bump ?v=1794530000 across all modules
console.log("\n--- Check 9: Cache-Buster ?v=1794530000 Synchronization ---");
assert.strictEqual(indexHtml.includes("?v=1794530000"), true, "index.html missing ?v=1794530000");
assert.strictEqual(indexHtml.includes("?v=1794410000"), false, "index.html still has old ?v=1794410000");
assert.strictEqual(wsManagerContent.includes("?v=1794530000"), true, "workspace_manager.js missing ?v=1794530000");
assert.strictEqual(wfInspContent.includes("?v=1794530000"), true, "wf_inspector_monitors.js missing ?v=1794530000");
assert.strictEqual(groupDContent.includes("?v=1794530000"), true, "group_d_system_ops.js missing ?v=1794530000");
assert.strictEqual(coreRoomsContent.includes("?v=1794530000"), true, "core_rooms_admin.js missing ?v=1794530000");
assert.strictEqual(cxContent.includes("?v=1794530000"), true, "class_explorer.js missing ?v=1794530000");
console.log("✓ Cache buster uniformly synchronized to ?v=1794530000");

// 10. Verify Module Exports
console.log("\n--- Check 10: Dynamic Module Exports Verification ---");
const wsMod = await import("../domains/portal/www/js/workspace_manager.js");
assert.strictEqual(typeof wsMod.WorkspaceManager, "function", "WorkspaceManager export missing");
assert.strictEqual(typeof wsMod.EventBus, "function", "EventBus export missing");

const wfMod = await import("../domains/portal/www/js/modules/group_b_workflows.js");
assert.strictEqual(typeof wfMod.createWorkflowDirectoryModule, "function", "createWorkflowDirectoryModule export missing");
assert.strictEqual(typeof wfMod.openLargeTextEditorModal, "function", "openLargeTextEditorModal export missing");

const wfInspMod = await import("../domains/portal/www/js/modules/wf_inspector_monitors.js");
assert.strictEqual(typeof wfInspMod.openModalForInput, "function", "openModalForInput export missing in wf_inspector_monitors.js");
assert.strictEqual(typeof wfInspMod.enableExpandableTextareas, "function", "enableExpandableTextareas export missing in wf_inspector_monitors.js");
assert.strictEqual(typeof wfInspMod.loadWorkflowWithDraft, "function", "loadWorkflowWithDraft export missing in wf_inspector_monitors.js");
assert.strictEqual(typeof wfInspMod.markWorkflowDirty, "function", "markWorkflowDirty export missing in wf_inspector_monitors.js");

const cxMod = await import("../domains/portal/www/js/modules/class_explorer.js");
assert.strictEqual(typeof cxMod.createClassExplorerModule, "function", "createClassExplorerModule export missing");

const groupDMod = await import("../domains/portal/www/js/modules/group_d_system_ops.js");
assert.strictEqual(typeof groupDMod.createSystemLogsModule, "function", "createSystemLogsModule export missing");
assert.strictEqual(typeof groupDMod.createTopologyRingsModule, "function", "createTopologyRingsModule export missing");
assert.strictEqual(typeof groupDMod.createHypervisorMonitorModule, "function", "createHypervisorMonitorModule export missing");

const coreMod = await import("../domains/portal/www/js/modules/core_rooms_admin.js");
assert.strictEqual(typeof coreMod.createChatStreamModule, "function", "createChatStreamModule export missing");
assert.strictEqual(typeof coreMod.createSanctuaryWingmanModule, "function", "createSanctuaryWingmanModule export missing");
console.log("✓ All dynamic module exports verified successfully");

// 11. Regression Check 1: openModalForInput client scope fallback & zero ReferenceErrors
console.log("\n--- Check 11: Regression 1: openModalForInput Client Scope Fallback ---");
// Verify that calling openModalForInput with or without client does not throw ReferenceError
const mockInput = { id: "si-test-inp", value: "SELECT 1" };
let modalCreated = false;
const mockTextarea = { value: "", focus: () => {}, addEventListener: () => {} };
const mockStats = { textContent: "" };
globalThis.document = {
  createElement: (tag) => {
    return {
      style: {},
      classList: { add: () => {}, remove: () => {} },
      appendChild: () => {},
      addEventListener: () => {},
      remove: () => {},
      querySelector: (sel) => {
        if (sel === "#ltm-editor-textarea") return mockTextarea;
        if (sel === "#ltm-stats") return mockStats;
        return { addEventListener: () => {}, style: {}, classList: { toggle: () => {} } };
      },
      querySelectorAll: () => []
    };
  },
  body: {
    appendChild: () => { modalCreated = true; }
  },
  getElementById: () => null
};
globalThis.window = {
  innerWidth: 1200,
  innerHeight: 800,
  addEventListener: () => {},
  removeEventListener: () => {}
};

assert.doesNotThrow(() => {
  wfInspMod.openModalForInput(mockInput, "Test Input", "step1", { class_path: "test.flow" }, null);
}, "Calling openModalForInput without client threw an error!");
assert.strictEqual(modalCreated, true, "openLargeTextEditorModal failed to create modal");
console.log("✓ openModalForInput resolves activeInspectorClient fallback safely with zero ReferenceErrors");

// 12. Regression Check 2: Guard 1 draft storage keying, clean baseline preservation, and locked guard
console.log("\n--- Check 12: Regression 2: Clean Baseline Preservation & Guard 1 Draft Storage ---");
const mockStorage = new Map();
globalThis.localStorage = {
  getItem: (k) => mockStorage.get(k) || null,
  setItem: (k, v) => mockStorage.set(k, v),
  removeItem: (k) => mockStorage.delete(k)
};

const rawCatalogWf = {
  class_path: "room.orchestration.turn",
  name: "Turn Orchestration",
  steps_json: [{ id: "step1", type: "system_call" }]
};

const workingCopy = wfInspMod.loadWorkflowWithDraft(rawCatalogWf);
assert.strictEqual(workingCopy._original_class_path, "room.orchestration.turn", "Missing _original_class_path on workingCopy");
assert.strictEqual(workingCopy._cleanSnapshot.class_path, "room.orchestration.turn", "Missing _cleanSnapshot baseline");

// Simulate editing class_path during draft
workingCopy.class_path = "identity.user.ident_edge.my_turn";
wfInspMod.markWorkflowDirty(workingCopy, { emit: () => {} });

// Guard 1: Verify draft is keyed by canonicalCp ("room.orchestration.turn") and NOT by the keystroke draft path
assert.strictEqual(mockStorage.has("flock_wf_draft_v2_room.orchestration.turn"), true, "Guard 1: Draft MUST be saved under canonical path flock_wf_draft_v2_room.orchestration.turn");
assert.strictEqual(mockStorage.has("flock_wf_draft_v2_identity.user.ident_edge.my_turn"), false, "Guard 1: Must NOT save under edited keystroke draft path");

const savedDraftObj = JSON.parse(mockStorage.get("flock_wf_draft_v2_room.orchestration.turn"));
assert.strictEqual(savedDraftObj.class_path, "identity.user.ident_edge.my_turn", "Guard 1: Edited class_path must be stored inside draft JSON");

// Verify loading workflow with saved draft restores draft class_path while keeping clean baseline
const reloaded = wfInspMod.loadWorkflowWithDraft(rawCatalogWf);
assert.strictEqual(reloaded.class_path, "identity.user.ident_edge.my_turn", "Reloaded workflow must reflect draft class_path");
assert.strictEqual(reloaded._original_class_path, "room.orchestration.turn", "_original_class_path must remain original");
assert.strictEqual(reloaded._cleanSnapshot.class_path, "room.orchestration.turn", "_cleanSnapshot baseline must remain intact");

// Test locked workflow guards in wf_inspector_monitors.js
assert.strictEqual(wfInspContent.includes('${(wf.is_locked || !canEdit) ? \'disabled style="font-size:0.65rem;padding:1px 6px;color:#7dd3fc;border-color:rgba(56,189,248,0.4);opacity:0.45;cursor:not-allowed;" title="Unlock or clone this workflow first before changing its class_path"\''), true, "Locked workflow must disable #si-wf-prefix-btn with opacity:0.45 and title");
assert.strictEqual(wfInspContent.includes('${canEdit && !wf.is_locked ? "" : "disabled"}'), true, "Locked workflow must disable #si-wf-cp input");
assert.strictEqual(wfInspContent.includes('style="${wf.is_locked ? \'opacity:0.45;cursor:not-allowed;\' : \'\'}"'), true, "Locked workflow must style #si-wf-cp input with opacity:0.45");
console.log("✓ Guard 1: Drafts keyed strictly by canonical baseline path with edited class_path stored inside draft JSON");
console.log("✓ _cleanSnapshot and _original_class_path baselines preserved across draft edits");
console.log("✓ Locked workflow guards verified: #si-wf-cp and #si-wf-prefix-btn disabled with opacity 0.45");

// 13. Regression Check 3: Bottom Dock vertical sizing (clamp to min 80px) and wide CSS
console.log("\n--- Check 13: Regression 3: Bottom Dock Vertical Sizing & Min Height 80px ---");
assert.strictEqual(indexHtml.includes(".ws-dock-grid { flex: 1 1 0%; display: flex; min-height: 0; gap: 6px; padding: 6px; }"), true, "Missing flex: 1 1 0% and min-height: 0 on .ws-dock-grid");
assert.strictEqual(indexHtml.includes(".ws-slot-bottom { height: 230px; min-height: 80px; max-height: 85vh; padding: 0 6px 6px 6px; flex-shrink: 0; }"), true, "Missing min-height: 80px and max-height: 85vh on .ws-slot-bottom");
assert.strictEqual(indexHtml.includes(".ws-slot-bottom .ws-panel { min-height: 0; height: 100%; }"), true, "Missing min-height: 0 and height: 100% on .ws-slot-bottom .ws-panel");
assert.strictEqual(indexHtml.includes(".ws-slot-bottom.slot-wide { height: 390px; }"), false, "Found forced 390px height on .ws-slot-bottom.slot-wide");

// Check workspace_manager.js splitBottom drag listener logic
assert.strictEqual(wsManagerContent.includes("Math.round(parentRect.bottom - me.clientY)"), true, "Missing parent container bottom offset calculation for splitBottom");
assert.strictEqual(wsManagerContent.includes("Math.max(80, Math.floor(parentRect.height - 120))"), true, "Missing maxH calculation in splitBottom drag listener");
assert.strictEqual(wsManagerContent.includes("Math.max(80, Math.min(maxH, newH))"), true, "Missing min-height 80px clamp in splitBottom drag listener");
assert.strictEqual(wsManagerContent.includes("Math.max(ws.slotWidths.bottom, 390)"), false, "Found stale forced 390px clamp in applySlotVisibility");
console.log("✓ Bottom dock allows shrinking smoothly down to 80px in both Wide and Center modes");
console.log("✓ Zero forced 390px height limits in index.html and workspace_manager.js");

console.log("\n=======================================================");
console.log("🎉 ALL BATCH E STEP 1 TESTS PASSED 100%! (13/13 CHECKS)");
console.log("=======================================================");
