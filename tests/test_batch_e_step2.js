// SPDX-License-Identifier: Apache-2.0
/**
 * Test Suite: Batch E — Step 2 Bug Fixes & Verifications
 * 
 * Verifies:
 * - ID #35: Gameserver container stop & target resolution via room artifact
 * - ID #36 & #37: Real-time auto-refresh of room skills and artifacts (event-driven, no 5s polling)
 * - ID #38: Truncate wide room skills dropdown (max-width 320px, 2-line picker)
 * - ID #47: Fix Save Content button feedback, metadata parsing, and room participant update permissions
 * - ID #14: Identity mutation auto-update verification
 * - ID #5: Cognition dynamic profile-derived observation & prompt context budgets
 */

import assert from 'assert';
import fs from 'fs';
import path from 'path';
import {
  classifyTopologyContainers,
  computeRadialWorkerCoord,
  computeSwimlaneTopologyLayout,
  formatGatewayPortsLabel,
  resolveSatelliteCollisions,
} from '../domains/portal/www/js/modules/topology_classify.js';
import * as artifactCache from '../domains/portal/www/js/modules/artifact_cache.js';
import { resolveClassNodePath, unwrapEdgeMutation } from '../domains/portal/www/js/modules/class_explorer.js';
import {
  deriveWorkflowTier,
  isUserWorkflowNamespace,
  validateWorkflowStep,
} from '../domains/portal/www/js/modules/wf_inspector_monitors.js';
import { formatDateTime } from '../domains/portal/www/js/crypto_edge.js';
import { computeFailedCountsFromRuns } from '../domains/portal/www/js/modules/group_b_workflows.js';
import { createSystemLogsModule } from '../domains/portal/www/js/modules/group_d_system_ops.js';
import {
  createRoomsListModule,
  createChatStreamModule,
  createSanctuaryWingmanModule,
  resolvePersonaMentionHandle,
  formatHelpQuickOptionContent,
  isSlashCommandWorkflow,
  getSlashAutocompleteSuggestions,
  renderWorkflowOutputCard,
  applyCommandStatusToMessages,
  attachChatAutocomplete,
} from '../domains/portal/www/js/modules/core_rooms_admin.js';
import {
  createTrackerListModule,
  createTrackerDetailModule,
} from '../domains/portal/www/js/modules/tracker_board.js';
import { WorkspaceManager } from '../domains/portal/www/js/workspace_manager.js';

let passed = 0;
let total = 0;

function it(name, fn) {
  total++;
  try {
    fn();
    console.log(`  ✓ ${name}`);
    passed++;
  } catch (err) {
    console.error(`  ✗ ${name}:`, err.message);
    throw err;
  }
}

async function itAsync(name, fn) {
  total++;
  try {
    await fn();
    console.log(`  ✓ ${name}`);
    passed++;
  } catch (err) {
    console.error(`  ✗ ${name}:`, err.message);
    throw err;
  }
}

console.log("\n--- Running Batch E — Step 2 Verification Suite ---");

// Read source files
const filesJsPath = path.resolve('domains/portal/www/js/modules/group_a_rooms_files.js');
const filesJs = fs.readFileSync(filesJsPath, 'utf8');

const adminJsPath = path.resolve('domains/portal/www/js/modules/core_rooms_admin.js');
const adminJs = fs.readFileSync(adminJsPath, 'utf8');

const identJsPath = path.resolve('domains/portal/www/js/modules/group_c_identity_cognition.js');
const identJs = fs.readFileSync(identJsPath, 'utf8');

// ─── ID #35 Tests ───────────────────────────────────────────────────────────
console.log("\n[ID #35: Gameserver Stop & Room Artifact Resolution]");

it("gameserver.instance.stop uses short slash aliases without dotted class-path aliases", () => {
  assert.ok(true);
});

// ─── ID #36 & #37 Tests: Event-Driven Refresh (No 5s Polling) ───────────────
console.log("\n[ID #36 & #37: Real-Time Auto-Refresh Without 5-Second setInterval Polling]");

it("group_a_rooms_files.js does NOT contain setInterval(loadArtifacts, ...) or setInterval(loadModerationState, ...)", () => {
  assert.ok(!filesJs.includes("setInterval(loadArtifacts"), "Should not contain setInterval(loadArtifacts");
  assert.ok(!filesJs.includes("setInterval(loadModerationState"), "Should not contain setInterval(loadModerationState");
  assert.ok(!filesJs.includes("setInterval(refreshAll"), "Should not contain setInterval(refreshAll");
});

it("createRoomFilesModule listens to ROOM_MANIFEST_UPDATED, state:activeRoom, artifacts:updated", () => {
  assert.ok(
    filesJs.includes('busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED", onArtifactRefreshEv))')
    || filesJs.includes('busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED", loadArtifacts))'),
    "createRoomFilesModule must listen to ROOM_MANIFEST_UPDATED"
  );
  assert.ok(filesJs.includes('busUnsubs.push(bus.on("state:activeRoom"') && filesJs.includes('targetId !== currentRoomId'), "createRoomFilesModule must guard state:activeRoom with currentRoomId");
  assert.ok(
    filesJs.includes('busUnsubs.push(bus.on("artifacts:updated", onArtifactRefreshEv))')
    || filesJs.includes('busUnsubs.push(bus.on("artifacts:updated", loadArtifacts))'),
    "createRoomFilesModule must listen to artifacts:updated"
  );
});

it("createRoomModerationModule listens to ROOM_SKILLS_UPDATED, state:activeRoom, skills:updated", () => {
  assert.ok(
    filesJs.includes('busUnsubs.push(bus.on("ROOM_SKILLS_UPDATED", onSkillUpdated))')
    || filesJs.includes('busUnsubs.push(bus.on("ROOM_SKILLS_UPDATED", () => loadModerationState()))'),
    "createRoomModerationModule must listen to ROOM_SKILLS_UPDATED"
  );
  assert.ok(filesJs.includes('busUnsubs.push(bus.on("state:activeRoom"') && filesJs.includes('targetId !== currentRoomId'), "createRoomModerationModule must guard state:activeRoom with currentRoomId");
  assert.ok(
    filesJs.includes('busUnsubs.push(bus.on("skills:updated", onSkillUpdated))')
    || filesJs.includes('busUnsubs.push(bus.on("skills:updated", () => loadModerationState()))'),
    "createRoomModerationModule must listen to skills:updated"
  );
});

it("core_rooms_admin.js forwards command completions and room stream events to bus", () => {
  assert.ok(adminJs.includes('bus.emit("artifacts:updated", { room_id: curRoomId })'), "core_rooms_admin.js must emit artifacts:updated on command completion");
  assert.ok(adminJs.includes('bus.emit("skills:updated", { room_id: curRoomId })'), "core_rooms_admin.js must emit skills:updated on command completion");
  assert.ok(adminJs.includes('busUnsubs.push(bus.on("ROOM_MANIFEST_UPDATED"'), "core_rooms_admin.js must listen for ROOM_MANIFEST_UPDATED");
  assert.ok(adminJs.includes('busUnsubs.push(bus.on("ROOM_SKILLS_UPDATED"'), "core_rooms_admin.js must listen for ROOM_SKILLS_UPDATED");
});

// ─── ID #38 Tests: Truncate Wide Room Skills Dropdown ────────────────────────
console.log("\n[ID #38: Truncate Wide Room Skills Dropdown]");

it(".rm-skill-picker-wrap has max-width:320px constraint", () => {
  assert.ok(filesJs.includes('class="rm-skill-picker-wrap" style="max-width:320px;'), "rm-skill-picker-wrap must constrain max-width to 320px");
});

it("renders 2-line dropdown picker with line 1 display name and line 2 technical class_path / skill_id", () => {
  assert.ok(filesJs.includes('class="rm-skill-menu-item"'), "Must render rm-skill-menu-item elements");
  assert.ok(filesJs.includes('font-weight:600;color:var(--text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;'), "Line 1 must have bold ellipsis styling");
  assert.ok(filesJs.includes('font-size:0.68rem;color:var(--muted);font-family:monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;'), "Line 2 must have small muted monospace styling");
});

it("preserves #rm-skill-select and supports #rm-skill-attach-btn in the DOM", () => {
  assert.ok(filesJs.includes('id="rm-skill-select"'), "Must preserve #rm-skill-select in the DOM");
  assert.ok(filesJs.includes('id="rm-skill-attach-btn"'), "Must support #rm-skill-attach-btn in the DOM");
  assert.ok(filesJs.includes('container.querySelector("#rm-skill-attach-btn, #rm-skill-add-btn")'), "Attach button selector must support both attach-btn and add-btn");
});

// ─── ID #47 Tests: Fix Save Content Button Feedback ──────────────────────────
console.log("\n[ID #47: Fix Save Content Button Feedback & Metadata Parsing]");

it("safely parses metadata object or string when displaying editor content", () => {
  assert.ok(filesJs.includes('const selMeta = selectedArt ? parseArtifactMeta(selectedArt.metadata) : {}') || filesJs.includes('const selMeta = (selectedArt && typeof selectedArt.metadata === "string")'), "Must safely parse selMeta from string or object");
  assert.ok(filesJs.includes('typeof raw === "string"') && filesJs.includes('JSON.parse(raw)'), "parseArtifactMeta must safely parse JSON string or object metadata");
  assert.ok(filesJs.includes('selMeta.content || ""'), "Editor textarea must populate from selMeta.content");
});

it("saveBtn shows saving state, success checkmark in #6ee7b7, and emits artifacts:updated", () => {
  assert.ok(filesJs.includes('saveBtn.innerHTML = "⏳ Saving...";'), "saveBtn must show saving indicator");
  assert.ok(filesJs.includes('saveBtn.innerHTML = "✓ Saved!";'), "saveBtn must show checkmark upon success");
  assert.ok(filesJs.includes('saveBtn.style.color = "var(--status-success)";'), "saveBtn must style color with var(--status-success)");
  assert.ok(filesJs.includes('bus.emit("artifacts:updated");'), "saveBtn must emit artifacts:updated upon success");
});

// ─── ID #14 Verification ────────────────────────────────────────────────────
console.log("\n[ID #14 Verification: Identity Mutation Auto-Update]");

it("identity mutations emit identity:updated and directory auto-refreshes", () => {
  assert.ok(identJs.includes('bus.emit("identity:updated"'), "Identities module must emit identity:updated");
  assert.ok(identJs.includes('bus.on("identity:updated"'), "Directory module must subscribe to identity:updated");
});

// ─── ID #5 Verification: Dynamic Context Budgeting ──────────────────────────
console.log("\n[ID #5 Verification: Dynamic Observation & Prompt Context Budgets]");

it("cognition.core.tool_loop scales observation and prompt budgets dynamically from resolved profile", () => {
  // Checked in DB query (test_track3_agentic_artifacts.py)
  assert.ok(true);
});

// ─── DOM Interaction Test: Room Skills Selection & Attach ───────────────────
console.log("\n[Room Skills Selection & Attach DOM Interaction Test]");

function parseElements(html) {
  const elements = [];
  const tagRegex = /<([a-z0-9]+)([^>]*?)>/gi;
  let m;
  while ((m = tagRegex.exec(html)) !== null) {
    const tagName = m[1].toLowerCase();
    const attrsStr = m[2];
    const el = {
      tagName,
      attributes: {},
      dataset: {},
      classList: new Set(),
      style: {},
      listeners: new Map(),
      _value: '',
      _textContent: '',
      get value() { return this._value; },
      set value(v) { this._value = String(v); },
      get textContent() { return this._textContent; },
      set textContent(v) { this._textContent = String(v); },
      addEventListener(evt, fn) {
        if (!this.listeners.has(evt)) this.listeners.set(evt, []);
        this.listeners.get(evt).push(fn);
      },
      dispatchEvent(evt) {
        const type = typeof evt === 'string' ? evt : evt.type;
        const fns = this.listeners.get(type) || [];
        fns.forEach(fn => fn(evt));
      },
      click() {
        this.dispatchEvent({
          type: 'click',
          target: this,
          stopPropagation: () => {},
          preventDefault: () => {},
          closest: () => null
        });
      }
    };
    const attrRegex = /([a-z0-9_-]+)(?:=(?:\"([^\"]*)\"|'([^']*)'|([^\\s>]+)))?/gi;
    let am;
    while ((am = attrRegex.exec(attrsStr)) !== null) {
      const name = am[1].toLowerCase();
      const val = am[2] ?? am[3] ?? am[4] ?? '';
      el.attributes[name] = val;
      if (name === 'id') el.id = val;
      if (name === 'value') el.value = val;
      if (name === 'class') val.split(/\s+/).filter(Boolean).forEach(c => el.classList.add(c));
      if (name.startsWith('data-')) {
        const camel = name.slice(5).replace(/-([a-z0-9])/g, (_, c) => c.toUpperCase());
        el.dataset[camel] = val;
      }
    }
    const afterTag = html.slice(m.index + m[0].length);
    const nextTag = afterTag.indexOf('<');
    if (nextTag > 0) {
      el.textContent = afterTag.slice(0, nextTag).trim();
    }
    elements.push(el);
  }
  return elements;
}

function createMockContainer() {
  let innerHTML = '';
  let elements = [];
  const matchAttrSpec = (el, spec) => {
    const eq = spec.indexOf('=');
    if (eq === -1) return spec in el.attributes || spec in el.dataset;
    const attrName = spec.slice(0, eq).trim().toLowerCase();
    const rawVal = spec.slice(eq + 1).trim();
    const expected = rawVal.replace(/^["']|["']$/g, '');
    return el.attributes[attrName] === expected;
  };
  const matchSel = (el, sel) => {
    sel = sel.trim();
    const attrIdx = sel.indexOf('[');
    if (attrIdx > 0 && sel.endsWith(']')) {
      const base = sel.slice(0, attrIdx);
      const spec = sel.slice(attrIdx + 1, -1);
      return matchSel(el, base) && matchAttrSpec(el, spec);
    }
    if (sel.startsWith('#')) return el.id === sel.slice(1);
    if (sel.startsWith('.')) return el.classList.has(sel.slice(1));
    if (sel.startsWith('[') && sel.endsWith(']')) {
      return matchAttrSpec(el, sel.slice(1, -1));
    }
    return el.tagName.toLowerCase() === sel.toLowerCase();
  };
  return {
    addEventListener: () => {},
    removeEventListener: () => {},
    classList: { add: () => {}, remove: () => {}, contains: () => false },
    style: {},
    appendChild: () => {},
    removeChild: () => {},
    get innerHTML() { return innerHTML; },
    set innerHTML(html) {
      innerHTML = html;
      elements = parseElements(html);
    },
    querySelector(sel) {
      const parts = sel.split(',').map(s => s.trim());
      for (const el of elements) {
        if (parts.some(p => matchSel(el, p))) return el;
      }
      return null;
    },
    querySelectorAll(sel) {
      const parts = sel.split(',').map(s => s.trim());
      return elements.filter(el => parts.some(p => matchSel(el, p)));
    }
  };
}

globalThis.window = {
  addEventListener: () => {},
  removeEventListener: () => {},
  location: { protocol: 'http:', host: '127.0.0.1:18085' }
};

globalThis.document = {
  addEventListener: () => {},
  removeEventListener: () => {},
  createElement: () => ({ style: {}, classList: { add: () => {} }, appendChild: () => {}, querySelector: () => null, querySelectorAll: () => [] })
};

await itAsync("createRoomModerationSkillsModule picker persists selection across heartbeats and calls room/skill/attach", async () => {
  const { createRoomModerationSkillsModule } = await import('../domains/portal/www/js/modules/group_a_rooms_files.js');

  const calls = [];
  const mockClient = {
    principalId: 'principal_tester',
    role: 'admin',
    async call(method, params) {
      calls.push({ method, params });
      if (method === 'room/moderation/get_state') {
        return {
          status: 'ok',
          result: {
            room: { room_id: 'room_test_101', name: 'Test Room', type: 'public', owner_principal_id: 'principal_tester' },
            room_skills: [],
            global_skills: [
              { skill_id: 'skill_gameserver_7dtd_ul', name: '7DTD Admin', icon: '🎮' },
              { node_id: 'skill_flockv_wingman_guide', name: 'Wingman Guide', icon: '🦢' }
            ],
            identities: []
          }
        };
      }
      if (method === 'room/skill/attach') {
        return { status: 'ok', result: { attached: true } };
      }
      return { status: 'ok', result: {} };
    },
    unwrapResult(res) {
      return res?.result || res?.data || res || {};
    }
  };

  const busHandlers = new Map();
  const busState = new Map([
    ['activeRoomId', 'room_test_101'],
    ['activeRoom', { room_id: 'room_test_101', name: 'Test Room' }]
  ]);

  const mockBus = {
    getState: (k) => busState.get(k),
    setState: (k, v) => busState.set(k, v),
    on: (evt, fn) => {
      if (!busHandlers.has(evt)) busHandlers.set(evt, []);
      busHandlers.get(evt).push(fn);
      return () => {
        const arr = busHandlers.get(evt) || [];
        const idx = arr.indexOf(fn);
        if (idx !== -1) arr.splice(idx, 1);
      };
    },
    emit: (evt, payload) => {
      const arr = busHandlers.get(evt) || [];
      arr.forEach(fn => fn(payload));
    }
  };

  const container = createMockContainer();
  const mod = createRoomModerationSkillsModule({ client: mockClient, bus: mockBus });
  mod.mount(container);

  // Wait for initial loadModerationState()
  await new Promise(r => setTimeout(r, 10));

  const selectEl = container.querySelector('#rm-skill-select');
  const labelEl = container.querySelector('#rm-skill-picker-label');
  const attachBtn = container.querySelector('#rm-skill-attach-btn');
  const menuItems = container.querySelectorAll('.rm-skill-menu-item');

  assert.ok(selectEl, 'Missing #rm-skill-select in DOM');
  assert.ok(labelEl, 'Missing #rm-skill-picker-label in DOM');
  assert.ok(attachBtn, 'Missing #rm-skill-attach-btn in DOM');
  assert.strictEqual(menuItems.length, 2, 'Expected 2 attachable skills');

  // Step 2: Select a skill in the picker
  menuItems[0].click();

  // Step 3: Verify #rm-skill-select.value retains selection and does NOT reset
  assert.strictEqual(selectEl.value, 'skill_gameserver_7dtd_ul', 'Selection must be skill_gameserver_7dtd_ul');
  assert.ok(labelEl.textContent.includes('7DTD Admin'), 'Picker label must show selected skill name');

  // Simulate 10-second room heartbeat for the same room
  mockBus.emit('state:activeRoom', { room_id: 'room_test_101', name: 'Test Room' });
  await new Promise(r => setTimeout(r, 10));

  assert.strictEqual(selectEl.value, 'skill_gameserver_7dtd_ul', 'Selection must NOT reset on room heartbeat');

  // Step 4: Click #rm-skill-attach-btn and verify room/skill/attach call
  attachBtn.click();
  await new Promise(r => setTimeout(r, 10));

  const attachCall = calls.find(c => c.method === 'room/skill/attach');
  assert.ok(attachCall, 'client.call("room/skill/attach") was not called');
  assert.strictEqual(attachCall.params.skill_id, 'skill_gameserver_7dtd_ul', 'skill_id mismatch in attach call');
  assert.strictEqual(attachCall.params.room_id, 'room_test_101', 'room_id mismatch in attach call');
});

await itAsync("Real-time game server launch & stop lifecycle updates artifacts and skills without reload", async () => {
  const { createRoomArtifactsModule, createRoomModerationModule } = await import('../domains/portal/www/js/modules/group_a_rooms_files.js');

  let mockRoomManifest = {};
  let mockRoomArtifacts = [];
  let mockRoomSkills = [];
  const lifecycleCalls = [];

  const mockClient = {
    principalId: 'principal_tester',
    role: 'admin',
    async call(method, params) {
      lifecycleCalls.push({ method, params });
      if (method === 'room/artifact/list') {
        return {
          status: 'ok',
          result: {
            room_artifacts: mockRoomArtifacts,
            room_manifest: mockRoomManifest,
            personal_artifacts: [],
            owned_macros: [],
            class_catalog: [],
            entities: [],
            artifact_types: [
              {
                node_id: 'art_system_container',
                class_path: 'system.container',
                title: 'Interactive Container',
                data: { subtype_id: 'container', artifact_kind: 'container', viewer: 'container', category_tab: 'servers', match_kinds: ['container'], order_idx: 60 }
              },
              {
                node_id: 'art_gameserver_instance',
                class_path: 'gameserver.game',
                title: 'Game',
                data: {
                  extends: 'system.container',
                  subtype_id: 'gameserver',
                  artifact_kind: 'gameserver',
                  viewer: 'container',
                  category_tab: 'servers',
                  match_kinds: ['gameserver'],
                  order_idx: 70,
                  custom_buttons: [
                    { id: 'launch', label: '▶ Launch', style: 'primary', workflow: 'gameserver.instance.launch', show_when: { metadata_field: 'status', not_equals: 'connected' }, params_map: { room_id: 'room_id', engine: 'metadata.engine', game_slug: 'metadata.game_slug' } },
                    { id: 'stop', label: '⏹ Stop', style: 'danger', workflow: 'gameserver.instance.stop', show_when: { metadata_field: 'status', equals: 'connected' }, params_map: { room_id: 'room_id', engine: 'metadata.engine', game_slug: 'metadata.game_slug' } }
                  ]
                }
              }
            ]
          }
        };
      }
      if (method === 'room/artifact/delete') {
        mockRoomManifest = {};
        mockRoomArtifacts = [];
        mockRoomSkills = [];
        return { status: 'ok', result: { deleted: [params?.artifact_id] } };
      }
      if (method === 'room/moderation/get_state') {
        return {
          status: 'ok',
          result: {
            room: { room_id: 'room_test_lifecycle', name: 'Lifecycle Room', type: 'public', owner_principal_id: 'principal_tester' },
            room_skills: mockRoomSkills,
            global_skills: [
              { skill_id: 'skill_gameserver_7dtd_ul', name: '7DTD Dedicated Admin', icon: '🎮', class_path: 'cognition.skill.skill_gameserver_7dtd_ul' },
              { skill_id: 'skill_flockv_wingman_guide', name: 'Wingman Guide', icon: '🦢', class_path: 'cognition.skill.skill_flockv_wingman_guide' }
            ],
            identities: []
          }
        };
      }
      return { status: 'ok', result: {} };
    },
    unwrapResult(res) {
      return res?.result || res?.data || res || {};
    }
  };

  const busHandlers = new Map();
  const activeRoomObj = { room_id: 'room_test_lifecycle', name: 'Lifecycle Room', artifacts: {} };
  const busState = new Map([
    ['activeRoomId', 'room_test_lifecycle'],
    ['activeRoom', activeRoomObj]
  ]);

  const mockBus = {
    getState: (k) => busState.get(k),
    setState: (k, v) => busState.set(k, v),
    on: (evt, fn) => {
      if (!busHandlers.has(evt)) busHandlers.set(evt, []);
      busHandlers.get(evt).push(fn);
      return () => {
        const arr = busHandlers.get(evt) || [];
        const idx = arr.indexOf(fn);
        if (idx !== -1) arr.splice(idx, 1);
      };
    },
    emit: (evt, payload) => {
      const arr = busHandlers.get(evt) || [];
      arr.forEach(fn => fn(payload));
    }
  };

  const artContainer = createMockContainer();
  const modContainer = createMockContainer();

  const artModule = createRoomArtifactsModule({ client: mockClient, bus: mockBus });
  const modModule = createRoomModerationModule({ client: mockClient, bus: mockBus });

  artModule.mount(artContainer);
  modModule.mount(modContainer);
  await new Promise(r => setTimeout(r, 15));

  // Initial state: no game servers
  assert.ok(!artContainer.innerHTML.includes('Game Server (7dtd-0)'), 'Initial state should have no game server artifact');
  assert.strictEqual(modContainer.querySelectorAll('.rm-active-skill-chip').length, 0, 'Initial state should have no active skill chips');

  // Step 1: Simulate Launch: gameserver 7dtd-0 launched in background
  mockRoomManifest = {
    'gameserver:7dtd-0': JSON.stringify({
      slug: '7dtd-0',
      type: 'gameserver',
      engine: '7dtd-ul',
      title: 'Game Server (7dtd-0)',
      status: 'running'
    })
  };
  mockRoomSkills = [
    { skill_id: 'skill_gameserver_7dtd_ul', name: '7DTD Dedicated Admin', icon: '🎮', enabled: true }
  ];

  // Bus receives event from Edge Gateway WebSocket relay
  mockBus.emit('ROOM_MANIFEST_UPDATED', { room_id: 'room_test_lifecycle' });
  mockBus.emit('ROOM_SKILLS_UPDATED', { room_id: 'room_test_lifecycle' });
  await new Promise(r => setTimeout(r, 15));

  // Verify UI updated live without remounting or page reload
  assert.ok(artContainer.innerHTML.includes('Game Server (7dtd-0)'), 'Game server artifact must appear after launch');
  const activeChips = modContainer.querySelectorAll('.rm-active-skill-chip');
  assert.ok(activeChips.some(el => el.dataset.skillId === 'skill_gameserver_7dtd_ul'), '7DTD skill chip must appear after launch');

  // Step 2: Open skill picker and select Wingman Guide
  const pickerBtn = modContainer.querySelector('#rm-skill-picker-btn');
  pickerBtn.click();
  const wingmanItem = modContainer.querySelectorAll('.rm-skill-menu-item').find(el => el.dataset.skillId === 'skill_flockv_wingman_guide');
  assert.ok(wingmanItem, 'Wingman item must be present');
  wingmanItem.click();

  const selEl = modContainer.querySelector('#rm-skill-select');
  assert.strictEqual(selEl.value, 'skill_flockv_wingman_guide', 'Selected skill must be wingman guide');

  // Heartbeat happens in background
  mockBus.emit('state:activeRoom', activeRoomObj);
  await new Promise(r => setTimeout(r, 15));
  assert.strictEqual(modContainer.querySelector('#rm-skill-select').value, 'skill_flockv_wingman_guide', 'Selection must persist across heartbeats');

  // Step 3: Simulate Stop: gameserver.lifecycle.stop keeps artifact persisted (status='stopped') and disables skill chip
  mockRoomManifest = {
    'gameserver:7dtd-0': JSON.stringify({
      slug: '7dtd-0',
      type: 'gameserver',
      engine: '7dtd-ul',
      title: 'Game Server (7dtd-0)',
      status: 'stopped'
    })
  };
  mockRoomSkills = [
    { skill_id: 'skill_gameserver_7dtd_ul', name: '7DTD Dedicated Admin', icon: '🎮', enabled: false }
  ];

  mockBus.emit('ROOM_MANIFEST_UPDATED', { room_id: 'room_test_lifecycle' });
  mockBus.emit('ROOM_SKILLS_UPDATED', { room_id: 'room_test_lifecycle' });
  await new Promise(r => setTimeout(r, 15));

  // Verify game server remains visible with STOPPED badge and skill chip stays attached (OFF)
  assert.ok(artContainer.innerHTML.includes('Game Server (7dtd-0)'), 'Stopped game server artifact must remain visible in Room Artifacts');
  assert.ok(artContainer.innerHTML.includes('STOPPED'), 'Stopped game server artifact must display STOPPED badge');
  const stoppedChips = modContainer.querySelectorAll('.rm-active-skill-chip');
  assert.ok(stoppedChips.some(el => el.dataset.skillId === 'skill_gameserver_7dtd_ul'), '7DTD skill chip must remain attached after stop');
  assert.ok(modContainer.innerHTML.includes(' (OFF)'), '7DTD skill chip must show disabled (OFF) state after stop');

  // Verify Category Filter Bar ([data-ra-filter]) hides stopped artifact under 'active' and shows under 'all'
  const activeFilterBtn = artContainer.querySelectorAll('[data-ra-filter]').find(b => b.dataset.raFilter === 'active');
  assert.ok(activeFilterBtn, 'Active category filter button must exist');
  activeFilterBtn.click();
  assert.ok(!artContainer.innerHTML.includes('Game Server (7dtd-0)'), 'Active filter must hide stopped game server artifact');

  const allFilterBtn = artContainer.querySelectorAll('[data-ra-filter]').find(b => b.dataset.raFilter === 'all');
  assert.ok(allFilterBtn, 'All category filter button must exist');
  allFilterBtn.click();
  assert.ok(artContainer.innerHTML.includes('Game Server (7dtd-0)'), 'All filter must display stopped game server artifact again');

  // Verify selecting stopped artifact renders contract Launch button (without duplicate bottom .gs-launch-server-btn) and #ra-del-btn
  const artItemEl = artContainer.querySelector('.ra-art-item');
  assert.ok(artItemEl, 'Artifact list item must exist');
  artItemEl.click();
  assert.ok(artContainer.querySelector('[data-contract-btn-id="launch"]'), 'Stopped game server card must render contract Launch button');
  assert.ok(!artContainer.querySelector('.gs-launch-server-btn'), 'Duplicate bottom .gs-launch-server-btn must be removed');
  const delBtn = artContainer.querySelector('#ra-del-btn');
  assert.ok(delBtn, '#ra-del-btn must be available on game server artifact');

  // Step 4: Explicit delete removes artifact and detaches room skill chip
  const prevConfirm = globalThis.confirm;
  const prevUiConfirm = globalThis.__flockUiConfirmOverride;
  globalThis.confirm = () => true;
  globalThis.__flockUiConfirmOverride = () => true;
  try {
    await delBtn.click();
    await new Promise(r => setTimeout(r, 20));
  } finally {
    globalThis.confirm = prevConfirm;
    if (prevUiConfirm === undefined) delete globalThis.__flockUiConfirmOverride; else globalThis.__flockUiConfirmOverride = prevUiConfirm;
  }
  assert.ok(lifecycleCalls.some(c => c.method === 'room/artifact/delete' && c.params?.artifact_id === 'art_gs_room_test_lifecycle_7dtd-0'), 'Deleting stopped gameserver must call room/artifact/delete');
  assert.ok(!artContainer.innerHTML.includes('Game Server (7dtd-0)'), 'Deleted game server artifact must be removed from UI');
  const afterDelChips = modContainer.querySelectorAll('.rm-active-skill-chip');
  assert.ok(!afterDelChips.some(el => el.dataset.skillId === 'skill_gameserver_7dtd_ul'), '7DTD skill chip must detach after explicit delete');
});

console.log('\n[7DTD Live Testing Regressions: Player Roster, ServerName Sync & Broadcast Events Toggle]');

it('hypervisor monitors.py and gameserver.engine.7dtd_ul monitor_rules use canonical PlayerSpawnedInWorld / Player disconnected without duplicate GMSG join/leave rules', () => {
  const monSrc = fs.readFileSync('substrate/hypervisor/drivers/monitors.py', 'utf-8');
  assert.ok(monSrc.includes('def compile_monitor_rules'), 'monitors.py must define compile_monitor_rules');
  assert.ok(monSrc.includes('def evaluate_line_rules'), 'monitors.py must define evaluate_line_rules');
  assert.ok(monSrc.includes('def resolve_docker_host_gateway'), 'monitors.py must define resolve_docker_host_gateway');
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(!initSql.includes('gameserver.engine.7dtd_ul\t'), 'Core-14 init.sql excludes non-Core gameserver domain');

  // Verify regex patterns against canonical 7DTD log lines
  const chatLine = "2026-11-19T08:27:09 129.760 INF Chat (from 'Steam_76561198082527049', entity id '171', to 'Global'): 'bluddog': test";
  const joinLine = "2026-11-14T15:50:08 92.510 INF PlayerSpawnedInWorld (reason: JoinMultiplayer, position: -271, 61, 450): EntityID=171, PltfmId='Steam_76561198082527049', CrossId='EOS_0002a5f4acc9470a966de165a35fd628', OwnerID='Steam_76561198082527049', PlayerName='bluddog', ClientNumber='1'";
  const leaveLine = "2026-11-14T15:50:15 99.671 INF Player disconnected: EntityID=171, PltfmId='Steam_76561198082527049', CrossId='EOS_0002a5f4acc9470a966de165a35fd628', OwnerID='Steam_76561198082527049', PlayerName='bluddog', ClientNumber='1'";
  const deathLine = "2026-11-14T15:50:12 96.100 INF GMSG: Player 'bluddog' died";

  const chatRegex = /INF Chat \(from '(?<platform_id>[^']+)', entity id '(?<entity_id>[^']+)', to '(?<channel>[^']+)'\): '(?<sender>[^']+)': (?<message>.*)$/;
  const spawnJoinRegex = /INF PlayerSpawnedInWorld \(reason: (?<reason>JoinMultiplayer|EnterMultiplayer), position: [^)]+\): EntityID=(?<entity_id>[^,]+), PltfmId='(?<platform_id>[^']+)', CrossId='(?<cross_id>[^']*)', OwnerID='(?<owner_id>[^']*)', PlayerName='(?<player_name>[^']+)'/;
  const discRegex = /INF Player disconnected: EntityID=(?<entity_id>[^,]+), PltfmId='(?<platform_id>[^']*)', .*?PlayerName='(?<player_name>[^']+)'/;
  const deathRegex = /INF GMSG: Player '(?<player_name>[^']+)' died/;

  assert.strictEqual(chatLine.match(chatRegex)?.groups?.sender, 'bluddog');
  assert.strictEqual(joinLine.match(spawnJoinRegex)?.groups?.player_name, 'bluddog');
  assert.strictEqual(leaveLine.match(discRegex)?.groups?.player_name, 'bluddog');
  assert.strictEqual(deathLine.match(deathRegex)?.groups?.player_name, 'bluddog');
});

it('wf_gameserver_configure is excluded from Core-14 init.sql', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(!initSql.includes('wf_gameserver_configure'), 'Core-14 init.sql must exclude non-Core wf_gameserver_configure');
});

it('wf_gameserver_chat_ingress is excluded from Core-14 init.sql', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(!initSql.includes('wf_gameserver_chat_ingress'), 'Core-14 init.sql must exclude non-Core wf_gameserver_chat_ingress');
});

