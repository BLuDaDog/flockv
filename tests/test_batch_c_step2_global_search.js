// Automated test suite for Batch C Step 2: Global Search in Top Shell Header
import assert from "node:assert";
import fs from "node:fs";

console.log("=== Testing Batch C Step 2: Global Search in Top Shell Header (Tracker ID #20) ===");

// 1. Verify Placeholder in index.html (No duplicate magnifying glass)
const indexHtml = fs.readFileSync("./domains/portal/www/index.html", "utf8");
assert(!indexHtml.includes('placeholder="🔍'), "index.html placeholder must not start with duplicate magnifying glass 🔍");
assert(indexHtml.includes('placeholder="Search workflows, rooms, artifacts, identities (Ctrl+K)..."'), "Clean placeholder found in index.html");
console.log("✓ Duplicate magnifying glass in index.html verified fixed");

const mod = await import("../domains/portal/www/js/modules/core_rooms_admin.js");
assert.strictEqual(typeof mod.initGlobalShellSearch, "function", "initGlobalShellSearch must be exported");
console.log("✓ initGlobalShellSearch export verified");

// Mock DOM environment
class MockElement {
  constructor(tag = "div") {
    this.tagName = tag.toUpperCase();
    this.value = "";
    this._html = "";
    this.style = {};
    this.children = [];
    this._listeners = {};
    this.dataset = {};
    this._cachedItems = null;
  }
  get innerHTML() { return this._html; }
  set innerHTML(val) {
    this._html = val;
    this._cachedItems = null;
  }
  addEventListener(event, fn) {
    if (!this._listeners[event]) this._listeners[event] = [];
    this._listeners[event].push(fn);
  }
  removeEventListener(event, fn) {
    if (this._listeners[event]) {
      this._listeners[event] = this._listeners[event].filter(l => l !== fn);
    }
  }
  dispatchEvent(event) {
    const list = this._listeners[event.type] || [];
    for (const l of list) l(event);
  }
  focus() { this._focused = true; }
  blur() { this._focused = false; }
  select() { this._selected = true; }
  closest(sel) {
    if (sel === ".shell-search-cluster") return this._inCluster ? this : null;
    return null;
  }
  querySelector(sel) {
    return new MockElement("div");
  }
  querySelectorAll(sel) {
    if (sel === ".search-result-item") {
      if (this._cachedItems) return this._cachedItems;
      const items = [];
      const matches = this.innerHTML.match(/class="search-result-item"([^>]*)>/g) || [];
      for (const m of matches) {
        const item = new MockElement("div");
        item.className = "search-result-item";
        const idMatch = m.match(/data-id="([^"]*)"/);
        if (idMatch) item.dataset.id = idMatch[1];
        items.push(item);
      }
      this._cachedItems = items;
      return items;
    }
    return [];
  }
  scrollIntoView() {}
}

globalThis.document = {
  visibilityState: "visible",
  hasFocus: () => true,
  head: {
    appendChild: () => {}
  },
  createElement: (tag) => new MockElement(tag),
  getElementById: (id) => {
    if (id === "global-shell-search-inp") return inputEl;
    if (id === "global-shell-search-results") return resultsEl;
    return null;
  },
  addEventListener: (event, fn) => {
    if (!docListeners[event]) docListeners[event] = [];
    docListeners[event].push(fn);
  },
  removeEventListener: (event, fn) => {
    if (docListeners[event]) {
      docListeners[event] = docListeners[event].filter(l => l !== fn);
    }
  }
};

const docListeners = {};
const winListeners = {};
globalThis.window = {
  location: { hostname: "localhost" },
  addEventListener: (event, fn) => {
    if (!winListeners[event]) winListeners[event] = [];
    winListeners[event].push(fn);
  },
  removeEventListener: (event, fn) => {
    if (winListeners[event]) {
      winListeners[event] = winListeners[event].filter(l => l !== fn);
    }
  }
};

globalThis.localStorage = {
  _store: {},
  getItem(k) { return this._store[k] || null; },
  setItem(k, v) { this._store[k] = String(v); },
  removeItem(k) { delete this._store[k]; },
  clear() { this._store = {}; }
};

const inputEl = new MockElement("input");
inputEl._inCluster = true;
const resultsEl = new MockElement("div");
resultsEl._inCluster = true;

