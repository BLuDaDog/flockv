// SPDX-License-Identifier: Apache-2.0
// Automated test suite for Batch D Step 2:
// - Class Explorer Cytoscape Graph & Full Node CRUD
// - worker_postgres subLabel cleanup in group_d_system_ops.js
// - Retests #5 & #14 (gameserver.7dtd telemetry & lifecycle)
// - Batch D Step 2 Refinements (Dynamic Filters, z-index hierarchy, Safe Upsert)
// - Semantic Edge Management & Stray Edge Cleanup (Guards 1, 2, 3)

import assert from "node:assert";
import fs from "node:fs";

console.log("=== Testing Batch D Step 2: Class Explorer & System Ops ===");

// 1. Verify group_d_system_ops.js cleanup
console.log("\n--- Check 1: worker_postgres subLabel cleanup & Edge Worker refactor ---");
const groupDContent = fs.readFileSync("./domains/portal/www/js/modules/group_d_system_ops.js", "utf8");
assert.strictEqual(groupDContent.includes("🐘"), false, "Found hardcoded elephant emoji in group_d_system_ops.js");
assert.strictEqual(groupDContent.includes('subLabel: "postgres :5432"'), true, "Missing subLabel: 'postgres :5432' in group_d_system_ops.js");
assert.strictEqual(groupDContent.includes("function subIcon(slug)"), true, "Missing subIcon helper in group_d_system_ops.js");
assert.strictEqual(groupDContent.includes("function subColor(slug)"), true, "Missing subColor helper in group_d_system_ops.js");
assert.strictEqual(groupDContent.includes('id: "sub_edge"'), false, "Found sub_edge in getExtendedVSubstrates() in group_d_system_ops.js");
assert.strictEqual(groupDContent.includes('id: "worker_edge_rooms"'), true, "Missing worker_edge_rooms in buildWorkerSatellites() in group_d_system_ops.js");
assert.strictEqual(groupDContent.includes('parentId: "sub_http"'), true, "worker_edge_rooms must have parentId: 'sub_http'");
console.log("✓ Zero hardcoded elephant emoji in group_d_system_ops.js");
console.log("✓ worker_postgres.subLabel cleanly set to 'postgres :5432'");
console.log("✓ subIcon and subColor helpers defined in group_d_system_ops.js");
console.log("✓ sub_edge removed from substrates; worker_edge_rooms tethered to sub_http");

// 2. Verify Cytoscape local vendoring
console.log("\n--- Check 2: Cytoscape vendoring & offline inclusion ---");
const cyVendorPath = "./domains/portal/www/js/vendor/cytoscape.min.js";
assert.strictEqual(fs.existsSync(cyVendorPath), true, "cytoscape.min.js not found in js/vendor/");
const cyStat = fs.statSync(cyVendorPath);
assert.strictEqual(cyStat.size > 300000, true, "cytoscape.min.js file size is unexpectedly small");
console.log(`✓ cytoscape.min.js vendored locally (${(cyStat.size / 1024).toFixed(1)} KB)`);

const indexHtml = fs.readFileSync("./domains/portal/www/index.html", "utf8");
assert.strictEqual(/<script src="\.\/js\/vendor\/cytoscape\.min\.js\?v=1794\d{6}"><\/script>/.test(indexHtml), true, "index.html missing script tag for cytoscape.min.js");
console.log("✓ index.html loads local cytoscape.min.js with version parameter");

// 3. Verify class_explorer.js exports & DOM structure
console.log("\n--- Check 3: class_explorer.js exports & structure ---");
const cxMod = await import("../domains/portal/www/js/modules/class_explorer.js");
assert.strictEqual(typeof cxMod.createClassExplorerModule, "function", "createClassExplorerModule is not exported as function");
console.log("✓ createClassExplorerModule exported successfully");

const cxContent = fs.readFileSync("./domains/portal/www/js/modules/class_explorer.js", "utf8");
assert.strictEqual(cxContent.includes('🕸️ Cytoscape Graph'), true, "Missing Cytoscape Graph tab button");
assert.strictEqual(cxContent.includes('id="cx-cy-canvas"'), true, "Missing #cx-cy-canvas container");
assert.strictEqual(cxContent.includes('id="cx-new-node"'), true, "Missing #cx-new-node button");
assert.strictEqual(cxContent.includes('cx-toggle-lock'), true, "Missing cx-toggle-lock button");
assert.strictEqual(cxContent.includes('cx-node-edit'), true, "Missing cx-node-edit button");
assert.strictEqual(cxContent.includes('cx-node-delete'), true, "Missing cx-node-delete button");
assert.strictEqual(cxContent.includes('openLargeTextEditorModal'), true, "Missing openLargeTextEditorModal integration");
assert.strictEqual(cxContent.includes('⤢ Expand JSON'), true, "Missing ⤢ Expand JSON button");