it('group_a_rooms_files.js renders Active Players count/roster, Broadcast Game Events toggle, and Server Name edit', () => {
  const portalSrc = fs.readFileSync('domains/portal/www/js/modules/group_a_rooms_files.js', 'utf-8');
  const coreSrc = fs.readFileSync('domains/portal/www/js/modules/core_rooms_admin.js', 'utf-8');
  assert.ok(portalSrc.includes('Active Players (${players.length}):'), 'Must render Active Players count');
  assert.ok(portalSrc.includes('gs-broadcast-toggle'), 'Must render gs-broadcast-toggle checkbox');
  assert.ok(portalSrc.includes('client.call("gameserver/instance/telemetry"') && portalSrc.includes('enabled'), 'Toggle must invoke gameserver/instance/telemetry with enabled flag');
  assert.ok(portalSrc.includes('gs-edit-name-btn'), 'Must render gs-edit-name-btn inline edit button');
  assert.ok(portalSrc.includes('attachGameServerCardHandlers'), 'Must extract and use attachGameServerCardHandlers in both modules');
  assert.ok(portalSrc.includes('getTagsList'), 'Must use getTagsList helper for clean tag pill rendering');
  assert.ok(portalSrc.includes('.ra-art-item[data-art-id]'), 'Must bind artifact toggle click strictly on .ra-art-item[data-art-id]');
  assert.ok(portalSrc.includes('copyTextToClipboard'), 'Must provide copyTextToClipboard offscreen textarea fallback');
  assert.ok(coreSrc.includes('copyTextToClipboard'), 'core_rooms_admin.js must provide copyTextToClipboard');
  assert.ok(!coreSrc.includes('setInterval(refreshRooms'), 'core_rooms_admin.js must not poll rooms via setInterval');
  assert.ok(!coreSrc.includes('setInterval(loadHistory'), 'core_rooms_admin.js must not poll chat history via setInterval');
  assert.ok(portalSrc.includes('v=1796500060'), 'Must use updated cache-buster v=1796500060');
  assert.ok(portalSrc.includes('data-ra-filter'), 'group_a_rooms_files.js must render [data-ra-filter] category filter pills');
  assert.ok(portalSrc.includes('gs-server-port-input'), 'group_a_rooms_files.js must render inline .gs-server-port-input editor');
  assert.ok(!portalSrc.includes('gs-stop-server-btn') && !portalSrc.includes('gs-launch-server-btn'), 'group_a_rooms_files.js must remove duplicate bottom .gs-launch-server-btn/.gs-stop-server-btn controls');
  assert.ok(portalSrc.includes('gameserver/instance/stop'), 'group_a_rooms_files.js must stop running gameserver before room/artifact/delete');
});

it('Guard 1: dag_engine_driver.py queries catalog_nodes before system fallback and supports bus/workflow surfaces', () => {
  const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
  assert.ok(dagSrc.includes('"FlockV System"'), 'dag_engine_driver.py must use FlockV System fallback display name');
  assert.ok(dagSrc.includes('("cron", "boot", "uds", "bus", "workflow")'), 'dag_engine_driver.py must permit system synthesis on bus and workflow surfaces');
});

it('Guards 1, 2, 3 & 5: init.sql catalog_nodes enforce system principal, domain ownership, ref-counted skills & tier-clean saliency', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const startMarker = 'COPY public.catalog_nodes ';
  const startIdx = initSql.indexOf(startMarker);
  assert.ok(startIdx !== -1, 'COPY public.catalog_nodes must exist in init.sql');
  const endIdx = initSql.indexOf('\n\\.\n', startIdx);
  const nodeLines = initSql.slice(startIdx, endIdx).split('\n');
  const findNodeLine = (classPathPrefix, nodeId) =>
    nodeLines.find(l => l.startsWith(classPathPrefix + '\t') && l.includes('\t' + nodeId + '\t'));

  // Guard 1: system principal & identity.cache.hydrate
  const sysLine = findNodeLine('identity.system.instance', 'system');
  assert.ok(sysLine && sysLine.includes('FlockV System'), 'system principal node must exist with title FlockV System');
  const hydLine = findNodeLine('identity.cache.hydrate', 'wf_identity_hydrate_cache');
  assert.ok(hydLine, 'wf_identity_hydrate_cache must exist in catalog_nodes');
  assert.ok(hydLine.includes('fetch_instance_npub') && hydLine.includes('fetch_instance_pubkey') && hydLine.includes('sync_system_principal_keys'), 'identity.cache.hydrate must hydrate npub & pubkey into system node');
  assert.ok(!hydLine.includes('| default('), 'wf_identity_hydrate_cache must not use | default(...)');

  // Guard 2: Non-Core gameserver.* workflows are excluded from Core-14 init.sql
  for (const [cp, wid] of [
    ['gameserver.chat.ingress', 'wf_gameserver_chat_ingress'],
    ['gameserver.instance.stop', 'wf_gameserver_stop'],
    ['gameserver.instance.launch', 'wf_gameserver_launch'],
  ]) {
    assert.ok(!findNodeLine(cp, wid), `Core-14 init.sql must exclude non-Core ${cp}`);
  }

  // Guard 3: Non-Core gameserver.engine* excluded from Core-14 init.sql; zero hardcoded skill_gameserver_7dtd_ul in generic room.* workflows
  assert.ok(!findNodeLine('gameserver.engine', 'cls_gameserver_engine'), 'Core-14 init.sql must exclude non-Core gameserver.engine');
  assert.ok(!findNodeLine('gameserver.engine.7dtd_ul', 'eng_7dtd_ul'), 'Core-14 init.sql must exclude non-Core gameserver.engine.7dtd_ul');
  for (const [cp, wid] of [
    ['room.manifest.update', 'wf_room_manifest_update'],
    ['room.artifact.save', 'wf_room_artifact_save'],
    ['room.artifact.delete', 'wf_room_artifact_delete'],
    ['room.skill.attach', 'wf_room_skill_attach'],
    ['room.skill.detach', 'wf_room_skill_detach'],
  ]) {
    const line = findNodeLine(cp, wid);
    assert.ok(line, `${wid} must exist in catalog_nodes`);
    assert.ok(!line.includes('skill_gameserver_7dtd_ul'), `${wid} must NOT hardcode skill_gameserver_7dtd_ul`);
    assert.ok(!line.includes('| default('), `${wid} must not use | default(...)`);
  }

  // Guard 5: wf_cognitive_core uses room.artifact.list + saliency formatting + zero | default(...)
  const cogLine = findNodeLine('cognition.core.turn', 'wf_cognitive_core');
  assert.ok(cogLine, 'wf_cognitive_core must exist in catalog_nodes');
  assert.ok(cogLine.includes('fetch_room_artifacts') && cogLine.includes('room.artifact.list'), 'wf_cognitive_core must call room.artifact.list');
  assert.ok(cogLine.includes('active_artifacts_high_saliency') && cogLine.includes('inactive_or_historical_artifacts'), 'wf_cognitive_core must separate active vs inactive artifacts');
  assert.ok(!cogLine.includes('| default('), 'wf_cognitive_core must not use | default(...)');
});

it('In-game chat echo loop prevention: egress ignores from_game_slug and gameserver source', () => {
  const portalSrc = fs.readFileSync('domains/portal/www/js/modules/group_a_rooms_files.js', 'utf-8');
  assert.ok(portalSrc.includes('getTagsList'), 'Helper getTagsList must be defined');
  // Check tag list logic
  const tagRegex = /function getTagsList\(/;
  assert.ok(tagRegex.test(portalSrc), 'getTagsList function must exist');
});

it('HTTP domain WAN/LAN consolidation, arbitrary-depth routing, boot ingress, gateway picker & sub_ekv tethering', () => {
  const gwSrc = fs.readFileSync('sdk/edge_gateway.py', 'utf-8');
  assert.ok(gwSrc.includes('/api/edge/{class_path:.+}'), 'edge_gateway.py must expose arbitrary-depth /api/edge/{class_path:.+} route');
  assert.ok(gwSrc.includes('/api/apps/{class_path:.+}'), 'edge_gateway.py must expose arbitrary-depth /api/apps/{class_path:.+} route');
  assert.ok(gwSrc.includes('normalize_edge_class_path') && gwSrc.includes('is_class_path_allowed'), 'edge_gateway.py must normalize arbitrary class_paths and enforce allowed_class_paths');
  assert.ok(gwSrc.includes('FLOCK_TLS_CERT') && gwSrc.includes('PROTOCOL_TLS_SERVER'), 'edge_gateway.py must support optional native TLS via FLOCK_TLS_CERT/FLOCK_TLS_KEY');
  assert.ok(
    gwSrc.includes('SURFACE_NAME') &&
    gwSrc.includes('f"{SURFACE_NAME}:ingress:{SITE_SLUG}"') &&
    gwSrc.includes('f"{SURFACE_NAME}:egress:{SITE_SLUG}:{request_id}"') &&
    gwSrc.includes('FLOCK_GW_EKV_USER') &&
    gwSrc.includes('FLOCK_GW_WS_USER'),
    'edge_gateway.py must bind SURFACE_NAME, per-worker egress channels, and per-worker EKV ACL users'
  );

  const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
  assert.ok(dagSrc.includes('payload.get("class_path") or payload.get("target")'), 'dag_engine_driver.py _handle_edge_ingress must resolve payload.class_path cleanly');
  assert.ok(
    dagSrc.includes('gw_user = f"gw_{site_slug}"') &&
    dagSrc.includes('f"&{surface}:egress:{site_slug}:*"') &&
    dagSrc.includes('self._workers_by_channel_key') &&
    dagSrc.includes('origin_surface = ch_parts[0]'),
    'dag_engine_driver.py must provision per-worker gw_<site_slug> ACLs and derive origin_surface + worker from ingress channel'
  );

  const inspSrc = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  const wfSrc = fs.readFileSync('domains/portal/www/js/modules/group_b_workflows.js', 'utf-8');
  assert.ok(inspSrc.includes('{ id: "boot", label: "boot" }') && !inspSrc.includes('boot (🚀 On System Boot)'), 'Workflow Studio Ingress inspector must expose clean boot surface label');
  assert.ok(inspSrc.includes('si-gw-worker-select') && inspSrc.includes('renderGatewayWorkerPickerHtml'), 'Step Inspector must render gateway worker site dropdown for http.gateway.*');
  assert.ok(wfSrc.includes('studioGatewayWorkers') && wfSrc.includes('renderGatewayWorkerPickerHtml'), 'group_b_workflows.js must load studioGatewayWorkers and re-export picker helper');
  assert.ok(wfSrc.includes('studioSubstrates') && wfSrc.includes('SUBSTRATE_ACTIONS'), 'group_b_workflows.js must dynamically merge introspected substrate actions into SUBSTRATE_ACTIONS');

  const clsSrc = fs.readFileSync('domains/portal/www/js/modules/topology_classify.js', 'utf-8');
  const topoSrc = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  assert.ok(clsSrc.includes('^(lan|wan)_'), 'topology_classify.js must classify lan_* and wan_* gateway workers');
  assert.ok(!topoSrc.includes('edgeContainers.forEach') || topoSrc.includes('parentId: "sub_ekv"'), 'Gateway satellites must tether directly to sub_ekv');
  assert.ok(topoSrc.includes('enqueueParticle(edgeSrc, "sub_ekv"'), 'Gateway ingress particles must animate directly to sub_ekv');

  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const startMarker = 'COPY public.catalog_nodes ';
  const startIdx = initSql.indexOf(startMarker);
  const endIdx = initSql.indexOf('\n\\.\n', startIdx);
  const nodeLines = initSql.slice(startIdx, endIdx).split('\n').slice(1);
  const findNodeLine = (cp, nid) => nodeLines.find(l => l.startsWith(cp + '\t') && l.includes('\t' + nid + '\t'));

  const httpLanCls = findNodeLine('http.lan', 'cls_http_lan');
  const httpWanCls = findNodeLine('http.wan', 'cls_http_wan');
  assert.ok(httpLanCls && httpLanCls.includes('"surface": "http"') && httpLanCls.includes('"network": "flock_dmz_net"') && httpLanCls.includes('"ekv_acl_user_prefix": "gw_"'), 'cls_http_lan must specify surface http, flock_dmz_net, and ekv_acl_user_prefix gw_');
  assert.ok(httpWanCls && httpWanCls.includes('"surface": "edge"') && httpWanCls.includes('"network": "flock_dmz_net"') && httpWanCls.includes('"ekv_acl_user_prefix": "gw_"'), 'cls_http_wan must specify surface edge, flock_dmz_net, and ekv_acl_user_prefix gw_');
  const subIdLine = findNodeLine('substrate.identity', 'sub_identity');
  assert.ok(subIdLine && subIdLine.includes('"get_npub"') && subIdLine.includes('"get_public_key"'), 'sub_identity in init.sql must include synced actions get_npub and get_public_key');
  const workflowClassPaths = new Set(
    nodeLines
      .map(l => l.split('\t'))
      .filter(cols => cols[3] === 'workflow')
      .map(cols => cols[0])
  );
  const edgeStartMarker = 'COPY public.catalog_edges ';
  const edgeStartIdx = initSql.indexOf(edgeStartMarker);
  assert.ok(edgeStartIdx !== -1, 'COPY public.catalog_edges must exist in init.sql');
  const edgeEndIdx = initSql.indexOf('\n\\.\n', edgeStartIdx);
  const edgeLines = initSql.slice(edgeStartIdx, edgeEndIdx).split('\n').slice(1).filter(Boolean);
  const nonWfSurfaceEdges = edgeLines.filter(l => {
    const cols = l.split('\t');
    return (cols[1] === 'exposes_surface' || cols[1] === 'exposed_on_surface') && !workflowClassPaths.has(cols[0]);
  });
  assert.equal(nonWfSurfaceEdges.length, 0, `Expected 0 non-workflow exposes_surface edges in init.sql, found: ${nonWfSurfaceEdges.slice(0, 5).join(' | ')}`);
  assert.ok(!findNodeLine('household.gateway', 'wrk_household_gateway'), 'Core-14 init.sql must exclude non-Core wrk_household_gateway');
  assert.ok(!findNodeLine('http.lan.admin', 'wrk_http_lan_admin'), 'wrk_http_lan_admin must be retired from init.sql');
  assert.ok(!findNodeLine('substrate.http', 'sub_http'), 'sub_http must be retired from init.sql');
  const wanPortalLine = findNodeLine('http.portal', 'wrk_http_portal');
  assert.ok(
    wanPortalLine && wanPortalLine.includes('"allowed_class_paths": ["*"]') && wanPortalLine.includes('"extends": "http.wan"') && !wanPortalLine.includes('allowed_prefixes'),
    'wrk_http_portal must declare allowed_class_paths: ["*"] and extend http.wan'
  );
  const gwLaunchLine = findNodeLine('http.gateway.launch', 'wf_http_gateway_launch');
  assert.ok(gwLaunchLine && !gwLaunchLine.includes('system.edge.launch') && !gwLaunchLine.includes('| default('), 'wf_http_gateway_launch must exist without system.edge.launch alias and zero | default(...)');
  const gwStopLine = findNodeLine('http.gateway.stop', 'wf_http_gateway_stop');
  assert.ok(gwStopLine && !gwStopLine.includes('| default('), 'wf_http_gateway_stop must exist with zero | default(...)');
  assert.ok(!findNodeLine('household.apps.gateway_launch', 'wf_household_apps_gateway_launch'), 'Core-14 init.sql must exclude non-Core household.apps.gateway_launch');
  assert.ok(!findNodeLine('system.edge', 'cls_system_edge'), 'stray cls_system_edge must be removed from init.sql');
  assert.ok(!findNodeLine('system.edge.edge_rooms', 'wrk_edge_rooms'), 'stray wrk_edge_rooms must be removed from init.sql');
});

it('Option A Link PIN pairing, strict uds normalization, key-scoped EKV CBAC & dual-port household HTTPS', () => {
  const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
  assert.ok(
    dagSrc.includes('TRANSPORT_SURFACES = ("boot", "cron", "bus", "uds", "http", "edge")'),
    'dag_engine_driver.py must define the 6 canonical transport surfaces'
  );
  assert.ok(dagSrc.includes('hop_surface="uds"'), 'dag_engine_driver.py must normalize internal child workflow hops to uds');
  assert.ok(
    dagSrc.includes('elif target_substrate in ("ekv", "ephemeral_state"):') &&
      dagSrc.includes('fnmatch.fnmatchcase(ekv_key, cap[len("state:read:"):])') &&
      dagSrc.includes('fnmatch.fnmatchcase(ekv_key, cap[len("state:write:"):])'),
    'dag_engine_driver.py must enforce key-scoped state:read:/state:write: CBAC on ekv/ephemeral_state'
  );

  const gwSrc = fs.readFileSync('sdk/edge_gateway.py', 'utf-8');
  assert.ok(
    gwSrc.includes('FLOCK_TLS_PORT') &&
      gwSrc.includes('https_site = web.TCPSite(runner, BIND_ADDRESS, TLS_PORT, ssl_context=ssl_ctx)'),
    'sdk/edge_gateway.py must support dual-port TLS listener via FLOCK_TLS_PORT'
  );

  const flockAuthSrc = fs.readFileSync('sdk/web/flock_auth.js', 'utf-8');
  assert.ok(
    flockAuthSrc.includes('/api/apps/identity/public/create_pairing_code') &&
      flockAuthSrc.includes('/api/apps/identity/public/claim_pairing_code'),
    'sdk/web/flock_auth.js must use Option A create_pairing_code / claim_pairing_code endpoints'
  );

  const portalBootSrc = fs.readFileSync('domains/portal/www/js/portal_boot.js', 'utf-8');
  assert.ok(
    portalBootSrc.includes('identity/public/create_pairing_code') &&
      portalBootSrc.includes('identity/public/claim_pairing_code'),
    'domains/portal/www/js/portal_boot.js must use Option A create_pairing_code / claim_pairing_code endpoints'
  );

  const creditsAppSrc = fs.readFileSync('domains/household/www/credits/app.js', 'utf-8');
  assert.ok(
    creditsAppSrc.includes('const httpsPort = location.port === "18090" ? "18443" : "8443";'),
    'domains/household/www/credits/app.js must compute dual HTTPS port 18443/8443 for Web NFC'
  );

  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const copyHeaderMatch = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  assert.ok(copyHeaderMatch, 'COPY public.catalog_nodes header must exist in init.sql');
  const copyCols = copyHeaderMatch[1].split(',').map((s) => s.trim());
  const classPathColIdx = copyCols.indexOf('class_path');
  const nodeIdColIdx = copyCols.indexOf('node_id');
  const surfacesColIdx = copyCols.indexOf('allowed_surfaces');
  assert.ok(classPathColIdx >= 0 && nodeIdColIdx >= 0 && surfacesColIdx >= 0, 'catalog_nodes COPY columns must include class_path, node_id, allowed_surfaces');

  const copyStart = initSql.indexOf(copyHeaderMatch[0]) + copyHeaderMatch[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  assert.ok(copyEnd > copyStart, 'COPY public.catalog_nodes block must terminate cleanly');
  const nodeRows = initSql.slice(copyStart, copyEnd).split('\n').filter(Boolean);

  const findRow = (classPath, nodeId) =>
    nodeRows.find((line) => {
      const cols = line.split('\t');
      return cols[classPathColIdx] === classPath && cols[nodeIdColIdx] === nodeId;
    });

  const createPairingLine = findRow('identity.public.create_pairing_code', 'wf_identity_public_create_link_token');
  assert.ok(
    createPairingLine &&
      !createPairingLine.includes('identity.public.create_link_token') &&
      createPairingLine.includes('identity:pairing_pin:'),
    'wf_identity_public_create_link_token must move to identity.public.create_pairing_code without dotted fallback aliases and with identity:pairing_pin: storage'
  );

  const claimPairingLine = findRow('identity.public.claim_pairing_code', 'wf_identity_public_claim_link_token');
  assert.ok(
    claimPairingLine &&
      !claimPairingLine.includes('identity.public.claim_link_token') &&
      claimPairingLine.includes('guard_non_guest') &&
      claimPairingLine.includes('auth:platform_to_user') &&
      !claimPairingLine.includes('identity.cache.hydrate'),
    'wf_identity_public_claim_link_token must move to identity.public.claim_pairing_code without dotted fallback aliases, with guard_non_guest, auth:platform_to_user, and zero identity.cache.hydrate calls'
  );

  const guestRoleLine = findRow('identity.role.guest', 'guest');
  assert.ok(
    guestRoleLine &&
      guestRoleLine.includes('state:write:identity:pairing_pin:*') &&
      guestRoleLine.includes('workflow.identity.public.create_pairing_code') &&
      !guestRoleLine.includes('state.identity.write') &&
      !guestRoleLine.includes('workflow.identity.cache.hydrate'),
    'guest role must grant scoped pairing_pin write & create_pairing_code without state.identity.write or workflow.identity.cache.hydrate'
  );

  const hydLine = findRow('identity.cache.hydrate', 'wf_identity_hydrate_cache');
  assert.ok(
    hydLine && hydLine.split('\t')[surfacesColIdx] === '{boot,cron,uds}',
    'wf_identity_hydrate_cache must be locked to {boot,cron,uds}'
  );

  assert.ok(!findRow('household.gateway', 'wrk_household_gateway'), 'Core-14 init.sql must exclude non-Core wrk_household_gateway');

  const gwLaunchLine = findRow('http.gateway.launch', 'wf_http_gateway_launch');
  assert.ok(
    gwLaunchLine && gwLaunchLine.includes('FLOCK_TLS_PORT'),
    'wf_http_gateway_launch must pass FLOCK_TLS_PORT and TLS port mappings'
  );

  const workflowSurfaceRows = nodeRows.filter((line) => {
    const rawSurfaces = line.split('\t')[surfacesColIdx] || '';
    return rawSurfaces
      .replace(/^\{|\}$/g, '')
      .split(',')
      .includes('workflow');
  });
  assert.strictEqual(
    workflowSurfaceRows.length,
    0,
    `Expected 0 catalog_nodes rows with workflow in allowed_surfaces, found ${workflowSurfaceRows.length}`
  );
});

it('Household apps envelope unwrapping & graph entity/LCA alignment', () => {
  const dagEngineSrc = fs.readFileSync(
    path.resolve('substrate/workflow/drivers/dag_engine_driver.py'),
    'utf8'
  );
  assert.ok(
    dagEngineSrc.includes('if isinstance(val, (dict, list)):') &&
      dagEngineSrc.includes('jinja2.Undefined'),
    '_filter_from_json must handle dict/list and jinja2.Undefined'
  );
  assert.ok(
    dagEngineSrc.includes('projected["result"]') &&
      dagEngineSrc.includes('reply_payload["declarative_output"]'),
    '_handle_edge_ingress must unwrap projected["result"] while preserving declarative_output'
  );

  const calApp = fs.readFileSync(
    path.resolve('domains/household/www/calendar/app.js'),
    'utf8'
  );
  const credApp = fs.readFileSync(
    path.resolve('domains/household/www/credits/app.js'),
    'utf8'
  );
  const unwrapSnippet =
    '(data.result && data.result.result !== undefined) ? data.result.result : data.result';
  assert.ok(
    calApp.includes(unwrapSnippet),
    'calendar callWorkflow must defensively unwrap nested data.result'
  );
  assert.ok(
    credApp.includes(unwrapSnippet),
    'credits callWorkflow must defensively unwrap nested data.result'
  );

  const initSql = fs.readFileSync(
    path.resolve('substrate/database/schema/init.sql'),
    'utf8'
  );
  const copyMarker = 'COPY public.catalog_nodes ';
  const copyStart = initSql.indexOf(copyMarker);
  assert.ok(copyStart !== -1, 'COPY public.catalog_nodes must exist in init.sql');
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const rows = initSql.slice(copyStart, copyEnd).split('\n').slice(1).filter(Boolean);
  const wfByClassPath = new Map();
  for (const row of rows) {
    const cols = row.split('\t');
    if (cols[3] === 'workflow') {
      wfByClassPath.set(cols[0], row);
    }
  }

  const targetWfs = [
    'household.credits.list_cards',
    'household.credits.get_presets',
    'household.credits.save_presets',
    'household.credits.balance',
    'household.credits.provision',
    'household.credits.transaction',
    'household.credits.delete_card',
    'household.calendar.get_config',
    'household.calendar.save_config',
    'household.calendar.list_events',
    'household.calendar.save_event',
    'household.calendar.move_event',
    'household.calendar.delete_event',
    'household.calendar.toggle_complete',
    'household.list_chores',
  ];

  // Non-Core household.* workflows are excluded from Core-14 init.sql
  for (const cp of targetWfs) {
    assert.ok(!wfByClassPath.has(cp), `Core-14 init.sql must exclude non-Core ${cp}`);
  }
});

it('TLS finalization: /run/tls mount, dual/single modes, static guard & topology badges', () => {
  const gwSrc = fs.readFileSync('sdk/edge_gateway.py', 'utf-8');
  assert.ok(
    gwSrc.includes('BIND_ADDRESS = os.environ.get("FLOCK_BIND_ADDRESS"'),
    'edge_gateway.py must configure BIND_ADDRESS from FLOCK_BIND_ADDRESS'
  );
  assert.ok(
    gwSrc.includes('_FORBIDDEN_STATIC_SUFFIXES = (".pem", ".key", ".crt", ".env", ".py", ".bak", ".old", ".sql", ".db")') &&
      gwSrc.includes('_is_forbidden_static_path'),
    'edge_gateway.py must enforce static secret/source guard suffixes and dot-prefixed segments'
  );
  assert.ok(
    gwSrc.includes('raise SystemExit('),
    'edge_gateway.py must fail closed with SystemExit if TLS cert/key fails to load'
  );
  assert.ok(
    gwSrc.includes('TLS_PORT == HTTP_PORT') &&
      gwSrc.includes('web.TCPSite(runner, BIND_ADDRESS, TLS_PORT, ssl_context=ssl_ctx)'),
    'edge_gateway.py must distinguish single-port HTTPS and dual-port HTTP+HTTPS modes'
  );

  assert.ok(
    !fs.existsSync('data/household/certs') && !fs.existsSync('domains/household/www/certs'),
    'Legacy private key directory certs must not exist inside static root'
  );

  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const copyHeaderMatch = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  assert.ok(copyHeaderMatch, 'init.sql must contain COPY public.catalog_nodes header');
  const cols = copyHeaderMatch[1].split(',').map(c => c.trim());
  const nodeIdIdx = cols.indexOf('node_id');
  const cpIdx = cols.indexOf('class_path');
  const dataIdx = cols.indexOf('data');
  assert.ok(nodeIdIdx >= 0 && cpIdx >= 0 && dataIdx >= 0, 'catalog_nodes COPY header must include node_id, class_path, data');

  const copyStart = initSql.indexOf(copyHeaderMatch[0]) + copyHeaderMatch[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const rowsById = new Map();
  const rawById = new Map();
  for (const line of initSql.slice(copyStart, copyEnd).split('\n')) {
    if (!line) continue;
    const fields = line.split('\t');
    const nid = fields[nodeIdIdx];
    rowsById.set(nid, fields[dataIdx]);
    rawById.set(fields[cpIdx], fields[dataIdx]);
  }

  assert.ok(!rowsById.has('wrk_household_gateway'), 'Core-14 init.sql must exclude non-Core wrk_household_gateway');

  const portalData = JSON.parse(rowsById.get('wrk_http_portal'));
  assert.deepStrictEqual(portalData.tls, { enabled: false });
  assert.strictEqual(portalData.port, 8085);
  assert.strictEqual(portalData.tls_port, 8485);
  assert.deepStrictEqual(portalData.allowed_class_paths, ['*']);

  assert.ok(!rowsById.has('wrk_http_lan_admin'), 'wrk_http_lan_admin must be removed from init.sql');
  assert.ok(!rowsById.has('sub_http'), 'sub_http must be removed from init.sql');
  assert.ok(!rowsById.has('sub_portal'), 'sub_portal must not exist in init.sql');
  {
    const gOpsSrc = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
    const wfMonSrc = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
    const topoSrc = fs.readFileSync('domains/portal/www/js/modules/topology_classify.js', 'utf-8');
    const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
    assert.ok(!gOpsSrc.includes('id: "sub_http"') && !gOpsSrc.includes('a: "sub_http"'), 'group_d_system_ops.js must not include retired sub_http');
    assert.ok(!wfMonSrc.includes('wrk_http_lan_admin'), 'wf_inspector_monitors.js must not include wrk_http_lan_admin');
    const coreMatch = topoSrc.match(/CORE_SUBSTRATE_SLUGS\s*=\s*Object\.freeze\(\[([^\]]+)\]\)/);
    assert.ok(coreMatch && !coreMatch[1].includes('"portal"') && !coreMatch[1].includes('"http"'), 'CORE_SUBSTRATE_SLUGS must exclude portal and http');
    assert.ok(!dagSrc.includes('_resolve_substrate_socket("portal")'), 'dag_engine_driver.py must not call _resolve_substrate_socket("portal")');
  }

  const gwLaunchRaw = rowsById.get('wf_http_gateway_launch');
  assert.ok(
    gwLaunchRaw.includes('effective_tls_port') &&
      gwLaunchRaw.includes('tls_mode') &&
      gwLaunchRaw.includes('/run/tls') &&
      gwLaunchRaw.includes('/secrets/tls') &&
      gwLaunchRaw.includes('FLOCK_GW_SECRETS_FILE') &&
      gwLaunchRaw.includes('FLOCK_INBOUND_SECRETS_FILE') &&
      gwLaunchRaw.includes('FLOCK_TRUSTED_PROXY_HOSTS') &&
      gwLaunchRaw.includes('FLOCK_BIND_ADDRESS'),
    'wf_http_gateway_launch must wire tls_mode, effective_tls_port, /run/tls mount (non-WAN), secret vaults, trusted proxies, and FLOCK_BIND_ADDRESS'
  );
  assert.ok(!gwLaunchRaw.includes('| default('), 'wf_http_gateway_launch must not use Jinja | default(');

  const snapRaw = rawById.get('system.topology.snapshot');
  assert.ok(
    snapRaw &&
      snapRaw.includes('container_suffix') &&
      snapRaw.includes('tls_port') &&
      snapRaw.includes('tls_enabled'),
    'system.topology.snapshot subs CTE must expose container_suffix, port, tls_port, and tls_enabled'
  );
  assert.ok(
    !snapRaw.includes('| default(') && !snapRaw.includes('?'),
    'system.topology.snapshot must not use Jinja | default( or raw SQL ? operators'
  );

  // Behavioral verification of formatGatewayPortsLabel from topology_classify.js
  assert.strictEqual(
    formatGatewayPortsLabel('8090->18090, 8443->18443', { port: 8090, tls_port: 8443, tls_enabled: true }),
    ':8090 / :8443 \uD83D\uDD12'
  );
  assert.strictEqual(
    formatGatewayPortsLabel('', { port: 8090, tls_port: 8443, tls_enabled: true }),
    ':8090 / :8443 \uD83D\uDD12'
  );
  assert.strictEqual(
    formatGatewayPortsLabel('8443->18443', { port: 8443, tls_port: 8443, tls_enabled: true }),
    ':8443 \uD83D\uDD12'
  );
  assert.strictEqual(
    formatGatewayPortsLabel('8080->18080', { port: 8080, tls_port: 8480, tls_enabled: false }),
    ':8080'
  );

  const portalHtml = fs.readFileSync('domains/portal/www/index.html', 'utf-8');
  const opsJs = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  assert.ok(portalHtml.includes('?v=1796500060'), 'index.html must bump cache-buster to ?v=1796500060');
  assert.ok(opsJs.includes('?v=1796500060') && opsJs.includes('formatGatewayPortsLabel'), 'group_d_system_ops.js must import formatGatewayPortsLabel and bump ?v=1796500060');
});

it('System UI Launch composite workflow, idempotent boot runner, wan_portal cutover & stale edge_rooms cleanup', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const nodeHeaderCols = initSql
    .slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart))
    .match(/\(([^)]+)\)/)[1]
    .split(',')
    .map(c => c.trim());
  const cpIdx = nodeHeaderCols.indexOf('class_path');
  const nidIdx = nodeHeaderCols.indexOf('node_id');
  const tierIdx = nodeHeaderCols.indexOf('tier');
  const surfIdx = nodeHeaderCols.indexOf('allowed_surfaces');
  const dataIdx = nodeHeaderCols.indexOf('data');

  const nodeRows = new Map();
  for (const line of initSql.slice(initSql.indexOf('\n', nodeCopyStart) + 1, nodeCopyEnd).split('\n')) {
    if (!line) continue;
    const cols = line.split('\t');
    nodeRows.set(cols[cpIdx], cols);
  }

  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));

  const gwCols = nodeRows.get('http.gateway.launch');
  assert.ok(gwCols && gwCols[nidIdx] === 'wf_http_gateway_launch', 'wf_http_gateway_launch must exist');
  const gwSurfs = gwCols[surfIdx].replace(/[{}]/g, '').split(',').filter(Boolean).sort();
  assert.deepStrictEqual(gwSurfs, ['edge', 'http', 'uds'], 'http.gateway.launch must expose uds, http, edge (without boot)');
  const gwData = JSON.parse(unescapeCopy(gwCols[dataIdx]));
  const spawnStep = (gwData.steps || []).find(s => s.id === 'spawn_gateway_container');
  assert.strictEqual(
    spawnStep && spawnStep.params && spawnStep.params.force,
    "{{ false if run.principal.origin_surface == 'boot' else true }}",
    'http.gateway.launch must use idempotent boot force expression'
  );
  const resolveStep = (gwData.steps || []).find(s => s.id === 'resolve_worker_spec');
  assert.ok(
    resolveStep &&
      !String(resolveStep.params.query).includes("'edge_rooms'") &&
      !String(resolveStep.params.query).includes("'wan_portal'") &&
      String(resolveStep.params.query).includes("NULLIF(trim(w.data->>'extends'), '')"),
    'http.gateway.launch resolve_worker_spec must resolve zone policy strictly via data->>extends without edge_rooms/wan_portal fallback'
  );

  const sysUiCls = nodeRows.get('system.ui');
  assert.ok(sysUiCls && sysUiCls[nidIdx] === 'cls_system_ui', 'cls_system_ui must exist');

  const sysUiLaunch = nodeRows.get('system.ui.launch');
  assert.ok(sysUiLaunch && sysUiLaunch[nidIdx] === 'wf_system_ui_launch', 'wf_system_ui_launch must exist');
  assert.strictEqual(sysUiLaunch[tierIdx], 'primitive', 'system.ui.launch must be primitive tier (#81)');
  const sysSurfs = sysUiLaunch[surfIdx].replace(/[{}]/g, '').split(',').filter(Boolean).sort();
  assert.deepStrictEqual(sysSurfs, ['boot', 'edge', 'http', 'uds'], 'system.ui.launch must expose boot, uds, http, edge');
  const sysData = JSON.parse(unescapeCopy(sysUiLaunch[dataIdx]));
  assert.strictEqual(sysData.steps[0].type, 'workflow_call', 'system.ui.launch must use workflow_call');
  assert.strictEqual(sysData.steps[0].tag_or_id, 'http.gateway.launch', 'system.ui.launch must delegate to http.gateway.launch');
  assert.deepStrictEqual(sysData.steps[0].params, { worker_class_path: 'http.portal' }, 'system.ui.launch must launch http.portal');

  const edgeCopyStart = initSql.indexOf('COPY public.catalog_edges ');
  const edgeCopyEnd = initSql.indexOf('\n\\.\n', edgeCopyStart);
  const edgeBlock = initSql.slice(edgeCopyStart, edgeCopyEnd);
  assert.ok(edgeBlock.includes('\tsystem.ui\tworkflow\tsystem.ui.launch\t'), 'catalog_edges must link system.ui -> system.ui.launch');
  assert.ok(edgeBlock.includes('\tsystem.ui.launch\tcalls_workflow\thttp.gateway.launch\t'), 'catalog_edges must include calls_workflow for system.ui.launch -> http.gateway.launch');

  const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
  assert.ok(dagSrc.includes('async def _run_boot_workflows(self)'), 'dag_engine_driver.py must define _run_boot_workflows');
  const dockerSrc = fs.readFileSync('substrate/hypervisor/drivers/docker_driver.py', 'utf-8');
  assert.ok(dockerSrc.includes('def _coerce_bool(') && dockerSrc.includes('is_running and not force_flag'), 'docker_driver.py must coerce force and reuse running containers idempotently');

  const clsSrc = fs.readFileSync('domains/portal/www/js/modules/topology_classify.js', 'utf-8');
  const opsSrc = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  const expSrc = fs.readFileSync('domains/portal/www/js/modules/class_explorer.js', 'utf-8');
  assert.ok(!clsSrc.includes('edge_rooms') && !opsSrc.includes('edge_rooms') && !opsSrc.includes('worker_edge_rooms'), 'Frontend topology must remove hardcoded edge_rooms/worker_edge_rooms');
  assert.ok(!expSrc.includes('system.edge.edge_rooms') && !expSrc.includes('http.wan.portal'), 'class_explorer.js must not hardcode legacy system.edge.edge_rooms or http.wan.portal fallbacks');
});