// Mock EventBus
class MockBus {
  constructor() {
    this.events = [];
    this.states = {};
    this._handlers = {};
  }
  on(ev, fn) {
    if (!this._handlers[ev]) this._handlers[ev] = [];
    this._handlers[ev].push(fn);
    return () => this.off(ev, fn);
  }
  off(ev, fn) {
    if (this._handlers[ev]) {
      this._handlers[ev] = this._handlers[ev].filter(h => h !== fn);
    }
  }
  emit(ev, payload) {
    this.events.push({ ev, payload, time: Date.now() });
    const list = this._handlers[ev] || [];
    for (const fn of list) fn(payload);
  }
  setState(k, v) {
    this.states[k] = v;
    this.emit(`state:${k}`, v);
  }
  getState(k) { return this.states[k]; }
}

// Mock WorkspaceManager
class MockWorkspaceManager {
  constructor() {
    this.activeWorkspaceId = "ws_rooms";
    this.workspaces = [
      { id: "ws_rooms", name: "💬 Rooms & Chat", panels: [{ class_path: "ui.room.chat" }] },
      { id: "ws_wf", name: "🕸️ Workflow Studio", panels: [{ class_path: "ui.workflow.dag_canvas" }] },
      { id: "ws_id", name: "👥 Identity & Roles", panels: [{ class_path: "ui.identity.directory" }] }
    ];
    this.createdPresets = [];
    this.addedPanels = [];
  }
  getActiveWorkspace() {
    return this.workspaces.find(w => w.id === this.activeWorkspaceId);
  }
  saveWorkspaces() {}
  renderAll() {}
  getWorkspaceContext() { return { activeWorkspaceId: this.activeWorkspaceId }; }
  createWorkspaceFromPreset(preset) {
    this.createdPresets.push(preset);
    const newWs = { id: `ws_${preset}`, name: preset, panels: [] };
    this.workspaces.push(newWs);
    this.activeWorkspaceId = newWs.id;
  }
  addPanelToActiveWorkspace(cp, slot) {
    this.addedPanels.push({ cp, slot });
  }
}

// Mock EdgeClient
class MockEdgeClient {
  constructor(matches) {
    this.matches = matches;
    this.calls = [];
  }
  async call(target, params) {
    this.calls.push({ target, params });
    return {
      status: "ok",
      declarative_output: this.matches
    };
  }
  unwrapResult(resp) { return resp.declarative_output; }
}

console.log("Testing Guard 1: Normalization of system.discovery.search fields...");

const sampleMatches = [
  {
    entity_type: "workflow",
    identifier: "household.list_chores",
    class_path: "household.list_chores",
    tier: "primitive",
    title: "Household Chores Lister",
    description: "Lists active household chores"
  },
  {
    entity_type: "room",
    identifier: "room_general",
    title: "General Lounge",
    description: "Public chat room"
  },
  {
    entity_type: "identity",
    identifier: "principal_alice",
    class_path: "identity.user.principal_alice",
    title: "Alice Developer",
    description: "Core maintainer"
  },
  {
    entity_type: "class",
    identifier: "flock.system.explorer",
    class_path: "flock.system.explorer",
    title: "Class Explorer Node",
    description: "Catalog class definition"
  },
  {
    entity_type: "artifact",
    identifier: "art_img_baca4ad68692",
    class_path: "artifact.room.image",
    title: "Heal.jpg",
    scope: "room:sanctuary_45a26311",
    description: "Artifact (image) in sanctuary_45a26311"
  },
  {
    entity_type: "domain",
    identifier: "dom_gameserver",
    class_path: "gameserver",
    title: "Game Server Telemetry & Bridge",
    scope: "gameserver"
  },
  {
    entity_type: "substrate",
    identifier: "sub_hypervisor",
    class_path: "substrate.hypervisor",
    title: "Hypervisor Container & Stream Substrate",
    scope: "hypervisor"
  },
  {
    entity_type: "skill",
    identifier: "skill_gameserver_7dtd_ul",
    class_path: "cognition.skill.skill_gameserver_7dtd_ul",
    title: "7 Days to Die (Undead Legacy)",
    scope: "cognition"
  }
];