// Refinements verification
assert.strictEqual(cxContent.includes('id="cx-cy-domain"'), true, "Missing #cx-cy-domain domain selector");
assert.strictEqual(cxContent.includes('id="cx-cy-ego"'), true, "Missing #cx-cy-ego neighborhood button");
assert.strictEqual(cxContent.includes('id="cx-cy-struct-only"'), true, "Missing #cx-cy-struct-only button");
assert.strictEqual(cxContent.includes('id="cx-cy-all-kinds"'), true, "Missing #cx-cy-all-kinds button");
assert.strictEqual(cxContent.includes('data-kind-chip'), true, "Missing dynamic kind chip data attribute");
assert.strictEqual(cxContent.includes('flock_cx_cy_prefs'), true, "Missing localStorage persistence for Cytoscape preferences");
assert.strictEqual(cxContent.includes('id="cx-f-lck"'), false, "cx-f-lck checkbox must be removed from Edit Node modal");
assert.strictEqual(cxContent.includes('z-index:10000'), true, "cx-node-modal must use z-index:10000");

// Edge management verification (Guards 2 & 3)
assert.strictEqual(cxContent.includes('cx-del-edge'), true, "Missing cx-del-edge delete edge button");
assert.strictEqual(cxContent.includes('cx-add-edge'), true, "Missing cx-add-edge add edge button");
assert.strictEqual(cxContent.includes('cx-edge-modal'), true, "Missing cx-edge-modal component");
assert.strictEqual(cxContent.includes('cx-edge-toggle-src-lock'), true, "Missing cx-edge-toggle-src-lock button");
assert.strictEqual(cxContent.includes('system/class/edge_delete'), true, "Missing system/class/edge_delete call");
assert.strictEqual(cxContent.includes('system/class/edge_save'), true, "Missing system/class/edge_save call");

// Substrate container cleanup, worker reclassification & Cytoscape ancestor bridging assertions
assert.strictEqual(cxContent.includes('worker: "🔧"'), true, "Missing worker: '🔧' in KIND_ICONS");
assert.strictEqual(cxContent.includes('worker: "Workers"'), true, "Missing worker: 'Workers' in KIND_PLURALS");
assert.strictEqual(cxContent.includes('new Set(["domain", "class", "substrate", "worker"])'), true, "Structural Only filter must include worker");
assert.strictEqual(cxContent.includes('seenAncestors'), true, "Missing seenAncestors cycle protection in Cytoscape ancestor bridging");
assert.strictEqual(cxContent.includes('parts.slice(1).join(".")'), true, "Missing contextual workflow path when parent class is hidden");
assert.strictEqual(cxContent.includes('e.rel_type === "substrate_container"'), true, "Missing structural edge guard against substrate_container in refresh()");

// Check wf_inspector_monitors.js modal z-index
const wfInspContent = fs.readFileSync("./domains/portal/www/js/modules/wf_inspector_monitors.js", "utf8");
assert.strictEqual(wfInspContent.includes('z-index:100050'), true, "openLargeTextEditorModal must use z-index:100050");
console.log("✓ class_explorer.js and wf_inspector_monitors.js contain all refined UI components and edge management controls");

// 4. Verify cache buster consistency across all files
console.log("\n--- Check 4: Cache buster consistency ---");
const badRefs = [];
const scanDir = (dir) => {
  for (const item of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = `${dir}/${item.name}`;
    if (item.isDirectory()) {
      scanDir(full);
    } else if (item.name.endsWith(".js") || item.name.endsWith(".html")) {
      const src = fs.readFileSync(full, "utf8");
      if (src.includes("1794500000") || src.includes("1794420000") || src.includes("1794410000") || src.includes("1794400000") || src.includes("1794390000") || src.includes("1794380000") || src.includes("1794370000") || src.includes("1794360000") || src.includes("1794350000")) badRefs.push(full);
    }
  }
};
scanDir("./domains/portal/www");
assert.deepStrictEqual(badRefs, [], `Found stale cache-busters in: ${badRefs.join(", ")}`);
console.log("✓ All portal JS and HTML files synchronized to ?v=1794530000");

console.log("\n=== Batch D Step 2 JavaScript checks passed successfully! ===");