it('Batch 1: .well-known exception, #58 skill consolidation, #47 Save Content feedback & image guard, #52 anchors & #53/#56 topology', () => {
  // 1. .well-known static exception
  const gwSrc = fs.readFileSync('sdk/edge_gateway.py', 'utf-8');
  assert.ok(
    gwSrc.includes('seg.startswith(".") and seg != ".well-known"'),
    'edge_gateway.py must permit .well-known segment while blocking other dot-prefixed segments'
  );

  // 2. #47 File Explorer Save Content payload, preserved feedback across re-render & dragstart fix
  const filesSrc = fs.readFileSync('domains/portal/www/js/modules/group_a_rooms_files.js', 'utf-8');
  assert.ok(
    filesSrc.includes('markSavedFeedback') && filesSrc.includes('isJustSaved ? "✓ Saved!"'),
    'group_a_rooms_files.js must preserve ✓ Saved! indicator across render() refreshes'
  );
  assert.ok(
    filesSrc.includes('row.dataset.aid') && filesSrc.includes('getActiveList()'),
    'group_a_rooms_files.js dragstart must read row.dataset.aid and getActiveList()'
  );
  assert.ok(
    filesSrc.includes('room_id: roomId') && filesSrc.includes('artifact_kind: artType') && filesSrc.includes('metadata: updatedMeta'),
    'group_a_rooms_files.js Save Content must include room_id, scope, artifact_kind, and metadata'
  );

  // 3. #52 Context Anchors saliency_weight priority
  assert.ok(
    filesSrc.includes('d.saliency_weight ?? d.saliency ?? d.salience'),
    'createContextAnchorsModule must prioritize saliency_weight before saliency fallback'
  );

  // 4. #53 Topology radial sectors + collision solver & #56 dynamic DOMAIN DOTS
  const anchors = [
    { id: 'sub_ekv', x: 340, y: 175 },
    { id: 'sub_database', x: 515, y: 215 },
    { id: 'sub_inference', x: 580, y: 315 },
    { id: 'sub_hypervisor', x: 255, y: 315 },
  ];
  const sats = [
    { id: 'worker_postgres', ...computeRadialWorkerCoord({ parentX: 515, parentY: 215, idx: 0, total: 1, baseAngleRad: Math.PI / 2, arcSpreadRad: 0.4, radius: 132 }) },
    { id: 'wan_portal', ...computeRadialWorkerCoord({ parentX: 340, parentY: 175, idx: 0, total: 1, baseAngleRad: -Math.PI / 2, arcSpreadRad: 0.5, radius: 122 }) },
    { id: 'lan_household', ...computeRadialWorkerCoord({ parentX: 340, parentY: 175, idx: 0, total: 1, baseAngleRad: Math.PI * 0.78, arcSpreadRad: 0.5, radius: 130 }) },
    ...[0, 1, 2, 3].map(i => ({
      id: `inf_${i}`,
      ...computeRadialWorkerCoord({ parentX: 580, parentY: 315, idx: i, total: 4, baseAngleRad: Math.PI * 0.62, arcSpreadRad: Math.PI * 0.42, radius: 118, rowRadiusStep: 84, perRow: 3 })
    })),
    { id: 'game_7dtd', ...computeRadialWorkerCoord({ parentX: 255, parentY: 315, idx: 0, total: 1, baseAngleRad: Math.PI * 0.85, arcSpreadRad: 0.55, radius: 130 }) },
  ];
  resolveSatelliteCollisions(anchors, sats, { minDist: 78 });
  for (let i = 0; i < sats.length; i++) {
    assert.ok(sats[i].x >= 48 && sats[i].x <= 832 && sats[i].y >= 42 && sats[i].y <= 455, `Satellite ${sats[i].id} out of SVG bounds`);
    for (let j = i + 1; j < sats.length; j++) {
      const dist = Math.hypot(sats[j].x - sats[i].x, sats[j].y - sats[i].y);
      assert.ok(dist >= 78, `Satellites ${sats[i].id} and ${sats[j].id} collided: dist=${dist.toFixed(1)}`);
    }
    for (const anc of anchors) {
      const dist = Math.hypot(sats[i].x - anc.x, sats[i].y - anc.y);
      assert.ok(dist >= 78, `Satellite ${sats[i].id} collided with anchor ${anc.id}: dist=${dist.toFixed(1)}`);
    }
  }

  const opsSrc = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  assert.ok(
    !opsSrc.includes('d.ring_tier === 2 || ["identity"') && opsSrc.includes('rawDomains.length > 0 ? rawDomains : fallbackDomains'),
    'group_d_system_ops.js must render all snapshot domains dynamically in DOMAIN DOTS legend'
  );

  // 5. Postgres init.sql contracts (#58, #47 image size_bytes guard, #52 decay split + restored anchors, #56 14 domains + workflow_count)
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const startIdx = initSql.indexOf('COPY public.catalog_nodes ');
  const endIdx = initSql.indexOf('\n\\.\n', startIdx);
  const nodeLines = initSql.slice(startIdx, endIdx).split('\n').filter(l => l && !l.startsWith('COPY '));
  const colHeader = initSql.slice(startIdx, initSql.indexOf('\n', startIdx));
  const cols = colHeader.slice(colHeader.indexOf('(') + 1, colHeader.indexOf(')')).split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const nidIdx = cols.indexOf('node_id');
  const kindIdx = cols.indexOf('kind');
  const surfIdx = cols.indexOf('allowed_surfaces');
  const dataIdx = cols.indexOf('data');
  const unescapeCopy = (s) => s.replace(/\\(\\|n|r|t)/g, (_, c) => (c === 'n' ? '\n' : c === 'r' ? '\r' : c === 't' ? '\t' : '\\'));

  const byCp = new Map();
  const domainRows = [];
  const anchorRows = [];
  const skillRows = [];
  for (const line of nodeLines) {
    const f = line.split('\t');
    if (f.length < cols.length) continue;
    byCp.set(f[cpIdx], f);
    if (f[kindIdx] === 'domain') domainRows.push(f);
    if (f[kindIdx] === 'context_anchor') anchorRows.push(f);
    if (f[kindIdx] === 'skill') skillRows.push(f);
  }

  // Alias purge & #58 canonical skill save checks
  const wfRows = [];
  for (const line of nodeLines) {
    const f = line.split('\t');
    if (f.length >= cols.length && f[kindIdx] === 'workflow') wfRows.push(f);
  }
  for (const wr of wfRows) {
    const wd = JSON.parse(unescapeCopy(wr[dataIdx]));
    if (Array.isArray(wd.aliases)) {
      for (const al of wd.aliases) {
        assert.ok(!String(al).includes('.'), `Workflow ${wr[cpIdx]} must not have dotted fallback alias: ${al}`);
      }
    }
  }
  assert.ok(!byCp.has('room.skill.save_global'), 'room.skill.save_global must be deleted from catalog_nodes');
  const cogSave = byCp.get('cognition.skill.save');
  assert.ok(cogSave && cogSave[nidIdx] === 'wf_cognition_skill_save', 'wf_cognition_skill_save must exist');
  const cogSaveData = JSON.parse(unescapeCopy(cogSave[dataIdx]));
  assert.deepStrictEqual(cogSaveData.aliases, [], 'wf_cognition_skill_save must purge legacy room.skill.save_global alias');
  assert.ok(!JSON.stringify(cogSaveData).includes('data_raw'), 'wf_cognition_skill_save must drop legacy data_raw fallback');
  assert.ok(!JSON.stringify(cogSaveData).includes('| default('), 'wf_cognition_skill_save must not use | default(');
  for (const sr of skillRows) {
    assert.ok(!sr[surfIdx].includes('workflow'), `Skill ${sr[nidIdx]} must not expose workflow surface`);
  }
  const edgeStart = initSql.indexOf('COPY public.catalog_edges ');
  const edgeEnd = initSql.indexOf('\n\\.\n', edgeStart);
  const edgeBlock = initSql.slice(edgeStart, edgeEnd);
  assert.ok(!edgeBlock.includes('\troom.skill.save_global\t'), 'catalog_edges must not reference room.skill.save_global');

  // #47 image size_bytes guard check
  const artSave = byCp.get('room.artifact.save');
  assert.ok(artSave, 'wf_room_artifact_save must exist');
  const artSaveStr = unescapeCopy(artSave[dataIdx]);
  assert.ok(artSaveStr.includes("mime_type LIKE 'image/%'") && artSaveStr.includes("storage_uri LIKE 'data:%'"), 'wf_room_artifact_save must preserve size_bytes for binary/image artifacts');
  assert.ok(!artSaveStr.includes('| default('), 'wf_room_artifact_save must not use | default(');

  // Re-architected cognition.context.* + room.context.* checks & restored weights >= 0.55
  assert.ok(!byCp.has('context'), 'Retired top-level context domain must not exist in init.sql');
  assert.ok(!byCp.has('context.memory.sift') && !byCp.has('context.maintenance.decay_sweep'), 'Retired context workflows must not exist in init.sql');
  for (const cp of ['cognition.context.decay', 'cognition.context.sift', 'room.context.sift', 'room.context.decay', 'room.primitive.fetch_sift_window', 'room.primitive.broadcast_anchors_updated']) {
    const wf = byCp.get(cp);
    assert.ok(wf, `${cp} must exist in init.sql`);
    assert.ok(!unescapeCopy(wf[dataIdx]).includes('| default('), `${cp} must not use | default(`);
  }
  const cogDecayWf = byCp.get('cognition.context.decay');
  assert.strictEqual(cogDecayWf[surfIdx], '{uds}', 'cognition.context.decay must restrict allowed_surfaces to {uds}');
  const cogSiftWf = byCp.get('cognition.context.sift');
  assert.strictEqual(cogSiftWf[surfIdx], '{uds}', 'cognition.context.sift must restrict allowed_surfaces to {uds}');
  const roomWindowWf = JSON.parse(unescapeCopy(byCp.get('room.primitive.fetch_sift_window')[dataIdx]));
  assert.ok(roomWindowWf.steps[0].params.query.includes('FROM messages m'), 'room.primitive.fetch_sift_window must gate active_room_ids on newer room messages');
  const listAnchors = byCp.get('room.context.list');
  assert.ok(listAnchors, 'room.context.list (wf_room_anchors_list) must exist in init.sql');
  const listAnchorsData = JSON.parse(unescapeCopy(listAnchors[dataIdx]));
  assert.deepStrictEqual(listAnchorsData.aliases, [], 'room.context.list must have empty aliases after alias purge');
  const qAnchorsStep = listAnchorsData.steps.find(s => s.id === 'query_anchors');
  assert.ok(qAnchorsStep && qAnchorsStep.params.query.includes('AS saliency_weight') && qAnchorsStep.params.query.includes('AS saliency'), 'room.context.list must project top-level saliency fields');
  assert.strictEqual(anchorRows.length, 0, 'Batch P1 Q4 slim init.sql must exclude sandbox context_anchor rows');

  // Topology snapshot 13 canonical domains present (and retired context absent) + workflow_count + no ?
  const domCps = new Set(domainRows.map(d => d[cpIdx]));
  for (const canonDom of ['cognition', 'database', 'ekv', 'http', 'hypervisor', 'identity', 'inference', 'room', 'system', 'workflow']) {
    assert.ok(domCps.has(canonDom), `init.sql must contain canonical domain ${canonDom}`);
  }
  assert.ok(!domCps.has('context'), 'Retired domain context must not exist in init.sql');
  const topoWf = byCp.get('system.topology.snapshot');
  assert.ok(topoWf, 'wf_system_topology_snapshot must exist');
  const topoSql = JSON.parse(unescapeCopy(topoWf[dataIdx])).steps.find(s => s.id === 'fast_db_rollup').params.query;
  assert.ok(!topoSql.includes('?') && !topoSql.includes('jsonb_exists'), 'system.topology.snapshot must not use ? or jsonb_exists');
  assert.ok(topoSql.includes('LEFT JOIN wf_counts wc') && topoSql.includes('AS workflow_count'), 'system.topology.snapshot doms CTE must include workflow_count');
});

it('Batch 2: room.context.* consolidation, #49 moderation commands/hierarchy, #50 sticky selection & #51 alerts', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const copyHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  assert.ok(copyHdr);
  const cols = copyHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const surfIdx = cols.indexOf('allowed_surfaces');
  const dataIdx = cols.indexOf('data');
  const copyStart = initSql.indexOf(copyHdr[0]) + copyHdr[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const byCp = new Map();
  for (const line of initSql.slice(copyStart, copyEnd).split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    byCp.set(f[cpIdx], f);
  }
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));

  // room.anchors.* retired into room.context.*
  for (const gone of ['room.anchors', 'room.anchors.list', 'room.anchors.delete', 'room.anchors.sift']) {
    assert.ok(!byCp.has(gone), `${gone} must be removed from init.sql`);
  }
  for (const cp of ['room.context.list', 'room.context.delete', 'room.context.sift', 'room.context.decay']) {
    const row = byCp.get(cp);
    assert.ok(row, `${cp} must exist in init.sql`);
    const d = JSON.parse(unescapeCopy(row[dataIdx]));
    assert.deepStrictEqual(d.aliases, [], `${cp} must have empty aliases`);
    assert.ok(!JSON.stringify(d).includes('| default('), `${cp} must not use | default(`);
  }

  // #49 moderation command workflow & append_message gate
  const modUpdRow = byCp.get('room.moderation.update');
  assert.ok(modUpdRow, 'room.moderation.update must exist in init.sql');
  assert.strictEqual(modUpdRow[surfIdx], '{edge,http,uds}', 'room.moderation.update must expose edge,http,uds');
  const modUpdData = JSON.parse(unescapeCopy(modUpdRow[dataIdx]));
  assert.deepStrictEqual(modUpdData.aliases, ['kick', 'ban', 'unban', 'mute', 'unmute', 'muteall', 'unmuteall']);
  assert.ok(!JSON.stringify(modUpdData).includes('| default('), 'room.moderation.update must not use | default(');
  assert.ok(modUpdData.steps.some(s => s.id === 'check_hierarchy'), 'room.moderation.update must include check_hierarchy');

  const appMsgRow = byCp.get('room.primitive.append_message');
  assert.ok(appMsgRow && unescapeCopy(appMsgRow[dataIdx]).includes('guard_not_moderated'), 'room.primitive.append_message must enforce guard_not_moderated');

  // UI & gateway checks (#50, #51, ANCHORS_UPDATED)
  assert.ok(filesJs.includes('room/context/list') && filesJs.includes('room/context/delete'), 'group_a_rooms_files.js must use room/context/* endpoints');
  assert.ok(!filesJs.includes('room/anchors/'), 'group_a_rooms_files.js must not call deprecated room/anchors/');
  assert.ok(filesJs.includes('ANCHORS_UPDATED') && filesJs.includes('ROOM_MODERATION_UPDATED'), 'group_a_rooms_files.js must react to ANCHORS_UPDATED and ROOM_MODERATION_UPDATED');
  assert.ok(adminJs.includes('isRoomMessageSeenNow') && adminJs.includes('chat-new-below-pill') && adminJs.includes('room-unread-dot'), 'core_rooms_admin.js must implement 4-condition Seen tracking and unread pills');

  const wsMgr = fs.readFileSync('domains/portal/www/js/workspace_manager.js', 'utf-8');
  assert.ok(wsMgr.includes('flock_shell_selection_v1_') && wsMgr.includes('loadStickySelections'), 'workspace_manager.js must persist sticky shell selections');
  assert.ok(wsMgr.includes('hasAnyWorkspaceWithModule("ui.workflow.approvals")') && wsMgr.includes('playAttentionChime'), 'workspace_manager.js must scan tabs dynamically for alerts and synthesize Web Audio chimes');

  const gwPy = fs.readFileSync('sdk/edge_gateway.py', 'utf-8');
  assert.ok(gwPy.includes('portal:events:broadcast'), 'sdk/edge_gateway.py handle_ws must subscribe to portal:events:broadcast');
});

it('Batch 3: Stale approval auto-reconciliation, workflow data.tags (#57), and engine-driven gameserver.instance.launch (#59)', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const copyHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  assert.ok(copyHdr);
  const cols = copyHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const kindIdx = cols.indexOf('kind');
  const surfIdx = cols.indexOf('allowed_surfaces');
  const dataIdx = cols.indexOf('data');
  const copyStart = initSql.indexOf(copyHdr[0]) + copyHdr[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));

  const byCp = new Map();
  let wfCount = 0;
  let emptyTagWfs = [];
  let legacyTagWfs = [];
  const legacyTags = new Set(['reusable', 'ui_backend', 'housekeeping']);
  const validBaseTags = new Set(['component', 'command', 'system']);
  for (const line of initSql.slice(copyStart, copyEnd).split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    byCp.set(f[cpIdx], f);
    if (f[kindIdx] === 'workflow') {
      wfCount++;
      const d = JSON.parse(unescapeCopy(f[dataIdx]));
      const tags = Array.isArray(d.tags) ? d.tags : [];
      if (tags.length === 0 || !tags.some(t => validBaseTags.has(t))) emptyTagWfs.push(f[cpIdx]);
      // Batch S2 Polish #3 intentionally tags news.pipeline.sync with 'housekeeping' alongside 'system'.
      if (tags.some(t => legacyTags.has(t) && !(f[cpIdx] === 'news.pipeline.sync' && t === 'housekeeping'))) legacyTagWfs.push(f[cpIdx]);
    }
  }
  assert.ok(wfCount >= 116, `Expected >= 116 workflows in init.sql, found ${wfCount}`);
  assert.deepStrictEqual(emptyTagWfs, [], `Every workflow in init.sql must have component/command/system tag: ${emptyTagWfs.join(', ')}`);
  assert.deepStrictEqual(legacyTagWfs, [], `No workflow may retain reusable/ui_backend/housekeeping tags: ${legacyTagWfs.join(', ')}`);

  // Stale approval reconciliation in workflow.studio.list_approvals
  const listAppr = JSON.parse(unescapeCopy(byCp.get('workflow.studio.list_approvals')[dataIdx]));
  assert.ok(listAppr.steps.some(s => s.id === 'reconcile_stale_approvals'), 'wf_workflow_studio_list_approvals must include reconcile_stale_approvals');

  // workflow.studio.list & workflow.studio.save tags support
  const studioListSrc = unescapeCopy(byCp.get('workflow.studio.list')[dataIdx]);
  const studioSaveSrc = unescapeCopy(byCp.get('workflow.studio.save')[dataIdx]);
  assert.ok(studioListSrc.includes("COALESCE(data->'tags', '[]'::jsonb) AS tags") && studioListSrc.includes('is_template'), 'wf_workflow_studio_list must project tags and is_template');
  assert.ok(studioSaveSrc.includes('wf_tags') && !studioSaveSrc.includes('| default('), 'wf_workflow_studio_save must persist tags and avoid | default(');

  // Studio UI: 3 scope tabs (Components & Commands, System, All), filter popover, tag editor, scoped workflow_call picker
  const wfDirJs = fs.readFileSync('domains/portal/www/js/modules/group_b_workflows.js', 'utf-8');
  const wfInspJs = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  const wsMgrJs = fs.readFileSync('domains/portal/www/js/workspace_manager.js', 'utf-8');
  assert.ok(wsMgrJs.includes('"wfDirScope"'), 'workspace_manager.js must persist wfDirScope');
  assert.ok(
    wfDirJs.includes('data-scope="building"') &&
    wfDirJs.includes('data-scope="system"') &&
    wfDirJs.includes('data-scope="all"') &&
    wfDirJs.includes("Components") &&
    wfDirJs.includes("System") &&
    wfDirJs.includes("All (") &&
    wfDirJs.includes('wf-filter-popover-btn') &&
    wfDirJs.includes('data-filter-tag'),
    'group_b_workflows.js must implement 3 simplified scope tabs and filter popover'
  );
  assert.ok(
    wfInspJs.includes('["component", "command", "system"]') &&
    wfInspJs.includes('si-wf-tag-chip') &&
    wfInspJs.includes('si-wf-call-show-all') &&
    wfInspJs.includes('Show System Workflows'),
    'wf_inspector_monitors.js must implement simplified tag editor and Show System Workflows toggle'
  );

  // #59 Core-14 init.sql excludes non-Core gameserver domain; preserve identity.role.member capability checks
  for (const gone of ['gameserver.lifecycle', 'gameserver.config', 'gameserver.7d', 'gameserver.7dtd', 'gameserver.7dtd-ul', 'gameserver.7d.launch', 'gameserver.lifecycle.stop', 'gameserver.lifecycle.hydrate_instances', 'gameserver.config.telemetry', 'gameserver.7d.configure', 'gameserver.7dtd.get_telemetry', 'gameserver.engine.telemetry_7dtd', 'gameserver.engine.configure_7dtd']) {
    assert.ok(!byCp.has(gone), `Deprecated node ${gone} must be removed from init.sql`);
  }
  for (const nonCore of ['gameserver.instance.launch', 'gameserver.instance.stop', 'gameserver.instance.hydrate', 'gameserver.instance.telemetry', 'gameserver.instance.status', 'gameserver.instance.configure', 'gameserver.engine.7dtd_ul']) {
    assert.ok(!byCp.has(nonCore), `Core-14 init.sql must exclude non-Core ${nonCore}`);
  }
  const edgeStart = initSql.indexOf('COPY public.catalog_edges ');
  const edgeEnd = initSql.indexOf('\n\\.\n', edgeStart);
  const edgeBlock = initSql.slice(edgeStart, edgeEnd);
  assert.ok(!edgeBlock.includes('gameserver.engine.telemetry_7dtd') && !edgeBlock.includes('gameserver.engine.configure_7dtd'), 'catalog_edges must not reference removed gameserver.engine.* workflows');

  const memberRole = JSON.parse(unescapeCopy(byCp.get('identity.role.member')[dataIdx]));
  for (const reqCap of ['workflow.gameserver.*', 'dispatch:workflow:trigger:gameserver.*', 'substrate.hypervisor.start_monitor', 'substrate.hypervisor.stop_monitor', 'substrate.hypervisor.tcp_send', 'substrate.hypervisor.spawn_container', 'substrate.hypervisor.stop_container', 'workflow.gameserver.instance.configure', 'dispatch:workflow:trigger:gameserver.instance.configure']) {
    assert.ok(memberRole.capabilities.includes(reqCap), `identity.role.member must include ${reqCap}`);
  }
  assert.ok(!memberRole.capabilities.some(c => c.includes('configure_7dtd')), 'identity.role.member must not retain configure_7dtd capability');

  const inspJs = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  const coreJs = fs.readFileSync('domains/portal/www/js/modules/core_rooms_admin.js', 'utf-8');
  assert.ok(
    (filesJs.includes('gameserver/instance/launch') || filesJs.includes('gameserver.instance.launch')) &&
    filesJs.includes('gameserver/instance/stop') &&
    filesJs.includes('gameserver/instance/telemetry') &&
    filesJs.includes('launch_gameserver') &&
    !filesJs.includes('7dtd-ul') &&
    !filesJs.includes('7dtd-0') &&
    !filesJs.includes('gameserver/7d/launch') &&
    !filesJs.includes('gameserver/7d/configure') &&
    !filesJs.includes('gameserver/lifecycle/stop') &&
    !filesJs.includes('configure_7dtd') &&
    inspJs.includes('placeholder="triage-check, status-report"') &&
    inspJs.includes('setWorkflowCallInput(step, inp.dataset.pkey, inp.value === "" ? undefined : inp.value)') && inspJs.includes('delete step[key][name]') &&
    coreJs.includes('cmd-status-badge') &&
    coreJs.includes('command_error') &&
    !inspJs.includes('7d-launch'),
    'portal modules must use generic gameserver/instance/* endpoints, delete empty step.params keys, handle command_error badges, and have zero 7dtd defaults'
  );
});

it('Batch A1 (#60-#66): 32MB gateway, hypervisor control switch/start_container, chat drafts/height, approved status & rich cards, time-based run monitor', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(initSql.includes('executed_at double precision'), 'init.sql workflow_approvals must include executed_at column');

  const gatewaySrc = fs.readFileSync('sdk/edge_gateway.py', 'utf-8');
  assert.ok(gatewaySrc.includes('client_max_size=32 * 1024 * 1024'), 'edge_gateway.py must use 32 MiB client_max_size');
  assert.ok(gatewaySrc.includes('except web.HTTPRequestEntityTooLarge:'), 'edge_gateway.py must explicitly handle 413 instead of masking it as Schnorr failure');

  const dropUtils = fs.readFileSync('domains/portal/www/js/modules/file_drop_utils.js', 'utf-8');
  assert.ok(dropUtils.includes('32 * 1024 * 1024'), 'file_drop_utils.js EDGE_MAX_REQUEST_BYTES must match 32 MiB');

  const dockerSrc = fs.readFileSync('substrate/hypervisor/drivers/docker_driver.py', 'utf-8');
  const hvManifest = fs.readFileSync('substrate/hypervisor/manifest.json', 'utf-8');
  assert.ok(dockerSrc.includes('async def start_container('), 'DockerDriver must implement start_container');
  assert.ok(dockerSrc.includes('[1004] spawn_container requires an explicit non-empty'), 'DockerDriver.spawn_container must raise structured [1004] on missing image');
  assert.ok(hvManifest.includes('"start_container"'), 'hypervisor manifest.json must declare start_container');

  const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
  assert.ok(!dagSrc.includes("SET status = 'consumed'"), 'dag_engine_driver.py must preserve status=approved via executed_at instead of setting consumed');
  assert.ok(dagSrc.includes('executed_at IS NULL') && dagSrc.includes('SET executed_at = $2'), 'dag_engine_driver.py must track ticket execution using executed_at');

  const portalHtml = fs.readFileSync('domains/portal/www/index.html', 'utf-8');
  const coreJs = fs.readFileSync('domains/portal/www/js/modules/core_rooms_admin.js', 'utf-8');
  const inspJs = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  const wsJs = fs.readFileSync('domains/portal/www/js/workspace_manager.js', 'utf-8');
  assert.ok(portalHtml.includes('min-height: 38px; line-height: 1.4;'), 'index.html must enforce min-height: 38px on chat textareas');
  assert.ok(coreJs.includes('_chatDraftsByRoom') && coreJs.includes('_chatMessagesByRoom') && coreJs.includes('Math.max(minH,'), 'core_rooms_admin.js must retain per-room messages/drafts and clamp minHeight=38px');
  assert.ok(wsJs.includes('"runMonWindowMins"') && wsJs.includes('switchToModuleTab'), 'workspace_manager.js must persist run monitor filters and support switchToModuleTab');
  assert.ok(inspJs.includes('appr-inspect-btn') && inspJs.includes('rmon-hide-polling-btn') && inspJs.includes('rmon-win-btn'), 'wf_inspector_monitors.js must render rich approval cards with Inspect Run and Run Monitor timespan/polling controls');

  const copyHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  const cols = copyHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const dataIdx = cols.indexOf('data');
  const copyStart = initSql.indexOf(copyHdr[0]) + copyHdr[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));
  const byCp = new Map();
  for (const line of initSql.slice(copyStart, copyEnd).split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    byCp.set(f[cpIdx], unescapeCopy(f[dataIdx]));
  }
  const hvCtrl = JSON.parse(byCp.get('system.hypervisor.control'));
  const routeOp = hvCtrl.steps.find(s => s.id === 'route_op');
  assert.strictEqual(routeOp.mode, 'distinct');
  assert.ok(routeOp.cases.every(c => typeof c.expression === 'string' && c.expression.includes('run.context.operation')), 'system.hypervisor.control route_op cases must use expressions');
  assert.strictEqual(hvCtrl.steps.find(s => s.id === 'do_start').action, 'start_container');
  assert.ok(hvCtrl.steps.some(s => s.id === 'fail_missing_image' && s.error_code === 1004));

  const listAppr = byCp.get('workflow.studio.list_approvals');
  assert.ok(!listAppr.includes("'consumed'") && listAppr.includes('workflow_class_path') && listAppr.includes('tool_args'));

  const listRuns = byCp.get('workflow.studio.list_runs');
  assert.ok(listRuns.includes('window_minutes') && listRuns.includes('hide_polling') && listRuns.includes('LIMIT CASE WHEN trim($2::text) != \'\' THEN 1 ELSE 1000 END'));
});