const mockClient = new MockEdgeClient(sampleMatches);
const bus = new MockBus();
const wsManager = new MockWorkspaceManager();

const searchInstance = mod.initGlobalShellSearch({
  client: mockClient,
  bus,
  wsManager,
  inputEl,
  resultsEl
});

assert(searchInstance, "Controller instance returned");

// 1. Test Input Debounce & Query
inputEl.value = "house";
inputEl.dispatchEvent({ type: "input" });

// Initially in loading state
assert.strictEqual(resultsEl.style.display, "block");
assert(resultsEl.innerHTML.includes("Searching for"), "Shows loading spinner state");

// Await debounce (220ms + margin)
await new Promise(r => setTimeout(r, 260));

assert.strictEqual(mockClient.calls.length, 1, "Edge client was called once");
assert.strictEqual(mockClient.calls[0].params.query, "house", "Query was passed accurately");

// Verify Badges and Grouping in rendered HTML
assert(resultsEl.innerHTML.includes("⚡ WORKFLOW"), "Workflow badge rendered");
assert(resultsEl.innerHTML.includes("💬 ROOM"), "Room badge rendered");
assert(resultsEl.innerHTML.includes("👤 IDENTITY"), "Identity badge rendered");
assert(resultsEl.innerHTML.includes("📦 ARTIFACT"), "Artifact badge rendered");
assert(resultsEl.innerHTML.includes("🌐 DOMAIN"), "Domain badge rendered");
assert(resultsEl.innerHTML.includes("🔌 SUBSTRATE"), "Substrate badge rendered");
assert(resultsEl.innerHTML.includes("🧠 SKILL"), "Skill badge rendered");
assert(resultsEl.innerHTML.includes("🌳 CLASS"), "Class badge rendered");
console.log("✓ Guard 1 match normalization & badges verified");

// 2. Test Guard 2: Immediate & Deferred Tab Switching Navigation
console.log("Testing Guard 2 & 3: Reliable Deep Navigation & Pending Selection Across Workspace Tab Switches...");

// Click Workflow result
const workflowItem = resultsEl.querySelectorAll(".search-result-item").find(el => el.dataset.id === "household.list_chores");
assert(workflowItem, "Workflow item found in DOM");

// Starting in ws_rooms
assert.strictEqual(wsManager.activeWorkspaceId, "ws_rooms");
workflowItem.dispatchEvent({ type: "click" });

// Must have switched workspace to Workflow Studio
assert.strictEqual(wsManager.activeWorkspaceId, "ws_wf", "Switched to Workflow Studio workspace tab");
assert.strictEqual(bus.getState("pendingWorkflowSelect"), "household.list_chores", "pendingWorkflowSelect set for workflow");

// Check immediate event dispatch
const immediateWfSelect = bus.events.filter(e => e.ev === "workflow:select_by_id");
assert(immediateWfSelect.length >= 1, "Immediate workflow:select_by_id event emitted");

// Check deferred dispatch at 150ms
await new Promise(r => setTimeout(r, 180));
const deferredWfSelect = bus.events.filter(e => e.ev === "workflow:select_by_id");
assert(deferredWfSelect.length >= 2, "Deferred workflow:select_by_id event emitted after 150ms tick");

// Click Room result
const roomItem = resultsEl.querySelectorAll(".search-result-item").find(el => el.dataset.id === "room_general");
assert(roomItem, "Room item found in DOM");
roomItem.dispatchEvent({ type: "click" });

assert.strictEqual(wsManager.activeWorkspaceId, "ws_rooms", "Switched back to Rooms workspace tab");
const roomSelectEvents = bus.events.filter(e => e.ev === "state:activeRoomId");
assert(roomSelectEvents.length >= 1, "Immediate activeRoomId event emitted");
await new Promise(r => setTimeout(r, 180));
const deferredRoomEvents = bus.events.filter(e => e.ev === "state:activeRoomId");
assert(deferredRoomEvents.length >= 2, "Deferred activeRoomId event emitted after 150ms");

// Click Identity result
const identItem = resultsEl.querySelectorAll(".search-result-item").find(el => el.dataset.id === "identity.user.principal_alice");
assert(identItem, "Identity item found in DOM");
identItem.dispatchEvent({ type: "click" });