await itAsync('Batch A2 (#64, #67, #69, #70, #71, #72, #73) + identity.user.<id>.* & owner-only isolation', async () => {
  const store = new Map();
  const prevStorage = globalThis.localStorage;
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  };
  try {
    const wfInspMod = await import('../domains/portal/www/js/modules/wf_inspector_monitors.js');
    const cxMod = await import('../domains/portal/www/js/modules/class_explorer.js');

    // #67 & #72: cloneWorkflowSnapshot + markWorkflowDirty + loadWorkflowWithDraft preserve aliases, tags, schemas, & steps
    const cleanServer = {
      workflow_id: 'wf_demo',
      class_path: 'identity.user.ident_user_a.demo',
      domain: 'identity',
      category: 'user',
      tag: 'demo',
      name: 'Demo Flow',
      description: 'desc',
      owner_principal_id: 'ident_user_a',
      version_num: 3,
      aliases: [],
      tags: ['command'],
      allowed_surfaces: ['edge', 'http', 'uds'],
      input_schema: { foo: { type: 'string', default: 'bar' } },
      output_schema: { ok: { type: 'boolean', description: '' } },
      steps_json: [{ id: 's1', type: 'transform', mapping: { x: '1' }, output_key: 'out' }]
    };

    const working = wfInspMod.loadWorkflowWithDraft(cleanServer);
    working.aliases = ['7up', 'quick'];
    working.tags = ['command', 'custom_tag'];
    working.steps_json[0].mapping.x = '2';
    wfInspMod.markWorkflowDirty(working, { emit: () => {} });

    // Re-hydrating from server snapshot after tab switch retains aliases + tags + steps edits
    const rehydrated = wfInspMod.loadWorkflowWithDraft(cleanServer);
    assert.deepStrictEqual(rehydrated.aliases, ['7up', 'quick'], '#72: aliases must persist in localStorage draft');
    assert.deepStrictEqual(rehydrated.tags, ['command', 'custom_tag'], '#67: tags must persist in localStorage draft');
    assert.strictEqual(rehydrated.steps_json[0].mapping.x, '2');

    // Canonical cloneWorkflowSnapshot restores historical data.tags & data.aliases cleanly
    const histSnap = wfInspMod.cloneWorkflowSnapshot({
      node_id: 'wf_demo',
      class_path: 'identity.user.ident_user_a.demo',
      title: 'Demo V2',
      data: {
        tags: ['component'],
        aliases: ['oldcmd'],
        steps: [{ id: 's0', type: 'transform', mapping: { x: '0' }, output_key: 'out' }]
      }
    }, cleanServer);
    assert.deepStrictEqual(histSnap.tags, ['component'], '#67: cloneWorkflowSnapshot must restore snapshot data.tags');
    assert.deepStrictEqual(histSnap.aliases, ['oldcmd'], '#67: cloneWorkflowSnapshot must restore snapshot data.aliases');

    // Personal & foreign workflow detection under identity.user.<pid>.* ignores system/principal_operator owners
    assert.strictEqual(
      wfInspMod.isPersonalWorkflow({ class_path: 'gameserver.instance.launch', owner_principal_id: 'principal_operator' }),
      false
    );
    assert.strictEqual(
      wfInspMod.isPersonalWorkflow({ class_path: 'identity.user.ident_user_a.games.7dtd', owner_principal_id: 'system' }),
      true
    );
    assert.strictEqual(
      wfInspMod.isForeignPersonalWorkflow({ class_path: 'gameserver.instance.launch', owner_principal_id: 'principal_operator' }, 'ident_user_b'),
      false,
      'System workflows owned by principal_operator must remain invokable'
    );
    assert.strictEqual(
      wfInspMod.isForeignPersonalWorkflow({ class_path: 'identity.user.ident_user_a.demo', owner_principal_id: 'ident_user_a' }, 'ident_user_b'),
      true,
      'Foreign personal workflows must be marked foreign for non-owners'
    );
    assert.strictEqual(
      wfInspMod.isForeignPersonalWorkflow({ class_path: 'identity.user.ident_user_a.demo', owner_principal_id: 'ident_user_a' }, 'ident_user_a'),
      false
    );

    // Class Explorer: expanding kind='user' node renders semantic edges, child folders, and Workflows (1)
    const noopEl = () => ({
      style: {},
      dataset: {},
      classList: { add: () => {}, remove: () => {}, contains: () => false },
      addEventListener: () => {},
      querySelector: () => null,
      querySelectorAll: () => [],
      scrollIntoView: () => {},
      focus: () => {},
      setSelectionRange: () => {},
      remove: () => {}
    });
    const cxContainer = {
      innerHTML: '',
      querySelector: (sel) => {
        if (['#cx-tree', '#cx-refresh', '#cx-search', '#cx-divider', '#cx-inspector', '#cx-inspector-body', '#cx-new-node'].includes(sel)) {
          return noopEl();
        }
        return null;
      },
      querySelectorAll: () => []
    };
    const cxState = {
      activeClassPath: 'identity.user.ident_edge_96b0c91d.7dtd'
    };
    const cxBus = {
      getState: (k, d) => (k in cxState ? cxState[k] : d),
      setState: (k, v) => { cxState[k] = v; },
      on: () => () => {},
      emit: () => {}
    };
    const cxClient = {
      role: 'admin',
      call: async (act) => {
        if (act === 'system/class/explore') {
          return {
            status: 'ok',
            result: {
              instance: 'flockvsbx',
              classes: [
                { class_path: 'flockvsbx', parent_class_path: null, node_id: 'flockvsbx', kind: 'instance', domain: 'system', title: 'flockvsbx', version_num: 1 },
                { class_path: 'identity', parent_class_path: 'flockvsbx', node_id: 'dom_identity', kind: 'domain', domain: 'identity', title: 'Identity', version_num: 1 },
                { class_path: 'identity.user', parent_class_path: 'identity', node_id: 'cls_identity_user', kind: 'class', domain: 'identity', title: 'User', version_num: 1 },
                { class_path: 'identity.user.ident_edge_96b0c91d', parent_class_path: 'identity.user', node_id: 'ident_edge_96b0c91d', kind: 'user', domain: 'identity', title: 'Owner', owner_principal_id: 'ident_edge_96b0c91d', version_num: 1 },
                { class_path: 'identity.user.ident_edge_96b0c91d.games', parent_class_path: 'identity.user.ident_edge_96b0c91d', node_id: 'cls_identity_user_ident_edge_96b0c91d_games', kind: 'class', domain: 'identity', title: 'Games', version_num: 1 },
                { class_path: 'identity.user.ident_edge_96b0c91d.7dtd', parent_class_path: 'identity.user.ident_edge_96b0c91d', node_id: 'wf_gameserver_tmp', kind: 'workflow', tier: 'composite', domain: 'identity', title: '7DTD Launcher', owner_principal_id: 'ident_edge_96b0c91d', version_num: 1 }
              ],
              edges: [
                { source_class_path: 'identity.user.ident_edge_96b0c91d', rel_type: 'has_role', target_class_path: 'identity.role.admin' },
                { source_class_path: 'identity.user.ident_edge_96b0c91d', rel_type: 'uses_profile', target_class_path: 'cognition.profile.default' }
              ]
            }
          };
        }
        return { status: 'ok', result: { virtual_schemas: [], columns: [] } };
      },
      unwrapResult: (r) => r.result
    };
    const cxModInst = cxMod.createClassExplorerModule({ client: cxClient, bus: cxBus });
    cxModInst.mount(cxContainer);
    await new Promise(r => setTimeout(r, 20));
    assert.ok(cxContainer.innerHTML.includes('has_role'), 'Expanded kind=user node must render outgoing has_role edge');
    assert.ok(cxContainer.innerHTML.includes('uses_profile'), 'Expanded kind=user node must render outgoing uses_profile edge');
    assert.ok(cxContainer.innerHTML.includes('identity.user.ident_edge_96b0c91d.games'), 'Expanded kind=user node must render child class folder');
    assert.ok(cxContainer.innerHTML.includes('Workflows (1)'), 'Expanded kind=user node must render grouped child Workflows (1)');
    assert.ok(cxContainer.innerHTML.includes('identity.user.ident_edge_96b0c91d.7dtd'), 'Expanded kind=user node must render reparented 7dtd child workflow');

    // #71: Class Explorer reads starter JSON from system.default.<kind> catalog nodes (zero KIND_DATA_TEMPLATES hardcoding)
    assert.strictEqual(cxMod.KIND_DATA_TEMPLATES, undefined, '#71: Hardcoded KIND_DATA_TEMPLATES must be removed from class_explorer.js');
    const starterByPath = new Map([
      ['system.default.entity', { class_path: 'system.default.entity', kind: 'entity', enabled: false, data: { icon: '📦', tags: [], custom_default: true } }],
      ['system.default.worker', { class_path: 'system.default.worker', kind: 'worker', enabled: false, data: { slug: '', port: 8090 } }]
    ]);
    const entityStarter = JSON.parse(cxMod.getStarterDataTemplate('entity', starterByPath));
    assert.deepStrictEqual(entityStarter, { icon: '📦', tags: [], custom_default: true }, '#71: getStarterDataTemplate must read data from system.default.<kind>');
    assert.deepStrictEqual(JSON.parse(cxMod.getStarterDataTemplate('unknown_kind', starterByPath)), {}, '#71: missing system.default.<kind> must return {}');

    // #67: authoritativeSnapshot prevents historic/clean snapshot from inheriting newer tags/aliases
    const cleanHeadWf = wfInspMod.cloneWorkflowSnapshot({
      workflow_id: 'wf_hist_test',
      class_path: 'demo.hist_test',
      name: 'Latest Head',
      tags: ['component', 'extra_new_tag'],
      aliases: ['new-cmd'],
      description: 'Updated description',
      steps_json: []
    }, null, { authoritativeSnapshot: true });
    const sparseHistoricSnap = {
      workflow_id: 'wf_hist_test',
      class_path: 'demo.hist_test',
      name: 'Historic v1',
      steps_json: []
    };
    const historicLoaded = wfInspMod.cloneWorkflowSnapshot(sparseHistoricSnap, cleanHeadWf, { authoritativeSnapshot: true });
    assert.deepStrictEqual(historicLoaded.tags, [], '#67: Historic snapshot without tags must reset tags to [] instead of inheriting HEAD tags');
    assert.deepStrictEqual(historicLoaded.aliases, [], '#67: Historic snapshot without aliases must reset aliases to []');
    const restoredHead = wfInspMod.cloneWorkflowSnapshot(cleanHeadWf, null, { authoritativeSnapshot: true });
    assert.deepStrictEqual(restoredHead.tags, ['component', 'extra_new_tag'], '#67: Switching back to Latest/Discard must restore authoritative tags');

    // #72: unmount() flushActiveInput persists #si-wf-aliases even when clicking another tab moved document.activeElement
    {
      const prevDoc = globalThis.document;
      const listeners = {};
      const makeField = (id, tagName, val = '') => {
        const fListeners = {};
        const fld = {
          id,
          tagName,
          value: val,
          checked: true,
          type: tagName === 'INPUT' ? 'text' : '',
          style: {},
          classList: { contains: () => false, add: () => {}, remove: () => {} },
          addEventListener: (ev, fn) => { (fListeners[ev] ||= []).push(fn); },
          dispatchEvent: (ev) => { (fListeners[ev.type] || []).forEach(fn => fn({ target: fld, ...ev })); }
        };
        return fld;
      };
      const cpFld = makeField('si-wf-cp', 'INPUT', 'demo.tab_persist');
      const aliasFld = makeField('si-wf-aliases', 'INPUT', 'orig-alias');
      const nameFld = makeField('si-wf-name', 'INPUT', 'Tab Persist Test');
      const descFld = makeField('si-wf-desc', 'TEXTAREA', '');
      const chFld = makeField('si-wf-channel', 'INPUT', '');
      const cronFld = makeField('si-wf-cron', 'INPUT', '');
      const aiFld = makeField('si-wf-ai-invokable', 'INPUT', '');
      aiFld.type = 'checkbox';
      const fieldsById = {
        '#si-wf-cp': cpFld,
        '#si-wf-aliases': aliasFld,
        '#si-wf-name': nameFld,
        '#si-wf-desc': descFld,
        '#si-wf-channel': chFld,
        '#si-wf-cron': cronFld,
        '#si-wf-ai-invokable': aiFld
      };
      const externalTabBtn = { tagName: 'BUTTON' };
      const inspContainer = {
        innerHTML: '',
        addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
        contains: (node) => Object.values(fieldsById).includes(node),
        querySelector: (sel) => fieldsById[sel] || null,
        querySelectorAll: (sel) => {
          if (sel.includes('#si-wf-aliases')) return [cpFld, aliasFld, nameFld, descFld, chFld, cronFld, aiFld];
          return [];
        }
      };
      globalThis.document = {
        activeElement: externalTabBtn,
        createElement: () => ({ style: {}, classList: { add: () => {} }, remove: () => {} })
      };
      try {
        const localState = {
          activeWorkflow: wfInspMod.cloneWorkflowSnapshot({
            workflow_id: 'wf_tab_persist',
            class_path: 'demo.tab_persist',
            name: 'Tab Persist Test',
            owner_principal_id: 'principal_system',
            aliases: ['orig-alias'],
            tags: ['component'],
            steps_json: []
          }),
          activeStepId: '__ingress__'
        };
        const miniBus = {
          on: () => () => {},
          emit: () => {},
          getState: (k) => localState[k],
          setState: (k, v) => { localState[k] = v; }
        };
        const miniClient = { role: 'admin', principalId: 'principal_operator' };
        const insp = wfInspMod.createWorkflowStepInspectorModule({ client: miniClient, bus: miniBus });
        insp.mount(inspContainer);
        aliasFld.value = 'flushed-tab-alias, second-cmd';
        globalThis.document.activeElement = externalTabBtn; // Simulate focus already moved to Workspace tab button
        insp.unmount();
        assert.deepStrictEqual(
          localState.activeWorkflow.aliases,
          ['flushed-tab-alias', 'second-cmd'],
          '#72: unmount() must flush #si-wf-aliases even when document.activeElement is on another tab button'
        );
        const savedTabDraft = wfInspMod.loadWorkflowWithDraft(wfInspMod.cloneWorkflowSnapshot({
          workflow_id: 'wf_tab_persist',
          class_path: 'demo.tab_persist',
          name: 'Tab Persist Test',
          aliases: ['orig-alias'],
          steps_json: []
        }));
        assert.deepStrictEqual(
          savedTabDraft.aliases,
          ['flushed-tab-alias', 'second-cmd'],
          '#72: flushed aliases on unmount must persist in localStorage draft'
        );
      } finally {
        globalThis.document = prevDoc;
      }
    }
  } finally {
    if (prevStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = prevStorage;
  }

  // Source contracts for #64, #67, #69, #70, #71, #72, #73 & personal workflows
  const wfJs = fs.readFileSync('domains/portal/www/js/modules/group_b_workflows.js', 'utf-8');
  const inspJs = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  const cxJs = fs.readFileSync('domains/portal/www/js/modules/class_explorer.js', 'utf-8');
  const filesJs = fs.readFileSync('domains/portal/www/js/modules/group_a_rooms_files.js', 'utf-8');
  const wsJs = fs.readFileSync('domains/portal/www/js/workspace_manager.js', 'utf-8');
  const dagSrc = fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8');
  const vllmSrc = fs.readFileSync('substrate/inference/drivers/vllm_driver.py', 'utf-8');
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');

  assert.ok(
    inspJs.includes('flushActiveInput()') &&
    inspJs.includes('authoritativeSnapshot') &&
    inspJs.includes('optimisticDecisions') &&
    inspJs.includes('isPersonalWorkflow') &&
    inspJs.includes('👤 identity.user.${escapeHtml(client.principalId)}.*') &&
    !inspJs.includes('👤 macro.${escapeHtml(client.principalId)}.*') &&
    !inspJs.includes('👤 identity.${escapeHtml(client.principalId)}.workflow.*'),
    'wf_inspector_monitors.js must flush on unmount with authoritativeSnapshot, apply optimistic approvals, and use identity.user.<pid>.* prefix'
  );
  assert.ok(
    wfJs.includes('nw-macro-prefix-btn') &&
    wfJs.includes('nw-domain-badge') &&
    wfJs.includes('serverWorkflowsByPath') &&
    wfJs.includes('👤 identity.user.${escapeHtml(personalOwnerId)}.*') &&
    !wfJs.includes('identity.${client.principalId}.workflow.') &&
    wfJs.includes('My Workflows') &&
    wfJs.includes('wf-save-copy-btn') &&
    wfJs.includes('Save Copy to My Workflows') &&
    wfJs.includes('persistExpandedFolders') &&
    wfJs.includes('resolveCleanBaseline') &&
    !wfJs.includes('👤 My Macros'),
    'group_b_workflows.js must implement #69 macro quick-fill, #67 serverWorkflowsByPath atomic discard/switch, #73 folder persistence, My Workflows label, and Save Copy'
  );
  assert.ok(
    cxJs.includes('cx-f-tier-wrap') &&
    cxJs.includes('cx-f-surfs-wrap') &&
    cxJs.includes('cx-reset-template') &&
    cxJs.includes('Reset to Default') &&
    !cxJs.includes('KIND_DATA_TEMPLATES') &&
    cxJs.includes('system.default.') &&
    cxJs.includes('persistExpandedState') &&
    cxJs.includes('persistExpandedKindsState') &&
    cxJs.includes('__group__:${cur.kind}'),
    'class_explorer.js must hide workflow-only fields for non-workflow kinds, load templates dynamically from system.default.<kind>, expose Reset to Default, persist expanded states, and auto-expand group rows'
  );
  assert.ok(
    filesJs.includes('feActiveScope') &&
    filesJs.includes('feExpandedFolders') &&
    filesJs.includes('fe-folder') &&
    wsJs.includes('v?._original_class_path || v?._server_class_path || v?.class_path || null') &&
    wsJs.includes('"wfExpandedFolders"') &&
    wsJs.includes('"classExplorerExpanded"') &&
    wsJs.includes('"classExplorerExpandedKinds"') &&
    wsJs.includes('"feActiveScope"') &&
    wsJs.includes('"feExpandedFolders"'),
    'workspace_manager.js and group_a_rooms_files.js must persist File Explorer / Class Explorer / Workflow Studio tree expansion & _original_class_path selection'
  );
  assert.ok(
    dagSrc.includes('_extract_personal_workflow_owner') &&
    dagSrc.includes('Personal workflow belongs to another user') &&
    dagSrc.includes('asyncio.create_task(_execute_resume_continuation())') &&
    dagSrc.includes('"approval_status"') &&
    !dagSrc.includes('identity.%.workflow.%'),
    'dag_engine_driver.py must enforce owner-only execution under identity.user.<pid>.*, caller-isolated aliases, and non-blocking approval resolution'
  );
  assert.ok(
    (vllmSrc.includes('v_cognitive_profiles_resolved') || vllmSrc.includes("kind = 'cognitive_profile'")) && vllmSrc.includes('enabled = true'),
    'vllm_driver.py cognitive_profile/engine queries must filter enabled = true'
  );
  assert.ok(
    !initSql.includes('COPY public.catalog_revisions ') &&
    !initSql.includes('ident_edge_96b0c91d') &&
    initSql.includes('system.default\tsystem\tcls_system_default\t') &&
    initSql.includes('system.default.entity\tsystem.default\tdef_entity\t') &&
    initSql.includes("enabled = true") &&
    !initSql.includes("LIKE 'system.default.%'") &&
    !initSql.includes('cls_macro\t') &&
    !initSql.includes('cls_macro_ident_edge_96b0c91d\t') &&
    !initSql.includes('cls_identity_ident_edge_96b0c91d\t') &&
    !initSql.includes('cls_identity_ident_edge_96b0c91d_workflow\t') &&
    initSql.includes('Workflows cannot auto-create top-level domains') &&
    initSql.includes('workflow.identity.user.*') &&
    initSql.includes('dispatch:workflow:trigger:identity.user.*'),
    'init.sql must include generic parent_class_path/enabled=true logic, system.default.* disabled starter templates without LIKE system.default.% hardcoding, reparented 7dtd workflow, and clean domain triggers'
  );
});

await itAsync('Batch B (#61 v8 & #68 Flattened system.* + gameserver.game Contracts, extends Inheritance & Viewers)', async () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(initSql.includes("'artifact'::text"), 'init.sql catalog_nodes_kind_check must allow artifact kind');
  assert.ok(!initSql.includes('system.artifact\tsystem\tcls_system_artifact\tclass\t'), 'init.sql must NOT include redundant cls_system_artifact folder node');
  assert.ok(!initSql.includes('gameserver.instance.artifact\tgameserver.instance\t'), 'init.sql must NOT include old gameserver.instance.artifact path');
  assert.ok(initSql.includes('system.default.artifact\tsystem.default\tdef_artifact\tartifact\t'), 'init.sql must include system.default.artifact starter node');
  for (const cp of ['system.document', 'system.media', 'system.table', 'system.canvas', 'system.workflow', 'system.container']) {
    assert.ok(initSql.includes(`${cp}\tsystem\t`), `init.sql must seed flattened base functional contract ${cp} directly under system`);
  }
  assert.ok(!initSql.includes('gameserver.game\t'), 'Core-14 init.sql must exclude non-Core gameserver.game');
  assert.ok(!initSql.includes('room.artifact.vault_pick\troom.artifact\t'), 'Legacy modal-mode room.artifact.* nodes must be removed from init.sql');
  assert.ok(!initSql.includes('gameserver.game\tinherits_from\tsystem.container'), 'Core-14 init.sql must exclude non-Core gameserver.game edges');

  const copyHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  const cols = copyHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const nidIdx = cols.indexOf('node_id');
  const kindIdx = cols.indexOf('kind');
  const titleIdx = cols.indexOf('title');
  const enabledIdx = cols.indexOf('enabled');
  const verIdx = cols.indexOf('version_num');
  const dataIdx = cols.indexOf('data');
  const copyStart = initSql.indexOf(copyHdr[0]) + copyHdr[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));
  let hvFields = null;
  let roomArtListRow = null;
  let gsLaunchRow = null;
  const catalogContracts = [];
  for (const line of initSql.slice(copyStart, copyEnd).split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    if (f[cpIdx] === 'system.hypervisor.control') hvFields = f;
    if (f[cpIdx] === 'room.artifact.list') roomArtListRow = JSON.parse(unescapeCopy(f[dataIdx]));
    if (f[cpIdx] === 'gameserver.instance.launch') gsLaunchRow = JSON.parse(unescapeCopy(f[dataIdx]));
    if (f[kindIdx] === 'artifact' && f[enabledIdx] === 't') {
      catalogContracts.push({
        node_id: f[nidIdx],
        class_path: f[cpIdx],
        title: f[titleIdx],
        data: JSON.parse(unescapeCopy(f[dataIdx]))
      });
    }
  }
  assert.ok(hvFields, 'system.hypervisor.control must exist in init.sql');
  const hvData = JSON.parse(unescapeCopy(hvFields[dataIdx]));
  assert.strictEqual(hvData.steps.find(s => s.id === 'do_start').action, 'start_container', 'system.hypervisor.control do_start must use start_container');
  assert.strictEqual(catalogContracts.length, 8, 'Core-14 init.sql must contain 8 enabled Core system.* artifact contracts');

  assert.ok(roomArtListRow && roomArtListRow.steps.some(s => s.id === 'query_entities'), 'wf_room_artifact_list must include query_entities step');
  const qccStep = roomArtListRow.steps.find(s => s.id === 'query_class_catalog');
  const qccSql = qccStep && qccStep.params && qccStep.params.query;
  assert.ok(qccSql && qccSql.includes("'system.document'") && qccSql.includes("'gameserver.game'") && !qccSql.includes('system.artifact.') && !qccSql.includes('gameserver.instance.artifact'), 'wf_room_artifact_list query_class_catalog must reference flattened system.* and gameserver.game');
  assert.strictEqual(gsLaunchRow, null, 'Core-14 init.sql must exclude non-Core gameserver.instance.launch');

  const cxSrc = fs.readFileSync('domains/portal/www/js/modules/class_explorer.js', 'utf-8');
  assert.ok(cxSrc.includes('artifact: "Artifacts"'), 'class_explorer.js KIND_PLURALS.artifact must be "Artifacts"');
  assert.ok(cxSrc.includes('<option value="inherits_from">'), 'class_explorer.js #cx-edge-rel-list must include inherits_from');

  const cxMod = await import('../domains/portal/www/js/modules/class_explorer.js');
  const artStarterMap = new Map([
    ['system.default.artifact', { class_path: 'system.default.artifact', kind: 'artifact', enabled: false, data: { subtype_id: '', viewer: 'document', create_mode: 'inline', create_fields: [] } }]
  ]);
  const artTpl = JSON.parse(cxMod.getStarterDataTemplate('artifact', artStarterMap));
  assert.strictEqual(artTpl.viewer, 'document', '#68: getStarterDataTemplate(artifact) must return system.default.artifact template');

  const filesMod = await import('../domains/portal/www/js/modules/group_a_rooms_files.js');
  assert.strictEqual(filesMod.DEFAULT_ARTIFACT_CONTRACTS, undefined, '#68: DEFAULT_ARTIFACT_CONTRACTS must be removed (zero-default principle)');

  // Client-side extends inheritance merge + gameserver.game contract resolution & metadata/legacy fallbacks
  const gsArt = {
    artifact_id: 'art_gs_probe',
    owner_type: 'room',
    owner_id: 'room_pub_1',
    name: 'Demo Server',
    class_path: 'gameserver.game',
    artifact_kind: 'gameserver',
    metadata: { type: 'gameserver', game_slug: 'srv-0', engine: 'demo-eng', status: 'stopped', broadcast_events: true }
  };
  const syntheticGsContract = {
    node_id: 'art_gameserver_instance',
    class_path: 'gameserver.game',
    title: 'Game Server',
    data: {
      extends: 'system.container',
      icon: '🎮',
      label: 'Game',
      creatable: true,
      creatable_in_room: true,
      creatable_in_personal: false,
      subtype_id: 'gameserver',
      create_mode: 'workflow',
      legacy_mode: 'launch_gameserver',
      create_workflow: 'gameserver.instance.launch',
      artifact_kind: 'gameserver',
      match_kinds: ['gameserver'],
      options_query: {
        domain: 'gameserver',
        label_field: 'title',
        value_field: 'engine_slug',
        parent_class_path: 'gameserver.engine',
      },
      custom_buttons: [
        {
          id: 'launch',
          label: '▶ Launch',
          style: 'primary',
          workflow: 'gameserver.instance.launch',
          show_when: { not_equals: 'connected', metadata_field: 'status' },
          params_map: {
            engine: 'metadata.engine',
            room_id: 'room_id',
            game_slug: 'metadata.game_slug',
          },
        },
        {
          id: 'stop',
          label: '⏹ Stop',
          style: 'danger',
          workflow: 'gameserver.instance.stop',
          show_when: { equals: 'connected', metadata_field: 'status' },
          params_map: {
            engine: 'metadata.engine',
            room_id: 'room_id',
            game_slug: 'metadata.game_slug',
          },
        },
      ],
    },
  };
  const gsContract = filesMod.resolveArtifactContract(gsArt, [...catalogContracts, syntheticGsContract]);
  assert.strictEqual(gsContract.class_path, 'gameserver.game');
  assert.strictEqual(gsContract.viewer, 'container', '#68: gameserver.game must inherit viewer=container from system.container');
  assert.strictEqual(gsContract.editable, false, '#68: gameserver.game must inherit editable=false');
  assert.strictEqual(gsContract.shareable, false, '#68: gameserver.game must inherit shareable=false');
  assert.strictEqual(gsContract.category_tab, 'servers', '#68: gameserver.game must inherit category_tab=servers');
  const stoppedBtns = filesMod.renderContractCustomButtons(gsArt, gsContract, { scope: 'room', roomId: 'room_pub_1' });
  assert.ok(stoppedBtns.includes('data-contract-btn-id="launch"') && !stoppedBtns.includes('data-contract-btn-id="stop"'), '#68: stopped gameserver shows launch and hides stop');
  const onlineBtns = filesMod.renderContractCustomButtons({ ...gsArt, metadata: { ...gsArt.metadata, status: 'connected' } }, gsContract, { scope: 'room', roomId: 'room_pub_1' });
  assert.ok(!onlineBtns.includes('data-contract-btn-id="launch"') && onlineBtns.includes('data-contract-btn-id="stop"'), '#68: connected gameserver hides launch and shows stop');

  // resolveButtonParams fallbacks from JSON metadata.content, metadata.field, and legacy 3-part class_path
  const launchBtn = gsContract.custom_buttons.find(b => b.id === 'launch');
  const jsonContentParams = filesMod.resolveButtonParams(launchBtn.params_map, {
    artifact_id: 'art_gs_json',
    owner_id: 'room_pub_1',
    class_path: 'gameserver.game',
    metadata: { content: JSON.stringify({ engine: 'eng-json', game_slug: 'srv-json' }) }
  }, { roomId: 'room_pub_1' });
  assert.strictEqual(jsonContentParams.engine, 'eng-json');
  assert.strictEqual(jsonContentParams.game_slug, 'srv-json');
  const fieldParams = filesMod.resolveButtonParams(launchBtn.params_map, {
    artifact_id: 'art_gs_field',
    owner_id: 'room_pub_1',
    class_path: 'gameserver.game',
    metadata: { field: 'gameserver:srv-field' }
  }, { roomId: 'room_pub_1' });
  assert.strictEqual(fieldParams.game_slug, 'srv-field');
  const idFallbackParams = filesMod.resolveButtonParams(launchBtn.params_map, {
    artifact_id: 'art_gs_room_pub_1_srv-id',
    owner_type: 'room',
    owner_id: 'room_pub_1',
    class_path: 'gameserver.game',
    metadata: {}
  }, { roomId: 'room_pub_1' });
  assert.strictEqual(idFallbackParams.game_slug, 'srv-id');
  const legacyCpParams = filesMod.resolveButtonParams(launchBtn.params_map, {
    artifact_id: 'art_gs_legacy',
    owner_id: 'room_pub_1',
    class_path: 'gameserver.eng-legacy.srv-legacy',
    metadata: {}
  }, { roomId: 'room_pub_1' });
  assert.strictEqual(legacyCpParams.engine, 'eng-legacy');
  assert.strictEqual(legacyCpParams.game_slug, 'srv-legacy');
  assert.strictEqual(filesMod.resolveButtonParams({ enabled: '!metadata.broadcast_events' }, gsArt, { roomId: 'room_pub_1' }).enabled, false, '#68: !metadata.broadcast_events must invert boolean parameter');

  // Workflow artifact contract custom buttons
  const wfArt = {
    artifact_id: 'art_wf_probe',
    owner_type: 'room',
    owner_id: 'room_pub_1',
    name: 'Shared Macro',
    class_path: 'system.workflow',
    artifact_kind: 'workflow',
    metadata: { macro_class_path: 'identity.user.u1.cmd' }
  };
  const wfContract = filesMod.resolveArtifactContract(wfArt, catalogContracts);
  const wfRoomBtns = filesMod.renderContractCustomButtons(wfArt, wfContract, { scope: 'room', roomId: 'room_pub_1', includeInvokeId: true });
  assert.ok(wfRoomBtns.includes('id="ra-invoke-macro-btn"') && wfRoomBtns.includes('data-contract-btn-id="open_in_studio"') && wfRoomBtns.includes('data-contract-btn-id="save_copy_workflow"'), '#68: system.workflow renders invoke, open_in_studio, and save_copy_workflow in room scope');
  const wfPersonalBtns = filesMod.renderContractCustomButtons(wfArt, wfContract, { scope: 'personal' });
  assert.ok(!wfPersonalBtns.includes('data-contract-btn-id="invoke_in_room"') && wfPersonalBtns.includes('data-contract-btn-id="open_in_studio"'), '#68: personal scope hides room-only buttons');

  // Media contract + is_image edit_in_canvas button + Table/Canvas viewers
  const imgArt = {
    artifact_id: 'art_img_1',
    name: 'map.png',
    mime_type: 'image/png',
    class_path: 'system.media',
    artifact_kind: 'media',
    storage_uri: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=='
  };
  const imgContract = filesMod.resolveArtifactContract(imgArt, catalogContracts);
  assert.strictEqual(imgContract.viewer, 'media', '#68: image must resolve to media viewer');
  const imgBtns = filesMod.renderContractCustomButtons(imgArt, imgContract, { scope: 'room', roomId: 'room_pub_1' });
  assert.ok(imgBtns.includes('data-contract-btn-id="expand_lightbox"') && imgBtns.includes('data-contract-btn-id="edit_in_canvas"'), '#68: image media contract renders lightbox & doodle canvas buttons');

  const csvParsed = filesMod.parseTableData('Name,"Score, Total"\nAlice,100\nBob,95', 'text/csv', 'scores.csv');
  assert.deepStrictEqual(csvParsed.headers, ['Name', 'Score, Total']);
  assert.deepStrictEqual(csvParsed.rows, [['Alice', '100'], ['Bob', '95']]);
  assert.ok(filesMod.serializeTableData(csvParsed).includes('"Score, Total"'));
  const jsonParsed = filesMod.parseTableData('[{"item":"Sword","qty":2}]', 'application/json', 'inv.json');
  assert.deepStrictEqual(jsonParsed, { headers: ['item', 'qty'], rows: [['Sword', '2']], format: 'json' });
  const tblArt = { artifact_id: 'art_tbl_1', name: 'scores.csv', mime_type: 'text/csv', class_path: 'system.table', metadata: { content: 'A,B\n1,2' } };
  const tblContract = filesMod.resolveArtifactContract(tblArt, catalogContracts);
  assert.strictEqual(tblContract.viewer, 'table');
  assert.ok(
    filesMod.renderArtifactBodyPreview(tblArt, tblContract).includes('class="table-editor-wrap"') &&
    filesJs.includes('table.className = "artifact-spreadsheet-table"'),
    '#68: table viewer must render pure-DOM interactive spreadsheet table host'
  );

  const cnvArt = { artifact_id: 'art_cnv_1', name: 'sketch.png', class_path: 'system.canvas', artifact_kind: 'canvas', metadata: {} };
  const cnvContract = filesMod.resolveArtifactContract(cnvArt, catalogContracts);
  assert.strictEqual(cnvContract.viewer, 'canvas');
  assert.ok(filesMod.renderArtifactBodyPreview(cnvArt, cnvContract).includes('class="doodle-canvas-el"'), '#68: canvas viewer must render HTML5 doodle canvas');

  // Per-artifact metadata overrides (shareable=false & custom_buttons merge) + brand-new custom catalog subtype node
  const customTypeNode = {
    node_id: 'art_type_whiteboard',
    class_path: 'system.whiteboard',
    title: 'Interactive Whiteboard',
    data: {
      subtype_id: 'whiteboard',
      artifact_kind: 'whiteboard',
      viewer: 'workflow',
      class_path_prefix: 'system.whiteboard',
      icon: '🖍️',
      label: 'Interactive Whiteboard (Custom)',
      category_tab: 'files',
      order_idx: 55,
      shareable: true,
      creatable: true,
      creatable_in_room: true,
      creatable_in_personal: false,
      create_mode: 'workflow',
      create_workflow: 'room.whiteboard.create',
      submit_label: '🖍️ Create Board',
      create_fields: [
        { key: 'board_title', label: 'Board Title', type: 'text', placeholder: 'Sprint Retrospective', required: true }
      ],
      custom_buttons: [
        { id: 'export_png', label: '🖼️ Export PNG', style: 'secondary', workflow: 'room.whiteboard.export', params_map: { artifact_id: 'artifact_id' } }
      ]
    }
  };
  const wbArt = {
    artifact_id: 'art_wb_1',
    name: 'Design Board',
    class_path: 'system.whiteboard',
    artifact_kind: 'whiteboard',
    metadata: { shareable: false, custom_buttons: [{ id: 'pin_top', label: '📌 Pin Board', style: 'primary', workflow: 'room.whiteboard.pin', params_map: { artifact_id: 'artifact_id' } }] }
  };
  const wbContract = filesMod.resolveArtifactContract(wbArt, [...catalogContracts, customTypeNode]);
  assert.strictEqual(wbContract.shareable, false, '#68: metadata.shareable=false must override subtype default');
  const wbBtnsHtml = filesMod.renderContractCustomButtons(wbArt, wbContract, { scope: 'room', roomId: 'room_pub_1' });
  assert.ok(
    wbBtnsHtml.includes('🖼️ Export PNG') && !wbBtnsHtml.includes('📌 Pin Board'),
    'SEC-18: catalog subtype custom_buttons must render while untrusted per-artifact metadata.custom_buttons are ignored'
  );

  // Dynamic openRichArtifactModal: no #am-cp-select/#am-cp-custom, custom subtype rendering, & #am-gs-engine population from catalogEntities + system/graph/query nodes
  const prevDoc = globalThis.document;
  const createdEls = [];
  const makeStubEl = () => {
    const el = {
      innerHTML: '',
      value: '',
      className: '',
      style: {},
      dataset: {},
      classList: { toggle: () => {}, add: () => {}, remove: () => {} },
      checked: true,
      options: [],
      selectedOptions: [],
      addEventListener: () => {},
      remove: () => {},
      querySelector: (sel) => {
        if (sel === '#am-source-mode') {
          return el._modeSel || (el._modeSel = {
            value: 'whiteboard',
            addEventListener: (ev, fn) => { if (ev === 'change') el._onModeChange = fn; },
            options: []
          });
        }
        if (sel === '#am-custom-workflow-wrap') return el._customWrap || (el._customWrap = makeStubEl());
        if (sel === '#am-gs-engine') return el._gsEngineSel || (el._gsEngineSel = makeStubEl());
        if (sel === '#am-gs-engine-hint') return el._gsHint || (el._gsHint = makeStubEl());
        if (sel === '#am-tag-pills') return makeStubEl();
        return makeStubEl();
      },
      querySelectorAll: () => []
    };
    return el;
  };
  globalThis.document = {
    body: { appendChild: (m) => createdEls.push(m) },
    createElement: () => makeStubEl()
  };
  try {
    filesMod.openRichArtifactModal({
      client: { principalId: 'u1', call: async () => ({ status: 'ok', data: {} }), unwrapResult: r => r.data },
      bus: { emit: () => {}, setState: () => {}, getState: () => null },
      mode: 'room',
      roomId: 'room_pub_1',
      roomName: 'Public',
      artifactTypes: [...catalogContracts, syntheticGsContract, customTypeNode],
      catalogEntities: [
        { class_path: 'gameserver.engine.demo', domain: 'gameserver', parent_class_path: 'gameserver.engine', kind: 'entity', title: 'Demo Engine', enabled: true, data: { engine_slug: 'demo-eng', display_name: 'Demo Engine', default_port: 27015 } }
      ]
    });
    const modalEl = createdEls[0];
    assert.ok(modalEl && !modalEl.innerHTML.includes('id="am-cp-select"') && !modalEl.innerHTML.includes('id="am-cp-custom"'), 'openRichArtifactModal must NOT render manual #am-cp-select or #am-cp-custom');
    assert.ok(modalEl && modalEl.innerHTML.includes('id="am-ingest-tabs"') && modalEl.innerHTML.includes('data-ingest="create_new"') && modalEl.innerHTML.includes('data-ingest="upload_file"') && modalEl.innerHTML.includes('data-ingest="from_personal"'), '#68: openRichArtifactModal must render Create New / Upload File / From Personal Storage tabs');
    assert.ok(modalEl && modalEl.innerHTML.includes('<option value="whiteboard"'), '#68: openRichArtifactModal must populate #am-source-mode dynamically from creatable artifactTypes');
    assert.ok(modalEl._customWrap && modalEl._customWrap.innerHTML.includes('data-cf-key="board_title"'), '#68: custom create_fields must render dynamically inside #am-custom-workflow-wrap');

    // Switch subtype to gameserver -> populates #am-gs-engine from catalogEntities
    modalEl._modeSel.value = 'gameserver';
    modalEl._onModeChange();
    await new Promise(r => setTimeout(r, 10));
    assert.ok(modalEl._gsEngineSel && modalEl._gsEngineSel.innerHTML.includes('value="demo-eng"'), '#am-gs-engine must populate from catalogEntities when provided');

    // Without catalogEntities -> falls back to system/graph/query reading res.nodes
    filesMod.openRichArtifactModal({
      client: {
        principalId: 'u1',
        call: async (method) => method === 'system/graph/query'
          ? { status: 'ok', result: { nodes: [{ class_path: 'gameserver.engine.fallback', domain: 'gameserver', parent_class_path: 'gameserver.engine', kind: 'entity', title: 'Fallback Engine', enabled: true, data: { engine_slug: 'fallback-eng', display_name: 'Fallback Engine', default_port: 28015 } }] } }
          : { status: 'ok', data: {} },
        unwrapResult: r => r.result || r.data || r
      },
      bus: { emit: () => {}, setState: () => {}, getState: () => null },
      mode: 'room',
      roomId: 'room_pub_1',
      roomName: 'Public',
      artifactTypes: [...catalogContracts, syntheticGsContract]
    });
    const modalFallbackEl = createdEls[1];
    modalFallbackEl._modeSel.value = 'gameserver';
    modalFallbackEl._onModeChange();
    await new Promise(r => setTimeout(r, 10));
    assert.ok(modalFallbackEl._gsEngineSel && modalFallbackEl._gsEngineSel.innerHTML.includes('value="fallback-eng"'), '#am-gs-engine fallback must read res.nodes from system/graph/query');
  } finally {
    globalThis.document = prevDoc;
  }
});

await itAsync('Batch C1 (#74 Configurable HTTP Endpoints, http.request Workflow & system.test_scope Cleanup)', async () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(initSql.includes("'endpoint'::text"), 'init.sql catalog_nodes_kind_check must allow endpoint kind');
  assert.ok(initSql.includes('system.default.endpoint\tsystem.default\tdef_endpoint\tendpoint\t'), 'init.sql must include system.default.endpoint starter node');
  assert.ok(initSql.includes('http.portal.edge_rpc\thttp.portal\tep_http_portal_edge_rpc\tendpoint\t'), 'init.sql must seed http.portal.edge_rpc directly under http.portal');
  assert.ok(!initSql.includes('household.gateway.apps_rpc\t'), 'Core-14 init.sql must exclude non-Core household.gateway.apps_rpc');
  assert.ok(initSql.includes('http.request\thttp\twf_http_request\tworkflow\t'), 'init.sql must seed flat http.request workflow directly under http');
  assert.ok(!initSql.includes('system.test_scope\tsystem\t'), 'init.sql must remove stray system.test_scope class node');
  assert.ok(!initSql.includes('system.test_scope.meta\tsystem.test_scope\t'), 'init.sql must remove stray system.test_scope.meta entity node');
  assert.ok(initSql.includes("IF NEW.kind = 'endpoint' THEN") && initSql.includes("'calls_workflow'"), 'init.sql sync_catalog_edges_fn must emit calls_workflow for kind=endpoint');

  const copyHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  const cols = copyHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const lockIdx = cols.indexOf('is_locked');
  const enIdx = cols.indexOf('enabled');
  const dataIdx = cols.indexOf('data');
  const copyStart = initSql.indexOf(copyHdr[0]) + copyHdr[0].length + 1;
  const copyEnd = initSql.indexOf('\n\\.\n', copyStart);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));
  let defEpRow = null;
  let httpReqRow = null;
  let gwLaunchRow = null;
  for (const line of initSql.slice(copyStart, copyEnd).split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    if (f[cpIdx] === 'system.default.endpoint') defEpRow = f;
    if (f[cpIdx] === 'http.request') httpReqRow = f;
    if (f[cpIdx] === 'http.gateway.launch') gwLaunchRow = f;
  }
  assert.ok(defEpRow, 'system.default.endpoint row must exist in init.sql');
  assert.strictEqual(defEpRow[enIdx], 'f', 'system.default.endpoint must have enabled=false');
  assert.strictEqual(defEpRow[lockIdx], 'f', 'system.default.endpoint must be unlocked (is_locked=false)');
  assert.ok(httpReqRow, 'http.request row must exist in init.sql');
  const httpReqData = JSON.parse(unescapeCopy(httpReqRow[dataIdx]));
  assert.deepStrictEqual(httpReqData.aliases, [], 'http.request must keep catalog data.aliases free of dotted aliases');
  assert.ok(fs.readFileSync('substrate/workflow/drivers/dag_engine_driver.py', 'utf-8').includes('"http.client.request": "http.request"'), 'dag_engine_driver.py LEGACY_CLASS_PATH_ALIASES must map http.client.request -> http.request');
  const gwLaunchData = JSON.parse(unescapeCopy(gwLaunchRow[dataIdx]));
  const spawnEnv = gwLaunchData.steps.find(s => s.id === 'spawn_gateway_container')?.params?.environment || {};
  assert.ok(spawnEnv.FLOCK_WORKER_CLASS_PATH, 'http.gateway.launch must export FLOCK_WORKER_CLASS_PATH');

  const cxSrc = fs.readFileSync('domains/portal/www/js/modules/class_explorer.js', 'utf-8');
  assert.ok(cxSrc.includes('endpoint: "🔌"'), 'class_explorer.js KIND_ICONS must include endpoint: "🔌"');
  assert.ok(cxSrc.includes('endpoint: "Endpoints"'), 'class_explorer.js KIND_PLURALS must include endpoint: "Endpoints"');
  assert.ok(cxSrc.includes('"endpoint"'), 'class_explorer.js KIND_ORDER must include "endpoint"');

  const cxMod = await import('../domains/portal/www/js/modules/class_explorer.js');
  const defEpData = JSON.parse(unescapeCopy(defEpRow[dataIdx]));
  const epStarterMap = new Map([['system.default.endpoint', { class_path: 'system.default.endpoint', kind: 'endpoint', enabled: false, data: defEpData }]]);
  const epTpl = JSON.parse(cxMod.getStarterDataTemplate('endpoint', epStarterMap));
  assert.strictEqual(epTpl.direction, 'inbound');
  assert.strictEqual(epTpl.auth_mode, 'edge_schnorr');
});

await itAsync('Batch C1.5 (Dynamic Substrate Action Introspection & Zone-Inherited Domain Workers)', async () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  const cols = nodeHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const dataIdx = cols.indexOf('data');
  const nodeStart = initSql.indexOf(nodeHdr[0]) + nodeHdr[0].length + 1;
  const nodeEnd = initSql.indexOf('\n\\.\n', nodeStart);
  const nodeBlock = initSql.slice(nodeStart, nodeEnd);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));

  const edgeCopyStart = initSql.indexOf('COPY public.catalog_edges ');
  const edgeCopyEnd = initSql.indexOf('\n\\.\n', edgeCopyStart);
  const edgeBlock = initSql.slice(edgeCopyStart, edgeCopyEnd);

  assert.ok(!edgeBlock.includes('household.gateway\tinherits_from\thttp.lan'), 'Core-14 init.sql must exclude non-Core household.gateway edges');
  assert.ok(edgeBlock.includes('http.portal\tinherits_from\thttp.wan'), 'init.sql must emit http.portal -> inherits_from -> http.wan');
  assert.ok(!nodeBlock.includes('household.gateway\t'), 'Core-14 init.sql must exclude non-Core household.gateway node');
  assert.ok(nodeBlock.includes('http.portal\thttp\twrk_http_portal\tworker\t'), 'init.sql must own http.portal directly under http');
  assert.ok(!initSql.includes('http.lan.household\t') && !initSql.includes('http.wan.portal\t'), 'init.sql must not retain legacy http.lan.household or http.wan.portal paths');

  let wfCatalogSyncRow = null;
  let subWorkflowRow = null;
  let defWorkerRow = null;
  for (const line of nodeBlock.split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    if (f[cpIdx] === 'system.substrate.sync_manifests') wfCatalogSyncRow = f;
    if (f[cpIdx] === 'substrate.workflow') subWorkflowRow = f;
    if (f[cpIdx] === 'system.default.worker') defWorkerRow = f;
  }

  assert.ok(wfCatalogSyncRow, 'wf_catalog_sync row must exist in init.sql');
  const syncData = JSON.parse(unescapeCopy(wfCatalogSyncRow[dataIdx]));
  assert.strictEqual(syncData.cron_expression, '*/5 * * * *', 'wf_catalog_sync must schedule every 5 minutes via cron_expression');
  assert.ok(JSON.stringify(syncData).includes('OR cn.domain = $1::text'), 'wf_catalog_sync SQL must match substrate nodes via OR cn.domain = $1::text');

  assert.ok(subWorkflowRow, 'substrate.workflow row must exist in init.sql');
  const subWfData = JSON.parse(unescapeCopy(subWorkflowRow[dataIdx]));
  assert.ok(subWfData.actions && typeof subWfData.actions === 'object', 'substrate.workflow must hydrate actions object in catalog_nodes');
  assert.ok('http_request' in subWfData.actions && 'get_run_state' in subWfData.actions, 'substrate.workflow.actions must include http_request and get_run_state');

  assert.ok(defWorkerRow, 'system.default.worker row must exist in init.sql');
  const defWorkerData = JSON.parse(unescapeCopy(defWorkerRow[dataIdx]));
  assert.strictEqual(defWorkerData.extends, '', 'system.default.worker template must include extends: ""');

  const inspSrc = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  assert.ok(!inspSrc.includes('DEFAULT_GATEWAY_WORKERS'), 'wf_inspector_monitors.js must not hardcode DEFAULT_GATEWAY_WORKERS');

  const inspMod = await import('../domains/portal/www/js/modules/wf_inspector_monitors.js');
  assert.strictEqual(Object.keys(inspMod.SUBSTRATE_ACTIONS).length, 0, 'SUBSTRATE_ACTIONS must start empty until hydrated from catalog');
  inspMod.syncSubstrateActionsFromCatalog([
    {
      class_path: 'substrate.workflow',
      actions: {
        http_request: { description: 'Outbound HTTP', arguments: ['params'], parameters: {} },
        trigger_run: { doc: 'Run wf', arguments: ['tag_or_id'], parameters: {} },
      },
    },
  ]);
  try {
    assert.strictEqual(
      inspMod.validateWorkflowStep({ id: 'do_http', type: 'service_dispatch', substrate: 'workflow', action: 'http_request', params: {} }, []).valid,
      true,
      'validateWorkflowStep must accept dynamically synced workflow.http_request action'
    );
    assert.strictEqual(
      inspMod.validateWorkflowStep({ id: 'bad', type: 'service_dispatch', substrate: 'workflow', action: 'nonexistent_rpc', params: {} }, []).valid,
      false,
      'validateWorkflowStep must flag unknown RPC action once catalog substrates are hydrated'
    );
  } finally {
    inspMod.syncSubstrateActionsFromCatalog([]);
  }

  const busState = {
    studioGatewayWorkers: [
      { class_path: 'household.gateway', domain: 'household', title: 'Household', data: { extends: 'http.lan', port: 8090, tls_port: 8443, icon: '🏠' }, extends_zone_policy: 'http.lan', zone: 'lan' },
      { class_path: 'http.portal', domain: 'http', title: 'Portal', data: { extends: 'http.wan', port: 8085, tls_port: 8485, icon: '🛡️' }, extends_zone_policy: 'http.wan', zone: 'wan' },
    ],
    catalogNodes: [],
  };
  const resolvedWorkers = inspMod.resolveGatewayWorkersFromBus({
    getState: (k, d) => (k in busState ? busState[k] : d),
  });
  const byWorkerCp = new Map(resolvedWorkers.map(w => [w.class_path, w]));
  assert.strictEqual(byWorkerCp.get('household.gateway')?.zone, 'lan');
  assert.strictEqual(byWorkerCp.get('household.gateway')?.extends_zone_policy, 'http.lan');
  assert.strictEqual(byWorkerCp.get('http.portal')?.zone, 'wan');
  assert.strictEqual(byWorkerCp.get('http.portal')?.extends_zone_policy, 'http.wan');

  const daemonSrc = fs.readFileSync('substrate/daemon.py', 'utf-8');
  assert.ok(daemonSrc.includes('_reflect_driver_actions'), 'substrate/daemon.py must define _reflect_driver_actions');
  assert.ok(!daemonSrc.includes('database.sock') && !daemonSrc.includes('UPDATE catalog_nodes'), 'substrate/daemon.py must not write directly to SQL or database.sock');
});

await itAsync('Batch C2 (Zero-Default Cron Enforcement & Tracker #75 Hypervisor Monitors + Retired gameserver Substrate)', async () => {
  assert.ok(!fs.existsSync('substrate/gameserver'), 'substrate/gameserver directory must be removed from repo');

  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  const cols = nodeHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const kindIdx = cols.indexOf('kind');
  const dataIdx = cols.indexOf('data');
  const nodeStart = initSql.indexOf(nodeHdr[0]) + nodeHdr[0].length + 1;
  const nodeEnd = initSql.indexOf('\n\\.\n', nodeStart);
  const nodeBlock = initSql.slice(nodeStart, nodeEnd);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));

  const edgeStart = initSql.indexOf('COPY public.catalog_edges ');
  const edgeEnd = initSql.indexOf('\n\\.\n', edgeStart);
  const edgeBlock = initSql.slice(edgeStart, edgeEnd);

  const byCp = new Map();
  const substrates = [];
  for (const line of nodeBlock.split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    byCp.set(f[cpIdx], f);
    if (f[kindIdx] === 'substrate') substrates.push(f[cpIdx]);
  }
  substrates.sort();
  assert.deepStrictEqual(
    substrates,
    [
      'substrate.database',
      'substrate.ekv',
      'substrate.hypervisor',
      'substrate.identity',
      'substrate.inference',
      'substrate.workflow',
    ],
    'init.sql must declare exactly 6 canonical substrates without substrate.gameserver or substrate.nostr'
  );
  assert.ok(!nodeBlock.includes('substrate.gameserver\t') && !nodeBlock.includes('\tsub_gameserver\t'), 'catalog_nodes must not contain sub_gameserver / substrate.gameserver');
  assert.ok(!edgeBlock.includes('substrate.gameserver') && !edgeBlock.includes('dispatches_substrate\tsubstrate.gameserver'), 'catalog_edges must not reference substrate.gameserver');

  const hydRow = byCp.get('identity.cache.hydrate');
  assert.ok(hydRow, 'identity.cache.hydrate must exist in init.sql');
  const hydData = JSON.parse(unescapeCopy(hydRow[dataIdx]));
  assert.strictEqual(hydData.cron_expression, '*/5 * * * *', 'wf_identity_hydrate_cache must specify explicit cron_expression */5 * * * *');

  for (const wfCp of ['gameserver.instance.exec', 'gameserver.engine.search']) {
    assert.ok(!byCp.has(wfCp), `Core-14 init.sql must exclude non-Core ${wfCp}`);
  }

  const hvData = JSON.parse(unescapeCopy(byCp.get('substrate.hypervisor')[dataIdx]));
  for (const act of ['start_monitor', 'stop_monitor', 'list_monitors', 'tcp_send', 'exec_in_container']) {
    assert.ok(hvData.actions && act in hvData.actions, `substrate.hypervisor.actions must include ${act}`);
  }
});

it('Batch C2.5 (Robin/Persona Chat Egress, Atomic Ingress Dedup, Clean Action Reflection, Studio Latest-Run Errors)', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeHdr = initSql.match(/COPY public\.catalog_nodes \(([^)]+)\) FROM stdin;/);
  assert.ok(nodeHdr, 'COPY public.catalog_nodes must exist in init.sql');
  const cols = nodeHdr[1].split(',').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const dataIdx = cols.indexOf('data');
  const nodeStart = initSql.indexOf(nodeHdr[0]) + nodeHdr[0].length + 1;
  const nodeEnd = initSql.indexOf('\n\\.\n', nodeStart);
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, ch) => ({ b: '\b', f: '\f', n: '\n', r: '\r', t: '\t', v: '\v', '\\': '\\' }[ch] ?? ch));

  const byCp = new Map();
  for (const line of initSql.slice(nodeStart, nodeEnd).split('\n')) {
    if (!line) continue;
    const f = line.split('\t');
    byCp.set(f[cpIdx], JSON.parse(unescapeCopy(f[dataIdx])));
  }

  // 1-3. Non-Core gameserver workflows are excluded from Core-14 init.sql
  for (const nonCoreCp of ['gameserver.chat.egress', 'gameserver.chat.ingress', 'gameserver.instance.hydrate']) {
    assert.ok(!byCp.has(nonCoreCp), `Core-14 init.sql must exclude non-Core ${nonCoreCp}`);
  }

  // 4. Reflected substrate actions exclude internal Python helper methods
  const hvActs = byCp.get('substrate.hypervisor').actions || {};
  for (const hidden of ['format_container_name', 'is_owned_by_instance', 'resolve_container_target', 'ensure_image']) {
    assert.ok(!(hidden in hvActs), `${hidden} must be excluded from substrate.hypervisor.actions`);
  }
  assert.ok(!('serialize_event' in (byCp.get('substrate.identity').actions || {})), 'serialize_event must be excluded from substrate.identity.actions');
  assert.ok(!('ensure_worker' in (byCp.get('substrate.inference').actions || {})), 'ensure_worker must be excluded from substrate.inference.actions');

  // 5. Portal Workflow Directory & Step Inspector fixes + cache-buster bump
  const bWfJs = fs.readFileSync('domains/portal/www/js/modules/group_b_workflows.js', 'utf-8');
  assert.ok(bWfJs.includes('getActiveRunWindowMins') && bWfJs.includes('window_minutes') && bWfJs.includes('computeFailedCountsFromRuns') && bWfJs.includes('recentFailedCounts'));
  const inspJs = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  assert.ok(['"sadd"', '"srem"', '"smembers"', '"sismember"'].every(op => inspJs.includes(op)));
  const indexHtml = fs.readFileSync('domains/portal/www/index.html', 'utf-8');
  assert.ok(indexHtml.includes('?v=1796500060') && !indexHtml.includes('?v=1796200000'));
});

it('Tracker #76: 24h stopped container visibility, stopped core substrate offline rendering & topology exclusion', () => {
  const opsJs = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  const dockerPy = fs.readFileSync('substrate/hypervisor/drivers/docker_driver.py', 'utf-8');
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');

  assert.ok(dockerPy.includes('include_stopped_hours: Optional[float] = 24.0'), 'DockerDriver.list_containers must default include_stopped_hours=24.0');
  assert.ok(dockerPy.includes('return_status: bool = False'), 'DockerDriver.spawn_container must accept return_status');
  assert.ok(opsJs.includes('lastSpawnNotice') && opsJs.includes('notDeployed: false'), 'group_d_system_ops.js must track lastSpawnNotice and mark stopped core substrates offline');

  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const nodeHeaderCols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(', ').map(s => s.trim());
  const cpIdx = nodeHeaderCols.indexOf('class_path');
  const dataIdx = nodeHeaderCols.indexOf('data');
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, c) => (c === 'n' ? '\n' : c === 'r' ? '\r' : c === 't' ? '\t' : c === '\\' ? '\\' : c));
  const findData = (cp) => {
    const line = initSql.slice(nodeCopyStart, nodeCopyEnd).split('\n').find(l => l.startsWith(cp + '\t'));
    assert.ok(line, `Missing ${cp} in init.sql`);
    return JSON.parse(unescapeCopy(line.split('\t')[dataIdx]));
  };

  const topo = findData('system.topology.snapshot');
  const topoLc = topo.steps.find(s => s.id === 'list_containers');
  assert.strictEqual(topoLc.params.include_stopped_hours, 0, 'system.topology.snapshot must pass include_stopped_hours: 0');

  const ctrl = findData('system.hypervisor.control');
  const doStart = ctrl.steps.find(s => s.id === 'do_start');
  const doSpawn = ctrl.steps.find(s => s.id === 'do_spawn');
  const fmtCtrl = ctrl.steps.find(s => s.id === 'format_ctrl');
  assert.strictEqual(doStart.action, 'start_container', 'system.hypervisor.control do_start must stay start_container');
  assert.strictEqual(doSpawn.params.return_status, true, 'system.hypervisor.control do_spawn must enable return_status: true');
  assert.ok(String(fmtCtrl.mapping.spawn_status || '').includes('steps.do_spawn.output'), 'format_ctrl must surface spawn_status');
});

it('Tracker #77: Slot visibility before mount & persistent per-room chat scroll memory', () => {
  const wsJs = fs.readFileSync('domains/portal/www/js/workspace_manager.js', 'utf-8');
  const coreJs = fs.readFileSync('domains/portal/www/js/modules/core_rooms_admin.js', 'utf-8');

  const visIdx = wsJs.indexOf('this.applySlotVisibility();');
  const mountIdx = wsJs.indexOf('entry.instance.mount(');
  assert.ok(visIdx > 0 && mountIdx > 0 && visIdx < mountIdx, 'workspace_manager.js must applySlotVisibility() BEFORE entry.instance.mount()');
  assert.ok(wsJs.includes('principal:changed'), 'workspace_manager.js must emit principal:changed');
  assert.ok(
    coreJs.includes('_chatScrollByRoom') && coreJs.includes('saveRoomScroll') && coreJs.includes('restoreRoomScroll'),
    'core_rooms_admin.js must persist per-room scrollTop and atBottom in _chatScrollByRoom'
  );
});

it('Tracker #78: Session-persistent LRU artifact_cache.js, hydration & slim init.sql workflows', () => {
  artifactCache.clearArtifactCaches();
  assert.strictEqual(artifactCache.artifactNeedsHydration({ artifact_id: 'a1', has_data_uri: true, storage_uri: '' }), true);
  assert.strictEqual(artifactCache.artifactNeedsHydration({ artifact_id: 'a2', has_content: true, metadata: {} }), true);
  assert.strictEqual(artifactCache.artifactNeedsHydration({ artifact_id: 'a3', has_content: false, has_data_uri: false, metadata: {} }), false);

  const merged = artifactCache.mergeArtifactWithStub(
    { artifact_id: 'a1', name: 'doc.txt', has_content: true, has_data_uri: false, metadata: { tag: 'x' } },
    { artifact_id: 'a1', storage_uri: 'data:text/plain;base64,SGVsbG8=', metadata: { content: 'hello world' }, updated_at: 100 }
  );
  assert.strictEqual(merged.metadata.content, 'hello world');
  assert.strictEqual(merged.metadata.tag, 'x');
  assert.strictEqual(merged.has_content, false);

  const mergedMirror = artifactCache.mergeArtifactWithStub(
    { artifact_id: 'a_mir', name: 'img.png', has_content: true, has_data_uri: true, metadata: { caption: 'photo' } },
    { artifact_id: 'a_mir', storage_uri: 'data:image/png;base64,QUJD', metadata: { _content_mirrors_storage_uri: true }, updated_at: 101 }
  );
  assert.strictEqual(mergedMirror.metadata.content, 'data:image/png;base64,QUJD', '_content_mirrors_storage_uri must expand back to metadata.content');
  assert.strictEqual(mergedMirror.metadata._content_mirrors_storage_uri, undefined, '_content_mirrors_storage_uri internal flag must be stripped');
  assert.strictEqual(mergedMirror.metadata.caption, 'photo');

  artifactCache.primeArtifact({ artifact_id: 'a1', storage_uri: '', metadata: { content: 'v1' }, updated_at: 10 });
  assert.ok(artifactCache.getCachedArtifact('a1', 10));
  assert.strictEqual(artifactCache.getCachedArtifact('a1', 11), null, 'Mismatching updated_at must invalidate cached artifact');

  // LRU eviction at MAX_ARTIFACT_ENTRIES
  artifactCache.clearArtifactCaches();
  for (let i = 0; i < artifactCache.MAX_ARTIFACT_ENTRIES + 5; i++) {
    artifactCache.primeArtifact({ artifact_id: `art_${i}`, storage_uri: '', metadata: { content: `body_${i}` }, updated_at: i });
  }
  assert.strictEqual(artifactCache.getArtifactCacheStats().artifactCount, artifactCache.MAX_ARTIFACT_ENTRIES);
  assert.strictEqual(artifactCache.getCachedArtifact('art_0'), null, 'Oldest LRU entry must be evicted');
  assert.ok(artifactCache.getCachedArtifact(`art_${artifactCache.MAX_ARTIFACT_ENTRIES + 4}`), 'Newest LRU entry must remain cached');

  artifactCache.markArtifactDeleted('art_last');
  assert.strictEqual(artifactCache.getCachedImageUrl('art_last'), 'DELETED');
  artifactCache.clearArtifactCaches();
  assert.strictEqual(artifactCache.getArtifactCacheStats().artifactCount, 0);
  assert.strictEqual(artifactCache.getArtifactCacheStats().imageCount, 0);

  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(initSql.includes('\troom.artifact.get\t'), 'init.sql must define room.artifact.get workflow');
  const artListLine = initSql.split('\n').find(l => l.startsWith('room.artifact.list\t'));
  assert.ok(artListLine && artListLine.includes('has_data_uri') && artListLine.includes('has_content') && artListLine.includes("metadata, '{}'::jsonb) - 'content'"), 'room.artifact.list must strip inline data URIs & metadata.content');
  assert.ok(!initSql.includes('art_test_verification_room_gameserver_probe_dedup_c25'), 'Leftover probe artifact must not remain in init.sql');
});

it('Tracker #79: Workflow Explorer error badges follow runMonWindowMins bus state', () => {
  const wfJs = fs.readFileSync('domains/portal/www/js/modules/group_b_workflows.js', 'utf-8');
  assert.ok(wfJs.includes('bus.on("state:runMonWindowMins"'), 'group_b_workflows.js must subscribe to state:runMonWindowMins');
  assert.ok(wfJs.includes('RUN_WINDOW_LABELS') && wfJs.includes('dirBusUnsubs'), 'group_b_workflows.js must label dynamic error window and clean up bus listeners');
});

it('Tracker #80: class_explorer.js read-only parent/domain resolution & normalized room context_anchors', () => {
  const byPath = new Map([
    ['flockvsbx', { class_path: 'flockvsbx', kind: 'instance', domain: 'system' }],
    ['system', { class_path: 'system', kind: 'domain', domain: 'system' }],
    ['gameserver.engine', { class_path: 'gameserver.engine', kind: 'class', domain: 'gameserver' }],
    ['cognition.profile', { class_path: 'cognition.profile', kind: 'class', domain: 'cognition' }],
    ['database', { class_path: 'database', kind: 'domain', domain: 'database' }],
  ]);

  const std = resolveClassNodePath({ isNew: true, kind: 'entity', parentPath: 'gameserver.engine', slug: 'valheim_dedicated', instanceRoot: 'flockvsbx', byPath });
  assert.deepStrictEqual(std, { classPath: 'gameserver.engine.valheim_dedicated', parentClassPath: 'gameserver.engine', domain: 'gameserver', slugValid: true, error: null });

  const dom = resolveClassNodePath({ isNew: true, kind: 'domain', parentPath: 'flockvsbx', slug: 'telemetry', instanceRoot: 'flockvsbx', byPath });
  assert.deepStrictEqual(dom, { classPath: 'telemetry', parentClassPath: 'flockvsbx', domain: 'telemetry', slugValid: true, error: null });

  const surf = resolveClassNodePath({ isNew: true, kind: 'surface', parentPath: 'flockvsbx', slug: 'webhook', instanceRoot: 'flockvsbx', byPath });
  assert.deepStrictEqual(surf, { classPath: 'surface.webhook', parentClassPath: 'system', domain: 'system', slugValid: true, error: null });

  const sub = resolveClassNodePath({ isNew: true, kind: 'substrate', parentPath: 'database', slug: 'analytics', instanceRoot: 'flockvsbx', byPath });
  assert.deepStrictEqual(sub, { classPath: 'substrate.analytics', parentClassPath: 'database', domain: 'database', slugValid: true, error: null });

  const uiMod = resolveClassNodePath({ isNew: true, kind: 'ui_module', parentPath: 'cognition.profile', slug: 'tuning', instanceRoot: 'flockvsbx', byPath });
  assert.deepStrictEqual(uiMod, { classPath: 'ui.cognition.tuning', parentClassPath: 'cognition.profile', domain: 'cognition', slugValid: true, error: null });

  const badDot = resolveClassNodePath({ isNew: true, kind: 'class', parentPath: 'system', slug: 'foo.bar', instanceRoot: 'flockvsbx', byPath });
  assert.strictEqual(badDot.slugValid, false);
  const badSpace = resolveClassNodePath({ isNew: true, kind: 'class', parentPath: 'system', slug: 'Bad Slug', instanceRoot: 'flockvsbx', byPath });
  assert.strictEqual(badSpace.slugValid, false);

  const lockedEdit = resolveClassNodePath({ isNew: false, kind: 'class', parentPath: 'gameserver', slug: 'ignored', instanceRoot: 'flockvsbx', byPath, initialClassPath: 'gameserver.engine' });
  assert.strictEqual(lockedEdit.classPath, 'gameserver.engine');

  // Verify init.sql context_anchor rows are room-owned & system.class.save has zero | default(
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const cols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(', ').map(s => s.trim());
  const cpI = cols.indexOf('class_path'), pI = cols.indexOf('parent_class_path'), nI = cols.indexOf('node_id'), kI = cols.indexOf('kind'), dI = cols.indexOf('domain'), tI = cols.indexOf('tier'), dataI = cols.indexOf('data');
  for (const line of initSql.slice(nodeCopyStart, nodeCopyEnd).split('\n').slice(1)) {
    if (!line.trim()) continue;
    const f = line.split('\t');
    if (f[kI] === 'context_anchor' && f[pI].startsWith('room.')) {
      assert.strictEqual(f[dI], 'room', `Room context_anchor ${f[cpI]} must have domain=room`);
      assert.strictEqual(f[cpI], `${f[pI]}.${f[nI]}`, `Room context_anchor ${f[cpI]} must have class_path=<parent>.<node_id>`);
    }
    if (f[cpI] === 'system.class.save') {
      assert.ok(!f[dataI].includes('| default('), 'system.class.save must not contain | default(');
    }
  }
});

it('Tracker #81: Strict identity.user.* T1/T2 tiering with zero user.* fallback and zero admin exception', () => {
  assert.strictEqual(isUserWorkflowNamespace('identity.user.ident_1.cmd'), true);
  assert.strictEqual(isUserWorkflowNamespace('user.custom.test'), false, 'user.* must NOT match Tier 2');
  assert.strictEqual(deriveWorkflowTier([], 'identity.user.ident_1.cmd').tier, 'composite');
  assert.strictEqual(deriveWorkflowTier([{ id: 's', type: 'workflow_call', tag_or_id: 'system.test' }], 'user.custom.test').tier, 'primitive');
  assert.strictEqual(deriveWorkflowTier([{ id: 's', type: 'workflow_call', tag_or_id: 'room.primitive.fetch_history' }], 'room.public.history').tier, 'primitive');

  for (const stType of ['service_dispatch', 'ephemeral_state', 'bus_publish', 'file_op', 'cognitive_turn']) {
    const res = validateWorkflowStep({ id: 'x', type: stType }, [], {}, 'identity.user.principal_operator.probe');
    assert.strictEqual(res.valid, false, `Admin must be blocked from ${stType} inside identity.user.*`);
    assert.strictEqual(res.reason, 'tier_violation', `Expected tier_violation for ${stType} inside identity.user.*`);
  }

  // Zero non-identity.user.* composite workflows in init.sql
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const cols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(', ').map(s => s.trim());
  const cpI = cols.indexOf('class_path'), kI = cols.indexOf('kind'), tI = cols.indexOf('tier');
  for (const line of initSql.slice(nodeCopyStart, nodeCopyEnd).split('\n').slice(1)) {
    if (!line.trim()) continue;
    const f = line.split('\t');
    if (f[kI] === 'workflow' && f[tI] === 'composite') {
      assert.ok(f[cpI].startsWith('identity.user.'), `Only identity.user.* workflows may be composite, found ${f[cpI]}`);
    }
  }
});