assert.strictEqual(wsManager.activeWorkspaceId, "ws_id", "Switched to Identity workspace tab");
// Must NOT overwrite activeIdentity with shallow stub!
assert(!bus.getState("activeIdentity"), "activeIdentity NOT overwritten with shallow stub");
assert.strictEqual(bus.getState("pendingIdentitySelect"), "principal_alice", "pendingIdentitySelect extracted clean principal_id");

const identSelectEvents = bus.events.filter(e => e.ev === "identity:select_by_id");
assert(identSelectEvents.length >= 1, "Immediate identity:select_by_id event emitted");
assert.strictEqual(identSelectEvents[0].payload, "principal_alice", "Emitted clean principalId payload");
await new Promise(r => setTimeout(r, 180));
const deferredIdentEvents = bus.events.filter(e => e.ev === "identity:select_by_id");
assert(deferredIdentEvents.length >= 2, "Deferred identity:select_by_id event emitted after 150ms");

// Click Room Artifact result
const artItem = resultsEl.querySelectorAll(".search-result-item").find(el => el.dataset.id === "artifact.room.image" || el.dataset.id === "art_img_baca4ad68692");
assert(artItem, "Room Artifact item found in DOM");
artItem.dispatchEvent({ type: "click" });

assert.strictEqual(wsManager.activeWorkspaceId, "ws_rooms", "Switched to Rooms workspace tab for room artifact");
assert.strictEqual(bus.getState("activeRoomId"), "sanctuary_45a26311", "activeRoomId set to sanctuary_45a26311");
assert.deepStrictEqual(bus.getState("pendingArtifactSelect"), { artifactId: "art_img_baca4ad68692", roomId: "sanctuary_45a26311" }, "pendingArtifactSelect set");

const artSelectEvents = bus.events.filter(e => e.ev === "artifact:select_by_id");
assert(artSelectEvents.length >= 1, "Immediate artifact:select_by_id event emitted");
assert.strictEqual(artSelectEvents[0].payload.artifactId, "art_img_baca4ad68692", "Payload contains artifactId");
assert.strictEqual(artSelectEvents[0].payload.roomId, "sanctuary_45a26311", "Payload contains roomId");

// Click Structural Domain result
const domItem = resultsEl.querySelectorAll(".search-result-item").find(el => el.dataset.id === "gameserver" || el.dataset.id === "dom_gameserver");
assert(domItem, "Domain item found in DOM");
domItem.dispatchEvent({ type: "click" });

assert(wsManager.createdPresets.includes("system_ops"), "Fallback preset system_ops created/switched for domain node");
assert.strictEqual(bus.getState("pendingClassSelect"), "gameserver", "pendingClassSelect set to gameserver");
const classSelectEvents = bus.events.filter(e => e.ev === "class_explorer:select");
assert(classSelectEvents.length >= 1, "class_explorer:select emitted for gameserver");

console.log("✓ Tab switching & pending selection state verified (workflows, rooms, identities, artifacts, domains)");

// 3. Test Global Shortcuts (Ctrl+K, Escape, Click Outside)
console.log("Testing Global Keyboard Shortcuts & Click Outside...");

// Global Ctrl+K
resultsEl.style.display = "none";
inputEl._focused = false;
winListeners.keydown.forEach(fn => fn({ ctrlKey: true, key: "k", preventDefault: () => {} }));
assert(inputEl._focused, "Ctrl+K focused input element");

// Global Escape
resultsEl.style.display = "block";
winListeners.keydown.forEach(fn => fn({ key: "Escape" }));
assert.strictEqual(resultsEl.style.display, "none", "Escape hid the results dropdown");

// Outside click
resultsEl.style.display = "block";
const outsideTarget = new MockElement("div");
outsideTarget._inCluster = false;
docListeners.click.forEach(fn => fn({ target: outsideTarget }));
assert.strictEqual(resultsEl.style.display, "none", "Click outside closed the results dropdown");

console.log("✓ Global keyboard shortcuts & click-outside verified");

// 4. Test Guard 1 & 3: Identity Directory Module selectIdentityById & Pending Clearance
console.log("Testing Guard 1 & 3: Identity Directory full record lookup & filter reset...");
const idMod = await import("../domains/portal/www/js/modules/group_c_identity_cognition.js");
const idBus = new MockBus();
const fullAlice = {
  principal_id: "principal_alice",
  display_name: "Alice Developer",
  role: "admin",
  type: "user",
  metadata: { avatar_icon: "👩‍💻", tagline: "Platform Admin", npubs: ["npub1alice"] }
};
const fullBob = {
  principal_id: "principal_bob",
  display_name: "Bob Guest",
  role: "guest",
  type: "user",
  metadata: { avatar_icon: "👤" }
};

const idClient = {
  async call(target) {
    return {
      status: "ok",
      result: { identities: [fullBob, fullAlice], roles: [{ role_id: "admin" }, { role_id: "guest" }] }
    };
  },
  unwrapResult(resp) { return resp.result; }
};

const idContainer = new MockElement("div");
const idDirModule = idMod.createIdentityDirectoryModule({ client: idClient, bus: idBus });

// Set pending select BEFORE mount to test async hydration
idBus.setState("pendingIdentitySelect", "principal_alice");
idDirModule.mount(idContainer);

// Await async loadDirectory
await new Promise(r => setTimeout(r, 60));

// Must have cleared pending select and set activeIdentity to full record
assert.strictEqual(idBus.getState("pendingIdentitySelect"), null, "pendingIdentitySelect cleared after loading");
const activeId = idBus.getState("activeIdentity");
assert.strictEqual(activeId.principal_id, "principal_alice", "Selected full Alice record");
assert.strictEqual(activeId.metadata.avatar_icon, "👩‍💻", "Avatar icon preserved");
assert.deepStrictEqual(activeId.metadata.npubs, ["npub1alice"], "Npubs preserved");

// Test immediate selection via event when catalog is already loaded
idBus.setState("pendingIdentitySelect", "principal_bob");
idBus.emit("identity:select_by_id", "identity.user.principal_bob");

assert.strictEqual(idBus.getState("pendingIdentitySelect"), null, "pendingIdentitySelect cleared on immediate match");
assert.strictEqual(idBus.getState("activeIdentity").principal_id, "principal_bob", "Switched to Bob");
console.log("✓ Guard 1 & 3 Identity Directory selection verified");

// 5. Test Guard 1 & 2: Workflow Directory Module select_by_id, folder expansion & pending clearance
console.log("Testing Guard 1 & 2: Workflow Directory object/string unwrap & folder expansion...");
const wfMod = await import("../domains/portal/www/js/modules/group_b_workflows.js");
const wfBus = new MockBus();
const sampleWfs = [
  { workflow_id: "wf_turn", class_path: "room.orchestration.turn", steps_json: [] },
  { workflow_id: "wf_chores", class_path: "household.list_chores", steps_json: [] }
];
const wfClient = {
  async call(target) {
    return {
      status: "ok",
      result: { workflows: sampleWfs }
    };
  },
  unwrapResult(resp) { return resp.result; }
};

const wfContainer = new MockElement("div");
const wfDirModule = wfMod.createWorkflowDirectoryModule({ client: wfClient, bus: wfBus });

// Set pending select BEFORE mount to test async catalog hydration
wfBus.setState("pendingWorkflowSelect", "household.list_chores");
wfDirModule.mount(wfContainer);

await new Promise(r => setTimeout(r, 60));

assert.strictEqual(wfBus.getState("pendingWorkflowSelect"), null, "pendingWorkflowSelect cleared after catalog load");
assert.strictEqual(wfBus.getState("activeWorkflow").class_path, "household.list_chores", "Active workflow set to household.list_chores");

// Test immediate selection with Object payload { workflowIdOrPath: "..." }
wfBus.setState("pendingWorkflowSelect", "room.orchestration.turn");
wfBus.emit("workflow:select_by_id", { workflowIdOrPath: "room.orchestration.turn" });

assert.strictEqual(wfBus.getState("pendingWorkflowSelect"), null, "pendingWorkflowSelect cleared on immediate match");
assert.strictEqual(wfBus.getState("activeWorkflow").class_path, "room.orchestration.turn", "Active workflow switched cleanly");

console.log("✓ Guard 1 & 2 Workflow Directory selection & unwrapping verified");