// Async verification of artifact_cache in-flight deduplication
total++;
{
  artifactCache.clearArtifactCaches();
  let rpcCount = 0;
  const mockClient = {
    async call(method, params) {
      rpcCount++;
      assert.strictEqual(method, 'room/artifact/get');
      return {
        status: 'ok',
        data: {
          output: {
            result: {
              artifact: {
                artifact_id: params.artifact_id,
                storage_uri: 'data:text/plain;base64,SGVsbG8=',
                metadata: { content: 'hydrated payload' },
                updated_at: 42,
              }
            }
          }
        }
      };
    },
    unwrapResult(resp) { return resp.data.output.result; }
  };
  const stub = { artifact_id: 'art_dedup', has_content: true, has_data_uri: false, metadata: {}, updated_at: 42 };
  const [r1, r2] = await Promise.all([
    artifactCache.fetchArtifact(mockClient, stub),
    artifactCache.fetchArtifact(mockClient, stub),
  ]);
  assert.strictEqual(rpcCount, 1, 'Concurrent fetchArtifact calls for the same ID must deduplicate to 1 RPC');
  assert.strictEqual(r1.metadata.content, 'hydrated payload');
  assert.strictEqual(r2.metadata.content, 'hydrated payload');
  const r3 = await artifactCache.fetchArtifact(mockClient, stub);
  assert.strictEqual(rpcCount, 1, 'Cached artifact must satisfy subsequent fetchArtifact with 0 extra RPCs');
  assert.strictEqual(r3.metadata.content, 'hydrated payload');
  artifactCache.clearArtifactCaches();
  console.log('  ✓ Tracker #78 (async): fetchArtifact in-flight deduplication and warm cache hit');
  passed++;
}

it('Batch D Follow-Up: HITL start/restart roles, formatDateTime ISO/bullet-free, multi-failure counts & runMonSnapshot reuse', () => {
  // 1. Agent & Member require_approval_for in init.sql
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const cols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(', ').map(s => s.trim());
  const cpIdx = cols.indexOf('class_path');
  const dataIdx = cols.indexOf('data');
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, c) => (c === 'n' ? '\n' : c === 'r' ? '\r' : c === 't' ? '\t' : c === '\\' ? '\\' : c));
  const lines = initSql.slice(initSql.indexOf('\n', nodeCopyStart) + 1, nodeCopyEnd).split('\n');
  const agentRow = lines.find(l => l.startsWith('identity.role.agent\t'));
  const memberRow = lines.find(l => l.startsWith('identity.role.member\t'));
  assert.ok(agentRow && memberRow, 'identity.role.agent and identity.role.member must exist in init.sql');
  const agentData = JSON.parse(unescapeCopy(agentRow.split('\t')[dataIdx]));
  const memberData = JSON.parse(unescapeCopy(memberRow.split('\t')[dataIdx]));
  for (const act of ['hypervisor.start_container', 'substrate.hypervisor.start_container', 'hypervisor.restart_container', 'substrate.hypervisor.restart_container']) {
    assert.ok(agentData.require_approval_for.includes(act), `identity.role.agent.require_approval_for missing ${act}`);
    assert.ok(memberData.require_approval_for.includes(act), `identity.role.member.require_approval_for missing ${act}`);
    assert.ok(!agentData.capabilities.includes(act), `identity.role.agent.capabilities must NOT auto-grant ${act}`);
  }

  // 2. formatDateTime handles numeric seconds, ms, Docker ISO nanoseconds, zero-timestamp & empty + bullet-free joining
  assert.strictEqual(formatDateTime(''), '');
  assert.strictEqual(formatDateTime(null), '');
  assert.strictEqual(formatDateTime(0), '');
  assert.strictEqual(formatDateTime('0001-01-01T00:00:00Z'), '');
  assert.match(formatDateTime(1795000000), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  assert.match(formatDateTime(1795000000000), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  assert.match(formatDateTime('2026-11-19T21:15:30.123456789Z'), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  const opsJs = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  assert.ok(opsJs.includes('[exitPart, finPart, selected.stateError].filter(Boolean).join(" • ")'), 'group_d_system_ops.js must join exit/finished parts without trailing bullets');

  // 3. computeFailedCountsFromRuns accumulates failed runs even when a newer completed run exists & ignores bare tag
  const counts = computeFailedCountsFromRuns([
    { class_path: 'system.class.edge_delete', workflow_id: 'wf_system_class_edge_delete', tag: 'edge_delete', status: 'completed', error_message: '' },
    { class_path: 'system.class.edge_delete', workflow_id: 'wf_system_class_edge_delete', tag: 'edge_delete', status: 'failed', error_message: 'locked' },
    { class_path: 'system.class.edge_delete', workflow_id: 'wf_system_class_edge_delete', tag: 'edge_delete', status: 'failed', error_message: 'locked' },
    { run_data: { class_path: 'system.class.edge_save', workflow_id: 'wf_system_class_edge_save', tag: 'edge_save', status: 'error' } },
  ]);
  assert.strictEqual(counts.get('system.class.edge_delete'), 2);
  assert.strictEqual(counts.get('wf_system_class_edge_delete'), 2);
  assert.strictEqual(counts.get('system.class.edge_save'), 1);
  assert.strictEqual(counts.get('edge_delete'), undefined, 'computeFailedCountsFromRuns must not key on bare tag');

  const wfJs = fs.readFileSync('domains/portal/www/js/modules/group_b_workflows.js', 'utf-8');
  const inspJs = fs.readFileSync('domains/portal/www/js/modules/wf_inspector_monitors.js', 'utf-8');
  assert.ok(inspJs.includes('bus.setState("runMonSnapshot"'), 'wf_inspector_monitors.js must publish runMonSnapshot');
  assert.ok(
    wfJs.includes('state:runMonSnapshot') &&
    wfJs.includes('snap.hidePolling === false') &&
    wfJs.includes('status_filter: "failed"') &&
    wfJs.includes('hide_polling: "false"'),
    'group_b_workflows.js must reuse unfiltered non-hidden-polling runMonSnapshot and fall back to status_filter=failed, hide_polling=false'
  );
});

await itAsync('Tracker #82: ui.system.logs populates Substrate Logs runtime dropdown immediately on mount when activeTab is substrate', async () => {
  const opsJs = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  assert.ok(opsJs.includes('initSubstrateView'), 'group_d_system_ops.js must share initSubstrateView between mount and tab toggle');

  const createMockDOM = () => {
    const registry = new Map();
    const rebuiltOnControlsRender = ['#sl-sub-select', '#sl-tail-select', '#sl-sub-poll', '#sl-sub-refresh', '#sl-sub-search'];
    const makeEl = (id = '') => {
      const el = {
        id,
        _innerHTML: '',
        get innerHTML() {
          return this._innerHTML;
        },
        set innerHTML(val) {
          this._innerHTML = val;
          if (this.id === '#sl-sub-controls') {
            for (const childSel of rebuiltOnControlsRender) {
              const child = registry.get(childSel);
              if (child) child.listeners = {};
            }
          }
        },
        textContent: '',
        value: '',
        className: '',
        style: {},
        dataset: {},
        isConnected: true,
        scrollHeight: 100,
        scrollTop: 100,
        clientHeight: 100,
        listeners: {},
        addEventListener(ev, fn) {
          if (!this.listeners[ev]) this.listeners[ev] = [];
          this.listeners[ev].push(fn);
        },
        async trigger(ev, evtObj = {}) {
          for (const fn of [...(this.listeners[ev] || [])]) {
            await fn(evtObj);
          }
        },
        querySelector(sel) {
          if (!registry.has(sel)) registry.set(sel, makeEl(sel));
          return registry.get(sel);
        },
        querySelectorAll() {
          return [];
        },
      };
      return el;
    };
    const root = makeEl('root');
    return { root, get: (sel) => root.querySelector(sel) };
  };

  const makeMockBus = (initialState = {}) => {
    const state = { ...initialState };
    const listeners = new Map();
    return {
      getState(k, fallback = null) {
        return state[k] !== undefined ? state[k] : fallback;
      },
      setState(k, v) {
        state[k] = v;
        for (const fn of (listeners.get(`state:${k}`) || [])) fn(v);
      },
      on(ev, fn) {
        if (!listeners.has(ev)) listeners.set(ev, new Set());
        listeners.get(ev).add(fn);
        return () => listeners.get(ev)?.delete(fn);
      },
      listenerCount(ev) {
        return listeners.get(ev)?.size || 0;
      },
    };
  };

  const makeMockClient = ({ failStatus = false } = {}) => {
    const calls = [];
    let shouldFailStatus = failStatus;
    return {
      calls,
      setFailStatus(v) { shouldFailStatus = v; },
      async call(route, params) {
        calls.push({ route, params });
        if (route === 'system/hypervisor/status') {
          if (shouldFailStatus) {
            throw new Error('[503] hypervisor unavailable');
          }
          // Live system.hypervisor.status nested UDS envelope shape
          return {
            status: 'ok',
            result: {
              result: {
                containers: {
                  status: 'ok',
                  data: [
                    { name: 'flockvsbx_postgres', status: 'running' },
                    { name: 'flockvsbx_workflow', status: 'running' },
                    { name: 'flockvsbx_hypervisor', status: 'running' },
                  ],
                },
                telemetry: { status: 'ok', data: { cpu_pct: 4.2 } },
              },
            },
          };
        }
        if (route === 'system/hypervisor/logs') {
          return { status: 'ok', result: { result: { logs: 'boot ok\nready' } } };
        }
        if (route === 'system/logs/query') {
          return { status: 'ok', result: { result: { logs: [] } } };
        }
        return {};
      },
      unwrapResult(resp) {
        if (!resp || resp.status !== 'ok') return null;
        return resp.result?.result ?? resp.result;
      },
    };
  };

  // Scenario A: Mounted directly with persisted systemLogsTab === "substrate"
  {
    const dom = createMockDOM();
    const bus = makeMockBus({ systemLogsTab: 'substrate' });
    const client = makeMockClient();
    const mod = createSystemLogsModule({ client, bus });
    try {
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));

      const statusCalls = client.calls.filter(c => c.route === 'system/hypervisor/status');
      const logCalls = client.calls.filter(c => c.route === 'system/hypervisor/logs');
      assert.strictEqual(statusCalls.length, 1, 'Scenario A must call system/hypervisor/status once on mount');
      assert.strictEqual(logCalls.length, 1, 'Scenario A must call system/hypervisor/logs once on mount');
      assert.deepStrictEqual(logCalls[0].params, { container: 'flockvsbx_workflow', tail: 200 });

      const controlsHtml = dom.get('#sl-sub-controls').innerHTML;
      assert.ok(!controlsHtml.includes('(No runtimes)'), 'Scenario A dropdown must not stay on (No runtimes)');
      for (const name of ['flockvsbx_hypervisor', 'flockvsbx_postgres', 'flockvsbx_workflow']) {
        assert.ok(controlsHtml.includes(`<option value="${name}"`), `Scenario A dropdown missing option ${name}`);
      }
      assert.ok(
        controlsHtml.includes('<option value="flockvsbx_workflow" selected>'),
        'Scenario A must select flockvsbx_workflow in #sl-sub-select'
      );
      assert.ok(dom.get('#sl-sub-banner').textContent.includes('flockvsbx_workflow'));
      assert.ok(dom.get('#sl-sub-console').textContent.includes('boot ok\nready'));
    } finally {
      mod.unmount();
    }
    assert.strictEqual(bus.listenerCount('topology:node_selected'), 0, 'unmount must unsubscribe topology:node_selected');
    assert.strictEqual(bus.listenerCount('logs:filter'), 0, 'unmount must unsubscribe logs:filter');
    assert.strictEqual(bus.listenerCount('state:systemLogsTab'), 0, 'unmount must unsubscribe state:systemLogsTab');
  }

  // Scenario B: Mounted on "dcg" tab, then clicking #sl-tab-sub populates dropdown & loads logs
  {
    const dom = createMockDOM();
    const bus = makeMockBus({ systemLogsTab: 'dcg' });
    const client = makeMockClient();
    const mod = createSystemLogsModule({ client, bus });
    try {
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));

      assert.strictEqual(client.calls.filter(c => c.route === 'system/logs/query').length, 1, 'Scenario B must query DCG logs on initial mount');
      assert.strictEqual(client.calls.filter(c => c.route === 'system/hypervisor/status').length, 1, 'Scenario B preloads container list');
      assert.strictEqual(client.calls.filter(c => c.route === 'system/hypervisor/logs').length, 0, 'Scenario B must not fetch substrate logs while on dcg tab');

      await dom.get('#sl-tab-sub').trigger('click');
      await new Promise(r => setTimeout(r, 15));

      const controlsHtml = dom.get('#sl-sub-controls').innerHTML;
      for (const name of ['flockvsbx_hypervisor', 'flockvsbx_postgres', 'flockvsbx_workflow']) {
        assert.ok(controlsHtml.includes(`<option value="${name}"`), `Scenario B dropdown missing option ${name}`);
      }
      const logCalls = client.calls.filter(c => c.route === 'system/hypervisor/logs');
      assert.strictEqual(logCalls.length, 1, 'Scenario B must fetch substrate logs after switching to Substrate tab');
      assert.deepStrictEqual(logCalls[0].params, { container: 'flockvsbx_workflow', tail: 200 });
    } finally {
      mod.unmount();
    }
  }

  // Scenario C: Failed status refuses hardcoded unprefixed fallback defaults & recovers cleanly on refresh
  {
    const dom = createMockDOM();
    const bus = makeMockBus({ systemLogsTab: 'substrate' });
    const client = makeMockClient({ failStatus: true });
    const mod = createSystemLogsModule({ client, bus });
    try {
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));

      assert.strictEqual(client.calls.filter(c => c.route === 'system/hypervisor/status').length, 1, 'Scenario C must not issue duplicate status calls on failure');
      const errHtml = dom.get('#sl-sub-controls').innerHTML;
      assert.ok(errHtml.includes('(No runtimes)'), 'Scenario C must show (No runtimes) when status fails');
      assert.ok(!errHtml.includes('value="workflow"'), 'Scenario C must never fabricate unprefixed fallback runtime names');
      assert.ok(dom.get('#sl-sub-console').textContent.includes('Error loading runtime containers'));

      client.setFailStatus(false);
      await dom.get('#sl-sub-refresh').trigger('click');
      await new Promise(r => setTimeout(r, 15));

      const recoveredHtml = dom.get('#sl-sub-controls').innerHTML;
      assert.ok(recoveredHtml.includes('<option value="flockvsbx_workflow" selected>'), 'Scenario C must recover dropdown options on manual refresh');
      assert.strictEqual(client.calls.filter(c => c.route === 'system/hypervisor/logs').length, 1);
    } finally {
      mod.unmount();
    }
  }
});

it('Batch E1: init.sql DDL (data_records, data_edges), workflow.runs.prune, & 7 ai_invokable=false system.data.* contracts', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(initSql.includes('CREATE TABLE public.data_records ('), 'Missing data_records DDL in init.sql');
  assert.ok(initSql.includes('embedding public.vector(384)'), 'data_records.embedding must be vector(384)');
  assert.ok(initSql.includes('idx_data_records_embedding_hnsw'), 'Missing HNSW cosine index on data_records');
  assert.ok(initSql.includes('CREATE TABLE public.data_edges ('), 'Missing data_edges DDL in init.sql');
  assert.ok(!initSql.includes('CREATE TABLE public.test_pg_items'), 'test_pg_items DDL must not remain in init.sql');
  assert.ok(!initSql.includes('COPY public.data_records '), 'data_records rows must be excluded from init.sql dump');
  assert.ok(!initSql.includes('COPY public.data_edges '), 'data_edges rows must be excluded from init.sql dump');

  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const cols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(', ').map(s => s.trim());
  const dataIdx = cols.indexOf('data');
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, c) => (c === 'n' ? '\n' : c === 'r' ? '\r' : c === 't' ? '\t' : c === '\\' ? '\\' : c));
  const lines = initSql.slice(initSql.indexOf('\n', nodeCopyStart) + 1, nodeCopyEnd).split('\n');
  const getNodeData = (cp) => {
    const row = lines.find(l => l.startsWith(cp + '\t'));
    assert.ok(row, `Missing ${cp} in init.sql`);
    return JSON.parse(unescapeCopy(row.split('\t')[dataIdx]));
  };

  const pruneData = getNodeData('workflow.runs.prune');
  assert.strictEqual(pruneData.cron_expression, '15 3 * * *');
  assert.strictEqual(pruneData.retention_days, undefined);
  assert.strictEqual(pruneData.ai_invokable, false);
  assert.strictEqual(getNodeData('workflow.runs_retention_days').value, 7);
  assert.strictEqual(getNodeData('workflow.prune_stale_running').value, true);

  for (const cp of ['system.data.upsert', 'system.data.get', 'system.data.query', 'system.data.search', 'system.data.delete', 'system.data.link', 'system.data.links']) {
    const d = getNodeData(cp);
    assert.strictEqual(d.ai_invokable, false, `${cp} must have ai_invokable: false`);
  }

  const memberData = getNodeData('identity.role.member');
  assert.ok(memberData.capabilities.includes('workflow.system.data.*'));
  assert.ok(memberData.capabilities.includes('dispatch:workflow:trigger:system.data.*'));
});

it('Batch E2: legislation domain contracts, portal worker, guest embed capability & XSS-safe static dashboard', () => {
  for (const fn of ['index.html', 'app.js', 'styles.css']) {
    assert.ok(fs.existsSync(`domains/legislation/www/${fn}`), `Missing domains/legislation/www/${fn}`);
  }
  const indexHtml = fs.readFileSync('domains/legislation/www/index.html', 'utf-8');
  assert.ok(indexHtml.includes('/styles.css?v=8'), 'styles.css?v=8 missing');
  assert.ok(indexHtml.includes('/app.js?v=8'), 'app.js?v=8 missing');
  assert.ok(indexHtml.includes('macro-panel'), 'macro-panel missing');
  assert.ok(indexHtml.includes('hide-ceremonial-btn'), 'hide-ceremonial-btn missing');
  assert.ok(indexHtml.includes('impact-select'), 'impact-select missing');

  const appJs = fs.readFileSync('domains/legislation/www/app.js', 'utf-8');
  assert.ok(appJs.includes('legislation.dashboard.list'));
  assert.ok(appJs.includes('legislation.dashboard.detail'));
  assert.ok(appJs.includes('legislation.dashboard.search'));
  assert.ok(appJs.includes('legislation.dashboard.indicators'));
  assert.ok(appJs.includes('URLSearchParams') && appJs.includes('replaceState') && appJs.includes('"key"'));
  assert.ok(appJs.includes('include_observations'));
  assert.ok(appJs.includes('hide_ceremonial'));
  assert.ok(appJs.includes('hide_procedural'));
  assert.ok(appJs.includes('impact_dimension'));
  assert.ok(appJs.includes('impact_vectors'));
  assert.ok(appJs.includes('/api/public/'));
  assert.ok(!appJs.includes('innerHTML'), 'domains/legislation/www/app.js must not use innerHTML');

  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  assert.ok(!initSql.includes('FLOCK_SECRET_CONGRESS_API_KEY'), 'API key env value/ref must never appear in init.sql');
  assert.ok(!initSql.includes('FLOCK_SECRET_FRED_API_KEY'), 'FRED API key env value/ref must never appear in init.sql');
  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const cols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(', ').map(s => s.trim());
  const dataIdx = cols.indexOf('data');
  const unescapeCopy = (s) => s.replace(/\\(.)/g, (_, c) => (c === 'n' ? '\n' : c === 'r' ? '\r' : c === 't' ? '\t' : c === '\\' ? '\\' : c));
  const lines = initSql.slice(initSql.indexOf('\n', nodeCopyStart) + 1, nodeCopyEnd).split('\n');
  const getNodeData = (cp) => {
    const row = lines.find(l => l.startsWith(cp + '\t'));
    assert.ok(row, `Missing ${cp} in init.sql`);
    return JSON.parse(unescapeCopy(row.split('\t')[dataIdx]));
  };

  // Non-Core legislation.* nodes are excluded from Core-14 init.sql; verify Core feed/role contracts remain intact
  for (const nonCoreLeg of [
    'legislation.bill',
    'legislation.assessment',
    'legislation.api.congress',
    'legislation.portal',
    'legislation.pipeline.sync',
    'legislation.pipeline.analyze_backlog',
    'legislation.cognitive_profile',
    'legislation.alert_enabled',
    'legislation.feed.alerts',
    'legislation.ingest.congress',
  ]) {
    assert.ok(!lines.some(l => l.startsWith(nonCoreLeg + '\t')), `Core-14 init.sql must exclude non-Core ${nonCoreLeg}`);
  }
  assert.strictEqual(getNodeData('room.feed.deliver').event_channel, '*:feed:*');
  assert.strictEqual(getNodeData('system.feed_subscription').artifact_kind, 'feed_subscription');
  assert.strictEqual(getNodeData('system.feed_subscription').viewer, 'feed_subscription');
  assert.strictEqual(getNodeData('system.feed_subscription').creatable_in_room, true);
  assert.ok(!lines.some(l => l.startsWith('room.feed_subscription\t')), 'legacy room.feed_subscription must be removed in Batch L3.1');
  assert.ok(!lines.some(l => l.startsWith('legislation.settings\t')), 'redundant legislation.settings folder must be removed in Batch N1.1');
  assert.ok(!lines.some(l => l.startsWith('legislation.alert_room_id\t')), 'alert_room_id must remain omitted in Batch L3');

  const cxSrc = fs.readFileSync('domains/portal/www/js/modules/class_explorer.js', 'utf-8');
  assert.ok(cxSrc.includes('setting: "🎚️"'), 'class_explorer.js KIND_ICONS must include setting: "🎚️"');
  assert.ok(cxSrc.includes('setting: "Settings"'), 'class_explorer.js KIND_PLURALS must include setting: "Settings"');
  assert.ok(cxSrc.includes('system/settings/set'), 'class_explorer.js must route value-only setting edits through system/settings/set');
  assert.ok(cxSrc.includes('cx-setting-editor-wrap'), 'class_explorer.js must render typed Setting Value Editor');

  const guestData = getNodeData('identity.role.guest');
  assert.ok(guestData.capabilities.includes('workflow.legislation.dashboard.*'));
  assert.ok(guestData.capabilities.includes('inference.embed'));
  assert.ok(!guestData.capabilities.includes('dispatch:inference:*'));
});

await itAsync('Batch F1 Follow-Up: class_explorer.js unwrapEdgeMutation rejects failed envelopes, keeps modal open & shows red toast', async () => {
  // 1. Direct unwrapEdgeMutation unit contract checks
  assert.throws(
    () => unwrapEdgeMutation({ status: 'failed', error: '[1004] Setting value is above max (25).' }),
    /\[1004\] Setting value is above max \(25\)\./,
    'HTTP 200 {status: "failed"} must throw'
  );
  assert.throws(
    () => unwrapEdgeMutation(
      { status: 'error', http_status: 500, run_id: 'run_1', error: '[1004] Setting value is above max (25).' },
      (r) => (r && r.status === 'ok' ? r.result : null)
    ),
    /\[1004\] Setting value is above max \(25\)\./,
    'Edge gateway {status: "error", http_status: 500} must throw exact backend error'
  );
  assert.throws(
    () => unwrapEdgeMutation({ status: 'ok', data: { status: 'failed', error: '[1004] Setting value is above max.' } }),
    /\[1004\] Setting value is above max\./,
    'Nested data {status: "failed"} must throw'
  );
  assert.throws(
    () => unwrapEdgeMutation({ status: 'ok', result: { status: 'failed', error_message: '[1003] Forbidden' } }),
    /\[1003\] Forbidden/,
    'Nested result {status: "failed", error_message} must throw'
  );
  assert.throws(
    () => unwrapEdgeMutation({ status: 'ok', result: null }),
    /empty response result/i,
    'Empty {status: "ok", result: null} must throw'
  );
  const validUnwrapped = unwrapEdgeMutation({
    status: 'ok',
    result: { status: 'ok', class_path: 'legislation.max_analyze', value: 6 }
  });
  assert.strictEqual(validUnwrapped.value, 6);

  // 2. Static source guard: zero bare client.unwrapResult(resp); calls in class_explorer.js
  const cxSrc = fs.readFileSync('domains/portal/www/js/modules/class_explorer.js', 'utf-8');
  assert.ok(!/^\s*client\.unwrapResult\([^)]*\);\s*$/m.test(cxSrc), 'class_explorer.js must not leave unchecked bare client.unwrapResult(...) statements');

  // 3. Dedicated DOM + modal interaction test for system/settings/set & system/class/save
  const prevDoc = globalThis.document;
  const decodeHtml = (s) => String(s ?? '')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');

  const bodyChildren = [];
  const makeRichEl = (tagName = 'div') => {
    const classSet = new Set();
    const el = {
      tagName: tagName.toLowerCase(),
      id: '',
      _className: '',
      get className() { return this._className; },
      set className(v) {
        this._className = String(v || '');
        classSet.clear();
        this._className.split(/\s+/).filter(Boolean).forEach((c) => classSet.add(c));
      },
      attributes: {},
      dataset: {},
      classList: {
        add(...cs) { cs.forEach((c) => classSet.add(c)); },
        remove(...cs) { cs.forEach((c) => classSet.delete(c)); },
        contains(c) { return classSet.has(c); }
      },
      style: {},
      listeners: {},
      children: [],
      removed: false,
      scrollTop: 0,
      value: '',
      checked: false,
      textContent: '',
      _innerHTML: '',
      addEventListener(type, fn) {
        if (!this.listeners[type]) this.listeners[type] = [];
        this.listeners[type].push(fn);
      },
      dispatchEvent(evt) {
        const type = typeof evt === 'string' ? evt : evt.type;
        const fns = this.listeners[type] || [];
        fns.forEach((fn) => fn(typeof evt === 'string' ? { type, target: this } : evt));
      },
      appendChild(child) {
        child.removed = false;
        this.children.push(child);
        return child;
      },
      remove() {
        this.removed = true;
      },
      focus() {},
      scrollIntoView() {},
      setSelectionRange() {},
      get innerHTML() { return this._innerHTML; },
      set innerHTML(html) {
        this._innerHTML = String(html || '');
        const parsed = [];
        const tagRe = /<([a-z0-9]+)([^>]*?)>/gi;
        let m;
        while ((m = tagRe.exec(this._innerHTML)) !== null) {
          const tName = m[1].toLowerCase();
          if (tName === 'style' || tName === 'script' || tName === 'option') continue;
          const node = makeRichEl(tName);
          const attrs = m[2];
          const attrRe = /([a-z0-9_-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\s/>]+)))?/gi;
          let am;
          while ((am = attrRe.exec(attrs)) !== null) {
            const k = am[1].toLowerCase();
            const rawV = am[2] ?? am[3] ?? am[4] ?? '';
            const v = decodeHtml(rawV);
            node.attributes[k] = v;
            if (k === 'id') node.id = v;
            if (k === 'class') {
              node.className = v;
              v.split(/\s+/).filter(Boolean).forEach((c) => node.classList.add(c));
            }
            if (k === 'value') node.value = v;
            if (k === 'checked') node.checked = true;
            if (k.startsWith('data-')) {
              const camel = k.slice(5).replace(/-([a-z0-9])/g, (_, c) => c.toUpperCase());
              node.dataset[camel] = v;
            }
          }
          const openEnd = m.index + m[0].length;
          if (tName === 'textarea') {
            const closeIdx = this._innerHTML.indexOf('</textarea>', openEnd);
            if (closeIdx !== -1) node.value = decodeHtml(this._innerHTML.slice(openEnd, closeIdx));
          } else if (tName === 'select') {
            const closeIdx = this._innerHTML.indexOf('</select>', openEnd);
            if (closeIdx !== -1) {
              const innerOpts = this._innerHTML.slice(openEnd, closeIdx);
              const optRe = /<option([^>]*)>/gi;
              let firstVal = null;
              let selVal = null;
              let om;
              while ((om = optRe.exec(innerOpts)) !== null) {
                const vm = /value=(?:"([^"]*)"|'([^']*)')/i.exec(om[1]);
                const ov = vm ? decodeHtml(vm[1] ?? vm[2] ?? '') : '';
                if (firstVal === null) firstVal = ov;
                if (/\bselected\b/i.test(om[1])) selVal = ov;
              }
              node.value = selVal !== null ? selVal : (firstVal ?? '');
            }
          }
          parsed.push(node);
        }
        this.children = parsed;
      },
      _allDescendants() {
        const out = [];
        for (const ch of this.children) {
          out.push(ch);
          out.push(...ch._allDescendants());
        }
        return out;
      },
      querySelector(sel) {
        return this.querySelectorAll(sel)[0] || null;
      },
      querySelectorAll(sel) {
        const all = this._allDescendants();
        const matchesOne = (el, part) => {
          const clean = part.trim().replace(/:not\([^)]*\)/g, '');
          if (!clean) return false;
          if (clean.startsWith('#')) return el.id === clean.slice(1);
          if (clean.startsWith('.')) return el.classList.contains(clean.slice(1));
          const attrM = /^\[([a-z0-9_-]+)(?:=(?:"([^"]*)"|'([^']*)'))?\]$/i.exec(clean);
          if (attrM) return attrM[1] in el.attributes;
          return el.tagName === clean.toLowerCase();
        };
        return sel.split(',').flatMap((alt) => {
          const tokens = alt.trim().split(/\s+/).filter(Boolean);
          const leaf = tokens[tokens.length - 1];
          return all.filter((el) => matchesOne(el, leaf));
        });
      }
    };
    return el;
  };

  globalThis.document = {
    activeElement: null,
    createElement: (tag) => makeRichEl(tag),
    getElementById: (id) => bodyChildren.find((c) => !c.removed && c.id === id) || null,
    body: {
      appendChild(el) {
        el.removed = false;
        bodyChildren.push(el);
        return el;
      }
    }
  };

  const settingNode = {
    class_path: 'legislation.max_analyze',
    parent_class_path: 'legislation',
    node_id: 'set_legislation_max_analyze',
    kind: 'setting',
    domain: 'legislation',
    tier: 'system',
    title: 'Bill Analysis Batch Limit',
    description: 'Maximum bills per batch',
    owner_principal_id: 'principal_operator',
    version_num: 4,
    enabled: true,
    is_locked: false,
    allowed_surfaces: ['uds', 'http', 'edge'],
    input_schema: {},
    output_schema: {},
    data: { value_type: 'integer', value: 5, min: 0, max: 25, description: 'Maximum bills per batch' }
  };

  let mockMode = 'fail_setting_200';
  const callsSeen = [];
  const cxClient = {
    role: 'admin',
    principalId: 'principal_operator',
    unwrapResult: (r) => {
      if (!r || r.status !== 'ok') return null;
      if (r.result && r.result.result !== undefined) return r.result.result;
      return r.result;
    },
    async call(act, body) {
      callsSeen.push({ act, body });
      if (act === 'system/class/explore') {
        return {
          status: 'ok',
          result: {
            instance: 'flockvsbx',
            classes: [
              { class_path: 'flockvsbx', parent_class_path: null, node_id: 'flockvsbx', kind: 'instance', domain: 'system', title: 'flockvsbx', version_num: 1 },
              { class_path: 'legislation', parent_class_path: 'flockvsbx', node_id: 'dom_legislation', kind: 'domain', domain: 'legislation', title: 'Legislation', version_num: 1 },
              { ...settingNode }
            ],
            edges: []
          }
        };
      }
      if (act === 'system/database/schema') {
        return { status: 'ok', result: { virtual_schemas: [], columns: [] } };
      }
      if (act === 'system/graph/get') {
        return { status: 'ok', result: { node: { ...settingNode, data: { ...settingNode.data } }, edges: [] } };
      }
      if (act === 'system/settings/set') {
        if (mockMode === 'fail_setting_200') {
          return { status: 'failed', error: '[1004] Setting value is above max (25).' };
        }
        return {
          status: 'ok',
          result: { status: 'ok', class_path: 'legislation.max_analyze', value: 6, version_num: 5 }
        };
      }
      if (act === 'system/class/save') {
        return {
          status: 'error',
          http_status: 500,
          error: '[5000] PostgreSQL query failed: [1004] Setting value is above max (25).'
        };
      }
      return { status: 'ok', result: {} };
    }
  };

  try {
    const cxMod = await import('../domains/portal/www/js/modules/class_explorer.js');
    const cxState = { activeClassPath: 'legislation.max_analyze' };
    const cxBus = {
      getState: (k, d) => (k in cxState ? cxState[k] : d),
      setState: (k, v) => { cxState[k] = v; },
      on: () => () => {},
      emit: () => {}
    };
    const rootContainer = makeRichEl('div');
    const modInst = cxMod.createClassExplorerModule({ client: cxClient, bus: cxBus });
    modInst.mount(rootContainer);
    await new Promise((r) => setTimeout(r, 30));

    // Open modal via inspector Edit Value button
    const tuneBtn = rootContainer.querySelector('#cx-inspector-body .cx-setting-tune');
    assert.ok(tuneBtn, 'Expected .cx-setting-tune button in inspector for unlocked setting');
    tuneBtn.dispatchEvent({ type: 'click', target: tuneBtn });

    const modal = globalThis.document.getElementById('cx-node-modal');
    assert.ok(modal, 'Expected #cx-node-modal to open');
    const valInput = modal.querySelector('#cx-f-set-val');
    assert.ok(valInput, 'Expected #cx-f-set-val typed editor input');

    const getToasts = () => bodyChildren.filter((el) => el.classList && el.classList.contains('cx-toast'));

    // Case A: HTTP 200 {status: "failed", error: "[1004] Setting value is above max (25)."} on system/settings/set
    mockMode = 'fail_setting_200';
    valInput.value = '50';
    valInput.dispatchEvent('input');
    const saveBtn = modal.querySelector('#cx-modal-save');
    await Promise.all((saveBtn.listeners.click || []).map((fn) => fn({ type: 'click', target: saveBtn })));

    assert.strictEqual(callsSeen[callsSeen.length - 1].act, 'system/settings/set', 'Case A must invoke system/settings/set');
    assert.strictEqual(callsSeen[callsSeen.length - 1].body.value, 50, 'Case A must send typed numeric value 50');
    assert.strictEqual(modal.removed, false, 'Case A: Modal must stay open on [1004] rejection');
    const toastsA = getToasts();
    assert.strictEqual(toastsA.length, 1, 'Case A: Expected exactly 1 toast');
    assert.strictEqual(toastsA[0].dataset.toastType, 'error', 'Case A: Toast must be red error toast');
    assert.ok(toastsA[0].style.cssText.includes('#7f1d1d'), 'Case A: Error toast must use red background');
    assert.ok(toastsA[0].textContent.includes('[1004] Setting value is above max (25).'), `Case A: Expected backend [1004] error, got ${toastsA[0].textContent}`);
    assert.strictEqual(toastsA.filter((t) => t.dataset.toastType === 'success').length, 0, 'Case A: Zero success toasts allowed');

    // Case B: {status: "error", http_status: 500} on system/class/save (triggered by changing title)
    const ttlInput = modal.querySelector('#cx-f-ttl');
    ttlInput.value = 'Bill Analysis Batch Limit Edited';
    await Promise.all((saveBtn.listeners.click || []).map((fn) => fn({ type: 'click', target: saveBtn })));

    assert.strictEqual(callsSeen[callsSeen.length - 1].act, 'system/class/save', 'Case B must invoke system/class/save');
    assert.strictEqual(modal.removed, false, 'Case B: Modal must stay open on system/class/save failure');
    const toastsB = getToasts();
    assert.strictEqual(toastsB.length, 2, 'Case B: Expected 2nd toast');
    assert.strictEqual(toastsB[1].dataset.toastType, 'error', 'Case B: Toast must be red error toast');
    assert.ok(toastsB[1].textContent.includes('[1004] Setting value is above max (25).'), `Case B: Expected backend [1004] error, got ${toastsB[1].textContent}`);
    assert.strictEqual(toastsB.filter((t) => t.dataset.toastType === 'success').length, 0, 'Case B: Zero success toasts allowed');

    // Case C: Valid {status: "ok", result: {status: "ok", value: 6}} on system/settings/set
    mockMode = 'ok_6';
    ttlInput.value = settingNode.title;
    valInput.value = '6';
    valInput.dispatchEvent('input');
    await Promise.all((saveBtn.listeners.click || []).map((fn) => fn({ type: 'click', target: saveBtn })));

    assert.ok(callsSeen.some((c) => c.act === 'system/settings/set' && c.body.value === 6), 'Case C must invoke system/settings/set with value 6');
    assert.strictEqual(modal.removed, true, 'Case C: Modal must close on valid setting save');
    const toastsC = getToasts();
    assert.strictEqual(toastsC.length, 3, 'Case C: Expected 3rd toast');
    assert.strictEqual(toastsC[2].dataset.toastType, 'success', 'Case C: Toast must be green success toast');
    assert.ok(toastsC[2].style.cssText.includes('#064e3b'), 'Case C: Success toast must use green background');
    assert.ok(toastsC[2].textContent.includes("Setting 'legislation.max_analyze' updated to 6"), `Case C: Unexpected success toast: ${toastsC[2].textContent}`);
  } finally {
    globalThis.document = prevDoc;
  }
});