// 6. Test Guard 2: createRoomsListModule preserves activeRoomId
console.log("Testing Guard 2: createRoomsListModule preserves activeRoomId...");
const roomsBus = new MockBus();
roomsBus.setState("activeRoomId", "sanctuary_45a26311"); // Selected via search
const roomsClient = {
  async call() {
    return {
      status: "ok",
      result: {
        rooms: [
          { room_id: "room_general", name: "General Lounge", type: "public" },
          { room_id: "sanctuary_45a26311", name: "Operator Sanctuary", type: "sanctuary" }
        ]
      }
    };
  },
  unwrapResult(r) { return r.result; }
};
const roomsContainer = new MockElement("div");
const roomsListModule = mod.createRoomsListModule({ client: roomsClient, bus: roomsBus });
roomsListModule.mount(roomsContainer);
await new Promise(r => setTimeout(r, 40));
assert.strictEqual(roomsBus.getState("activeRoomId"), "sanctuary_45a26311", "activeRoomId must not be reset to rooms[0] by refreshRooms");
roomsListModule.unmount();
console.log("✓ Guard 2 Room selection preservation verified");

// 7. Test Guard 1 & 3: createRoomArtifactsModule & createFileExplorerModule artifact selection
console.log("Testing Guard 1 & 3: createRoomArtifactsModule & createFileExplorerModule artifact selection...");
const groupAMod = await import("../domains/portal/www/js/modules/group_a_rooms_files.js");
const artBus = new MockBus();
artBus.setState("activeRoomId", "sanctuary_45a26311");
const artContainer = new MockElement("div");
const sampleArts = [
  { artifact_id: "art_img_baca4ad68692", owner_type: "room", owner_id: "sanctuary_45a26311", name: "Heal.jpg", class_path: "artifact.room.image", artifact_kind: "image", metadata: {} },
  { artifact_id: "art_manifest_7d", owner_type: "room", owner_id: "sanctuary_45a26311", name: "Game Server (7dtd)", class_path: "gameserver.7d", artifact_kind: "gameserver", metadata: { type: "gameserver" } }
];
const artClient = {
  principalId: "principal_operator",
  role: "admin",
  async call(target) {
    return {
      status: "ok",
      result: { room_artifacts: sampleArts, personal_artifacts: [] }
    };
  },
  unwrapResult(r) { return r.result; }
};

const roomArtsModule = groupAMod.createRoomArtifactsModule({ client: artClient, bus: artBus });
artBus.setState("pendingArtifactSelect", { artifactId: "art_img_baca4ad68692", roomId: "sanctuary_45a26311" });
roomArtsModule.mount(artContainer);
await new Promise(r => setTimeout(r, 60));

assert.strictEqual(artBus.getState("pendingArtifactSelect"), null, "pendingArtifactSelect cleared after match in createRoomArtifactsModule");
assert(artContainer.innerHTML.includes("Heal.jpg"), "Heal.jpg is rendered in container");
assert(artContainer.innerHTML.includes("Owner:"), "Artifact details drawer rendered on first selection");

// Test selecting manifest artifact by class_path (Guard 3)
artBus.setState("pendingArtifactSelect", { artifactId: "gameserver.7d" });
artBus.emit("artifact:select_by_id", { artifactId: "gameserver.7d", roomId: "sanctuary_45a26311" });
assert.strictEqual(artBus.getState("pendingArtifactSelect"), null, "Manifest artifact matched by class_path and cleared pending");

// Test File Explorer Module
const feBus = new MockBus();
const feContainer = new MockElement("div");
const feModule = groupAMod.createFileExplorerModule({ client: artClient, bus: feBus });
feBus.setState("pendingArtifactSelect", { artifactId: "art_img_baca4ad68692", scope: "room:sanctuary_45a26311" });
feModule.mount(feContainer);
await new Promise(r => setTimeout(r, 60));

assert.strictEqual(feBus.getState("pendingArtifactSelect"), null, "pendingArtifactSelect cleared after match in createFileExplorerModule");
roomArtsModule.unmount();
feModule.unmount();
console.log("✓ Guard 1 & 3 Artifact selection & preview verified in group_a_rooms_files");

// Cleanup
searchInstance.destroy();
idDirModule.unmount();
wfDirModule.unmount();
console.log("=== ALL BATCH C STEP 2 TESTS PASSED SUCCESSFULLY! ===");