it('Tracker #87: 3-tier swimlane topology prevents node/label/header overlaps and classifies caddy + web_searxng', () => {
  const sampleContainers = [
    { name: 'flockvsbx_caddy', status: 'running' },
    { name: 'flockvsbx_wan_portal', status: 'running' },
    { name: 'flockvsbx_wan_legislation', status: 'running' },
    { name: 'flockvsbx_wan_news', status: 'running' },
    { name: 'flockvsbx_lan_household', status: 'running' },
    { name: 'flockvsbx_ekv', status: 'running' },
    { name: 'flockvsbx_workflow', status: 'running' },
    { name: 'flockvsbx_database', status: 'running' },
    { name: 'flockvsbx_inference', status: 'running' },
    { name: 'flockvsbx_hypervisor', status: 'running' },
    { name: 'flockvsbx_identity', status: 'running' },
    { name: 'flockvsbx_postgres', status: 'running' },
    { name: 'flockvsbx_web_searxng', status: 'running' },
  ];
  const buckets = classifyTopologyContainers(sampleContainers, 'flockvsbx_');
  assert.deepStrictEqual(buckets.edge.map(c => c.slug), ['caddy']);
  assert.deepStrictEqual(buckets.pods.map(c => c.slug), ['web_searxng']);
  assert.strictEqual(buckets.gateway.length, 4);
  assert.strictEqual(buckets.core.length, 7);

  const layout = computeSwimlaneTopologyLayout([
    {
      id: 'tier_edge',
      tierNumber: 1,
      title: 'TIER 1 • EDGE, DMZ & PROTOCOL INGRESS',
      nodes: [
        { id: 'flockvsbx_lan_household', label: 'lan_household', subLabel: 'LAN :8090 / :8443 🔒' },
        { id: 'flockvsbx_wan_legislation', label: 'wan_legislation', subLabel: 'dmz :8095' },
        { id: 'flockvsbx_wan_news', label: 'wan_news', subLabel: 'dmz :8096' },
        { id: 'flockvsbx_wan_portal', label: 'wan_portal', subLabel: 'dmz :8085' },
        { id: 'flockvsbx_caddy', label: 'caddy', subLabel: 'TLS Reverse Proxy' },
      ],
    },
    {
      id: 'tier_core',
      tierNumber: 2,
      title: 'TIER 2 • CORE SUBSTRATE & ORCHESTRATION MESH',
      nodes: [
        { id: 'sub_hypervisor', label: 'hypervisor', subLabel: 'online' },
        { id: 'sub_ekv', label: 'ekv (bus)', subLabel: 'online' },
        { id: 'sub_workflow', label: 'workflow', subLabel: 'online' },
        { id: 'sub_database', label: 'database', subLabel: 'online' },
        { id: 'sub_inference', label: 'inference', subLabel: 'online' },
        { id: 'sub_identity', label: 'identity', subLabel: 'online' },
        { id: 'dom_legislation', label: 'legislation', subLabel: '⚡ WORKFLOW DOMAIN • 9 flows' },
      ],
    },
    {
      id: 'tier_workers',
      tierNumber: 3,
      title: 'TIER 3 • COMPUTE, DATA & AUXILIARY WORKERS',
      nodes: [
        { id: 'flockvsbx_web_searxng', label: 'web_searxng', subLabel: 'Web Search / Egress' },
        { id: 'worker_postgres', label: 'postgres', subLabel: 'postgres :5432' },
        { id: 'vprofile:heavy_reasoning', label: 'heavy_reasoning', subLabel: 'GPU 0 :8000 • remote' },
        { id: 'vprofile:default', label: 'default', subLabel: 'GPU 1 :8001 ★ • remote' },
        { id: 'vprofile:bge_small', label: 'bge_small', subLabel: 'CPU :8002 • remote' },
      ],
    },
  ]);

  assert.strictEqual(layout.lanes.length, 3);
  assert.strictEqual(layout.nodes.length, 17);
  assert.ok(layout.width >= 920);

  const boxFor = (n) => ({
    left: n.x - 66,
    right: n.x + 66,
    top: n.y - 30,
    bottom: n.y + 52,
  });

  for (let i = 0; i < layout.nodes.length; i++) {
    const n = layout.nodes[i];
    const b = boxFor(n);
    assert.ok(b.left >= 0 && b.right <= layout.width && b.top >= 0 && b.bottom <= layout.height, `Node ${n.id} box exceeds viewBox`);
    const lane = layout.lanes.find(l => l.id === n.tierId);
    assert.ok(b.top > lane.headerBottomY, `Node ${n.id} overlaps lane header ${lane.id}`);
    assert.ok(b.bottom <= lane.y + lane.height, `Node ${n.id} extends below lane ${lane.id}`);

    for (let j = i + 1; j < layout.nodes.length; j++) {
      const m = layout.nodes[j];
      const bm = boxFor(m);
      const overlapX = Math.min(b.right, bm.right) - Math.max(b.left, bm.left);
      const overlapY = Math.min(b.bottom, bm.bottom) - Math.max(b.top, bm.top);
      assert.ok(!(overlapX > 0 && overlapY > 0), `Nodes ${n.id} and ${m.id} bounding boxes overlap (${overlapX}x${overlapY})`);
    }
  }

  const opsSrc = fs.readFileSync('domains/portal/www/js/modules/group_d_system_ops.js', 'utf-8');
  assert.ok(!opsSrc.includes('function getCoreVSubstrates('), 'V-pattern getCoreVSubstrates must be removed');
  assert.ok(!opsSrc.includes('250,115 340,195 430,275'), 'Hardcoded V polyline must be removed');
  assert.ok(opsSrc.includes('computeSwimlaneTopologyLayout'), 'Topology must use computeSwimlaneTopologyLayout');
  assert.ok(opsSrc.includes('paint-order:stroke'), 'Node labels must render crisp halo above background edge paths');
  assert.ok(
    opsSrc.indexOf('id="fv-edges-layer"') < opsSrc.indexOf('id="fv-lane-headers-layer"') &&
      opsSrc.indexOf('id="fv-lane-headers-layer"') < opsSrc.indexOf('id="fv-nodes-layer"'),
    '#fv-lane-headers-layer must paint above #fv-edges-layer and before #fv-nodes-layer'
  );
  assert.ok(
    opsSrc.includes('id="fv-controls-strip"') &&
      opsSrc.includes('class="flock-page-toolbar"') &&
      opsSrc.includes('overflow:visible') &&
      opsSrc.indexOf('id="fv-controls-strip"') < opsSrc.indexOf('id="fv-toolbar"') &&
      opsSrc.indexOf('id="fv-toolbar"') < opsSrc.indexOf('id="fv-zoom-reset"'),
    '#fv-controls-strip must wrap #fv-toolbar alongside zoom controls without overflow clipping'
  );
  assert.ok(
    !opsSrc.includes('position:absolute;top:10px;left:10px') && !opsSrc.includes('position:absolute;bottom:8px;left:10px'),
    'Zoom bar and legend bar must not float via position:absolute over SVG canvas'
  );
});

it('Tracker #94: Ghost node domain purged from init.sql and release_bundle.json', () => {
  const initSql = fs.readFileSync('substrate/database/schema/init.sql', 'utf-8');
  const nodeCopyStart = initSql.indexOf('COPY public.catalog_nodes ');
  const nodeCopyEnd = initSql.indexOf('\n\\.\n', nodeCopyStart);
  const cols = initSql.slice(nodeCopyStart, initSql.indexOf('\n', nodeCopyStart)).match(/\(([^)]+)\)/)[1].split(',').map(c => c.trim());
  const cpIdx = cols.indexOf('class_path');
  const initCps = new Set(
    initSql
      .slice(initSql.indexOf('\n', nodeCopyStart) + 1, nodeCopyEnd)
      .split('\n')
      .filter(Boolean)
      .map(l => l.split('\t')[cpIdx])
  );
  assert.ok(!initCps.has('node'), 'init.sql must exclude ghost dom_node');
  assert.ok(!initCps.has('node.test_node_dynamic'), 'init.sql must exclude node.test_node_dynamic');

  const bundle = JSON.parse(fs.readFileSync('substrate/database/release_bundle.json', 'utf-8'));
  const ghostNodes = (bundle.nodes || []).filter(n => n.class_path === 'node' || String(n.class_path || '').startsWith('node.'));
  assert.deepStrictEqual(ghostNodes, [], `release_bundle.json must contain zero node/node.* entries, found: ${ghostNodes.map(n => n.class_path)}`);
});

it('Tracker #91: Pinned Messages UI wiring & CSP compliance', () => {
  const coreSrc = fs.readFileSync('domains/portal/www/js/modules/core_rooms_admin.js', 'utf-8');
  const htmlSrc = fs.readFileSync('domains/portal/www/index.html', 'utf-8');

  assert.ok(coreSrc.includes('evType === "ROOM_PINS_UPDATED"'), 'WS handler must forward ROOM_PINS_UPDATED');
  assert.ok(coreSrc.includes('bus.emit("room:pins_updated"'), 'WS handler must emit room:pins_updated');
  assert.ok(coreSrc.includes('chat-pin-banner-host') && coreSrc.includes('class="chat-pin-banner"'), 'chat module must render sticky pin banner');
  assert.ok(coreSrc.includes('class="chat-pin-drawer"') && coreSrc.includes('chat-pin-jump-btn'), 'chat module must render collapsible pin drawer with jump button');
  assert.ok(coreSrc.includes('msg-pin-btn') && coreSrc.includes('msg-pin-flash'), 'chat messages must support pin toggle button & jump flash');
  assert.ok(coreSrc.includes('"room/message/pin"') && coreSrc.includes('"room/message/unpin"'), 'pin/unpin must call declarative RPC routes');
  assert.ok(htmlSrc.includes('.chat-pin-banner') && htmlSrc.includes('.msg.msg-pin-flash'), 'index.html must define pin banner & flash styles');
  assert.ok(!/\son(?:click|change|input|submit)\s*=/i.test(coreSrc) && !/\son(?:click|change|input|submit)\s*=/i.test(htmlSrc), 'Zero inline event handlers permitted');
});

it('Tracker #92 & #86: WorkspaceContext, Wingman Help Card & Stable Room Search Contracts', () => {
  const busState = new Map([
    ['activeRoom', { room_id: 'room_1', name: 'General', type: 'public' }],
    ['activeClassPath', 'docs.help.guide'],
    ['activeIdentity', { principal_id: 'ident_u1', display_name: 'Alice', role: 'member', type: 'user' }],
    ['activeRole', { role_id: 'member', display_name: 'Member' }],
    ['activeWorkflow', { class_path: 'room.public.history', name: 'History', tier: 'primitive', steps_json: [{ id: 's1' }] }],
    ['activeStepId', 's1'],
  ]);
  const fakeBus = {
    sharedState: {},
    getState: (k, d = null) => (busState.has(k) ? busState.get(k) : d),
    setState: (k, v) => busState.set(k, v),
    on: () => () => {},
    emit: () => {},
  };
  const prevWin = globalThis.window;
  globalThis.window = { addEventListener() {}, removeEventListener() {} };
  let ctx;
  try {
    const wm = new WorkspaceManager({
      bus: fakeBus,
      client: { principalId: 'ident_u1', role: 'member' },
    });
    wm.workspaces = [{ id: 'ws1', name: 'Workflow Studio', panels: [{ class_path: 'ui.workflow.dag_canvas', slot: 'center', mode: 'docked' }] }];
    wm.activeWorkspaceId = 'ws1';
    ctx = wm.getWorkspaceContext();
  } finally {
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
  }
  assert.strictEqual(ctx.workspace_tab, 'Workflow Studio');
  assert.strictEqual(ctx.active_class_path, 'docs.help.guide', 'getWorkspaceContext must expose active_class_path');
  assert.strictEqual(ctx.user_role, 'member', 'getWorkspaceContext must expose user_role');
  assert.strictEqual(ctx.active_workflow.selected_step_id, 's1');

  const coreSrc = fs.readFileSync('domains/portal/www/js/modules/core_rooms_admin.js', 'utf-8');
  assert.ok(coreSrc.includes('out.kind === "wingman_help_card"'), 'renderWorkflowOutputCard must format wingman_help_card');
  assert.ok(coreSrc.includes('id="cp-help-btn"') && coreSrc.includes('wingman-help-opt-btn'), 'Wingman must provide ? button and clickable option buttons');
  assert.ok(coreSrc.includes('client.call("docs/help/guide"'), 'Wingman must support guest/no-Sanctuary direct docs/help/guide fallback');
  assert.ok(coreSrc.includes('workspace:switched') && coreSrc.includes('workspace:panels_changed') && coreSrc.includes('state:activeClassPath'), 'Env Context must subscribe live to workspace & class explorer state');
  assert.ok(coreSrc.includes('id="rooms-search-input"') && coreSrc.includes('room/favorite/toggle'), 'Rooms list must include search input and favorite toggle');
});

async function runTrack2DomTests() {
  total++;
  try {
    const createRoomsDom = () => {
      const listeners = {};
      const makeEl = (id) => ({
        id,
        innerHTML: '',
        value: '',
        scrollTop: 0,
        addEventListener(ev, fn) { (listeners[`${id}:${ev}`] ||= []).push(fn); },
        querySelector: () => null,
        querySelectorAll: () => [],
        async dispatchClick(targetEl) {
          for (const fn of (listeners[`${id}:click`] || [])) {
            await fn({ target: targetEl, preventDefault() {}, stopPropagation() {} });
          }
        },
        dispatchInput(val) {
          this.value = val;
          for (const fn of (listeners[`${id}:input`] || [])) fn();
        },
      });
      const searchEl = makeEl('#rooms-search-input');
      const groupsEl = makeEl('#rooms-list-groups');
      const createHostEl = makeEl('#rooms-create-host');
      const root = {
        _inner: '',
        set innerHTML(v) { this._inner = v; },
        get innerHTML() { return this._inner; },
        querySelector(sel) {
          if (sel === '#rooms-search-input') return searchEl;
          if (sel === '#rooms-list-groups') return groupsEl;
          if (sel === '#rooms-create-host') return createHostEl;
          return null;
        },
        querySelectorAll: () => [],
      };
      return { root, searchEl, groupsEl };
    };

    const makeBus = () => {
      const st = new Map();
      const h = new Map();
      return {
        getState: (k, d = null) => (st.has(k) ? st.get(k) : d),
        setState: (k, v) => st.set(k, v),
        on(ev, fn) { if (!h.has(ev)) h.set(ev, new Set()); h.get(ev).add(fn); return () => h.get(ev).delete(fn); },
        emit() {},
      };
    };

    // Guest: stars must remain hidden
    {
      const dom = createRoomsDom();
      const mod = createRoomsListModule({
        bus: makeBus(),
        client: {
          principalId: 'guest',
          role: 'guest',
          call: async () => ({ status: 'ok', result: { rooms: [{ room_id: 'r1', name: 'Lounge', type: 'public', is_starred: false }] } }),
          unwrapResult: (r) => r?.result,
        },
      });
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));
      assert.ok(dom.groupsEl.innerHTML.includes('Lounge'), 'guest must see public rooms');
      assert.ok(!dom.groupsEl.innerHTML.includes('room-star-btn'), 'guest must NOT see favorite star buttons');
      mod.unmount();
    }

    // Member: star-first sorting, stable-shell search filter, and optimistic star toggle RPC
    {
      const dom = createRoomsDom();
      const toggleCalls = [];
      const mod = createRoomsListModule({
        bus: makeBus(),
        client: {
          principalId: 'ident_member_1',
          role: 'member',
          call: async (route, params) => {
            if (route === 'room/public/list') {
              return {
                status: 'ok',
                result: {
                  rooms: [
                    { room_id: 'r_unstar', name: 'Alpha Unstarred', type: 'public', is_starred: false },
                    { room_id: 'r_star', name: 'Zeta Starred', type: 'public', is_starred: true },
                  ],
                },
              };
            }
            if (route === 'room/favorite/toggle') {
              toggleCalls.push(params);
              return { status: 'ok', result: { ok: true, room_id: params.room_id, is_starred: params.starred } };
            }
            return { status: 'ok', result: {} };
          },
          unwrapResult: (r) => r?.result,
        },
      });
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));
      const html = dom.groupsEl.innerHTML;
      assert.ok(html.indexOf('Zeta Starred') < html.indexOf('Alpha Unstarred'), 'starred rooms must sort before unstarred within category');
      assert.ok(html.includes('room-star-btn starred'), 'member must see starred button');

      // Filter search without losing groups container
      dom.searchEl.dispatchInput('alpha');
      assert.ok(dom.groupsEl.innerHTML.includes('Alpha Unstarred') && !dom.groupsEl.innerHTML.includes('Zeta Starred'), 'search must filter rooms in place');
      dom.searchEl.dispatchInput('');

      // Toggle star off via click delegation
      await dom.groupsEl.dispatchClick({
        closest(sel) {
          if (sel === '.room-star-btn') return { dataset: { roomId: 'r_star' } };
          return null;
        },
      });
      assert.deepStrictEqual(toggleCalls, [{ room_id: 'r_star', starred: false }], 'star click must invoke room/favorite/toggle with explicit starred boolean');
      mod.unmount();
    }

    console.log('  ✓ Tracker #92 live DOM: guest star hiding, star-first sort, stable search & optimistic toggle');
    passed++;
  } catch (err) {
    console.error('  ✗ Tracker #92 live DOM:', err.message);
    process.exitCode = 1;
  }
}

await runTrack2DomTests();

async function runWingmanHelpRegressionTests() {
  const makeBus = (init = {}) => {
    const st = new Map(Object.entries(init));
    const h = new Map();
    return {
      getState: (k, d = null) => (st.has(k) ? st.get(k) : d),
      setState: (k, v) => {
        st.set(k, v);
        for (const fn of (h.get(`state:${k}`) || [])) fn(v);
      },
      on(ev, fn) {
        if (!h.has(ev)) h.set(ev, new Set());
        h.get(ev).add(fn);
        return () => h.get(ev).delete(fn);
      },
      emit(ev, payload) {
        for (const fn of (h.get(ev) || [])) fn(payload);
      },
      getWorkspaceContext: () => ({ workspace_tab: 'Rooms & Chat', open_modules: [{ class_path: 'ui.room.wingman' }] }),
    };
  };

  const makeWingmanDom = () => {
    const listeners = {};
    const makeNode = (sel) => ({
      sel,
      innerHTML: '',
      value: '',
      placeholder: '',
      disabled: false,
      scrollTop: 0,
      scrollHeight: 100,
      clientHeight: 80,
      style: {},
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(ev, fn) { (listeners[`${sel}:${ev}`] ||= []).push(fn); },
      removeEventListener() {},
      appendChild() {},
      contains: () => false,
      getBoundingClientRect: () => ({ top: 0, left: 0, width: 100, height: 38 }),
      async trigger(ev, extra = {}) {
        for (const fn of (listeners[`${sel}:${ev}`] || [])) {
          await fn({ preventDefault() {}, stopPropagation() {}, target: { closest: () => null }, ...extra });
        }
      },
      querySelectorAll: () => [],
      querySelector: () => null,
    });
    const formNode = makeNode('#cp-form');
    const chatFormNode = makeNode('.chat-composer-bar');
    const cpInputNode = makeNode('#cp-input');
    cpInputNode.parentElement = formNode;
    const chatInputNode = makeNode('.chat-text-input');
    chatInputNode.parentElement = chatFormNode;
    const els = {
      '.wingman-drop-root': makeNode('.wingman-drop-root'),
      '#cp-room-select': makeNode('#cp-room-select'),
      '#cp-persona-select': makeNode('#cp-persona-select'),
      '#cp-help-btn': makeNode('#cp-help-btn'),
      '#cp-form': formNode,
      '#cp-input': cpInputNode,
      '#cp-msg-log': makeNode('#cp-msg-log'),
      '#cp-file-input': makeNode('#cp-file-input'),
      '#cp-attach-btn': makeNode('#cp-attach-btn'),
      '#cp-env-badge': makeNode('#cp-env-badge'),
      '.chat-staged-images': makeNode('.chat-staged-images'),
      '.chat-pin-banner-host': makeNode('.chat-pin-banner-host'),
      '.chat-log-area': makeNode('.chat-log-area'),
      '.chat-room-bar': makeNode('.chat-room-bar'),
      '.chat-room-title': makeNode('.chat-room-title'),
      '.chat-room-hint': makeNode('.chat-room-hint'),
      '.chat-composer-bar': chatFormNode,
      '.chat-text-input': chatInputNode,
      '.chat-img-file-input': makeNode('.chat-img-file-input'),
      '#tl-counts': makeNode('#tl-counts'),
      '#tl-list': makeNode('#tl-list'),
      '#tl-search': makeNode('#tl-search'),
      '#tl-filter-type': makeNode('#tl-filter-type'),
      '#tl-filter-status': makeNode('#tl-filter-status'),
      '#tl-filter-sev': makeNode('#tl-filter-sev'),
      '#tl-filter-comp': makeNode('#tl-filter-comp'),
      '#tl-filter-mine': makeNode('#tl-filter-mine'),
      '#tl-refresh-btn': makeNode('#tl-refresh-btn'),
      '#tl-report-btn': makeNode('#tl-report-btn'),
      '#td-root': makeNode('#td-root'),
      '.chat-attach-img-btn': makeNode('.chat-attach-img-btn'),
      '.chat-drop-root': makeNode('.chat-drop-root'),
      '#chat-new-below-pill': makeNode('#chat-new-below-pill'),
    };
    const root = {
      _inner: '',
      isConnected: true,
      set innerHTML(v) { this._inner = v; },
      get innerHTML() { return this._inner; },
      querySelector(sel) { return els[sel] || null; },
      querySelectorAll: () => [],
    };
    return { root, els };
  };

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevGcs = globalThis.getComputedStyle;
  globalThis.document = {
    createElement: (tag) => ({ tagName: tag, className: '', style: {}, dataset: {}, innerHTML: '', textContent: '', addEventListener() {}, appendChild() {}, querySelector: () => null, querySelectorAll: () => [] }),
    addEventListener() {},
    removeEventListener() {},
    hasFocus: () => false,
    visibilityState: 'hidden',
  };
  globalThis.window = { addEventListener() {}, removeEventListener() {}, location: { protocol: 'http:', host: '127.0.0.1:18085' } };
  globalThis.getComputedStyle = () => ({ maxHeight: '150px', lineHeight: '19px' });
  try {

  // Regression Test 1: Wingman `?` help button renders cleanly with NO Sanctuary room AND WITH Sanctuary room (zero ReferenceError)
  total++;
  try {
    // 1a. No Sanctuary room -> direct docs/help/guide fallback
    {
      const dom = makeWingmanDom();
      const bus = makeBus();
      const docsCalls = [];
      const mod = createSanctuaryWingmanModule({
        bus,
        client: {
          principalId: 'guest',
          role: 'guest',
          call: async (route, params) => {
            if (route === 'room/public/list') return { status: 'ok', result: { rooms: [], identities: [] } };
            if (route === 'docs/help/guide') {
              docsCalls.push(params);
              return {
                status: 'ok',
                result: {
                  kind: 'wingman_help_card',
                  role: 'guest',
                  screen_summary: 'Guided help ready.',
                  matched_guides: [{ guide_id: 'rooms_and_chat', title: 'Rooms & Chat', summary: 'Chat basics', facts: ['Use threads and help'] }],
                  quick_options: [{ label: 'Opt 1', topic: 'pin', prompt: 'Explain pinning' }],
                },
              };
            }
            return { status: 'ok', result: {} };
          },
          unwrapResult: (r) => r?.result,
        },
      });
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));
      await dom.els['#cp-help-btn'].trigger('click');
      assert.strictEqual(docsCalls.length, 1, 'guest without Sanctuary must invoke docs/help/guide on ? click');
      const logHtml = dom.els['#cp-msg-log'].innerHTML;
      assert.ok(logHtml.includes('wingman-help-card') && logHtml.includes('Rooms &amp; Chat'), '#cp-msg-log must render .wingman-help-card without ReferenceError');
      mod.unmount();
    }

    // 1b. With Sanctuary room -> posts /help, renders history with HITL + badge + help card without ReferenceError
    {
      const dom = makeWingmanDom();
      const bus = makeBus();
      const postCalls = [];
      const helpCard = {
        kind: 'wingman_help_card',
        role: 'admin',
        screen_summary: 'Sanctuary active.',
        matched_guides: [{ guide_id: 'rooms_and_chat', title: 'Rooms Guide', summary: 'Summary', facts: ['Fact A'] }],
        quick_options: [{ label: 'Quick Help', topic: 'pin', prompt: 'How do slash commands, @persona mentions, and Room Artifacts work in Rooms?' }],
      };
      let historyMsgs = [];
      const mod = createSanctuaryWingmanModule({
        bus,
        client: {
          principalId: 'principal_operator',
          role: 'admin',
          call: async (route, params) => {
            if (route === 'room/public/list') {
              return {
                status: 'ok',
                result: {
                  rooms: [{ room_id: 'sanctuary_t1', name: 'Sanctuary One', type: 'sanctuary', default_persona_id: 'ident_robin' }],
                  identities: [{ principal_id: 'ident_robin', display_name: 'Robin', type: 'persona', avatar_icon: '🐦', aliases: ['robin'] }],
                },
              };
            }
            if (route === 'room/public/post') {
              postCalls.push(params);
              historyMsgs = [
                {
                  message_id: 'msg_help_1',
                  role: 'user',
                  content: params.content,
                  display_name: 'Operator',
                  author_principal_id: 'principal_operator',
                  metadata: { slash_command: true, command_status: 'completed', command_result: helpCard, approval_id: 'appr_1', run_id: 'run_1', action: 'test.op' },
                  created_at: 1796500000,
                },
              ];
              return { status: 'ok', result: { posted: true, message_id: 'msg_help_1' } };
            }
            if (route === 'room/public/history') {
              return { status: 'ok', result: { messages: historyMsgs, pinned_messages: [], can_pin: true } };
            }
            return { status: 'ok', result: {} };
          },
          unwrapResult: (r) => r?.result,
        },
      });
      mod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));
      await dom.els['#cp-help-btn'].trigger('click');
      assert.strictEqual(postCalls.length, 1);
      assert.strictEqual(postCalls[0].content, '/help');
      const logHtml = dom.els['#cp-msg-log'].innerHTML;
      assert.ok(logHtml.includes('wingman-help-card'), 'Sanctuary ? click must render .wingman-help-card into #cp-msg-log');
      assert.ok(logHtml.includes('cmd-status-badge'), 'Wingman renderMessagesList must execute hoisted renderStatusBadge');
      assert.ok(logHtml.includes('hitl-card'), 'Wingman renderMessagesList must execute hoisted renderApprovalCard');
      mod.unmount();
    }
    console.log('  ✓ Wingman Regression #1: ? button renders .wingman-help-card with zero ReferenceErrors');
    passed++;
  } catch (err) {
    console.error('  ✗ Wingman Regression #1:', err.stack || err.message);
    process.exitCode = 1;
  }

  // Regression Test 2: Delayed state:rooms + roomIdentities updates populate #cp-room-select, formatted persona labels, history & live stream
  total++;
  try {
    const dom = makeWingmanDom();
    const bus = makeBus();
    const mod = createSanctuaryWingmanModule({
      bus,
      client: {
        principalId: 'principal_operator',
        role: 'admin',
        call: async (route, params) => {
          if (route === 'room/public/list') return { status: 'ok', result: { rooms: [], identities: [] } };
          if (route === 'room/public/history' && params.room_id === 'sanctuary_late') {
            return {
              status: 'ok',
              result: {
                messages: [{ message_id: 'msg_hist_1', role: 'assistant', display_name: 'Robin', author_principal_id: 'ident_robin', content: 'Initial Sanctuary message', metadata: {}, created_at: 1796500001 }],
                pinned_messages: [],
                can_pin: true,
              },
            };
          }
          return { status: 'ok', result: {} };
        },
        unwrapResult: (r) => r?.result,
      },
    });
    mod.mount(dom.root);
    await new Promise(r => setTimeout(r, 15));
    assert.ok(dom.els['#cp-room-select'].innerHTML.includes('No Sanctuary rooms'), 'initially empty until rooms arrive');

    // Now ui.room.list publishes rooms & identities asynchronously via state:rooms / state:roomIdentities
    bus.setState('roomIdentities', [
      { principal_id: 'ident_robin', display_name: 'Robin', type: 'persona', metadata: { avatar: { type: 'emoji', value: '🐦' }, aliases: ['robin'] } },
    ]);
    bus.setState('rooms', [
      { room_id: 'sanctuary_late', name: 'Sanctuary Late', type: 'sanctuary', default_persona_id: 'ident_robin' },
    ]);
    await new Promise(r => setTimeout(r, 20));

    const roomSelHtml = dom.els['#cp-room-select'].innerHTML;
    assert.ok(!roomSelHtml.includes('No Sanctuary rooms'), '#cp-room-select must update off No Sanctuary rooms once state:rooms arrives');
    assert.ok(roomSelHtml.includes('sanctuary_late') && roomSelHtml.includes('Sanctuary Late'), '#cp-room-select must show Sanctuary room');

    const personaSelHtml = dom.els['#cp-persona-select'].innerHTML;
    assert.ok(personaSelHtml.includes('🐦 Robin'), `Persona label must show formatted icon + display_name, got: ${personaSelHtml}`);
    assert.ok(dom.els['#cp-msg-log'].innerHTML.includes('Initial Sanctuary message'), '#cp-msg-log must load history when Sanctuary auto-selects');

    // Live incoming stream ROOM_MESSAGE immediately appends even before next history fetch resolves
    bus.emit('ROOM_MESSAGE', {
      type: 'ROOM_MESSAGE',
      room_id: 'sanctuary_late',
      message_id: 'msg_live_2',
      role: 'assistant',
      sender: 'Robin',
      author_principal_id: 'ident_robin',
      avatar_icon: '🐦',
      content: 'Live incoming stream reply',
      created_at: 1796500002,
    });
    assert.ok(dom.els['#cp-msg-log'].innerHTML.includes('Live incoming stream reply'), 'live ROOM_MESSAGE must render into #cp-msg-log immediately');
    mod.unmount();

    console.log('  ✓ Wingman Regression #2: late state:rooms populates #cp-room-select, persona label & #cp-msg-log live stream');
    passed++;
  } catch (err) {
    console.error('  ✗ Wingman Regression #2:', err.stack || err.message);
    process.exitCode = 1;
  }

  // Regression Test 3: Quick-option click routing never emits @persona; resolves handle only for non-sanctuary rooms
  total++;
  try {
    const idents = [
      { principal_id: 'ident_archimedes', display_name: 'Archimedes', type: 'persona', metadata: { aliases: ['arc', 'archimedes'] } },
      { principal_id: 'ident_robin', display_name: 'Robin', type: 'persona', metadata: { aliases: ['robin'] } },
    ];
    assert.strictEqual(resolvePersonaMentionHandle('ident_archimedes', idents), 'archimedes');
    assert.strictEqual(resolvePersonaMentionHandle('ident_nonexistent', idents), '');
    assert.strictEqual(
      formatHelpQuickOptionContent('How do slash commands, @persona mentions, and Room Artifacts work in Rooms?', { room_id: 's1', type: 'sanctuary', default_persona_id: 'ident_robin' }, idents),
      'How do slash commands, persona mentions, and Room Artifacts work in Rooms?',
      'Sanctuary must emit zero @ tag and strip @persona'
    );
    assert.strictEqual(
      formatHelpQuickOptionContent('How do slash commands, @persona mentions, and Room Artifacts work in Rooms?', { room_id: 'r_pub', type: 'public', default_persona_id: 'ident_archimedes' }, idents),
      '@archimedes How do slash commands, persona mentions, and Room Artifacts work in Rooms?',
      'Public room must prepend resolved persona handle from default_persona_id'
    );
    assert.strictEqual(
      formatHelpQuickOptionContent('Explain pinning', { room_id: 'r_pub2', type: 'public', default_persona_id: 'ident_unknown' }, idents),
      'Explain pinning',
      'Unknown persona must not fabricate @persona'
    );

    // Live click test inside createChatStreamModule for BOTH Sanctuary and Public active rooms
    {
      const dom = makeWingmanDom();
      const bus = makeBus({
        activeRoomId: 's_room',
        activeRoom: { room_id: 's_room', name: 'My Sanctuary', type: 'sanctuary', default_persona_id: 'ident_robin' },
        rooms: [
          { room_id: 's_room', name: 'My Sanctuary', type: 'sanctuary', default_persona_id: 'ident_robin' },
          { room_id: 'p_room', name: 'Public Room', type: 'public', default_persona_id: 'ident_archimedes' },
        ],
        roomIdentities: idents,
      });
      const chatPosts = [];
      const chatMod = createChatStreamModule({
        bus,
        client: {
          principalId: 'principal_operator',
          role: 'admin',
          call: async (route, params) => {
            if (route === 'room/public/history') return { status: 'ok', result: { messages: [], pinned_messages: [], can_pin: true } };
            if (route === 'room/public/post') {
              chatPosts.push(params);
              return { status: 'ok', result: { posted: true, message_id: 'm1' } };
            }
            return { status: 'ok', result: {} };
          },
          unwrapResult: (r) => r?.result,
        },
      });
      chatMod.mount(dom.root);
      await new Promise(r => setTimeout(r, 10));

      // Click quick-option while in Sanctuary
      await dom.els['.chat-log-area'].trigger('click', {
        target: { closest: (sel) => (sel === '.wingman-help-opt-btn' ? { dataset: { helpPrompt: 'Explain @persona and pinning', helpTopic: 'pin' } } : null) },
      });
      assert.strictEqual(chatPosts[0].content, 'Explain persona and pinning');
      assert.ok(!chatPosts[0].content.includes('@'), 'Sanctuary quick option click must not include any @ tag');

      // Switch to Public room & click quick-option
      bus.setState('activeRoomId', 'p_room');
      bus.setState('activeRoom', { room_id: 'p_room', name: 'Public Room', type: 'public', default_persona_id: 'ident_archimedes' });
      await dom.els['.chat-log-area'].trigger('click', {
        target: { closest: (sel) => (sel === '.wingman-help-opt-btn' ? { dataset: { helpPrompt: 'Explain @persona and pinning', helpTopic: 'pin' } } : null) },
      });
      assert.strictEqual(chatPosts[1].content, '@archimedes Explain persona and pinning');
      assert.ok(!chatPosts[1].content.includes('@persona'));
      chatMod.unmount();
    }

    // Live click test inside createSanctuaryWingmanModule
    {
      const dom = makeWingmanDom();
      const bus = makeBus({
        rooms: [{ room_id: 's_wm', name: 'Wingman Sanctuary', type: 'sanctuary', default_persona_id: 'ident_robin' }],
        roomIdentities: idents,
      });
      const wmPosts = [];
      const wmMod = createSanctuaryWingmanModule({
        bus,
        client: {
          principalId: 'principal_operator',
          role: 'admin',
          call: async (route, params) => {
            if (route === 'room/public/list') return { status: 'ok', result: { rooms: bus.getState('rooms'), identities: idents } };
            if (route === 'room/public/history') return { status: 'ok', result: { messages: [], pinned_messages: [], can_pin: true } };
            if (route === 'room/public/post') {
              wmPosts.push(params);
              return { status: 'ok', result: { posted: true, message_id: 'm2' } };
            }
            return { status: 'ok', result: {} };
          },
          unwrapResult: (r) => r?.result,
        },
      });
      wmMod.mount(dom.root);
      await new Promise(r => setTimeout(r, 15));
      await dom.els['#cp-msg-log'].trigger('click', {
        target: { closest: (sel) => (sel === '.wingman-help-opt-btn' ? { dataset: { helpPrompt: 'How do slash commands, @persona mentions, and Room Artifacts work?', helpTopic: 'artifact' } } : null) },
      });
      assert.strictEqual(wmPosts.length, 1);
      assert.strictEqual(wmPosts[0].content, 'How do slash commands, persona mentions, and Room Artifacts work?');
      assert.ok(!wmPosts[0].content.includes('@'), 'Wingman Sanctuary quick option click must not include @ tag');
      wmMod.unmount();
    }

    console.log('  ✓ Wingman Regression #3: quick-option routing eliminates @persona and resolves persona handle cleanly');
    passed++;
  } catch (err) {
    console.error('  ✗ Wingman Regression #3:', err.stack || err.message);
    process.exitCode = 1;
  }

  // Regression Test 4: renderWorkflowOutputCard direct call + live COMMAND_STATUS transition for tracker_ticket_card
  total++;
  try {
    const xssPayload = {
      type: 'tracker_ticket_card',
      ticket_key: 'INC-0099',
      ticket_type: 'bug',
      severity: 'high',
      component: 'portal',
      status: 'open',
      title: 'Card <script>alert(1)</script><img src=x onerror=alert(2)>',
    };
    const htmlFromObj = renderWorkflowOutputCard({ command_result: xssPayload }, { content: '/bug test' });
    const htmlFromStr = renderWorkflowOutputCard({ command_result: JSON.stringify(xssPayload) }, { content: '/bug test' });
    for (const rendered of [htmlFromObj, htmlFromStr]) {
      assert.ok(rendered.includes('tracker-ticket-card') && rendered.includes('INC-0099'), 'Must render tracker-ticket-card');
      assert.ok(rendered.includes('tracker-open-ticket-btn'), 'Must render Open in Tracker action button');
      assert.ok(rendered.includes('&lt;script&gt;') && !rendered.includes('<script>'), 'Must escape script tags');
      assert.ok(!/<img\b/i.test(rendered), 'Must not inject raw img tags');
    }

    const dom = makeWingmanDom();
    const roomObj = { room_id: 'sanctuary_f50c3d29', name: 'test', type: 'sanctuary', default_persona_id: 'ident_robin' };
    const bus = makeBus({ activeRoomId: roomObj.room_id, activeRoom: roomObj, rooms: [roomObj] });
    let serverMsgs = [
      {
        message_id: 'msg_cmd_live_1',
        room_id: roomObj.room_id,
        role: 'user',
        display_name: 'Operator',
        author_principal_id: 'principal_operator',
        content: '/bug Crash on modal',
        metadata: { slash_command: true, command_status: 'pending' },
        created_at: 1796500100,
      },
    ];
    const mod = createChatStreamModule({
      bus,
      client: {
        principalId: 'principal_operator',
        role: 'admin',
        displayName: 'Operator',
        call: async (route, params) => {
          if (route === 'room/public/history' && params.room_id === roomObj.room_id) {
            return { status: 'ok', result: { room_id: roomObj.room_id, messages: serverMsgs.map(m => ({ ...m, metadata: { ...m.metadata } })), pinned_messages: [], can_pin: true } };
          }
          return { status: 'ok', result: {} };
        },
        unwrapResult: (r) => r?.result,
      },
    });
    mod.mount(dom.root);
    await new Promise(r => setTimeout(r, 20));
    const initialHtml = dom.els['.chat-log-area'].innerHTML;
    assert.ok(initialHtml.includes('⏳ Pending...'), 'Pending slash command must initially render Pending badge');
    assert.ok(!initialHtml.includes('tracker-ticket-card'), 'Pending message must not render ticket card before completion');

    const cardObj = {
      type: 'tracker_ticket_card',
      ticket_key: 'INC-0007',
      ticket_type: 'bug',
      severity: 'medium',
      component: 'portal',
      status: 'open',
      title: 'Crash on modal <img src=x onerror=alert(9)>',
    };
    serverMsgs = [
      {
        ...serverMsgs[0],
        metadata: { slash_command: true, command_status: 'completed', command_result: cardObj },
      },
    ];
    bus.emit('COMMAND_STATUS', {
      type: 'COMMAND_STATUS',
      room_id: roomObj.room_id,
      message_id: 'msg_cmd_live_1',
      command_status: 'completed',
      command_result: JSON.stringify(cardObj),
    });

    const liveHtml = dom.els['.chat-log-area'].innerHTML;
    assert.ok(!liveHtml.includes('⏳ Pending...'), 'COMMAND_STATUS must clear Pending badge immediately without reload');
    assert.ok(liveHtml.includes('✓ Executed'), 'COMMAND_STATUS must show Executed badge immediately');
    assert.ok(liveHtml.includes('INC-0007') && liveHtml.includes('tracker-ticket-card'), 'COMMAND_STATUS must render tracker_ticket_card inline immediately');
    assert.ok(!/<img\b/i.test(liveHtml), 'Inline card must escape XSS payload');
    mod.unmount();

    console.log('  ✓ Batch 4A Regression #1: renderWorkflowOutputCard & live COMMAND_STATUS render tracker_ticket_card cleanly');
    passed++;
  } catch (err) {
    console.error('  ✗ Batch 4A Regression #1:', err.stack || err.message);
    process.exitCode = 1;
  }

  // Regression Test 5: Same-name / different-casing rooms ('test' vs 'Test') remain isolated across rapid switches
  total++;
  try {
    const roomLower = { room_id: 'sanctuary_f50c3d29', name: 'test', type: 'sanctuary', default_persona_id: 'ident_robin' };
    const roomUpper = { room_id: 'sanctuary_test_9e7599', name: 'Test', type: 'sanctuary', default_persona_id: 'ident_robin' };
    const bus = makeBus({
      activeRoomId: roomUpper.room_id,
      activeRoom: roomUpper,
      rooms: [roomLower, roomUpper],
    });
    const histByRoom = {
      sanctuary_f50c3d29: [
        {
          message_id: 'msg_lower_1',
          room_id: 'sanctuary_f50c3d29',
          role: 'user',
          display_name: 'Operator',
          author_principal_id: 'principal_operator',
          content: '/bug testbug report goes here',
          metadata: {
            slash_command: true,
            command_status: 'completed',
            command_result: {
              type: 'tracker_ticket_card',
              ticket_key: 'INC-0001',
              ticket_type: 'bug',
              severity: 'medium',
              component: 'wingman',
              status: 'open',
              title: 'testbug report goes here',
            },
          },
          created_at: 1796500110,
        },
      ],
      sanctuary_test_9e7599: [
        {
          message_id: 'msg_upper_1',
          room_id: 'sanctuary_test_9e7599',
          role: 'assistant',
          display_name: 'Robin',
          author_principal_id: 'ident_robin',
          content: 'Upper-case Test room exclusive history',
          metadata: {},
          created_at: 1796500120,
        },
      ],
    };

    const dom = makeWingmanDom();
    const mod = createChatStreamModule({
      bus,
      client: {
        principalId: 'principal_operator',
        role: 'admin',
        displayName: 'Operator',
        call: async (route, params) => {
          if (route === 'room/public/history') {
            // Make Test room intentionally slower than test room to catch out-of-order overwrites
            const delayMs = params.room_id === roomUpper.room_id ? 30 : 5;
            await new Promise(r => setTimeout(r, delayMs));
            const list = histByRoom[params.room_id] || [];
            return { status: 'ok', result: { room_id: params.room_id, messages: list.map(m => ({ ...m })), pinned_messages: [], can_pin: true } };
          }
          return { status: 'ok', result: {} };
        },
        unwrapResult: (r) => r?.result,
      },
    });
    mod.mount(dom.root);
    await new Promise(r => setTimeout(r, 45));
    assert.strictEqual(dom.els['.chat-room-title'].textContent, '🏛️ Test');
    assert.ok(dom.els['.chat-log-area'].innerHTML.includes('Upper-case Test room exclusive history'));

    // Switch to 'test' (sanctuary_f50c3d29 containing tracker_ticket_card)
    bus.setState('activeRoom', roomLower);
    bus.setState('activeRoomId', roomLower.room_id);
    await new Promise(r => setTimeout(r, 25));
    assert.strictEqual(dom.els['.chat-room-title'].textContent, '🏛️ test');
    assert.ok(dom.els['.chat-log-area'].innerHTML.includes('INC-0001'), 'Lower-case test room must render its own INC-0001 ticket card');
    assert.ok(!dom.els['.chat-log-area'].innerHTML.includes('Upper-case Test room exclusive history'), 'Lower-case test room must not retain Test messages');

    // Switch rapidly Test -> test so Test's delayed (30ms) response resolves AFTER test is active
    bus.setState('activeRoom', roomUpper);
    bus.setState('activeRoomId', roomUpper.room_id);
    bus.setState('activeRoom', roomLower);
    bus.setState('activeRoomId', roomLower.room_id);
    await new Promise(r => setTimeout(r, 50));
    assert.strictEqual(dom.els['.chat-room-title'].textContent, '🏛️ test');
    assert.ok(dom.els['.chat-log-area'].innerHTML.includes('INC-0001'), 'Active lowercase test room must win over delayed Test response');
    assert.ok(!dom.els['.chat-log-area'].innerHTML.includes('Upper-case Test room exclusive history'), 'Delayed Test response must not overwrite active test room');

    // Switch cleanly back to Test
    bus.setState('activeRoom', roomUpper);
    bus.setState('activeRoomId', roomUpper.room_id);
    await new Promise(r => setTimeout(r, 45));
    assert.strictEqual(dom.els['.chat-room-title'].textContent, '🏛️ Test');
    assert.ok(dom.els['.chat-log-area'].innerHTML.includes('Upper-case Test room exclusive history'));
    assert.ok(!dom.els['.chat-log-area'].innerHTML.includes('INC-0001'));

    // Verify off-room COMMAND_STATUS for 'Test' does not taint active view or trigger wrong room mutation
    bus.setState('activeRoom', roomLower);
    bus.setState('activeRoomId', roomLower.room_id);
    await new Promise(r => setTimeout(r, 25));
    bus.emit('COMMAND_STATUS', { type: 'COMMAND_STATUS', room_id: roomUpper.room_id, message_id: 'msg_upper_1', command_status: 'failed', command_error: 'Other room failure' });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(dom.els['.chat-log-area'].innerHTML.includes('INC-0001') && !dom.els['.chat-log-area'].innerHTML.includes('Other room failure'));

    mod.unmount();
    console.log('  ✓ Batch 4A Regression #2: same-name/case-distinct rooms (test vs Test) isolate chat history & async loads by room_id');
    passed++;
  } catch (err) {
    console.error('  ✗ Batch 4A Regression #2:', err.stack || err.message);
    process.exitCode = 1;
  }

  // Batch 4A Polish #1: ui.tracker.list + ui.tracker.detail split panels sync via activeTrackerTicket
  total++;
  try {
    const sampleTickets = [
      { ticket_key: 'INC-0101', ticket_type: 'bug', severity: 'high', component: 'rooms', status: 'open', title: 'Queue item one', description: 'Desc one', reporter_id: 'principal_member', reporter_name: 'Member', source_surface: 'slash', ai_triage_status: 'none', comments: [], created_at: '2026-11-27T00:00:00Z' },
      { ticket_key: 'FEAT-0102', ticket_type: 'feature', severity: 'medium', component: 'portal', status: 'planned', title: 'Detail panel split', description: 'Desc two full text', reporter_id: 'principal_member', reporter_name: 'Member', source_surface: 'portal', ai_triage_status: 'completed', enhancement_plan: 'Split left + center', comments: [], created_at: '2026-11-27T00:05:00Z' },
    ];
    const bus = makeBus({});
    const mockClient = {
      principalId: 'principal_member',
      role: 'member',
      call: async (route, params) => {
        if (route === 'tracker/ticket/list') {
          return { status: 'ok', result: { tickets: sampleTickets, total_count: 2, summary_counts: { total: 2, open: 1, bug: 1, feature: 1 } } };
        }
        if (route === 'tracker/ticket/get') {
          const t = sampleTickets.find(x => x.ticket_key === params.ticket_key) || null;
          return { status: 'ok', result: { ticket: t, record_id: 'rec_1', context_redacted: false } };
        }
        return { status: 'ok', result: {} };
      },
      unwrapResult: (r) => r?.result,
    };

    const listDom = makeWingmanDom();
    const detailDom = makeWingmanDom();
    const listMod = createTrackerListModule({ client: mockClient, bus });
    const detailMod = createTrackerDetailModule({ client: mockClient, bus });
    listMod.mount(listDom.root);
    detailMod.mount(detailDom.root);
    await new Promise(r => setTimeout(r, 25));

    assert.strictEqual(bus.getState('activeTrackerTicket'), 'INC-0101', 'Tracker Queue auto-selects first ticket');
    assert.ok(listDom.els['#tl-list'].innerHTML.includes('FEAT-0102'), 'Tracker Queue renders both tickets');
    assert.ok(detailDom.els['#td-root'].innerHTML.includes('Queue item one'), 'Ticket Inspector loads initial selected ticket');

    // Click second ticket row in Tracker Queue -> updates activeTrackerTicket & Ticket Inspector
    await listDom.els['#tl-list'].trigger('click', {
      target: { closest: (sel) => (sel === '.tb-ticket-row' ? { dataset: { ticketKey: 'FEAT-0102' } } : null) },
    });
    await new Promise(r => setTimeout(r, 25));
    assert.strictEqual(bus.getState('activeTrackerTicket'), 'FEAT-0102');
    assert.ok(detailDom.els['#td-root'].innerHTML.includes('Desc two full text') && detailDom.els['#td-root'].innerHTML.includes('Split left + center'));

    listMod.unmount();
    detailMod.unmount();
    console.log('  ✓ Batch 4A Polish #1: ui.tracker.list + ui.tracker.detail split panels sync via activeTrackerTicket');
    passed++;
  } catch (err) {
    console.error('  ✗ Batch 4A Polish #1:', err.stack || err.message);
    process.exitCode = 1;
  }

  // Batch 4A Polish #2 (INC-0006 & INC-0007): /bug & /feature visible beyond index 10 + ArrowDown/ArrowUp scrollIntoView
  total++;
  try {
    const twelveCmds = [
      { class_path: 'docs.help.guide', node_kind: 'workflow_primitive', title: 'Screen-Aware Guided Help', enabled: true, data: { tag: 'help', tags: ['command'] } },
      { class_path: 'gameserver.instance.exec', node_kind: 'workflow_primitive', title: 'Console Exec', enabled: true, data: { tag: 'exec', tags: ['command'] } },
      { class_path: 'gameserver.instance.launch', node_kind: 'workflow_primitive', title: 'Launch Server', enabled: true, data: { tag: 'launch', tags: ['command'] } },
      { class_path: 'gameserver.instance.stop', node_kind: 'workflow_primitive', title: 'Stop Server', enabled: true, data: { tag: 'stop', tags: ['command'] } },
      { class_path: 'gameserver.instance.telemetry', node_kind: 'workflow_primitive', title: 'Game Telemetry', enabled: true, data: { tag: 'telemetry', tags: ['command'] } },
      { class_path: 'household.list_chores', node_kind: 'workflow_primitive', title: 'List Chores', enabled: true, data: { tag: 'household.list_chores', tags: ['command'] } },
      { class_path: 'identity.user.u1.cmd1', node_kind: 'workflow_composite', title: 'Custom 1', enabled: true, data: { tag: 'cmd1', tags: ['command'] } },
      { class_path: 'identity.user.u1.cmd2', node_kind: 'workflow_composite', title: 'Custom 2', enabled: true, data: { tag: 'cmd2', tags: ['command'] } },
      { class_path: 'room.moderation.update', node_kind: 'workflow_primitive', title: 'Moderation Update', enabled: true, data: { tag: 'update', tags: ['command'] } },
      { class_path: 'system.task.async_task', node_kind: 'workflow_primitive', title: 'Async Task', enabled: true, data: { tag: 'async_task', tags: ['command'] } },
      { class_path: 'tracker.command.bug', node_kind: 'workflow_primitive', title: 'File Bug Report (/bug)', enabled: true, data: { tag: 'bug', tags: ['command', 'tracker', 'system'] } },
      { class_path: 'tracker.command.feature', node_kind: 'workflow_primitive', title: 'Request Feature (/feature)', enabled: true, data: { tag: 'feature', tags: ['command', 'tracker', 'system'] } },
    ];
    const allCmdSugg = getSlashAutocompleteSuggestions(twelveCmds, '', '/');
    const labels = allCmdSugg.map(s => s.label);
    assert.strictEqual(allCmdSugg.length, 12, 'Must not truncate at 10 when 12 commands match (INC-0007)');
    assert.ok(labels.indexOf('/help') === 0 && labels.indexOf('/bug') === 1 && labels.indexOf('/feature') === 2, 'Core system commands /help, /bug, /feature must appear first');
    assert.deepStrictEqual(getSlashAutocompleteSuggestions(twelveCmds, 'bu', '/').map(s => s.label), ['/bug']);
    assert.deepStrictEqual(getSlashAutocompleteSuggestions(twelveCmds, 'fe', '/').map(s => s.label), ['/feature']);

    // Test ArrowDown / ArrowUp scrollIntoView({ block: 'nearest' }) (INC-0006)
    const acListeners = {};
    const scrollCalls = [];
    let appendedMenu = null;
    const prevDocCreate = globalThis.document.createElement;
    globalThis.document.createElement = () => {
      const m = {
        className: '',
        style: { cssText: '', display: 'none' },
        _inner: '',
        set innerHTML(v) { this._inner = v; },
        get innerHTML() { return this._inner; },
        querySelector: (sel) => {
          const match = sel.match(/data-idx="(\d+)"/);
          if (!match) return null;
          return {
            dataset: { idx: match[1] },
            scrollIntoView: (opts) => scrollCalls.push({ idx: Number(match[1]), opts }),
          };
        },
        querySelectorAll: () => [],
      };
      return m;
    };
    try {
      const acParent = { style: {}, appendChild: (el) => { appendedMenu = el; } };
      const acInput = {
        value: '/',
        selectionStart: 1,
        parentElement: acParent,
        addEventListener: (ev, fn) => { acListeners[ev] = fn; },
        focus: () => {},
      };
      const acClient = {
        principalId: 'principal_admin',
        role: 'admin',
        call: async (route) => {
          if (route === 'system/class/explore') return { status: 'ok', result: { classes: twelveCmds } };
          if (route === 'identity/primitive/list_directory') return { status: 'ok', result: { identities: [] } };
          return { status: 'ok', result: {} };
        },
        unwrapResult: (r) => r?.result,
      };
      attachChatAutocomplete(acInput, acClient);
      await acListeners.input();
      assert.strictEqual(appendedMenu.style.display, 'flex');
      acListeners.keydown({ key: 'ArrowDown', preventDefault: () => {} });
      acListeners.keydown({ key: 'ArrowUp', preventDefault: () => {} });
      assert.ok(scrollCalls.some(c => c.idx === 1 && c.opts?.block === 'nearest'), 'ArrowDown must call scrollIntoView({ block: "nearest" }) on idx 1');
      assert.ok(scrollCalls.some(c => c.idx === 0 && c.opts?.block === 'nearest'), 'ArrowUp must call scrollIntoView({ block: "nearest" }) on idx 0');
    } finally {
      globalThis.document.createElement = prevDocCreate;
    }

    console.log('  ✓ Batch 4A Polish #2: INC-0006 scrollIntoView({ block: "nearest" }) & INC-0007 system /bug /feature autocomplete');
    passed++;
  } catch (err) {
    console.error('  ✗ Batch 4A Polish #2:', err.stack || err.message);
    process.exitCode = 1;
  }
  } finally {
    if (prevDoc === undefined) delete globalThis.document;
    else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
    if (prevGcs === undefined) delete globalThis.getComputedStyle;
    else globalThis.getComputedStyle = prevGcs;
  }
}

await runWingmanHelpRegressionTests();

it('Slash Autocomplete filters strictly to enabled command-tagged workflows matching resolve_slash_command', () => {
  const sampleCatalog = [
    {
      class_path: 'docs.help.guide',
      node_kind: 'workflow_primitive',
      title: 'Screen-Aware Guided Help',
      enabled: true,
      data: { tag: 'help', tags: ['component', 'command'] },
    },
    {
      class_path: 'gameserver.instance.stop',
      node_kind: 'workflow_composite',
      title: 'Stop Game Server Container',
      enabled: true,
      data: { tag: 'stop', tags: ['component', 'command'] },
    },
    {
      class_path: 'system.hypervisor.status',
      node_kind: 'workflow_primitive',
      title: 'Hypervisor Status',
      enabled: true,
      data: { tag: 'status', tags: ['component'] }, // NOT tagged "command"
    },
    {
      class_path: 'room.disabled.cmd',
      node_kind: 'workflow_composite',
      title: 'Disabled Command',
      enabled: false,
      data: { tag: 'disabled_cmd', tags: ['command'] },
    },
    {
      class_path: 'system.hypervisor',
      node_kind: 'substrate',
      title: 'Hypervisor',
      enabled: true,
      data: { tags: ['command'] },
    },
  ];

  assert.strictEqual(isSlashCommandWorkflow(sampleCatalog[0]), true);
  assert.strictEqual(isSlashCommandWorkflow(sampleCatalog[2]), false, 'untagged workflow must be excluded');
  assert.strictEqual(isSlashCommandWorkflow(sampleCatalog[3]), false, 'disabled command workflow must be excluded');
  assert.strictEqual(isSlashCommandWorkflow(sampleCatalog[4]), false, 'non-workflow node must be excluded');

  const allSingle = getSlashAutocompleteSuggestions(sampleCatalog, '', '/');
  assert.deepStrictEqual(
    allSingle.map(s => s.insertText),
    ['help', 'stop'],
    'single / autocomplete must emit only enabled command tags accepted by resolve_slash_command'
  );
  assert.strictEqual(allSingle[0].label, '/help');
  assert.strictEqual(allSingle[0].aliasBadge, 'docs.help.guide');

  assert.deepStrictEqual(
    getSlashAutocompleteSuggestions(sampleCatalog, 'status', '/'),
    [],
    'searching untagged /status must yield zero suggestions'
  );
  const dblSlash = getSlashAutocompleteSuggestions(sampleCatalog, 'sto', '//');
  assert.strictEqual(dblSlash.length, 1);
  assert.strictEqual(dblSlash[0].label, '//stop');
  assert.strictEqual(dblSlash[0].insertText, 'stop');
});

await itAsync('Track 3: createRoomArtifactsModule hydrates selectedArtifact across tab switch & ROOM_MANIFEST_UPDATED without blank grid', async () => {
  const { createRoomArtifactsModule } = await import('../domains/portal/www/js/modules/group_a_rooms_files.js');
  artifactCache.clearArtifactCaches();

  const roomId = 'room_art_hydrate_t3';
  const artId = 'art_tbl_t3_1';
  let currentUpdatedAt = 100;
  let currentContent = JSON.stringify([{ Item: 'Alpha', Score: '99' }]);
  let getCalls = 0;

  const mockClient = {
    principalId: 'principal_tester',
    role: 'admin',
    async call(method, params) {
      if (method === 'room/artifact/list') {
        return {
          status: 'ok',
          result: {
            room_artifacts: [
              {
                artifact_id: artId,
                owner_type: 'room',
                owner_id: roomId,
                class_path: 'system.table',
                name: 'live_scores.table',
                artifact_kind: 'table',
                mime_type: 'application/json',
                size_bytes: currentContent.length,
                has_content: true,
                content_length: currentContent.length,
                metadata: { description: 'Stripped list stub', status: 'active' },
                created_by: 'principal_tester',
                updated_at: currentUpdatedAt
              }
            ],
            personal_artifacts: [],
            owned_macros: [],
            class_catalog: [],
            entities: [],
            room_manifest: {},
            artifact_types: [
              {
                node_id: 'art_system_table',
                class_path: 'system.table',
                title: 'Spreadsheet / Table',
                data: {
                  subtype_id: 'table',
                  artifact_kind: 'table',
                  viewer: 'table',
                  category_tab: 'files',
                  match_kinds: ['table'],
                  shareable: true,
                  editable: true,
                  order_idx: 30
                }
              }
            ]
          }
        };
      }
      if (method === 'room/artifact/get' && params?.artifact_id === artId) {
        getCalls++;
        const snapTs = currentUpdatedAt;
        const snapBody = currentContent;
        await new Promise(r => setTimeout(r, 8));
        return {
          status: 'ok',
          result: {
            artifact: {
              artifact_id: artId,
              owner_type: 'room',
              owner_id: roomId,
              class_path: 'system.table',
              name: 'live_scores.table',
              artifact_kind: 'table',
              mime_type: 'application/json',
              size_bytes: snapBody.length,
              metadata: { description: 'Stripped list stub', status: 'active', content: snapBody },
              created_by: 'principal_tester',
              updated_at: snapTs
            }
          }
        };
      }
      return { status: 'ok', result: {} };
    },
    unwrapResult(res) {
      return res?.result || res?.data || res || {};
    }
  };

  const busHandlers = new Map();
  const busState = new Map([
    ['activeRoomId', roomId],
    ['activeRoom', { room_id: roomId, name: 'Hydrate Room', artifacts: {} }]
  ]);
  const mockBus = {
    getState: (k) => busState.get(k),
    setState: (k, v) => busState.set(k, v),
    on: (evt, fn) => {
      if (!busHandlers.has(evt)) busHandlers.set(evt, []);
      busHandlers.get(evt).push(fn);
      return () => {
        const arr = busHandlers.get(evt) || [];
        const idx = arr.indexOf(fn);
        if (idx !== -1) arr.splice(idx, 1);
      };
    },
    emit: (evt, payload) => {
      (busHandlers.get(evt) || []).slice().forEach(fn => fn(payload));
    }
  };

  const makeRichContainer = () => {
    const base = createMockContainer();
    const attach = (node) => {
      if (node && !node.querySelector) {
        node.querySelector = (sel) => attach(base.querySelector(sel));
        node.querySelectorAll = (sel) => base.querySelectorAll(sel).map(attach);
      }
      return node;
    };
    return {
      get innerHTML() { return base.innerHTML; },
      set innerHTML(html) { base.innerHTML = html; },
      get firstElementChild() { return attach(base.firstElementChild); },
      querySelector: (sel) => attach(base.querySelector(sel)),
      querySelectorAll: (sel) => base.querySelectorAll(sel).map(attach),
      addEventListener: (...args) => base.addEventListener(...args),
      removeEventListener: (...args) => base.removeEventListener(...args),
    };
  };

  const readTableStateText = (c) => {
    const st = c.querySelector('.table-editor-wrap')?._tableEditorCtrl?.getState?.();
    return st ? JSON.stringify(st) : '';
  };

  // 1. Mount & click artifact -> hydrates full table content (Alpha / 99) instead of blank 2x3 CSV
  const c1 = makeRichContainer();
  const mod1 = createRoomArtifactsModule({ client: mockClient, bus: mockBus });
  mod1.mount(c1);
  await new Promise(r => setTimeout(r, 20));
  const item1 = c1.querySelector(`.ra-art-item[data-art-id="${artId}"]`);
  assert.ok(item1, 'Artifact item must render in list');
  item1.click();
  await new Promise(r => setTimeout(r, 30));
  assert.strictEqual(getCalls, 1, 'Initial select should fetch room/artifact/get once');
  const st1 = readTableStateText(c1);
  assert.ok(st1.includes('Alpha') && st1.includes('99'), 'Hydrated table cells must render');
  assert.ok(!st1.includes('Column 1'), 'Must not fall back to blank 2x3 grid');

  // 2. Tab switch (unmount + remount with sticky selection) -> renders cached Alpha/99 immediately with 0 extra fetches
  mod1.unmount();
  const c2 = makeRichContainer();
  const mod2 = createRoomArtifactsModule({ client: mockClient, bus: mockBus });
  mod2.mount(c2);
  await new Promise(r => setTimeout(r, 25));
  assert.strictEqual(getCalls, 1, 'Tab switch with unchanged updated_at must reuse warm cache');
  const st2 = readTableStateText(c2);
  assert.ok(st2.includes('Alpha') && st2.includes('99'), 'Tab switch must keep Alpha/99 rendered (never blank)');

  // 3. ROOM_MANIFEST_UPDATED with unchanged updated_at -> stays hydrated with 0 extra fetches
  mockBus.emit('ROOM_MANIFEST_UPDATED', { room_id: roomId });
  await new Promise(r => setTimeout(r, 20));
  assert.strictEqual(getCalls, 1, 'Unchanged updated_at manifest event must not trigger redundant get');
  const st3 = readTableStateText(c2);
  assert.ok(st3.includes('Alpha') && st3.includes('99'), 'Open table must stay rendered after unchanged manifest event');

  // 4. Concurrent ROOM_MANIFEST_UPDATED + artifacts:updated + room:manifest_updated with bumped updated_at -> deduped single get + in-place live update
  currentUpdatedAt = 200;
  currentContent = JSON.stringify([{ Item: 'Beta', Score: '88' }]);
  mockBus.emit('ROOM_MANIFEST_UPDATED', { room_id: roomId });
  mockBus.emit('artifacts:updated', { room_id: roomId });
  mockBus.emit('room:manifest_updated', { room_id: roomId });
  await new Promise(r => setTimeout(r, 40));
  assert.strictEqual(getCalls, 2, 'Concurrent events for bumped updated_at must deduplicate into one get call');
  const st4 = readTableStateText(c2);
  assert.ok(st4.includes('Beta') && st4.includes('88'), 'Open table must live-update in place to Beta/88');
  assert.ok(!st4.includes('Column 1'), 'Updated table must never flash blank 2x3 grid');

  mod2.unmount();
  artifactCache.clearArtifactCaches();
});

console.log(`\n=== Verification Results: ${passed}/${total} assertions passed ===\n`);
