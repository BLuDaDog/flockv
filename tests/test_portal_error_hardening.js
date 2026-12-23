// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

import {
  renderChatMarkdownToFragment,
  createPackSealBadgeEl,
  isPackNodeSealed,
  uiAlert,
  uiConfirm,
  uiPrompt,
  uiToast
} from "../domains/portal/www/js/ui_chrome.js?v=1796500060";
import {
  EdgeClient,
  isSafeHttpsLogoutUrl,
  FAILURE_STATUSES,
  renderSafeMarkdownHtml,
  unwrapEdgeResult,
  unwrapEdgeMutation,
  unwrapClientOrThrow,
  scrubErrorText,
  recordClientError,
  getClientErrorBuffer,
  clearClientErrorBuffer
} from "../domains/portal/www/js/crypto_edge.js?v=1796500060";
import { EventBus, WorkspaceManager } from "../domains/portal/www/js/workspace_manager.js?v=1796500060";
import {
  inferComponentFromContext,
  buildReportPayload,
  formatTrackerTicketCardHtml,
  createTrackerDetailModule
} from "../domains/portal/www/js/modules/tracker_board.js?v=1796500060";
import {
  groupContractsByDomain,
  buildDataQueryPayload,
  buildDataSearchPayload,
  summarizeRecordData
} from "../domains/portal/www/js/modules/data_graph_explorer.js";
import {
  buildSimulatePayload,
  computeBudgetSegments,
  filterToolCatalog
} from "../domains/portal/www/js/modules/prompt_simulator.js";
import {
  createRoomArtifactsModule,
  createRoomModerationModule,
  createContextAnchorsModule,
  evaluateButtonShowWhen,
  mountFeedSubscriptionFields,
  normalizeArtifactTypeContract,
  renderArtifactBodyPreview,
  renderFeedSubscriptionPreviewNode,
  resolveArtifactContract,
  resolveButtonParams
} from "../domains/portal/www/js/modules/group_a_rooms_files.js?v=1796500060";
import {
  artifactNeedsHydration,
  primeArtifact,
  getCachedArtifact,
  clearArtifactCaches
} from "../domains/portal/www/js/modules/artifact_cache.js?v=1796500060";
import {
  createClassExplorerModule,
  resolveClassNodePath,
  buildBulkSettingsDiff,
  buildHolisticModeSavePayload,
  mountHolisticModeEditor,
  getStarterDataTemplate
} from "../domains/portal/www/js/modules/class_explorer.js?v=1796500060";
import {
  LOCAL_INFERENCE_BACKENDS,
  CLOUD_INFERENCE_BACKENDS,
  LLAMA_KV_CACHE_TYPES,
  REASONING_EFFORT_LEVELS,
  hostMatchesAllowedHosts,
  isCloudBackend,
  getBackendBadgeLabel,
  filterDiscoveredModelsForBackend,
  buildCognitiveEngineSavePayload,
  buildCognitiveProfileSavePayload,
  createCognitiveProfileListModule,
  createCognitiveProfileEditorModule,
  createPersonaMechanicsModule
} from "../domains/portal/www/js/modules/group_c_identity_cognition.js?v=1796500060";
import {
  createCognitiveEngineListModule,
  createCognitiveEngineEditorModule
} from "../domains/portal/www/js/modules/cognition_engines.js?v=1796500060";
import {
  isInferenceRoutingSetting,
  isTextGenerationProfile,
  filterTextGenerationProfiles,
  buildInferenceTargetGroups,
  buildInferenceTargetOptionsHtml,
  formatWorkpoolMemberBadge,
  reorderWorkpoolMembers,
  validateWorkpoolForm,
  createWorkpoolListModule,
  createWorkpoolEditorModule
} from "../domains/portal/www/js/modules/cognition_workpools.js?v=1796500060";
import {
  SDLC_STATUS_META,
  SDLC_POLLING_STATUSES,
  extractSdlcJobId,
  buildSdlcTriggerPayload,
  formatSdlcStatusBadge,
  summarizeVerificationReport,
  mapTrackerComponentToDomain,
  createSdlcJobsModule,
  createSdlcDetailModule
} from "../domains/portal/www/js/modules/sdlc_studio.js?v=1796500060";
import {
  buildTestRunDefaultContext
} from "../domains/portal/www/js/modules/group_b_workflows.js?v=1796500060";
import {
  resolveWorkflowCallTarget,
  resolveWorkflowCallInputs,
  setWorkflowCallInput,
  setWorkflowCallTarget,
  validateWorkflowStep
} from "../domains/portal/www/js/modules/wf_inspector_monitors.js?v=1796500060";
import {
  isCloudCognitiveProfile,
  buildVirtualEngineSatellites,
  buildVirtualProfileSatellites
} from "../domains/portal/www/js/modules/topology_classify.js";
import {
  createRoomsListModule,
  createChatStreamModule,
  createSanctuaryWingmanModule,
  dispatchPortalWsEvent
} from "../domains/portal/www/js/modules/core_rooms_admin.js?v=1796500060";
import {
  isJsonSchemaObject,
  unwrapSchemaProperties,
  wrapSchemaProperties
} from "../domains/portal/www/js/modules/wf_inspector_monitors.js?v=1796500060";

function listPortalFiles() {
  const out = [path.resolve("domains/portal/www/index.html")];
  const jsDir = path.resolve("domains/portal/www/js");
  for (const name of fs.readdirSync(jsDir)) {
    if (name.endsWith(".js")) out.push(path.join(jsDir, name));
  }
  const modDir = path.join(jsDir, "modules");
  for (const name of fs.readdirSync(modDir)) {
    if (name.endsWith(".js")) out.push(path.join(modDir, name));
  }
  return out;
}

test("unwrapEdgeResult and EdgeClient.unwrapOrThrow reject top-level and nested failures", () => {
  assert.ok(FAILURE_STATUSES instanceof Set);
  assert.ok(FAILURE_STATUSES.has("failed"));
  assert.ok(FAILURE_STATUSES.has("denied"));
  assert.ok(FAILURE_STATUSES.has("error"));
  assert.ok(FAILURE_STATUSES.has("throttled"));

  // Top-level failures
  assert.throws(
    () => unwrapEdgeResult(null),
    /Empty or invalid response from server/
  );
  assert.throws(
    () => unwrapEdgeResult({ status: "throttled", error: "Rate limit exceeded" }),
    /Rate limit exceeded/
  );
  assert.throws(
    () => unwrapEdgeResult({ status: "denied", detail: "[1003] Forbidden room access" }),
    /\[1003\] Forbidden room access/
  );

  // Nested workflow failure envelope even when HTTP / edge wrapper says status: "ok"
  assert.throws(
    () => unwrapEdgeResult({
      status: "ok",
      result: { status: "failed", error: "[1004] Value exceeds schema maximum 25." }
    }),
    /\[1004\] Value exceeds schema maximum 25\./
  );
  assert.throws(
    () => unwrapEdgeResult({
      status: "ok",
      result: { result: { status: "error", message: "Validation rejected" } }
    }),
    /Validation rejected/
  );

  // Happy paths through EdgeClient.prototype.unwrapOrThrow & unwrapClientOrThrow
  const client = Object.create(EdgeClient.prototype);
  const okResp = {
    status: "ok",
    result: { result: { scope: "admin", total_count: 12 } }
  };
  assert.deepEqual(client.unwrapOrThrow(okResp), { scope: "admin", total_count: 12 });
  assert.deepEqual(unwrapClientOrThrow(client, okResp), { scope: "admin", total_count: 12 });
  assert.equal(unwrapEdgeMutation, unwrapEdgeResult);

  // Mock client without unwrapOrThrow still throws on failure via unwrapClientOrThrow
  const legacyMock = {
    unwrapResult(r) {
      if (!r || r.status !== "ok") return null;
      return r.result?.result ?? r.result;
    }
  };
  assert.deepEqual(unwrapClientOrThrow(legacyMock, okResp), { scope: "admin", total_count: 12 });
  assert.throws(
    () => unwrapClientOrThrow(legacyMock, { status: "ok", result: { status: "failed", error: "[1004] Bad input" } }),
    /\[1004\] Bad input/
  );
});

test("Static guard: uniform cache-busters, zero bare await calls, zero unhardened mutations, zero raw innerHTML in F2 modules", () => {
  const files = listPortalFiles();
  const mutationMethodRe = /(?:^|\/)(?:save|delete|create|post|set|toggle|import|control|resolve_approval|configure|stop|rename|clone|restore|update|sift|claim|subscribe)(?:$|[A-Za-z_]*)/;

  for (const file of files) {
    const src = fs.readFileSync(file, "utf8");
    const lines = src.split("\n");
    const rel = path.relative(process.cwd(), file);

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];

      // Cache-buster uniformity
      if (/\?v=/.test(line)) {
        assert.match(
          line,
          /\?v=1796500060\b/,
          `Stale cache-buster at ${rel}:${i + 1}: ${line.trim()}`
        );
      }

      // Zero bare `await client.call(...)` discarding response
      assert.ok(
        !/^\s*await\s+client\.call\(/.test(line),
        `Bare await client.call without response capture at ${rel}:${i + 1}`
      );

      // No mutation call using raw unwrapResult in the next few lines
      const callMatch = line.match(/client\.call\(\s*["']([^"']+)["']/);
      if (callMatch && mutationMethodRe.test(callMatch[1])) {
        const windowText = lines.slice(i, Math.min(lines.length, i + 8)).join("\n");
        assert.ok(
          !/client\.unwrapResult\(/.test(windowText),
          `Mutation endpoint '${callMatch[1]}' uses client.unwrapResult instead of unwrapClientOrThrow at ${rel}:${i + 1}`
        );
      }
    }
  }

  for (const f2Mod of [
    "domains/portal/www/js/modules/data_graph_explorer.js",
    "domains/portal/www/js/modules/prompt_simulator.js"
  ]) {
    const modSrc = fs.readFileSync(path.resolve(f2Mod), "utf8");
    assert.ok(
      !/\.innerHTML\s*=/.test(modSrc),
      `${f2Mod} must use pure DOM construction with zero .innerHTML assignments`
    );
    assert.ok(
      !/https?:\/\/cdn/i.test(modSrc),
      `${f2Mod} must not reference external CDNs`
    );
  }
});

test("Data Graph Explorer pure helpers validate inputs and group contracts deterministically", () => {
  const groups = groupContractsByDomain([
    { class_path: "system.audit.log", domain: "system", record_count: 5, outgoing_edge_count: 1, incoming_edge_count: 0 },
    { class_path: "legislation.bill", domain: "legislation", record_count: 119, outgoing_edge_count: 0, incoming_edge_count: 107 },
    { class_path: "legislation.assessment", domain: "legislation", record_count: 107, outgoing_edge_count: 107, incoming_edge_count: 0 }
  ]);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].domain, "legislation");
  assert.equal(groups[0].totalRecords, 226);
  assert.deepEqual(groups[0].contracts.map(c => c.class_path), ["legislation.assessment", "legislation.bill"]);
  assert.equal(groups[1].domain, "system");

  assert.throws(
    () => buildDataQueryPayload({}),
    /Select an entity contract or enter a domain filter/
  );
  assert.throws(
    () => buildDataQueryPayload({ class_path: "legislation.bill", whereJsonText: "{bad json" }),
    /Invalid Where JSON/
  );
  assert.throws(
    () => buildDataQueryPayload({ class_path: "legislation.bill", whereJsonText: "[]" }),
    /Where JSON must be a JSON object/
  );

  const qPayload = buildDataQueryPayload({
    class_path: "legislation.assessment",
    tagsText: "stance:support, chamber:house",
    whereJsonText: "{\"stance\": \"support\"}",
    limit: 50,
    offset: 25
  });
  assert.deepEqual(qPayload, {
    sort_by: "observed_at",
    sort_dir: "desc",
    limit: 50,
    offset: 25,
    class_path: "legislation.assessment",
    tags: ["stance:support", "chamber:house"],
    where_json: { stance: "support" }
  });

  assert.throws(
    () => buildDataSearchPayload({ query_text: "  " }),
    /Enter search query text/
  );
  assert.throws(
    () => buildDataSearchPayload({ query_text: "veterans", min_similarity: "1.5" }),
    /Min similarity/
  );
  const sPayload = buildDataSearchPayload({
    query_text: "veterans health",
    domain: "legislation",
    min_similarity: "0.35",
    limit: 15
  });
  assert.deepEqual(sPayload, {
    query_text: "veterans health",
    limit: 15,
    min_similarity: 0.35,
    domain: "legislation"
  });

  // Shared preview formatter (used in both results list and Graph Links peer previews)
  assert.equal(
    summarizeRecordData({
      card_uid: "04:9f:bb:bb:cf:2a:81",
      holder_name: "Member 1",
      avatar_emoji: "🦖",
      balance: 6,
      history: [{ delta: 2 }]
    }),
    "🦖 Member 1 · balance: 6"
  );
  assert.equal(
    summarizeRecordData({ holder_name: "Member 2", balance: 0 }),
    "Member 2 · balance: 0"
  );
  assert.equal(
    summarizeRecordData({ title: "Put away laundry", credit_delta: 2 }),
    "Put away laundry"
  );
  assert.equal(
    summarizeRecordData({ bill_title: "Veterans Access Act", executive_summary: "Summary" }),
    "Veterans Access Act"
  );
  assert.equal(
    summarizeRecordData({ display_name: "Archimedes" }),
    "Archimedes"
  );
  assert.equal(
    summarizeRecordData({ name: "My Node" }),
    "My Node"
  );
  assert.equal(
    summarizeRecordData({ executive_summary: "Short summary text" }),
    "Short summary text"
  );
  assert.equal(
    summarizeRecordData({ custom_num: 42 }),
    "{\"custom_num\":42}"
  );

  // Inspector Data Payload layout regression guard (min-height >= 200px, flex-shrink: 0, scrollable Graph Links)
  const explorerSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/data_graph_explorer.js"), "utf8");
  const preMatch = explorerSrc.match(/makeEl\(\s*"pre",\s*\{\s*text:\s*JSON\.stringify\([\s\S]*?style:\s*"([^"]+)"/);
  assert.ok(preMatch, "Data Payload <pre> block must be present in data_graph_explorer.js");
  const minHMatch = preMatch[1].match(/min-height\s*:\s*(\d+)px/i);
  assert.ok(minHMatch && Number(minHMatch[1]) >= 200, `Data Payload <pre> must enforce min-height >= 200px, got: ${preMatch[1]}`);
  assert.match(preMatch[1], /flex-shrink\s*:\s*0/i);
  assert.match(preMatch[1], /overflow-y\s*:\s*auto/i);
  assert.match(explorerSrc, /min-height:140px;flex:1 1 auto;overflow-y:auto;/);
  assert.ok((explorerSrc.match(/summarizeRecordData\(/g) || []).length >= 3, "summarizeRecordData must be shared by results and Graph Links");
});

test("Prompt Simulator pure helpers validate payloads, compute budget bars, and filter tools", () => {
  assert.throws(() => buildSimulatePayload({ persona_id: "ident_archimedes" }), /Select a room/);
  assert.throws(() => buildSimulatePayload({ room_id: "room_public_58eee9" }), /Select a persona/);

  assert.deepEqual(
    buildSimulatePayload({
      room_id: "room_public_58eee9",
      persona_id: "ident_archimedes",
      sample_message: "Test",
      as_principal_id: "ident_edge_82fb8096"
    }),
    {
      room_id: "room_public_58eee9",
      persona_id: "ident_archimedes",
      sample_message: "Test",
      as_principal_id: "ident_edge_82fb8096"
    }
  );

  const segs = computeBudgetSegments(
    [
      { key: "persona_and_cadence", label: "Persona & Cadence", chars: 1200, est_tokens: 300 },
      { key: "active_turn", label: "Active Turn", chars: 400, est_tokens: 100 }
    ],
    {
      total_prompt_est_tokens: 400,
      max_model_len: 8000,
      output_reserve_tokens: 2000,
      over_budget: false
    }
  );
  assert.equal(segs.totalDenominator, 8000);
  assert.equal(segs.segments[0].pct, 3.75);
  assert.equal(segs.outputReservePct, 25);
  assert.equal(segs.remainingTokens, 5600);
  assert.equal(segs.overBudget, false);

  const tools = [
    { name: "database.query", source: "substrate_action", domain: "database", cbac_status: "allowed", reason: "granted_by_cbac", matched_skill_stems: ["substrate.database.query"] },
    { name: "hypervisor.spawn_container", source: "substrate_action", domain: "hypervisor", cbac_status: "requires_approval", reason: "require_approval_for_gate", matched_skill_stems: [] },
    { name: "system.class.save", source: "ai_invokable_workflow", domain: "system", cbac_status: "denied", reason: "missing_trigger_capability", matched_skill_stems: [] }
  ];
  assert.equal(filterToolCatalog(tools, { status: "requires_approval" }).length, 1);
  assert.equal(filterToolCatalog(tools, { skillStem: "__matched__" }).length, 1);
  assert.equal(filterToolCatalog(tools, { source: "ai_invokable_workflow", search: "class" }).length, 1);
});

test("system.feed_subscription contract custom_buttons and pure-DOM Add Artifact to Room feed fields", () => {
  const feedContractDef = {
    class_path: "system.feed_subscription",
    subtype_id: "feed_subscription",
    artifact_kind: "feed_subscription",
    viewer: "feed_subscription",
    icon: "📡",
    label: "Feed Subscription",
    category_tab: "servers",
    shareable: false,
    editable: false,
    creatable: true,
    creatable_in_room: true,
    creatable_in_personal: false,
    create_mode: "workflow",
    create_workflow: "room.feed.subscribe",
    submit_label: "📡 Subscribe Feed",
    custom_buttons: [
      {
        id: "pause_feed",
        label: "⏸️ Pause Feed",
        style: "secondary",
        workflow: "room.feed.subscribe",
        show_when: { scope: "room", metadata_field: "status", equals: "active" },
        params_map: { room_id: "room_id", feed_channel: "metadata.feed_channel", status: "paused" }
      },
      {
        id: "resume_feed",
        label: "▶️ Resume Feed",
        style: "primary",
        workflow: "room.feed.subscribe",
        show_when: { scope: "room", metadata_field: "status", equals: "paused" },
        params_map: { room_id: "room_id", feed_channel: "metadata.feed_channel", status: "active" }
      }
    ]
  };
  const activeArt = {
    artifact_id: "art_feed_room_test2_ad27fb_legislation_feed_alerts",
    owner_type: "room",
    owner_id: "room_test2_ad27fb",
    class_path: "system.feed_subscription",
    artifact_kind: "feed_subscription",
    name: "High-Signal Policy Alerts",
    metadata: {
      kind: "feed_subscription",
      feed_channel: "legislation:feed:alerts",
      status: "active"
    }
  };
  const pausedArt = {
    ...activeArt,
    metadata: { ...activeArt.metadata, status: "paused" }
  };
  const resolved = resolveArtifactContract(activeArt, [feedContractDef]);
  assert.equal(resolved.class_path, "system.feed_subscription");
  assert.equal(resolved.viewer, "feed_subscription");
  assert.equal(resolved.shareable, false);
  assert.equal(resolved.editable, false);
  assert.equal(resolved.creatable_in_room, true);
  assert.equal(resolved.creatable_in_personal, false);

  const pauseBtn = resolved.custom_buttons.find(b => b.id === "pause_feed");
  const resumeBtn = resolved.custom_buttons.find(b => b.id === "resume_feed");
  assert.equal(evaluateButtonShowWhen(pauseBtn.show_when, activeArt, { scope: "room" }), true);
  assert.equal(evaluateButtonShowWhen(resumeBtn.show_when, activeArt, { scope: "room" }), false);
  assert.equal(evaluateButtonShowWhen(pauseBtn.show_when, pausedArt, { scope: "room" }), false);
  assert.equal(evaluateButtonShowWhen(resumeBtn.show_when, pausedArt, { scope: "room" }), true);

  assert.deepEqual(
    resolveButtonParams(pauseBtn.params_map, activeArt, { scope: "room", roomId: "room_test2_ad27fb" }),
    { room_id: "room_test2_ad27fb", feed_channel: "legislation:feed:alerts", status: "paused" }
  );
  assert.deepEqual(
    resolveButtonParams(resumeBtn.params_map, pausedArt, { scope: "room", roomId: "room_test2_ad27fb" }),
    { room_id: "room_test2_ad27fb", feed_channel: "legislation:feed:alerts", status: "active" }
  );

  // Pure-DOM guard on mountFeedSubscriptionFields & unified Add to Room flow inside group_a_rooms_files.js
  const groupASrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");
  assert.ok(!groupASrc.includes("ra-subscribe-feed-btn"), "Separate #ra-subscribe-feed-btn header button must be removed");
  assert.ok(!groupASrc.includes("openSubscribeFeedModal"), "Standalone openSubscribeFeedModal must be removed in favor of unified openRichArtifactModal");
  const fnStart = groupASrc.indexOf("export function mountFeedSubscriptionFields(");
  const fnEnd = groupASrc.indexOf("export function openRichArtifactModal(");
  assert.ok(fnStart !== -1 && fnEnd > fnStart, "mountFeedSubscriptionFields must exist before openRichArtifactModal");
  const fieldsBody = groupASrc.slice(fnStart, fnEnd);
  assert.ok(!/\.innerHTML\s*=/.test(fieldsBody), "mountFeedSubscriptionFields must be pure DOM with zero .innerHTML");
  assert.ok(fieldsBody.includes("unwrapClientOrThrow"), "mountFeedSubscriptionFields must use unwrapClientOrThrow");
  assert.ok(fieldsBody.includes("room/feed/list_available"), "mountFeedSubscriptionFields must query room/feed/list_available");
  assert.ok(groupASrc.includes("am-feed-sub-wrap") && groupASrc.includes("room.feed.subscribe"), "openRichArtifactModal must wire am-feed-sub-wrap and room.feed.subscribe");
});

test("feed_subscription pure-DOM structured preview, hydration skip, and non-wrapping badges", () => {
  class FakeElement {
    constructor(tag) {
      this.tagName = String(tag || "div").toUpperCase();
      this.className = "";
      this.attributes = {};
      this.children = [];
      this._textContent = "";
    }
    set innerHTML(_) {
      throw new Error("innerHTML forbidden in renderFeedSubscriptionPreviewNode");
    }
    set textContent(v) {
      this._textContent = String(v ?? "");
      this.children = [];
    }
    get textContent() {
      if (this.children.length === 0) return this._textContent;
      return this._textContent + this.children.map(c => c.textContent).join(" ");
    }
    setAttribute(k, v) {
      this.attributes[String(k)] = String(v);
    }
    getAttribute(k) {
      return this.attributes[String(k)] ?? null;
    }
    appendChild(child) {
      if (child) this.children.push(child);
      return child;
    }
  }

  function collectText(node) {
    if (!node) return "";
    if (node.children && node.children.length > 0) {
      return (node._textContent || "") + node.children.map(collectText).join(" ");
    }
    return node._textContent || "";
  }

  const origDocument = globalThis.document;
  globalThis.document = {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (txt) => new FakeElement("#text").appendChild({ _textContent: String(txt ?? ""), children: [], get textContent() { return this._textContent; } })
  };

  try {
    const filteredActiveArt = {
      artifact_id: "art_feed_sanctuary_45a26311_legislation_feed_alerts",
      owner_type: "room",
      owner_id: "sanctuary_45a26311",
      class_path: "system.feed_subscription",
      artifact_kind: "feed_subscription",
      storage_uri: "feed://legislation:feed:alerts",
      name: "High-Signal Policy Alerts (legislation:feed:alerts)",
      has_content: true,
      metadata: {
        kind: "feed_subscription",
        subtype_id: "feed_subscription",
        feed_channel: "legislation:feed:alerts",
        source_domain: "legislation",
        feed_class_path: "legislation.feed.alerts",
        status: "active",
        description: "Automated policy alert briefs with empirical FRED baselines.",
        filters: {
          min_extremity: 60,
          min_magnitude: 55,
          source_types: ["bill", "rule"],
          custom_topic: "<script>alert(1)</script>"
        },
        associated_skills: ["skill_policy_brief"]
      }
    };

    const card = renderFeedSubscriptionPreviewNode(filteredActiveArt);
    assert.ok(card, "renderFeedSubscriptionPreviewNode must return a DOM card");
    const activeText = collectText(card);
    for (const expected of [
      "legislation:feed:alerts",
      "legislation",
      "legislation.feed.alerts",
      "ACTIVE",
      "min_extremity: >= 60",
      "min_magnitude: >= 55",
      "source_types: bill, rule",
      "custom_topic: <script>alert(1)</script>",
      "skill_policy_brief"
    ]) {
      assert.ok(activeText.includes(expected), `Expected preview text to contain '${expected}'`);
    }
    assert.ok(!activeText.includes("(Empty content)"), "Preview must never display (Empty content)");

    const emptyPausedArt = {
      artifact_id: "art_feed_room_test_empty",
      class_path: "system.feed_subscription",
      artifact_kind: "feed_subscription",
      storage_uri: "feed://legislation:feed:alerts",
      name: "All Events Feed",
      metadata: {
        kind: "feed_subscription",
        feed_channel: "legislation:feed:alerts",
        source_domain: "legislation",
        feed_class_path: "legislation.feed.alerts",
        status: "paused",
        filters: {},
        associated_skills: []
      }
    };

    const pausedCard = renderFeedSubscriptionPreviewNode(emptyPausedArt);
    const pausedText = collectText(pausedCard);
    assert.ok(pausedText.includes("PAUSED"), "Paused preview must display PAUSED");
    assert.ok(pausedText.includes("None (receives all events on this feed)"), "Empty filters must display explicit None message");
    assert.ok(!pausedText.includes("Associated Skills:"), "Empty skills must omit Associated Skills row");
    assert.ok(!pausedText.includes("(Empty content)"), "Paused preview must never display (Empty content)");

    const hostHtmlFeed = renderArtifactBodyPreview(filteredActiveArt, { viewer: "feed_subscription" });
    const hostHtmlStaleDoc = renderArtifactBodyPreview(filteredActiveArt, { viewer: "document" });
    for (const hostHtml of [hostHtmlFeed, hostHtmlStaleDoc]) {
      assert.ok(hostHtml.includes('class="feed-sub-preview-host"'), "renderArtifactBodyPreview must emit feed-sub-preview-host");
      assert.ok(!hostHtml.includes("(Empty content)"), "renderArtifactBodyPreview must never render (Empty content) for feed_subscription");
      assert.ok(!hostHtml.includes("doc-viewer-wrap"), "renderArtifactBodyPreview must not fall back to doc-viewer-wrap");
    }

    assert.equal(
      artifactNeedsHydration({
        artifact_id: "art_feed_x",
        artifact_kind: "feed_subscription",
        has_content: true,
        metadata: { kind: "feed_subscription", feed_channel: "legislation:feed:alerts" }
      }),
      false,
      "feed_subscription artifacts must skip content hydration when metadata is already present"
    );
  } finally {
    globalThis.document = origDocument;
  }

  const groupASrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");
  const prevStart = groupASrc.indexOf("export function renderFeedSubscriptionPreviewNode(");
  const prevEnd = groupASrc.indexOf("function attachFunctionalViewerHandlers(");
  assert.ok(prevStart !== -1 && prevEnd > prevStart, "renderFeedSubscriptionPreviewNode must precede attachFunctionalViewerHandlers");
  const prevBody = groupASrc.slice(prevStart, prevEnd);
  assert.ok(!/\.innerHTML\s*=/.test(prevBody), "renderFeedSubscriptionPreviewNode must be pure DOM with zero .innerHTML");
  assert.match(
    groupASrc,
    /class="tag-pill ra-feed-badge"[^>]*white-space:\s*nowrap;\s*flex-shrink:\s*0;\s*display:\s*inline-flex;\s*align-items:\s*center;\s*gap:\s*4px;[^>]*>📡 FEED<\/span>/,
    "📡 FEED badge must enforce white-space: nowrap, flex-shrink: 0, display: inline-flex, align-items: center, gap: 4px"
  );
  assert.match(
    groupASrc,
    /status-pill \$\{isActive \? "ok" : ""\}[^>]*white-space:\s*nowrap;\s*flex-shrink:\s*0;[^>]*>\$\{isActive \? "ACTIVE" : "PAUSED"\}<\/span>/,
    "ACTIVE/PAUSED badge must enforce white-space: nowrap and flex-shrink: 0"
  );
});

test("mountFeedSubscriptionFields is domain-agnostic via filter_options and pure DOM", async () => {
  class FakeElement {
    constructor(tag) {
      this.tagName = String(tag || "div").toUpperCase();
      this.id = "";
      this.className = "";
      this.type = "";
      this.min = "";
      this.max = "";
      this.placeholder = "";
      this.disabled = false;
      this.value = "";
      this.checked = false;
      const styleObj = {
        _cssText: "",
        get cssText() { return this._cssText; },
        set cssText(val) {
          this._cssText = String(val || "");
          for (const part of this._cssText.split(";")) {
            const idx = part.indexOf(":");
            if (idx > 0) this[part.slice(0, idx).trim()] = part.slice(idx + 1).trim();
          }
        }
      };
      this.style = styleObj;
      this.attributes = {};
      this.children = [];
      this.listeners = {};
      this._textContent = "";
    }
    set innerHTML(_) {
      throw new Error("innerHTML forbidden in mountFeedSubscriptionFields");
    }
    get firstChild() {
      return this.children.length > 0 ? this.children[0] : null;
    }
    set textContent(v) {
      this._textContent = String(v ?? "");
      this.children = [];
    }
    get textContent() {
      if (this.children.length === 0) return this._textContent;
      return this._textContent + this.children.map(c => c.textContent).join(" ");
    }
    setAttribute(k, v) {
      const key = String(k);
      const val = String(v);
      this.attributes[key] = val;
      if (key === "id") this.id = val;
    }
    getAttribute(k) {
      return this.attributes[String(k)] ?? null;
    }
    appendChild(child) {
      if (child) this.children.push(child);
      return child;
    }
    removeChild(child) {
      const idx = this.children.indexOf(child);
      if (idx >= 0) this.children.splice(idx, 1);
      return child;
    }
    addEventListener(type, fn) {
      const key = String(type);
      if (!this.listeners[key]) this.listeners[key] = [];
      this.listeners[key].push(fn);
    }
    dispatchEvent(evt) {
      const key = typeof evt === "string" ? evt : String(evt?.type || "");
      const payload = typeof evt === "string" ? { type: key, target: this } : { ...evt, target: evt?.target || this };
      for (const fn of (this.listeners[key] || [])) fn(payload);
    }
  }

  function findById(root, id) {
    if (!root) return null;
    if (root.id === id) return root;
    for (const child of (root.children || [])) {
      const hit = findById(child, id);
      if (hit) return hit;
    }
    return null;
  }

  function findAll(root, pred, out = []) {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const child of (root.children || [])) findAll(child, pred, out);
    return out;
  }

  const origDocument = globalThis.document;
  globalThis.document = {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (txt) => {
      const t = new FakeElement("#text");
      t._textContent = String(txt ?? "");
      return t;
    }
  };

  try {
    const container = new FakeElement("div");
    const mockFeeds = [
      {
        feed_channel: "legislation:feed:alerts",
        domain: "legislation",
        title: "High-Signal Policy Alerts",
        description: "Legislation alerts",
        filter_fields: ["min_extremity", "min_magnitude", "source_types"],
        filter_options: { source_types: ["bill", "rule"] }
      },
      {
        feed_channel: "news:feed:digest",
        domain: "news",
        title: "Un-Amygdala News Digest",
        description: "De-escalated calm multi-source news digest",
        filter_fields: ["min_importance", "categories"],
        filter_options: { categories: ["world", "us_policy", "economy", "technology"] }
      },
      {
        feed_channel: "weather:feed:advisories",
        domain: "weather",
        title: "Regional Weather Advisories",
        description: "Synthetic future domain feed",
        filter_fields: ["min_confidence", "regions"],
        filter_options: { regions: ["na", "eu"] }
      }
    ];
    const mockClient = {
      async call(method, payload) {
        assert.equal(method, "room/feed/list_available");
        assert.deepEqual(payload, {});
        return { status: "ok", result: { result: { feeds: mockFeeds } } };
      },
      unwrapResult(r) {
        return r?.result?.result ?? r?.result ?? null;
      }
    };

    const ctrl = mountFeedSubscriptionFields({ container, client: mockClient });
    assert.ok(ctrl && typeof ctrl.loadFeeds === "function", "mountFeedSubscriptionFields must return controller");
    await ctrl.loadFeeds();
    await new Promise(r => setImmediate(r));

    const feedSelect = findById(container, "am-feed-select");
    assert.ok(feedSelect, "Feed select element must be mounted");
    assert.equal(feedSelect.children.length, 3, "Select must include all 3 domain feeds");

    // 1) Switch to news:feed:digest and verify dynamic controls + validation + payload
    feedSelect.value = "news:feed:digest";
    feedSelect.dispatchEvent({ type: "change" });

    const impInput = findById(container, "am-feed-filter-min_importance");
    assert.ok(impInput && impInput.type === "number", "min_importance number input must be created dynamically");
    const catChecks = findAll(
      container,
      n => n.tagName === "INPUT" && n.type === "checkbox" && n.getAttribute("data-filter-field") === "categories"
    );
    assert.deepEqual(catChecks.map(c => c.value), ["world", "us_policy", "economy", "technology"]);

    // Out-of-range numeric validation
    impInput.value = "150";
    const badRes = ctrl.readAndValidate();
    assert.equal(badRes.ok, false, "Out-of-range numeric filter (>100) must fail validation");
    const errBox = findById(container, "am-feed-err");
    assert.equal(errBox.style.display, "block");

    // Valid values
    impInput.value = "70";
    catChecks.find(c => c.value === "world").checked = true;
    catChecks.find(c => c.value === "economy").checked = true;
    assert.deepEqual(ctrl.readAndValidate(), {
      ok: true,
      feed_channel: "news:feed:digest",
      filters: { min_importance: 70, categories: ["world", "economy"] }
    });

    // 2) Switch to synthetic future feed weather:feed:advisories
    feedSelect.value = "weather:feed:advisories";
    feedSelect.dispatchEvent({ type: "change" });

    const confInput = findById(container, "am-feed-filter-min_confidence");
    assert.ok(confInput && confInput.type === "number", "Synthetic feed min_confidence number input must be created dynamically");
    assert.equal(findById(container, "am-feed-filter-min_importance"), null, "Old feed controls must be cleared on feed change");
    const regionChecks = findAll(
      container,
      n => n.tagName === "INPUT" && n.type === "checkbox" && n.getAttribute("data-filter-field") === "regions"
    );
    assert.deepEqual(regionChecks.map(c => c.value), ["na", "eu"]);

    confInput.value = "80";
    regionChecks.find(c => c.value === "eu").checked = true;
    assert.deepEqual(ctrl.readAndValidate(), {
      ok: true,
      feed_channel: "weather:feed:advisories",
      filters: { min_confidence: 80, regions: ["eu"] }
    });

    // 3) renderFeedSubscriptionPreviewNode formats news filters with min_* >= and categories
    const newsArt = {
      artifact_id: "art_feed_room_test2_ad27fb_news_feed_digest",
      owner_type: "room",
      owner_id: "room_test2_ad27fb",
      class_path: "system.feed_subscription",
      artifact_kind: "feed_subscription",
      storage_uri: "feed://news:feed:digest",
      name: "FlockV News Digest",
      metadata: {
        kind: "feed_subscription",
        subtype_id: "feed_subscription",
        feed_channel: "news:feed:digest",
        source_domain: "news",
        feed_class_path: "news.feed.digest",
        status: "active",
        filters: { min_importance: 65, categories: ["world", "economy"] },
        associated_skills: []
      }
    };
    const previewCard = renderFeedSubscriptionPreviewNode(newsArt);
    const previewText = previewCard.textContent;
    assert.ok(previewText.includes("min_importance: >= 65"), `Expected min_importance >= 65 in preview, got: ${previewText}`);
    assert.ok(previewText.includes("categories: world, economy"), `Expected categories world, economy in preview, got: ${previewText}`);
  } finally {
    globalThis.document = origDocument;
  }

  // Static guard: mountFeedSubscriptionFields must have zero .innerHTML and zero hardcoded domain lists
  const groupASrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");
  const fnStart = groupASrc.indexOf("export function mountFeedSubscriptionFields(");
  const fnEnd = groupASrc.indexOf("export function openRichArtifactModal(");
  assert.ok(fnStart !== -1 && fnEnd > fnStart);
  const body = groupASrc.slice(fnStart, fnEnd);
  assert.ok(!/\.innerHTML\s*=/.test(body), "mountFeedSubscriptionFields must have zero .innerHTML assignments");
  for (const forbidden of ["us_policy", "sciencedaily", "arstechnica", "min_extremity", "min_importance", "source_types"]) {
    assert.ok(!body.includes(forbidden), `mountFeedSubscriptionFields must not hardcode domain token '${forbidden}'`);
  }
});

test("resolveClassNodePath places settings flatly under domains/classes/users and rejects .settings", () => {
  const byPath = new Map([
    ["flockvsbx", { class_path: "flockvsbx", kind: "instance", domain: "system" }],
    ["legislation", { class_path: "legislation", kind: "domain", domain: "legislation" }],
    ["legislation.alerts", { class_path: "legislation.alerts", kind: "class", domain: "legislation" }],
    ["identity.user", { class_path: "identity.user", kind: "class", domain: "identity" }],
    ["identity.user.ident_edge_82fb8096", { class_path: "identity.user.ident_edge_82fb8096", kind: "user", domain: "identity" }],
    ["system.settings", { class_path: "system.settings", kind: "class", domain: "system" }]
  ]);

  const flatDom = resolveClassNodePath({ isNew: true, kind: "setting", parentPath: "legislation", slug: "max_analyze", instanceRoot: "flockvsbx", byPath });
  assert.deepEqual(flatDom, {
    classPath: "legislation.max_analyze",
    parentClassPath: "legislation",
    domain: "legislation",
    slugValid: true,
    error: null
  });

  const subCls = resolveClassNodePath({ isNew: true, kind: "setting", parentPath: "legislation.alerts", slug: "enabled", instanceRoot: "flockvsbx", byPath });
  assert.deepEqual(subCls, {
    classPath: "legislation.alerts.enabled",
    parentClassPath: "legislation.alerts",
    domain: "legislation",
    slugValid: true,
    error: null
  });

  const usrSet = resolveClassNodePath({ isNew: true, kind: "setting", parentPath: "identity.user.ident_edge_82fb8096", slug: "theme_pref", instanceRoot: "flockvsbx", byPath });
  assert.deepEqual(usrSet, {
    classPath: "identity.user.ident_edge_82fb8096.theme_pref",
    parentClassPath: "identity.user.ident_edge_82fb8096",
    domain: "identity",
    slugValid: true,
    error: null
  });

  const badSettingsParent = resolveClassNodePath({ isNew: true, kind: "setting", parentPath: "system.settings", slug: "get", instanceRoot: "flockvsbx", byPath });
  assert.equal(badSettingsParent.slugValid, false);
  assert.ok(badSettingsParent.error);

  const badSettingsSlug = resolveClassNodePath({ isNew: true, kind: "setting", parentPath: "legislation", slug: "settings", instanceRoot: "flockvsbx", byPath });
  assert.equal(badSettingsSlug.slugValid, false);
  assert.ok(badSettingsSlug.error);

  const badUserParent = resolveClassNodePath({ isNew: true, kind: "setting", parentPath: "identity.user", slug: "bad_pref", instanceRoot: "flockvsbx", byPath });
  assert.equal(badUserParent.slugValid, false);
  assert.ok(badUserParent.error);
});

test("Track 4A: client error ring buffer scrubs secrets, bounds capacity & feeds workspace context", () => {
  clearClientErrorBuffer();
  const scrubbed = scrubErrorText(
    "Bearer tok_abc12345 nsec1qqqqqqqqqqqqqqqqqqqqqqqqqqqq FLOCK_DB_SECRET=topsec postgres://alice:pw99@db/x password=letmein\n-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----"
  );
  assert.ok(!scrubbed.includes("tok_abc12345"));
  assert.ok(!scrubbed.includes("nsec1qqqqqqqq"));
  assert.ok(!scrubbed.includes("topsec"));
  assert.ok(!scrubbed.includes("alice:pw99"));
  assert.ok(!scrubbed.includes("letmein"));
  assert.ok(!scrubbed.includes("MIIE"));

  for (let i = 0; i < 25; i++) {
    recordClientError({
      source: "edge",
      endpoint: "room/public/post",
      status: 500,
      message: `err_${i} ${"x".repeat(300)} token=secretval_${i}`
    });
  }
  const latest10 = getClientErrorBuffer(10);
  assert.equal(latest10.length, 10);
  assert.ok(latest10[0].message.startsWith("err_15"));
  assert.ok(latest10[9].message.startsWith("err_24"));
  assert.ok(latest10[9].message.length <= 240);
  assert.equal(getClientErrorBuffer(25).length, 20);

  const bus = new EventBus();
  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  let wm;
  try {
    globalThis.window = { addEventListener: () => {} };
    globalThis.document = { addEventListener: () => {}, title: "FlockV", visibilityState: "visible", hasFocus: () => false };
    wm = new WorkspaceManager({ client: { role: "member", principalId: "principal_member" }, bus, rootEl: null });
  } finally {
    if (prevWin === undefined) delete globalThis.window;
    else globalThis.window = prevWin;
    if (prevDoc === undefined) delete globalThis.document;
    else globalThis.document = prevDoc;
  }
  const wsCtx = wm.getWorkspaceContext();
  assert.equal(Array.isArray(wsCtx.recent_errors), true);
  assert.equal(wsCtx.recent_errors.length, 10);

  const presets = wm.getWorkspacePresets();
  const trackerPreset = presets.find(p => p.id === "tracker");
  assert.ok(trackerPreset, "tracker workspace preset must exist");
  assert.ok(trackerPreset.panels.some(p => p.class_path === "ui.tracker.list" && p.slot === "left"));
  assert.ok(trackerPreset.panels.some(p => p.class_path === "ui.tracker.detail" && p.slot === "center"));
  assert.ok(trackerPreset.panels.some(p => p.class_path === "ui.room.wingman" && p.slot === "right"));

  // Legacy ui.tracker.board workspace migration check
  const prevStorage = globalThis.localStorage;
  try {
    const store = new Map([
      [wm.getStorageKey(), JSON.stringify({ workspaces: [{ id: "ws_legacy", name: "🐞 Tracker", panels: [{ id: "p1", class_path: "ui.tracker.board", mode: "docked", slot: "center" }] }] })]
    ]);
    globalThis.localStorage = { getItem: k => store.get(k) || null, setItem: (k, v) => store.set(k, v) };
    wm.loadWorkspaces();
    const migrated = wm.workspaces[0].panels.map(p => `${p.class_path}:${p.slot}`);
    assert.ok(migrated.includes("ui.tracker.list:left") && migrated.includes("ui.tracker.detail:center"));
  } finally {
    if (prevStorage === undefined) delete globalThis.localStorage;
    else globalThis.localStorage = prevStorage;
  }

  clearClientErrorBuffer();
});

test("Track 4A: tracker card XSS escaping, component inference & report modal shell wiring", () => {
  assert.equal(inferComponentFromContext({ workspace_tab: "⚙️ Workflow Studio", open_modules: [{ class_path: "ui.workflow.dag_canvas", slot: "center" }, { class_path: "ui.room.wingman", slot: "right" }] }), "workflows");
  assert.equal(inferComponentFromContext({ workspace_tab: "💬 Rooms & Chat", open_modules: [{ class_path: "ui.room.chat", slot: "center" }, { class_path: "ui.room.wingman", slot: "right" }], active_room: { type: "sanctuary" }, source_panel: "chat" }), "rooms");
  assert.equal(inferComponentFromContext({ workspace_tab: "💬 Rooms & Chat", open_modules: [{ class_path: "ui.room.wingman", slot: "right" }], source_panel: "wingman" }), "rooms");
  assert.equal(inferComponentFromContext({ workspace_tab: "Default", open_modules: [{ class_path: "ui.room.wingman", slot: "right" }], source_panel: "wingman" }), "wingman");
  assert.equal(inferComponentFromContext({ workspace_tab: "⚙️ Workflow Studio", open_modules: [{ class_path: "ui.workflow.dag_canvas", slot: "center" }, { class_path: "ui.room.wingman", slot: "right" }], source_panel: "wingman" }), "workflows");
  assert.equal(inferComponentFromContext({ workspace_tab: "🧩 Class & UI Studio", open_modules: [{ class_path: "ui.system.class_explorer", slot: "center" }] }), "system");
  assert.equal(inferComponentFromContext({ workspace_tab: "🦅 System & Topology", open_modules: [{ class_path: "ui.system.topology_rings", slot: "center" }] }), "system");
  assert.equal(inferComponentFromContext({ workspace_tab: "🐞 Tracker", open_modules: [{ class_path: "ui.tracker.detail", slot: "center" }] }), "portal");
  assert.equal(inferComponentFromContext({}), "other");

  const html = formatTrackerTicketCardHtml({
    ticket_key: "INC-0042",
    ticket_type: "bug",
    severity: "high",
    component: "portal",
    status: "open",
    title: "<script>alert(1)</script><img src=x onerror=alert(2)>"
  });
  assert.ok(html.includes("INC-0042"));
  assert.ok(html.includes("&lt;script&gt;") && html.includes("&lt;img src=x onerror=alert(2)&gt;"));
  assert.ok(!html.includes("<script>"));
  assert.ok(!/<img\b/i.test(html));
  assert.ok(!/<[a-z][^>]*\son[a-z]+\s*=/i.test(html));
  assert.ok(html.includes("tracker-open-ticket-btn"));

  assert.throws(
    () => buildReportPayload({ ticket_type: "bug", severity: "medium", component: "portal", title: "", description: "desc", source_surface: "portal" }),
    /short title/i
  );
  recordClientError({ source: "edge", endpoint: "wf/test", status: 500, message: "boom" });
  const payload = buildReportPayload({
    ticket_type: "feature",
    severity: "medium",
    component: "portal",
    title: "Dark mode tweak",
    description: "Details here",
    source_surface: "portal",
    workspaceContext: {
      workspace_tab: "🐞 Tracker",
      open_modules: [{ class_path: "ui.tracker.detail", slot: "center", mode: "docked" }],
      recent_errors: getClientErrorBuffer(10)
    }
  });
  assert.equal(payload.ticket_type, "feature");
  assert.equal(payload.context_snapshot.recent_errors.length, 1);
  clearClientErrorBuffer();

  const indexHtml = fs.readFileSync("domains/portal/www/index.html", "utf8");
  assert.ok(indexHtml.includes('id="open-tracker-report-btn"') && indexHtml.includes('id="tracker-report-modal"'));
  assert.ok(indexHtml.includes('.modal textarea') && indexHtml.includes('.modal input[type="checkbox"]'), "Modal CSS must style textarea dark-theme & keep checkboxes compact");
  assert.ok(indexHtml.includes('id="tr-attach-ctx"') && indexHtml.includes('width:auto;flex:0 0 auto;'), "Report modal checkbox must stay compact inline");
  const bootJs = fs.readFileSync("domains/portal/www/js/portal_boot.js", "utf8");
  const regJs = fs.readFileSync("domains/portal/www/js/module_registry.js", "utf8");
  assert.ok(regJs.includes("ui.tracker.list") && regJs.includes("ui.tracker.detail") && bootJs.includes("registerAllPortalModules") && bootJs.includes("initTrackerReportModal") && bootJs.includes("unhandledrejection"));
});

test("Track 4B: Mode Pill, Class Explorer Bulk Settings & Mode Editor, and Tracker AI Detail Actions", async () => {
  const indexHtml = fs.readFileSync("domains/portal/www/index.html", "utf8");
  const bootJs = fs.readFileSync("domains/portal/www/js/portal_boot.js", "utf8");
  const cxJs = fs.readFileSync("domains/portal/www/js/modules/class_explorer.js", "utf8");
  const tbJs = fs.readFileSync("domains/portal/www/js/modules/tracker_board.js", "utf8");

  assert.ok(indexHtml.includes('id="system-mode-pill"') && indexHtml.includes('id="system-mode-popover"'));
  assert.ok(bootJs.includes("system/mode/status") && bootJs.includes("system/mode/set") && bootJs.includes("SYSTEM_MODE_CHANGED"));
  assert.ok(!/<[a-z][^>]*\son[a-z]+\s*=/i.test(indexHtml), "index.html must contain zero inline event handlers");
  assert.ok(!tbJs.includes("heavy_reasoning"), "tracker_board.js must never hardcode default profile heavy_reasoning");

  // resolveClassNodePath enforces system.mode.<slug> for kind = 'mode'
  const badDomainMode = resolveClassNodePath({ isNew: true, kind: "mode", parentPath: "tracker", slug: "sleep" });
  assert.equal(badDomainMode.slugValid, false);
  assert.ok(badDomainMode.error.includes("system.mode"));

  const sysModePath = resolveClassNodePath({ isNew: true, kind: "mode", parentPath: "system.mode", slug: "gametime" });
  assert.equal(sysModePath.classPath, "system.mode.gametime");
  assert.equal(sysModePath.parentClassPath, "system.mode");
  assert.equal(sysModePath.slugValid, true);

  const badSysMode = resolveClassNodePath({ isNew: true, kind: "mode", parentPath: "system", slug: "gametime" });
  assert.equal(badSysMode.slugValid, false);

  const tpl = JSON.parse(getStarterDataTemplate("mode", new Map()));
  assert.equal(tpl.is_baseline, false);
  assert.equal(tpl.auto_schedule, null);
  assert.equal(typeof tpl.label, "string");

  // buildBulkSettingsDiff validation & diffing
  const bulkRows = [
    { class_path: "tracker.triage_max_per_tick", value_type: "integer", value: 3, min: 1, max: 20, is_locked: false },
    { class_path: "tracker.triage_model_profile", value_type: "string", value: "heavy_reasoning", is_locked: false },
    { class_path: "tracker.locked_flag", value_type: "boolean", value: false, is_locked: true }
  ];
  const diffRes = buildBulkSettingsDiff(bulkRows, {
    "tracker.triage_max_per_tick": "5",
    "tracker.triage_model_profile": "heavy_reasoning",
    "tracker.locked_flag": true
  });
  assert.deepEqual(diffRes.errors, []);
  assert.deepEqual(diffRes.updates, [{ class_path: "tracker.triage_max_per_tick", value: 5 }]);

  const badDiff = buildBulkSettingsDiff(bulkRows, { "tracker.triage_max_per_tick": "99" });
  assert.equal(badDiff.errors.length, 1);

  // buildHolisticModeSavePayload across all 5 override kinds
  const modePayload = buildHolisticModeSavePayload({
    slug: "system.mode.afterburner",
    label: "Afterburner",
    icon: "🔥",
    description: "Overnight batch window",
    enabled: true,
    is_baseline: false,
    auto_schedule_enabled: true,
    start_hour: 1,
    end_hour: 5,
    priority: 20,
    yield_on_interactive: true,
    overrides: [
      { target_class_path: "tracker.triage_max_per_tick", field_name: "value", override_value: 10 },
      { target_class_path: "tracker.triage.drain", field_name: "cron_expression", override_value: "10,40 * * * *" },
      { target_class_path: "cognition.workpool.default", field_name: "strategy", override_value: "least_busy" },
      { target_class_path: "identity.persona.robin", field_name: "cognitive_profile_id", override_value: "workpool:default" },
      { target_class_path: "cognition.engine.local_vllm_0", field_name: "desired_state", override_value: "loaded" }
    ]
  });
  assert.equal(modePayload.slug, "afterburner");
  assert.deepEqual(modePayload.auto_schedule, {
    start_hour: 1,
    end_hour: 5,
    priority: 20,
    yield_on_interactive: true
  });
  assert.equal(modePayload.overrides.length, 5);
  assert.throws(
    () => buildHolisticModeSavePayload({
      slug: "bad",
      label: "Dup",
      icon: "🔥",
      description: "",
      enabled: true,
      overrides: [
        { target_class_path: "cognition.workpool.default", field_name: "strategy", override_value: "least_busy" },
        { target_class_path: "cognition.workpool.default", field_name: "strategy", override_value: "round_robin" }
      ]
    }),
    /Duplicate override/
  );
  assert.ok(
    cxJs.includes("settings_bulk")
    && cxJs.includes("system/settings/bulk_update")
    && cxJs.includes("system/mode/save")
    && !cxJs.includes("system/mode/save_domain_profile")
  );

  // createTrackerDetailModule admin Run RCA / Draft Plan uses returned triage_model_profile (zero hardcoded default)
  const calls = [];
  const detailEl = {
    innerHTML: "",
    querySelector: () => detailEl,
    addEventListener: () => {}
  };
  const busHandlers = {};
  const mockBus = {
    on(ev, fn) { (busHandlers[ev] ||= []).push(fn); return () => {}; },
    emit() {},
    getState() { return "INC-0099"; },
    setState() {}
  };
  const mockClient = {
    role: "admin",
    principalId: "principal_operator",
    async call(ep, body) {
      calls.push([ep, body]);
      return {
        status: "completed",
        result: {
          triage_model_profile: "custom_32b_profile",
          ticket: {
            ticket_key: "INC-0099",
            ticket_type: "bug",
            severity: "high",
            component: "portal",
            status: "open",
            ai_triage_status: "none",
            title: "Test crash <script>xss</script>",
            description: "Details",
            reporter_id: "principal_member",
            comments: []
          }
        }
      };
    },
    unwrapResult: (r) => r.result
  };
  const tdMod = createTrackerDetailModule({ client: mockClient, bus: mockBus });
  tdMod.mount(detailEl);
  await new Promise(r => setTimeout(r, 15));
  assert.ok(detailEl.innerHTML.includes('id="td-run-ai-btn"'));
  assert.ok(detailEl.innerHTML.includes("Run RCA"));
  assert.ok(detailEl.innerHTML.includes("custom_32b_profile"));
  assert.ok(!detailEl.innerHTML.includes("<script>xss</script>"));
  assert.equal(calls[0][0], "tracker/ticket/get");
  tdMod.unmount();

  // Member must NOT see admin Run RCA button
  detailEl.innerHTML = "";
  const memberMod = createTrackerDetailModule({ client: { ...mockClient, role: "member", principalId: "principal_member" }, bus: mockBus });
  memberMod.mount(detailEl);
  await new Promise(r => setTimeout(r, 15));
  assert.ok(!detailEl.innerHTML.includes('id="td-run-ai-btn"'));
  memberMod.unmount();
});

test("Track 4C: Safe Markdown Rendering & XSS Blocking in Tracker Detail", async () => {
  const sampleMd = [
    "### Automated Read-Only RCA",
    "- **Confidence:** low | **Model:** `Qwen/Qwen2.5-Coder-32B-Instruct-AWQ`",
    "",
    "**Root Cause Hypothesis**",
    "No matching backend workflow error found. Payload had <script>alert(1)</script> and <img src=x onerror=alert(2)>.",
    "",
    "1. Check `tracker/ticket/analyze_inc` input",
    "2. Link [javascript:alert(3)](javascript:alert(3)) stays plain escaped text",
    "```python",
    "assert x < 10 and '**not_bold**'",
    "```"
  ].join("\n");

  const rendered = renderSafeMarkdownHtml(sampleMd);
  assert.ok(rendered.includes("Automated Read-Only RCA"));
  assert.ok(rendered.includes("<strong>Confidence:</strong>"));
  assert.ok(rendered.includes("<code style="));
  assert.ok(rendered.includes("• <strong>Confidence:</strong>") || rendered.includes("1. Check <code"));
  assert.ok(rendered.includes("<pre style="));
  assert.ok(rendered.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
  assert.ok(rendered.includes("&lt;img src=x onerror=alert(2)&gt;"));
  assert.ok(!rendered.includes("<script>"));
  assert.ok(!/<img\b/i.test(rendered));
  assert.ok(!/<a\s/i.test(rendered));
  assert.ok(!/<[a-z][^>]*\son[a-z]+\s*=/i.test(rendered));
  assert.ok(rendered.includes("**not_bold**"), "Fenced code block must stay literal inside <pre>");
  assert.ok(!rendered.includes("<strong>not_bold</strong>"));

  const rcaMd = "### Automated Read-Only RCA\n- **Confidence:** high\n- `bad` <script>alert(9)</script>";
  const planMd = "### Automated Enhancement Proposal\n1. Add **widget** with <img src=x onerror=alert(8)>";
  const detailEl = {
    innerHTML: "",
    querySelector: () => detailEl,
    addEventListener: () => {}
  };
  const mockBus = {
    on() { return () => {}; },
    emit() {},
    getState() { return "INC-0100"; },
    setState() {}
  };
  const mockClient = {
    role: "admin",
    principalId: "principal_operator",
    async call() {
      return {
        status: "completed",
        result: {
          triage_model_profile: "heavy_reasoning",
          ticket: {
            ticket_key: "INC-0100",
            ticket_type: "bug",
            severity: "medium",
            component: "portal",
            status: "triaging",
            ai_triage_status: "completed",
            title: "Markdown rendering test",
            description: "Desc",
            rca_summary: rcaMd,
            enhancement_plan: planMd,
            reporter_id: "principal_member",
            comments: []
          }
        }
      };
    },
    unwrapResult: (r) => r.result
  };
  const tdMod = createTrackerDetailModule({ client: mockClient, bus: mockBus });
  tdMod.mount(detailEl);
  await new Promise(r => setTimeout(r, 15));
  assert.ok(detailEl.innerHTML.includes('id="td-rca-rendered"'));
  assert.ok(detailEl.innerHTML.includes('id="td-plan-rendered"'));
  assert.ok(detailEl.innerHTML.includes("<strong>Confidence:</strong>"));
  assert.ok(detailEl.innerHTML.includes("<strong>widget</strong>"));
  assert.ok(detailEl.innerHTML.includes("&lt;script&gt;alert(9)&lt;/script&gt;"));
  assert.ok(detailEl.innerHTML.includes("&lt;img src=x onerror=alert(8)&gt;"));
  assert.ok(!detailEl.innerHTML.includes("<script>"));
  assert.ok(!/<img\b/i.test(detailEl.innerHTML));
  assert.ok(!/<[a-z][^>]*\son[a-z]+\s*=/i.test(detailEl.innerHTML));
  assert.ok(
    detailEl.innerHTML.includes('<textarea id="tb-admin-rca"') &&
    detailEl.innerHTML.includes('### Automated Read-Only RCA') &&
    detailEl.innerHTML.includes('### Automated Enhancement Proposal'),
    "Admin edit textareas must keep raw escaped Markdown"
  );
  tdMod.unmount();
});

test("Batch 5A: Cloud Cognitive Profile Editor & Topology Cloud Satellites", () => {
  assert.deepEqual(Array.from(CLOUD_INFERENCE_BACKENDS), ["openai_api", "anthropic_api", "gemini_api"]);
  for (const b of ["openai_api", "anthropic_api", "gemini_api", " OPENAI_API "]) {
    assert.equal(isCloudBackend(b), true);
  }
  for (const b of ["vllm", "cpu_onnx", "", null]) {
    assert.equal(isCloudBackend(b), false);
  }

  // Raw API keys, missing allowed_hosts, non-HTTPS URL must fail closed on buildCognitiveEngineSavePayload; bad timeout fails on slim profile
  const validCloudEngine = {
    engine_id: "cloud_sonnet",
    name: "Cloud Sonnet Engine",
    model_name: "claude-sonnet-4-5",
    backend: "anthropic_api",
    max_model_len: 200000,
    is_boot_preset: true,
    device_id: "gpu0",
    port: 8000,
    api_base_url: "https://api.anthropic.com/v1",
    endpoint_class_path: "",
    allowed_hosts: "api.anthropic.com",
    secret_env_key: "ANTHROPIC_API_KEY"
  };
  for (const rawKey of ["sk-ant-rawkey123", "AIzaSyFakeLiteralKey", "Bearer abc123"]) {
    assert.throws(
      () => buildCognitiveEngineSavePayload({ ...validCloudEngine, secret_env_key: rawKey }),
      /never a raw API key literal/
    );
  }
  assert.throws(
    () => buildCognitiveEngineSavePayload({ ...validCloudEngine, allowed_hosts: "" }),
    /Allowed Hosts/
  );
  assert.throws(
    () => buildCognitiveEngineSavePayload({ ...validCloudEngine, api_base_url: "http://api.anthropic.com/v1" }),
    /https:\/\//
  );

  // Cloud engine payload forces device_id='cloud', port=null, is_boot_preset=false
  const cloudEnginePayload = buildCognitiveEngineSavePayload(validCloudEngine);
  assert.equal(cloudEnginePayload.backend, "anthropic_api");
  assert.equal(cloudEnginePayload.device_id, "cloud");
  assert.equal(cloudEnginePayload.port, null);
  assert.equal(cloudEnginePayload.is_boot_preset, false);
  assert.equal(cloudEnginePayload.enable_prefix_caching, false);
  assert.deepEqual(cloudEnginePayload.allowed_hosts, ["api.anthropic.com"]);
  assert.equal(cloudEnginePayload.secret_env_key, "ANTHROPIC_API_KEY");

  // Slim profile validation bound to cloud engine
  const validCloudProfile = {
    profile_id: "cloud_sonnet",
    name: "Cloud Sonnet",
    engine_id: "cloud_sonnet",
    engine_backend: "anthropic_api",
    max_model_len: 200000,
    task: "text_to_text",
    temperature: 0.2,
    top_p: 0.9,
    max_tokens: 4096,
    is_default: false,
    timeout_sec: 90,
    reasoning_effort: ""
  };
  assert.throws(
    () => buildCognitiveProfileSavePayload({ ...validCloudProfile, timeout_sec: 2 }),
    /timeout_sec/
  );
  const slimCloudProfile = buildCognitiveProfileSavePayload(validCloudProfile);
  assert.equal(slimCloudProfile.engine_id, "cloud_sonnet");
  assert.equal(slimCloudProfile.timeout_sec, 90);

  // Local vLLM engine payload preserves local container placement
  const localPayload = buildCognitiveEngineSavePayload({
    engine_id: "local_test",
    name: "Local Test Engine",
    model_name: "org/model",
    backend: "vllm",
    device_id: "gpu0",
    port: 8000,
    max_model_len: 32768,
    gpu_memory_utilization: 0.9,
    quantization: "awq_marlin",
    kv_cache_dtype: "auto",
    image: "vllm/vllm-openai:v0.7.2",
    is_boot_preset: true,
    enable_prefix_caching: true,
    enforce_eager: false
  });
  assert.equal(localPayload.backend, "vllm");
  assert.equal(localPayload.device_id, "gpu0");
  assert.equal(localPayload.port, 8000);
  assert.equal(localPayload.is_boot_preset, true);
  assert.equal(localPayload.api_base_url, "");

  // Topology cloud classification & virtual engine/profile satellites
  assert.equal(isCloudCognitiveProfile({ profile_id: "c1", backend: "gemini_api" }), true);
  assert.equal(isCloudCognitiveProfile({ profile_id: "l1", backend: "vllm" }), false);
  const sats = buildVirtualProfileSatellites([
    { profile_id: "c1", backend: "openai_api", task: "text_to_text", is_default: false },
    { profile_id: "e1", backend: "cpu_onnx", task: "embed", is_default: false }
  ]);
  assert.equal(sats.length, 2);
  assert.equal(sats[0].isCloudProfile, true);
  assert.equal(sats[1].isCloudProfile, false);
  assert.equal(sats[1].isEmbeddingWorker, true);
  const engSats = buildVirtualEngineSatellites([
    { engine_id: "eng_c", backend: "anthropic_api", is_default: false },
    { engine_id: "eng_e", backend: "cpu_onnx", is_default: false }
  ]);
  assert.equal(engSats.length, 2);
  assert.equal(engSats[0].isCloudEngine, true);
  assert.equal(engSats[1].isEmbeddingWorker, true);

  // Static check on cognition_engines.js, group_c_identity_cognition.js & group_d_system_ops.js
  const engSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_engines.js"), "utf8");
  const engListStart = engSrc.indexOf("export function createCognitiveEngineListModule");
  const engEditorStart = engSrc.indexOf("export function createCognitiveEngineEditorModule");
  assert.ok(engListStart > 0 && engEditorStart > engListStart);
  const engUiSrc = engSrc.slice(engListStart);
  assert.ok(engUiSrc.includes('id: "cee-local-section"'));
  assert.ok(engUiSrc.includes('id: "cee-vllm-section"'));
  assert.ok(engUiSrc.includes('id: "cee-llamacpp-section"'));
  assert.ok(engUiSrc.includes('id: "cee-cloud-section"'));
  assert.ok(engUiSrc.includes("localSec.style.display = cloudNow"));
  assert.ok(!engSrc.includes(".innerHTML"), "cognition_engines.js must use pure DOM without innerHTML");
  assert.ok(!/model_source|hf_cache_mount_mode|LLAMA_CACHE/.test(engUiSrc), "Legacy HF cache download keys must not exist in engine editor UI");

  const groupCSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  const profListFnStart = groupCSrc.indexOf("export function createCognitiveProfileListModule");
  const editorFnStart = groupCSrc.indexOf("export function createCognitiveProfileEditorModule");
  const editorFnEnd = groupCSrc.indexOf("export function createSkillListModule", editorFnStart);
  assert.ok(profListFnStart > 0 && editorFnStart > profListFnStart && editorFnEnd > editorFnStart);
  const cogSectionSrc = groupCSrc.slice(profListFnStart, editorFnEnd);
  assert.ok(!cogSectionSrc.includes(".innerHTML"), "Cognitive Profile List & Editor must use pure DOM APIs with zero .innerHTML");
  assert.ok(!/model_source|hf_cache_mount_mode|LLAMA_CACHE/.test(groupCSrc), "Legacy HF cache/LLAMA_CACHE must not exist in group_c");
  assert.ok(!groupCSrc.includes("reasoning_qwen"));
  assert.ok(!groupCSrc.includes("Qwen2.5-7B-Instruct"));

  const groupDSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_d_system_ops.js"), "utf8");
  assert.ok(groupDSrc.includes("isCloudCognitiveProfile"));
  assert.ok(groupDSrc.includes("profiles.filter(isCloudCognitiveProfile)"));
});

test("Batch 5B: SDLC Studio Helpers, Tracker Build Button & Cloud allowed_hosts Match Guard", () => {
  // 1. hostMatchesAllowedHosts exact, port, wildcard, bare domain & mismatch
  assert.equal(hostMatchesAllowedHosts("https://api.openai.com/v1", ["api.openai.com"]), true);
  assert.equal(hostMatchesAllowedHosts("https://api.openai.com/v1", ["api.openai.com:443"]), true);
  assert.equal(hostMatchesAllowedHosts("https://api.openai.com/v1", ["api.openai.com:8443"]), false);
  assert.equal(hostMatchesAllowedHosts("https://sub.api.example.com/v1", ["*.example.com"]), true);
  assert.equal(hostMatchesAllowedHosts("https://example.com/v1", ["*.example.com"]), false);
  assert.equal(hostMatchesAllowedHosts("https://api.openai.com/v1", ["api.anthropic.com"]), false);

  assert.throws(
    () =>
      buildCognitiveEngineSavePayload({
        engine_id: "cloud_mismatch_test",
        name: "Mismatch",
        model_name: "gpt-4o-mini",
        backend: "openai_api",
        max_model_len: 32768,
        api_base_url: "https://api.openai.com/v1",
        allowed_hosts: ["api.anthropic.com"],
        secret_env_key: "OPENAI_API_KEY"
      }),
    /does not match allowed_hosts/
  );

  // 2. SDLC helper contracts
  assert.equal(mapTrackerComponentToDomain("workflows"), "workflow");
  assert.equal(mapTrackerComponentToDomain("Legislation"), "legislation");
  assert.equal(mapTrackerComponentToDomain(""), "system");

  assert.equal(formatSdlcStatusBadge("promoted").label, "promoted");
  assert.equal(formatSdlcStatusBadge("awaiting_approval").label, "awaiting_approval");

  const rep = summarizeVerificationReport({
    passed: false,
    errors: [{ code: "SWITCH_WHEN_FORBIDDEN" }],
    stats: { sql_prepared: 2, refs_checked: 1 },
    smoke_report: { outcome: "guarded_1004_fail_closed" }
  });
  assert.equal(rep.passed, false);
  assert.equal(rep.errorCount, 1);
  assert.deepEqual(rep.errorCodes, ["SWITCH_WHEN_FORBIDDEN"]);
  assert.equal(rep.smokeOutcome, "guarded_1004_fail_closed");
  assert.equal(rep.sqlPrepared, 2);

  const builtPayload = buildSdlcTriggerPayload({
    specification: "Summarize open tickets",
    target_domain: "tracker",
    target_class_path: "tracker.reports.open_summary",
    title: "Open Tickets Summary",
    source_ticket_id: "feat-0009",
    default_role: "admin",
    async_dispatch: true
  });
  assert.equal(builtPayload.source_ticket_id, "FEAT-0009");
  assert.equal(builtPayload.default_role, "admin");
  assert.equal(builtPayload.async_dispatch, true);

  assert.throws(
    () =>
      buildSdlcTriggerPayload({
        specification: "Bad domain prefix",
        target_domain: "tracker",
        target_class_path: "legislation.wrong.cp",
        title: "Mismatch"
      }),
    /must start with 'tracker\.'/
  );

  // 3. Factory lifecycle contract & non-admin guard
  const fakeEl = {
    innerHTML: "",
    addEventListener() {},
    removeEventListener() {},
    querySelector() { return null; }
  };
  const memberClient = { role: "member", call() { throw new Error("should not call"); } };
  const fakeBus = { on() { return () => {}; }, getState() { return ""; }, emit() {} };

  const jobsMod = createSdlcJobsModule({ client: memberClient, bus: fakeBus });
  assert.equal(typeof jobsMod.title, "string");
  assert.equal(typeof jobsMod.mount, "function");
  assert.equal(typeof jobsMod.unmount, "function");
  const unsubJobs = jobsMod.mount(fakeEl);
  assert.ok(fakeEl.innerHTML.includes("restricted to administrators"));
  unsubJobs();

  const detailMod = createSdlcDetailModule({ client: memberClient, bus: fakeBus });
  assert.equal(typeof detailMod.title, "string");
  assert.equal(typeof detailMod.mount, "function");
  assert.equal(typeof detailMod.unmount, "function");
  const unsubDetail = detailMod.mount(fakeEl);
  assert.ok(fakeEl.innerHTML.includes("restricted to administrators"));
  unsubDetail();

  // 4. Static CSP, cache-buster, & wiring checks across Portal assets
  const sdlcSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/sdlc_studio.js"), "utf8");
  assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(sdlcSrc), "sdlc_studio.js must have zero inline handlers");
  assert.ok(!/(32B|14B|Qwen)/i.test(sdlcSrc), "sdlc_studio.js must remain model-agnostic");
  assert.ok(sdlcSrc.includes("?v=1796500060"));

  const trackerSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/tracker_board.js"), "utf8");
  assert.ok(trackerSrc.includes('id="td-build-wf-btn"'));
  assert.ok(trackerSrc.includes("buildSdlcTriggerPayload"));

  const bootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/portal_boot.js"), "utf8");
  const regSrc = fs.readFileSync(path.resolve("domains/portal/www/js/module_registry.js"), "utf8");
  assert.ok(bootSrc.includes("registerAllPortalModules"));
  assert.ok(regSrc.includes('"ui.sdlc.jobs"'));
  assert.ok(regSrc.includes('"ui.sdlc.detail"'));

  const wsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/workspace_manager.js"), "utf8");
  assert.ok(wsSrc.includes("this.bus.openSdlcJob"));
  assert.ok(wsSrc.includes('id: "sdlc_builder"'));
});

test("Batch 5B hotfix: sdlc_studio collapses launch form, shows banner, auto-polls, selects new job, and cleans up timers on unmount", async () => {
  assert.equal(extractSdlcJobId({ result: { job_id: "SDLC-0007" } }), "SDLC-0007");
  assert.equal(SDLC_POLLING_STATUSES.has("developing"), true);
  assert.equal(SDLC_POLLING_STATUSES.has("awaiting_approval"), false);

  const origSetInterval = globalThis.setInterval;
  const origClearInterval = globalThis.clearInterval;
  const activeTimers = new Map();
  let nextTimerId = 1;
  let clearedCount = 0;

  globalThis.setInterval = (fn, ms) => {
    const id = nextTimerId++;
    activeTimers.set(id, { fn, ms });
    return id;
  };
  globalThis.clearInterval = (id) => {
    if (activeTimers.delete(id)) clearedCount += 1;
  };

  try {
    const listQueue = [
      [], // initial mount
      [], // immediate refresh while job registration is still delayed
      [{ job_id: "SDLC-0001", status: "developing", target_class_path: "tracker.reports.counts", title: "Tracker Counts", current_iteration: 1, max_iterations: 3 }],
      [{ job_id: "SDLC-0001", status: "awaiting_approval", target_class_path: "tracker.reports.counts", title: "Tracker Counts", current_iteration: 1, max_iterations: 3 }]
    ];
    let listIdx = 0;
    const bus = new EventBus();
    const openedJobs = [];
    bus.openSdlcJob = (jid) => {
      openedJobs.push(jid);
      bus.setState("activeSdlcJobId", jid);
      bus.emit("sdlc:selected", { job_id: jid });
    };

    const adminClient = {
      role: "admin",
      async call(ep) {
        if (ep === "sdlc/job/list") {
          const rows = listQueue[Math.min(listIdx, listQueue.length - 1)];
          listIdx += 1;
          return { result: { jobs: rows } };
        }
        if (ep === "sdlc/workflow/build") {
          return { result: { ok: true, status: "queued" } };
        }
        throw new Error(`Unexpected endpoint: ${ep}`);
      }
    };

    const listeners = {};
    const fields = {
      "#sdlc-f-domain": "tracker",
      "#sdlc-f-cp": "tracker.reports.counts",
      "#sdlc-f-title": "Tracker Counts",
      "#sdlc-f-role": "member",
      "#sdlc-f-ticket": "",
      "#sdlc-f-spec": "Count open tracker tickets by component."
    };
    const fakeContainer = {
      innerHTML: "",
      addEventListener(ev, fn) { listeners[ev] = fn; },
      removeEventListener(ev) { delete listeners[ev]; },
      querySelector(sel) {
        return Object.prototype.hasOwnProperty.call(fields, sel) ? { value: fields[sel] } : null;
      }
    };
    const mkTarget = (sel) => ({
      dataset: {},
      closest(q) { return q === sel ? this : null; }
    });

    const jobsMod = createSdlcJobsModule({ client: adminClient, bus });
    jobsMod.mount(fakeContainer);
    await new Promise(r => setImmediate(r));
    assert.equal(activeTimers.size, 0);

    // Open New Build form
    await listeners.click({ target: mkTarget("#sdlc-new-btn") });
    assert.ok(fakeContainer.innerHTML.includes('id="sdlc-new-form"'));

    // Submit async build -> closes form, shows banner, starts 1500ms auto-poll
    await listeners.click({ target: mkTarget("#sdlc-f-submit") });
    assert.ok(!fakeContainer.innerHTML.includes('id="sdlc-new-form"'), "Form drawer must close on launch");
    assert.ok(fakeContainer.innerHTML.includes('id="sdlc-launch-banner"'), "Launch status banner must be rendered");
    assert.ok(fakeContainer.innerHTML.includes("waiting for job registration"), fakeContainer.innerHTML);
    assert.equal(activeTimers.size, 1);
    assert.equal([...activeTimers.values()][0].ms, 1500);

    // Poll tick #1 -> SDLC-0001 appears in developing status -> banner clears, job auto-selected, poll stays active
    const pollFn = [...activeTimers.values()][0].fn;
    pollFn();
    await new Promise(r => setImmediate(r));
    assert.deepEqual(openedJobs, ["SDLC-0001"]);
    assert.equal(bus.getState("activeSdlcJobId"), "SDLC-0001");
    assert.ok(!fakeContainer.innerHTML.includes('id="sdlc-launch-banner"'));
    assert.equal(activeTimers.size, 1);

    // Poll tick #2 -> SDLC-0001 transitions to awaiting_approval -> auto-poll stops
    pollFn();
    await new Promise(r => setImmediate(r));
    assert.equal(activeTimers.size, 0);
    assert.ok(clearedCount >= 1);
    jobsMod.unmount();

    // Verify unmount() tears down active poll timers cleanly
    const activeClient = {
      role: "admin",
      async call(ep) {
        if (ep === "sdlc/job/list") {
          return { result: { jobs: [{ job_id: "SDLC-0002", status: "architecting", target_class_path: "tracker.x.y", title: "X" }] } };
        }
        return { result: {} };
      }
    };
    const jobsMod2 = createSdlcJobsModule({ client: activeClient, bus: new EventBus() });
    jobsMod2.mount({
      innerHTML: "",
      addEventListener() {},
      removeEventListener() {},
      querySelector() { return null; }
    });
    await new Promise(r => setImmediate(r));
    assert.equal(activeTimers.size, 1);
    jobsMod2.unmount();
    assert.equal(activeTimers.size, 0);
  } finally {
    globalThis.setInterval = origSetInterval;
    globalThis.clearInterval = origClearInterval;
  }
});

test("Batch 5B live hotfix: WebSocket SDLC_JOB_UPDATED & APPROVAL_RESOLVED sync panels immediately and adapt fallback poll cadence", async () => {
  const origSetInterval = globalThis.setInterval;
  const origClearInterval = globalThis.clearInterval;
  const activeTimers = new Map();
  let nextTimerId = 1;

  globalThis.setInterval = (fn, ms) => {
    const id = nextTimerId++;
    activeTimers.set(id, { fn, ms });
    return id;
  };
  globalThis.clearInterval = (id) => {
    activeTimers.delete(id);
  };

  try {
    let detailJob = {
      job_id: "SDLC-0001",
      status: "queued",
      title: "Tracker Counts",
      target_class_path: "tracker.reports.counts",
      current_iteration: 0,
      max_iterations: 3,
      iteration_history: []
    };
    const jobsOnServer = [detailJob];
    const emittedEvents = [];
    const bus = new EventBus();
    const origEmit = bus.emit.bind(bus);
    bus.emit = (ev, payload) => {
      emittedEvents.push(ev);
      return origEmit(ev, payload);
    };
    bus.openSdlcJob = (jid) => {
      bus.setState("activeSdlcJobId", jid);
      origEmit("sdlc:selected", { job_id: jid });
    };
    bus.setState("wsConnected", true);

    const adminClient = {
      role: "admin",
      capabilities: ["ui.workflow.approvals"],
      unwrapResult(r) { return r?.result || r; },
      async call(ep) {
        if (ep === "sdlc/job/list") return { result: { jobs: [...jobsOnServer] } };
        if (ep === "sdlc/job/get") return { result: { job: { ...detailJob }, approval: null } };
        if (ep === "sdlc/workflow/build") return { result: { status: "dispatched", run_id: "run_x", async: true } };
        if (ep === "workflow/studio/list_approvals") return { result: { approvals: [] } };
        throw new Error(`Unexpected call: ${ep}`);
      }
    };

    const jobsListeners = {};
    const fields = {
      "#sdlc-f-domain": "tracker",
      "#sdlc-f-cp": "tracker.reports.counts",
      "#sdlc-f-title": "Tracker Counts",
      "#sdlc-f-role": "member",
      "#sdlc-f-ticket": "",
      "#sdlc-f-spec": "Count open tickets."
    };
    const jobsContainer = {
      innerHTML: "",
      addEventListener(ev, fn) { jobsListeners[ev] = fn; },
      removeEventListener(ev) { delete jobsListeners[ev]; },
      querySelector(sel) { return Object.prototype.hasOwnProperty.call(fields, sel) ? { value: fields[sel] } : null; }
    };
    const detailContainer = {
      innerHTML: "",
      addEventListener() {},
      removeEventListener() {},
      querySelector() { return null; }
    };
    const mkTarget = (sel) => ({ dataset: {}, closest(q) { return q === sel ? this : null; } });

    // Mount with empty server list before launch
    jobsOnServer.length = 0;
    const jobsMod = createSdlcJobsModule({ client: adminClient, bus });
    const detailMod = createSdlcDetailModule({ client: adminClient, bus });
    jobsMod.mount(jobsContainer);
    detailMod.mount(detailContainer);
    await new Promise(r => setImmediate(r));

    // Open form & launch async build -> immediately closes form, shows banner, uses 10s slow safety-net poll under wsConnected
    await jobsListeners.click({ target: mkTarget("#sdlc-new-btn") });
    await jobsListeners.click({ target: mkTarget("#sdlc-f-submit") });
    assert.ok(!jobsContainer.innerHTML.includes('id="sdlc-new-form"'));
    assert.ok(jobsContainer.innerHTML.includes('id="sdlc-launch-banner"'));
    assert.ok([...activeTimers.values()].every(t => t.ms === 10000), "Expected 10000ms fallback poll while WebSocket connected");

    // Push SDLC_JOB_UPDATED(queued) over WS bridge -> immediately registers SDLC-0001, clears banner, and selects in detail
    jobsOnServer.push({ ...detailJob });
    dispatchPortalWsEvent(
      {
        type: "SDLC_JOB_UPDATED",
        job_id: "SDLC-0001",
        status: "queued",
        target_class_path: "tracker.reports.counts",
        current_iteration: 0,
        max_iterations: 3
      },
      bus,
      adminClient
    );
    await new Promise(r => setImmediate(r));
    assert.equal(bus.getState("activeSdlcJobId"), "SDLC-0001");
    assert.ok(!jobsContainer.innerHTML.includes('id="sdlc-launch-banner"'));
    assert.ok(jobsContainer.innerHTML.includes("SDLC-0001"));
    assert.ok(detailContainer.innerHTML.includes("SDLC-0001"));

    // Push SDLC_JOB_UPDATED(promoted) + APPROVAL_RESOLVED over WS bridge -> settles & triggers catalog refresh + approvals update
    detailJob = { ...detailJob, status: "promoted", promoted_class_path: "tracker.reports.counts", current_iteration: 1 };
    jobsOnServer[0] = detailJob;
    dispatchPortalWsEvent(
      {
        type: "SDLC_JOB_UPDATED",
        job_id: "SDLC-0001",
        status: "promoted",
        current_iteration: 1,
        max_iterations: 3,
        target_class_path: "tracker.reports.counts",
        promoted_workflow_class_path: "tracker.reports.counts"
      },
      bus,
      adminClient
    );
    dispatchPortalWsEvent(
      {
        type: "APPROVAL_RESOLVED",
        approval_id: "appr_1",
        run_id: "run_x",
        decision: "approved"
      },
      bus,
      adminClient
    );
    await new Promise(r => setImmediate(r));
    assert.ok(emittedEvents.includes("workflow:catalog:refresh"));
    assert.ok(emittedEvents.includes("workflow:approvals:updated"));
    assert.ok(jobsContainer.innerHTML.includes("promoted"));
    assert.ok(detailContainer.innerHTML.includes("promoted"));
    assert.equal(activeTimers.size, 0, "Polling stops automatically once job settles");

    jobsMod.unmount();
    detailMod.unmount();
  } finally {
    globalThis.setInterval = origSetInterval;
    globalThis.clearInterval = origClearInterval;
  }
});

test("Batch 5B live hotfix: Workflow Studio JSON Schema unwrapping, Disabled/Enable controls, and ?v=1796500060 wiring", () => {
  const jsonSchema = {
    type: "object",
    required: ["ticket_key"],
    properties: {
      ticket_key: { type: "string" },
      limit: { type: "integer", enum: [10, 25] }
    }
  };
  assert.equal(isJsonSchemaObject(jsonSchema), true);
  const unwrapped = unwrapSchemaProperties(jsonSchema);
  assert.equal(unwrapped.isJsonSchema, true);
  assert.deepEqual(
    unwrapped.entries.map(([k]) => k),
    ["ticket_key", "limit"]
  );
  assert.ok(!unwrapped.entries.some(([k]) => ["type", "required", "properties"].includes(k)));
  assert.equal(unwrapped.required.has("ticket_key"), true);

  const rewrapped = wrapSchemaProperties(jsonSchema, {
    ...unwrapped.properties,
    only_open: { type: "boolean", default: "true" }
  });
  assert.equal(rewrapped.type, "object");
  assert.deepEqual(rewrapped.required, ["ticket_key"]);
  assert.deepEqual(rewrapped.properties.limit.enum, [10, 25]);
  assert.deepEqual(rewrapped.properties.only_open, { type: "boolean", default: "true" });

  // Backwards-compatible legacy flat map (including edge case where an input parameter is named 'type')
  const legacyFlat = { type: { type: "string" }, room_id: { type: "string" } };
  assert.equal(isJsonSchemaObject(legacyFlat), false);
  assert.deepEqual(
    unwrapSchemaProperties(legacyFlat).entries.map(([k]) => k),
    ["type", "room_id"]
  );
  assert.deepEqual(wrapSchemaProperties(legacyFlat, { room_id: { type: "string" } }), { room_id: { type: "string" } });

  // Static CSP & Draft/Enable controls verification across Group B + Inspector
  const groupBSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  const wfInspSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/wf_inspector_monitors.js"), "utf8");
  const coreRoomsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/core_rooms_admin.js"), "utf8");

  assert.ok(groupBSrc.includes('id="wf-draft-disabled-badge"'));
  assert.ok(groupBSrc.includes("⏸ Disabled"));
  assert.ok(groupBSrc.includes('id="wf-toggle-enabled-btn"'));
  assert.ok(wfInspSrc.includes('id="si-wf-enabled"'));
  assert.ok(wfInspSrc.includes("unwrapSchemaProperties"));
  assert.ok(coreRoomsSrc.includes("dispatchPortalWsEvent"));

  for (const [label, src] of [
    ["group_b_workflows.js", groupBSrc],
    ["wf_inspector_monitors.js", wfInspSrc],
    ["core_rooms_admin.js", coreRoomsSrc]
  ]) {
    assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(src), `${label} must have zero inline handlers`);
    assert.ok(!/(\b(32B|14B)\b|Qwen)/i.test(src), `${label} must remain model-agnostic`);
    assert.ok(src.includes("?v=1796500060"), `${label} must use cache-buster ?v=1796500060`);
  }
});

test("Batch 5C: PM Dossier UI, skipped QA vs itemized findings[], Studio deep-link, & Test Run schema unwrap", async () => {
  assert.ok(SDLC_STATUS_META.researching, "SDLC_STATUS_META must include researching");
  assert.equal(SDLC_POLLING_STATUSES.has("researching"), true);

  // 1. Test Run default context unwrapping
  assert.deepEqual(
    buildTestRunDefaultContext({ type: "object", properties: {}, additionalProperties: false }),
    {}
  );
  assert.deepEqual(
    buildTestRunDefaultContext({
      type: "object",
      required: ["room_id"],
      properties: { room_id: { type: "string" }, dry_run: { type: "boolean" } }
    }),
    { room_id: "", dry_run: "" }
  );
  assert.deepEqual(
    buildTestRunDefaultContext({ content: { type: "string" }, room_id: { type: "string" } }),
    { content: "", room_id: "" }
  );

  // 2. Detail module renders PM Research Dossier, skipped QA badge without stale feedback, itemized findings[], and deep-links to Studio
  let clickHandler = null;
  const detailEl = {
    innerHTML: "",
    addEventListener(evt, fn) { if (evt === "click") clickHandler = fn; },
    removeEventListener() {},
    querySelector() { return null; }
  };
  const stateMap = new Map();
  const emitted = [];
  const switchedTabs = [];
  const bus = {
    on() { return () => {}; },
    getState(k) { return stateMap.get(k); },
    setState(k, v) { stateMap.set(k, v); },
    emit(ev, payload) { emitted.push([ev, payload]); },
    switchToModuleTab(modId, wsId) { switchedTabs.push([modId, wsId]); }
  };
  const sampleJob = {
    job_id: "SDLC-0009",
    status: "promoted",
    title: "Digest Workflow",
    target_class_path: "tracker.reports.open_digest",
    promoted_class_path: "tracker.reports.open_digest",
    pm_profile: "geminiapi",
    architect_profile: "geminiapi",
    developer_profile: "heavy_reasoning",
    tester_profile: "heavy_reasoning",
    pm_research_count: 2,
    pm_dossier_chars: 2840,
    pm_dossier_summary: {
      selected_workflows: ["room.primitive.append_message"],
      selected_entities: ["tracker.ticket"],
      selected_substrates: ["database"],
      research_notes: "Matched tracker.ticket status enum and append_message content param."
    },
    current_iteration: 3,
    max_iterations: 3,
    specification: "Post open ticket digest.",
    architecture_spec: { summary: "Query + room post" },
    verification_report: { passed: true, errors: [], stats: { sql_prepared: 1, refs_checked: 2 } },
    iteration_history: [
      {
        iteration: 1,
        verify_passed: true,
        error_count: 0,
        errors: [],
        smoke_outcome: "halted_at_side_effect_boundary",
        tester_skipped: false,
        tester_approved: false,
        tester_feedback: "Mismatched field",
        tester_findings: ["SQL filters status='pending' instead of enum 'open'."]
      },
      {
        iteration: 2,
        verify_passed: false,
        error_count: 1,
        errors: [{ code: "EMPTY_STEPS", step_id: null, message: "empty steps" }],
        smoke_outcome: "skipped",
        tester_skipped: true,
        tester_approved: false,
        tester_feedback: "SHOULD_BE_SUPPRESSED_WHEN_SKIPPED",
        tester_findings: ["SHOULD_NOT_RENDER_WHEN_SKIPPED"]
      },
      {
        iteration: 3,
        verify_passed: true,
        error_count: 0,
        errors: [],
        smoke_outcome: "halted_at_side_effect_boundary",
        tester_skipped: false,
        tester_approved: true,
        tester_feedback: "Looks good",
        tester_findings: []
      }
    ]
  };
  const adminClient = {
    role: "admin",
    async call(ep) {
      if (ep === "sdlc/job/get") return { ok: true, result: { job: sampleJob, approval: null } };
      return { ok: true, result: {} };
    }
  };

  const detailMod = createSdlcDetailModule({ client: adminClient, bus });
  detailMod.mount(detailEl);
  bus.getState = k => stateMap.get(k);
  const studioTrigger = {
    dataset: { cp: "tracker.reports.open_digest" },
    closest(sel) { return sel === "#sdlc-open-studio-btn" ? studioTrigger : null; }
  };

  // Trigger loadDetail via client/state by calling loadDetail indirectly via a second mount with pending job or sdlc:selected listener
  const listeners = new Map();
  bus.on = (ev, fn) => { listeners.set(ev, fn); return () => listeners.delete(ev); };
  detailMod.unmount();
  detailMod.mount(detailEl);
  listeners.get("sdlc:selected")({ job_id: "SDLC-0009" });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.ok(detailEl.innerHTML.includes("PM=<code>geminiapi</code>"));
  assert.ok(detailEl.innerHTML.includes("PM Research Dossier (Pass 2, 2840 chars)"));
  assert.ok(detailEl.innerHTML.includes("room.primitive.append_message"));
  assert.ok(detailEl.innerHTML.includes("SQL filters status=") && detailEl.innerHTML.includes("instead of enum") && !detailEl.innerHTML.includes("'pending'"), "findings[] must render and HTML-escape quotes");
  assert.ok(detailEl.innerHTML.includes("QA: Skipped"));
  assert.ok(!detailEl.innerHTML.includes("SHOULD_BE_SUPPRESSED_WHEN_SKIPPED"));
  assert.ok(!detailEl.innerHTML.includes("SHOULD_NOT_RENDER_WHEN_SKIPPED"));
  assert.ok(detailEl.innerHTML.includes('id="sdlc-open-studio-btn"'));

  clickHandler({ target: studioTrigger });
  assert.equal(stateMap.get("pendingWorkflowSelect"), "tracker.reports.open_digest");
  assert.deepEqual(switchedTabs, [["ui.workflow.directory", "workflow_studio"]]);
  assert.ok(emitted.some(([ev]) => ev === "workflow:catalog:refresh"));

  detailMod.unmount();

  const groupBSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  assert.ok(groupBSrc.includes("buildTestRunDefaultContext(wf.input_schema)"));
  assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(groupBSrc));
});


test("Batch 5C hotfix: Workflow Studio reads canonical workflow_call (class_path + context) and legacy shapes without mutation", () => {
  const canonical = {
    id: "post_message",
    type: "workflow_call",
    class_path: "room.primitive.append_message",
    context: { content: "{{ steps.fmt.output.content }}", room_id: "{{ run.context.room_id }}" }
  };
  const snapshot = JSON.stringify(canonical);
  assert.equal(resolveWorkflowCallTarget(canonical).target, "room.primitive.append_message");
  assert.deepEqual(Object.keys(resolveWorkflowCallInputs(canonical).obj), ["content", "room_id"]);
  assert.equal(resolveWorkflowCallInputs(canonical).key, "context");
  assert.equal(JSON.stringify(canonical), snapshot, "reading must not mutate the step");

  const legacy = { type: "workflow_call", tag_or_id: "x.y.z", params: { a: 1, tag_or_id: "x.y.z", detached: true } };
  assert.equal(resolveWorkflowCallTarget(legacy).target, "x.y.z");
  assert.deepEqual(resolveWorkflowCallInputs(legacy).obj, { a: 1 });
  assert.equal(resolveWorkflowCallInputs({ type: "workflow_call", workflow: "a.b", inputs: { k: 1 } }).key, "inputs");
  assert.equal(resolveWorkflowCallTarget({ type: "workflow_call", params: { workflow: "q.r" } }).target, "q.r");
  assert.equal(resolveWorkflowCallTarget({ type: "workflow_call" }).target, "");

  // Writers keep the step's existing shape
  setWorkflowCallInput(canonical, "emit_turn_event", false);
  assert.equal(canonical.context.emit_turn_event, false);
  assert.equal(canonical.params, undefined);
  setWorkflowCallTarget(canonical, "room.primitive.other");
  assert.equal(canonical.class_path, "room.primitive.other");
  assert.equal(canonical.tag_or_id, undefined);
  setWorkflowCallInput(canonical, "content", undefined);
  assert.equal("content" in canonical.context, false);

  // Validation accepts class_path target present in catalog
  const cat = [{ class_path: "room.primitive.append_message", input_schema: { content: { type: "string" }, room_id: { type: "string" } } }];
  const ok = validateWorkflowStep({ type: "workflow_call", class_path: "room.primitive.append_message", context: {} }, cat, {}, "tracker.x.y");
  assert.equal(ok.valid, true);

  // Static guards
  const insp = fs.readFileSync(path.resolve("domains/portal/www/js/modules/wf_inspector_monitors.js"), "utf8");
  const groupB = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  assert.ok(insp.includes("resolveWorkflowCallTarget(step)") && insp.includes("resolveWorkflowCallInputs(step)"));
  assert.ok(!insp.includes("step.tag_or_id = resolvedTarget"), "render-time mutation must be gone");
  assert.ok(insp.includes("unwrapSchemaProperties(targetWfObj"));
  assert.ok(groupB.includes("resolveWorkflowCallTarget(step)"));
  for (const src of [insp, groupB]) {
    assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(src));
    assert.ok(!/(\b(32B|14B)\b|Qwen)/i.test(src));
  }
});


test("Batch 5D: Cognitive Workpools split UI helpers, text-only member filter, model-agnostic placeholders, & unambiguous Studio/SDLC labels", () => {
  // 1. Member badge classification (Cloud vs Local)
  assert.deepEqual(formatWorkpoolMemberBadge({ backend: "openai_api" }), { icon: "☁️", label: "☁️ Cloud", isCloud: true });
  assert.deepEqual(formatWorkpoolMemberBadge({ backend: "anthropic_api" }), { icon: "☁️", label: "☁️ Cloud", isCloud: true });
  assert.deepEqual(formatWorkpoolMemberBadge({ backend: "gemini_api" }), { icon: "☁️", label: "☁️ Cloud", isCloud: true });
  assert.deepEqual(formatWorkpoolMemberBadge({ backend: "vllm" }), { icon: "🖥️", label: "🖥️ Local", isCloud: false });

  // 2. Text-only generation profile filtering (rejects embedding profiles)
  const sampleProfiles = [
    { profile_id: "default", task: "text_to_text", backend: "vllm" },
    { profile_id: "embed_local", task: "embed", backend: "cpu_onnx" },
    { profile_id: "embed_alt", task: "embedding", backend: "cpu_onnx" },
    { profile_id: "cloud_fast", task: "text_to_text", backend: "gemini_api" }
  ];
  assert.equal(isTextGenerationProfile(sampleProfiles[0]), true);
  assert.equal(isTextGenerationProfile(sampleProfiles[1]), false);
  assert.equal(isTextGenerationProfile(sampleProfiles[2]), false);
  assert.deepEqual(
    filterTextGenerationProfiles(sampleProfiles).map(p => p.profile_id),
    ["default", "cloud_fast"]
  );
  assert.equal(typeof createWorkpoolListModule, "function");
  assert.equal(typeof createWorkpoolEditorModule, "function");

  // 3. Pure immutable member reordering
  const orig = ["alpha", "beta", "gamma"];
  const movedUp = reorderWorkpoolMembers(orig, 1, -1);
  assert.deepEqual(movedUp, ["beta", "alpha", "gamma"]);
  assert.deepEqual(orig, ["alpha", "beta", "gamma"], "reorderWorkpoolMembers must not mutate original");
  assert.deepEqual(reorderWorkpoolMembers(orig, 0, -1), orig);
  assert.deepEqual(reorderWorkpoolMembers(orig, 2, 1), orig);

  // 4. Strict form validation (zero defaults + text_to_text member enforcement)
  assert.equal(validateWorkpoolForm({ pool_id: "BAD_ID", title: "X", description: "", strategy: "priority_fallback", members: ["default"], cooldown_sec: 60, enabled: true }).ok, false);
  assert.equal(validateWorkpoolForm({ pool_id: "pool_a", title: "Pool A", description: "", strategy: "bad_strat", members: ["default"], cooldown_sec: 60, enabled: true }).ok, false);
  assert.equal(validateWorkpoolForm({ pool_id: "pool_a", title: "Pool A", description: "", strategy: "round_robin", members: [], cooldown_sec: 60, enabled: true }).ok, false);
  assert.equal(validateWorkpoolForm({ pool_id: "pool_a", title: "Pool A", description: "", strategy: "round_robin", members: ["default", "default"], cooldown_sec: 60, enabled: true }).ok, false);
  assert.equal(validateWorkpoolForm({ pool_id: "pool_a", title: "Pool A", description: "", strategy: "round_robin", members: ["default"], cooldown_sec: "", enabled: true }).ok, false);
  assert.equal(validateWorkpoolForm({ pool_id: "pool_a", title: "Pool A", description: "", strategy: "round_robin", members: ["default"], cooldown_sec: 601, enabled: true }).ok, false);
  assert.equal(validateWorkpoolForm({ pool_id: "default", title: "Default", description: "Baseline", strategy: "priority_fallback", members: ["default"], cooldown_sec: 60, enabled: false }).ok, false);
  assert.equal(
    validateWorkpoolForm(
      { pool_id: "pool_embed", title: "Bad", description: "", strategy: "priority_fallback", members: ["embed_local"], cooldown_sec: 60, enabled: true },
      sampleProfiles
    ).ok,
    false
  );

  const okForm = validateWorkpoolForm({
    pool_id: "cloud_hybrid",
    title: "Cloud Hybrid",
    description: "Ordered failover",
    strategy: "priority_fallback",
    members: ["cloud_fast", "default"],
    cooldown_sec: 0,
    enabled: true
  }, sampleProfiles);
  assert.equal(okForm.ok, true);
  assert.equal(okForm.normalized.cooldown_sec, 0);

  // 5. Static CSP, split wiring, model-agnostic copy, & unambiguous Studio/SDLC labels
  const wpSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_workpools.js"), "utf8");
  const bootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/portal_boot.js"), "utf8");
  const wsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/workspace_manager.js"), "utf8");
  const engSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_engines.js"), "utf8");
  const groupCSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  const groupBSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  const inspSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/wf_inspector_monitors.js"), "utf8");
  const sdlcSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/sdlc_studio.js"), "utf8");

  const regSrc = fs.readFileSync(path.resolve("domains/portal/www/js/module_registry.js"), "utf8");
  assert.ok(bootSrc.includes("registerAllPortalModules(wsManager)"));
  assert.ok(regSrc.includes('"ui.cognition.workpool_list"'));
  assert.ok(regSrc.includes('"ui.cognition.workpool_editor"'));
  assert.ok(!regSrc.includes('"ui.cognition.workpools"'));
  assert.ok(regSrc.includes("cognition_workpools.js?v=1796500060"));
  assert.ok(wsSrc.includes('{ class_path: "ui.cognition.workpool_list", slot: "left" }'));
  assert.ok(wsSrc.includes('{ class_path: "ui.cognition.workpool_editor", slot: "center" }'));
  assert.ok(wsSrc.includes("focusWorkpoolEditor"));
  assert.ok(wpSrc.includes("filterTextGenerationProfiles"));
  assert.ok(!wpSrc.includes("bge_small"));
  assert.ok(engSrc.includes('"e.g. provider/model-identifier"'));
  assert.ok(engSrc.includes('"e.g. folder/model-00001-of-00002.gguf"'));

  assert.ok(groupBSrc.includes("● Unsaved (from v"));
  assert.ok(groupBSrc.includes('id="wf-discard-draft-btn"') && groupBSrc.includes(">Discard</button>"));
  assert.ok(groupBSrc.includes("⏸ Disabled"));
  assert.ok(!groupBSrc.includes("🟡 Draft (Disabled)"));
  assert.ok(!groupBSrc.includes("✕ Discard Draft"));
  assert.ok(inspSrc.includes("uncheck to keep disabled"));
  assert.ok(sdlcSrc.includes("unlocked workflow") && sdlcSrc.includes("sdlc.default_publish_enabled"));

  for (const [label, src] of [
    ["cognition_workpools.js", wpSrc],
    ["group_c_identity_cognition.js", groupCSrc],
    ["group_b_workflows.js", groupBSrc],
    ["wf_inspector_monitors.js", inspSrc],
    ["sdlc_studio.js", sdlcSrc]
  ]) {
    assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(src), `${label} must have zero inline handlers`);
    assert.ok(!/(\b(32B|14B)\b|Qwen)/i.test(src), `${label} must remain model-agnostic`);
  }
});

test("Batch 5D UX sweep: Workpool Editor scrollTop preservation, unified Workpool + text_to_text target picker, & Portal bus sync", async () => {
  // 1. isInferenceRoutingSetting coverage across domain AI settings
  for (const k of [
    "sdlc.pm_profile",
    "sdlc.architect_profile",
    "sdlc.developer_profile",
    "sdlc.tester_profile",
    "tracker.triage_model_profile",
    "legislation.cognitive_profile",
    "legislation.digest_profile",
    "news.cognitive_profile",
    "web.digest_profile",
    "room.orchestrator_workpool"
  ]) {
    assert.equal(isInferenceRoutingSetting(k), true, `${k} must be recognized as an inference routing setting`);
  }
  assert.equal(isInferenceRoutingSetting("legislation.max_analyze"), false);
  assert.equal(isInferenceRoutingSetting("sdlc.max_iterations"), false);

  // 2. buildInferenceTargetOptionsHtml / Groups ordering, embedder filtering, default disambiguation, & legacy fallback
  const samplePools = [
    { pool_id: "default", title: "Default", strategy: "priority_fallback", members: ["default", "cloud_fast"], enabled: true },
    { pool_id: "worker", title: "Worker Pool", strategy: "round_robin", members: ["local_coder"], enabled: true },
    { pool_id: "off_pool", title: "Disabled Pool", strategy: "priority_fallback", members: ["default"], enabled: false }
  ];
  const sampleProfiles = [
    { profile_id: "default", name: "Primary Local", task: "text_to_text", backend: "vllm", model_name: "local-text", enabled: true },
    { profile_id: "local_coder", name: "Code Specialist", task: "text_to_text", backend: "vllm", model_name: "coder-text", enabled: true },
    { profile_id: "cloud_fast", name: "Cloud Fast", task: "text_to_text", backend: "gemini_api", model_name: "cloud-flash", enabled: true },
    { profile_id: "embed_vec", name: "Dense Embedder", task: "embedding", backend: "cpu_onnx", model_name: "dense-embed", enabled: true },
    { profile_id: "embed_short", name: "Dense Short", task: "embed", backend: "cpu_onnx", model_name: "dense-short", enabled: true }
  ];

  const grpDefault = buildInferenceTargetGroups(samplePools, sampleProfiles, "default");
  assert.deepEqual(grpDefault.workpoolOptions.map(o => o.value), ["default", "worker"]);
  assert.equal(grpDefault.workpoolOptions[0].selected, true);
  assert.deepEqual(grpDefault.profileOptions.map(o => o.value), ["cognition.profile.default", "local_coder", "cloud_fast"]);
  assert.equal(grpDefault.profileOptions[0].selected, false, "default workpool must take precedence over pinned profile");
  assert.equal(grpDefault.fallbackOption, null);

  const htmlPinned = buildInferenceTargetOptionsHtml(samplePools, sampleProfiles, "cognition.profile.default");
  const wpGroupIdx = htmlPinned.indexOf('<optgroup label="🔀 Cognitive Workpools">');
  const profGroupIdx = htmlPinned.indexOf('<optgroup label="🧠 Direct Cognitive Profiles (Pinned)">');
  assert.ok(wpGroupIdx !== -1 && profGroupIdx !== -1 && wpGroupIdx < profGroupIdx, "Workpools optgroup must render first");
  assert.ok(!htmlPinned.includes("embed_vec") && !htmlPinned.includes("embed_short"), "Embedding profiles must be excluded");
  assert.ok(htmlPinned.includes('value="cognition.profile.default" selected'), "Pinned colliding profile must remain selectable");

  const htmlLegacy = buildInferenceTargetOptionsHtml(samplePools, sampleProfiles, "retired_custom_target");
  assert.ok(htmlLegacy.includes('value="retired_custom_target" selected'), "Unknown legacy/custom targets must be preserved");

  // 3. Workpool Editor scrollTop preservation during ▲/▼ member reordering & cooldown redraws
  const makeFakeEl = (id = "", className = "") => {
    const el = {
      id,
      className,
      value: "",
      checked: false,
      disabled: false,
      dataset: {},
      scrollTop: 0,
      _html: "",
      _children: [],
      _listeners: {},
      addEventListener(ev, fn) {
        if (!this._listeners[ev]) this._listeners[ev] = [];
        this._listeners[ev].push(fn);
      },
      dispatch(ev) {
        for (const fn of this._listeners[ev] || []) fn({ target: this });
      },
      focus() {},
      closest(sel) {
        return sel.includes(".panel-body") ? panelBody : null;
      },
      querySelector(sel) {
        return this.querySelectorAll(sel)[0] || null;
      },
      querySelectorAll(sel) {
        const out = [];
        const matchOne = (node) => {
          if (sel.startsWith("#")) return node.id === sel.slice(1);
          if (sel.startsWith(".")) return node.className.split(/\s+/).includes(sel.slice(1));
          return false;
        };
        const walk = (node) => {
          for (const ch of node._children) {
            if (matchOne(ch)) out.push(ch);
            walk(ch);
          }
        };
        walk(this);
        return out;
      }
    };
    return el;
  };

  const panelBody = makeFakeEl("", "panel-body");
  panelBody.scrollTop = 240;

  let containerHtmlWrites = 0;
  let editorScrollEl = null;
  let membersListEl = null;
  let membersCountEl = null;
  let addSelEl = null;
  let addBtnEl = null;
  let moveUpBtn0 = null;
  let moveUpBtn1 = null;
  let moveDownBtn0 = null;
  let moveDownBtn1 = null;

  function buildEditorChildrenFromHtml(htmlStr) {
    editorScrollEl = makeFakeEl("wp-editor-scroll");
    editorScrollEl.scrollTop = container._lastInnerScroll ?? 240;
    const idInp = makeFakeEl("wp-ed-id"); idInp.value = "custom_pool";
    const ttlInp = makeFakeEl("wp-ed-title"); ttlInp.value = "Custom Pool";
    const descInp = makeFakeEl("wp-ed-desc"); descInp.value = "Desc";
    const stratSel = makeFakeEl("wp-ed-strategy"); stratSel.value = "priority_fallback";
    const cdInp = makeFakeEl("wp-ed-cooldown"); cdInp.value = "60";
    const enCb = makeFakeEl("wp-ed-enabled"); enCb.checked = true;
    membersCountEl = makeFakeEl("wp-members-count");
    membersListEl = makeFakeEl("wp-members-list");
    addSelEl = makeFakeEl("wp-add-member-select");
    addBtnEl = makeFakeEl("wp-add-member-btn");
    const wireMembersSubtree = (targetListEl, memHtml) => {
      targetListEl._children = [];
      const matches = [...memHtml.matchAll(/class="[^"]*wp-move-up"[^>]*data-idx="(\d+)"/g)];
      for (const m of matches) {
        const idx = m[1];
        const up = makeFakeEl("", "wp-move-up"); up.dataset.idx = idx;
        const dn = makeFakeEl("", "wp-move-down"); dn.dataset.idx = idx;
        const rm = makeFakeEl("", "wp-remove-mem"); rm.dataset.idx = idx;
        targetListEl._children.push(up, dn, rm);
        if (idx === "0") { moveUpBtn0 = up; moveDownBtn0 = dn; }
        if (idx === "1") { moveUpBtn1 = up; moveDownBtn1 = dn; }
      }
    };
    Object.defineProperty(membersListEl, "innerHTML", {
      get() { return this._html; },
      set(v) {
        this._html = String(v);
        wireMembersSubtree(this, this._html);
      }
    });
    wireMembersSubtree(membersListEl, htmlStr);
    editorScrollEl._children = [idInp, ttlInp, descInp, stratSel, cdInp, enCb, membersCountEl, membersListEl, addSelEl, addBtnEl];
    return [editorScrollEl];
  }

  const container = makeFakeEl("root");
  container.scrollTop = 240;
  container._lastInnerScroll = 240;
  Object.defineProperty(container, "innerHTML", {
    get() { return this._html; },
    set(v) {
      containerHtmlWrites += 1;
      this._html = String(v);
      this._children = buildEditorChildrenFromHtml(this._html);
    }
  });

  const bus = new EventBus();
  const initialPool = {
    pool_id: "custom_pool",
    title: "Custom Pool",
    description: "Desc",
    strategy: "priority_fallback",
    members: ["default", "cloud_fast"],
    cooldown_sec: 60,
    enabled: true,
    referenced_by: []
  };
  bus.setState("activeWorkpool", initialPool);

  const editor = createWorkpoolEditorModule({
    client: {
      role: "admin",
      async call(ep) {
        if (ep === "cognition/profile/list") return { result: { profiles: sampleProfiles } };
        if (ep === "cognition/workpool/list") return { result: { workpools: [initialPool], cooldowns: {} } };
        return { result: {} };
      }
    },
    bus
  });
  editor.mount(container);
  await new Promise(r => setTimeout(r, 15));

  editorScrollEl.scrollTop = 240;
  container.scrollTop = 240;
  panelBody.scrollTop = 240;
  const writesBeforeReorder = containerHtmlWrites;

  assert.ok(moveUpBtn1, "Expected second member move-up button");
  moveUpBtn1.dispatch("click");
  assert.equal(containerHtmlWrites, writesBeforeReorder, "Reordering member ▲ must update #wp-members-list in place without full container.innerHTML rewrite");
  assert.equal(editorScrollEl.scrollTop, 240, "#wp-editor-scroll.scrollTop must stay 240 after ▲");
  assert.equal(container.scrollTop, 240, "container.scrollTop must stay 240 after ▲");
  assert.equal(panelBody.scrollTop, 240, "panelBody.scrollTop must stay 240 after ▲");
  assert.equal(membersCountEl.textContent, "ORDERED TEXT GENERATION MEMBERS (2)");
  assert.ok(membersListEl._html.indexOf("cloud_fast") < membersListEl._html.indexOf("default"), "cloud_fast must move before default");

  assert.ok(moveDownBtn0, "Expected first member move-down button");
  moveDownBtn0.dispatch("click");
  assert.equal(containerHtmlWrites, writesBeforeReorder, "Reordering member ▼ must stay in-place without container.innerHTML rewrite");
  assert.equal(editorScrollEl.scrollTop, 240);
  assert.ok(membersListEl._html.indexOf("default") < membersListEl._html.indexOf("cloud_fast"), "default must move back before cloud_fast");

  // Trigger a full render() via cooldown update and verify scrollTop still survives
  bus.setState("workpoolCooldowns", { cloud_fast: { ttl_sec: 15, reason: "503" } });
  assert.equal(editorScrollEl.scrollTop, 240, "Full render() must also restore #wp-editor-scroll.scrollTop");
  assert.equal(container.scrollTop, 240);
  assert.equal(panelBody.scrollTop, 240);
  editor.unmount();

  // 4. Persona Mechanics (ui.identity.mechanics): Workpool label, unified picker, & cognition:workpools:updated reload
  const pmBus = new EventBus();
  pmBus.setState("activeIdentity", {
    principal_id: "ident_robin",
    display_name: "Robin",
    type: "persona",
    role: "member",
    metadata: { cognitive_profile_id: "worker", cadence: {} }
  });
  let wpCalls = 0;
  let profCalls = 0;
  let pmWps = [samplePools[0]];
  const pmContainer = makeFakeEl("pm-root");
  Object.defineProperty(pmContainer, "innerHTML", {
    get() { return this._html; },
    set(v) { this._html = String(v); }
  });

  const pmMod = createPersonaMechanicsModule({
    client: {
      role: "admin",
      async call(ep) {
        if (ep === "cognition/workpool/list") {
          wpCalls += 1;
          return { result: { workpools: pmWps, cooldowns: {} } };
        }
        if (ep === "cognition/profile/list") {
          profCalls += 1;
          return { result: { profiles: sampleProfiles } };
        }
        return { result: {} };
      }
    },
    bus: pmBus
  });
  pmMod.mount(pmContainer);
  await new Promise(r => setTimeout(r, 15));
  assert.equal(wpCalls, 1);
  assert.equal(profCalls, 1);
  assert.ok(pmContainer._html.includes(">Workpool<"), "Persona Mechanics must label field as Workpool");
  assert.ok(!pmContainer._html.includes("Bound Cognitive Profile"), "Old Bound Cognitive Profile label must be replaced");
  assert.ok(!pmContainer._html.includes("embed_vec") && !pmContainer._html.includes("embed_short"), "Embedder profiles must not appear in Persona Workpool selector");

  pmWps = [samplePools[0], samplePools[1]];
  pmBus.emit("cognition:workpools:updated", { pool_id: "worker" });
  await new Promise(r => setTimeout(r, 15));
  assert.equal(wpCalls, 2, "Persona Mechanics must reload workpools on cognition:workpools:updated");
  assert.ok(pmContainer._html.includes("Worker Pool (worker)"), "Updated workpool must appear in Persona Workpool selector");
  pmMod.unmount();

  // 5. Static CSP, pure DOM F2, & model-agnostic verification across updated Portal files
  const wpSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_workpools.js"), "utf8");
  const engSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_engines.js"), "utf8");
  const groupCSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  const inspSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/wf_inspector_monitors.js"), "utf8");
  const simSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/prompt_simulator.js"), "utf8");
  const cxSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/class_explorer.js"), "utf8");

  assert.ok(inspSrc.includes("buildInferenceTargetOptionsHtml"), "wf_inspector_monitors.js must use buildInferenceTargetOptionsHtml");
  assert.ok(inspSrc.includes("si-inf-model-profile"), "wf_inspector_monitors.js must expose inference.generate Workpool/Profile picker");
  assert.ok(inspSrc.includes("cognition:workpools:updated"), "wf_inspector_monitors.js must listen to cognition:workpools:updated");
  assert.ok(!inspSrc.includes("bge_small"), "wf_inspector_monitors.js must not hardcode embedder profile IDs");
  assert.ok(simSrc.includes("buildInferenceTargetGroups"), "prompt_simulator.js must use buildInferenceTargetGroups via pure DOM");
  assert.ok(!/\.innerHTML\b/.test(simSrc), "prompt_simulator.js must keep zero innerHTML usage");
  assert.ok(cxSrc.includes("isInferenceRoutingSetting") && cxSrc.includes("buildInferenceTargetOptionsHtml"), "class_explorer.js must use unified picker for AI routing settings");
  assert.ok(cxSrc.includes("cognition:workpools:updated"), "class_explorer.js must listen to cognition:workpools:updated");

  for (const [label, src] of [
    ["wf_inspector_monitors.js", inspSrc],
    ["prompt_simulator.js", simSrc],
    ["class_explorer.js", cxSrc],
    ["group_c_identity_cognition.js", groupCSrc],
    ["cognition_workpools.js", wpSrc]
  ]) {
    assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(src), `${label} must have zero inline handlers`);
    assert.ok(!/(\b(32B|14B)\b|Qwen|bge_small)/i.test(src), `${label} must remain model-agnostic and free of embedder hardcodes`);
  }
});

test("Intra-slot panel order persistence: header ▲/▼ controls, movePanelToSlot, grip drag-drop, splitters, & reload restoration", () => {
  const makeMockDomEnv = () => {
    const windowListeners = new Map();
    const parseClassMatches = (el, cls) => el.classList.contains(cls);
    const matchesSimple = (el, part) => {
      if (part.startsWith("#")) return el.id === part.slice(1);
      const attrMatch = part.match(/^([.a-zA-Z0-9_-]*)\[data-slot="([^"]+)"\]$/);
      if (attrMatch) {
        const clsPart = attrMatch[1];
        if (clsPart && !clsPart.split(".").filter(Boolean).every(c => parseClassMatches(el, c))) return false;
        return el.dataset?.slot === attrMatch[2];
      }
      if (part.startsWith(".")) {
        return part.slice(1).split(".").filter(Boolean).every(c => parseClassMatches(el, c));
      }
      return el.tagName.toLowerCase() === part.toLowerCase();
    };

    class MockElement {
      constructor(tag = "div") {
        this.tagName = tag.toUpperCase();
        this.id = "";
        this._classes = new Set();
        this.dataset = {};
        const styleObj = {
        _cssText: "",
        get cssText() { return this._cssText; },
        set cssText(val) {
          this._cssText = String(val || "");
          for (const part of this._cssText.split(";")) {
            const idx = part.indexOf(":");
            if (idx > 0) this[part.slice(0, idx).trim()] = part.slice(idx + 1).trim();
          }
        }
      };
      this.style = styleObj;
        this.children = [];
        this.parentElement = null;
        this._listeners = new Map();
        this._innerHTML = "";
        this.textContent = "";
        this.title = "";
        this.value = "";
        this.disabled = false;
        this.offsetWidth = 300;
        this.offsetHeight = 200;
        this._rect = { left: 0, top: 0, right: 300, bottom: 200, width: 300, height: 200 };
        this.classList = {
          add: (...cs) => cs.forEach(c => c && this._classes.add(c)),
          remove: (...cs) => cs.forEach(c => this._classes.delete(c)),
          toggle: (c, force) => {
            if (force === undefined) {
              if (this._classes.has(c)) { this._classes.delete(c); return false; }
              this._classes.add(c); return true;
            }
            if (force) this._classes.add(c);
            else this._classes.delete(c);
            return Boolean(force);
          },
          contains: (c) => this._classes.has(c)
        };
      }
      get className() { return Array.from(this._classes).join(" "); }
      set className(val) {
        this._classes = new Set(String(val || "").split(/\s+/).filter(Boolean));
      }
      get innerHTML() { return this._innerHTML; }
      set innerHTML(html) {
        this._innerHTML = String(html || "");
        this.children = [];
        if (this._innerHTML.includes('class="ws-dock-grid"')) {
          const grid = new MockElement("div"); grid.className = "ws-dock-grid";
          const mkSlot = (name) => {
            const s = new MockElement("div");
            s.className = `ws-slot ws-slot-${name}`;
            s.dataset.slot = name;
            return s;
          };
          const sLeft = mkSlot("left");
          const spLeft = new MockElement("div"); spLeft.className = "ws-splitter-v"; spLeft.id = "split-left";
          const colCenter = new MockElement("div"); colCenter.className = "ws-col-center";
          const sCenter = mkSlot("center");
          colCenter.appendChild(sCenter);
          const spRight = new MockElement("div"); spRight.className = "ws-splitter-v"; spRight.id = "split-right";
          const sRight = mkSlot("right");
          grid.appendChild(sLeft);
          grid.appendChild(spLeft);
          grid.appendChild(colCenter);
          grid.appendChild(spRight);
          grid.appendChild(sRight);
          const spBot = new MockElement("div"); spBot.className = "ws-splitter-h"; spBot.id = "split-bottom";
          const sBot = mkSlot("bottom");
          const floatLayer = new MockElement("div"); floatLayer.className = "ws-float-layer";
          this.appendChild(grid);
          this.appendChild(spBot);
          this.appendChild(sBot);
          this.appendChild(floatLayer);
        } else if (this._innerHTML.includes('class="ws-panel-hdr"')) {
          const hdr = new MockElement("div"); hdr.className = "ws-panel-hdr";
          const grip = new MockElement("div"); grip.className = "ws-panel-grip";
          const actions = new MockElement("div"); actions.className = "ws-panel-actions";
          const mkBtn = (cls) => {
            const b = new MockElement("button");
            b.className = cls;
            return b;
          };
          const sel = new MockElement("select"); sel.className = "pnl-slot-select";
          actions.appendChild(mkBtn("pnl-btn pnl-btn-up"));
          actions.appendChild(mkBtn("pnl-btn pnl-btn-down"));
          actions.appendChild(sel);
          actions.appendChild(mkBtn("pnl-btn pnl-btn-wide"));
          actions.appendChild(mkBtn("pnl-btn pnl-btn-dock"));
          actions.appendChild(mkBtn("pnl-btn pnl-btn-close"));
          hdr.appendChild(grip);
          hdr.appendChild(actions);
          const body = new MockElement("div"); body.className = "ws-panel-body";
          this.appendChild(hdr);
          this.appendChild(body);
        }
      }
      appendChild(child) {
        if (!child) return child;
        if (child.parentElement && Array.isArray(child.parentElement.children)) {
          child.parentElement.children = child.parentElement.children.filter(c => c !== child);
        }
        child.parentElement = this;
        this.children.push(child);
        return child;
      }
      insertBefore(child, refChild) {
        if (!child) return child;
        if (!refChild) return this.appendChild(child);
        if (child.parentElement && Array.isArray(child.parentElement.children)) {
          child.parentElement.children = child.parentElement.children.filter(c => c !== child);
        }
        child.parentElement = this;
        const idx = this.children.indexOf(refChild);
        if (idx === -1) this.children.push(child);
        else this.children.splice(idx, 0, child);
        return child;
      }
      remove() {
        if (this.parentElement && Array.isArray(this.parentElement.children)) {
          this.parentElement.children = this.parentElement.children.filter(c => c !== this);
        }
        this.parentElement = null;
      }
      addEventListener(ev, fn) {
        if (!this._listeners.has(ev)) this._listeners.set(ev, []);
        this._listeners.get(ev).push(fn);
      }
      dispatch(ev, evtObj = {}) {
        const event = { target: this, preventDefault() {}, stopPropagation() {}, ...evtObj };
        for (const fn of (this._listeners.get(ev) || [])) fn(event);
      }
      click() {
        if (this.disabled) return;
        this.dispatch("click");
      }
      closest(sel) {
        let cur = this;
        while (cur) {
          if (matchesSimple(cur, sel)) return cur;
          cur = cur.parentElement;
        }
        return null;
      }
      getBoundingClientRect() { return this._rect; }
      querySelectorAll(sel) {
        if (sel.startsWith(":scope > ")) {
          const rest = sel.slice(":scope > ".length).trim();
          return this.children.filter(c => matchesSimple(c, rest));
        }
        const results = [];
        const walk = (node) => {
          for (const child of node.children) {
            if (matchesSimple(child, sel)) results.push(child);
            walk(child);
          }
        };
        walk(this);
        return results;
      }
      querySelector(sel) {
        return this.querySelectorAll(sel)[0] || null;
      }
    }

    const storageMap = new Map();
    const docBody = new MockElement("body");
    const mockDocument = {
      title: "FlockV // Test",
      hidden: false,
      visibilityState: "visible",
      hasFocus: () => true,
      addEventListener() {},
      removeEventListener() {},
      body: docBody,
      createElement: (tag) => new MockElement(tag)
    };
    const mockWindow = {
      innerWidth: 1440,
      innerHeight: 900,
      addEventListener(ev, fn) {
        if (!windowListeners.has(ev)) windowListeners.set(ev, []);
        windowListeners.get(ev).push(fn);
      },
      removeEventListener(ev, fn) {
        if (!windowListeners.has(ev)) return;
        windowListeners.set(ev, windowListeners.get(ev).filter(f => f !== fn));
      },
      dispatch(ev, evtObj = {}) {
        for (const fn of [...(windowListeners.get(ev) || [])]) fn(evtObj);
      }
    };
    const mockStorage = {
      getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
      setItem: (k, v) => storageMap.set(k, String(v)),
      removeItem: (k) => storageMap.delete(k)
    };
    class MockResizeObserver {
      observe() {}
      disconnect() {}
    }
    return { MockElement, mockDocument, mockWindow, mockStorage, MockResizeObserver, storageMap };
  };

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevStorage = globalThis.localStorage;
  const prevRO = globalThis.ResizeObserver;
  const env = makeMockDomEnv();
  globalThis.document = env.mockDocument;
  globalThis.window = env.mockWindow;
  globalThis.localStorage = env.mockStorage;
  globalThis.ResizeObserver = env.MockResizeObserver;

  try {
    const makeWm = (rootEl) => {
      const bus = new EventBus();
      const client = {
        principalId: "ident_order_test",
        role: "admin",
        capabilities: ["*"],
        uiModules: [
          { class_path: "ui.mod.a", title: "Panel A", icon: "🅰️", enabled: true },
          { class_path: "ui.mod.b", title: "Panel B", icon: "🅱️", enabled: true },
          { class_path: "ui.mod.c", title: "Panel C", icon: "🇨", enabled: true },
          { class_path: "ui.mod.d", title: "Panel D", icon: "🇩", enabled: true }
        ]
      };
      const wm = new WorkspaceManager({ client, bus, rootEl, tabBarEl: null, moduleMenuEl: null, mobileNavEl: null });
      for (const cp of ["ui.mod.a", "ui.mod.b", "ui.mod.c", "ui.mod.d"]) {
        wm.registerModule(cp, null, () => ({ mount() {}, unmount() {} }));
      }
      return wm;
    };

    const panelIdsInSlot = (rootEl, slotName) => {
      const slotEl = rootEl.querySelector(`.ws-slot[data-slot="${slotName}"]`);
      return slotEl.children.filter(c => c.classList.contains("ws-panel")).map(c => c.dataset.panelId);
    };
    const splitterCountInSlot = (rootEl, slotName) => {
      const slotEl = rootEl.querySelector(`.ws-slot[data-slot="${slotName}"]`);
      return slotEl.children.filter(c => c.classList.contains("ws-v-splitter")).length;
    };

    // Seed initial stacked layout in localStorage
    const seedKey = "flock_pub_ws_v1_ident_order_test";
    env.mockStorage.setItem(seedKey, JSON.stringify({
      activeWorkspaceId: "ws_order",
      workspaces: [{
        id: "ws_order",
        name: "Order Test",
        slotWidths: { left: 280, right: 340, bottom: 230 },
        panels: [
          { id: "p1", class_path: "ui.mod.a", mode: "docked", slot: "left", wide: false },
          { id: "p2", class_path: "ui.mod.b", mode: "docked", slot: "left", wide: false },
          { id: "p3", class_path: "ui.mod.c", mode: "docked", slot: "left", wide: false },
          { id: "c1", class_path: "ui.mod.d", mode: "docked", slot: "center", wide: false }
        ]
      }]
    }));

    // 1. Mount first instance and verify initial order & button states
    const root1 = new env.MockElement("div");
    const wm1 = makeWm(root1);
    wm1.loadWorkspaces();
    wm1.renderActiveWorkspace();

    assert.deepEqual(panelIdsInSlot(root1, "left"), ["p1", "p2", "p3"]);
    assert.equal(splitterCountInSlot(root1, "left"), 2);

    const p1El = wm1.livePanels.get("p1").el;
    const p2El = wm1.livePanels.get("p2").el;
    const p3El = wm1.livePanels.get("p3").el;
    assert.equal(p1El.querySelector(".pnl-btn-up").disabled, true);
    assert.equal(p1El.querySelector(".pnl-btn-down").disabled, false);
    assert.equal(p2El.querySelector(".pnl-btn-up").disabled, false);
    assert.equal(p2El.querySelector(".pnl-btn-down").disabled, false);
    assert.equal(p3El.querySelector(".pnl-btn-up").disabled, false);
    assert.equal(p3El.querySelector(".pnl-btn-down").disabled, true);

    // 2. Click ▼ on p1 -> [p2, p1, p3], then ▲ on p3 -> [p2, p3, p1]
    p1El.querySelector(".pnl-btn-down").click();
    assert.deepEqual(panelIdsInSlot(root1, "left"), ["p2", "p1", "p3"]);
    p3El.querySelector(".pnl-btn-up").click();
    assert.deepEqual(panelIdsInSlot(root1, "left"), ["p2", "p3", "p1"]);
    assert.equal(splitterCountInSlot(root1, "left"), 2);
    assert.equal(p2El.querySelector(".pnl-btn-up").disabled, true, "New first panel p2 must disable ▲");
    assert.equal(p1El.querySelector(".pnl-btn-down").disabled, true, "New last panel p1 must disable ▼");

    // 3. Reload fresh WorkspaceManager from localStorage and verify persisted order restores identically
    const root2 = new env.MockElement("div");
    const wm2 = makeWm(root2);
    wm2.loadWorkspaces();
    wm2.renderActiveWorkspace();
    assert.deepEqual(wm2.getDockedPanelsInSlot(wm2.getActiveWorkspace(), "left").map(p => p.id), ["p2", "p3", "p1"]);
    assert.deepEqual(panelIdsInSlot(root2, "left"), ["p2", "p3", "p1"]);

    // 4. Move c1 from center to left BEFORE p3, then verify across reload
    assert.equal(wm2.movePanelToSlot("c1", "left", "p3"), true);
    assert.deepEqual(panelIdsInSlot(root2, "left"), ["p2", "c1", "p3", "p1"]);
    const root3 = new env.MockElement("div");
    const wm3 = makeWm(root3);
    wm3.loadWorkspaces();
    wm3.renderActiveWorkspace();
    assert.deepEqual(panelIdsInSlot(root3, "left"), ["p2", "c1", "p3", "p1"]);

    // 5. Simulate grip drag-and-drop intra-slot targeting (drag p2 to lower half of bottom panel p1)
    root3._rect = { left: 0, top: 0, right: 1400, bottom: 800, width: 1400, height: 800 };
    const leftSlot3 = root3.querySelector('.ws-slot[data-slot="left"]');
    leftSlot3._rect = { left: 0, top: 0, right: 280, bottom: 800, width: 280, height: 800 };
    wm3.livePanels.get("p2").el._rect = { left: 0, top: 0, right: 280, bottom: 200, width: 280, height: 200 };
    wm3.livePanels.get("c1").el._rect = { left: 0, top: 200, right: 280, bottom: 400, width: 280, height: 200 };
    wm3.livePanels.get("p3").el._rect = { left: 0, top: 400, right: 280, bottom: 600, width: 280, height: 200 };
    wm3.livePanels.get("p1").el._rect = { left: 0, top: 600, right: 280, bottom: 800, width: 280, height: 200 };

    const p2Grip = wm3.livePanels.get("p2").el.querySelector(".ws-panel-grip");
    p2Grip.dispatch("mousedown", { clientX: 120, clientY: 14, target: p2Grip });
    env.mockWindow.dispatch("mousemove", { clientX: 120, clientY: 450, movementX: 0, movementY: 436 });
    env.mockWindow.dispatch("mousemove", { clientX: 120, clientY: 760, movementX: 0, movementY: 310 });
    env.mockWindow.dispatch("mouseup");

    assert.deepEqual(panelIdsInSlot(root3, "left"), ["c1", "p3", "p1", "p2"]);

    // 6. Move p3 and p1 to bottom slot, swap with movePanelInSlot, verify bottom splitter + reload
    assert.equal(wm3.movePanelToSlot("p3", "bottom", null), true);
    assert.equal(wm3.movePanelToSlot("p1", "bottom", null), true);
    assert.equal(wm3.movePanelInSlot("p1", -1), true);
    assert.deepEqual(panelIdsInSlot(root3, "bottom"), ["p1", "p3"]);
    assert.equal(splitterCountInSlot(root3, "bottom"), 1, "Bottom slot with 2 panels must receive a vertical stack splitter");

    const root4 = new env.MockElement("div");
    const wm4 = makeWm(root4);
    wm4.loadWorkspaces();
    wm4.renderActiveWorkspace();
    assert.deepEqual(panelIdsInSlot(root4, "left"), ["c1", "p2"]);
    assert.deepEqual(panelIdsInSlot(root4, "bottom"), ["p1", "p3"]);
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
    if (prevStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = prevStorage;
    if (prevRO === undefined) delete globalThis.ResizeObserver; else globalThis.ResizeObserver = prevRO;
  }

  // Static CSP, cache-buster, and isBottomWide preservation verification
  const wmSrc = fs.readFileSync(path.resolve("domains/portal/www/js/workspace_manager.js"), "utf8");
  assert.ok(!/\bon(click|change|input|submit|blur|focus)=/i.test(wmSrc), "workspace_manager.js must have zero inline handlers");
  assert.ok(wmSrc.includes('const isBottomWide = ws.panels.some(p => p.mode !== "floating" && p.slot === "bottom" && p.wide);'), "isBottomWide contract must remain intact");
  assert.ok(wmSrc.includes("?v=1796500060"), "workspace_manager.js must use cache-buster ?v=1796500060");
  assert.ok(wmSrc.includes("movePanelToSlot(") && wmSrc.includes("movePanelInSlot(") && wmSrc.includes("getDockedPanelsInSlot("));
});

test("llama_cpp Cognitive Profile payload validation and pure-DOM backend visibility toggles", async () => {
  assert.ok(LOCAL_INFERENCE_BACKENDS.includes("llama_cpp"));
  assert.ok(LLAMA_KV_CACHE_TYPES.includes("q8_0"));
  assert.ok(
    REASONING_EFFORT_LEVELS.includes("high")
    && REASONING_EFFORT_LEVELS.includes("xhigh")
    && REASONING_EFFORT_LEVELS.includes("off")
  );
  const sampleDiscovered = [
    ".locks",
    ".DS_Store",
    "org/hf-model",
    "BAAI/bge-small-en-v1.5",
    "local-suite/model-v1.gguf",
    "local-suite/.tmp.gguf",
    "gpt-4o",
    "o3-mini",
    "claude-sonnet-4-5",
    "gemini-2.5-flash",
    "models/gemini-2.5-pro",
    "bare-local-onnx"
  ];
  assert.deepEqual(
    filterDiscoveredModelsForBackend(sampleDiscovered, "llama_cpp"),
    ["local-suite/model-v1.gguf"]
  );
  assert.deepEqual(
    filterDiscoveredModelsForBackend(sampleDiscovered, "vllm"),
    ["org/hf-model", "BAAI/bge-small-en-v1.5"]
  );
  assert.deepEqual(
    filterDiscoveredModelsForBackend(sampleDiscovered, "cpu_onnx"),
    ["org/hf-model", "BAAI/bge-small-en-v1.5", "bare-local-onnx"]
  );
  assert.deepEqual(
    filterDiscoveredModelsForBackend(sampleDiscovered, "openai_api"),
    ["gpt-4o", "o3-mini"]
  );
  assert.deepEqual(
    filterDiscoveredModelsForBackend(sampleDiscovered, "anthropic_api"),
    ["claude-sonnet-4-5"]
  );
  assert.deepEqual(
    filterDiscoveredModelsForBackend(sampleDiscovered, "gemini_api"),
    ["gemini-2.5-flash", "models/gemini-2.5-pro"]
  );
  assert.equal(getBackendBadgeLabel("llama_cpp"), "LLAMA");
  assert.equal(getBackendBadgeLabel("vllm"), "vLLM");
  assert.equal(getBackendBadgeLabel("cpu_onnx"), "ONNX");
  assert.equal(getBackendBadgeLabel("openai_api"), "CLOUD");
  assert.equal(getBackendBadgeLabel("anthropic_api"), "CLOUD");
  assert.equal(getBackendBadgeLabel("gemini_api"), "CLOUD");
  const engListSrc = fs.readFileSync(
    path.resolve("domains/portal/www/js/modules/cognition_engines.js"),
    "utf8"
  );
  assert.ok(!/backendKey\s*===\s*["']llama_cpp["']\s*\?\s*["']GGUF["']/.test(engListSrc), "Engine list must use LLAMA badge instead of GGUF");

  const validLlamaEngineInput = {
    engine_id: "local_gguf_test",
    name: "Local GGUF Test Engine",
    model_name: "local-suite/model-v1-00001-of-00002.gguf",
    backend: "llama_cpp",
    device_id: "gpu0",
    port: 8000,
    max_model_len: 32768,
    kv_cache_dtype: "q8_0",
    image: "ghcr.io/ggml-org/llama.cpp:server-cuda",
    is_boot_preset: false,
    engine_args: {
      n_gpu_layers: 99,
      flash_attn: "on",
      jinja: true,
      model_alias: "local-gguf-alias",
      load_mode: "mmap",
      lazy_mode: "on",
      override_tensors: ["per_layer_token_embd=CPU"],
      spec_type: "draft-mtp",
      spec_draft_n_max: 1,
      parallel: 1,
      reasoning_format: "auto",
      reasoning: "auto"
    },
    extra_args: '["--cache-reuse", "256"]'
  };

  const savedEngine = buildCognitiveEngineSavePayload(validLlamaEngineInput);
  assert.equal(savedEngine.backend, "llama_cpp");
  assert.equal(savedEngine.kv_cache_dtype, "q8_0");
  assert.deepEqual(savedEngine.extra_args, ["--cache-reuse", "256"]);
  assert.equal(savedEngine.engine_args.n_gpu_layers, 99);
  assert.equal(savedEngine.engine_args.reasoning, "auto");

  const slimProf = buildCognitiveProfileSavePayload({
    profile_id: "local_gguf_prof",
    name: "Local GGUF Profile",
    engine_id: "local_gguf_test",
    engine_backend: "llama_cpp",
    max_model_len: 32768,
    task: "text_to_text",
    temperature: 0.7,
    top_p: 0.95,
    max_tokens: 4096,
    timeout_sec: 180,
    reasoning_effort: "high",
    is_default: false
  });
  assert.equal(slimProf.timeout_sec, 180);
  assert.equal(slimProf.reasoning_effort, "high");

  const savedXhigh = buildCognitiveProfileSavePayload({
    profile_id: "local_gguf_prof",
    name: "Local GGUF Profile",
    engine_id: "local_gguf_test",
    engine_backend: "llama_cpp",
    max_model_len: 32768,
    task: "text_to_text",
    temperature: 0.7,
    top_p: 0.95,
    max_tokens: 4096,
    timeout_sec: 180,
    reasoning_effort: "xhigh",
    is_default: false
  });
  assert.equal(savedXhigh.reasoning_effort, "xhigh");

  // Fail-closed validation checks
  assert.throws(
    () => buildCognitiveProfileSavePayload({
      profile_id: "local_gguf_prof",
      name: "P",
      engine_id: "local_gguf_test",
      task: "text_to_text",
      temperature: 0.7,
      top_p: 0.95,
      max_tokens: 4096,
      timeout_sec: ""
    }),
    /timeout_sec/i
  );
  for (const badModel of ["/models/abs.gguf", "../escape.gguf", "dir/subdir/../x.gguf", "org/hf-repo-no-ext"]) {
    assert.throws(
      () => buildCognitiveEngineSavePayload({ ...validLlamaEngineInput, model_name: badModel }),
      /gguf|relative/i
    );
  }
  for (const badExtra of ['["-m"]', '["-hf"]', '["--host"]', '["--port=9000"]', '["--foo;rm"]', '["--bad arg"]']) {
    assert.throws(
      () => buildCognitiveEngineSavePayload({ ...validLlamaEngineInput, extra_args: badExtra }),
      /extra_args|reserved|forbidden/i
    );
  }
  assert.throws(
    () => buildCognitiveEngineSavePayload({
      ...validLlamaEngineInput,
      engine_args: { ...validLlamaEngineInput.engine_args, model_source: "hf_cache" }
    }),
    /model_source/i
  );
  assert.throws(
    () => buildCognitiveEngineSavePayload({
      ...validLlamaEngineInput,
      engine_args: { ...validLlamaEngineInput.engine_args, hf_cache_mount_mode: "rw" }
    }),
    /hf_cache_mount_mode/i
  );

  // Pure-DOM backend toggle visibility test
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  class EditorMockNode {
    constructor(tag) {
      this.tagName = String(tag || "").toUpperCase();
      this.id = "";
      const styleObj = {
        _cssText: "",
        get cssText() { return this._cssText; },
        set cssText(val) {
          this._cssText = String(val || "");
          for (const part of this._cssText.split(";")) {
            const idx = part.indexOf(":");
            if (idx > 0) this[part.slice(0, idx).trim()] = part.slice(idx + 1).trim();
          }
        }
      };
      this.style = styleObj;
      this.children = [];
      this.parentNode = null;
      this.attributes = {};
      this.listeners = new Map();
      this.value = "";
      this.checked = false;
      this.disabled = false;
      this.type = "";
      this.name = "";
      this.max = "";
      this._textContent = "";
    }
    get firstChild() { return this.children[0] || null; }
    get textContent() { return this._textContent; }
    set textContent(v) { this._textContent = String(v ?? ""); this.children = []; }
    appendChild(ch) {
      if (ch) { ch.parentNode = this; this.children.push(ch); }
      return ch;
    }
    removeChild(ch) {
      this.children = this.children.filter(c => c !== ch);
      if (ch) ch.parentNode = null;
      return ch;
    }
    setAttribute(k, v) {
      this.attributes[k] = String(v);
      if (k === "id") this.id = String(v);
    }
    addEventListener(ev, fn) {
      if (!this.listeners.has(ev)) this.listeners.set(ev, []);
      this.listeners.get(ev).push(fn);
    }
    dispatchEvent(evObj) {
      const list = this.listeners.get(evObj?.type || evObj) || [];
      for (const fn of list) fn(evObj);
    }
    querySelector(sel) {
      if (sel.startsWith("#")) {
        const want = sel.slice(1);
        const dfs = (node) => {
          if (node.id === want) return node;
          for (const c of (node.children || [])) {
            const hit = dfs(c);
            if (hit) return hit;
          }
          return null;
        };
        return dfs(this);
      }
      return null;
    }
  }
  const mockDoc = {
    createElement: (tag) => new EditorMockNode(tag),
    createTextNode: (txt) => ({ tagName: "#TEXT", textContent: String(txt), children: [] }),
    body: new EditorMockNode("body")
  };
  globalThis.document = mockDoc;
  globalThis.window = { FLOCK_VIEWPORT: "desktop" };

  try {
    const container = new EditorMockNode("div");
    const busHandlers = new Map();
    const state = {};
    const bus = {
      on: (ev, fn) => {
        if (!busHandlers.has(ev)) busHandlers.set(ev, []);
        busHandlers.get(ev).push(fn);
      },
      emit: (ev, payload) => {
        for (const fn of (busHandlers.get(ev) || [])) fn(payload);
      },
      getState: (k) => state[k],
      setState: (k, v) => {
        state[k] = v;
        for (const fn of (busHandlers.get(`state:${k}`) || [])) fn(v);
      }
    };
    const client = {
      role: "admin",
      call: async (ep) => {
        if (ep === "cognition/engine/list") {
          return {
            status: "ok",
            result: {
              engines: [
                {
                  engine_id: "sample_eng",
                  name: "Sample Engine",
                  backend: "vllm",
                  model_name: "org/sample-model",
                  device_id: "0",
                  port: 8000,
                  max_model_len: 8192
                }
              ]
            }
          };
        }
        return {
          status: "ok",
          result: {
            models: [
              ".locks",
              "hub/org-a/model-one",
              "local-suite/model-v1.gguf",
              "local-suite/model-v2.gguf",
              "gpt-4o",
              "claude-sonnet-4-5",
              "gemini-2.5-flash"
            ]
          }
        };
      },
      unwrapResult: (r) => r?.result || r
    };

    const editor = createCognitiveEngineEditorModule({ client, bus });
    editor.mount(container);
    await new Promise((r) => setTimeout(r, 0));

    // Render an initial vLLM engine via state:activeCognitiveEngine
    bus.setState("activeCognitiveEngine", {
      engine_id: "sample_eng",
      name: "Sample",
      backend: "vllm",
      model_name: "org/sample-model",
      device_id: "0",
      port: 8000,
      max_model_len: 8192,
      gpu_memory_utilization: 0.9,
      quantization: "awq",
      kv_cache_dtype: "auto",
      image: "vllm/vllm-openai:latest",
      extra_args: [],
      profile_ids: ["sample_prof"]
    });

    const localSec = container.querySelector("#cee-local-section");
    const vllmSec = container.querySelector("#cee-vllm-section");
    const llamaSec = container.querySelector("#cee-llamacpp-section");
    const llamaAdv = container.querySelector("#cee-llama-advanced");
    const cloudSec = container.querySelector("#cee-cloud-section");
    const backendSel = container.querySelector("#cee-backend");
    const modelInp = container.querySelector("#cee-model");
    const imageInp = container.querySelector("#cee-image");
    const modelList = container.querySelector("#cee-model-list");
    const ggufPicker = container.querySelector("#cee-gguf-picker");
    const llamaReasoningSel = container.querySelector("#cee-llama-reasoning");

    assert.equal(ggufPicker, null, "Duplicate #cee-gguf-picker <select> must be removed");
    assert.ok(llamaAdv && llamaAdv.tagName === "DETAILS", "#cee-llama-advanced <details> element must exist");
    assert.equal(llamaAdv.open, false, "#cee-llama-advanced must start collapsed when no advanced flags are set");
    assert.ok(llamaSec.querySelector("#cee-llama-advanced") === llamaAdv, "#cee-llama-advanced must reside inside #cee-llamacpp-section");
    for (const primaryId of ["#cee-llama-ngl", "#cee-llama-fa", "#cee-llama-parallel", "#cee-llama-ot", "#cee-llama-jinja"]) {
      assert.ok(llamaSec.querySelector(primaryId), `${primaryId} must reside inside #cee-llamacpp-section`);
      assert.equal(llamaAdv.querySelector(primaryId), null, `${primaryId} must stay top-level outside #cee-llama-advanced`);
    }
    for (const secId of [
      "#cee-llama-load-mode",
      "#cee-llama-lazy-mode",
      "#cee-llama-spec-type",
      "#cee-llama-spec-nmax",
      "#cee-llama-reasoning-format",
      "#cee-llama-reasoning",
      "#cee-llama-alias",
    ]) {
      assert.ok(llamaAdv.querySelector(secId), `${secId} must reside inside #cee-llama-advanced`);
    }
    assert.ok(llamaSec.querySelector("#cee-llama-reasoning") === llamaReasoningSel, "#cee-llama-reasoning must reside inside #cee-llamacpp-section");

    assert.equal(localSec.style.display, "flex");
    assert.equal(vllmSec.style.display, "flex");
    assert.equal(llamaSec.style.display, "none");
    assert.equal(cloudSec.style.display, "none");
    assert.equal(modelInp.placeholder, "e.g. provider/model-identifier");
    assert.equal(imageInp.placeholder, "e.g. vllm/vllm-openai:latest");
    assert.equal(imageInp.value, "vllm/vllm-openai:latest");
    assert.deepEqual(
      modelList.children.map(o => o.value),
      ["hub/org-a/model-one"]
    );

    // Switch to llama_cpp: clears stale non-GGUF model_name and stale vLLM image
    backendSel.value = "llama_cpp";
    backendSel.dispatchEvent({ type: "change" });
    assert.equal(localSec.style.display, "flex");
    assert.equal(vllmSec.style.display, "none");
    assert.equal(llamaSec.style.display, "flex");
    assert.equal(cloudSec.style.display, "none");
    assert.equal(modelInp.value, "", "Switching to llama_cpp must clear non-GGUF model_name");
    assert.equal(modelInp.placeholder, "e.g. folder/model-00001-of-00002.gguf");
    assert.equal(imageInp.value, "", "Switching to llama_cpp must clear stale vLLM runtime image");
    assert.equal(imageInp.placeholder, "e.g. ghcr.io/ggml-org/llama.cpp:server-cuda");
    assert.deepEqual(
      modelList.children.map(o => o.value),
      ["local-suite/model-v1.gguf", "local-suite/model-v2.gguf"]
    );

    // Selecting pre-staged GGUF via single #cee-model input and setting llama_cpp image, then switching back to vllm clears both
    modelInp.value = "local-suite/model-v2.gguf";
    imageInp.value = "ghcr.io/ggml-org/llama.cpp:server-cuda";
    backendSel.value = "vllm";
    backendSel.dispatchEvent({ type: "change" });
    assert.equal(modelInp.value, "", "Switching away from llama_cpp must clear .gguf model_name");
    assert.equal(imageInp.value, "", "Switching to vllm must clear stale llama.cpp runtime image");
    assert.equal(imageInp.placeholder, "e.g. vllm/vllm-openai:latest");
    assert.deepEqual(
      modelList.children.map(o => o.value),
      ["hub/org-a/model-one"]
    );

    // Switch to openai_api
    modelInp.value = "local-suite/model-v2.gguf";
    backendSel.value = "openai_api";
    backendSel.dispatchEvent({ type: "change" });
    assert.equal(localSec.style.display, "none");
    assert.equal(vllmSec.style.display, "none");
    assert.equal(llamaSec.style.display, "none");
    assert.equal(cloudSec.style.display, "flex");
    assert.equal(modelInp.value, "", "Switching away from llama_cpp must clear .gguf model_name");
    assert.equal(modelInp.placeholder, "e.g. provider/model-identifier");
    assert.deepEqual(
      modelList.children.map(o => o.value),
      ["gpt-4o"]
    );
    // Free-text entry remains enabled on #cee-model even with filtered datalist
    modelInp.value = "custom-openai-compatible-model";
    assert.equal(modelInp.disabled, false);
    assert.equal(modelInp.value, "custom-openai-compatible-model");

    // Re-rendering a llama_cpp engine with an advanced flag populates and auto-opens #cee-llama-advanced
    bus.setState("activeCognitiveEngine", {
      engine_id: "sample_llama_adv",
      name: "Sample Llama Adv Engine",
      backend: "llama_cpp",
      model_name: "local-suite/model-v2.gguf",
      device_id: "0",
      port: 8000,
      max_model_len: 32768,
      kv_cache_dtype: "q8_0",
      image: "ghcr.io/ggml-org/llama.cpp:server-cuda",
      engine_args: {
        n_gpu_layers: 99,
        flash_attn: "on",
        jinja: true,
        reasoning: "auto"
      },
      extra_args: []
    });
    const llamaAdvOpen = container.querySelector("#cee-llama-advanced");
    assert.ok(llamaAdvOpen, "#cee-llama-advanced must render for llama_cpp engine");
    assert.equal(llamaAdvOpen.open, true, "#cee-llama-advanced must auto-open when any secondary flag is populated");
    assert.equal(container.querySelector("#cee-llama-reasoning").value, "auto");

    await new Promise((r) => setTimeout(r, 0));
    editor.unmount();

    // Slim Profile Editor renders #cpe-engine selector, read-only #cpe-engine-specs, and per-call fields only
    const profContainer = new EditorMockNode("div");
    const profEditor = createCognitiveProfileEditorModule({ client, bus });
    profEditor.mount(profContainer);
    await new Promise((r) => setTimeout(r, 0));
    bus.setState("activeCognitiveProfile", {
      profile_id: "sample_prof",
      name: "Sample Profile",
      engine_id: "sample_eng",
      backend: "vllm",
      model_name: "org/sample-model",
      max_model_len: 8192,
      device_id: "0",
      port: 8000,
      task: "text_to_text",
      temperature: 0.7,
      top_p: 0.95,
      max_tokens: 2048,
      timeout_sec: 180,
      reasoning_effort: ""
    });
    assert.ok(profContainer.querySelector("#cpe-engine"), "#cpe-engine selector must exist in slim Profile Editor");
    assert.ok(profContainer.querySelector("#cpe-engine-specs"), "#cpe-engine-specs read-only summary must exist");
    assert.ok(profContainer.querySelector("#cpe-edit-engine-btn"), "#cpe-edit-engine-btn must exist");
    assert.equal(profContainer.querySelector("#cpe-local-section"), null, "Hardware section must live in Engine Editor, not Profile Editor");
    const effortSel = profContainer.querySelector("#cpe-reasoning-effort");
    assert.ok(effortSel && effortSel.children.map(o => o.value).includes("xhigh"), "#cpe-reasoning-effort must include xhigh option");
    profEditor.unmount();
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
  }
});

test("Batch 1 (#95, #109): Portal destructive confirmations, WAN News/Legislation pagination UI, & ?v=1796500060", async () => {
  // 1. Uniform ?v=1796500060 across Portal HTML & JS + news/legislation WAN cache busters
  for (const fp of listPortalFiles()) {
    const src = fs.readFileSync(fp, "utf8");
    assert.ok(!src.includes("1796500021"), `Stale ?v=1796500021 reference in ${fp}`);
  }
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  assert.ok(idxHtml.includes("portal_boot.js?v=1796500060"), "index.html must load portal_boot.js?v=1796500060");

  // 2. Behavioral uiConfirm() check on Workpool delete (#wp-del-btn)
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevConfirmOverride = globalThis.__flockUiConfirmOverride;
  try {
    const bus = new EventBus();
    const deleteCalls = [];
    const sampleProfiles = [
      { profile_id: "default", name: "Default", backend: "vllm", task: "text_to_text", max_model_len: 8192 }
    ];
    const customPool = {
      pool_id: "custom_confirm_pool",
      title: "Custom Confirm Pool",
      description: "Test pool",
      strategy: "priority_fallback",
      members: ["default"],
      cooldown_sec: 60,
      enabled: true,
      referenced_by: []
    };

    const makeDelBtn = () => ({
      id: "wp-del-btn",
      listeners: new Map(),
      addEventListener(ev, fn) {
        if (!this.listeners.has(ev)) this.listeners.set(ev, []);
        this.listeners.get(ev).push(fn);
      },
      dispatch(ev) {
        for (const fn of (this.listeners.get(ev) || [])) return fn({ type: ev, stopPropagation() {} });
      }
    });
    let wpDelBtn = makeDelBtn();
    const fakeEl = (id) => ({
      id,
      value: "",
      checked: false,
      style: {},
      scrollTop: 0,
      addEventListener() {},
      querySelector() { return null; },
      querySelectorAll() { return []; }
    });
    const container = {
      scrollTop: 0,
      _html: "",
      get innerHTML() { return this._html; },
      set innerHTML(v) {
        this._html = String(v);
        wpDelBtn = makeDelBtn();
      },
      querySelector(sel) {
        if (sel === "#wp-del-btn") return wpDelBtn;
        if (sel === "#wp-editor-scroll") return fakeEl("wp-editor-scroll");
        if (sel === "#wp-ed-title") { const e = fakeEl("wp-ed-title"); e.value = customPool.title; return e; }
        if (sel === "#wp-ed-desc") { const e = fakeEl("wp-ed-desc"); e.value = customPool.description; return e; }
        if (sel === "#wp-ed-strategy") { const e = fakeEl("wp-ed-strategy"); e.value = customPool.strategy; return e; }
        if (sel === "#wp-ed-cooldown") { const e = fakeEl("wp-ed-cooldown"); e.value = "60"; return e; }
        if (sel === "#wp-ed-enabled") { const e = fakeEl("wp-ed-enabled"); e.checked = true; return e; }
        return null;
      },
      querySelectorAll() { return []; }
    };
    globalThis.document = {
      body: { appendChild() {} },
      getElementById() { return null; },
      createElement() { return fakeEl("tmp"); }
    };
    globalThis.window = { FLOCK_VIEWPORT: "desktop" };

    bus.setState("activeWorkpool", customPool);
    const editor = createWorkpoolEditorModule({
      client: {
        role: "admin",
        async call(ep, args) {
          if (ep === "cognition/profile/list") return { result: { profiles: sampleProfiles } };
          if (ep === "cognition/workpool/list") return { result: { workpools: [customPool], cooldowns: {} } };
          if (ep === "cognition/workpool/delete") {
            deleteCalls.push(args);
            return { result: { deleted: true } };
          }
          return { result: {} };
        }
      },
      bus
    });
    editor.mount(container);
    await new Promise(r => setTimeout(r, 15));

    const promptsSeen = [];
    globalThis.__flockUiConfirmOverride = (opts) => {
      promptsSeen.push(opts?.message || String(opts || ""));
      return false;
    };
    await wpDelBtn.dispatch("click");
    await new Promise(r => setTimeout(r, 10));
    assert.equal(promptsSeen.length, 1, "Workpool delete must prompt via uiConfirm()");
    assert.ok(promptsSeen[0].includes("custom_confirm_pool"), "Confirmation must name target workpool");
    assert.equal(deleteCalls.length, 0, "Canceling uiConfirm() must abort cognition/workpool/delete");

    globalThis.__flockUiConfirmOverride = (opts) => {
      promptsSeen.push(opts?.message || String(opts || ""));
      return true;
    };
    await wpDelBtn.dispatch("click");
    await new Promise(r => setTimeout(r, 10));
    assert.equal(promptsSeen.length, 2);
    assert.equal(deleteCalls.length, 1, "Accepting uiConfirm() must execute cognition/workpool/delete");
    assert.equal(deleteCalls[0].pool_id, "custom_confirm_pool");
    editor.unmount();
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
    if (prevConfirmOverride === undefined) delete globalThis.__flockUiConfirmOverride; else globalThis.__flockUiConfirmOverride = prevConfirmOverride;
  }

  // 3. Static verification of all 6 Q3 confirmation guards and exclusion of workspace tab close
  const wpSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_workpools.js"), "utf8");
  const grpASrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");
  const grpBSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  const grpCSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  const inspSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/wf_inspector_monitors.js"), "utf8");
  const wmSrc = fs.readFileSync(path.resolve("domains/portal/www/js/workspace_manager.js"), "utf8");

  assert.ok(/uiConfirm\([\s\S]{0,120}Delete cognitive workpool/.test(wpSrc), "cognition_workpools.js must uiConfirm before workpool delete");
  assert.ok(/uiConfirm\([\s\S]{0,120}Detach skill /.test(grpASrc), "group_a_rooms_files.js must uiConfirm before room/skill/detach");
  assert.ok(/uiConfirm\([\s\S]{0,120}Delete this episodic context anchor/.test(grpASrc), "group_a_rooms_files.js must uiConfirm before room/context/delete");
  assert.ok(/uiConfirm\([\s\S]{0,120}Remove linked device key /.test(grpCSrc), "group_c_identity_cognition.js must uiConfirm before removing device key");
  assert.ok(/uiConfirm\([\s\S]{0,120}Discard unsaved local draft changes/.test(grpBSrc), "group_b_workflows.js must uiConfirm on context-menu draft discard");
  assert.ok(/uiConfirm\([\s\S]{0,120}Delete step /.test(inspSrc), "wf_inspector_monitors.js must uiConfirm before workflow:delete_step");

  const wsCloseSection = wmSrc.slice(wmSrc.indexOf("ws-tab-close"), wmSrc.indexOf("ws-tab-close") + 500);
  assert.ok(!wsCloseSection.includes("confirm(") && !wsCloseSection.includes("uiConfirm("), "Workspace tab close must NOT prompt for confirmation");

  // 4. News WAN (?v=4) & Legislation WAN (?v=8) pure-DOM pagination verification
  for (const [domain, ver] of [["news", "v=4"], ["legislation", "v=8"]]) {
    const html = fs.readFileSync(path.resolve(`domains/${domain}/www/index.html`), "utf8");
    const css = fs.readFileSync(path.resolve(`domains/${domain}/www/styles.css`), "utf8");
    const js = fs.readFileSync(path.resolve(`domains/${domain}/www/app.js`), "utf8");
    assert.ok(html.includes(`/styles.css?${ver}`) && html.includes(`/app.js?${ver}`), `${domain} index.html must use ?${ver}`);
    assert.ok(html.includes('id="pagination-bar"') && html.includes('id="page-prev-btn"') && html.includes('id="page-next-btn"'), `${domain} index.html must render pagination controls`);
    assert.ok(css.includes(".pagination-bar"), `${domain} styles.css must style .pagination-bar`);
    assert.ok(js.includes("renderPagination") && js.includes("offset:") && js.includes("pagePrevBtn") && js.includes("pageNextBtn"), `${domain} app.js must wire state.offset pagination`);
    assert.ok(!js.includes("innerHTML"), `${domain} app.js must contain zero innerHTML`);
    assert.ok(!/\bon(click|change|input|submit)=/i.test(html + js), `${domain} WAN UI must contain zero inline handlers`);
  }
});

// Shared minimal real-tree DOM implementation for pure-DOM Markdown, modals & interactive tests
function makeBatch3RealDom() {
  class MockText {
    constructor(txt) { this.nodeType = 3; this._text = String(txt ?? ""); this.parentNode = null; }
    get textContent() { return this._text; }
    set textContent(v) { this._text = String(v ?? ""); }
  }
  class MockNode {
    constructor(tagName) {
      this.nodeType = tagName === "#fragment" ? 11 : 1;
      this.tagName = String(tagName || "div").toUpperCase();
      this.id = "";
      this.className = "";
      this.value = "";
      this.checked = false;
      this.disabled = false;
      this.readOnly = false;
      this.href = "";
      this.target = "";
      this.rel = "";
      this.type = "";
      this.title = "";
      this.style = {};
      this.dataset = {};
      this.attributes = new Map();
      this.childNodes = [];
      this.parentNode = null;
      this.listeners = new Map();
      this._innerHTML = "";
      this.scrollTop = 0;
      this.isConnected = true;
    }
    get parentElement() { return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null; }
    get children() { return this.childNodes.filter(c => c.nodeType === 1); }
    get firstElementChild() { return this.children[0] || null; }
    get textContent() {
      return this.childNodes.map(c => c.textContent).join("");
    }
    set textContent(v) {
      this.childNodes = v === "" || v === null || v === undefined ? [] : [new MockText(String(v))];
    }
    setAttribute(k, v) {
      const val = String(v);
      this.attributes.set(k, val);
      if (k === "id") this.id = val;
      if (k === "class") this.className = val;
      if (k.startsWith("data-")) {
        const dk = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[dk] = val;
      }
    }
    getAttribute(k) { return this.attributes.get(k) ?? null; }
    appendChild(child) {
      if (!child) return child;
      if (child.nodeType === 11) {
        for (const gc of [...child.childNodes]) this.appendChild(gc);
        return child;
      }
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    }
    append(...nodes) { for (const n of nodes) this.appendChild(n); }
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx >= 0) this.childNodes.splice(idx, 1);
      if (child) child.parentNode = null;
      return child;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    insertBefore(newNode, refNode) {
      if (!refNode) return this.appendChild(newNode);
      const idx = this.childNodes.indexOf(refNode);
      if (idx < 0) return this.appendChild(newNode);
      newNode.parentNode = this;
      this.childNodes.splice(idx, 0, newNode);
      return newNode;
    }
    replaceChildren(...nodes) {
      this.childNodes = [];
      for (const n of nodes) this.appendChild(n);
    }
    addEventListener(ev, fn) {
      if (!this.listeners.has(ev)) this.listeners.set(ev, []);
      this.listeners.get(ev).push(fn);
    }
    removeEventListener(ev, fn) {
      if (!this.listeners.has(ev)) return;
      this.listeners.set(ev, this.listeners.get(ev).filter(x => x !== fn));
    }
    async dispatchEvent(evObj) {
      const origTarget = evObj?.target || this;
      const ev = {
        ...evObj,
        target: origTarget,
        _stopped: false,
        preventDefault() {},
        stopPropagation() { this._stopped = true; }
      };
      let cur = this;
      while (cur && !ev._stopped) {
        for (const fn of (cur.listeners?.get(ev.type) || [])) {
          await fn(ev);
        }
        if (ev.bubbles === false) break;
        cur = cur.parentNode;
      }
    }
    _matchesOne(sel) {
      if (!sel) return false;
      const mAttr = sel.match(/^([^\[]+)?\[([^\]]+)\]$/);
      let base = sel;
      if (mAttr) {
        base = mAttr[1] || "";
        const [ak, avRaw] = mAttr[2].split("=");
        const val = avRaw ? avRaw.replace(/^['"]|['"]$/g, "") : null;
        const got = this.attributes.get(ak) ?? (ak.startsWith("data-") ? this.dataset[ak.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] : undefined);
        if (val !== null ? String(got) !== val : got === undefined) return false;
      }
      if (!base) return true;
      if (base.startsWith("#")) return this.id === base.slice(1);
      if (base.startsWith(".")) return (` ${this.className} `).includes(` ${base.slice(1)} `);
      if (base.includes(".")) {
        const [tag, ...clss] = base.split(".");
        if (tag && this.tagName !== tag.toUpperCase()) return false;
        return clss.every(c => (` ${this.className} `).includes(` ${c} `));
      }
      return this.tagName === base.toUpperCase();
    }
    closest(sel) {
      let cur = this;
      while (cur && cur.nodeType === 1) {
        if (cur._matchesOne(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
    querySelectorAll(sel) {
      const out = [];
      const walk = (n) => {
        for (const ch of n.children) {
          if (ch._matchesOne(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    get innerHTML() {
      if (this.childNodes.length) {
        return this.childNodes.map(c => c.nodeType === 3 ? c.textContent : `<${c.tagName.toLowerCase()} class="${c.className}">${c.innerHTML}</${c.tagName.toLowerCase()}>`).join("");
      }
      return this._innerHTML;
    }
    set innerHTML(html) {
      this._innerHTML = String(html || "");
      this.childNodes = [];
      const stack = [this];
      const tokenRe = /<(\/?)([a-zA-Z0-9-]+)([^>]*?)(\/?)>|([^<]+)/g;
      const voids = new Set(["input", "br", "hr", "img", "meta", "link"]);
      let m;
      while ((m = tokenRe.exec(this._innerHTML)) !== null) {
        if (m[5] !== undefined) {
          const top = stack[stack.length - 1];
          top.childNodes.push(Object.assign(new MockText(m[5]), { parentNode: top }));
        } else if (m[1] === "/") {
          const tag = m[2].toUpperCase();
          while (stack.length > 1 && stack[stack.length - 1].tagName !== tag) stack.pop();
          if (stack.length > 1) stack.pop();
        } else {
          const tagLow = m[2].toLowerCase();
          const el = new MockNode(tagLow);
          const attrRe = /([a-zA-Z0-9_-]+)(?:\s*=\s*"([^"]*)"|\s*=\s*'([^']*)')?/g;
          let am;
          while ((am = attrRe.exec(m[3] || "")) !== null) {
            if (!am[1]) continue;
            const ak = am[1];
            const av = am[2] !== undefined ? am[2] : (am[3] !== undefined ? am[3] : "");
            if (ak === "checked") el.checked = true;
            else if (ak === "disabled") el.disabled = true;
            else if (ak === "value") el.value = av;
            else if (ak === "selected" && stack[stack.length - 1]?.tagName === "SELECT") {
              stack[stack.length - 1].value = el.value;
            }
            el.setAttribute(ak, av);
          }
          const top = stack[stack.length - 1];
          el.parentNode = top;
          top.childNodes.push(el);
          if (!m[4] && !voids.has(tagLow)) stack.push(el);
        }
      }
      const fixInputs = (n) => {
        for (const ch of n.children) {
          if (ch.tagName === "TEXTAREA") ch.value = ch.textContent;
          if (ch.tagName === "SELECT") {
            const selOpt = ch.children.find(o => o.attributes.has("selected"));
            if (selOpt) ch.value = selOpt.value;
            else if (ch.children[0]) ch.value = ch.children[0].value;
          }
          fixInputs(ch);
        }
      };
      fixInputs(this);
    }
  }
  const body = new MockNode("body");
  const doc = {
    body,
    activeElement: null,
    createElement: (t) => new MockNode(t),
    createDocumentFragment: () => new MockNode("#fragment"),
    createTextNode: (t) => new MockText(t),
    getElementById: (id) => body.querySelector(`#${id}`),
    addEventListener() {},
    removeEventListener() {},
    hasFocus: () => false,
    visibilityState: "hidden"
  };
  return { doc, MockNode };
}

test("Batch 3 (#103, #105, #96, #106, #115, #114): Zero popups, Pure-DOM Chrome/Markdown, Rooms/Presence, & Class Explorer Bulk", async () => {
  // 1. Static guard: zero native alert/confirm/prompt across ALL domains/*/www/**/*.{js,html}
  const domainsDir = path.resolve("domains");
  const walkWebFiles = (dir) => {
    const results = [];
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, ent.name);
      if (ent.isDirectory()) results.push(...walkWebFiles(full));
      else if (/\.(js|html)$/i.test(ent.name)) results.push(full);
    }
    return results;
  };
  for (const fp of walkWebFiles(domainsDir)) {
    const rel = path.relative(process.cwd(), fp);
    const raw = fs.readFileSync(fp, "utf8");
    const noComments = fp.endsWith(".js")
      ? raw.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "")
      : raw.replace(/<!--[\s\S]*?-->/g, "");
    const m = noComments.match(/\b(?:window\.)?(alert|confirm|prompt)\s*\(/);
    assert.equal(m, null, `Native ${m?.[0]} remains in ${rel}`);
  }
  const uiChromeSrc = fs.readFileSync(path.resolve("domains/portal/www/js/ui_chrome.js"), "utf8");
  const enginesSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/cognition_engines.js"), "utf8")
    .replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  assert.ok(!uiChromeSrc.includes("innerHTML") && !uiChromeSrc.includes("outerHTML"), "ui_chrome.js must contain zero innerHTML/outerHTML");
  assert.ok(!enginesSrc.includes("innerHTML") && !enginesSrc.includes("outerHTML"), "cognition_engines.js must contain zero innerHTML/outerHTML");

  // Helper: minimal real-tree DOM implementation for pure-DOM Markdown, modals & interactive tests
  function makeRealDom() { return makeBatch3RealDom(); }

  // 2. Pure-DOM Chat Markdown Renderer (#114) + XSS & Mention Verification
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevStorage = globalThis.localStorage;
  const prevConfirmOverride = globalThis.__flockUiConfirmOverride;
  const { doc } = makeRealDom();
  globalThis.document = doc;
  globalThis.window = { addEventListener() {}, removeEventListener() {}, location: { protocol: "http:", host: "127.0.0.1:18080" } };
  const storeMap = new Map();
  globalThis.localStorage = {
    getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
    setItem: (k, v) => storeMap.set(k, String(v)),
    removeItem: (k) => storeMap.delete(k)
  };
  try {
    let copiedText = "";
    const host = doc.createElement("div");
    const sampleMd = [
      "## Summary",
      "- Hello **bold**, *italic*, ~~old~~, and `const x = $1`",
      "> Quoted note with @here and @all and <script>alert(1)</script><img src=x onerror=alert(2)>",
      "[Safe Docs](https://example.com/docs) and [Bad Link](javascript:alert(1))",
      "```sql",
      "SELECT $1::text FROM rooms;",
      "```"
    ].join("\n");
    const frag = renderChatMarkdownToFragment(sampleMd, {
      currentPrincipalId: "ident_alice",
      currentDisplayName: "Alice",
      roomType: "public",
      roomMentions: ["here"],
      onCopy: (txt) => { copiedText = txt; }
    });
    host.appendChild(frag);
    assert.ok(host.querySelector(".chat-md-h2"), "Must render Markdown heading");
    assert.ok(host.querySelector(".chat-md-list"), "Must render Markdown list");
    assert.ok(host.querySelector(".chat-md-quote"), "Must render blockquote");
    assert.ok(host.querySelector("strong") && host.querySelector("em") && host.querySelector("del"));
    const links = host.querySelectorAll(".chat-md-link");
    assert.equal(links.length, 1, "javascript: URL must NOT produce an <a> link");
    assert.equal(links[0].href, "https://example.com/docs");
    assert.equal(links[0].rel, "noopener noreferrer");
    assert.equal(host.querySelectorAll("script").length, 0, "Zero script elements created from XSS input");
    assert.equal(host.querySelectorAll("img").length, 0, "Zero img elements created from XSS input");
    assert.ok(host.textContent.includes("<script>alert(1)</script>"), "Raw script markup escaped as literal text");

    // Mention gating: @here active (in roomMentions), @all plain text (NOT in roomMentions)
    const broadcastPills = host.querySelectorAll(".chat-mention-broadcast");
    assert.deepEqual(broadcastPills.map(p => p.textContent), ["@here"]);

    // Fenced code copy button works
    const copyBtn = host.querySelector(".chat-code-copy-btn");
    assert.ok(copyBtn, "Must render .chat-code-copy-btn inside fenced code block");
    await copyBtn.dispatchEvent({ type: "click" });
    assert.equal(copiedText, "SELECT $1::text FROM rooms;");

    // 3. Rooms List (#103, #96) + Browse/Join Modal + Leave + WS dedup/eviction
    const rpcCalls = [];
    let currentJoinedRooms = [
      { room_id: "sanctuary_a1", name: "My Sanctuary", type: "sanctuary", owner_principal_id: "ident_alice" },
      { room_id: "room_general", name: "General Lounge", type: "public", owner_principal_id: "principal_operator" },
      { room_id: "room_dev", name: "Dev Room", type: "public", owner_principal_id: "principal_operator" }
    ];
    const roomsClient = {
      principalId: "ident_alice",
      displayName: "Alice",
      role: "member",
      async call(route, params) {
        rpcCalls.push([route, params]);
        if (route === "room/public/list") {
          return { status: "ok", result: { rooms: currentJoinedRooms, default_room_id: "room_general", identities: [] } };
        }
        if (route === "room/public/discover") {
          return {
            status: "ok",
            result: {
              rooms: [
                ...currentJoinedRooms.map(r => ({ ...r, is_joined: true, member_count: 2 })),
                { room_id: "room_new", name: "New Topics", type: "public", is_joined: false, member_count: 4 }
              ]
            }
          };
        }
        if (route === "room/public/join") {
          const joined = { room_id: params.room_id, name: "New Topics", type: "public" };
          currentJoinedRooms.push(joined);
          return { status: "ok", result: { joined: true, room_id: params.room_id } };
        }
        if (route === "room/public/leave") {
          currentJoinedRooms = currentJoinedRooms.filter(r => r.room_id !== params.room_id);
          return { status: "ok", result: { left: true, room_id: params.room_id } };
        }
        return { status: "ok", result: {} };
      },
      unwrapResult: (r) => r?.result
    };
    const bus = new EventBus();
    const roomsEl = doc.createElement("div");
    doc.body.appendChild(roomsEl);
    const roomsMod = createRoomsListModule({ client: roomsClient, bus });
    roomsMod.mount(roomsEl);
    await new Promise(r => setTimeout(r, 20));
    assert.ok(roomsEl.innerHTML.includes("JOINED ROOMS"));
    // #96 priority picks default_room_id ('room_general') over sanctuary when no cache exists
    assert.equal(bus.getState("activeRoomId"), "room_general", "#96 priority must pick default_room_id");
    // Leave button exists ONLY on non-Sanctuary rooms
    const leaveBtns = roomsEl.querySelectorAll(".room-leave-btn");
    assert.equal(leaveBtns.length, 2, "Sanctuary row must NOT have Leave button");

    // Leave General Lounge with uiConfirm
    globalThis.__flockUiConfirmOverride = () => true;
    const genLeaveBtn = leaveBtns.find(b => b.dataset.roomId === "room_general");
    assert.ok(genLeaveBtn, "General Lounge Leave button must exist");
    await genLeaveBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    assert.ok(rpcCalls.some(([r, p]) => r === "room/public/leave" && p.room_id === "room_general"));

    // Browse & Join modal
    await roomsEl.querySelector("#mod-browse-rooms-btn").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    const browseModal = doc.getElementById("rooms-browse-modal");
    assert.ok(browseModal, "Browse & Join modal must open");
    const joinBtn = browseModal.querySelectorAll("button").find(b => b.textContent === "Join");
    assert.ok(joinBtn, "Unjoined discoverable room must render Join button");
    await joinBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    assert.ok(rpcCalls.some(([r, p]) => r === "room/public/join" && p.room_id === "room_new"));
    assert.equal(bus.getState("activeRoomId"), "room_new");

    // WS deduplication, unjoined room unread suppression, & ROOM_DELETED clearing activeRoom
    const r1 = dispatchPortalWsEvent({ type: "ROOM_MESSAGE", room_id: "room_unjoined_xyz", message_id: "m_unjoin", author_principal_id: "other", content: "hi" }, bus, roomsClient);
    assert.equal(r1.ignored_unjoined, true);
    const d1 = dispatchPortalWsEvent({ type: "ROOM_MESSAGE", room_id: "room_new", message_id: "m_dup_1", author_principal_id: "other", content: "ping @here" }, bus, roomsClient);
    assert.equal(d1.duplicate, undefined);
    const d2 = dispatchPortalWsEvent({ type: "ROOM_MESSAGE", room_id: "room_new", message_id: "m_dup_1", author_principal_id: "other", content: "ping @here" }, bus, roomsClient);
    assert.equal(d2.duplicate, true, "Duplicate WS message_id must be suppressed");
    assert.equal(bus.getState("unreadRooms")?.room_new?.count, 1, "Unread count incremented once on duplicate WS frame");
    dispatchPortalWsEvent({ type: "ROOM_DELETED", room_id: "room_new", room_name: "New Topics" }, bus, roomsClient);
    assert.equal(bus.getState("activeRoomId"), null, "ROOM_DELETED must clear activeRoomId when deleting current room");
    roomsMod.unmount();

    // 4. Room Moderation Danger Zone (#105): locked disables, sanctuary owner-only, non-sanctuary owner/admin
    for (const scenario of [
      { room: { room_id: "r_lock", name: "Locked", type: "public", owner_principal_id: "ident_alice", is_locked: true }, role: "member", pid: "ident_alice", expectDisabled: true, expectVisible: true },
      { room: { room_id: "s_other", name: "Other Sanc", type: "sanctuary", owner_principal_id: "ident_alice", is_locked: false }, role: "admin", pid: "principal_operator", expectDisabled: false, expectVisible: false },
      { room: { room_id: "r_pub", name: "Pub", type: "public", owner_principal_id: "ident_alice", is_locked: false }, role: "admin", pid: "principal_operator", expectDisabled: false, expectVisible: true }
    ]) {
      const modBus = new EventBus();
      modBus.setState("activeRoomId", scenario.room.room_id);
      let delInvoked = 0;
      const modContainer = doc.createElement("div");
      const modInst = createRoomModerationModule({
        bus: modBus,
        client: {
          principalId: scenario.pid,
          role: scenario.role,
          async call(route) {
            if (route === "room/moderation/get_state") return { status: "ok", result: { room: scenario.room, room_skills: [], global_skills: [], identities: [], recent_authors: [] } };
            if (route === "room/public/delete") { delInvoked++; return { status: "ok", result: { ok: true, deleted: true } }; }
            return { status: "ok", result: {} };
          },
          unwrapResult: (r) => r?.result
        }
      });
      modInst.mount(modContainer);
      await new Promise(r => setTimeout(r, 15));
      const dz = modContainer.querySelector("#rm-danger-zone");
      if (!scenario.expectVisible) {
        assert.equal(dz, null, "Non-owner admin must NOT see Danger Zone on another user's sanctuary");
      } else {
        const delBtn = modContainer.querySelector("#rm-delete-room-btn");
        assert.ok(delBtn, "Danger Zone delete button must render");
        assert.equal(Boolean(delBtn.disabled), scenario.expectDisabled);
        if (!scenario.expectDisabled) {
          globalThis.__flockUiConfirmOverride = () => true;
          await delBtn.dispatchEvent({ type: "click" });
          await new Promise(r => setTimeout(r, 15));
          assert.equal(delInvoked, 1, "Confirming Danger Zone must call room/public/delete");
        }
      }
      modInst.unmount();
    }

    // 5. Class Explorer (#115 + By-Kind Prefix Filter + Recursive Multi-Domain Bulk Edit)
    const cxCalls = [];
    const sampleClasses = [
      { node_id: "inst", class_path: "inst_main", kind: "instance", domain: "system", title: "Instance", enabled: true },
      { node_id: "dom_news", class_path: "news", parent_class_path: "inst_main", kind: "domain", domain: "news", title: "News", enabled: true },
      { node_id: "cls_digest", class_path: "news.digest", parent_class_path: "news", kind: "class", domain: "news", title: "Digest", enabled: true },
      { node_id: "set_news_lim", class_path: "news.digest.max_items", parent_class_path: "news.digest", kind: "setting", domain: "news", title: "Max Items", enabled: true, data: { value_type: "integer", value: 10 } },
      { node_id: "dom_leg", class_path: "leg", parent_class_path: "inst_main", kind: "domain", domain: "legislation", title: "Legislation", enabled: true },
      { node_id: "set_leg_lim", class_path: "leg.max_alerts", parent_class_path: "leg", kind: "setting", domain: "legislation", title: "Max Alerts", enabled: true, data: { value_type: "integer", value: 5 } }
    ];
    const cxClient = {
      role: "admin",
      principalId: "principal_operator",
      async call(route, params) {
        cxCalls.push([route, params]);
        if (route === "system/class/explore") {
          return { status: "ok", result: { instance: "inst_main", classes: sampleClasses, edges: [] } };
        }
        if (route === "system/database/schema") {
          return {
            status: "ok",
            result: {
              virtual_schemas: [{ kind: "setting", sub_domain: "", node_count: 2, fields: [] }],
              columns: []
            }
          };
        }
        if (route === "system/settings/list") {
          const all = [
            { class_path: "news.digest.max_items", parent_class_path: "news.digest", domain: "news", title: "Max Items", value_type: "integer", value: 10, is_locked: false },
            { class_path: "leg.max_alerts", parent_class_path: "leg", domain: "legislation", title: "Max Alerts", value_type: "integer", value: 5, is_locked: false }
          ];
          return { status: "ok", result: { settings: all.filter(s => s.domain === params.domain) } };
        }
        if (route === "system/settings/bulk_update") {
          return { status: "ok", result: { updated: params.updates.length } };
        }
        return { status: "ok", result: {} };
      },
      unwrapResult: (r) => r?.result
    };
    const cxBus = new EventBus();
    const cxRoot = doc.createElement("div");
    doc.body.appendChild(cxRoot);
    const cxMod = createClassExplorerModule({ client: cxClient, bus: cxBus });
    cxMod.mount(cxRoot);
    await new Promise(r => setTimeout(r, 25));

    // Switch to By Kind & Schema -> filter & click Bulk Edit (N) across multiple domains
    await cxRoot.querySelectorAll(".cx-mode").find(b => b.dataset.mode === "kind").dispatchEvent({ type: "click" });
    const bulkKindBtn = cxRoot.querySelector(".cx-kind-bulk-btn");
    assert.ok(bulkKindBtn && bulkKindBtn.textContent.includes("Edit Settings (2)"), "By Kind setting header must show Edit Settings (N)");
    await bulkKindBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 25));

    assert.ok(cxRoot.querySelector(".cx-bulk-sticky-bar"), "Bulk Settings must render sticky filter/save bar");
    assert.ok(cxRoot.querySelectorAll(".cx-bulk-group-hdr").length >= 2, "Bulk Settings must group rows by parent_class_path");
    const inputs = cxRoot.querySelectorAll(".cx-bulk-inp");
    const newsInp = inputs.find(i => i.dataset.cp === "news.digest.max_items");
    const legInp = inputs.find(i => i.dataset.cp === "leg.max_alerts");
    assert.ok(newsInp && legInp);
    newsInp.value = "25";
    await newsInp.dispatchEvent({ type: "input" });
    legInp.value = "12";
    await legInp.dispatchEvent({ type: "input" });

    // #115 Filter hides leg.max_alerts row in UI, yet saving still includes BOTH modified settings grouped by domain!
    const bulkSearch = cxRoot.querySelector("#cx-bulk-search");
    bulkSearch.value = "max_items";
    await bulkSearch.dispatchEvent({ type: "input" });
    const legRow = cxRoot.querySelectorAll(".cx-bulk-row").find(r => r.dataset.cp === "leg.max_alerts");
    assert.equal(legRow.style.display, "none", "Filter must hide non-matching row without unmounting control");

    await cxRoot.querySelector("#cx-bulk-save").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 25));
    const bulkUpdateCalls = cxCalls.filter(([r]) => r === "system/settings/bulk_update");
    assert.equal(bulkUpdateCalls.length, 2, "Multi-domain Bulk Edit must issue grouped bulk_update calls per domain even when one modified row is hidden by filter");
    cxMod.unmount();
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
    if (prevStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = prevStorage;
    if (prevConfirmOverride === undefined) delete globalThis.__flockUiConfirmOverride; else globalThis.__flockUiConfirmOverride = prevConfirmOverride;
  }
});

test("Batch 3.1: Room switch stale async race guards + Pure-DOM GFM Markdown pipe tables", async () => {
  const defer = () => {
    let resolve, reject;
    const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
    return { promise, resolve, reject };
  };

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevStorage = globalThis.localStorage;
  const { doc } = makeBatch3RealDom();
  globalThis.document = doc;
  globalThis.window = { addEventListener() {}, removeEventListener() {}, location: { protocol: "http:", host: "127.0.0.1:18085" } };
  const storeMap = new Map();
  globalThis.localStorage = {
    getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
    setItem: (k, v) => storeMap.set(k, String(v)),
    removeItem: (k) => storeMap.delete(k)
  };

  try {
    // 1. ui.room.moderation ignores out-of-order delayed response on rapid room switch
    const modBus = new EventBus();
    const pendingMod = new Map();
    modBus.setState("activeRoomId", "room_alpha");
    const modEl = doc.createElement("div");
    doc.body.appendChild(modEl);
    const modInst = createRoomModerationModule({
      bus: modBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        call(route, params) {
          if (route === "room/moderation/get_state") {
            const d = defer();
            pendingMod.set(params.room_id, d);
            return d.promise;
          }
          return Promise.resolve({ status: "ok", result: {} });
        },
        unwrapResult: (r) => r?.result
      }
    });
    modInst.mount(modEl);
    await new Promise(r => setTimeout(r, 10));
    assert.ok(modEl.textContent.includes("Loading room controls..."), "Must show loading state before room_alpha resolves");

    // Rapidly switch to room_beta while room_alpha is still in flight
    modBus.setState("activeRoomId", "room_beta");
    await new Promise(r => setTimeout(r, 10));
    pendingMod.get("room_beta").resolve({
      status: "ok",
      result: { room: { room_id: "room_beta", name: "Beta Room", type: "public", owner_principal_id: "principal_operator", is_locked: false }, room_skills: [], global_skills: [], identities: [], recent_authors: [] }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(modEl.textContent.includes("Beta Room"), "Moderation panel must render room_beta");

    // Now resolve stale room_alpha late -> must be discarded!
    pendingMod.get("room_alpha").resolve({
      status: "ok",
      result: { room: { room_id: "room_alpha", name: "Alpha Room", type: "public", owner_principal_id: "principal_operator", is_locked: false }, room_skills: [], global_skills: [], identities: [], recent_authors: [] }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(modEl.textContent.includes("Beta Room") && !modEl.textContent.includes("Alpha Room"), "Stale room_alpha moderation response must NOT overwrite room_beta");

    // Switching again before new fetch resolves must immediately clear stale Beta Room text & show loading
    modBus.setState("activeRoomId", "room_gamma");
    await new Promise(r => setTimeout(r, 5));
    assert.ok(!modEl.textContent.includes("Beta Room") && modEl.textContent.includes("Loading room controls..."), "Room switch must immediately clear previous room moderation UI");
    pendingMod.get("room_gamma").resolve({
      status: "ok",
      result: { room: { room_id: "room_gamma", name: "Gamma Room", type: "public", owner_principal_id: "principal_operator", is_locked: false }, room_skills: [], global_skills: [], identities: [], recent_authors: [] }
    });
    await new Promise(r => setTimeout(r, 10));
    modInst.unmount();

    // 2. ui.room.artifacts ignores out-of-order delayed list response on rapid room switch
    const artBus = new EventBus();
    const pendingArt = new Map();
    artBus.setState("activeRoomId", "room_a1");
    const artEl = doc.createElement("div");
    doc.body.appendChild(artEl);
    const artInst = createRoomArtifactsModule({
      bus: artBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        call(route, params) {
          if (route === "room/artifact/list") {
            const d = defer();
            pendingArt.set(params.room_id, d);
            return d.promise;
          }
          return Promise.resolve({ status: "ok", result: {} });
        },
        unwrapResult: (r) => r?.result
      }
    });
    artInst.mount(artEl);
    await new Promise(r => setTimeout(r, 10));
    artBus.setState("activeRoomId", "room_b1");
    await new Promise(r => setTimeout(r, 10));
    pendingArt.get("room_b1").resolve({
      status: "ok",
      result: { room_artifacts: [{ artifact_id: "art_b", owner_type: "room", owner_id: "room_b1", class_path: "art.b", name: "Beta Spec Doc", artifact_kind: "text", metadata: {} }], personal_artifacts: [] }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(artEl.textContent.includes("Beta Spec Doc"), "Artifacts panel must render room_b1 item");
    pendingArt.get("room_a1").resolve({
      status: "ok",
      result: { room_artifacts: [{ artifact_id: "art_a", owner_type: "room", owner_id: "room_a1", class_path: "art.a", name: "Stale Alpha Doc", artifact_kind: "text", metadata: {} }], personal_artifacts: [] }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(artEl.textContent.includes("Beta Spec Doc") && !artEl.textContent.includes("Stale Alpha Doc"), "Stale room_a1 artifact list must be ignored");
    artInst.unmount();

    // 3. ui.room.anchors ignores out-of-order delayed context list response on rapid room switch
    const ancBus = new EventBus();
    const pendingAnc = new Map();
    ancBus.setState("activeRoomId", "room_anc_a");
    const ancEl = doc.createElement("div");
    doc.body.appendChild(ancEl);
    const ancInst = createContextAnchorsModule({
      bus: ancBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        call(route, params) {
          if (route === "room/context/list") {
            const d = defer();
            pendingAnc.set(params.room_id, d);
            return d.promise;
          }
          return Promise.resolve({ status: "ok", result: {} });
        },
        unwrapResult: (r) => r?.result
      }
    });
    ancInst.mount(ancEl);
    await new Promise(r => setTimeout(r, 10));
    ancBus.setState("activeRoomId", "room_anc_b");
    await new Promise(r => setTimeout(r, 10));
    pendingAnc.get("room_anc_b").resolve({
      status: "ok",
      result: { anchors: [{ id: "n_b", anchor_id: "n_b", class_path: "room.ctx.b", title: "Beta Context Anchor", summary: "Beta Context Anchor", saliency: 0.9, anchor_type: "decision", data: { summary: "Beta Context Anchor", strategy: "pin" } }] }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(ancEl.textContent.includes("Beta Context Anchor"), "Anchors panel must render room_anc_b item");
    pendingAnc.get("room_anc_a").resolve({
      status: "ok",
      result: { anchors: [{ id: "n_a", anchor_id: "n_a", class_path: "room.ctx.a", title: "Stale Alpha Anchor", summary: "Stale Alpha Anchor", saliency: 0.8, anchor_type: "decision", data: { summary: "Stale Alpha Anchor", strategy: "pin" } }] }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(ancEl.textContent.includes("Beta Context Anchor") && !ancEl.textContent.includes("Stale Alpha Anchor"), "Stale room_anc_a context list must be ignored");
    ancInst.unmount();

    // 4. core_rooms_admin.createRoomsListModule.refreshRooms ignores stale list responses & preserves user click
    const rBus = new EventBus();
    const rEl = doc.createElement("div");
    doc.body.appendChild(rEl);
    let listCallCount = 0;
    const listDefers = [];
    const rMod = createRoomsListModule({
      bus: rBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        async call(route, params) {
          if (route === "room/public/list") {
            listCallCount++;
            if (listCallCount === 1) {
              return {
                status: "ok",
                result: {
                  rooms: [
                    { room_id: "room_one", name: "Room One", type: "public", joined: true },
                    { room_id: "room_two", name: "Room Two", type: "public", joined: true }
                  ]
                }
              };
            }
            const d = defer();
            listDefers.push(d);
            return d.promise;
          }
          if (route === "room/public/discover") return { status: "ok", result: { rooms: [] } };
          return { status: "ok", result: {} };
        },
        unwrapResult: (r) => r?.result
      }
    });
    rMod.mount(rEl);
    await new Promise(r => setTimeout(r, 20));
    assert.equal(rBus.getState("activeRoomId"), "room_one", "Initial load selects first room");

    // Start overlapping refresh #1 (stale), then user clicks Room Two, then start refresh #2 (fresh)
    rBus.emit("identity:self:updated", {});
    await new Promise(r => setTimeout(r, 5));
    const roomTwoBtn = rEl.querySelectorAll(".room-btn").find(n => n.dataset.roomId === "room_two");
    assert.ok(roomTwoBtn, "Room Two button must render");
    await roomTwoBtn.dispatchEvent({ type: "click" });
    assert.equal(rBus.getState("activeRoomId"), "room_two");

    rBus.emit("identity:self:updated", {});
    await new Promise(r => setTimeout(r, 5));
    assert.equal(listDefers.length, 2, "Two overlapping refresh calls expected");

    // Fresh response (#2) resolves first
    listDefers[1].resolve({
      status: "ok",
      result: {
        rooms: [
          { room_id: "room_one", name: "Room One", type: "public", joined: true },
          { room_id: "room_two", name: "Room Two", type: "public", joined: true },
          { room_id: "room_three", name: "Room Three Fresh", type: "public", joined: true }
        ]
      }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.equal(rBus.getState("activeRoomId"), "room_two", "User selection room_two must be preserved");
    assert.ok(rEl.textContent.includes("Room Three Fresh"));

    // Obsolete response (#1) resolves last with stale room -> must NOT revert list or activeRoomId!
    listDefers[0].resolve({
      status: "ok",
      result: {
        rooms: [
          { room_id: "room_one", name: "Room One", type: "public", joined: true },
          { room_id: "room_stale", name: "Zombie Stale Room", type: "public", joined: true }
        ]
      }
    });
    await new Promise(r => setTimeout(r, 15));
    assert.equal(rBus.getState("activeRoomId"), "room_two", "Stale refresh response must NOT override user-selected room_two");
    assert.ok(!rEl.textContent.includes("Zombie Stale Room") && rEl.textContent.includes("Room Three Fresh"), "Stale refresh response must NOT clobber newer room list");
    rMod.unmount();

    // 5. Pure-DOM GFM Markdown pipe tables (#114 polish): alignment, escaped/code pipes, XSS safety
    const mdHost = doc.createElement("div");
    const mdTableInput = [
      "Summary before table:",
      "| Feature | Status | Score | Notes |",
      "| :--- | :---: | ---: | --- |",
      "| **Tables** | `pass | ok` | 100 | Escaped a \\| b [link](https://example.com) |",
      "| <img src=x onerror=alert(1)> | [bad](javascript:alert(1)) | <script>alert(1)</script> | plain |"
    ].join("\n");
    mdHost.appendChild(renderChatMarkdownToFragment(mdTableInput));

    const wrap = mdHost.querySelector("div.md-table-wrap");
    assert.ok(wrap, "Pipe table must render inside .md-table-wrap container");
    const table = wrap.querySelector("table.md-table");
    assert.ok(table, "Must render <table class='md-table'>");
    const thead = table.querySelector("thead");
    assert.ok(thead, "Must render <thead>");
    const ths = thead.querySelectorAll("th");
    assert.equal(ths.length, 4, "Header must render 4 <th> cells");
    assert.ok(ths[0].className.includes("md-align-left"), "Left-aligned column class");
    assert.ok(ths[1].className.includes("md-align-center"), "Center-aligned column class");
    assert.ok(ths[2].className.includes("md-align-right"), "Right-aligned column class");
    assert.equal(ths[3].className, "", "Default alignment has no align class");

    const tbody = table.querySelector("tbody");
    assert.ok(tbody, "Must render <tbody>");
    const rows = tbody.querySelectorAll("tr");
    assert.equal(rows.length, 2, "Must render 2 body rows");
    const r0Cells = rows[0].querySelectorAll("td");
    assert.equal(r0Cells.length, 4);
    assert.equal(r0Cells[0].querySelector("strong")?.textContent, "Tables");
    assert.equal(r0Cells[1].querySelector("code.chat-inline-code")?.textContent, "pass | ok", "Code span with pipe inside cell must render intact without splitting");
    assert.ok(r0Cells[3].textContent.includes("Escaped a | b"), "Escaped pipe must render inside cell without splitting");
    const safeCellLink = r0Cells[3].querySelector("a.chat-md-link");
    assert.equal(safeCellLink?.href, "https://example.com/");

    // XSS payloads in table cells remain harmless plain text & blocked links
    assert.equal(table.querySelectorAll("script").length, 0, "Zero <script> elements in table");
    assert.equal(table.querySelectorAll("img").length, 0, "Zero <img> elements in table");
    assert.ok(rows[1].querySelectorAll("a").every(a => !String(a.href || "").startsWith("javascript:")), "javascript: links must be blocked in table cells");
    assert.ok(rows[1].textContent.includes("<script>alert(1)</script>"), "Escaped script tag renders visibly as plain text");
    assert.ok(mdHost.querySelector(".chat-md-p")?.textContent.includes("Summary before table:"), "Preceding paragraph terminates cleanly before table");
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
    if (prevStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = prevStorage;
  }
});


test("Batch 4: Pure-DOM Holistic Mode Editor, Workpool least_busy + In-Flight, Hover Message Toolbar & Persistent Room Controls Header", async () => {
  const bootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/portal_boot.js"), "utf8");
  const indexHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  const cxSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/class_explorer.js"), "utf8");
  const coreSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/core_rooms_admin.js"), "utf8");
  const grpASrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");

  // 1. Static CSP & Pure-DOM checks for Batch 4 additions
  assert.ok(!/\.innerHTML\s*=/.test(bootSrc), "portal_boot.js must have zero .innerHTML assignments (pure-DOM popover)");
  assert.ok(bootSrc.includes("SYSTEM_MODE_RECONCILED"), "portal_boot.js must listen for SYSTEM_MODE_RECONCILED");
  assert.ok(
    !cxSrc.slice(
      cxSrc.indexOf("export function mountHolisticModeEditor"),
      cxSrc.indexOf("const KIND_PLURALS", cxSrc.indexOf("export function mountHolisticModeEditor"))
    ).includes(".innerHTML"),
    "mountHolisticModeEditor must construct pure DOM without .innerHTML"
  );
  assert.ok(
    !grpASrc.slice(
      grpASrc.indexOf("function renderRoomControlsShellMessage"),
      grpASrc.indexOf("function render()", grpASrc.indexOf("function renderRoomControlsShellMessage"))
    ).includes("container.innerHTML"),
    "renderRoomControlsShellMessage must prefer pure DOM on DOM containers"
  );
  assert.ok(
    indexHtml.includes(".msg-hover-toolbar")
    && indexHtml.includes(".msg-pinned-badge")
    && indexHtml.includes(".msg { position: relative;"),
    "index.html must define hover toolbar and pinned badge CSS"
  );
  assert.ok(coreSrc.includes("msg-copy-btn") && coreSrc.includes("msg-pinned-badge"));

  // 2. Workpool least_busy validation + inference grouping
  const lbForm = validateWorkpoolForm({
    pool_id: "lb_pool",
    title: "Least Busy Pool",
    description: "Engine in-flight balancer",
    strategy: "least_busy",
    members: ["prof_a", "prof_b"],
    cooldown_sec: 15,
    enabled: true
  });
  assert.equal(lbForm.ok, true);
  assert.equal(lbForm.normalized.strategy, "least_busy");

  const groups = buildInferenceTargetGroups(
    [{ pool_id: "lb_pool", title: "LB", strategy: "least_busy", members: ["prof_a"], enabled: true }],
    [],
    "lb_pool"
  );
  assert.ok(groups.workpoolOptions[0].label.includes("⚖️ least_busy"));

  const { doc } = makeBatch3RealDom();
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevNav = globalThis.navigator;
  const prevStorage = globalThis.localStorage;
  globalThis.document = doc;
  globalThis.window = {
    isSecureContext: true,
    addEventListener() {},
    removeEventListener() {},
    location: { protocol: "http:", host: "127.0.0.1:18085" }
  };
  let copiedClipboard = "";
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: { clipboard: { async writeText(txt) { copiedClipboard = String(txt); } } }
  });
  const sMap = new Map();
  globalThis.localStorage = {
    getItem: (k) => (sMap.has(k) ? sMap.get(k) : null),
    setItem: (k, v) => sMap.set(k, String(v)),
    removeItem: (k) => sMap.delete(k)
  };

  try {
    // 3. Workpool list renders least_busy, live engine in-flight chip, and mode override badge
    const wpBus = new EventBus();
    const wpListEl = doc.createElement("div");
    const wpClient = {
      role: "admin",
      principalId: "principal_operator",
      async call(route) {
        if (route === "cognition/workpool/list") {
          return {
            status: "ok",
            result: {
              workpools: [{
                pool_id: "lb_pool",
                title: "LB Pool",
                description: "",
                strategy: "least_busy",
                effective_strategy: "least_busy",
                effective_source: "system.mode.afterburner",
                members: ["prof_a"],
                cooldown_sec: 30,
                enabled: true,
                referenced_by: [],
                member_details: [{ profile_id: "prof_a", engine_id: "eng_0", backend: "vllm", inflight: 4, cooldown_ttl_sec: 0 }]
              }],
              cooldowns: {},
              engine_inflight: { eng_0: 4 }
            }
          };
        }
        return { status: "ok", result: {} };
      },
      unwrapResult: (r) => r?.result
    };
    const wpListMod = createWorkpoolListModule({ client: wpClient, bus: wpBus });
    wpListMod.mount(wpListEl);
    await new Promise(r => setTimeout(r, 15));
    assert.ok(wpListEl.textContent.includes("Least Busy"), "Workpool list must display Least Busy pill");
    assert.ok(wpListEl.textContent.includes("4 active"), "Workpool list must display live engine in-flight count");
    assert.ok(wpListEl.textContent.includes("system.mode.afterburner"), "Workpool list must display active mode override source");
    wpListMod.unmount();

    // 4. mountHolisticModeEditor mounts pure DOM, adds override & saves via system/mode/save
    const modeHost = doc.createElement("div");
    let savedModePayload = null;
    mountHolisticModeEditor(modeHost, {
      node: { class_path: "system.mode.afterburner", title: "Afterburner", description: "Night batch", enabled: true, is_locked: false },
      data: { label: "Afterburner", icon: "🔥", is_baseline: false, description: "Night batch", auto_schedule: { start_hour: 1, end_hour: 5, priority: 20, yield_on_interactive: true } },
      isAdmin: true,
      client: {
        async call(route, params) {
          if (route === "system/mode/save") savedModePayload = params;
          return { status: "ok", result: { ok: true } };
        },
        unwrapResult: (r) => r?.result
      },
      modeStatus: {
        available_modes: [{ class_path: "system.mode.afterburner", overrides: [] }],
        override_targets: {
          settings: [],
          workflows: [],
          workpools: [{ class_path: "cognition.workpool.default", title: "Default", pool_id: "default", strategy: "priority_fallback", members: ["default"] }],
          personas: [],
          cognitive_engines: [{ class_path: "cognition.engine.local_vllm_0", title: "GPU0", engine_id: "local_vllm_0", desired_state: "loaded" }],
          profiles: []
        }
      }
    });
    const addKind = modeHost.querySelector("#cx-hm-add-kind");
    const addBtn = modeHost.querySelector("#cx-hm-add-btn");
    assert.ok(addKind && addBtn, "Holistic mode editor must render + Add Override controls");
    addKind.value = "workpool";
    await addKind.dispatchEvent({ type: "change" });
    await addBtn.dispatchEvent({ type: "click" });
    await modeHost.querySelector("#cx-hm-save").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 10));
    assert.equal(savedModePayload?.slug, "afterburner");
    assert.equal(savedModePayload?.overrides?.length, 1);
    assert.equal(savedModePayload?.overrides[0].target_class_path, "cognition.workpool.default");

    // 5. Chat & Wingman hover toolbars (top-right, pin + copy, zero .msg-pin-btn inside .msg-hdr)
    const chatBus = new EventBus();
    chatBus.setState("activeRoomId", "room_h1");
    chatBus.setState("activeRoom", { room_id: "room_h1", type: "public", owner_principal_id: "principal_operator" });
    const chatEl = doc.createElement("div");
    doc.body.appendChild(chatEl);
    const chatMod = createChatStreamModule({
      bus: chatBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        avatarIcon: "🛡️",
        displayName: "Operator",
        async call(route) {
          if (route === "room/public/history") {
            return {
              status: "ok",
              result: {
                can_pin: true,
                pinned_messages: [{ message_id: "msg_1", content: "Pinned msg" }],
                messages: [
                  { message_id: "msg_1", role: "assistant", author_principal_id: "ident_robin", display_name: "Robin", content: "Pinned msg **md**", created_at: "2026-12-08T12:00:00Z", pinned_at: "2026-12-08T12:01:00Z" },
                  { message_id: "msg_2", role: "user", author_principal_id: "principal_operator", display_name: "Operator", content: "Normal msg", created_at: "2026-12-08T12:02:00Z" }
                ]
              }
            };
          }
          return { status: "ok", result: {} };
        },
        unwrapResult: (r) => r?.result
      }
    });
    chatMod.mount(chatEl);
    await new Promise(r => setTimeout(r, 20));
    const msgEls = chatEl.querySelectorAll(".msg");
    assert.equal(msgEls.length, 2);
    assert.equal(msgEls[0].querySelector(".msg-hdr")?.querySelectorAll(".msg-pin-btn").length, 0, "Pin button must NOT sit inside .msg-hdr");
    assert.ok(msgEls[0].querySelector(".msg-hdr")?.querySelector(".msg-pinned-badge"), "Pinned message must show compact .msg-pinned-badge");
    assert.equal(msgEls[1].querySelector(".msg-hdr")?.querySelector(".msg-pinned-badge") ?? null, null, "Unpinned message must not show .msg-pinned-badge");
    assert.ok(msgEls[0].querySelector(".msg-hover-toolbar")?.querySelector(".msg-pin-btn"), "Hover toolbar must include .msg-pin-btn");
    const copyBtn0 = msgEls[0].querySelector(".msg-hover-toolbar")?.querySelector(".msg-copy-btn");
    assert.ok(copyBtn0, "Hover toolbar must include .msg-copy-btn");
    await copyBtn0.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 10));
    assert.equal(copiedClipboard, "Pinned msg **md**", "Clicking .msg-copy-btn must copy raw message content");
    chatMod.unmount();

    // 6. Sanctuary Wingman hover copy button
    const wmBus = new EventBus();
    wmBus.setState("rooms", [{ room_id: "sanc_1", type: "sanctuary", name: "My Sanctuary", owner_principal_id: "principal_operator" }]);
    const wmEl = doc.createElement("div");
    doc.body.appendChild(wmEl);
    const wmMod = createSanctuaryWingmanModule({
      bus: wmBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        async call(route) {
          if (route === "room/public/history") {
            return {
              status: "ok",
              result: {
                messages: [{ message_id: "wm_1", role: "assistant", author_principal_id: "ident_robin", display_name: "Robin", content: "Wingman raw text", created_at: "2026-12-08T12:03:00Z" }]
              }
            };
          }
          return { status: "ok", result: {} };
        },
        unwrapResult: (r) => r?.result
      }
    });
    wmMod.mount(wmEl);
    await new Promise(r => setTimeout(r, 20));
    const wmCopy = wmEl.querySelector(".msg-hover-toolbar")?.querySelector(".msg-copy-btn");
    assert.ok(wmCopy, "Wingman messages must render .msg-hover-toolbar .msg-copy-btn");
    await wmCopy.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 10));
    assert.equal(copiedClipboard, "Wingman raw text");
    wmMod.unmount();

    // 7. Room Controls persistent sticky header during empty & loading states
    const rcBus = new EventBus();
    const rcEl = doc.createElement("div");
    doc.body.appendChild(rcEl);
    let resolvePendingRc = null;
    const rcMod = createRoomModerationModule({
      bus: rcBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        call(route) {
          if (route === "room/moderation/get_state") {
            return new Promise((res) => { resolvePendingRc = res; });
          }
          return Promise.resolve({ status: "ok", result: {} });
        },
        unwrapResult: (r) => r?.result
      }
    });
    rcMod.mount(rcEl);
    await new Promise(r => setTimeout(r, 10));
    assert.ok(rcEl.querySelector(".rm-outer-scroller")?.querySelector(".flock-sticky-hdr"), "Empty Room Controls state must keep sticky header mounted");
    assert.ok(rcEl.querySelector("#rm-refresh-btn"), "Empty Room Controls state must keep #rm-refresh-btn mounted");
    assert.ok(rcEl.textContent.includes("ROOM CONTROLS & SKILLS"), "Header title must remain visible");
    rcBus.setState("activeRoomId", "room_slow");
    await new Promise(r => setTimeout(r, 5));
    assert.ok(rcEl.querySelector(".rm-outer-scroller")?.querySelector(".flock-sticky-hdr") && rcEl.textContent.includes("Loading room controls..."), "Loading state must keep sticky header above loading body");
    if (resolvePendingRc) resolvePendingRc({ status: "ok", result: {} });
    rcMod.unmount();
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
    if (prevNav === undefined) delete globalThis.navigator; else Object.defineProperty(globalThis, "navigator", { configurable: true, value: prevNav });
    if (prevStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = prevStorage;
  }
});

test("Batch 5 (#97): Pure-DOM Scheduled Task UI, ARTIFACTS_UPDATED relay, Scheduled Chat Badge & Zero Mode Bleed", async () => {
  // 1. artifactNeedsHydration skips scheduled_task
  assert.equal(artifactNeedsHydration({ artifact_id: "art_sched_1", artifact_kind: "scheduled_task", size_bytes: 512, metadata: {} }), false);

  // 2. system.scheduled_task contract normalization & Pause/Resume/Run Now buttons
  const schedContract = normalizeArtifactTypeContract({
    node_id: "art_system_scheduled_task",
    class_path: "system.scheduled_task",
    title: "Scheduled Task",
    data: {
      icon: "⏰",
      label: "Scheduled Task",
      viewer: "scheduled_task",
      editable: false,
      creatable: true,
      shareable: false,
      subtype_id: "scheduled_task",
      create_mode: "workflow",
      create_workflow: "room.schedule.create",
      creatable_in_room: true,
      creatable_in_personal: false,
      category_tab: "servers",
      artifact_kind: "scheduled_task",
      match_kinds: ["scheduled_task"],
      custom_buttons: [
        { id: "pause_schedule", label: "⏸️ Pause", style: "secondary", workflow: "room.schedule.pause", show_when: { scope: "room", metadata_field: "status", equals: "active" }, params_map: { task_id: "metadata.task_id" } },
        { id: "resume_schedule", label: "▶️ Resume", style: "primary", workflow: "room.schedule.resume", show_when: { scope: "room", metadata_field: "status", equals: "paused" }, params_map: { task_id: "metadata.task_id" } },
        { id: "run_now_schedule", label: "⚡ Run Now", style: "secondary", workflow: "room.schedule.run_now", show_when: { scope: "room" }, params_map: { task_id: "metadata.task_id" } }
      ]
    }
  });
  assert.equal(schedContract.viewer, "scheduled_task");
  assert.equal(schedContract.editable, false);
  assert.equal(schedContract.shareable, false);
  assert.equal(schedContract.creatable_in_personal, false);

  const activeSchedArt = {
    artifact_id: "art_sched_abc",
    owner_type: "room",
    owner_id: "room_1",
    class_path: "system.scheduled_task",
    artifact_kind: "scheduled_task",
    name: "Morning Reminder",
    metadata: {
      task_id: "sched_abc",
      status: "active",
      schedule_kind: "cron",
      cron_expression: "0 9 * * 1-5",
      timezone: "America/Los_Angeles",
      workflow_class_path: "room.reminder.post",
      context_json: { room_id: "room_1", message: "Standup!" },
      next_run_at: "2026-12-09T17:00:00Z",
      run_count: 2,
      max_runs: 10
    }
  };
  assert.equal(evaluateButtonShowWhen(schedContract.custom_buttons[0].show_when, activeSchedArt, { scope: "room" }), true);
  assert.equal(evaluateButtonShowWhen(schedContract.custom_buttons[1].show_when, activeSchedArt, { scope: "room" }), false);
  assert.equal(evaluateButtonShowWhen(schedContract.custom_buttons[2].show_when, activeSchedArt, { scope: "room" }), true);
  assert.deepStrictEqual(resolveButtonParams(schedContract.custom_buttons[2].params_map, activeSchedArt, { scope: "room" }), { task_id: "sched_abc" });

  // 3. dispatchPortalWsEvent relays ARTIFACTS_UPDATED -> bus.emit("artifacts:updated") preserving metadata
  const bus = new EventBus();
  let artEventPayload = null;
  bus.on("artifacts:updated", (p) => { artEventPayload = p; });
  dispatchPortalWsEvent({ type: "ARTIFACTS_UPDATED", room_id: "room_sched_ws", artifact_id: "art_sched_ws", task_id: "sched_ws", status: "completed" }, bus);
  assert.deepStrictEqual(artEventPayload, {
    room_id: "room_sched_ws",
    artifact_id: "art_sched_ws",
    task_id: "sched_ws",
    status: "completed"
  });

  // 4. Pure-DOM renderScheduledTaskPreviewNode + searchable combobox mountScheduledTaskFields + live ARTIFACTS_UPDATED refresh
  const { renderScheduledTaskPreviewNode, mountScheduledTaskFields } = await import("../domains/portal/www/js/modules/group_a_rooms_files.js?v=1796500060");
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const { doc } = makeBatch3RealDom();
  globalThis.document = doc;
  globalThis.window = { addEventListener() {}, removeEventListener() {}, location: { hostname: "localhost" } };
  clearArtifactCaches();
  try {
    const preview = renderScheduledTaskPreviewNode(activeSchedArt);
    assert.ok(preview && preview.textContent.includes("Morning Reminder"));
    assert.ok(preview.textContent.includes("room.reminder.post"));
    assert.ok(preview.textContent.includes("0 9 * * 1-5"));
    assert.ok(preview.textContent.includes("2 / 10"));

    const mountHost = doc.createElement("div");
    doc.body.appendChild(mountHost);
    let listedWfs = false;
    const ctrl = mountScheduledTaskFields({
      container: mountHost,
      roomId: "room_1",
      client: {
        async call(route) {
          if (route === "room/schedule/list_workflows") {
            listedWfs = true;
            return {
              status: "ok",
              result: {
                workflows: [
                  { class_path: "web.search", title: "Web Search", domain: "web" },
                  { class_path: "room.agent.prompt", title: "Run Room Agent Prompt", domain: "room" },
                  { class_path: "room.reminder.post", title: "Post Room Reminder", domain: "room" },
                  { class_path: "system.mode.status", title: "Get Mode Status", domain: "system" }
                ]
              }
            };
          }
          return { status: "ok", result: {} };
        },
        unwrapResult: (r) => r?.result
      }
    });
    await ctrl.loadWorkflows();
    assert.equal(listedWfs, true);

    const wfInput = mountHost.querySelector(".am-st-wf-input");
    const wfListbox = mountHost.querySelector(".am-st-wf-listbox");
    assert.ok(wfInput && wfListbox, "Must mount pure-DOM searchable combobox input & listbox");

    // Focus opens listbox with pinned order first (room.reminder.post, room.agent.prompt before domain groups)
    wfInput.dispatchEvent({ type: "focus" });
    assert.equal(wfListbox.style.display, "flex");
    const initOpts = wfListbox.querySelectorAll(".am-st-wf-option").map(el => el.getAttribute("data-wf-cp"));
    assert.deepStrictEqual(initOpts.slice(0, 2), ["room.reminder.post", "room.agent.prompt"]);

    // Filter live by domain/class_path -> only web.search remains; select with Enter
    wfInput.value = "web search";
    wfInput.dispatchEvent({ type: "input" });
    const filteredOpts = wfListbox.querySelectorAll(".am-st-wf-option").map(el => el.getAttribute("data-wf-cp"));
    assert.deepStrictEqual(filteredOpts, ["web.search"]);
    wfInput.dispatchEvent({ type: "keydown", key: "Enter" });
    assert.equal(wfListbox.style.display, "none");
    assert.ok(mountHost.querySelector(".am-st-ctx-json"), "Arbitrary workflow must mount Context JSON editor");

    // Re-open, ArrowDown/ArrowUp + Escape dismissal, click-outside dismissal, and reminder submit contract
    wfInput.dispatchEvent({ type: "focus" });
    wfInput.value = "room";
    wfInput.dispatchEvent({ type: "input" });
    wfInput.dispatchEvent({ type: "keydown", key: "ArrowDown" });
    wfInput.dispatchEvent({ type: "keydown", key: "ArrowUp" });
    wfInput.dispatchEvent({ type: "keydown", key: "Escape" });
    assert.equal(wfListbox.style.display, "none");

    wfInput.dispatchEvent({ type: "focus" });
    assert.equal(wfListbox.style.display, "flex");
    doc.body.dispatchEvent({ type: "click" });
    assert.equal(wfListbox.style.display, "none");

    // Pick room.reminder.post via option click
    wfInput.dispatchEvent({ type: "focus" });
    const remOpt = wfListbox.querySelector('.am-st-wf-option[data-wf-cp="room.reminder.post"]');
    assert.ok(remOpt);
    remOpt.dispatchEvent({ type: "click" });
    mountHost.querySelector(".am-st-title").value = "Standup Ping";
    mountHost.querySelector(".am-st-kind").value = "cron";
    mountHost.querySelector(".am-st-cron").value = "0 9 * * 1-5";
    mountHost.querySelector(".am-st-tz").value = "America/Los_Angeles";
    mountHost.querySelector(".am-st-msg").value = "Time for standup!";
    const res = ctrl.readAndValidate();
    assert.equal(res.ok, true);
    assert.equal(res.payload.workflow_class_path, "room.reminder.post");
    assert.deepStrictEqual(res.payload.context_json, { room_id: "room_1", message: "Time for standup!" });
    assert.equal(res.payload.cron_expression, "0 9 * * 1-5");
    ctrl.destroy();

    // 5. Live ARTIFACTS_UPDATED cache invalidation + ACTIVE -> COMPLETED UI refresh without manual reload
    const liveBus = new EventBus();
    liveBus.setState("activeRoomId", "room_live_1");
    liveBus.setState("rooms", [{ room_id: "room_live_1", name: "Live Room", type: "private" }]);
    let currentStub = {
      artifact_id: "art_sched_live",
      owner_type: "room",
      owner_id: "room_live_1",
      created_by: "principal_operator",
      class_path: "system.scheduled_task",
      artifact_kind: "scheduled_task",
      storage_uri: "db://scheduled_tasks/sched_live",
      name: "One-Shot Reminder",
      size_bytes: 42,
      updated_at: 1000,
      metadata: {
        task_id: "sched_live",
        status: "active",
        schedule_kind: "once",
        run_at: "2026-12-08T22:50:00Z",
        next_run_at: "2026-12-08T22:50:00Z",
        timezone: "UTC",
        workflow_class_path: "room.reminder.post",
        context_json: { room_id: "room_live_1", message: "Ping!" },
        run_count: 0
      }
    };
    primeArtifact(currentStub);
    const liveEl = doc.createElement("div");
    doc.body.appendChild(liveEl);
    const liveMod = createRoomArtifactsModule({
      bus: liveBus,
      client: {
        principalId: "principal_operator",
        role: "admin",
        async call(route) {
          if (route === "room/artifact/list") {
            return {
              status: "ok",
              result: {
                room_artifacts: [currentStub],
                personal_artifacts: [],
                owned_macros: [],
                class_catalog: [],
                entities: [],
                artifact_types: [schedContract],
                room_manifest: {}
              }
            };
          }
          return { status: "ok", result: {} };
        },
        unwrapResult: (r) => r?.result
      }
    });
    liveMod.mount(liveEl);
    await new Promise(r => setTimeout(r, 25));
    const artItemBtn = liveEl.querySelector('.ra-art-item[data-art-id="art_sched_live"]');
    assert.ok(artItemBtn && artItemBtn.textContent.includes("ACTIVE"), "Initial render must show ACTIVE status");
    artItemBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 15));
    assert.ok(liveEl.querySelector(".sched-task-preview-card")?.textContent.includes("ACTIVE"));
    assert.ok(liveEl.textContent.includes("⏸️ Pause"), "Pause custom button visible while active");

    // Simulate backend tick completing task and publishing ARTIFACTS_UPDATED over WS
    currentStub = {
      ...currentStub,
      updated_at: 1001,
      metadata: {
        ...currentStub.metadata,
        status: "completed",
        next_run_at: null,
        last_run_at: "2026-12-08T22:50:01Z",
        last_run_id: "run_live_1",
        last_status: "completed",
        run_count: 1
      }
    };
    dispatchPortalWsEvent(
      { type: "ARTIFACTS_UPDATED", room_id: "room_live_1", artifact_id: "art_sched_live", task_id: "sched_live", status: "completed" },
      liveBus
    );
    await new Promise(r => setTimeout(r, 25));
    const refreshedItem = liveEl.querySelector('.ra-art-item[data-art-id="art_sched_live"]');
    assert.ok(refreshedItem && refreshedItem.textContent.includes("COMPLETED"), "List pill must flip to COMPLETED on ARTIFACTS_UPDATED");
    const refreshedCardText = liveEl.querySelector(".sched-task-preview-card")?.textContent || "";
    assert.ok(refreshedCardText.includes("COMPLETED") && refreshedCardText.includes("run_live_1"), "Open preview card must refresh live to COMPLETED");
    assert.ok(!liveEl.textContent.includes("⏸️ Pause"), "Pause button must hide once completed");
    assert.equal(getCachedArtifact("art_sched_live", 1001)?.metadata?.status, "completed", "New completed version must be cached");
    assert.equal(getCachedArtifact("art_sched_live", 1000), null, "Old cached version must be invalidated");
    liveMod.unmount();
  } finally {
    clearArtifactCaches();
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
    if (prevWin === undefined) delete globalThis.window; else globalThis.window = prevWin;
  }

  // Static security & zero-mode-bleed guards across Python driver + Portal JS
  const groupASrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");
  const prevStart = groupASrc.indexOf("export function renderScheduledTaskPreviewNode(");
  const prevEnd = groupASrc.indexOf("export function renderFeedSubscriptionPreviewNode(");
  assert.ok(prevStart !== -1 && prevEnd > prevStart);
  assert.ok(!/\.innerHTML\s*=|\.outerHTML\s*=/.test(groupASrc.slice(prevStart, prevEnd)), "renderScheduledTaskPreviewNode must be strictly pure DOM");

  const mountStart = groupASrc.indexOf("export function mountScheduledTaskFields(");
  const mountEnd = groupASrc.indexOf("// ─── SHARED HYDRATION HELPERS", mountStart);
  assert.ok(mountStart !== -1 && mountEnd > mountStart);
  const mountBody = groupASrc.slice(mountStart, mountEnd);
  assert.ok(!/\.innerHTML\s*=|\.outerHTML\s*=|\balert\s*\(|\bconfirm\s*\(|\bprompt\s*\(/.test(mountBody), "mountScheduledTaskFields must be strictly pure DOM with zero native popups");

  const coreSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/core_rooms_admin.js"), "utf8");
  assert.ok(coreSrc.includes("sched-status-badge") && coreSrc.includes("Scheduled:"), "renderStatusBadge must render scheduled_task_id pill");
  assert.ok(!coreSrc.includes("/remind"), "Must not introduce standalone /remind slash command");

  const dagSrc = fs.readFileSync(path.resolve("substrate/workflow/drivers/dag_engine_driver.py"), "utf8");
  assert.ok(!dagSrc.includes("allow_in_glide") && !dagSrc.includes("schedule_execution_policy"), "Scheduled task engine must have zero mode-bleed tokens");
});

test("Batch 8A (INC-0001): Portal self-service display_name save defers local mutation & blocks non-admin npub/platform sends (?v=1796500060)", async () => {
  // 1. Uniform ?v=1796500060 and zero ?v=1796500026 left in Portal HTML/JS
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  const bootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/portal_boot.js"), "utf8");
  const idCogSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  assert.ok(idxHtml.includes("portal_boot.js?v=1796500060"), "index.html must load portal_boot.js?v=1796500060");
  assert.ok(!idxHtml.includes("1796500026") && !bootSrc.includes("1796500026") && !idCogSrc.includes("1796500026"));

  // 2. portal_boot.js must call unwrapClientOrThrow(client, saveResp) BEFORE client.setDisplayName(nameVal)
  const identSaveIdx = bootSrc.indexOf('document.getElementById("ident-save-btn")');
  const identSaveBlock = bootSrc.slice(identSaveIdx, identSaveIdx + 2400);
  const unwrapPos = identSaveBlock.indexOf("unwrapClientOrThrow(client, saveResp)");
  const setNamePos = identSaveBlock.indexOf("client.setDisplayName(nameVal)");
  assert.ok(unwrapPos !== -1 && setNamePos !== -1 && setNamePos > unwrapPos, "portal_boot.js must defer client.setDisplayName until after save_identity succeeds");
  assert.ok(identSaveBlock.includes("Display name is required") && identSaveBlock.includes("nameVal.length > 64"));

  // 3. group_c_identity_cognition.js (ui.identity.visual_card) gates npubs & platforms strictly on isAdmin and sends minimal self-profile payload
  const vcModStart = idCogSrc.indexOf("export function createPersonaVisualCardModule(");
  const vcStart = idCogSrc.indexOf("async function persistVisualCard(", vcModStart);
  const vcBlock = idCogSrc.slice(vcModStart, vcStart + 4500);
  assert.ok(vcBlock.includes('isAdmin ? `<button type="button" class="vc-del-npub"'), "npub delete button must be gated on isAdmin");
  assert.ok(!vcBlock.includes('canEdit ? `<button type="button" class="vc-del-npub"'), "npub delete button must NOT render for non-admins");
  assert.ok(vcBlock.includes("kInp.disabled = !isAdmin;") && vcBlock.includes("vInp.disabled = !isAdmin;"), "external_ids KV inputs must be disabled for non-admins");
  assert.ok(vcBlock.includes("if (isAdmin) {") && vcBlock.includes('addBtn.id = "vc-ext-add-btn"'), "+ Add ID button must be gated on isAdmin");
  assert.ok(vcBlock.includes("Non-admin self-updates send only editable profile fields"), "non-admin self-edit must send only avatar_icon, avatar, tagline");

  // 4. Functional simulation of persistVisualCard for non-admin self-edit vs admin edit
  const mod = await import(`../domains/portal/www/js/modules/group_c_identity_cognition.js?v=1796500060`);
  assert.ok(typeof mod.createPersonaVisualCardModule === "function");
  const prevDoc = globalThis.document;
  const { doc } = makeBatch3RealDom();
  globalThis.document = doc;
  try {
    const calls = [];
    const bus = new EventBus();
    let storedName = "Member Old";
    const fakeClient = {
      principalId: "ident_edge_82fb8096",
      role: "member",
      displayName: "Member Old",
      setDisplayName(n) { storedName = n; },
      unwrapResult: (r) => r?.result,
      async call(route, params) {
        calls.push({ route, params });
        if (route === "identity/primitive/list_directory") {
          return {
            status: "ok",
            result: {
              identities: [{
                principal_id: "ident_edge_82fb8096",
                display_name: "Member Old",
                type: "user",
                role: "member",
                npubs: ["npub1abc123"],
                metadata: { avatar_icon: "👤", tagline: "old", npubs: ["npub1abc123"], platforms: { steam: "76561198" } }
              }],
              roles: [{ role_id: "member", display_name: "Member" }, { role_id: "admin", display_name: "Admin" }]
            }
          };
        }
        if (route === "identity/primitive/save_identity") {
          return {
            status: "ok",
            result: {
              identity: {
                principal_id: params.target_principal_id,
                display_name: params.display_name,
                type: params.identity_type,
                role: params.target_role,
                metadata: params.metadata
              }
            }
          };
        }
        return { status: "ok", result: {} };
      }
    };
    const host = doc.createElement("div");
    doc.body.appendChild(host);
    bus.setState("activeIdentity", { principal_id: "ident_edge_82fb8096", display_name: "Member Old", type: "user", role: "member", npubs: ["npub1abc123"], metadata: { avatar_icon: "👤", tagline: "old", npubs: ["npub1abc123"], platforms: { steam: "76561198" } } });
    const card = mod.createPersonaVisualCardModule({ client: fakeClient, bus });
    card.mount(host);
    await new Promise(r => setTimeout(r, 20));
    assert.equal(host.querySelector("#vc-add-npub-btn"), null, "Non-admin must NOT render + Bind Device Key button");
    assert.equal(host.querySelectorAll(".vc-del-npub").length, 0, "Non-admin must NOT render npub remove buttons");
    assert.equal(host.querySelector("#vc-ext-add-btn"), null, "Non-admin must NOT render + Add ID button");
    const extKeys = host.querySelectorAll(".vc-ext-key");
    const extVals = host.querySelectorAll(".vc-ext-val");
    assert.ok(extKeys.length >= 1 && extVals.length >= 1, "Legacy platforms.steam should render as a read-only external_ids KV row");
    assert.equal(extKeys[0].value, "steam");
    assert.equal(extVals[0].value, "76561198");
    assert.equal(extKeys.every(el => el.disabled === true), true, "All external_ids key inputs must be disabled for non-admins");
    assert.equal(extVals.every(el => el.disabled === true), true, "All external_ids value inputs must be disabled for non-admins");

    host.querySelector("#vc-name").value = "Member New";
    host.querySelector("#vc-tagline").value = "fresh tagline";
    host.querySelector("#vc-save-btn").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    const saveCall = calls.find(c => c.route === "identity/primitive/save_identity");
    assert.ok(saveCall, "Clicking Save Visual Card must invoke identity/primitive/save_identity");
    assert.equal(saveCall.params.display_name, "Member New");
    assert.deepStrictEqual(Object.keys(saveCall.params.metadata).sort(), ["avatar", "avatar_icon", "tagline"]);
    assert.equal(storedName, "Member New", "Self-edit must sync client.setDisplayName after save succeeds");
    card.unmount();
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
  }
});

test("Batch 9A: Pure-DOM Sealed Pack Badges, PACK_TAMPERED WS Dispatch, Sealed Node Guards & ?v=1796500060", async () => {
  // 1. Uniform ?v=1796500060 cache-buster across all Portal HTML/JS/CSS files (zero 1796500028)
  for (const fp of listPortalFiles()) {
    const src = fs.readFileSync(fp, "utf8");
    assert.ok(!src.includes("1796500028"), `Stale ?v=1796500028 reference in ${fp}`);
  }
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  assert.ok(idxHtml.includes("portal_boot.js?v=1796500060"));

  // 2. Pure-DOM verification on ui_chrome.js pack badge helpers (zero innerHTML / XSS-safe)
  const chromeSrc = fs.readFileSync(path.resolve("domains/portal/www/js/ui_chrome.js"), "utf8");
  const packHelperStart = chromeSrc.indexOf("export function isPackNodeSealed(");
  assert.ok(packHelperStart !== -1, "ui_chrome.js must export isPackNodeSealed");
  const packHelperSrc = chromeSrc.slice(packHelperStart);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\bon[a-z]+\s*=/i.test(packHelperSrc), false, "Pack helpers must use pure DOM only");

  assert.equal(isPackNodeSealed(null), false);
  assert.equal(isPackNodeSealed({ pack_seal: {} }), false);
  assert.equal(isPackNodeSealed({ pack_seal: { pack_id: "acme.billing" } }), true);

  const prevDoc = globalThis.document;
  const { doc } = makeBatch3RealDom();
  globalThis.document = doc;
  try {
    assert.equal(createPackSealBadgeEl(null, false), null);
    const verifiedEl = createPackSealBadgeEl(
      { pack_id: "acme.billing", publisher_id: "acme", pack_version: "1.0.0", suite_id: "cnsa2-mldsa87-sha512" },
      false
    );
    assert.ok(verifiedEl);
    assert.equal(verifiedEl.children.length, 0, "Badge must contain pure text nodes only");
    assert.equal(verifiedEl.dataset.packStatus, "verified");
    assert.equal(verifiedEl.dataset.packId, "acme.billing");
    assert.ok(verifiedEl.textContent.includes("Sealed (acme.billing)"));

    const xssBadge = createPackSealBadgeEl(
      { pack_id: "<img src=x onerror=alert(1)>", publisher_id: "<script>alert(2)</script>" },
      true
    );
    assert.ok(xssBadge);
    assert.equal(xssBadge.children.length, 0, "XSS strings must never create DOM child elements");
    assert.equal(xssBadge.dataset.packStatus, "tampered");
    assert.ok(xssBadge.textContent.includes("Tampered: <img src=x onerror=alert(1)>"));
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
  }

  // 3. dispatchPortalWsEvent handles PACK_TAMPERED and updates bus state
  const bus = new EventBus();
  const emitted = [];
  bus.on("pack:tampered", (ev) => emitted.push(ev));
  dispatchPortalWsEvent(
    {
      type: "PACK_TAMPERED",
      class_path: "acme.billing.sync",
      pack_id: "acme.billing",
      reason: "node_digest_mismatch",
      timestamp: 1797000000
    },
    bus,
    { principalId: "principal_operator", capabilities: [] }
  );
  assert.equal(emitted.length, 1);
  assert.equal(emitted[0].class_path, "acme.billing.sync");
  assert.equal(emitted[0].pack_id, "acme.billing");
  const tamperedMap = bus.getState("tamperedPackNodes", {});
  assert.equal(tamperedMap["acme.billing.sync"]?.reason, "node_digest_mismatch");

  // 4. Sealed-node pure-DOM slots and edit/lock/clone/edge guards in Studio & Class Explorer
  const gbSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  const cxSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/class_explorer.js"), "utf8");
  assert.ok(gbSrc.includes("createPackSealBadgeEl") && gbSrc.includes("isPackNodeSealed"));
  assert.ok(gbSrc.includes("wf-pack-seal-slot") && gbSrc.includes("wf-pack-icon-slot"));
  assert.ok(gbSrc.includes("#wf-toggle-lock-btn") && gbSrc.includes("#wf-clone-tpl-btn"));
  assert.ok(gbSrc.includes("bus.on(\"pack:tampered\""));

  assert.ok(cxSrc.includes("createPackSealBadgeEl") && cxSrc.includes("isPackNodeSealed"));
  assert.ok(cxSrc.includes("cx-pack-seal-slot") && cxSrc.includes("cx-pack-slot"));
  assert.ok(cxSrc.includes("cx-edge-toggle-src-lock") && cxSrc.includes("cx-edge-delete"));
  assert.ok(cxSrc.includes("bus.on(\"pack:tampered\""));
});

test("Batch 8B (#98): Pure-DOM Token Quota meters, Role/Visual Card quota editors, SEC-13 exclusion & ?v=1796500060", async () => {
  // 1. Uniform ?v=1796500060 across Portal HTML/JS & zero stale ?v=1796500027
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  const bootJs = fs.readFileSync(path.resolve("domains/portal/www/js/portal_boot.js"), "utf8");
  const gcSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  assert.ok(idxHtml.includes("portal_boot.js?v=1796500060"));
  assert.ok(idxHtml.includes('id="ident-token-quota-slot"'));
  assert.ok(!idxHtml.includes("1796500027") && !bootJs.includes("1796500027") && !gcSrc.includes("1796500027"));
  assert.ok(bootJs.includes("cognition/quota/status") && bootJs.includes("buildTokenQuotaMeterNode"));

  // Ensure new Batch 8B sections have zero innerHTML or inline handlers
  const quotaHelperStart = gcSrc.indexOf("export function formatQuotaInputValue(");
  const quotaHelperEnd = gcSrc.indexOf("function parseJsonArray(");
  assert.ok(quotaHelperStart !== -1 && quotaHelperEnd > quotaHelperStart);
  const quotaHelpersSrc = gcSrc.slice(quotaHelperStart, quotaHelperEnd);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\bon[a-z]+\s*=/i.test(quotaHelpersSrc), false);

  const mod = await import("../domains/portal/www/js/modules/group_c_identity_cognition.js?v=1796500060");
  assert.equal(mod.formatQuotaInputValue(0), "0");
  assert.equal(mod.formatQuotaInputValue(null), "");
  assert.equal(mod.formatQuotaInputValue(25000), "25000");
  assert.equal(mod.parseQuotaInputValue(""), null);
  assert.equal(mod.parseQuotaInputValue("  "), null);
  assert.equal(mod.parseQuotaInputValue("0"), 0);
  assert.equal(mod.parseQuotaInputValue("50000"), 50000);
  for (const bad of ["-1", "12.5", "true", "abc", "1e5"]) {
    assert.throws(() => mod.parseQuotaInputValue(bad));
  }

  const prevDoc = globalThis.document;
  const { doc } = makeBatch3RealDom();
  globalThis.document = doc;
  try {
    // 2. Pure-DOM buildTokenQuotaMeterNode states
    const monNode = mod.buildTokenQuotaMeterNode({
      enabled: false,
      window: "daily_utc",
      reset_at: "2026-12-14T00:00:00Z",
      principal_id: "ident_m1",
      role_id: "member",
      exempt: false,
      limits: { local: null, cloud: 100000 },
      sources: { local: "unlimited", cloud: "role_default" },
      used: { local: 1200, cloud: 25000 },
      remaining: { local: null, cloud: 75000 },
      pct_used: { local: null, cloud: 25.0 },
      by_backend: [{ backend: "gemini_api", total_tokens: 25000, calls: 4 }]
    });
    assert.equal(monNode.dataset.testid, "token-quota-meter");
    assert.ok(monNode.textContent.includes("Monitoring Only"));
    assert.ok(monNode.textContent.includes("Daily UTC"));
    assert.ok(monNode.textContent.includes("Unlimited (unlimited)"));
    assert.ok(monNode.textContent.includes("75,000 left (role_default)"));
    assert.ok(monNode.textContent.includes("gemini_api: 25,000 (4)"));

    const blockedNode = mod.buildTokenQuotaMeterNode({
      enabled: true,
      window: "monthly_utc",
      reset_at: "2027-01-01T00:00:00Z",
      principal_id: "ident_g1",
      role_id: "guest",
      exempt: false,
      limits: { local: 50000, cloud: 0 },
      sources: { local: "role_default", cloud: "role_default" },
      used: { local: 5000, cloud: 0 },
      remaining: { local: 45000, cloud: 0 },
      pct_used: { local: 10.0, cloud: 100.0 },
      by_backend: []
    });
    assert.ok(blockedNode.textContent.includes("Enforced"));
    assert.ok(blockedNode.textContent.includes("Monthly UTC"));
    assert.ok(blockedNode.textContent.includes("Blocked (role_default)"));

    const exemptNode = mod.buildTokenQuotaMeterNode({
      enabled: true,
      window: "daily_utc",
      reset_at: "2026-12-14T00:00:00Z",
      principal_id: "principal_operator",
      role_id: "admin",
      exempt: true,
      limits: { local: null, cloud: null },
      sources: { local: "exempt", cloud: "exempt" },
      used: { local: 800, cloud: 200 },
      remaining: { local: null, cloud: null },
      pct_used: { local: null, cloud: null },
      by_backend: []
    });
    assert.ok(exemptNode.textContent.includes("Exempt from blocking"));

    // 3. Role Editor preserves 0 & sends numeric/null quota values to save_role
    const calls = [];
    const bus = new EventBus();
    const adminClient = {
      principalId: "principal_operator",
      role: "admin",
      displayName: "Operator",
      unwrapResult: (r) => r?.result,
      async call(route, params) {
        calls.push({ route, params });
        if (route === "identity/primitive/save_role") {
          return {
            status: "ok",
            result: {
              role: {
                role_id: params.target_role_id,
                display_name: params.display_name,
                description: params.description,
                capabilities: params.capabilities,
                require_approval_for: params.require_approval_for,
                token_quota_local: params.token_quota_local,
                token_quota_cloud: params.token_quota_cloud
              }
            }
          };
        }
        if (route === "cognition/quota/status") {
          return {
            status: "ok",
            result: {
              enabled: true,
              window: "daily_utc",
              reset_at: "2026-12-14T00:00:00Z",
              principal_id: params.principal_id || "principal_operator",
              role_id: "member",
              exempt: false,
              limits: { local: 5000, cloud: 0 },
              sources: { local: "user_override", cloud: "user_override" },
              used: { local: 100, cloud: 0 },
              remaining: { local: 4900, cloud: 0 },
              pct_used: { local: 2.0, cloud: 100.0 },
              by_backend: []
            }
          };
        }
        return { status: "ok", result: {} };
      }
    };

    const reHost = doc.createElement("div");
    doc.body.appendChild(reHost);
    bus.setState("activeRole", {
      role_id: "custom_tier",
      display_name: "Custom Tier",
      description: "Test custom role",
      capabilities: ["workflow.cognition.quota.status"],
      require_approval_for: [],
      token_quota_local: 25000,
      token_quota_cloud: 0
    });
    const reMod = mod.createRoleEditorModule({ client: adminClient, bus });
    reMod.mount(reHost);
    assert.equal(reHost.querySelector("#re-quota-local")?.value, "25000");
    assert.equal(reHost.querySelector("#re-quota-cloud")?.value, "0", "0 cloud quota must render as '0', not blank");
    reHost.querySelector("#re-quota-local").value = "";
    reHost.querySelector("#re-quota-cloud").value = "75000";
    reHost.querySelector("#re-save-btn").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    const saveRoleCall = calls.find(c => c.route === "identity/primitive/save_role");
    assert.ok(saveRoleCall);
    assert.equal(saveRoleCall.params.token_quota_local, null);
    assert.equal(saveRoleCall.params.token_quota_cloud, 75000);
    reMod.unmount();

    // 4. Visual Card admin sends token_quota_* overrides & renders meter in #vc-token-quota-slot
    calls.length = 0;
    bus.setState("allRoles", [{ role_id: "member", display_name: "Member" }]);
    bus.setState("activeIdentity", {
      principal_id: "ident_target_u1",
      display_name: "Target Member",
      type: "user",
      role: "member",
      metadata: { avatar_icon: "👤", tagline: "hello", token_quota_local: 8000, token_quota_cloud: 0, token_quota_exempt: false }
    });
    const vcHost = doc.createElement("div");
    doc.body.appendChild(vcHost);
    const vcMod = mod.createPersonaVisualCardModule({ client: adminClient, bus });
    vcMod.mount(vcHost);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(vcHost.querySelector("#vc-quota-local")?.value, "8000");
    assert.equal(vcHost.querySelector("#vc-quota-cloud")?.value, "0");
    assert.equal(vcHost.querySelector("#vc-quota-local")?.disabled, false);
    assert.ok(vcHost.querySelector("#vc-token-quota-slot")?.textContent.includes("Enforced"));
    vcHost.querySelector("#vc-quota-local").value = "12000";
    vcHost.querySelector("#vc-quota-cloud").value = "0";
    vcHost.querySelector("#vc-quota-exempt").checked = true;
    vcHost.querySelector("#vc-save-btn").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    const adminSaveId = calls.find(c => c.route === "identity/primitive/save_identity");
    assert.ok(adminSaveId);
    assert.equal(adminSaveId.params.metadata.token_quota_local, 12000);
    assert.equal(adminSaveId.params.metadata.token_quota_cloud, 0);
    assert.equal(adminSaveId.params.metadata.token_quota_exempt, true);
    vcMod.unmount();

    // 5. Non-admin self visual card disables quota controls & omits token_quota_* from payload (SEC-13)
    calls.length = 0;
    const memberClient = {
      principalId: "ident_edge_m1",
      role: "member",
      displayName: "Edge Member",
      setDisplayName() {},
      unwrapResult: (r) => r?.result,
      async call(route, params) {
        calls.push({ route, params });
        if (route === "cognition/quota/status") {
          return {
            status: "ok",
            result: {
              enabled: false,
              window: "daily_utc",
              reset_at: "2026-12-14T00:00:00Z",
              principal_id: "ident_edge_m1",
              role_id: "member",
              exempt: false,
              limits: { local: null, cloud: 100000 },
              sources: { local: "unlimited", cloud: "role_default" },
              used: { local: 0, cloud: 0 },
              remaining: { local: null, cloud: 100000 },
              pct_used: { local: null, cloud: 0 },
              by_backend: []
            }
          };
        }
        if (route === "identity/primitive/save_identity") {
          return { status: "ok", result: { identity: { principal_id: params.target_principal_id, display_name: params.display_name, type: "user", role: "member", metadata: params.metadata } } };
        }
        return { status: "ok", result: {} };
      }
    };
    const mBus = new EventBus();
    mBus.setState("allRoles", [{ role_id: "member", display_name: "Member" }]);
    mBus.setState("activeIdentity", {
      principal_id: "ident_edge_m1",
      display_name: "Edge Member",
      type: "user",
      role: "member",
      metadata: { avatar_icon: "👤", tagline: "mem", token_quota_local: 5000 }
    });
    const mHost = doc.createElement("div");
    doc.body.appendChild(mHost);
    const mVc = mod.createPersonaVisualCardModule({ client: memberClient, bus: mBus });
    mVc.mount(mHost);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(mHost.querySelector("#vc-quota-local")?.disabled, true);
    assert.equal(mHost.querySelector("#vc-quota-cloud")?.disabled, true);
    assert.equal(mHost.querySelector("#vc-quota-exempt")?.disabled, true);
    mHost.querySelector("#vc-save-btn").dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 20));
    const memSaveId = calls.find(c => c.route === "identity/primitive/save_identity");
    assert.ok(memSaveId);
    assert.equal("token_quota_local" in memSaveId.params.metadata, false);
    assert.equal("token_quota_cloud" in memSaveId.params.metadata, false);
    assert.equal("token_quota_exempt" in memSaveId.params.metadata, false);
    mVc.unmount();
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
  }
});

test("Batch 9A: Pure-DOM Sealed Pack Badges, PACK_TAMPERED WS Dispatch, Sealed Node Guards & ?v=1796500060", async () => {
  // 1. Uniform ?v=1796500060 cache-buster across all Portal HTML/JS/CSS files (zero 1796500028)
  for (const fp of listPortalFiles()) {
    const src = fs.readFileSync(fp, "utf8");
    assert.ok(!src.includes("1796500028"), `Stale ?v=1796500028 reference in ${fp}`);
  }
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  assert.ok(idxHtml.includes("portal_boot.js?v=1796500060"));

  // 2. Pure-DOM verification on ui_chrome.js pack badge helpers (zero innerHTML / XSS-safe)
  const chromeSrc = fs.readFileSync(path.resolve("domains/portal/www/js/ui_chrome.js"), "utf8");
  const packHelperStart = chromeSrc.indexOf("export function isPackNodeSealed(");
  assert.ok(packHelperStart !== -1, "ui_chrome.js must export isPackNodeSealed");
  const packHelperSrc = chromeSrc.slice(packHelperStart);
  assert.equal(/\binnerHTML\b|\bouterHTML\b|\bon[a-z]+\s*=/i.test(packHelperSrc), false, "Pack helpers must use pure DOM only");

  assert.equal(isPackNodeSealed(null), false);
  assert.equal(isPackNodeSealed({ pack_seal: {} }), false);
  assert.equal(isPackNodeSealed({ pack_seal: { pack_id: "acme.billing" } }), true);

  const prevDoc = globalThis.document;
  const { doc } = makeBatch3RealDom();
  globalThis.document = doc;
  try {
    assert.equal(createPackSealBadgeEl(null, false), null);
    const verifiedEl = createPackSealBadgeEl(
      { pack_id: "acme.billing", publisher_id: "acme", pack_version: "1.0.0", suite_id: "cnsa2-mldsa87-sha512" },
      false
    );
    assert.ok(verifiedEl);
    assert.equal(verifiedEl.children.length, 0, "Badge must contain pure text nodes only");
    assert.equal(verifiedEl.dataset.packStatus, "verified");
    assert.equal(verifiedEl.dataset.packId, "acme.billing");
    assert.ok(verifiedEl.textContent.includes("Sealed (acme.billing)"));

    const xssBadge = createPackSealBadgeEl(
      { pack_id: "<img src=x onerror=alert(1)>", publisher_id: "<script>alert(2)</script>" },
      true
    );
    assert.ok(xssBadge);
    assert.equal(xssBadge.children.length, 0, "XSS strings must never create DOM child elements");
    assert.equal(xssBadge.dataset.packStatus, "tampered");
    assert.ok(xssBadge.textContent.includes("Tampered: <img src=x onerror=alert(1)>"));
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
  }

  // 3. dispatchPortalWsEvent handles PACK_TAMPERED and updates bus state
  const bus = new EventBus();
  const emitted = [];
  bus.on("pack:tampered", (ev) => emitted.push(ev));
  dispatchPortalWsEvent(
    {
      type: "PACK_TAMPERED",
      class_path: "acme.billing.sync",
      pack_id: "acme.billing",
      reason: "node_digest_mismatch",
      timestamp: 1797000000
    },
    bus,
    { principalId: "principal_operator", capabilities: [] }
  );
  assert.equal(emitted.length, 1);
  assert.equal(emitted[0].class_path, "acme.billing.sync");
  assert.equal(emitted[0].pack_id, "acme.billing");
  const tamperedMap = bus.getState("tamperedPackNodes", {});
  assert.equal(tamperedMap["acme.billing.sync"]?.reason, "node_digest_mismatch");

  // 4. Sealed-node pure-DOM slots and edit/lock/clone/edge guards in Studio & Class Explorer
  const gbSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_b_workflows.js"), "utf8");
  const cxSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/class_explorer.js"), "utf8");
  assert.ok(gbSrc.includes("createPackSealBadgeEl") && gbSrc.includes("isPackNodeSealed"));
  assert.ok(gbSrc.includes("wf-pack-seal-slot") && gbSrc.includes("wf-pack-icon-slot"));
  assert.ok(gbSrc.includes("#wf-toggle-lock-btn") && gbSrc.includes("#wf-clone-tpl-btn"));
  assert.ok(gbSrc.includes("bus.on(\"pack:tampered\""));

  assert.ok(cxSrc.includes("createPackSealBadgeEl") && cxSrc.includes("isPackNodeSealed"));
  assert.ok(cxSrc.includes("cx-pack-seal-slot") && cxSrc.includes("cx-pack-slot"));
  assert.ok(cxSrc.includes("cx-edge-toggle-src-lock") && cxSrc.includes("cx-edge-delete"));
  assert.ok(cxSrc.includes("bus.on(\"pack:tampered\""));
});


test("Batch 9B: Dual-mode EdgeClient OIDC/Schnorr auth, session_revoked WS dispatch, flock_auth.js pure-DOM & ?v=1796500060", async () => {
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  const bootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/portal_boot.js"), "utf8");
  const edgeSrc = fs.readFileSync(path.resolve("domains/portal/www/js/crypto_edge.js"), "utf8");
  const coreSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/core_rooms_admin.js"), "utf8");
  const flockAuthSrc = fs.readFileSync(path.resolve("sdk/web/flock_auth.js"), "utf8");

  assert.ok(idxHtml.includes("portal_boot.js?v=1796500060"), "index.html must use ?v=1796500060");
  assert.equal(idxHtml.includes("1796500029"), false, "index.html must not have stale ?v=1796500029");
  assert.ok(idxHtml.includes("id=\"sso-login-btn\"") && idxHtml.includes("id=\"sso-logout-btn\"") && idxHtml.includes("id=\"sso-gate-overlay\"") && idxHtml.includes("id=\"dmz-auth-badge\""));
  assert.ok(bootSrc.includes("await client.initAuth()") && bootSrc.includes("auth:session_revoked"));
  assert.ok(coreSrc.includes("buildWsAuthFrame") && coreSrc.includes("session_revoked"));
  assert.ok(edgeSrc.includes("credentials: \"omit\"") && edgeSrc.includes("X-Flock-CSRF"));
  assert.equal(flockAuthSrc.includes(".innerHTML") || flockAuthSrc.includes(".outerHTML"), false);
  assert.equal(/\b(?:alert|confirm|prompt)\s*\(/.test(flockAuthSrc), false);

  const origFetch = globalThis.fetch;
  const origLocalStorageDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const memStore = new Map();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k) => (memStore.has(k) ? memStore.get(k) : null),
      setItem: (k, v) => memStore.set(k, String(v)),
      removeItem: (k) => memStore.delete(k)
    }
  });

  try {
    // 1. OIDC authenticated mode: zero eager keygen, X-Flock-CSRF + credentials: same-origin, WS mode: session
    const calls1 = [];
    let nextApiStatus = 200;
    globalThis.fetch = async (url, init) => {
      calls1.push({ url: String(url), init });
      if (String(url) === "/auth/oidc/session") {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: "ok",
            authenticated: true,
            auth_mode: "oidc",
            oidc_enabled: true,
            disable_legacy_schnorr: true,
            principal_id: "ident_oidc_alice",
            role: "member",
            display_name: "Alice",
            csrf_token: "csrf_tok_abc",
            suite: "cnsa2-mldsa87-sha512"
          })
        };
      }
      return {
        ok: nextApiStatus >= 200 && nextApiStatus < 300,
        status: nextApiStatus,
        json: async () => (nextApiStatus === 200 ? { status: "ok", result: { rooms: [] } } : { status: "error", error: "Session expired" })
      };
    };

    const c1 = new EdgeClient();
    const auth1 = await c1.initAuth();
    assert.equal(auth1.authMode, "oidc");
    assert.equal(c1.authMode, "oidc");
    assert.equal(c1.privHex, "", "OIDC mode must not generate a Schnorr private key");
    assert.equal(c1.npub, "", "OIDC mode must not populate npub");
    assert.equal(c1.canAuthenticateWs(), true);
    assert.deepEqual(c1.buildWsAuthFrame("ws.connect"), { type: "auth", mode: "session", csrf_token: "csrf_tok_abc" });

    await c1.call("room/public/list", {});
    const apiCall1 = calls1.find((c) => c.url === "/api/edge/room/public/list");
    assert.ok(apiCall1, "expected /api/edge/room/public/list fetch");
    assert.equal(apiCall1.init.credentials, "same-origin");
    assert.equal(apiCall1.init.headers["X-Flock-CSRF"], "csrf_tok_abc");
    assert.equal(apiCall1.init.headers["X-Flock-Npub"], undefined);
    assert.equal(JSON.parse(apiCall1.init.body).nostr_event, undefined);

    let expiredFired = false;
    c1._onSessionExpired = () => { expiredFired = true; };
    nextApiStatus = 401;
    await c1.call("room/public/create", { name: "x" });
    assert.equal(expiredFired, true);
    assert.equal(c1.authMode, "unauthenticated");

    // 2. OIDC-only unauthenticated: blocks API/WS and skips Schnorr keygen
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      json: async () => ({
        status: "ok",
        authenticated: false,
        auth_mode: "oidc",
        oidc_enabled: true,
        disable_legacy_schnorr: true
      })
    });
    memStore.clear();
    const c2 = new EdgeClient();
    await c2.initAuth();
    assert.equal(c2.authMode, "unauthenticated");
    assert.equal(c2.privHex, "");
    assert.equal(c2.canAuthenticateWs(), false);
    assert.throws(() => c2.buildWsAuthFrame("ws.connect"), /Authentication required/);
    await assert.rejects(() => c2.call("room/public/list", {}), /Authentication required/);

    // 3. 404 fallback (gateway with OIDC routes disabled): enters Schnorr mode with credentials: omit
    const calls3 = [];
    globalThis.fetch = async (url, init) => {
      calls3.push({ url: String(url), init });
      if (String(url) === "/auth/oidc/session") {
        return { ok: false, status: 404, json: async () => ({}) };
      }
      return { ok: true, status: 200, json: async () => ({ status: "ok", result: { ok: true } }) };
    };
    memStore.clear();
    const c3 = new EdgeClient();
    await c3.initAuth();
    assert.equal(c3.authMode, "schnorr");
    assert.match(c3.npub, /^npub1/);
    const wsFrame3 = c3.buildWsAuthFrame("ws.connect");
    assert.equal(wsFrame3.type, "auth");
    assert.equal(wsFrame3.mode, undefined);
    assert.ok(wsFrame3.nostr_event && wsFrame3.npub);
    await c3.call("room/public/list", {});
    const apiCall3 = calls3.find((c) => c.url === "/api/edge/room/public/list");
    assert.equal(apiCall3.init.credentials, "omit");
    assert.ok(apiCall3.init.headers["X-Flock-Npub"]);
    assert.ok(JSON.parse(apiCall3.init.body).nostr_event);

    // 4. dispatchPortalWsEvent handles session_revoked
    const bus = new EventBus();
    let revokedCount = 0;
    bus.on("auth:session_revoked", () => { revokedCount++; });
    const resRev = dispatchPortalWsEvent({ type: "session_revoked", reason: "Session revoked" }, bus, c1);
    assert.deepEqual(resRev, { handled: true, authenticated: false });
    assert.equal(revokedCount, 1);
    assert.equal(bus.getState("wsConnected"), false);
  } finally {
    globalThis.fetch = origFetch;
    if (origLocalStorageDesc) Object.defineProperty(globalThis, "localStorage", origLocalStorageDesc);
    else delete globalThis.localStorage;
  }
});

test("Batch 9B Finding #11: EdgeClient & FlockAuth fail closed on 5xx, reset on 401, and reject unsafe end_session_url", async () => {
  const origFetch = globalThis.fetch;
  const origWindowDesc = Object.getOwnPropertyDescriptor(globalThis, "window");
  const origLocalStorageDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");

  const memStore = new Map();
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (k) => (memStore.has(k) ? memStore.get(k) : null),
      setItem: (k, v) => memStore.set(k, String(v)),
      removeItem: (k) => memStore.delete(k)
    }
  });

  try {
    // 1. EdgeClient HTTP 503 fails closed -> "unauthenticated", zero localStorage keygen
    globalThis.fetch = async () => ({ ok: false, status: 503, json: async () => ({ error: "unavailable" }) });
    const c503 = new EdgeClient();
    const res503 = await c503.initAuth();
    assert.equal(res503.authMode, "unauthenticated");
    assert.equal(c503.authMode, "unauthenticated");
    assert.equal(c503.privHex, "");
    assert.equal(memStore.size, 0);
    assert.equal(c503.canAuthenticateWs(), false);

    // 2. EdgeClient network error fails closed -> "unauthenticated", zero localStorage keygen
    globalThis.fetch = async () => { throw new Error("network down"); };
    const cNet = new EdgeClient();
    const resNet = await cNet.initAuth();
    assert.equal(resNet.authMode, "unauthenticated");
    assert.equal(cNet.privHex, "");
    assert.equal(memStore.size, 0);

    // 3. EdgeClient.logoutOidc enforces strict https:// end_session_url
    assert.equal(isSafeHttpsLogoutUrl("https://idp.enterprise.example/logout?x=1"), true);
    assert.equal(isSafeHttpsLogoutUrl("javascript:alert(1)"), false);
    assert.equal(isSafeHttpsLogoutUrl("http://evil.example/logout"), false);

    let assignedUrls = [];
    let reloadCount = 0;
    Object.defineProperty(globalThis, "window", {
      configurable: true,
      value: {
        location: {
          assign: (u) => assignedUrls.push(u),
          reload: () => { reloadCount++; }
        }
      }
    });

    for (const badUrl of ["javascript:alert(1)", "http://evil.example/logout", "data:text/html,hi"]) {
      assignedUrls = [];
      reloadCount = 0;
      globalThis.fetch = async () => ({
        ok: true,
        status: 200,
        json: async () => ({ status: "ok", logged_out: true, end_session_url: badUrl })
      });
      const cl = new EdgeClient();
      cl.authMode = "oidc";
      cl.csrfToken = "csrf_lo";
      await cl.logoutOidc();
      assert.equal(assignedUrls.length, 0, `Must block unsafe end_session_url: ${badUrl}`);
      assert.equal(reloadCount, 1);
    }

    assignedUrls = [];
    reloadCount = 0;
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      json: async () => ({ status: "ok", logged_out: true, end_session_url: "https://idp.enterprise.example/logout?x=1" })
    });
    const clOk = new EdgeClient();
    clOk.authMode = "oidc";
    clOk.csrfToken = "csrf_ok";
    await clOk.logoutOidc();
    assert.deepEqual(assignedUrls, ["https://idp.enterprise.example/logout?x=1"]);

    // 4. sdk/web/flock_auth.js (FlockAuth): 503 fail-closed, 404 Schnorr fallback, 401 reset, https:// logout guard
    const flockAuthSrc = fs.readFileSync(
      path.resolve(process.cwd(), "sdk/web/flock_auth.js"),
      "utf8"
    );

    const makeFlockAuthSandbox = (fetchFn) => {
      const store = new Map();
      const locAssigned = [];
      let locReloaded = 0;
      const bodyChildren = [];
      const doc = {
        readyState: "complete",
        body: { appendChild: (el) => bodyChildren.push(el) },
        getElementById: () => null,
        addEventListener: () => {},
        createElement: (tag) => {
          const el = {
            tagName: tag.toUpperCase(),
            children: [],
            listeners: {},
            style: {},
            setAttribute: () => {},
            appendChild: (c) => { el.children.push(c); return c; },
            addEventListener: (ev, fn) => { el.listeners[ev] = fn; }
          };
          return el;
        }
      };
      const win = {
        _flockFetchIntercepted: false,
        fetch: fetchFn,
        Headers,
        URL,
        crypto: globalThis.crypto,
        localStorage: {
          getItem: (k) => (store.has(k) ? store.get(k) : null),
          setItem: (k, v) => store.set(k, String(v)),
          removeItem: (k) => store.delete(k)
        },
        location: {
          pathname: "/apps/credits",
          search: "",
          assign: (u) => locAssigned.push(u),
          reload: () => { locReloaded++; }
        },
        document: doc
      };
      win.window = win;
      vm.runInNewContext(flockAuthSrc, win);
      return {
        win,
        store,
        bodyChildren,
        getAssigned: () => locAssigned,
        getReloaded: () => locReloaded
      };
    };

    // 4a. HTTP 503 fails closed to unauthenticated, writes 0 keys, and clears _authPromise for retries
    let probeStatus = 503;
    const sb1 = makeFlockAuthSandbox(async (url) => {
      if (String(url) === "/auth/oidc/session") {
        if (probeStatus === "throw") throw new Error("net fail");
        return { ok: false, status: probeStatus, json: async () => ({}) };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    });
    const mode503 = await sb1.win.FlockAuth.initAuth();
    assert.equal(mode503, "unauthenticated");
    assert.equal(sb1.store.size, 0);
    assert.equal(sb1.win.FlockAuth._authPromise, null);

    probeStatus = "throw";
    const modeThrow = await sb1.win.FlockAuth.initAuth();
    assert.equal(modeThrow, "unauthenticated");
    assert.equal(sb1.store.size, 0);

    // 4b. Retry after transient failure with 404 cleanly enters schnorr mode
    probeStatus = 404;
    const mode404 = await sb1.win.FlockAuth.initAuth();
    assert.equal(mode404, "schnorr");
    assert.match(sb1.win.FlockAuth.npub, /^npub1/);

    // 4c. OIDC 401 resets csrfToken, authMode, and _authPromise + logout URL checks
    let logoutUrl = "javascript:alert(1)";
    let apiStatus = 200;
    const sb2 = makeFlockAuthSandbox(async (url) => {
      if (String(url) === "/auth/oidc/session") {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            status: "ok",
            authenticated: true,
            oidc_enabled: true,
            disable_legacy_schnorr: true,
            principal_id: "ident_oidc_vm",
            display_name: "VM Alice",
            csrf_token: "csrf_vm"
          })
        };
      }
      if (String(url) === "/auth/oidc/logout") {
        return { ok: true, status: 200, json: async () => ({ logged_out: true, end_session_url: logoutUrl }) };
      }
      return { ok: apiStatus === 200, status: apiStatus, json: async () => ({}) };
    });
    await sb2.win.FlockAuth.initAuth();
    assert.equal(sb2.win.FlockAuth.authMode, "oidc");
    assert.equal(sb2.win.FlockAuth.csrfToken, "csrf_vm");

    // Mount bar and click Sign Out with javascript: -> must reload, never assign
    await new Promise((r) => setTimeout(r, 10));
    const pill = sb2.bodyChildren[0];
    const outBtn = pill && pill.children && pill.children.find((c) => c.id === "flock-sdk-logout-btn");
    assert.ok(outBtn, "expected Sign Out button in FlockAuth pill");
    await outBtn.listeners.click();
    assert.equal(sb2.getAssigned().length, 0);
    assert.equal(sb2.getReloaded(), 1);

    logoutUrl = "https://idp.enterprise.example/logout";
    await outBtn.listeners.click();
    assert.deepEqual(sb2.getAssigned(), ["https://idp.enterprise.example/logout"]);

    // 401 on intercepted /api/apps/* resets state cleanly
    apiStatus = 401;
    const apiResp = await sb2.win.fetch("/api/apps/credits/balance", { method: "POST", body: "{}" });
    assert.equal(apiResp.status, 401);
    assert.equal(sb2.win.FlockAuth.authMode, "unauthenticated");
    assert.equal(sb2.win.FlockAuth.csrfToken, "");
    assert.equal(sb2.win.FlockAuth._authPromise, null);
  } finally {
    globalThis.fetch = origFetch;
    if (origWindowDesc) Object.defineProperty(globalThis, "window", origWindowDesc);
    else delete globalThis.window;
    if (origLocalStorageDesc) Object.defineProperty(globalThis, "localStorage", origLocalStorageDesc);
    else delete globalThis.localStorage;
  }
});

test("Batch 10A: Enterprise Portal navigation RBAC, pure-DOM SVG factory, Guardrail 2 labels, & ?v=1796500060", async () => {
  const { buildNavigationTree } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");
  const { createSvgIcon, iconSpanHtml } = await import("../domains/portal/www/js/svg_icons.js?v=1796500060");

  // 1. Uniform ?v=1796500060 across all Portal HTML/JS/CSS & zero stale cache-busters or ops_dark_fallback
  for (const fp of listPortalFiles()) {
    const src = fs.readFileSync(fp, "utf8");
    assert.ok(!src.includes("1796500030"), `Stale ?v=1796500030 reference in ${fp}`);
    assert.ok(!src.includes("1796500031"), `Stale ?v=1796500031 reference in ${fp}`);
    assert.ok(!src.includes("1796500032"), `Stale ?v=1796500032 reference in ${fp}`);
    assert.ok(!src.includes("ops_dark_fallback"), `Removed ops_dark_fallback reference in ${fp}`);
    assert.ok(!src.includes("ent-ops-dark-fallback"), `Removed ent-ops-dark-fallback reference in ${fp}`);
  }
  const entHtml = fs.readFileSync(path.resolve("domains/portal/www/enterprise.html"), "utf8");
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  const entCss = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
  const tokCss = fs.readFileSync(path.resolve("domains/portal/www/css/portal_tokens.css"), "utf8");
  assert.ok(!entHtml.includes("1796500031"));
  assert.ok(!entCss.includes("ent-ops-dark-fallback"));
  assert.ok(!tokCss.includes("ent-ops-dark-fallback"));
  assert.ok(idxHtml.includes('data-theme="workspace"'), "index.html must explicitly set data-theme=workspace");
  assert.ok(idxHtml.includes("portal_tokens.css?v=1796500060"), "index.html must load portal_tokens.css?v=1796500060");
  assert.ok(entHtml.includes("portal_tokens.css?v=1796500060"));
  assert.ok(entHtml.includes("enterprise_shell.css?v=1796500060"));
  assert.ok(entHtml.includes("theme_init.js?v=1796500060"));
  assert.ok(entHtml.includes("enterprise_boot.js?v=1796500060"));

  // 2. Guardrail 2 static concise labels
  const entBootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/enterprise_boot.js"), "utf8");
  assert.ok(entHtml.includes(">My Profile<"), "enterprise.html profile modal must use static 'My Profile' title");
  assert.ok(entBootSrc.includes('"Enterprise SSO"') && entBootSrc.includes('"Local Auth"'));
  assert.equal(entHtml.includes("CNSA 2.0 SSO"), false);
  assert.equal(entBootSrc.includes("CNSA 2.0 SSO"), false);

  // 3. Semantic token migration guard on pure shell & chrome JS
  for (const rel of [
    "domains/portal/www/js/ui_chrome.js",
    "domains/portal/www/js/enterprise_shell.js",
    "domains/portal/www/js/enterprise_boot.js"
  ]) {
    const src = fs.readFileSync(path.resolve(rel), "utf8");
    for (const badHex of ["#38bdf8", "#6ee7b7", "#fca5a5", "#a5b4fc", "#fcd34d", "#f8fafc", "#e2e8f0"]) {
      assert.equal(src.includes(badHex), false, `${rel} must not hardcode dark-only literal ${badHex}`);
    }
  }

  // 4. buildNavigationTree RBAC pruning, disabled exclusion, & commercial pack auto-registration
  const sampleMods = [
    {
      class_path: "ui.room.list",
      title: "Rooms List",
      enabled: true,
      required_cap: "ui.room.list",
      order_idx: 10,
      nav: { section: "workspace", section_label: "Workspace", section_order: 10, page: "rooms", page_label: "Rooms & Chat", page_icon: "message-square", page_order: 10, layout: "master_detail", role: "master" }
    },
    {
      class_path: "ui.room.chat",
      title: "Chat Stream",
      enabled: true,
      required_cap: "ui.room.chat",
      order_idx: 20,
      nav: { section: "workspace", section_label: "Workspace", section_order: 10, page: "rooms", page_label: "Rooms & Chat", page_icon: "message-square", page_order: 10, layout: "master_detail", role: "primary" }
    },
    {
      class_path: "ui.system.logs",
      title: "System Logs",
      enabled: true,
      required_cap: "ui.system.logs",
      order_idx: 190,
      nav: { section: "administration", section_label: "Administration", section_order: 50, page: "logs", page_label: "System Logs", page_icon: "file-text", page_order: 50, layout: "single", role: "primary" }
    },
    {
      class_path: "ui.system.disabled_mod",
      title: "Disabled Mod",
      enabled: false,
      required_cap: "ui.room.list",
      order_idx: 30,
      nav: { section: "administration", section_label: "Administration", section_order: 50, page: "disabled", page_label: "Disabled", page_icon: "box", page_order: 60, layout: "single", role: "primary" }
    },
    {
      class_path: "acme.billing.ui_ledger",
      title: "Billing Ledger",
      domain: "acme_billing",
      enabled: true,
      required_cap: "ui.acme.billing",
      order_idx: 5
    }
  ];

  const guestTree = buildNavigationTree(sampleMods, ["ui.room.list", "ui.room.chat"], []);
  assert.equal(guestTree.sections.length, 1, "Guest must see only authorized Workspace section");
  assert.equal(guestTree.sections[0].id, "workspace");
  assert.equal(guestTree.pageMap.has("logs"), false);
  assert.equal(guestTree.pageMap.has("auto_acme_billing_ui_ledger"), false);

  const adminTree = buildNavigationTree(sampleMods, ["*"], []);
  assert.ok(adminTree.pageMap.has("rooms") && adminTree.pageMap.has("logs"));
  assert.equal(adminTree.pageMap.has("disabled"), false, "Disabled modules must be excluded");
  assert.ok(adminTree.pageMap.has("auto_acme_billing_ui_ledger"), "Commercial module without nav must auto-register");
  assert.equal(adminTree.pageMap.get("logs").opsDarkFallback, undefined);

  // 5. Pure-DOM createSvgIcon & iconSpanHtml
  const prevDoc = globalThis.document;
  try {
    const mkNsNode = (ns, tag) => {
      const attrs = {};
      const children = [];
      return {
        namespaceURI: ns,
        tagName: tag,
        attrs,
        children,
        setAttribute(k, v) { attrs[k] = String(v); },
        appendChild(ch) { children.push(ch); return ch; }
      };
    };
    globalThis.document = { createElementNS: mkNsNode };
    const svg = createSvgIcon("shield-check", { size: 18, ariaLabel: "Verified" });
    assert.ok(svg);
    assert.equal(svg.namespaceURI, "http://www.w3.org/2000/svg");
    assert.equal(svg.tagName, "svg");
    assert.equal(svg.attrs.width, "18");
    assert.equal(svg.attrs["aria-label"], "Verified");
    assert.ok(svg.children.length >= 2);
  } finally {
    if (prevDoc === undefined) delete globalThis.document; else globalThis.document = prevDoc;
  }
  const spanHtml = iconSpanHtml("search", { size: 14 });
  assert.ok(spanHtml.includes('data-ico="search"'));
  assert.equal(spanHtml.includes("<svg"), false);
  assert.equal(spanHtml.includes("data:image/svg+xml"), false);
});

test("Batch 10B: Run History -> Studio auto-load, Global Wingman Drawer, Phase 2 Tokens/SVGs, & Workspace parity", async () => {
  const {
    buildNavigationTree,
    EnterpriseShellManager
  } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");
  const {
    createWorkflowDirectoryModule,
    createWorkflowDagCanvasModule
  } = await import("../domains/portal/www/js/modules/group_b_workflows.js?v=1796500060");
  const {
    createWorkflowRunMonitorModule
  } = await import("../domains/portal/www/js/modules/wf_inspector_monitors.js?v=1796500060");

  // Shared minimal DOM + localStorage harness for mounting both pure-DOM and innerHTML modules
  const prevDocDesc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevWinDesc = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevRafDesc = Object.getOwnPropertyDescriptor(globalThis, "requestAnimationFrame");

  const lsStore = new Map();
  const mockLs = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => { lsStore.set(k, String(v)); },
    removeItem: (k) => { lsStore.delete(k); }
  };

  function makeClassList(el) {
    const set = new Set();
    const syncFromStr = (str) => {
      set.clear();
      for (const p of String(str || "").split(/\s+/)) if (p) set.add(p);
    };
    return {
      _syncFromStr: syncFromStr,
      add(...cls) { cls.forEach(c => { if (c) set.add(c); }); },
      remove(...cls) { cls.forEach(c => set.delete(c)); },
      toggle(c, force) {
        if (force === true) { set.add(c); return true; }
        if (force === false) { set.delete(c); return false; }
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c);
        return true;
      },
      contains: (c) => set.has(c),
      toString: () => Array.from(set).join(" ")
    };
  }

  function makeEl(tagName = "div", ns = null) {
    const listeners = new Map();
    const attrs = {};
    let _innerHtml = "";
    const parsedNodes = [];
    const el = {
      tagName: String(tagName || "div").toUpperCase(),
      namespaceURI: ns,
      children: [],
      childNodes: [],
      dataset: {},
      style: {},
      attrs,
      parentNode: null,
      isConnected: true,
      value: "",
      checked: false,
      disabled: false,
      scrollTop: 0,
      textContent: "",
      classList: null,
      get className() { return el.classList.toString(); },
      set className(v) { el.classList._syncFromStr(v); },
      get id() { return attrs.id || ""; },
      set id(v) { attrs.id = String(v); },
      get innerHTML() { return _innerHtml; },
      set innerHTML(html) {
        _innerHtml = String(html || "");
        el.children.length = 0;
        el.childNodes.length = 0;
        parsedNodes.length = 0;
        const tagRe = /<([a-zA-Z0-9_-]+)([^>]*)>/g;
        let m;
        while ((m = tagRe.exec(_innerHtml)) !== null) {
          const c = makeEl(m[1]);
          const attrText = m[2] || "";
          const idM = attrText.match(/\bid\s*=\s*["']([^"']+)["']/);
          if (idM) c.id = idM[1];
          const clsM = attrText.match(/\bclass\s*=\s*["']([^"']+)["']/);
          if (clsM) c.className = clsM[1];
          const dataRe = /\bdata-([a-zA-Z0-9-]+)\s*=\s*["']([^"']*)["']/g;
          let dm;
          while ((dm = dataRe.exec(attrText)) !== null) {
            const camel = dm[1].replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
            c.dataset[camel] = dm[2];
          }
          parsedNodes.push(c);
        }
      },
      setAttribute(k, v) {
        attrs[k] = String(v);
        if (k === "class") el.className = v;
        if (k === "id") el.id = v;
        if (k.startsWith("data-")) {
          const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
          el.dataset[camel] = String(v);
        }
      },
      getAttribute: (k) => (k in attrs ? attrs[k] : null),
      appendChild(child) {
        if (!child) return child;
        if (child.tagName === "#FRAGMENT" && Array.isArray(child.children)) {
          const list = child.children.slice();
          child.children.length = 0;
          list.forEach(ch => el.appendChild(ch));
          return child;
        }
        child.parentNode = el;
        el.children.push(child);
        el.childNodes.push(child);
        return child;
      },
      append(...items) { items.forEach(x => { if (x && typeof x === "object") el.appendChild(x); }); },
      replaceChildren(...items) {
        el.children.length = 0;
        el.childNodes.length = 0;
        parsedNodes.length = 0;
        items.forEach(x => el.appendChild(x));
      },
      remove() {
        if (el.parentNode && Array.isArray(el.parentNode.children)) {
          const idx = el.parentNode.children.indexOf(el);
          if (idx >= 0) el.parentNode.children.splice(idx, 1);
        }
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener(type, fn) {
        if (!listeners.has(type)) return;
        listeners.set(type, listeners.get(type).filter(f => f !== fn));
      },
      async dispatchEvent(ev) {
        const list = listeners.get(ev.type) || [];
        const evt = { preventDefault() {}, stopPropagation() {}, currentTarget: el, target: el, ...ev };
        for (const fn of list) await fn(evt);
      },
      getBoundingClientRect: () => ({ top: 40, right: 300, bottom: 70, left: 20, width: 280, height: 30 }),
      closest(sel) {
        let cur = el;
        while (cur) {
          if (matchesSimpleSelector(cur, sel)) return cur;
          cur = cur.parentNode;
        }
        return null;
      },
      querySelectorAll(sel) {
        const out = [];
        const parts = String(sel).split(",").map(s => s.trim()).filter(Boolean);
        const matchAny = (node) => parts.some(p => matchesSimpleSelector(node, p));
        const seen = new Set();
        const visit = (node) => {
          if (!node || seen.has(node)) return;
          seen.add(node);
          if (node !== el && matchAny(node)) out.push(node);
          for (const ch of node.children || []) visit(ch);
          if (node === el) {
            for (const pn of parsedNodes) {
              if (!seen.has(pn)) {
                seen.add(pn);
                if (matchAny(pn)) out.push(pn);
              }
            }
          }
        };
        visit(el);
        return out;
      },
      querySelector(sel) {
        return el.querySelectorAll(sel)[0] || null;
      }
    };
    el.classList = makeClassList(el);
    return el;
  }

  function matchesSimpleSelector(node, sel) {
    if (!node || !sel) return false;
    if (sel.startsWith("#")) return node.id === sel.slice(1);
    if (sel.startsWith(".")) return node.classList && node.classList.contains(sel.slice(1));
    const attrM = sel.match(/^\[([a-zA-Z0-9_-]+)(?:=["']([^"']*)["'])?\]$/);
    if (attrM) {
      const k = attrM[1];
      const val = k.startsWith("data-")
        ? node.dataset?.[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())]
        : node.getAttribute?.(k);
      if (attrM[2] !== undefined) return String(val) === attrM[2];
      return val !== undefined && val !== null;
    }
    const tagAttrM = sel.match(/^([a-zA-Z0-9_-]+)\[data-ico\]$/);
    if (tagAttrM) return node.tagName === tagAttrM[1].toUpperCase() && Boolean(node.dataset?.ico);
    return node.tagName === sel.toUpperCase();
  }

  const mockBody = makeEl("body");
  const mockDocEl = makeEl("html");
  const mockDoc = {
    title: "FlockV",
    hidden: false,
    body: mockBody,
    documentElement: mockDocEl,
    createElement: (tag) => makeEl(tag),
    createElementNS: (ns, tag) => makeEl(tag, ns),
    createDocumentFragment: () => makeEl("#FRAGMENT"),
    createTextNode: (txt) => ({ nodeType: 3, textContent: String(txt || "") }),
    addEventListener() {},
    removeEventListener() {},
    querySelector: (sel) => mockBody.querySelector(sel),
    querySelectorAll: (sel) => mockBody.querySelectorAll(sel),
    getElementById: (id) => mockBody.querySelector(`#${id}`)
  };
  const mockWin = {
    location: { hash: "" },
    history: { replaceState(_s, _t, url) { mockWin.location.hash = String(url || ""); } },
    innerWidth: 1280,
    innerHeight: 800,
    addEventListener() {},
    removeEventListener() {}
  };

  Object.defineProperty(globalThis, "document", { value: mockDoc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "window", { value: mockWin, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: mockLs, configurable: true, writable: true });
  Object.defineProperty(globalThis, "requestAnimationFrame", { value: (cb) => setTimeout(cb, 0), configurable: true, writable: true });

  try {
    // ── 1. Run History -> Workflow Studio Auto-Load & Trace Preservation ──
    const wfAlpha = {
      class_path: "news.pipeline.sync",
      workflow_id: "wf_news_sync",
      title: "News Sync",
      domain: "news",
      tier: "composite",
      steps_json: [{ id: "step_a", type: "workflow_call", workflow: "news.fetch" }],
      input_schema: { type: "object", properties: {} },
      output_schema: { type: "object", properties: {} }
    };
    const wfTarget = {
      class_path: "system.mode.set",
      workflow_id: "wf_mode_set",
      title: "Set Mode",
      domain: "system",
      tier: "primitive",
      steps_json: [{ id: "step_mode", type: "database_execute", query: "SELECT 1" }],
      input_schema: { type: "object", properties: {} },
      output_schema: { type: "object", properties: {} }
    };
    const targetRun = {
      run_id: "run_b10b_target",
      class_path: "system.mode.set",
      workflow_tag: "system.mode.set",
      status: "completed",
      executed_steps: ["step_mode"],
      steps_data: { step_mode: { status: "completed" } },
      updated_at: "2026-12-15T01:00:00Z"
    };

    const wfClient = {
      role: "admin",
      principalId: "principal_operator",
      async call(route, params) {
        if (route === "workflow/studio/list") {
          return { status: "ok", result: { workflows: [wfAlpha, wfTarget], classes: [], schemas: {} } };
        }
        if (route === "workflow/studio/list_runs") {
          if (params?.run_id === "run_b10b_target") {
            return { status: "ok", result: { runs: [{ ...targetRun, context_json: { steps: targetRun.steps_data } }] } };
          }
          return { status: "ok", result: { runs: [targetRun] } };
        }
        if (route === "system/domain/list") return { status: "ok", result: { domains: [{ domain: "system", title: "System" }, { domain: "news", title: "News" }] } };
        if (route === "system/mode/status") return { status: "ok", result: { available_modes: [], overrides: [] } };
        return { status: "ok", result: {} };
      },
      unwrapResult: (r) => r?.result
    };

    // 1a. RunMonitor clicking .rmon-debug-btn sets pendingWorkflowSelect, preserves activeRunTrace & switches to Studio
    const monBus = new EventBus();
    monBus.setState("activeWorkflow", wfAlpha);
    const switchedTabs = [];
    monBus.isModuleVisibleInActiveWorkspace = () => false;
    monBus.switchToModuleTab = (cp, tab) => { switchedTabs.push([cp, tab]); return true; };
    const monEl = makeEl("div");
    const rmon = createWorkflowRunMonitorModule({ client: wfClient, bus: monBus });
    rmon.mount(monEl);
    await new Promise(r => setTimeout(r, 25));
    const dbgBtn = monEl.querySelector(".rmon-debug-btn");
    assert.ok(dbgBtn, "Run Monitor must render .rmon-debug-btn 'Studio' action button");
    await dbgBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 25));
    assert.equal(monBus.getState("activeRunTrace")?.run_id, "run_b10b_target", "activeRunTrace must remain populated on click");
    assert.deepEqual(monBus.getState("pendingWorkflowSelect"), {
      workflowIdOrPath: "system.mode.set",
      preserveTrace: true,
      run_id: "run_b10b_target"
    });
    assert.equal(monBus.getState("activeWorkflowClassPath"), "system.mode.set");
    assert.deepEqual(switchedTabs[0], ["ui.workflow.dag_canvas", "workflow_studio"]);
    rmon.unmount();

    // 1b. Directory loadCatalog obeys pendingWorkflowSelect & does NOT revert to stale sticky workflow or wipe activeRunTrace
    const dirBus = new EventBus();
    dirBus.setState("activeWorkflow", wfAlpha);
    dirBus.setState("activeWorkflowClassPath", "news.pipeline.sync");
    dirBus.setState("activeRunTrace", targetRun);
    dirBus.setState("pendingWorkflowSelect", {
      workflowIdOrPath: "system.mode.set",
      preserveTrace: true,
      run_id: "run_b10b_target"
    });
    const dirEl = makeEl("div");
    const wfDir = createWorkflowDirectoryModule({ client: wfClient, bus: dirBus });
    wfDir.mount(dirEl);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(dirBus.getState("activeWorkflow")?.class_path, "system.mode.set", "Directory must auto-select target workflow over stale activeWorkflow");
    assert.equal(dirBus.getState("activeRunTrace")?.run_id, "run_b10b_target", "Directory auto-select must preserve activeRunTrace");
    assert.equal(dirBus.getState("pendingWorkflowSelect"), null, "pendingWorkflowSelect must be cleared once consumed");
    wfDir.unmount();

    // 1c. DAG Canvas also resolves mismatched trace workflow independently if mounted before Directory
    const dagBus = new EventBus();
    dagBus.setState("activeWorkflow", wfAlpha);
    dagBus.setState("activeRunTrace", targetRun);
    dagBus.setState("workflowCatalog", [wfAlpha, wfTarget]);
    const dagEl = makeEl("div");
    const dagMod = createWorkflowDagCanvasModule({ client: wfClient, bus: dagBus });
    dagMod.mount(dagEl);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(dagBus.getState("activeWorkflow")?.class_path, "system.mode.set", "DAG Canvas must self-hydrate matching workflow for activeRunTrace");
    assert.equal(dagBus.getState("activeRunTrace")?.run_id, "run_b10b_target");
    dagMod.unmount();

    // ── 2. Global Wingman Top-Bar Drawer Navigation & Persistence Across Pages ──
    const navMods = [
      {
        class_path: "ui.room.list",
        title: "Rooms",
        enabled: true,
        required_cap: "ui.room.list",
        order_idx: 10,
        nav: { section: "workspace", section_label: "Workspace", section_order: 10, page: "rooms", page_label: "Rooms", page_icon: "message-square", page_order: 10, layout: "master_detail", role: "master" }
      },
      {
        class_path: "ui.system.logs",
        title: "System Logs",
        enabled: true,
        required_cap: "ui.system.logs",
        order_idx: 50,
        nav: { section: "administration", section_label: "Administration", section_order: 50, page: "logs", page_label: "Logs", page_icon: "file-text", page_order: 50, layout: "single", role: "primary" }
      },
      {
        class_path: "ui.room.wingman",
        title: "Wingman AI",
        enabled: true,
        required_cap: "ui.room.wingman",
        order_idx: 35,
        nav: { section: "global", page: "wingman", role: "global_drawer", drawer_label: "Wingman", drawer_icon: "sparkles" }
      }
    ];
    const noWingmanTree = buildNavigationTree(navMods, ["ui.room.list", "ui.system.logs"], []);
    assert.equal(noWingmanTree.globalDrawers.length, 0, "Unauthorized roles must not receive global Wingman drawer");

    const authTree = buildNavigationTree(navMods, ["ui.room.list", "ui.system.logs", "ui.room.wingman"], []);
    assert.equal(authTree.globalDrawers.length, 1, "Authorized roles must route ui.room.wingman to globalDrawers");
    assert.equal(authTree.globalDrawers[0].class_path, "ui.room.wingman");
    assert.equal(authTree.pageMap.has("wingman"), false, "global_drawer must NOT create a separate page entry");

    const shellBus = new EventBus();
    const wingmanBtnEl = makeEl("button");
    const wingmanDrawerEl = makeEl("aside");
    const shell = new EnterpriseShellManager({
      client: {
        principalId: "principal_operator",
        capabilities: ["*"],
        uiModules: navMods,
        domains: []
      },
      bus: shellBus,
      shellEl: makeEl("div"),
      navEl: makeEl("nav"),
      stageEl: makeEl("main"),
      pageTitleEl: makeEl("h1"),
      pageSectionEl: makeEl("span"),
      pageActionsEl: makeEl("div"),
      drawerBackdropEl: makeEl("div"),
      drawerEl: makeEl("aside"),
      drawerTitleEl: makeEl("div"),
      drawerBodyEl: makeEl("div"),
      drawerCloseBtn: makeEl("button"),
      wingmanBtnEl,
      wingmanDrawerEl,
      wingmanTitleEl: makeEl("div"),
      wingmanBodyEl: makeEl("div"),
      wingmanCloseBtn: makeEl("button")
    });

    let wingmanMounts = 0;
    let wingmanUnmounts = 0;
    const noopFactory = () => ({ mount() {}, unmount() {} });
    shell.registerModule("ui.room.list", "flock.rooms", noopFactory);
    shell.registerModule("ui.system.logs", "flock.logs", noopFactory);
    shell.registerModule("ui.room.wingman", "flock.wingman", () => ({
      mount() { wingmanMounts++; },
      unmount() { wingmanUnmounts++; }
    }));

    shell.rebuildNavigation();
    assert.equal(wingmanBtnEl.style.display, "inline-flex", "Top-bar #ent-wingman-btn must be visible when authorized");
    assert.equal(shell.openWingmanDrawer(), true, "openWingmanDrawer() must succeed from Rooms page");
    assert.equal(wingmanMounts, 1);
    assert.equal(wingmanDrawerEl.classList.contains("open"), true);
    assert.equal(shellBus.isModuleVisibleInActiveWorkspace("ui.room.wingman"), true);

    // Switching to Administration -> Logs must keep global Wingman drawer open and mounted
    shell.navigateToPage("logs");
    assert.equal(shell.activePageId, "logs");
    assert.equal(shell.wingmanOpen, true, "Wingman drawer must remain open across page navigation");
    assert.equal(wingmanDrawerEl.classList.contains("open"), true);
    assert.equal(wingmanUnmounts, 0, "Wingman must NOT unmount when switching pages");
    shell.destroyWingmanDrawer();
    assert.equal(wingmanUnmounts, 1);

    // ── 3. Phase 2 Semantic Token, Pure-DOM, Shell CSS & Workspace Parity Audit ──
    const tokCss = fs.readFileSync(path.resolve("domains/portal/www/css/portal_tokens.css"), "utf8");
    const shellCss = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
    const entBootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/enterprise_boot.js"), "utf8");
    const definedVars = new Set(Array.from(tokCss.matchAll(/(--[a-zA-Z0-9_-]+)\s*:/g)).map(m => m[1]));

    // Softened light canvas/sidebar/borders & pre-10A workspace parity tokens
    assert.ok(tokCss.includes("--bg-canvas: #eef2f6"), "Light canvas must use softened slate #eef2f6");
    assert.ok(tokCss.includes("--bg-sidebar: #e8edf3"), "Light sidebar must use softened slate #e8edf3");
    assert.ok(tokCss.includes("--border: #cbd5e1"), "Light border must use muted slate #cbd5e1");
    assert.ok(tokCss.includes('[data-theme="workspace"]') && tokCss.includes("--accent: #6366f1"), "Workspace theme must preserve indigo #6366f1 accent");
    assert.ok(tokCss.includes("--bg-code: #0b0f19") && tokCss.includes("--dag-canvas-bg: #111827"), "Workspace theme must preserve pre-10A code & DAG canvas palette");

    // Ported base button/pill styles & global Wingman drawer styles in enterprise_shell.css
    assert.ok(shellCss.includes(".pnl-btn"), "enterprise_shell.css must style .pnl-btn");
    assert.ok(shellCss.includes(".pnl-btn.active"), "enterprise_shell.css must style .pnl-btn.active");
    assert.ok(shellCss.includes(".ent-wingman-drawer"), "enterprise_shell.css must style .ent-wingman-drawer");
    assert.equal(shellCss.includes(".ent-ops-dark-fallback"), false);

    // 8 Phase 2 JS files + enterprise_shell.css: zero hardcoded dark surface hexes & zero undefined CSS vars
    const darkSurfaceHexRe = /#(?:030712|020617|070b14|080c14|0b1120|0f172a|1e293b)\b/i;
    const phase2Files = [
      "domains/portal/www/js/modules/file_drop_utils.js",
      "domains/portal/www/js/modules/sdlc_studio.js",
      "domains/portal/www/js/modules/prompt_simulator.js",
      "domains/portal/www/js/modules/cognition_workpools.js",
      "domains/portal/www/js/modules/cognition_engines.js",
      "domains/portal/www/js/modules/data_graph_explorer.js",
      "domains/portal/www/js/modules/group_d_system_ops.js",
      "domains/portal/www/js/modules/class_explorer.js"
    ];
    for (const rel of [...phase2Files, "domains/portal/www/css/enterprise_shell.css"]) {
      const src = fs.readFileSync(path.resolve(rel), "utf8");
      assert.equal(darkSurfaceHexRe.test(src), false, `${rel} must not contain hardcoded dark surface hex colors`);
      for (const m of src.matchAll(/var\((--[a-zA-Z0-9_-]+)/g)) {
        assert.ok(definedVars.has(m[1]), `${rel} references undefined CSS token ${m[1]}`);
      }
    }

    // Pure-DOM strict check (zero innerHTML / outerHTML even in comments)
    for (const rel of [
      "domains/portal/www/js/theme_init.js",
      "domains/portal/www/js/svg_icons.js",
      "domains/portal/www/js/module_registry.js",
      "domains/portal/www/js/enterprise_shell.js",
      "domains/portal/www/js/enterprise_boot.js",
      "domains/portal/www/js/ui_chrome.js",
      "domains/portal/www/js/modules/cognition_engines.js",
      "domains/portal/www/js/modules/prompt_simulator.js",
      "domains/portal/www/js/modules/file_drop_utils.js",
      "domains/portal/www/js/modules/data_graph_explorer.js"
    ]) {
      const src = fs.readFileSync(path.resolve(rel), "utf8");
      assert.equal(/innerHTML|outerHTML/.test(src), false, `${rel} must not contain innerHTML/outerHTML`);
    }

    // Theme-change graph/diagram reactivity
    assert.ok(entBootSrc.includes('bus.emit("portal:theme:changed"'), "enterprise_boot.js must emit portal:theme:changed on theme switch");
    assert.ok(
      fs.readFileSync(path.resolve("domains/portal/www/js/modules/class_explorer.js"), "utf8").includes('"portal:theme:changed"'),
      "class_explorer.js must re-style Cytoscape on portal:theme:changed"
    );
    assert.ok(
      fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_d_system_ops.js"), "utf8").includes('"portal:theme:changed"'),
      "group_d_system_ops.js must re-render Topology Rings SVG on portal:theme:changed"
    );
  } finally {
    if (prevDocDesc) Object.defineProperty(globalThis, "document", prevDocDesc);
    else delete globalThis.document;
    if (prevWinDesc) Object.defineProperty(globalThis, "window", prevWinDesc);
    else delete globalThis.window;
    if (prevLsDesc) Object.defineProperty(globalThis, "localStorage", prevLsDesc);
    else delete globalThis.localStorage;
    if (prevRafDesc) Object.defineProperty(globalThis, "requestAnimationFrame", prevRafDesc);
    else delete globalThis.requestAnimationFrame;
  }
});

test("Batch 10B polish: exact class_path run resolution, brand/wingman SVGs, skill flex-expand, tree_navigator tokens & ?v=1796500060", async () => {
  const {
    findWorkflowByTarget,
    matchesRunToWorkflow,
    createWorkflowDirectoryModule,
    createWorkflowDagCanvasModule
  } = await import("../domains/portal/www/js/modules/group_b_workflows.js?v=1796500060");
  const {
    createWorkflowRunMonitorModule,
    createWorkflowApprovalsModule
  } = await import("../domains/portal/www/js/modules/wf_inspector_monitors.js?v=1796500060");
  const {
    SVG_ICON_PATHS,
    createSvgIcon,
    createFlockBrandMarkSvg
  } = await import("../domains/portal/www/js/svg_icons.js?v=1796500060");
  const { attachUniversalExpandButton } = await import("../domains/portal/www/js/ui_chrome.js?v=1796500060");

  const wfEngineList = {
    class_path: "cognition.engine.list",
    workflow_id: "wf_cognition_engine_list",
    tag: "list",
    domain: "cognition",
    title: "List Engines",
    tier: "primitive",
    steps_json: [{ id: "q_eng", type: "database_execute", query: "SELECT 1" }],
    input_schema: { type: "object", properties: {} },
    output_schema: { type: "object", properties: {} }
  };
  const wfProfileList = {
    class_path: "cognition.profile.list",
    workflow_id: "wf_cognition_profile_list",
    tag: "list",
    domain: "cognition",
    title: "List Profiles",
    tier: "primitive",
    steps_json: [{ id: "q_prof", type: "database_execute", query: "SELECT 2" }],
    input_schema: { type: "object", properties: {} },
    output_schema: { type: "object", properties: {} }
  };
  const wfArtGet = {
    class_path: "room.artifact.get",
    workflow_id: "wf_room_artifact_get",
    tag: "get",
    domain: "room",
    title: "Get Artifact",
    tier: "primitive",
    steps_json: [{ id: "g_art", type: "database_execute", query: "SELECT 3" }],
    input_schema: { type: "object", properties: {} },
    output_schema: { type: "object", properties: {} }
  };
  const wfTicketGet = {
    class_path: "tracker.ticket.get",
    workflow_id: "wf_tracker_ticket_get",
    tag: "get",
    domain: "tracker",
    title: "Get Ticket",
    tier: "primitive",
    steps_json: [{ id: "g_tkt", type: "database_execute", query: "SELECT 4" }],
    input_schema: { type: "object", properties: {} },
    output_schema: { type: "object", properties: {} }
  };
  const catalog = [wfEngineList, wfProfileList, wfArtGet, wfTicketGet];

  // 1a. Pure exact matching across same-suffix ("list" / "get") workflows
  assert.equal(findWorkflowByTarget(catalog, "cognition.profile.list"), wfProfileList);
  assert.equal(findWorkflowByTarget(catalog, "cognition.engine.list"), wfEngineList);
  assert.equal(findWorkflowByTarget(catalog, "tracker.ticket.get"), wfTicketGet);
  assert.equal(findWorkflowByTarget(catalog, "room.artifact.get"), wfArtGet);
  assert.equal(findWorkflowByTarget(catalog, "wf_cognition_profile_list"), wfProfileList);
  assert.equal(findWorkflowByTarget(catalog, "other.domain.list"), null, "Unknown dotted class_path must never match bare 'list'");
  assert.equal(findWorkflowByTarget(catalog, "list"), null, "Ambiguous bare tag 'list' must return null instead of guessing");

  const runProf = {
    run_id: "run_prof",
    workflow_id: "wf_cognition_profile_list",
    class_path: "cognition.profile.list",
    tag: "list",
    status: "completed",
    steps_data: { q_prof: { status: "completed" } },
    updated_at: "2026-12-15T02:00:00Z"
  };
  const runTkt = {
    run_id: "run_tkt",
    workflow_id: "wf_tracker_ticket_get",
    class_path: "tracker.ticket.get",
    tag: "get",
    status: "waiting_approval",
    steps_data: { g_tkt: { status: "waiting_approval" } },
    updated_at: "2026-12-15T02:01:00Z"
  };
  assert.equal(matchesRunToWorkflow(runProf, wfEngineList), false, "cognition.profile.list run must NOT match cognition.engine.list");
  assert.equal(matchesRunToWorkflow(runProf, wfProfileList), true);
  assert.equal(matchesRunToWorkflow(runTkt, wfArtGet), false, "tracker.ticket.get run must NOT match room.artifact.get");
  assert.equal(matchesRunToWorkflow(runTkt, wfTicketGet), true);

  // Set up lightweight mock DOM for end-to-end Run Monitor / Approvals / Directory / SVG / Expand verification
  const prevDocDesc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevWinDesc = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevRafDesc = Object.getOwnPropertyDescriptor(globalThis, "requestAnimationFrame");

  const lsStore = new Map();
  const mockLs = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => { lsStore.set(k, String(v)); },
    removeItem: (k) => { lsStore.delete(k); }
  };

  function makeClassList(el) {
    const set = new Set();
    const syncFromStr = (str) => {
      set.clear();
      for (const p of String(str || "").split(/\s+/)) if (p) set.add(p);
    };
    return {
      _syncFromStr: syncFromStr,
      add(...cls) { cls.forEach(c => { if (c) set.add(c); }); },
      remove(...cls) { cls.forEach(c => set.delete(c)); },
      toggle(c, force) {
        if (force === true) { set.add(c); return true; }
        if (force === false) { set.delete(c); return false; }
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c);
        return true;
      },
      contains: (c) => set.has(c),
      toString: () => Array.from(set).join(" ")
    };
  }

  function matchesSimpleSelector(node, sel) {
    if (!node || !sel) return false;
    if (sel.startsWith("#")) return node.id === sel.slice(1);
    if (sel.startsWith(".")) return node.classList && node.classList.contains(sel.slice(1));
    const attrM = sel.match(/^\[([a-zA-Z0-9_-]+)(?:=["']([^"']*)["'])?\]$/);
    if (attrM) {
      const k = attrM[1];
      const val = k.startsWith("data-")
        ? node.dataset?.[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())]
        : node.getAttribute?.(k);
      if (attrM[2] !== undefined) return String(val) === attrM[2];
      return val !== undefined && val !== null;
    }
    return node.tagName === sel.toUpperCase();
  }

  function makeEl(tagName = "div", ns = null) {
    const listeners = new Map();
    const attrs = {};
    let _innerHtml = "";
    const parsedNodes = [];
    const el = {
      tagName: String(tagName || "div").toUpperCase(),
      namespaceURI: ns,
      children: [],
      childNodes: [],
      dataset: {},
      style: {},
      attrs,
      parentNode: null,
      isConnected: true,
      value: "",
      checked: false,
      disabled: false,
      scrollTop: 0,
      textContent: "",
      classList: null,
      get className() { return el.classList.toString(); },
      set className(v) { el.classList._syncFromStr(v); },
      get id() { return attrs.id || ""; },
      set id(v) { attrs.id = String(v); },
      get innerHTML() { return _innerHtml; },
      set innerHTML(html) {
        _innerHtml = String(html || "");
        el.children.length = 0;
        el.childNodes.length = 0;
        parsedNodes.length = 0;
        const tagRe = /<([a-zA-Z0-9_-]+)([^>]*)>/g;
        let m;
        while ((m = tagRe.exec(_innerHtml)) !== null) {
          const c = makeEl(m[1]);
          const attrText = m[2] || "";
          const idM = attrText.match(/\bid\s*=\s*["']([^"']+)["']/);
          if (idM) c.id = idM[1];
          const clsM = attrText.match(/\bclass\s*=\s*["']([^"']+)["']/);
          if (clsM) c.className = clsM[1];
          const dataRe = /\bdata-([a-zA-Z0-9-]+)\s*=\s*["']([^"']*)["']/g;
          let dm;
          while ((dm = dataRe.exec(attrText)) !== null) {
            const camel = dm[1].replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
            c.dataset[camel] = dm[2];
          }
          parsedNodes.push(c);
        }
      },
      setAttribute(k, v) {
        attrs[k] = String(v);
        if (k === "class") el.className = v;
        if (k === "id") el.id = v;
        if (k.startsWith("data-")) {
          const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
          el.dataset[camel] = String(v);
        }
      },
      getAttribute: (k) => (k in attrs ? attrs[k] : null),
      appendChild(child) {
        if (!child) return child;
        if (child.tagName === "#FRAGMENT" && Array.isArray(child.children)) {
          const list = child.children.slice();
          child.children.length = 0;
          list.forEach(ch => el.appendChild(ch));
          return child;
        }
        child.parentNode = el;
        el.children.push(child);
        el.childNodes.push(child);
        return child;
      },
      insertBefore(child, ref) {
        if (!child) return child;
        child.parentNode = el;
        const idx = el.children.indexOf(ref);
        if (idx >= 0) {
          el.children.splice(idx, 0, child);
          el.childNodes.splice(idx, 0, child);
        } else {
          el.children.push(child);
          el.childNodes.push(child);
        }
        return child;
      },
      replaceChildren(...items) {
        el.children.length = 0;
        el.childNodes.length = 0;
        parsedNodes.length = 0;
        items.forEach(x => el.appendChild(x));
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      removeEventListener(type, fn) {
        if (!listeners.has(type)) return;
        listeners.set(type, listeners.get(type).filter(f => f !== fn));
      },
      async dispatchEvent(ev) {
        const list = listeners.get(ev.type) || [];
        const evt = { preventDefault() {}, stopPropagation() {}, currentTarget: el, target: el, ...ev };
        for (const fn of list) await fn(evt);
      },
      getBoundingClientRect: () => ({ top: 40, right: 300, bottom: 70, left: 20, width: 280, height: 30 }),
      closest(sel) {
        let cur = el;
        while (cur) {
          if (matchesSimpleSelector(cur, sel)) return cur;
          cur = cur.parentNode;
        }
        return null;
      },
      querySelectorAll(sel) {
        const out = [];
        const parts = String(sel).split(",").map(s => s.trim()).filter(Boolean);
        const matchAny = (node) => parts.some(p => matchesSimpleSelector(node, p));
        const seen = new Set();
        const visit = (node) => {
          if (!node || seen.has(node)) return;
          seen.add(node);
          if (node !== el && matchAny(node)) out.push(node);
          for (const ch of node.children || []) visit(ch);
          if (node === el) {
            for (const pn of parsedNodes) {
              if (!seen.has(pn)) {
                seen.add(pn);
                if (matchAny(pn)) out.push(pn);
              }
            }
          }
        };
        visit(el);
        return out;
      },
      querySelector(sel) {
        return el.querySelectorAll(sel)[0] || null;
      }
    };
    el.classList = makeClassList(el);
    return el;
  }

  const mockBody = makeEl("body");
  const mockDocEl = makeEl("html");
  const mockDoc = {
    title: "FlockV",
    hidden: false,
    body: mockBody,
    documentElement: mockDocEl,
    createElement: (tag) => makeEl(tag),
    createElementNS: (ns, tag) => makeEl(tag, ns),
    createDocumentFragment: () => makeEl("#FRAGMENT"),
    createTextNode: (txt) => ({ nodeType: 3, textContent: String(txt || "") }),
    addEventListener() {},
    removeEventListener() {},
    querySelector: (sel) => mockBody.querySelector(sel),
    querySelectorAll: (sel) => mockBody.querySelectorAll(sel),
    getElementById: (id) => mockBody.querySelector(`#${id}`)
  };
  const mockWin = {
    location: { hash: "" },
    history: { replaceState() {} },
    innerWidth: 1280,
    innerHeight: 800,
    addEventListener() {},
    removeEventListener() {}
  };

  Object.defineProperty(globalThis, "document", { value: mockDoc, configurable: true, writable: true });
  Object.defineProperty(globalThis, "window", { value: mockWin, configurable: true, writable: true });
  Object.defineProperty(globalThis, "localStorage", { value: mockLs, configurable: true, writable: true });
  Object.defineProperty(globalThis, "requestAnimationFrame", { value: (cb) => setTimeout(cb, 0), configurable: true, writable: true });

  try {
    const mockClient = {
      role: "admin",
      principalId: "principal_operator",
      async call(route, params) {
        if (route === "workflow/studio/list") {
          return { status: "ok", result: { workflows: catalog, classes: [], schemas: {} } };
        }
        if (route === "workflow/studio/list_runs") {
          if (params?.run_id === "run_prof") {
            return { status: "ok", result: { runs: [{ ...runProf, context_json: { steps: runProf.steps_data } }] } };
          }
          if (params?.run_id === "run_tkt") {
            return { status: "ok", result: { runs: [{ ...runTkt, context_json: { steps: runTkt.steps_data } }] } };
          }
          return {
            status: "ok",
            result: {
              runs: [
                {
                  run_id: "run_eng",
                  workflow_id: "wf_cognition_engine_list",
                  class_path: "cognition.engine.list",
                  tag: "list",
                  status: "completed",
                  steps_data: { q_eng: { status: "completed" } },
                  updated_at: "2026-12-15T01:59:00Z"
                },
                runProf
              ]
            }
          };
        }
        if (route === "workflow/studio/list_approvals") {
          return {
            status: "ok",
            result: {
              approvals: [
                {
                  approval_id: "appr_tkt_1",
                  run_id: "run_tkt",
                  workflow_class_path: "tracker.ticket.get",
                  workflow_title: "Get Ticket",
                  status: "pending"
                }
              ]
            }
          };
        }
        if (route === "system/domain/list") {
          return {
            status: "ok",
            result: {
              domains: [
                { domain: "cognition", title: "Cognition" },
                { domain: "room", title: "Rooms" },
                { domain: "tracker", title: "Tracker" }
              ]
            }
          };
        }
        if (route === "system/mode/status") return { status: "ok", result: { available_modes: [], overrides: [] } };
        return { status: "ok", result: {} };
      },
      unwrapResult: (r) => r?.result
    };

    // 1b. Run History with cognition.engine.list already active -> clicking Debug on cognition.profile.list switches to cognition.profile.list
    const monBus = new EventBus();
    monBus.setState("activeWorkflow", wfEngineList);
    monBus.setState("activeWorkflowClassPath", "cognition.engine.list");
    monBus.isModuleVisibleInActiveWorkspace = () => false;
    monBus.switchToModuleTab = () => true;
    const monEl = makeEl("div");
    const rmon = createWorkflowRunMonitorModule({ client: mockClient, bus: monBus });
    rmon.mount(monEl);
    await new Promise(r => setTimeout(r, 25));
    const profDbgBtn = monEl.querySelectorAll(".rmon-debug-btn").find(b => b.dataset.rid === "run_prof");
    assert.ok(profDbgBtn, "Expected .rmon-debug-btn for cognition.profile.list run_prof");
    await profDbgBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 25));
    assert.deepEqual(monBus.getState("pendingWorkflowSelect"), {
      workflowIdOrPath: "cognition.profile.list",
      preserveTrace: true,
      run_id: "run_prof"
    });
    assert.equal(monBus.getState("activeWorkflowClassPath"), "cognition.profile.list");

    const dirBus = new EventBus();
    dirBus.setState("activeWorkflow", wfEngineList);
    dirBus.setState("activeWorkflowClassPath", "cognition.engine.list");
    dirBus.setState("activeRunTrace", monBus.getState("activeRunTrace"));
    dirBus.setState("pendingWorkflowSelect", monBus.getState("pendingWorkflowSelect"));
    const dirEl = makeEl("div");
    const wfDir = createWorkflowDirectoryModule({ client: mockClient, bus: dirBus });
    wfDir.mount(dirEl);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(dirBus.getState("activeWorkflow")?.class_path, "cognition.profile.list");
    assert.equal(dirBus.getState("activeRunTrace")?.run_id, "run_prof");
    wfDir.unmount();
    rmon.unmount();

    // 1c. Approvals Inspect Run with room.artifact.get already active -> opens tracker.ticket.get in DAG Canvas
    const apprBus = new EventBus();
    apprBus.setState("activeWorkflow", wfArtGet);
    apprBus.setState("workflowCatalog", catalog);
    apprBus.isModuleVisibleInActiveWorkspace = () => false;
    apprBus.switchToModuleTab = () => true;
    const apprEl = makeEl("div");
    const apprMod = createWorkflowApprovalsModule({ client: mockClient, bus: apprBus });
    apprMod.mount(apprEl);
    await new Promise(r => setTimeout(r, 25));
    const inspBtn = apprEl.querySelector(".appr-inspect-btn");
    assert.ok(inspBtn, "Expected .appr-inspect-btn in Approvals module");
    await inspBtn.dispatchEvent({ type: "click" });
    await new Promise(r => setTimeout(r, 25));
    assert.equal(apprBus.getState("pendingWorkflowSelect")?.workflowIdOrPath, "tracker.ticket.get");
    const dagEl = makeEl("div");
    const dagMod = createWorkflowDagCanvasModule({ client: mockClient, bus: apprBus });
    dagMod.mount(dagEl);
    await new Promise(r => setTimeout(r, 30));
    assert.equal(apprBus.getState("activeWorkflow")?.class_path, "tracker.ticket.get");
    assert.equal(apprBus.getState("activeRunTrace")?.run_id, "run_tkt");
    dagMod.unmount();
    apprMod.unmount();

    // 2. Pure-DOM Brand Mark (4-bird V-formation) & Soaring Wingman Icon
    const brandSvg = createFlockBrandMarkSvg({ size: 28 });
    assert.ok(brandSvg, "createFlockBrandMarkSvg must return an SVG element");
    assert.equal(brandSvg.getAttribute("viewBox"), "0 0 28 28");
    assert.equal(brandSvg.getAttribute("width"), "28");
    assert.equal(brandSvg.children.length, 5, "Brand mark SVG must have 1 tile rect + 4 bird paths");
    assert.equal(brandSvg.children[0].tagName, "RECT");
    assert.equal(brandSvg.children[0].getAttribute("rx"), "7");
    assert.equal(brandSvg.children[0].getAttribute("fill"), "var(--accent)");
    assert.deepEqual(
      brandSvg.children.slice(1).map(p => p.getAttribute("stroke-opacity")),
      ["1.0", "0.84", "0.62", "0.42"]
    );

    assert.ok(Array.isArray(SVG_ICON_PATHS.wingman), "SVG_ICON_PATHS must define wingman");
    const wmSvg = createSvgIcon("wingman", { size: 14 });
    assert.ok(wmSvg, "createSvgIcon('wingman') must return an SVG element");
    assert.equal(wmSvg.getAttribute("stroke"), "currentColor");
    assert.equal(wmSvg.getAttribute("stroke-width"), "1.75");
    assert.equal(wmSvg.children.length, 1);

    const entBootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/enterprise_boot.js"), "utf8");
    assert.ok(entBootSrc.includes("createFlockBrandMarkSvg("), "enterprise_boot.js must mount createFlockBrandMarkSvg");
    assert.ok(
      entBootSrc.includes('createSvgIcon("wingman"') || entBootSrc.includes('mkLabelBtn(document.getElementById("ent-wingman-btn"), "wingman"'),
      "enterprise_boot.js must mount wingman SVG icon"
    );
    assert.equal(entBootSrc.includes('"globe"'), false, "enterprise_boot.js must not mount generic globe brand icon");
    assert.equal(entBootSrc.includes('"sparkles"'), false, "enterprise_boot.js must not mount sparkles on Wingman");

    // 3. Skill Editor Instructions Flex Propagation
    const fieldWrap = makeEl("div");
    const ta = makeEl("textarea");
    ta.style.flex = "1 1 auto";
    ta.dataset.expandFlex = "1";
    fieldWrap.appendChild(ta);
    attachUniversalExpandButton(ta, { title: "Skill Instructions", language: "markdown" });
    const expandWrap = fieldWrap.children[0];
    assert.equal(expandWrap.className, "flock-expand-wrap");
    assert.equal(expandWrap.style.flex, "1 1 auto");
    assert.equal(expandWrap.style.height, "100%");
    const cognitionSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
    assert.ok(cognitionSrc.includes("min-height:240px;"), "Skill Editor instructions block must use min-height:240px");
    assert.ok(cognitionSrc.includes('id="sk-inst" rows="8" data-expand-flex="1"'), "Skill Editor textarea must opt into expand flex propagation");

    // 4. tree_navigator.js + core_rooms_admin.js Package Manager Light-Mode Semantic Tokens & Full Height
    const treeSrc = fs.readFileSync(path.resolve("domains/portal/www/js/tree_navigator.js"), "utf8");
    const tokCss = fs.readFileSync(path.resolve("domains/portal/www/css/portal_tokens.css"), "utf8");
    const definedVars = new Set(Array.from(tokCss.matchAll(/(--[a-zA-Z0-9_-]+)\s*:/g)).map(m => m[1]));
    assert.ok(definedVars.has("--accent-fg"), "portal_tokens.css must define --accent-fg");
    const forbiddenDarkLiterals = /#(?:0f172a|1e293b|4f46e5|0b1120|e2e8f0|f1f5f9|93c5fd|6366f1|6ee7b7|fcd34d|38bdf8|7dd3fc)|rgba\((?:15,23,42|30,41,59|99,102,241|148,163,184|16,185,129)/i;
    assert.equal(forbiddenDarkLiterals.test(treeSrc), false, "tree_navigator.js must not contain hardcoded dark hex/rgba literals");
    for (const m of treeSrc.matchAll(/var\((--[a-zA-Z0-9_-]+)/g)) {
      assert.ok(definedVars.has(m[1]), `tree_navigator.js references undefined CSS token ${m[1]}`);
    }
    assert.ok(treeSrc.includes("var(--bg-elevated)") && treeSrc.includes("var(--bg-canvas)") && treeSrc.includes("var(--accent-fg)"));

    const coreRoomsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/core_rooms_admin.js"), "utf8");
    const impHostLine = coreRoomsSrc.match(/treeHost\.id = "pkg-import-tree-host";[\s\S]{0,180}/)?.[0] || "";
    const expHostLine = coreRoomsSrc.match(/expTreeHost\.id = "pkg-export-tree-host";[\s\S]{0,180}/)?.[0] || "";
    assert.ok(impHostLine && expHostLine, "Pure-DOM #pkg-import-tree-host and #pkg-export-tree-host must exist");
    assert.equal(/max-height:/i.test(impHostLine), false, "#pkg-import-tree-host must not cap max-height");
    assert.equal(/max-height:/i.test(expHostLine), false, "#pkg-export-tree-host must not cap max-height");

    // 5 & 6. Hypervisor wrapping, Topology full width, & redundant Flock-V header cleanup
    const opsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_d_system_ops.js"), "utf8");
    assert.ok(opsSrc.includes("Substrate &amp; Worker Topology"));
    assert.equal(opsSrc.includes("Flock-V Substrate"), false, "Redundant Flock-V prefix must be removed from Topology header");
    assert.ok(opsSrc.includes("word-break:break-word;overflow-wrap:anywhere;"), "Hypervisor PORTS / ENDPOINTS must wrap cleanly without clipping");

    // 7. Uniform ?v=1796500060 cache-buster across all Portal files
    for (const fp of listPortalFiles()) {
      const src = fs.readFileSync(fp, "utf8");
      assert.ok(!src.includes("1796500032"), `Stale ?v=1796500032 reference in ${fp}`);
    }
  } finally {
    if (prevDocDesc) Object.defineProperty(globalThis, "document", prevDocDesc);
    else delete globalThis.document;
    if (prevWinDesc) Object.defineProperty(globalThis, "window", prevWinDesc);
    else delete globalThis.window;
    if (prevLsDesc) Object.defineProperty(globalThis, "localStorage", prevLsDesc);
    else delete globalThis.localStorage;
    if (prevRafDesc) Object.defineProperty(globalThis, "requestAnimationFrame", prevRafDesc);
    else delete globalThis.requestAnimationFrame;
  }
});

test("Batch 10B final micro-polish: static favicon, Wingman accent, Topology viewport fit, collapsible sidebar sections, chrome SVG cleanup & ?v=1796500060", async () => {
  const { EnterpriseShellManager } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");
  const { createSvgIcon } = await import("../domains/portal/www/js/svg_icons.js?v=1796500060");

  // 1. Static Brand Favicon & links in enterprise.html + index.html (zero data:image/svg+xml)
  const faviconSvg = fs.readFileSync(path.resolve("domains/portal/www/favicon.svg"), "utf8");
  assert.ok(faviconSvg.includes('viewBox="0 0 28 28"') && faviconSvg.includes('rx="7"') && faviconSvg.includes('fill="#0f766e"'));
  assert.equal((faviconSvg.match(/<path\b/g) || []).length, 4, "favicon.svg must draw all 4 V-formation bird paths");
  for (const op of ['stroke-opacity="1.0"', 'stroke-opacity="0.84"', 'stroke-opacity="0.62"', 'stroke-opacity="0.42"']) {
    assert.ok(faviconSvg.includes(op), `favicon.svg must include ${op}`);
  }
  const entHtml = fs.readFileSync(path.resolve("domains/portal/www/enterprise.html"), "utf8");
  const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
  assert.ok(entHtml.includes('<link rel="icon" type="image/svg+xml" href="/favicon.svg?v=1796500060" />'));
  assert.ok(idxHtml.includes('<link rel="icon" type="image/svg+xml" href="/favicon.svg?v=1796500060" />'));
  assert.equal(entHtml.includes("data:image/svg+xml"), false);
  assert.equal(idxHtml.includes("data:image/svg+xml"), false);

  // 2. Wingman subtle brand accent + tokens + slim scrollbar rules
  const tokCss = fs.readFileSync(path.resolve("domains/portal/www/css/portal_tokens.css"), "utf8");
  const shellCss = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
  const definedVars = new Set(Array.from(tokCss.matchAll(/(--[a-zA-Z0-9_-]+)\s*:/g)).map(m => m[1]));
  assert.ok(definedVars.has("--accent-subtle"), "portal_tokens.css must define --accent-subtle");
  for (const m of shellCss.matchAll(/var\((--[a-zA-Z0-9_-]+)/g)) {
    assert.ok(definedVars.has(m[1]), `enterprise_shell.css references undefined CSS token ${m[1]}`);
  }
  assert.ok(shellCss.includes("#ent-wingman-btn {") && shellCss.includes("var(--accent-subtle)"));
  assert.ok(shellCss.includes("color-mix(in srgb, var(--accent) 45%, var(--border))"));
  assert.ok(shellCss.includes("#ent-wingman-btn .flock-svg-icon"));
  assert.ok(shellCss.includes(".ent-sidebar-nav") && shellCss.includes("scrollbar-width: thin;") && shellCss.includes("scrollbar-color: var(--border) transparent;"));

  // 3. Topology viewport fit without vertical scroll
  const opsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_d_system_ops.js"), "utf8");
  assert.ok(opsSrc.includes('id="fv-outer-scroll" style="display:flex;flex-direction:column;height:100%;width:100%;min-width:0;min-height:0;box-sizing:border-box;padding:0;gap:0;overflow:hidden;"'));
  assert.ok(opsSrc.includes('preserveAspectRatio="xMidYMid meet"'));
  assert.ok(opsSrc.includes("fitViewportToCanvas();"));
  assert.equal(opsSrc.includes("min-height:460px"), false, "Topology split wrapper must not force min-height:460px");
  assert.equal(opsSrc.includes("min-height:420px"), false, "Topology canvas column must not force min-height:420px");
  assert.equal(opsSrc.includes("min-height:360px"), false, "Topology #fv-canvas-wrap must not force min-height:360px");

  // 4. Chrome emoji cleanup across Approvals, Tracker, Identity & Cognition Directories
  const wfMonSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/wf_inspector_monitors.js"), "utf8");
  const trkSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/tracker_board.js"), "utf8");
  const cogSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
  for (const oldChrome of [
    "🛑 HITL APPROVAL GATES",
    "🔍 Inspect Run",
    "⌛ ",
    "🐞 Tracker Queue",
    "🐞 + Report",
    "🔍 Captured Context Snapshot",
    "🛡️ Admin Triage Controls",
    "💬 Post Comment",
    "💾 Save Triage Update",
    "👥 IDENTITY DIRECTORY",
    "🛠️ SKILLS DIRECTORY",
    "🧠 COGNITIVE PROFILES"
  ]) {
    assert.equal(wfMonSrc.includes(oldChrome) || trkSrc.includes(oldChrome) || cogSrc.includes(oldChrome), false, `Leftover chrome emoji '${oldChrome}' must be replaced with SVG`);
  }

  // 5. Uniform ?v=1796500060 across all Portal HTML/JS/CSS
  for (const fp of listPortalFiles()) {
    const src = fs.readFileSync(fp, "utf8");
    assert.ok(!src.includes("1796500033"), `Stale ?v=1796500033 reference in ${fp}`);
  }

  // 6. Collapsible sidebar sections + localStorage persistence + auto-expand on navigation + icon-rail override
  const prevDocDesc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevWinDesc = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const lsStore = new Map();
  const mockLs = {
    getItem: (k) => (lsStore.has(k) ? lsStore.get(k) : null),
    setItem: (k, v) => { lsStore.set(k, String(v)); },
    removeItem: (k) => { lsStore.delete(k); }
  };

  function makeClassList(el) {
    const set = new Set();
    const sync = (s) => { set.clear(); for (const p of String(s || "").split(/\s+/)) if (p) set.add(p); };
    return {
      _sync: sync,
      add(...c) { c.forEach(x => { if (x) set.add(x); }); },
      remove(...c) { c.forEach(x => set.delete(x)); },
      toggle(x, force) {
        if (force === true) { set.add(x); return true; }
        if (force === false) { set.delete(x); return false; }
        if (set.has(x)) { set.delete(x); return false; }
        set.add(x);
        return true;
      },
      contains: (x) => set.has(x),
      toString: () => Array.from(set).join(" ")
    };
  }

  function matchesSel(node, sel) {
    if (!node || !sel) return false;
    if (sel.startsWith("#")) return node.id === sel.slice(1);
    if (sel.startsWith(".")) return node.classList.contains(sel.slice(1));
    const m = sel.match(/^\[([a-zA-Z0-9_-]+)(?:=["']([^"']*)["'])?\]$/);
    if (m) {
      const k = m[1];
      const v = k.startsWith("data-") ? node.dataset?.[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] : node.getAttribute?.(k);
      return m[2] !== undefined ? String(v) === m[2] : (v !== undefined && v !== null);
    }
    return node.tagName === sel.toUpperCase();
  }

  function makeEl(tag = "div", ns = null) {
    const listeners = new Map();
    const attrs = {};
    const el = {
      tagName: String(tag).toUpperCase(),
      namespaceURI: ns,
      children: [],
      childNodes: [],
      dataset: {},
      style: {},
      attrs,
      textContent: "",
      classList: null,
      get className() { return el.classList.toString(); },
      set className(v) { el.classList._sync(v); },
      get id() { return attrs.id || ""; },
      set id(v) { attrs.id = String(v); },
      setAttribute(k, v) {
        attrs[k] = String(v);
        if (k === "class") el.className = v;
        if (k === "id") el.id = v;
        if (k.startsWith("data-")) el.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(v);
      },
      getAttribute: (k) => (k in attrs ? attrs[k] : null),
      appendChild(ch) {
        if (!ch) return ch;
        if (ch.tagName === "#FRAGMENT") {
          const copy = ch.children.slice();
          ch.children.length = 0;
          copy.forEach(x => el.appendChild(x));
          return ch;
        }
        el.children.push(ch);
        el.childNodes.push(ch);
        return ch;
      },
      replaceChildren(...items) {
        el.children.length = 0;
        el.childNodes.length = 0;
        items.forEach(x => el.appendChild(x));
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      async dispatchEvent(ev) {
        for (const fn of (listeners.get(ev.type) || [])) await fn({ preventDefault() {}, stopPropagation() {}, target: el, currentTarget: el, ...ev });
      },
      querySelectorAll(sel) {
        const out = [];
        const parts = String(sel).split(",").map(s => s.trim()).filter(Boolean);
        const visit = (n) => {
          if (n !== el && parts.some(p => matchesSel(n, p))) out.push(n);
          for (const ch of n.children || []) visit(ch);
        };
        visit(el);
        return out;
      },
      querySelector(sel) { return el.querySelectorAll(sel)[0] || null; }
    };
    el.classList = makeClassList(el);
    return el;
  }

  Object.defineProperty(globalThis, "document", {
    value: {
      title: "FlockV",
      hidden: false,
      body: makeEl("body"),
      documentElement: makeEl("html"),
      createElement: (t) => makeEl(t),
      createElementNS: (ns, t) => makeEl(t, ns),
      createDocumentFragment: () => makeEl("#FRAGMENT"),
      createTextNode: (txt) => ({ nodeType: 3, textContent: String(txt || "") }),
      addEventListener() {},
      removeEventListener() {}
    },
    configurable: true,
    writable: true
  });
  Object.defineProperty(globalThis, "window", {
    value: { location: { hash: "" }, history: { replaceState() {} }, addEventListener() {}, removeEventListener() {} },
    configurable: true,
    writable: true
  });
  Object.defineProperty(globalThis, "localStorage", { value: mockLs, configurable: true, writable: true });

  try {
    const iconSvg = createSvgIcon("wingman", { size: 14 });
    assert.ok(iconSvg.getAttribute("class").split(/\s+/).includes("flock-svg-icon"), "createSvgIcon must always set .flock-svg-icon");

    const mods = [
      {
        class_path: "ui.room.list",
        title: "Rooms",
        enabled: true,
        required_cap: "ui.room.list",
        order_idx: 10,
        nav: { section: "workspace", section_label: "Workspace", section_order: 10, page: "rooms", page_label: "Rooms", page_icon: "message-square", page_order: 10, layout: "single", role: "primary" }
      },
      {
        class_path: "ui.system.logs",
        title: "System Logs",
        enabled: true,
        required_cap: "ui.system.logs",
        order_idx: 50,
        nav: { section: "administration", section_label: "Administration", section_order: 50, page: "logs", page_label: "Logs", page_icon: "file-text", page_order: 50, layout: "single", role: "primary" }
      }
    ];
    const shellEl = makeEl("div");
    const navEl = makeEl("nav");
    const shell = new EnterpriseShellManager({
      client: { principalId: "principal_operator", capabilities: ["*"], uiModules: mods, domains: [] },
      bus: new EventBus(),
      shellEl,
      navEl,
      stageEl: makeEl("main"),
      pageTitleEl: makeEl("h1"),
      pageSectionEl: makeEl("span"),
      pageActionsEl: makeEl("div"),
      drawerBackdropEl: makeEl("div"),
      drawerEl: makeEl("aside"),
      drawerTitleEl: makeEl("div"),
      drawerBodyEl: makeEl("div"),
      drawerCloseBtn: makeEl("button")
    });
    shell.registerModule("ui.room.list", "flock.rooms", () => ({ mount() {}, unmount() {} }));
    shell.registerModule("ui.system.logs", "flock.logs", () => ({ mount() {}, unmount() {} }));
    shell.rebuildNavigation();

    // Collapse Administration section by clicking its header
    const adminHdr = navEl.querySelectorAll(".ent-nav-section-hdr").find(h => h.dataset.section === "administration");
    assert.ok(adminHdr, "Administration section header button must render");
    await adminHdr.dispatchEvent({ type: "click" });
    assert.deepEqual(JSON.parse(mockLs.getItem("flock_ent_collapsed_sections")), ["administration"]);
    const adminSecCollapsed = navEl.querySelectorAll(".ent-nav-section").find(s => s.dataset.section === "administration");
    assert.ok(adminSecCollapsed.classList.contains("is-collapsed"));
    assert.equal(adminSecCollapsed.querySelector(".ent-nav-section-items").style.display, "none");

    // Switching sidebar into 56px icon-rail mode must keep icons visible even for collapsed sections
    shellEl.classList.add("sidebar-collapsed");
    shell.renderSidebar();
    const adminSecRail = navEl.querySelectorAll(".ent-nav-section").find(s => s.dataset.section === "administration");
    assert.equal(adminSecRail.classList.contains("is-collapsed"), false);
    assert.notEqual(adminSecRail.querySelector(".ent-nav-section-items").style.display, "none");
    shellEl.classList.remove("sidebar-collapsed");
    shell.renderSidebar();

    // Navigating directly to Logs inside Administration auto-expands Administration
    shell.navigateToPage("logs");
    assert.deepEqual(JSON.parse(mockLs.getItem("flock_ent_collapsed_sections")), []);
    const adminSecReopened = navEl.querySelectorAll(".ent-nav-section").find(s => s.dataset.section === "administration");
    assert.equal(adminSecReopened.classList.contains("is-collapsed"), false);

    // Reloading another shell instance restores persisted collapsed state
    await navEl.querySelectorAll(".ent-nav-section-hdr").find(h => h.dataset.section === "workspace").dispatchEvent({ type: "click" });
    const navEl2 = makeEl("nav");
    const shell2 = new EnterpriseShellManager({
      client: { principalId: "principal_operator", capabilities: ["*"], uiModules: mods, domains: [] },
      bus: new EventBus(),
      shellEl: makeEl("div"),
      navEl: navEl2,
      stageEl: makeEl("main"),
      pageTitleEl: makeEl("h1"),
      pageSectionEl: makeEl("span"),
      pageActionsEl: makeEl("div"),
      drawerBackdropEl: makeEl("div"),
      drawerEl: makeEl("aside"),
      drawerTitleEl: makeEl("div"),
      drawerBodyEl: makeEl("div"),
      drawerCloseBtn: makeEl("button")
    });
    assert.equal(shell2.collapsedSections.has("workspace"), true, "New shell instance must hydrate collapsed sections from localStorage");
  } finally {
    if (prevDocDesc) Object.defineProperty(globalThis, "document", prevDocDesc);
    else delete globalThis.document;
    if (prevWinDesc) Object.defineProperty(globalThis, "window", prevWinDesc);
    else delete globalThis.window;
    if (prevLsDesc) Object.defineProperty(globalThis, "localStorage", prevLsDesc);
    else delete globalThis.localStorage;
  }
});

test("Batch 11A: strict pack script_url allowlist, dynamic loader, stale nav race safety, and zero core pack coupling", async () => {
  const {
    EnterpriseShellManager,
    validatePackScriptUrl
  } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");

  // 1. Zero pack-specific coupling or unsafe DOM in Core registry / shell
  const regSrc = fs.readFileSync(path.resolve("domains/portal/www/js/module_registry.js"), "utf8");
  const shellSrc = fs.readFileSync(path.resolve("domains/portal/www/js/enterprise_shell.js"), "utf8");
  assert.ok(!regSrc.includes("triage"), "Core module_registry.js must contain zero pack-specific triage references");
  assert.ok(!shellSrc.includes("triage"), "Core enterprise_shell.js must contain zero pack-specific triage references");
  assert.ok(!/\.innerHTML\s*=/.test(shellSrc), "enterprise_shell.js must remain strictly pure DOM");

  // 2. validatePackScriptUrl strict allowlist
  assert.equal(validatePackScriptUrl("/packs/acme/demo.js"), "/packs/acme/demo.js");
  assert.equal(validatePackScriptUrl("/packs/acme.billing/sub/mod.js?v=1.2.3"), "/packs/acme.billing/sub/mod.js?v=1.2.3");
  for (const badUrl of [
    "",
    "https://evil.com/packs/acme/demo.js",
    "http://127.0.0.1/packs/acme/demo.js",
    "//evil.com/packs/acme/demo.js",
    "/packs/acme/../build_pack.py",
    "/packs/acme/pack.flock.json",
    "/packs/acme/www/demo.py",
    "/packs/BAD_ID/demo.js",
    "/js/modules/core_rooms_admin.js",
    "/packs/acme//demo.js",
    "/packs/acme/sub\\demo.js"
  ]) {
    assert.equal(validatePackScriptUrl(badUrl), null, `Unsafe or invalid pack script_url must be rejected: ${badUrl}`);
  }

  // 3. EnterpriseShellManager dynamic import + cache + stale nav cancellation + invalid URL pure-DOM error
  const prevDocDesc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevWinDesc = Object.getOwnPropertyDescriptor(globalThis, "window");
  const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");

  function makeSimpleEl(tag = "div") {
    const attrs = {};
    const listeners = new Map();
    const el = {
      tagName: String(tag).toUpperCase(),
      children: [],
      dataset: {},
      style: {},
      classList: {
        _set: new Set(),
        add(...xs) { xs.forEach(x => this._set.add(String(x))); },
        remove(...xs) { xs.forEach(x => this._set.delete(String(x))); },
        toggle(x, force) { if (force === undefined) { if (this._set.has(x)) this._set.delete(x); else this._set.add(x); } else if (force) this._set.add(x); else this._set.delete(x); },
        contains: (x) => el.classList._set.has(x),
        toString: () => Array.from(el.classList._set).join(" ")
      },
      _text: "",
      get textContent() {
        return el.children.length ? el.children.map(c => c.textContent).join(" ") : el._text;
      },
      set textContent(v) {
        el._text = String(v ?? "");
        el.children = [];
      },
      get id() { return attrs.id || ""; },
      set id(v) { attrs.id = String(v); },
      get className() { return el.classList.toString(); },
      set className(v) { el.classList._set = new Set(String(v || "").split(/\s+/).filter(Boolean)); },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute: (k) => (k in attrs ? attrs[k] : null),
      appendChild(ch) {
        if (!ch) return ch;
        if (ch.tagName === "#FRAGMENT") {
          const copy = ch.children.slice();
          ch.children.length = 0;
          copy.forEach(c => el.appendChild(c));
          return ch;
        }
        el.children.push(ch);
        return ch;
      },
      replaceChildren(...items) {
        el.children.length = 0;
        items.forEach(x => el.appendChild(x));
      },
      addEventListener(type, fn) {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      querySelectorAll(sel) {
        const out = [];
        const visit = (n) => {
          if (n !== el && sel.startsWith(".") && n.classList.contains(sel.slice(1))) out.push(n);
          for (const ch of n.children || []) visit(ch);
        };
        visit(el);
        return out;
      }
    };
    return el;
  }

  Object.defineProperty(globalThis, "document", {
    value: {
      title: "FlockV",
      hidden: false,
      createElement: (t) => makeSimpleEl(t),
      createElementNS: (_ns, t) => makeSimpleEl(t),
      createDocumentFragment: () => makeSimpleEl("#FRAGMENT"),
      createTextNode: (txt) => ({ tagName: "#TEXT", textContent: String(txt || "") })
    },
    configurable: true,
    writable: true
  });
  Object.defineProperty(globalThis, "window", {
    value: { location: { hash: "" }, history: { replaceState() {} } },
    configurable: true,
    writable: true
  });
  Object.defineProperty(globalThis, "localStorage", {
    value: { getItem: () => null, setItem() {} },
    configurable: true,
    writable: true
  });

  try {
    const importedCalls = [];
    let delayedResolve = null;
    const mockImporter = (url) => {
      importedCalls.push(url);
      if (url === "/packs/acme/demo.js?v=1") {
        return Promise.resolve({
          PORTAL_PACK_MODULES: {
            "acme.ui.demo": ({ panelCfg }) => ({
              mount(host) {
                const h = globalThis.document.createElement("div");
                h.textContent = `Mounted dynamic pack ${panelCfg.class_path}`;
                host.replaceChildren(h);
              },
              unmount() {}
            })
          }
        });
      }
      if (url === "/packs/slow/slow.js") {
        return new Promise((res) => { delayedResolve = res; });
      }
      return Promise.reject(new Error(`Unexpected import ${url}`));
    };

    const mods = [
      {
        class_path: "ui.room.list",
        title: "Rooms",
        enabled: true,
        required_cap: "ui.room.list",
        order_idx: 10,
        nav: { section: "workspace", section_label: "Workspace", section_order: 10, page: "rooms", page_label: "Rooms", page_icon: "message-square", page_order: 10, layout: "single", role: "primary" }
      },
      {
        class_path: "acme.ui.demo",
        title: "Acme Demo",
        enabled: true,
        domain: "acme",
        required_cap: "acme.ui.demo",
        order_idx: 20,
        script_url: "/packs/acme/demo.js?v=1",
        nav: { section: "domain_acme", section_label: "Acme Pack", section_order: 40, page: "acme_demo", page_label: "Acme Demo", page_icon: "box", page_order: 10, layout: "single", role: "primary" }
      },
      {
        class_path: "slow.ui.panel",
        title: "Slow Panel",
        enabled: true,
        domain: "slow",
        required_cap: "slow.ui.panel",
        order_idx: 30,
        script_url: "/packs/slow/slow.js",
        nav: { section: "domain_acme", section_label: "Acme Pack", section_order: 40, page: "slow_page", page_label: "Slow Page", page_icon: "box", page_order: 20, layout: "single", role: "primary" }
      },
      {
        class_path: "bad.ui.evil",
        title: "Bad Pack",
        enabled: true,
        domain: "bad",
        required_cap: "bad.ui.evil",
        order_idx: 40,
        script_url: "https://evil.example/pwn.js",
        nav: { section: "domain_acme", section_label: "Acme Pack", section_order: 40, page: "bad_page", page_label: "Bad Page", page_icon: "box", page_order: 30, layout: "single", role: "primary" }
      }
    ];

    const stageEl = makeSimpleEl("main");
    const shell = new EnterpriseShellManager({
      client: { principalId: "principal_operator", capabilities: ["*"], uiModules: mods, domains: [] },
      bus: new EventBus(),
      shellEl: makeSimpleEl("div"),
      navEl: makeSimpleEl("nav"),
      stageEl,
      pageTitleEl: makeSimpleEl("h1"),
      pageSectionEl: makeSimpleEl("span"),
      pageActionsEl: makeSimpleEl("div"),
      drawerBackdropEl: makeSimpleEl("div"),
      drawerEl: makeSimpleEl("aside"),
      drawerTitleEl: makeSimpleEl("div"),
      drawerBodyEl: makeSimpleEl("div"),
      drawerCloseBtn: makeSimpleEl("button"),
      packImporter: mockImporter
    });
    shell.registerModule("ui.room.list", "flock.rooms", () => ({
      mount(host) {
        const d = globalThis.document.createElement("div");
        d.textContent = "Core Rooms Mounted";
        host.replaceChildren(d);
      },
      unmount() {}
    }));
    shell.rebuildNavigation();

    // Navigate to dynamic pack module
    shell.navigateToPage("acme_demo");
    await new Promise(r => setTimeout(r, 15));
    assert.ok(stageEl.textContent.includes("Mounted dynamic pack acme.ui.demo"), `Expected dynamic pack content, got: ${stageEl.textContent}`);
    assert.equal(importedCalls.length, 1);

    // Re-visiting acme_demo uses registry cache (zero duplicate import)
    shell.navigateToPage("rooms");
    shell.navigateToPage("acme_demo");
    await new Promise(r => setTimeout(r, 15));
    assert.equal(importedCalls.length, 1, "Dynamic pack factory must be cached in registry after first load");

    // Stale navigation race: start slow_page, immediately switch to rooms before resolve
    shell.navigateToPage("slow_page");
    shell.navigateToPage("rooms");
    let slowMounted = false;
    delayedResolve({
      createModule: () => ({
        mount() { slowMounted = true; },
        unmount() {}
      })
    });
    await new Promise(r => setTimeout(r, 15));
    assert.equal(slowMounted, false, "Stale dynamic pack import must not mount after navigating away");
    assert.ok(stageEl.textContent.includes("Core Rooms Mounted"));

    // Unsafe external script_url renders pure-DOM error without invoking packImporter
    const callsBeforeBad = importedCalls.length;
    shell.navigateToPage("bad_page");
    await new Promise(r => setTimeout(r, 15));
    assert.equal(importedCalls.length, callsBeforeBad, "External script_url must never reach packImporter");
    assert.ok(stageEl.textContent.includes("Rejected unsafe or invalid pack script_url"), `Expected rejection message, got: ${stageEl.textContent}`);
  } finally {
    if (prevDocDesc) Object.defineProperty(globalThis, "document", prevDocDesc);
    else delete globalThis.document;
    if (prevWinDesc) Object.defineProperty(globalThis, "window", prevWinDesc);
    else delete globalThis.window;
    if (prevLsDesc) Object.defineProperty(globalThis, "localStorage", prevLsDesc);
    else delete globalThis.localStorage;
  }
});

test("Batch 11B-1: sealed pack_manifest preservation, Studio pack_seal propagation, SVG icon hydration, Enterprise Wingman env context (?v=1796500060)", async () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");

  // 1. Package & Sync Manager keeps pack_manifest verbatim, shows pure-DOM Sealed Pack badge, locks selection + import mode
  const adminSrc = read("domains/portal/www/js/modules/core_rooms_admin.js");
  const pmStart = adminSrc.indexOf("export function createPackageManagerModule");
  const pmEnd = adminSrc.indexOf("\nexport function", pmStart + 10);
  const pmSrc = adminSrc.slice(pmStart, pmEnd > pmStart ? pmEnd : undefined);
  assert.ok(pmSrc.includes("pack_manifest: packManifest") && pmSrc.includes("sealed_raw: packManifest ? b : null"),
    "normalizeBundlePayload must retain pack_manifest and the verbatim sealed bundle");
  assert.ok(pmSrc.includes("importedBundle.sealed_raw"), "sealed import must send the verbatim signed bundle (never re-filtered)");
  assert.ok(pmSrc.includes("function buildSealedPackBadgeEl()") && pmSrc.includes('createSvgIcon("lock"'), "Sealed Pack badge must be built via pure DOM");
  assert.ok(pmSrc.includes("importTree.setSelectionLocked(true)"), "sealed packs must lock partial unchecking");
  assert.ok(pmSrc.includes('modeSel.value = "sync_scoped"') && pmSrc.includes("modeSel.disabled = true"), "sealed packs must lock import_mode");
  const treeSrc = read("domains/portal/www/js/tree_navigator.js");
  assert.ok(treeSrc.includes("setSelectionLocked(flag)") && (treeSrc.match(/if \(selectionLocked\) return;/g) || []).length >= 2,
    "tree navigator must ignore folder/leaf/master toggles while selection is locked");

  // 2. Workflow Studio: cloneWorkflowSnapshot propagates pack_seal so Sealed pill + disabled Unlock/Save/Clone render
  const { cloneWorkflowSnapshot } = await import("../domains/portal/www/js/modules/wf_inspector_monitors.js?v=1796500060");
  const sealedRow = { class_path: "triage.ingest.receive", name: "Ingest", steps_json: [], is_locked: true, pack_seal: { pack_id: "triage", publisher_id: "pub_x" } };
  const snapAuth = cloneWorkflowSnapshot(sealedRow, null, { authoritativeSnapshot: true });
  assert.equal(snapAuth.pack_seal.pack_id, "triage");
  assert.equal(isPackNodeSealed(snapAuth), true);
  assert.notEqual(snapAuth.pack_seal, sealedRow.pack_seal, "pack_seal must be deep-cloned");
  const snapFallback = cloneWorkflowSnapshot({ class_path: "triage.ingest.receive" }, sealedRow);
  assert.equal(isPackNodeSealed(snapFallback), true, "fallback snapshot must inherit pack_seal");
  const plain = cloneWorkflowSnapshot({ class_path: "room.orchestration.turn", steps_json: [] }, null, { authoritativeSnapshot: true });
  assert.equal(plain.pack_seal, null);
  assert.equal(isPackNodeSealed(plain), false);
  const studioSrc = read("domains/portal/www/js/modules/group_b_workflows.js");
  for (const sel of ['"#wf-toggle-lock-btn"', '"#wf-clone-tpl-btn"', '"#wf-save-btn"']) {
    assert.ok(studioSrc.includes(sel), `studio sealed guard must disable ${sel}`);
  }

  // 3. Catalog Browser hydrates registered SVG icon names, keeps emoji as text
  const { SVG_ICON_PATHS } = await import("../domains/portal/www/js/svg_icons.js?v=1796500060");
  assert.ok(Object.prototype.hasOwnProperty.call(SVG_ICON_PATHS, "activity"));
  const cxSrc = read("domains/portal/www/js/modules/class_explorer.js");
  assert.ok(cxSrc.includes("function customIconHtml(") && cxSrc.includes("isRegisteredSvgIconName(name)") && cxSrc.includes("SVG_ICON_PATHS"));
  assert.equal((cxSrc.match(/customIconHtml\(/g) || []).length >= 3, true, "tree rows + inspector header must use customIconHtml");
  assert.equal(cxSrc.includes("`<span>${escapeHtml(customNodeIcon)}</span>`"), false, "literal icon-name text rendering must be gone");
  assert.ok(cxSrc.includes("!isRegisteredSvgIconName(rawNodeIcon)"), "cytoscape labels must not print literal SVG icon names");

  // 4. Enterprise shell: Wingman env context in WorkspaceManager shape + workspace:switched emissions
  const { EnterpriseShellManager } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");
  const bus = new EventBus();
  const shell = Object.create(EnterpriseShellManager.prototype);
  shell.bus = bus;
  shell.client = { role: "admin" };
  shell.pageMap = new Map([[
    "approvals",
    {
      id: "approvals",
      label: "Approvals",
      sectionLabel: "Operations",
      modules: [{ class_path: "ui.workflow.approvals", title: "Approvals", role: "primary" }],
      drawers: [{ class_path: "ui.workflow.run_monitor", title: "Run Monitor", drawerLabel: "Run Monitor" }]
    }
  ]]);
  shell.activePageId = "approvals";
  shell.openDrawerCp = "ui.workflow.run_monitor";
  shell.wingmanOpen = true;
  shell.wingmanModEntry = { class_path: "ui.room.wingman", title: "Wingman" };
  bus.setState("activeRoom", { room_id: "room_1", name: "Ops", type: "public" });
  bus.setState("activeClassPath", "tracker.ticket");
  bus.setState("activeTrackerTicketKey", "INC-0007");
  const ctx = shell.getWorkspaceContext();
  assert.equal(ctx.workspace_tab, "Approvals");
  assert.equal(ctx.active_tab_name, "Approvals");
  assert.equal(ctx.page_label, "Approvals");
  assert.equal(ctx.section_label, "Operations");
  assert.deepEqual(ctx.open_panels, ["ui.workflow.approvals", "ui.workflow.run_monitor", "ui.room.wingman"]);
  assert.equal(ctx.open_modules.length, 3);
  assert.equal(ctx.open_modules[1].mode, "drawer");
  assert.equal(ctx.active_room.room_id, "room_1");
  assert.equal(ctx.active_class_path, "tracker.ticket");
  assert.equal(ctx.active_tracker_ticket_key, "INC-0007");
  assert.equal(ctx.user_role, "admin");
  assert.ok(Array.isArray(ctx.recent_errors));
  assert.equal(ctx.shell, "enterprise");
  assert.equal(ctx.activeWorkspaceName, "Approvals", "legacy enterprise keys stay populated");

  const switched = [];
  bus.on("workspace:switched", (c) => switched.push(c));
  shell._emitWorkspaceSwitched();
  assert.equal(switched.length, 1);
  assert.equal(switched[0].page_label, "Approvals");

  const shellSrc = read("domains/portal/www/js/enterprise_shell.js");
  assert.ok((shellSrc.match(/this\._emitWorkspaceSwitched\(\)/g) || []).length >= 5,
    "navigateToPage, drawer open/close and Wingman open/close must emit workspace:switched");
  assert.equal(shellSrc.includes(".innerHTML") || shellSrc.includes(".outerHTML"), false);
  assert.ok(adminSrc.includes('ctx.shell === "enterprise"') && adminSrc.includes("Env Context: ${pageName}"),
    "Wingman banner must show the Enterprise page name");
});

test("Batch 11B-3: Package Manager sealed-pack counts, Studio diagonal SVGs, pure-DOM expand pill, & ?v=1796500060", async () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");
  const { formatPackageImportSummary } = await import("../domains/portal/www/js/modules/core_rooms_admin.js?v=1796500060");

  const drySealed = formatPackageImportSummary({
    sealed_pack: true,
    pack_id: "triage",
    pack_version: "1.0.0",
    pack_seq: 1,
    counts: { to_upsert: 20, to_prune: 2, blocked_prunes: 0 },
    nodes_to_upsert: ["triage", "triage.console"],
    nodes_to_prune: ["triage.old.a", "triage.old.b"]
  }, "sync_scoped", true);
  assert.ok(drySealed.statusText.includes("20 nodes to upsert") && drySealed.statusText.includes("-2 prune"));
  assert.ok(drySealed.previewText.includes("Upsert: 20") && drySealed.previewText.includes("triage.console"));

  const appliedSealed = formatPackageImportSummary({
    sealed_pack: true,
    pack_id: "triage",
    pack_version: "1.0.0",
    pack_seq: 2,
    counts: { upserted: 20, pruned: 0, blocked_prunes: 0 }
  }, "sync_scoped", false);
  assert.ok(appliedSealed.statusText.includes("20 nodes upserted") && appliedSealed.statusText.includes("seq 2"));

  const dryStd = formatPackageImportSummary({
    import_mode: "merge",
    scope_mode: "full_system",
    counts: { to_insert: 1, to_update: 3, to_seed_settings: 2, to_keep_settings: 5, to_prune: 0, blocked_prunes: 0 }
  }, "merge", true);
  assert.ok(dryStd.statusText.includes("+1 insert") && dryStd.statusText.includes("~3 update"));

  const wfSrc = read("domains/portal/www/js/modules/group_b_workflows.js");
  assert.equal(wfSrc.includes("⊞") || wfSrc.includes("⊟"), false, "no raw box-plus/minus glyphs in folder menu");
  assert.ok(wfSrc.includes("document.body.appendChild(menu);\n    hydrateSvgIcons(menu);"), "folder context menu must hydrate SVGs");
  assert.ok(wfSrc.includes('id="wf-dir-expand-all"') && wfSrc.includes('iconSpanHtml("maximize-2", { size: 13 })'));
  assert.ok(wfSrc.includes('id="wf-dir-collapse-all"') && wfSrc.includes('iconSpanHtml("minimize-2", { size: 13 })'));

  const inspSrc = read("domains/portal/www/js/modules/wf_inspector_monitors.js");
  assert.equal(inspSrc.includes("⤢"), false, "no raw diagonal arrow glyphs in inspector");
  assert.equal(inspSrc.includes("pill.innerHTML"), false, "expand pill must use pure DOM");
  assert.ok(inspSrc.includes('createSvgIcon("maximize-2", { size: 11 })'));
});

test("Batch 11C: Pre-Demo Enterprise UI Polish, unified Save, external_ids KV, Studio overflow, & ROOM_TURN_ERROR", () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");

  // Cache-buster bumped cleanly
  const entHtml = read("domains/portal/www/enterprise.html");
  const entBoot = read("domains/portal/www/js/enterprise_boot.js");
  assert.ok(entHtml.includes("?v=1796500060") && !entHtml.includes("?v=1796500037"));
  assert.equal(entHtml.includes("ent-workspace-link"), false, "enterprise.html must omit #ent-workspace-link");
  assert.equal(entBoot.includes("ent-workspace-link"), false, "enterprise_boot.js must omit #ent-workspace-link");

  // Flush sticky headers & Class Explorer label cleanup (keeping .cx-bulk-sticky-bar intact)
  const trackerSrc = read("domains/portal/www/js/modules/tracker_board.js");
  const adminSrc = read("domains/portal/www/js/modules/core_rooms_admin.js");
  const cxSrc = read("domains/portal/www/js/modules/class_explorer.js");
  const wfSrc = read("domains/portal/www/js/modules/group_b_workflows.js");
  const shellCss = read("domains/portal/www/css/enterprise_shell.css");
  assert.ok(trackerSrc.includes("background:var(--bg-panel)") && trackerSrc.includes("margin:0;top:0;"));
  assert.ok(adminSrc.includes("margin:0;top:0;padding:12px 14px;background:var(--bg-panel);"));
  assert.ok(cxSrc.includes("cx-bulk-sticky-bar") && cxSrc.includes("Settings Editor — "));
  assert.equal(/Bulk Edit|Edit Bulk|Bulk Settings/.test(cxSrc), false, "user-facing Bulk labels removed in Class Explorer");
  assert.ok(shellCss.includes(".ent-layout-personas-3pane") && shellCss.includes(".ent-layout-personas-2pane"));

  // Users & Personas: unclipped radar, unified Save, KV external_ids editor
  const idSrc = read("domains/portal/www/js/modules/group_c_identity_cognition.js");
  assert.ok(idSrc.includes('viewBox="0 0 280 240"'), "radar viewBox widened to prevent label clipping");
  assert.ok(idSrc.includes('bus.getState?.("personaMechanicsDraftGetter")'), "unified Save reads personaMechanicsDraftGetter");
  assert.ok(idSrc.includes('bus.setState?.("personaMechanicsDraftGetter", mechanicsDraftGetter)'), "mechanics module publishes draft getter");
  assert.ok(idSrc.includes("metadata.external_ids") && idSrc.includes("external_ids: nextExternalIds"), "structured KV external_ids editor wired");

  // Studio overflow menu, loopback tooltip, member sandbox banner, & monochrome folder SVGs
  assert.ok(wfSrc.includes('id="wf-more-menu-btn"') && wfSrc.includes('id="wf-member-sandbox-banner"'));
  assert.ok(wfSrc.includes("<title>${loopTip}</title>"), "loopback edge includes SVG <title> tooltip");
  const treeSrc = read("domains/portal/www/js/tree_navigator.js");
  assert.equal(treeSrc.includes("📁") || treeSrc.includes("📂") || treeSrc.includes("⊞") || treeSrc.includes("⊟"), false,
    "tree_navigator.js must use monochrome SVGs instead of emoji folder/box glyphs");
  assert.ok(treeSrc.includes("hydrateSvgIcons(hostEl)"));

  // Prompt Simulator sticky header, SDLC min-width:0, Topology cpu_onnx, & ROOM_TURN_ERROR
  const simSrc = read("domains/portal/www/js/modules/prompt_simulator.js");
  const sdlcSrc = read("domains/portal/www/js/modules/sdlc_studio.js");
  const sysSrc = read("domains/portal/www/js/modules/group_d_system_ops.js");
  assert.ok(simSrc.includes('className: "flock-sticky-hdr flock-ws-only-hdr"'));
  assert.ok(sdlcSrc.includes("min-width:0"));
  assert.ok(sysSrc.includes('=== "cpu_onnx"'), "Topology matches cpu_onnx embedding workers");
  assert.ok(adminSrc.includes('evType === "ROOM_TURN_ERROR"') && adminSrc.includes('bus.on("ROOM_TURN_ERROR", handleRoomStreamEvent)') &&
    adminSrc.includes('bus.on("ROOM_TURN_ERROR", handleWingmanStreamEvent)'), "ROOM_TURN_ERROR handled in dispatcher, Chat Stream, and Wingman");
});

test("Batch 11D: Identities header, Rooms/Files SVG polish & drawer flush header, no generic robot emoji, System Logs header, Topology active filter, E163 title flash, E164 & ?v=1796500060", async () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");

  // Cache-buster uniform at ?v=1796500060 (zero 1796500038 in Portal)
  for (const fp of listPortalFiles()) {
    const s = fs.readFileSync(fp, "utf8");
    assert.equal(s.includes("1796500038"), false, `Stale ?v=1796500038 in ${fp}`);
  }

  // Identities rail header + button
  const idSrc = read("domains/portal/www/js/modules/group_c_identity_cognition.js");
  assert.ok(idSrc.includes('iconSpanHtml("users", { size: 13 })} IDENTITIES</span>'));
  assert.ok(idSrc.includes('id="id-new-btn"') && idSrc.includes("+ Identity</button>"));
  assert.equal(idSrc.includes("IDENTITY DIRECTORY"), false);

  // Files & Artifacts + Room Artifacts drawer clipping & monochrome SVGs
  const gaSrc = read("domains/portal/www/js/modules/group_a_rooms_files.js");
  assert.equal(gaSrc.includes("📂 ${escapeHtml(r.name)}"), false, "Room Repositories must use monochrome folder SVG");
  assert.equal(gaSrc.includes("🟢 Active") || gaSrc.includes("🎮 Servers & Apps") || gaSrc.includes("📁 Files"), false, "Room Artifacts filters must use monochrome SVGs");
  assert.ok(gaSrc.includes('class="ra-outer-scroller" style="display:flex;flex-direction:column;height:100%;padding:0;gap:0;'));
  assert.ok(gaSrc.includes('id="ra-add-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;"'));

  // Browse & Join Rooms pure-DOM SVGs + no filler "cleanly" in pack apply toast
  const adminSrc = read("domains/portal/www/js/modules/core_rooms_admin.js");
  assert.equal(adminSrc.includes("🌐 Browse & Join Rooms"), false);
  assert.equal(adminSrc.includes("🔒 Private") || adminSrc.includes("🦉 Whisper") || adminSrc.includes("🌐 Public"), false);
  assert.equal(adminSrc.includes("Sealed pack applied cleanly.") || adminSrc.includes("v2 bundle applied cleanly."), false);
  assert.ok(adminSrc.includes("Sealed pack applied.") && adminSrc.includes("v2 bundle applied."));

  // Create New Room persona dropdown never emits generic robot emoji
  for (const rel of ["domains/portal/www/js/enterprise_boot.js", "domains/portal/www/js/portal_boot.js"]) {
    const bootSrc = read(rel);
    assert.equal(bootSrc.includes('|| "🤖"'), false, `${rel} must not fallback to robot emoji`);
    assert.ok(bootSrc.includes('rawIcon !== "🤖"'), `${rel} must strip stored generic robot emoji`);
  }

  // System Logs header, Topology monochrome header & active filter pill
  const opsSrc = read("domains/portal/www/js/modules/group_d_system_ops.js");
  assert.ok(opsSrc.includes("System Log Stream") && opsSrc.includes("DCG Workflow Execution &amp; Live Container Runtime Logs"));
  assert.ok(opsSrc.includes('color:var(--text);">${iconSpanHtml("network", { size: 18 })}') && !opsSrc.includes('color:var(--accent-text);">${iconSpanHtml("network", { size: 18 })}'));
  assert.ok(opsSrc.includes('id="fv-toggle-inactive"') && opsSrc.includes("Show Inactive"));

  const { isTopologyWorkerActive } = await import("../domains/portal/www/js/modules/topology_classify.js?v=1796500060");
  assert.equal(isTopologyWorkerActive({ tierId: "tier_edge", online: false, isSatellite: true }), true);
  assert.equal(isTopologyWorkerActive({ tierId: "tier_workers", slug: "postgres", online: false, isSatellite: true }), true);
  assert.equal(isTopologyWorkerActive({ tierId: "tier_workers", slug: "qwen4_default", isVirtual: true, isSatellite: true, engine: { enabled: true, is_boot_preset: true, backend: "llama_cpp" } }), true);
  assert.equal(isTopologyWorkerActive({ tierId: "tier_workers", slug: "geminiapi", isVirtual: true, isSatellite: true, engine: { enabled: true, is_boot_preset: false, backend: "gemini_api" } }), true);
  assert.equal(isTopologyWorkerActive({ tierId: "tier_workers", slug: "default", isVirtual: true, isSatellite: true, engine: { enabled: true, is_boot_preset: false, is_default: false, backend: "vllm" } }), false);
  assert.equal(isTopologyWorkerActive({ tierId: "tier_workers", slug: "heavy_reasoning", isVirtual: true, isSatellite: true, engine: { enabled: false, is_boot_preset: true, backend: "vllm" } }), false);
  assert.equal(isTopologyWorkerActive({ tierId: "tier_workers", slug: "stopped_pod", isVirtual: false, isSatellite: true, online: false }), false);

  // E163: EnterpriseShellManager clears title flash on focus/visibility/pointerdown/destroy
  const entShellSrc = read("domains/portal/www/js/enterprise_shell.js");
  assert.ok(entShellSrc.includes("this._initAlertLifecycleListeners()") && entShellSrc.includes('opts?.reason || opts?.type'));
  assert.ok(entShellSrc.includes('window.addEventListener("focus", clearIfVisible)') && entShellSrc.includes('document.addEventListener("visibilitychange", clearIfVisible)'));
  assert.ok(entShellSrc.includes('window.addEventListener("pointerdown", clearIfVisible') && entShellSrc.includes('window.addEventListener("keydown", clearIfVisible'));
  assert.ok(entShellSrc.includes("this.stopTitleFlash();") && entShellSrc.includes("destroy()"));

  // E164: revoke_principal_sessions exposed for catalog sync while mint_break_glass_session remains NON_RPC_METHODS
  const dagSrc = read("substrate/workflow/drivers/dag_engine_driver.py");
  const nrBlock = dagSrc.slice(dagSrc.indexOf("NON_RPC_METHODS = frozenset({"), dagSrc.indexOf("NON_RPC_METHODS = frozenset({") + 160);
  assert.ok(nrBlock.includes('"mint_break_glass_session"'), "mint_break_glass_session must remain in NON_RPC_METHODS");
  assert.equal(nrBlock.includes('"revoke_principal_sessions"'), false, "revoke_principal_sessions must be removed from NON_RPC_METHODS");
});

test("Batch 11E: surface exposure, top-shell info popover, unified Pattern 1/2 headers, floating Studio overflow menu & ?v=1796500060", async () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");

  // 1. Uniform ?v=1796500060 across all Portal files (zero 1796500039)
  for (const fp of listPortalFiles()) {
    const s = fs.readFileSync(fp, "utf8");
    assert.equal(s.includes("1796500039"), false, `Stale ?v=1796500039 in ${fp}`);
  }

  // 2. Top-shell info popover without native title collision
  const entHtml = read("domains/portal/www/enterprise.html");
  assert.ok(entHtml.includes('id="ent-page-info"') && entHtml.includes('id="ent-page-info-icon"') && entHtml.includes('id="ent-page-info-tip"'));
  assert.ok(entHtml.includes('aria-describedby="ent-page-info-tip"'));
  const infoTag = entHtml.slice(entHtml.indexOf('id="ent-page-info"'), entHtml.indexOf(">", entHtml.indexOf('id="ent-page-info"')) + 1);
  assert.equal(/\btitle=/.test(infoTag), false, "ent-page-info must omit native title attribute");

  const { PAGE_DESCRIPTIONS, resolvePageDescription } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");
  assert.ok(Object.keys(PAGE_DESCRIPTIONS).length >= 21, "PAGE_DESCRIPTIONS covers all core portal pages (zero pack-specific coupling)");
  assert.ok(resolvePageDescription({ id: "rooms", description: "" }).length > 10);
  assert.equal(resolvePageDescription({ id: "ext_demo", modules: [{ role: "primary", description: "Pack-supplied page description." }] }), "Pack-supplied page description.");
  const entShellSrc = read("domains/portal/www/js/enterprise_shell.js");
  assert.ok(entShellSrc.includes('createSvgIcon("info", { size: 14 })'));
  assert.ok(entShellSrc.includes('removeAttribute?.("title")'));

  // 3. Shared Pattern 1/2 header classes + Workspace-only hiding rule
  const entCss = read("domains/portal/www/css/enterprise_shell.css");
  assert.match(entCss, /\.ent-shell\s+\.flock-ws-only-hdr\s*\{\s*display:\s*none\s*!important;/);
  assert.ok(entCss.includes(".flock-page-toolbar") && entCss.includes(".flock-pane-hdr--rail") && entCss.includes(".flock-pane-hdr--detail"));
  const idxHtml = read("domains/portal/www/index.html");
  assert.ok(idxHtml.includes(".flock-page-toolbar") && idxHtml.includes(".flock-pane-hdr--rail") && idxHtml.includes(".flock-pane-hdr--detail"));

  // JOINED ROOMS flush rail + padded body; Package Manager keeps #pkg-refresh-btn
  const adminSrc = read("domains/portal/www/js/modules/core_rooms_admin.js");
  assert.ok(adminSrc.includes("flock-pane-hdr--rail") && adminSrc.includes("rooms-list-body"));
  assert.ok((adminSrc.includes('id="pkg-refresh-btn"') || adminSrc.includes('id: "pkg-refresh-btn"')) && adminSrc.includes("flock-ws-only-hdr"));

  // Data Graph Explorer appends grid inside bodyWrap
  const dgSrc = read("domains/portal/www/js/modules/data_graph_explorer.js");
  assert.ok(dgSrc.includes("bodyWrap.appendChild(grid);") && dgSrc.includes("flock-page-toolbar"));

  // 4. EdgeClient exposes surface
  const edgeSrc = read("domains/portal/www/js/crypto_edge.js");
  assert.ok(edgeSrc.includes('this.surface = "edge"') && edgeSrc.includes("boot.surface"));

  // 5. Workflow Studio floating body-portaled #wf-more-menu & canInvokeWorkflowOnSurface
  const wfSrc = read("domains/portal/www/js/modules/group_b_workflows.js");
  assert.ok(wfSrc.includes("document.body.appendChild(menu)") && wfSrc.includes("position:fixed;z-index:9500"));
  assert.ok(wfSrc.includes("closeMoreMenu();") && wfSrc.includes("activeMoreMenuCleanup"));
  assert.equal(wfSrc.includes('<div id="wf-more-menu"'), false, "#wf-more-menu must not be nested inside header HTML");

  const { canInvokeWorkflowOnSurface } = await import("../domains/portal/www/js/modules/group_b_workflows.js?v=1796500060");
  assert.equal(canInvokeWorkflowOnSurface({ allowed_surfaces: ["edge", "http"] }, "edge").allowed, true);
  assert.equal(canInvokeWorkflowOnSurface({ allowed_surfaces: ["http", "uds"] }, "http").allowed, true);
  const denied = canInvokeWorkflowOnSurface({ allowed_surfaces: ["uds", "cron"] }, "edge");
  assert.equal(denied.allowed, false);
  assert.ok(denied.reason.includes("uds, cron") && denied.reason.includes("Internal, bus, and cron workflows"));
  assert.equal(canInvokeWorkflowOnSurface({ allowed_surfaces: [] }, "edge").allowed, false);
});

test("Batch 11E-1: trademark purge, Files detail header padding, SDLC rail header layout, & ?v=1796500060", () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");
  const forbiddenBrandRe = new RegExp("pe" + "ga", "i");

  // 1. Uniform ?v=1796500060 (zero 1796500040) & zero forbidden trademark references across Portal + Triage UI
  for (const fp of listPortalFiles()) {
    const s = fs.readFileSync(fp, "utf8");
    assert.equal(s.includes("1796500040"), false, `Stale ?v=1796500040 in ${fp}`);
    assert.equal(forbiddenBrandRe.test(s), false, `Forbidden legacy brand token found in ${fp}`);
  }
  const tqSrc = read("packs/triage/www/triage_queue.js");
  assert.equal(forbiddenBrandRe.test(tqSrc), false, "Forbidden legacy brand token found in triage_queue.js");

  // 2. Files & Artifacts right-pane detail header margin/padding override
  const entCss = read("domains/portal/www/css/enterprise_shell.css");
  assert.match(entCss, /\.flock-sticky-hdr\.flock-pane-hdr--detail\s*\{\s*margin:\s*0;\s*padding:\s*8px 14px;/);
  const gaSrc = read("domains/portal/www/js/modules/group_a_rooms_files.js");
  assert.ok(gaSrc.includes('class="flock-sticky-hdr flock-pane-hdr--detail" style="margin:0;top:0;padding:8px 14px;"'));

  // 3. SDLC Studio left-rail header keeps title + buttons flush and moves status filter below divider
  const sdlcSrc = read("domains/portal/www/js/modules/sdlc_studio.js");
  assert.ok(sdlcSrc.includes("SDLC JOBS</span>"));
  assert.ok(sdlcSrc.includes('id="sdlc-new-btn" type="button" class="btn btn-sm" style="white-space:nowrap;flex-shrink:0;"'));
  assert.ok(sdlcSrc.indexOf("SDLC JOBS") < sdlcSrc.indexOf('id="sdlc-status-filter"'));
  assert.ok(sdlcSrc.indexOf('id="sdlc-new-btn"') < sdlcSrc.indexOf('id="sdlc-status-filter"'));
});

test("Batch 11E-2: Pattern 2 rail header nowrap/shortened labels & ?v=1796500060", () => {
  const read = (rel) => fs.readFileSync(path.resolve(rel), "utf8");

  // 1. Uniform ?v=1796500060 (zero 1796500041)
  for (const fp of listPortalFiles()) {
    const s = fs.readFileSync(fp, "utf8");
    assert.equal(s.includes("1796500041"), false, `Stale ?v=1796500041 in ${fp}`);
  }

  // 2. Shared rail header icon shrink & button nowrap rules in Enterprise and Workspace CSS
  const entCss = read("domains/portal/www/css/enterprise_shell.css");
  const idxHtml = read("domains/portal/www/index.html");
  assert.match(entCss, /\.flock-pane-hdr-label\s+svg,[\s\S]*?flex-shrink:\s*0;/);
  assert.match(entCss, /\.flock-pane-hdr--rail\s+\.btn\s*\{[\s\S]*?white-space:\s*nowrap;[\s\S]*?flex-shrink:\s*0;/);
  assert.ok(idxHtml.includes(".flock-pane-hdr-label svg, .flock-pane-hdr-label .flock-svg-icon { flex-shrink: 0; }"));
  assert.ok(idxHtml.includes(".flock-pane-hdr--rail .btn { white-space: nowrap; flex-shrink: 0; }"));

  // 3. Shortened rail labels & nowrap/flex-shrink on + Engine, + Profile, + Skill
  const engSrc = read("domains/portal/www/js/modules/cognition_engines.js");
  assert.ok(engSrc.includes("ENGINES (${engines.length})"));
  assert.equal(engSrc.includes("INFERENCE ENGINES ("), false);
  assert.ok(engSrc.includes('id: "ce-new-btn", className: "btn btn-sm", type: "button", style: "white-space:nowrap;flex-shrink:0;", text: "+ Engine"'));

  const cogSrc = read("domains/portal/www/js/modules/group_c_identity_cognition.js");
  assert.ok(cogSrc.includes("PROFILES (${profiles.length})"));
  assert.equal(cogSrc.includes("COGNITIVE PROFILES ("), false);
  assert.ok(cogSrc.includes("SKILLS (${skills.length})"));
  assert.equal(cogSrc.includes("SKILLS DIRECTORY (${"), false);
  assert.ok(cogSrc.includes('id: "cp-new-btn", className: "btn btn-sm", type: "button", style: "white-space:nowrap;flex-shrink:0;", text: "+ Profile"'));
  assert.ok(cogSrc.includes('id="sk-new-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;">+ Skill</button>'));

  // 4. Other Pattern 2 rail buttons explicitly nowrap + flex-shrink:0
  const wpSrc = read("domains/portal/www/js/modules/cognition_workpools.js");
  assert.ok(wpSrc.includes('id="wp-refresh-btn"') && wpSrc.includes('white-space:nowrap;flex-shrink:0;'));
  const tbSrc = read("domains/portal/www/js/modules/tracker_board.js");
  assert.ok(tbSrc.includes('id="tl-report-btn"') && tbSrc.includes('white-space:nowrap;flex-shrink:0;'));
  const admSrc = read("domains/portal/www/js/modules/core_rooms_admin.js");
  assert.ok(admSrc.includes('id="mod-new-room-btn" class="btn btn-sm" type="button" style="white-space:nowrap;flex-shrink:0;"'));
});

test("Batch 13A: Package Manager pure-DOM tabs, semver, CLI builder, & uiConfirm requireText", async () => {
  const {
    compareSemver,
    buildTrustCliCommand,
    computeRegistryPackStatus,
    renderInstalledTrustTab,
    renderRegistryTab,
  } = await import("../domains/portal/www/js/modules/package_manager_tabs.js?v=1796500060");

  // 1. Pure helpers
  assert.equal(compareSemver("0.14.0", "0.13.0"), 1);
  assert.equal(compareSemver("0.13.0", "0.13.0"), 0);
  assert.equal(compareSemver("0.12.9", "0.13.0"), -1);
  assert.ok(buildTrustCliCommand("add", { publisher_id: "acme", key_id: "k1", allowed_prefixes: ["acme."], not_after: "2028-01-01T00:00:00Z" }).includes("./fos pack trust add --publisher-id acme --key-id k1"));
  assert.equal(buildTrustCliCommand("revoke", { publisher_id: "acme", key_id: "k1" }), "./fos pack trust revoke --publisher-id acme --key-id k1");
  assert.equal(computeRegistryPackStatus({ pack_id: "acme.ops", pack_seq: 2, sealed: true }, { "acme.ops": { pack_seq: 1 } }, []), "update_available");
  assert.equal(computeRegistryPackStatus({ pack_id: "acme.ops", pack_seq: 2, sealed: true }, { "acme.ops": { pack_seq: 2 } }, []), "installed");
  assert.equal(computeRegistryPackStatus({ pack_id: "news.starter", pack_seq: 1, sealed: false }, {}, ["news"]), "installed");
  assert.equal(computeRegistryPackStatus({ pack_id: "other.pack", pack_seq: 1, sealed: false }, {}, ["news"]), "not_installed");

  // 2. Minimal DOM shim to verify pure-DOM rendering & callbacks
  const makeEl = (tag) => {
    const node = {
      tagName: String(tag).toUpperCase(),
      className: "",
      textContent: "",
      style: { cssText: "" },
      dataset: {},
      attributes: {},
      children: [],
      listeners: {},
      disabled: false,
      value: "",
      htmlFor: "",
      id: "",
      title: "",
      type: "",
      href: "",
      target: "",
      rel: "",
      placeholder: "",
      autocomplete: "",
      setAttribute(k, v) { this.attributes[k] = String(v); },
      appendChild(ch) {
        if (ch && ch._isFrag) {
          this.children.push(...ch.children);
        } else if (ch) {
          this.children.push(ch);
        }
        return ch;
      },
      replaceChildren(...items) {
        this.children = [];
        for (const it of items) this.appendChild(it);
      },
      addEventListener(evt, fn) {
        (this.listeners[evt] ||= []).push(fn);
      },
      removeEventListener(evt, fn) {
        if (!this.listeners[evt]) return;
        this.listeners[evt] = this.listeners[evt].filter((f) => f !== fn);
      },
      remove() { this._removed = true; },
      focus() {},
    };
    return node;
  };
  const findAll = (root, pred, out = []) => {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const ch of root.children || []) findAll(ch, pred, out);
    return out;
  };

  const prevDoc = globalThis.document;
  const docBody = makeEl("body");
  globalThis.document = {
    body: docBody,
    activeElement: null,
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    createTextNode: (t) => ({ tagName: "#TEXT", textContent: String(t), children: [] }),
    createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { if (c && c._isFrag) this.children.push(...c.children); else this.children.push(c); } }),
    getElementById: (id) => findAll(docBody, (n) => n.id === id)[0] || null,
    addEventListener: () => {},
    removeEventListener: () => {},
  };

  try {
    // Installed Packs & Trust tab
    const instHost = makeEl("div");
    let uninstalled = null;
    let exportedDom = null;
    let copiedCmd = null;
    renderInstalledTrustTab(instHost, {
      data: {
        core_version: "0.13.0",
        sealed_packs: [{
          pack_id: "acme.triage",
          pack_version: "1.0.0",
          pack_seq: 3,
          publisher_id: "acme",
          key_id: "k1",
          manifest_digest: "abcd1234abcd1234",
          installed_at: 1790000000,
          expected_node_count: 20,
          live_owned_count: 20,
          integrity_ok: true,
        }],
        unsealed_domains: [{
          domain: "news",
          node_count: 46,
          workflow_count: 10,
          setting_count: 13,
          ui_module_count: 0,
        }],
        trust_store: {
          read_only_enforced: true,
          active_count: 1,
          publishers: [{
            publisher_id: "acme",
            key_id: "k1",
            suite: "cnsa2-mldsa87-sha512",
            allowed_prefixes: ["acme."],
            not_after: "2099-01-01T00:00:00Z",
            revoked: false,
            spki_fingerprint: "abcd:1234:ef56:7890",
            status: "active",
            status_reason: "",
          }],
        },
      },
      onUninstallPack: (pk) => { uninstalled = pk.pack_id; },
      onQuickExportDomain: (d) => { exportedDom = d; },
      onCopyCommand: (cmd) => { copiedCmd = cmd; },
    });
    const uninstBtn = findAll(instHost, (n) => String(n.className).includes("pkg-uninstall-btn"))[0];
    assert.ok(uninstBtn, "Must render Uninstall button for sealed pack");
    uninstBtn.listeners.click[0]();
    assert.equal(uninstalled, "acme.triage");

    const expBtn = findAll(instHost, (n) => String(n.className).includes("pkg-quick-export-btn"))[0];
    assert.ok(expBtn, "Must render Export Domain button for unsealed domain");
    expBtn.listeners.click[0]();
    assert.equal(exportedDom, "news");
    const domUninstBtns = findAll(instHost, (n) => n.tagName === "BUTTON" && String(n.className).includes("pkg-uninstall-domain-btn"));
    assert.equal(domUninstBtns.length, 1, "Unsealed domains expose typed-confirmation Uninstall button (Batch 15B)");
    assert.equal(domUninstBtns[0].dataset.domain, "news");

    const revCopyBtn = findAll(instHost, (n) => String(n.className).includes("pkg-copy-revoke-trust-btn"))[0];
    assert.ok(revCopyBtn);
    revCopyBtn.listeners.click[0]();
    assert.ok(copiedCmd.includes("trust revoke --publisher-id acme --key-id k1"));

    // Registry air-gap state
    const regHost = makeEl("div");
    let openedSetting = null;
    renderRegistryTab(regHost, {
      data: { configured: false, packs: [] },
      onOpenSettings: (cp) => { openedSetting = cp; },
    });
    const openBtn = findAll(regHost, (n) => String(n.className).includes("pkg-open-registry-setting-btn"))[0];
    assert.ok(openBtn, "Air-gap state must render Open Setting button");
    openBtn.listeners.click[0]();
    assert.equal(openedSetting, "system.pack_registry_url");

    // Registry configured state: soft requires_core_min warning, safe https docs link, Fetch & Preview callback
    let fetchedPack = null;
    renderRegistryTab(regHost, {
      data: {
        configured: true,
        registry_url: "https://packs.example.com/index.json",
        index_sha256: "a".repeat(64),
        core_version: "0.13.0",
        installed_sealed: {},
        installed_unsealed_domains: [],
        packs: [{
          pack_id: "acme.future",
          title: "Future Pack",
          version: "2.0.0",
          pack_seq: 5,
          tier: "commercial",
          sealed: true,
          publisher_id: "acme",
          description: "Requires newer Core.",
          bundle_url: "https://packs.example.com/future.flock.json",
          sha256: "b".repeat(64),
          requires_core_min: "0.14.0",
          docs_url: "https://docs.example.com/future",
        }],
      },
      onFetchAndPreview: (pk) => { fetchedPack = pk.pack_id; },
    });
    const warnPill = findAll(regHost, (n) => n.textContent.includes("Requires Core >= 0.14.0"))[0];
    assert.ok(warnPill, "Must show soft requires_core_min warning pill");
    const docsLink = findAll(regHost, (n) => n.tagName === "A")[0];
    assert.ok(docsLink && docsLink.href === "https://docs.example.com/future" && docsLink.rel === "noopener noreferrer");
    const fetchBtn = findAll(regHost, (n) => String(n.className).includes("pkg-registry-fetch-btn"))[0];
    assert.ok(fetchBtn);
    fetchBtn.listeners.click[0]();
    assert.equal(fetchedPack, "acme.future");

    // uiConfirm({ requireText }) keeps ok disabled until exact match
    const { uiConfirm } = await import("../domains/portal/www/js/ui_chrome.js?v=1796500060");
    const prevOverride = globalThis.__flockUiConfirmOverride;
    delete globalThis.__flockUiConfirmOverride;
    try {
      const p = uiConfirm({ title: "Uninstall", message: "Confirm", danger: true, requireText: "acme.triage" });
      const okBtn = findAll(docBody, (n) => n.id === "flock-dialog-ok")[0];
      const reqInp = findAll(docBody, (n) => n.id === "flock-dialog-require-input")[0];
      assert.ok(okBtn && reqInp);
      assert.equal(okBtn.disabled, true);
      okBtn.listeners.click[0]();
      assert.equal(okBtn.disabled, true, "Click while disabled must not confirm");
      reqInp.value = "wrong";
      reqInp.listeners.input[0]();
      assert.equal(okBtn.disabled, true);
      reqInp.value = "acme.triage";
      reqInp.listeners.input[0]();
      assert.equal(okBtn.disabled, false);
      okBtn.listeners.click[0]();
      assert.equal(await p, true);
    } finally {
      if (prevOverride) globalThis.__flockUiConfirmOverride = prevOverride;
    }

    // Zero stale ?v=1796500044 anywhere in Portal files
    for (const fp of listPortalFiles()) {
      const s = fs.readFileSync(fp, "utf8");
      assert.equal(s.includes("1796500044"), false, `Stale ?v=1796500044 in ${fp}`);
    }
  } finally {
    globalThis.document = prevDoc;
  }
});

test("Batch 13B: pure-SVG reports viewer, CSV formula guard, sorting, & @media print", async () => {
  const {
    sanitizeCsvCell,
    buildCsvText,
    formatMetricValue,
    sortReportRows,
    renderSvgBarChart,
    renderSvgLineChart,
    renderSvgDonutChart,
    createReportsViewerModule,
  } = await import("../domains/portal/www/js/modules/reports_viewer.js?v=1796500060");

  // 1. OWASP CSV formula-injection neutralization + finite negative numeric preservation + RFC 4180
  assert.equal(sanitizeCsvCell("=SUM(A1:A2)"), "'=SUM(A1:A2)");
  assert.equal(sanitizeCsvCell("+1+1"), "'+1+1");
  assert.equal(sanitizeCsvCell("-1+1"), "'-1+1");
  assert.equal(sanitizeCsvCell("@cmd"), "'@cmd");
  assert.equal(sanitizeCsvCell("\t=1"), "'\t=1");
  assert.equal(sanitizeCsvCell("\r=1"), "\"'\r=1\"");
  assert.equal(sanitizeCsvCell(-42.5), "-42.5");
  assert.equal(sanitizeCsvCell("-12.5"), "-12.5");
  assert.equal(sanitizeCsvCell('a, "b"'), '"a, ""b"""');
  assert.equal(sanitizeCsvCell(null), "");
  const csv = buildCsvText(
    [{ key: "name", label: "Name" }, { key: "val", label: "Value" }],
    [{ name: "=cmd", val: -7 }]
  );
  assert.equal(csv, "Name,Value\r\n'=cmd,-7");

  // 2. Metric formatting & deterministic sorting
  assert.equal(formatMetricValue(1234, "integer"), "1,234");
  assert.equal(formatMetricValue(98.44, "percent"), "98.4%");
  assert.equal(formatMetricValue(1500, "duration_ms"), "1.50 s");
  assert.equal(formatMetricValue(42.3, "duration_ms"), "42.3 ms");
  assert.deepEqual(
    sortReportRows([{ v: 10 }, { v: null }, { v: 2 }, { v: 25 }], "v", "integer", "desc").map((r) => r.v),
    [25, 10, 2, null]
  );

  // 3. Pure-SVG charts (populated + empty) under minimal DOM shim
  const makeEl = (tag, ns = null) => {
    const node = {
      tagName: String(tag).toUpperCase(),
      namespaceURI: ns,
      className: "",
      textContent: "",
      style: { cssText: "" },
      dataset: {},
      attributes: {},
      children: [],
      listeners: {},
      disabled: false,
      value: "",
      checked: false,
      id: "",
      type: "",
      colSpan: 1,
      setAttribute(k, v) { this.attributes[k] = String(v); },
      appendChild(ch) {
        if (ch && ch._isFrag) this.children.push(...ch.children);
        else if (ch) this.children.push(ch);
        return ch;
      },
      replaceChildren(...items) {
        this.children = [];
        for (const it of items) this.appendChild(it);
      },
      addEventListener(evt, fn) { (this.listeners[evt] ||= []).push(fn); },
      querySelector(sel) {
        const find = (n) => {
          if (sel.startsWith("#") && n.id === sel.slice(1)) return n;
          for (const ch of n.children || []) {
            const hit = find(ch);
            if (hit) return hit;
          }
          return null;
        };
        return find(this);
      },
    };
    return node;
  };
  const findAll = (root, pred, out = []) => {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const ch of root.children || []) findAll(ch, pred, out);
    return out;
  };

  const prevDoc = globalThis.document;
  globalThis.document = {
    createElement: (t) => makeEl(t),
    createElementNS: (ns, t) => makeEl(t, ns),
    createTextNode: (t) => ({ tagName: "#TEXT", textContent: String(t), children: [] }),
    createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { if (c && c._isFrag) this.children.push(...c.children); else this.children.push(c); } }),
  };

  try {
    const barSvg = renderSvgBarChart([{ label: "wf.a", value: 5 }, { label: "wf.b", value: 2 }], { xKey: "label", yKey: "value", title: "Top Failing" });
    assert.equal(barSvg.namespaceURI, "http://www.w3.org/2000/svg");
    assert.ok(findAll(barSvg, (n) => n.tagName === "RECT").length >= 4);
    assert.equal(renderSvgBarChart([], {}).attributes["aria-label"], "No data for this window");

    const lineSvg = renderSvgLineChart([{ day: "2026-12-20", total: 10 }, { day: "2026-12-21", total: 20 }], { xKey: "day", yKey: "total", title: "Trend" });
    assert.equal(lineSvg.namespaceURI, "http://www.w3.org/2000/svg");
    assert.ok(findAll(lineSvg, (n) => n.tagName === "POLYLINE").length === 1);
    const xTicks = findAll(lineSvg, (n) => n.tagName === "TEXT" && (n.textContent === "2026-12-20" || n.textContent === "2026-12-21"));
    assert.equal(xTicks.length, 2);
    assert.equal(xTicks[0].attributes["text-anchor"], "start");
    assert.equal(xTicks[1].attributes["text-anchor"], "end");
    const densePts = Array.from({ length: 10 }, (_, i) => ({ day: `2026-12-${String(i + 10)}`, total: i + 1 }));
    const denseSvg = renderSvgLineChart(densePts, { xKey: "day", yKey: "total", title: "Dense" });
    const denseTicks = findAll(denseSvg, (n) => n.tagName === "TEXT" && String(n.textContent).startsWith("2026-12-"));
    assert.equal(denseTicks[0].attributes["text-anchor"], "start");
    assert.equal(denseTicks[denseTicks.length - 1].attributes["text-anchor"], "end");
    assert.equal(renderSvgLineChart([], {}).attributes["aria-label"], "No trend points for this window");

    const donutSvg = renderSvgDonutChart([{ label: "completed", value: 9 }, { label: "failed", value: 1 }], { labelKey: "label", valueKey: "value", title: "Status" });
    assert.equal(donutSvg.namespaceURI, "http://www.w3.org/2000/svg");
    assert.ok(findAll(donutSvg, (n) => n.tagName === "CIRCLE").length >= 3);
    assert.equal(renderSvgDonutChart([{ label: "zero", value: 0 }], {}).attributes["aria-label"], "No distribution data");

    // Mount module and verify direct data_workflow invocation (Q2=A)
    const calls = [];
    const fakeClient = {
      async call(route, payload) {
        calls.push([route, payload]);
        if (route === "system/report/list") {
          return {
            status: "ok",
            data: {
              reports: [{
                class_path: "tracker.issue_metrics",
                domain: "tracker",
                title: "Issue Tracker Metrics",
                description: "Metrics",
                is_sealed: false,
                pack_id: "",
                data: {
                  data_workflow: "tracker.report.issue_metrics",
                  parameters: [{ name: "window", label: "Window", type: "select", default: "all", options: [{ value: "all", label: "All" }] }],
                  layout: {
                    kpis: [{ key: "total_tickets", label: "Total", format: "integer" }],
                    charts: [{ id: "by_sev", title: "By Severity", type: "donut", series_key: "by_severity", label_key: "label", value_key: "value" }],
                    table: { rows_key: "rows", title: "Tickets", columns: [{ key: "ticket_key", label: "Key", type: "string" }] },
                  },
                  export_formats: ["csv", "json"],
                },
              }],
            },
          };
        }
        return {
          status: "ok",
          data: {
            kpis: { total_tickets: 10 },
            series: { by_severity: [{ label: "medium", value: 10 }] },
            rows: [{ ticket_key: "INC-0001" }],
            generated_at: "2026-12-21T08:00:00Z",
          },
        };
      },
    };
    const mod = createReportsViewerModule({ client: fakeClient, bus: null });
    const host = makeEl("div");
    mod.mount(host);
    await new Promise((r) => setTimeout(r, 20));
    assert.deepEqual(calls.map((c) => c[0]), ["system/report/list", "tracker/report/issue_metrics"]);
    assert.deepEqual(calls[1][1], { window: "all" });
    mod.unmount();

    // 4. Print CSS + zero stale ?v=1796500060 across Portal files
    const entCss = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
    assert.ok(entCss.includes("@media print") && entCss.includes(".rep-rail"));
    for (const fp of listPortalFiles()) {
      const s = fs.readFileSync(fp, "utf8");
      assert.equal(s.includes("1796500047"), false, `Stale ?v=1796500047 in ${fp}`);
    }
  } finally {
    globalThis.document = prevDoc;
  }
});

test("Batch 14B: smart percent, donut counts, palette tokens, SVG spacing, and E137 mobile shell", async () => {
  const {
    CHART_PALETTE,
    formatSmartPercent,
    formatMetricValue,
    renderSvgBarChart,
    renderSvgLineChart,
    renderSvgDonutChart,
  } = await import("../domains/portal/www/js/modules/reports_viewer.js?v=1796500060");
  const { EnterpriseShellManager } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");

  // 1. Smart percent rounding (never rounds <100% up to 100.0% or tiny non-zero to 0.0%)
  assert.equal(formatSmartPercent(0), "0.0%");
  assert.equal(formatSmartPercent(0.036), "<0.1%");
  assert.equal(formatSmartPercent(0.099), "<0.1%");
  assert.equal(formatSmartPercent(99.9638), "99.96%");
  assert.equal(formatSmartPercent(99.999), "99.99%");
  assert.equal(formatSmartPercent(100), "100.0%");
  assert.equal(formatMetricValue(98.44, "percent"), "98.4%");
  assert.equal(formatMetricValue(null, "percent"), "—");

  // 2. CHART_PALETTE token validity across BOTH light and dark themes + zero --status-error
  const tokensCss = fs.readFileSync(path.resolve("domains/portal/www/css/portal_tokens.css"), "utf8");
  const lightStart = tokensCss.indexOf(':root[data-theme="light"]');
  const darkStart = tokensCss.indexOf(':root[data-theme="dark"]');
  const wsStart = tokensCss.indexOf(':root[data-theme="workspace"]');
  assert.ok(lightStart !== -1 && darkStart > lightStart && wsStart > darkStart);
  const lightBlock = tokensCss.slice(lightStart, darkStart);
  const darkBlock = tokensCss.slice(darkStart, wsStart);
  assert.equal(CHART_PALETTE.length, 7);
  for (const entry of CHART_PALETTE) {
    const m = /^var\((--[a-z0-9-]+)\)$/.exec(entry);
    assert.ok(m, `Expected CSS variable token, got ${entry}`);
    assert.ok(lightBlock.includes(`${m[1]}:`), `Missing ${m[1]} in light theme`);
    assert.ok(darkBlock.includes(`${m[1]}:`), `Missing ${m[1]} in dark theme`);
  }
  const repSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/reports_viewer.js"), "utf8");
  assert.equal(repSrc.includes("--status-error"), false, "reports_viewer.js must not reference undefined --status-error");

  // 3. Minimal SVG DOM harness for donut counts, 80px line-chart tick gap, and 8-digit bar padding
  const makeEl = (tag, ns = null) => {
    const node = {
      tagName: String(tag).toUpperCase(),
      namespaceURI: ns,
      attributes: {},
      dataset: {},
      style: {},
      children: [],
      listeners: {},
      className: "",
      textContent: "",
      title: "",
      _classes: new Set(),
      classList: {
        add(...cs) { cs.forEach((c) => node._classes.add(c)); },
        remove(...cs) { cs.forEach((c) => node._classes.delete(c)); },
        contains(c) { return node._classes.has(c); },
        toggle(c, force) {
          const on = force === undefined ? !node._classes.has(c) : Boolean(force);
          if (on) node._classes.add(c); else node._classes.delete(c);
          return on;
        },
      },
      setAttribute(k, v) { node.attributes[k] = String(v); },
      getAttribute(k) { return node.attributes[k] ?? null; },
      removeAttribute(k) { delete node.attributes[k]; },
      appendChild(ch) { if (ch && ch._isFrag) node.children.push(...ch.children); else if (ch) node.children.push(ch); return ch; },
      prepend(ch) { if (ch && ch._isFrag) node.children.unshift(...ch.children); else if (ch) node.children.unshift(ch); return ch; },
      replaceChildren(...items) { node.children = []; for (const it of items) node.appendChild(it); },
      addEventListener(evt, fn) { (node.listeners[evt] ||= []).push(fn); },
      removeEventListener(evt, fn) { node.listeners[evt] = (node.listeners[evt] || []).filter((f) => f !== fn); },
      dispatchEvent(evt) { for (const fn of [...(node.listeners[evt.type] || [])]) fn(evt); },
      querySelector(sel) {
        const hit = findAll(node, (n) => (sel.startsWith("#") ? n.id === sel.slice(1) : sel.startsWith(".") && n.className.split(/\s+/).includes(sel.slice(1))));
        return hit[0] || null;
      },
      querySelectorAll() { return []; },
    };
    return node;
  };
  const findAll = (root, pred, out = []) => {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const ch of root.children || []) findAll(ch, pred, out);
    return out;
  };

  const docListeners = {};
  const backBtnStore = { el: null };
  const prevDoc = globalThis.document;
  globalThis.document = {
    title: "FlockV",
    hidden: false,
    createElement: (t) => makeEl(t),
    createElementNS: (ns, t) => makeEl(t, ns),
    createTextNode: (t) => ({ tagName: "#TEXT", textContent: String(t), children: [] }),
    createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { if (c && c._isFrag) this.children.push(...c.children); else this.children.push(c); } }),
    getElementById: (id) => (id === "ent-mobile-back-btn" ? backBtnStore.el : null),
    addEventListener: (evt, fn) => { (docListeners[evt] ||= []).push(fn); },
    removeEventListener: (evt, fn) => { docListeners[evt] = (docListeners[evt] || []).filter((f) => f !== fn); },
  };

  try {
    // Donut legend includes raw formatted counts + smart percent + wider 460 viewBox
    const donut = renderSvgDonutChart(
      [{ label: "completed", value: 135319 }, { label: "failed", value: 49 }],
      { labelKey: "label", valueKey: "value", title: "Runs" }
    );
    assert.equal(donut.attributes.viewBox, "0 0 460 200");
    const donutTexts = findAll(donut, (n) => n.tagName === "TEXT").map((n) => n.textContent);
    assert.ok(donutTexts.some((t) => t.includes("135,319") && t.includes("99.96%")), `Missing completed legend count/pct in ${JSON.stringify(donutTexts)}`);
    assert.ok(donutTexts.some((t) => t.includes("49") && t.includes("<0.1%")), `Missing failed legend count/pct in ${JSON.stringify(donutTexts)}`);

    // Line chart keeps >= 80px clearance between interior ticks and endpoint ticks
    const pts = Array.from({ length: 14 }, (_, i) => ({ day: `2026-12-${String(i + 10)}`, total: i + 1 }));
    const line = renderSvgLineChart(pts, { xKey: "day", yKey: "total", title: "Volume" });
    const xTicks = findAll(line, (n) => n.tagName === "TEXT" && String(n.textContent).startsWith("2026-12-"));
    assert.ok(xTicks.length >= 2);
    const firstX = Number(xTicks[0].attributes.x);
    const lastX = Number(xTicks[xTicks.length - 1].attributes.x);
    for (let i = 1; i < xTicks.length - 1; i += 1) {
      const ix = Number(xTicks[i].attributes.x);
      assert.ok(ix - firstX >= 80, `Interior tick ${ix} too close to first ${firstX}`);
      assert.ok(lastX - ix >= 80, `Interior tick ${ix} too close to last ${lastX}`);
    }

    // Bar chart dynamically expands padR so 8-digit integer (27,090,749) fits cleanly inside 520px viewBox
    const bar = renderSvgBarChart([{ label: "local-qwen", value: 27090749 }], { xKey: "label", yKey: "value", format: "integer" });
    const barTexts = findAll(bar, (n) => n.tagName === "TEXT");
    const valNode = barTexts.find((n) => n.textContent === "27,090,749");
    assert.ok(valNode, "Expected full 8-digit integer label");
    assert.ok(520 - Number(valNode.attributes.x) >= 72, `Insufficient right margin for 8-digit bar label: x=${valNode.attributes.x}`);

    // 4. EnterpriseShellManager mobile drawer, Escape, nav auto-close, master-detail drill-down, approvals badge
    const handlers = {};
    const bus = {
      sharedState: {},
      on(ev, fn) { (handlers[ev] ||= []).push(fn); return () => { handlers[ev] = (handlers[ev] || []).filter((f) => f !== fn); }; },
      emit(ev, payload) { for (const fn of [...(handlers[ev] || [])]) fn(payload); },
      getState(k) { return bus.sharedState[k]; },
      setState(k, v) { bus.sharedState[k] = v; },
    };
    const shellEl = makeEl("div");
    const navEl = makeEl("nav");
    const stageEl = makeEl("main");
    const actionsEl = makeEl("div");
    backBtnStore.actionsEl = actionsEl;
    const menuBtn = makeEl("button");
    const backdropEl = makeEl("div");
    const apprBtn = makeEl("button");
    const shell = new EnterpriseShellManager({
      client: {
        principalId: "principal_operator",
        role: "admin",
        authMode: "schnorr",
        capabilities: ["*"],
        uiModules: [
          {
            class_path: "ui.room.list",
            title: "Rooms",
            enabled: true,
            nav: { section: "collab", section_label: "Collaborate", section_order: 1, page: "rooms", page_label: "Rooms", page_icon: "message-square", page_order: 1, layout: "master_detail", role: "master" },
          },
          {
            class_path: "ui.room.chat",
            title: "Chat",
            enabled: true,
            nav: { section: "collab", section_label: "Collaborate", section_order: 1, page: "rooms", page_label: "Rooms", page_icon: "message-square", page_order: 2, layout: "master_detail", role: "detail" },
          },
          {
            class_path: "ui.workflow.approvals",
            title: "Approvals",
            enabled: true,
            nav: { section: "ops", section_label: "Ops", section_order: 2, page: "approvals", page_label: "Approvals", page_icon: "shield-check", page_order: 1, layout: "single", role: "primary" },
          },
        ],
      },
      bus,
      shellEl,
      navEl,
      stageEl,
      pageTitleEl: makeEl("h1"),
      pageSectionEl: makeEl("span"),
      pageActionsEl: actionsEl,
      drawerBackdropEl: makeEl("div"),
      drawerEl: makeEl("aside"),
      drawerTitleEl: makeEl("div"),
      drawerBodyEl: makeEl("div"),
      drawerCloseBtn: makeEl("button"),
      mobileMenuBtnEl: menuBtn,
      sidebarBackdropEl: backdropEl,
      mobileApprovalsBtnEl: apprBtn,
    });
    shell.registerModule("ui.room.list", "rooms", () => ({ mount() {}, unmount() {} }));
    shell.registerModule("ui.room.chat", "chat", () => ({ mount() {}, unmount() {} }));
    shell.registerModule("ui.workflow.approvals", "approvals", () => ({ mount() {}, unmount() {} }));
    shell.rebuildNavigation();

    // Mobile drawer toggle + aria-expanded + Escape close
    assert.equal(shell.toggleMobileSidebar(), true);
    assert.equal(shellEl.classList.contains("mobile-sidebar-open"), true);
    assert.equal(menuBtn.getAttribute("aria-expanded"), "true");
    for (const fn of [...(docListeners.keydown || [])]) fn({ key: "Escape" });
    assert.equal(shellEl.classList.contains("mobile-sidebar-open"), false);
    assert.equal(menuBtn.getAttribute("aria-expanded"), "false");

    // Nav auto-closes mobile drawer & sets master-detail drill-down
    shell.setMobileSidebarOpen(true);
    shell.navigateToPage("rooms");
    backBtnStore.el = actionsEl.children.find((c) => c.id === "ent-mobile-back-btn") || null;
    assert.equal(shellEl.classList.contains("mobile-sidebar-open"), false);
    const layoutWrap = stageEl.children[0];
    assert.equal(layoutWrap.dataset.mobilePane, "master");
    bus.emit("state:activeRoomId", "room_123");
    assert.equal(layoutWrap.dataset.mobilePane, "detail");
    assert.equal(shell.setMobilePaneMode("master"), "master");
    assert.equal(layoutWrap.dataset.mobilePane, "master");

    // Approvals badge updates mobile topbar button
    bus.emit("approvals:count", 3);
    assert.equal(apprBtn.classList.contains("has-pending"), true);
    assert.ok(findAll(apprBtn, (n) => n.textContent === "3").length >= 1);
    bus.emit("approvals:count", 0);
    assert.equal(apprBtn.classList.contains("has-pending"), false);

    shell.destroy();
  } finally {
    globalThis.document = prevDoc;
  }
});

test("Batch 15A (E167): Pure-DOM OIDC Invites UI, Desktop ← Reports CSS fix, Smart Pack Registry buttons & ?v=1796500060", async () => {
  const {
    INVITE_STATUS_META,
    computeInviteDisplayStatus,
    validateInviteDraft,
    createIdentityInvitesModule,
  } = await import("../domains/portal/www/js/modules/identity_invites.js?v=1796500060");
  const { renderRegistryTab } = await import("../domains/portal/www/js/modules/package_manager_tabs.js?v=1796500060");
  const { buildNavigationTree } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");

  // 1. Desktop ← Reports CSS/JS fix
  const repSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/reports_viewer.js"), "utf8");
  const cssSrc = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
  assert.equal(repSrc.includes("btn.style.cssText = `display:inline-flex"), false, "_iconBtn must not override display with inline style");
  assert.ok(repSrc.includes("rep-icon-btn") && repSrc.includes("rep-detail-hdr"), "reports_viewer.js must apply .rep-icon-btn and .rep-detail-hdr");
  const iconClsPos = cssSrc.indexOf(".rep-icon-btn {");
  const hideBackPos = cssSrc.indexOf(".rep-mobile-back-btn {\n  display: none;");
  assert.ok(iconClsPos > 0 && hideBackPos > iconClsPos, ".rep-icon-btn must appear BEFORE .rep-mobile-back-btn { display: none; }");
  const mobMediaPos = cssSrc.indexOf("@media (max-width: 960px)");
  const mobRestorePos = cssSrc.indexOf(".rep-split[data-mobile-pane=\"detail\"] .rep-mobile-back-btn", mobMediaPos);
  assert.ok(mobMediaPos > hideBackPos && mobRestorePos > mobMediaPos, "mobile @media (max-width: 960px) must restore ← Reports on detail view");

  // 2. Pure-DOM Invites helpers + RBAC nav pruning
  assert.equal(computeInviteDisplayStatus({ status: "pending", expires_at: "2020-01-01T00:00:00Z" }, Date.parse("2026-01-01T00:00:00Z")), "expired");
  assert.equal(computeInviteDisplayStatus({ status: "pending", expires_at: "2030-01-01T00:00:00Z" }, Date.parse("2026-01-01T00:00:00Z")), "pending");
  assert.equal(computeInviteDisplayStatus({ status: "revoked", expires_at: "2020-01-01T00:00:00Z" }), "revoked");
  assert.ok(INVITE_STATUS_META.pending && INVITE_STATUS_META.redeemed && INVITE_STATUS_META.revoked && INVITE_STATUS_META.expired);
  assert.equal(validateInviteDraft({ role_id: "admin", expires_in_hours: 24 }).ok, false, "admin role invite must fail closed");
  assert.equal(validateInviteDraft({ role_id: "member", expires_in_hours: 0 }).ok, false, "0h expiry must fail closed");
  assert.equal(validateInviteDraft({ role_id: "member", expires_in_hours: 72, allowed_email: "not-an-email" }).ok, false);
  const okDraft = validateInviteDraft({ role_id: "member", expires_in_hours: 72, allowed_email: " Alice@Example.COM ", room_ids: ["r1", "r1", "r2"], note: "Q1" });
  assert.equal(okDraft.ok, true);
  assert.equal(okDraft.payload.allowed_email, "alice@example.com");
  assert.deepEqual(okDraft.payload.room_ids, ["r1", "r2"]);

  const navMod = {
    class_path: "ui.identity.invites",
    domain: "identity",
    enabled: true,
    required_cap: "ui.identity.invites",
    nav: { section: "administration", section_label: "Administration", section_order: 50, page: "invites", page_label: "Invites", page_icon: "user", page_order: 15, layout: "single", role: "primary" },
  };
  const adminTree = buildNavigationTree([navMod], ["*"], []);
  const memberTree = buildNavigationTree([navMod], ["ui.room.chat"], []);
  assert.ok(adminTree.sections.some((s) => s.pages.some((p) => p.id === "invites")), "admin sees Invites nav item");
  assert.equal(memberTree.sections.some((s) => s.pages.some((p) => p.id === "invites")), false, "member must NOT see Invites nav item");

  // 3. Minimal fake DOM for Invites UI + Smart Pack Registry button matrix
  const makeEl = (tag) => {
    const node = {
      tagName: String(tag).toUpperCase(),
      className: "",
      textContent: "",
      style: { cssText: "" },
      dataset: {},
      attributes: {},
      children: [],
      listeners: {},
      value: "",
      type: "",
      checked: false,
      disabled: false,
      readOnly: false,
      href: "",
      rel: "",
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
      appendChild(ch) {
        if (ch && ch._isFrag) this.children.push(...ch.children);
        else if (ch) this.children.push(ch);
        return ch;
      },
      replaceChildren(...items) {
        this.children = [];
        for (const it of items) this.appendChild(it);
      },
      addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); },
      select() {},
      focus() {},
    };
    return node;
  };
  const findAll = (root, pred, out = []) => {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const ch of root.children || []) findAll(ch, pred, out);
    return out;
  };
  const prevDoc = globalThis.document;
  globalThis.document = {
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    createTextNode: (t) => ({ tagName: "#TEXT", textContent: String(t), children: [] }),
    createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { if (c && c._isFrag) this.children.push(...c.children); else if (c) this.children.push(c); } }),
  };

  try {
    // 3a. Smart Pack Registry buttons across all 4 states
    const regHost = makeEl("div");
    const clicks = [];
    renderRegistryTab(regHost, {
      data: {
        configured: true,
        registry_url: "https://packs.example.com/index.json",
        core_version: "0.12.0",
        installed_sealed: {
          "acme.installed_sealed": { pack_id: "acme.installed_sealed", pack_seq: 3 },
          "acme.upgrade_sealed": { pack_id: "acme.upgrade_sealed", pack_seq: 1 },
        },
        installed_unsealed_domains: ["community_demo"],
        packs: [
          { pack_id: "acme.fresh", title: "Fresh", version: "1.0.0", pack_seq: 1, tier: "commercial", sealed: true },
          { pack_id: "acme.upgrade_sealed", title: "UpgradeMe", version: "2.0.0", pack_seq: 2, tier: "commercial", sealed: true },
          { pack_id: "acme.installed_sealed", title: "InstalledSealed", version: "3.0.0", pack_seq: 3, tier: "commercial", sealed: true },
          { pack_id: "community_demo", title: "InstalledUnsealed", version: "1.0.0", pack_seq: 1, tier: "community", sealed: false },
        ],
      },
      onFetchAndPreview: (pk) => clicks.push(["fetch", pk.pack_id]),
      onUninstallPack: (pk) => clicks.push(["uninstall", pk.pack_id]),
      onManageInstalled: (pk) => clicks.push(["manage", pk.pack_id]),
    });
    const btnsFor = (pid) => findAll(regHost, (n) => n.tagName === "BUTTON" && n.dataset.packId === pid);
    const freshBtns = btnsFor("acme.fresh");
    assert.deepEqual(freshBtns.map((b) => b.dataset.action), ["install"]);
    const upgBtns = btnsFor("acme.upgrade_sealed");
    assert.deepEqual(upgBtns.map((b) => b.dataset.action), ["upgrade"]);
    const instSealedBtns = btnsFor("acme.installed_sealed");
    assert.deepEqual(instSealedBtns.map((b) => b.dataset.action), ["uninstall", "preview"]);
    const instUnsealedBtns = btnsFor("community_demo");
    assert.deepEqual(instUnsealedBtns.map((b) => b.dataset.action), ["resync", "manage"]);
    instSealedBtns[0].listeners.click[0]();
    instUnsealedBtns[1].listeners.click[0]();
    freshBtns[0].listeners.click[0]();
    upgBtns[0].listeners.click[0]();
    assert.deepEqual(clicks, [
      ["uninstall", "acme.installed_sealed"],
      ["manage", "community_demo"],
      ["fetch", "acme.fresh"],
      ["fetch", "acme.upgrade_sealed"],
    ]);

    // 3b. Admin Invites module mount, OIDC mode notice, create -> one-time banner
    const invHost = makeEl("div");
    const invCalls = [];
    const invClient = {
      role: "admin",
      serverAuthMode: "schnorr",
      call: async (route, payload) => {
        invCalls.push([route, payload]);
        if (route === "identity/invite/list") {
          return { status: "ok", data: { invites: [{ invite_id: "inv_1", role_id: "member", allowed_email: "a@b.com", room_ids: ["r1"], note: "Hi", status: "pending", created_at: "2026-12-21T00:00:00Z", expires_at: "2030-01-01T00:00:00Z" }] } };
        }
        if (route === "room/public/list") {
          return {
            status: "ok",
            data: {
              rooms: [
                { room_id: "r1", name: "General", type: "public" },
                { room_id: "r_priv", name: "Private Team", type: "private" },
                { room_id: "r_sanc", name: "Wingman", type: "sanctuary" },
                { room_id: "r_whisp", name: "Whisper DM", type: "whisper" },
              ],
            },
          };
        }
        if (route === "system/settings/get") return { status: "ok", data: { value: "schnorr" } };
        if (route === "identity/invite/create") {
          return { status: "ok", data: { invite_id: "inv_new", invite_url: "https://flockv.example/?invite=TOK_TEST_12345", role_id: payload.role_id, expires_at: "2030-01-01T00:00:00Z" } };
        }
        return { status: "ok", data: {} };
      },
      unwrapResult: (r) => r?.data ?? null,
      unwrapOrThrow: (r) => r?.data ?? null,
    };
    const invMod = createIdentityInvitesModule({ client: invClient, bus: { on: () => () => {}, emit() {}, setState() {}, switchToModuleTab() {} } });
    invMod.mount(invHost);
    await new Promise((r) => setTimeout(r, 20));
    assert.ok(findAll(invHost, (n) => String(n.className || "").includes("inv-auth-mode-notice")).length === 1, "shows auth_mode notice when not oidc");
    assert.equal(findAll(invHost, (n) => n.tagName === "INPUT" && n.dataset?.roomId === "r_sanc").length, 0, "sanctuary rooms excluded from invite picker");
    assert.equal(findAll(invHost, (n) => n.tagName === "INPUT" && n.dataset?.roomId === "r_priv").length, 0, "private rooms excluded from invite picker");
    assert.equal(findAll(invHost, (n) => n.tagName === "INPUT" && n.dataset?.roomId === "r_whisp").length, 0, "whisper rooms excluded from invite picker");
    assert.equal(findAll(invHost, (n) => n.tagName === "INPUT" && n.dataset?.roomId === "r1").length, 1, "public room included");
    const createBtn = findAll(invHost, (n) => String(n.className || "").includes("inv-create-btn"))[0];
    assert.ok(createBtn);
    createBtn.listeners.click[0]();
    await new Promise((r) => setTimeout(r, 30));
    assert.ok(findAll(invHost, (n) => String(n.className || "").includes("inv-onetime-banner")).length === 1, "one-time banner rendered after create");
    assert.ok(findAll(invHost, (n) => String(n.className || "").includes("inv-onetime-url-input") && n.value.includes("?invite=TOK_TEST_12345")).length === 1);
    invMod.unmount();
  } finally {
    globalThis.document = prevDoc;
  }

  // 4. crypto_edge.js loginOidc appends invite and strips from return_to; enterprise_boot.js scrubs via replaceState
  const ceSrc = fs.readFileSync(path.resolve("domains/portal/www/js/crypto_edge.js"), "utf8");
  const bootSrc = fs.readFileSync(path.resolve("domains/portal/www/js/enterprise_boot.js"), "utf8");
  assert.ok(ceSrc.includes("loginOidc(returnTo = null, inviteToken = null)") && ceSrc.includes("searchParams.delete(\"invite\")"));
  assert.ok(bootSrc.includes("history.replaceState") && bootSrc.includes("_pendingInviteToken") && !bootSrc.includes("localStorage.setItem(\"flock_pending_invite"));
});

test("Batch 15B: Unsealed domain uninstall modal, Records column, Registry Uninstall & public-only invite rooms (?v=1796500060)", async () => {
  const {
    resolveRegistryUnsealedDomain,
    openUninstallDomainModal,
    renderInstalledTrustTab,
    renderRegistryTab,
  } = await import("../domains/portal/www/js/modules/package_manager_tabs.js?v=1796500060");

  // 1. Q3=A domain resolution
  assert.equal(resolveRegistryUnsealedDomain({ pack_id: "community.weather" }), "community");
  assert.equal(resolveRegistryUnsealedDomain({ pack_id: "acme.pack", domain: "weather" }), "weather");
  assert.equal(resolveRegistryUnsealedDomain({ pack_id: "news" }), "news");

  const makeEl = (tag) => {
    const node = {
      tagName: String(tag).toUpperCase(),
      id: "",
      className: "",
      textContent: "",
      style: { cssText: "" },
      dataset: {},
      attributes: {},
      children: [],
      listeners: {},
      value: "",
      type: "",
      checked: false,
      disabled: false,
      parentNode: null,
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
      appendChild(ch) {
        if (ch && ch._isFrag) {
          for (const c of ch.children) { c.parentNode = this; this.children.push(c); }
        } else if (ch) {
          ch.parentNode = this;
          this.children.push(ch);
        }
        return ch;
      },
      removeChild(ch) {
        const idx = this.children.indexOf(ch);
        if (idx >= 0) this.children.splice(idx, 1);
        if (ch) ch.parentNode = null;
      },
      replaceChildren(...items) {
        this.children = [];
        for (const it of items) this.appendChild(it);
      },
      addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); },
      removeEventListener() {},
      focus() {},
    };
    return node;
  };
  const findAll = (root, pred, out = []) => {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const ch of root.children || []) findAll(ch, pred, out);
    return out;
  };

  const prevDoc = globalThis.document;
  const body = makeEl("body");
  globalThis.document = {
    body,
    getElementById: (id) => findAll(body, (n) => n.id === id)[0] || null,
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    createTextNode: (t) => ({ tagName: "#TEXT", textContent: String(t), children: [] }),
    createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { if (c && c._isFrag) this.children.push(...c.children); else if (c) this.children.push(c); } }),
    addEventListener() {},
    removeEventListener() {},
  };

  try {
    // 2. Installed tab renders Records column + Uninstall button calling onUninstallDomain
    let uninstalledDom = null;
    const instHost = makeEl("div");
    renderInstalledTrustTab(instHost, {
      data: {
        core_version: "0.13.0",
        sealed_packs: [],
        unsealed_domains: [{ domain: "gameserver", node_count: 19, workflow_count: 8, setting_count: 2, ui_module_count: 0, worker_count: 1, data_record_count: 5 }],
        trust_store: { active_count: 0, publishers: [] },
      },
      onUninstallDomain: (d) => { uninstalledDom = d; },
    });
    assert.ok(findAll(instHost, (n) => n.tagName === "TH" && n.textContent === "Records").length === 1, "Records column shown");
    assert.ok(findAll(instHost, (n) => n.textContent === "1 worker").length === 1, "worker pill shown");
    const uBtn = findAll(instHost, (n) => n.tagName === "BUTTON" && String(n.className || "").includes("pkg-uninstall-domain-btn"))[0];
    assert.ok(uBtn && uBtn.dataset.domain === "gameserver");
    uBtn.listeners.click[0]();
    assert.equal(uninstalledDom.domain, "gameserver");

    // 3. Registry card for installed unsealed community pack shows Uninstall + Re-sync when onUninstallDomain passed
    const regHost = makeEl("div");
    let regUninst = null;
    renderRegistryTab(regHost, {
      data: {
        configured: true,
        registry_url: "https://packs.example.com/index.json",
        core_version: "0.13.0",
        installed_sealed: {},
        installed_unsealed_domains: ["weather"],
        installed_unsealed_meta: { weather: { domain: "weather", node_count: 6, data_record_count: 12, worker_count: 0 } },
        packs: [{ pack_id: "weather.community", title: "Weather", version: "1.0.0", pack_seq: 1, tier: "community", sealed: false }],
      },
      onUninstallDomain: (d) => { regUninst = d; },
    });
    const rBtns = findAll(regHost, (n) => n.tagName === "BUTTON" && n.dataset.packId === "weather.community");
    assert.deepEqual(rBtns.map((b) => b.dataset.action), ["uninstall", "resync"]);
    rBtns[0].listeners.click[0]();
    assert.equal(regUninst.domain, "weather");
    assert.equal(regUninst.data_record_count, 12);

    // 4. openUninstallDomainModal with dataRecordCount > 0 requires BOTH typed domain AND purge checkbox
    const p1 = openUninstallDomainModal({ domain: "weather", nodeCount: 6, dataRecordCount: 12, workerCount: 1 });
    const inp1 = findAll(body, (n) => String(n.className || "").includes("pkg-uninst-domain-confirm-inp"))[0];
    const cb1 = findAll(body, (n) => String(n.className || "").includes("pkg-uninst-purge-cb"))[0];
    const ok1 = findAll(body, (n) => String(n.className || "").includes("pkg-uninst-domain-submit-btn"))[0];
    assert.ok(inp1 && cb1 && ok1);
    assert.equal(ok1.disabled, true);
    inp1.value = "weather";
    inp1.listeners.input[0]();
    assert.equal(ok1.disabled, true, "must stay disabled until purge checkbox is checked");
    cb1.checked = true;
    cb1.listeners.change[0]();
    assert.equal(ok1.disabled, false, "enabled once domain matches AND purge checked");
    ok1.listeners.click[0]();
    assert.deepEqual(await p1, { confirmed: true, purgeDataRecords: true });

    // 5. openUninstallDomainModal with dataRecordCount === 0 omits purge checkbox
    const p2 = openUninstallDomainModal({ domain: "gameserver", nodeCount: 19, dataRecordCount: 0, workerCount: 0 });
    const inp2 = findAll(body, (n) => String(n.className || "").includes("pkg-uninst-domain-confirm-inp"))[0];
    const cb2 = findAll(body, (n) => String(n.className || "").includes("pkg-uninst-purge-cb"))[0];
    const ok2 = findAll(body, (n) => String(n.className || "").includes("pkg-uninst-domain-submit-btn"))[0];
    assert.equal(cb2, undefined, "no purge checkbox when 0 records exist");
    inp2.value = "gameserver";
    inp2.listeners.input[0]();
    assert.equal(ok2.disabled, false);
    ok2.listeners.click[0]();
    assert.deepEqual(await p2, { confirmed: true, purgeDataRecords: false });
  } finally {
    globalThis.document = prevDoc;
  }
});

test("Batch 15C: Mobile SSO initAuth retry, single 403 CSRF re-probe, My Profile OIDC/KV helpers & all 8 master_detail mobile drill-downs (?v=1796500060)", async () => {
  const { EdgeClient } = await import("../domains/portal/www/js/crypto_edge.js?v=1796500060");
  const {
    shouldHideSchnorrProfileControls,
    extractExternalIdRows,
    buildExternalIdsPayload,
    renderProfileExternalIdsSlot,
  } = await import("../domains/portal/www/js/ui_chrome.js?v=1796500060");
  const { EnterpriseShellManager } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");

  const makeEl = (tag) => {
    const classes = new Set();
    const node = {
      tagName: String(tag).toUpperCase(),
      id: "",
      title: "",
      textContent: "",
      value: "",
      type: "",
      placeholder: "",
      disabled: false,
      style: { cssText: "", display: "" },
      dataset: {},
      attributes: {},
      children: [],
      listeners: {},
      parentNode: null,
      get className() { return Array.from(classes).join(" "); },
      set className(val) {
        classes.clear();
        for (const c of String(val || "").split(/\s+/).filter(Boolean)) classes.add(c);
      },
      classList: {
        add: (...cs) => cs.forEach((c) => classes.add(c)),
        remove: (...cs) => cs.forEach((c) => classes.delete(c)),
        contains: (c) => classes.has(c),
        toggle: (c, force) => {
          const next = force === undefined ? !classes.has(c) : Boolean(force);
          if (next) classes.add(c); else classes.delete(c);
          return next;
        },
      },
      setAttribute(k, v) { this.attributes[k] = String(v); },
      getAttribute(k) { return this.attributes[k] ?? null; },
      appendChild(ch) {
        if (ch && ch._isFrag) {
          for (const c of ch.children) { c.parentNode = this; this.children.push(c); }
        } else if (ch) {
          ch.parentNode = this;
          this.children.push(ch);
        }
        return ch;
      },
      prepend(ch) {
        if (ch) { ch.parentNode = this; this.children.unshift(ch); }
      },
      replaceChildren(...items) {
        this.children = [];
        for (const it of items) this.appendChild(it);
      },
      addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); },
      removeEventListener(ev, fn) { this.listeners[ev] = (this.listeners[ev] || []).filter((f) => f !== fn); },
      querySelectorAll() { return []; },
      focus() {},
    };
    return node;
  };
  const findAll = (root, pred, out = []) => {
    if (!root) return out;
    if (pred(root)) out.push(root);
    for (const ch of root.children || []) findAll(ch, pred, out);
    return out;
  };

  // 1. EdgeClient.initAuth retry + 403 CSRF single re-probe + immediate 401 fail-closed
  const prevFetch = globalThis.fetch;
  const prevLS = globalThis.localStorage;
  const prevDoc = globalThis.document;
  const lsStore = new Map();
  globalThis.localStorage = {
    getItem: (k) => lsStore.get(k) ?? null,
    setItem: (k, v) => lsStore.set(k, String(v)),
    removeItem: (k) => lsStore.delete(k),
  };

  const backBtnStore = { el: null, actionsEl: null };
  globalThis.document = {
    title: "FlockV",
    hidden: false,
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    createTextNode: (t) => ({ tagName: "#TEXT", textContent: String(t), children: [] }),
    createDocumentFragment: () => ({ _isFrag: true, children: [], appendChild(c) { if (c && c._isFrag) this.children.push(...c.children); else if (c) this.children.push(c); } }),
    getElementById: (id) => (id === "ent-mobile-back-btn" ? ((backBtnStore.actionsEl && findAll(backBtnStore.actionsEl, (n) => n.id === "ent-mobile-back-btn")[0]) || backBtnStore.el) : null),
    addEventListener() {},
    removeEventListener() {},
  };

  try {
    // 1a. initAuth retries network failure + 503 and succeeds on 3rd attempt
    let authCalls = 0;
    globalThis.fetch = async (url) => {
      assert.equal(url, "/auth/oidc/session");
      authCalls += 1;
      if (authCalls === 1) throw new Error("network blip");
      if (authCalls === 2) return { ok: false, status: 503, json: async () => ({ status: "error" }) };
      return {
        ok: true,
        status: 200,
        json: async () => ({
          auth_mode: "hybrid",
          oidc_enabled: true,
          disable_legacy_schnorr: false,
          authenticated: true,
          principal_id: "ident_oidc_alice",
          role: "admin",
          display_name: "Alice",
          csrf_token: "csrf_fresh_1",
          suite: "ML-DSA-87",
        }),
      };
    };
    const cli = new EdgeClient();
    const initRes = await cli.initAuth({ retryDelaysMs: [0, 0] });
    assert.equal(authCalls, 3, "initAuth must retry network failure and 503");
    assert.equal(initRes.authenticated, true);
    assert.equal(cli.authMode, "oidc");
    assert.equal(cli.csrfToken, "csrf_fresh_1");

    // 1b. Single silent 403 CSRF re-probe + retry succeeds with fresh token
    const seenCsrf = [];
    let sessReprobes = 0;
    globalThis.fetch = async (url, opts) => {
      if (url === "/auth/oidc/session") {
        sessReprobes += 1;
        return {
          ok: true,
          status: 200,
          json: async () => ({
            auth_mode: "hybrid",
            oidc_enabled: true,
            disable_legacy_schnorr: false,
            authenticated: true,
            principal_id: "ident_oidc_alice",
            role: "admin",
            csrf_token: "csrf_fresh_2",
          }),
        };
      }
      seenCsrf.push(opts.headers["X-Flock-CSRF"]);
      if (seenCsrf.length === 1) {
        return { ok: false, status: 403, json: async () => ({ status: "error", error: "Forbidden: invalid CSRF token." }) };
      }
      return { ok: true, status: 200, json: async () => ({ status: "ok", result: { ok: true } }) };
    };
    const csrfOk = await cli.call("room/public/list", {});
    assert.equal(csrfOk.status, "ok");
    assert.equal(sessReprobes, 1);
    assert.deepEqual(seenCsrf, ["csrf_fresh_1", "csrf_fresh_2"]);

    // 1c. Second consecutive CSRF 403 does NOT loop (at most 1 retry)
    let loopCalls = 0;
    let loopReprobes = 0;
    globalThis.fetch = async (url) => {
      if (url === "/auth/oidc/session") {
        loopReprobes += 1;
        return {
          ok: true,
          status: 200,
          json: async () => ({ auth_mode: "hybrid", oidc_enabled: true, authenticated: true, csrf_token: "csrf_fresh_3" }),
        };
      }
      loopCalls += 1;
      return { ok: false, status: 403, json: async () => ({ status: "error", error: "Forbidden: missing X-Flock-CSRF token." }) };
    };
    const csrfFail = await cli.call("room/public/list", {});
    assert.equal(csrfFail.status, "error");
    assert.equal(loopReprobes, 1);
    assert.equal(loopCalls, 2);

    // 1d. Non-CSRF 403 NEVER triggers session re-probe
    let nonCsrfReprobes = 0;
    globalThis.fetch = async (url) => {
      if (url === "/auth/oidc/session") { nonCsrfReprobes += 1; return { ok: true, status: 200, json: async () => ({}) }; }
      return { ok: false, status: 403, json: async () => ({ status: "error", error: "[1003] Capability denied." }) };
    };
    const capFail = await cli.call("system/mode/set", {});
    assert.equal(capFail.status, "error");
    assert.equal(nonCsrfReprobes, 0);

    // 1e. 401 fails closed immediately and invokes _onSessionExpired
    let expiredFired = 0;
    cli._onSessionExpired = () => { expiredFired += 1; };
    globalThis.fetch = async () => ({ ok: false, status: 401, json: async () => ({ status: "error", error: "Session expired" }) });
    await cli.call("room/public/list", {});
    assert.equal(cli.authMode, "unauthenticated");
    assert.equal(cli.csrfToken, "");
    assert.equal(expiredFired, 1);

    // 2. My Profile OIDC Schnorr-hide & structured KV external_ids helpers
    assert.equal(shouldHideSchnorrProfileControls({ authMode: "oidc", serverAuthMode: "hybrid", disableLegacySchnorr: false }), true);
    assert.equal(shouldHideSchnorrProfileControls({ authMode: "schnorr", serverAuthMode: "oidc", disableLegacySchnorr: false }), true);
    assert.equal(shouldHideSchnorrProfileControls({ authMode: "schnorr", serverAuthMode: "hybrid", disableLegacySchnorr: true }), true);
    assert.equal(shouldHideSchnorrProfileControls({ authMode: "schnorr", serverAuthMode: "hybrid", disableLegacySchnorr: false }), false);

    const rows = extractExternalIdRows({
      external_ids: { slack: "U123", eos: "eos_abc" },
      platforms: { steam: "7656119", epic: "eos_abc", slack: "SHOULD_NOT_OVERRIDE" },
    });
    assert.deepEqual(rows, [
      { key: "slack", value: "U123" },
      { key: "eos", value: "eos_abc" },
      { key: "steam", value: "7656119" },
    ]);
    assert.throws(() => buildExternalIdsPayload([{ key: "BAD KEY!", value: "x" }]), /Invalid external ID key/);
    const built = buildExternalIdsPayload(rows, { custom_legacy: "keep" });
    assert.deepEqual(built.external_ids, { slack: "U123", eos: "eos_abc", steam: "7656119" });
    assert.deepEqual(built.platforms, { custom_legacy: "keep", eos: "eos_abc", steam: "7656119", epic: "eos_abc" });

    // Non-admin renders read-only chips
    const roSlot = makeEl("div");
    renderProfileExternalIdsSlot(roSlot, rows, { isAdmin: false });
    assert.equal(findAll(roSlot, (n) => n.tagName === "INPUT").length, 0);
    assert.equal(findAll(roSlot, (n) => String(n.className).includes("ident-ext-chip")).length, 3);
    assert.ok(findAll(roSlot, (n) => n.textContent === "slack: U123").length === 1);

    // Admin renders editable KV inputs + Add ID button
    const rwSlot = makeEl("div");
    const editRows = [...rows.map((r) => ({ ...r }))];
    renderProfileExternalIdsSlot(rwSlot, editRows, { isAdmin: true });
    assert.equal(findAll(rwSlot, (n) => String(n.className).includes("ident-ext-key")).length, 3);
    const addBtn = findAll(rwSlot, (n) => n.id === "ident-ext-add-btn")[0];
    assert.ok(addBtn);
    addBtn.listeners.click[0]();
    assert.equal(editRows.length, 4);
    assert.equal(findAll(rwSlot, (n) => String(n.className).includes("ident-ext-key")).length, 4);

    // 3. Static HTML / CSS / JS contract checks
    const cssSrc = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
    const mobPos = cssSrc.indexOf("@media (max-width: 960px)");
    assert.ok(mobPos > 0);
    const mobSlice = cssSrc.slice(mobPos);
    assert.ok(
      mobSlice.includes('.ent-layout-master-detail[data-mobile-pane="master"] > .ent-pane:not([data-role="master"])'),
      "mobile master mode must hide ALL non-master panes (including data-role='primary')"
    );
    assert.equal(
      mobSlice.includes('.ent-layout-master-detail[data-mobile-pane="master"] > .ent-pane[data-role="detail"]'),
      false,
      "stale data-role='detail' selector must be removed"
    );
    const entHtml = fs.readFileSync(path.resolve("domains/portal/www/enterprise.html"), "utf8");
    assert.equal(entHtml.includes('id="ident-plat-input"'), false, "legacy flat ident-plat-input must be replaced");
    assert.ok(entHtml.includes('id="ident-ext-ids-slot"'), "enterprise.html must mount #ident-ext-ids-slot");
    const gcSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
    assert.ok(gcSrc.includes('id="vc-oidc-slot"') && gcSrc.includes('vc-oidc-role-sync'), "Identities UI must expose OIDC role sync toggle");

    // 4. All 8 catalog-accurate master_detail pages (role: master + role: primary) drill down & back cleanly
    const mdPages = [
      { id: "rooms", label: "Rooms", ev: "state:activeRoomId", payload: "room_1", rowCls: ".room-btn" },
      { id: "tracker", label: "Tickets", ev: "state:activeTrackerTicket", payload: "INC-1", rowCls: ".tb-ticket-row" },
      { id: "sdlc", label: "Jobs", ev: "state:activeSdlcJobId", payload: "job_1", rowCls: ".sdlc-job-row" },
      { id: "roles", label: "Roles", ev: "state:activeRole", payload: { role_id: "member" }, rowCls: "[data-rid]" },
      { id: "engines", label: "Engines", ev: "state:activeCognitiveEngine", payload: { engine_id: "eng_1" }, rowCls: "[data-engine-id]" },
      { id: "profiles", label: "Profiles", ev: "state:activeCognitiveProfile", payload: { profile_id: "prof_1" }, rowCls: "[data-pid]" },
      { id: "skills", label: "Skills", ev: "state:activeSkill", payload: { skill_id: "sk_1" }, rowCls: "[data-skid]" },
      { id: "workpools", label: "Workpools", ev: "state:activeWorkpool", payload: { pool_id: "wp_1" }, rowCls: "[data-wp-id]" },
    ];
    const handlers = {};
    const bus = {
      sharedState: {},
      on(ev, fn) { (handlers[ev] ||= []).push(fn); return () => { handlers[ev] = (handlers[ev] || []).filter((f) => f !== fn); }; },
      emit(ev, payload) { for (const fn of [...(handlers[ev] || [])]) fn(payload); },
      getState(k) { return bus.sharedState[k]; },
      setState(k, v) { bus.sharedState[k] = v; },
    };
    const uiModules = [];
    for (const p of mdPages) {
      uiModules.push({
        class_path: `ui.${p.id}.list`,
        title: `${p.label} List`,
        enabled: true,
        nav: { section: "s", section_label: "S", section_order: 1, page: p.id, page_label: p.label, page_icon: "box", page_order: 1, layout: "master_detail", role: "master" },
      });
      uiModules.push({
        class_path: `ui.${p.id}.detail`,
        title: `${p.label} Detail`,
        enabled: true,
        nav: { section: "s", section_label: "S", section_order: 1, page: p.id, page_label: p.label, page_icon: "box", page_order: 2, layout: "master_detail", role: "primary" },
      });
    }
    const stageEl = makeEl("main");
    const actionsEl = makeEl("div");
    backBtnStore.actionsEl = actionsEl;
    const shell = new EnterpriseShellManager({
      client: { principalId: "principal_operator", role: "admin", authMode: "schnorr", capabilities: ["*"], uiModules },
      bus,
      shellEl: makeEl("div"),
      navEl: makeEl("nav"),
      stageEl,
      pageTitleEl: makeEl("h1"),
      pageSectionEl: makeEl("span"),
      pageActionsEl: actionsEl,
      drawerBackdropEl: makeEl("div"),
      drawerEl: makeEl("aside"),
      drawerTitleEl: makeEl("div"),
      drawerBodyEl: makeEl("div"),
      drawerCloseBtn: makeEl("button"),
    });
    for (const m of uiModules) shell.registerModule(m.class_path, m.class_path, () => ({ mount() {}, unmount() {} }));
    shell.rebuildNavigation();

    for (const p of mdPages) {
      shell.navigateToPage(p.id);
      const wrap = stageEl.children[0];
      assert.equal(wrap.children[0].dataset.role, "master");
      assert.equal(wrap.children[1].dataset.role, "primary");
      const backBtn = actionsEl.children.find((c) => c.id === "ent-mobile-back-btn");
      backBtnStore.el = backBtn;
      assert.ok(backBtn, `missing #ent-mobile-back-btn on ${p.id}`);
      assert.equal(findAll(backBtn, (n) => n.textContent === p.label).length, 1, `wrong back label on ${p.id}`);
      assert.equal(wrap.dataset.mobilePane, "master", `${p.id} must start in master mode`);
      assert.equal(backBtn.style.display, "none", `${p.id} hides back button in master mode`);

      // Nested star/leave/delete action button click MUST NOT drill down
      const masterPane = wrap.children[0];
      masterPane.listeners.click[0]({
        target: { closest: (sel) => (sel.includes(".room-star-btn") ? {} : {}) },
      });
      assert.equal(wrap.dataset.mobilePane, "master", `${p.id} must ignore nested row action buttons`);

      // Row click drills down
      masterPane.listeners.click[0]({
        target: { closest: (sel) => (sel.includes(".room-star-btn") ? null : (sel.includes(p.rowCls) ? {} : null)) },
      });
      assert.equal(wrap.dataset.mobilePane, "detail", `${p.id} row click must enter detail mode`);

      // Back button returns to master mode
      backBtn.listeners.click[0]();
      assert.equal(wrap.dataset.mobilePane, "master", `${p.id} back button must return to master mode`);

      // Bus event also drills down
      bus.emit(p.ev, p.payload);
      assert.equal(wrap.dataset.mobilePane, "detail", `${p.id} bus event ${p.ev} must enter detail mode`);
      shell.setMobilePaneMode("master");
    }
    shell.destroy();
  } finally {
    globalThis.fetch = prevFetch;
    globalThis.localStorage = prevLS;
    globalThis.document = prevDoc;
  }
});

test("Batch 15D: Protocol-Aware Profile Menu, Topbar Declutter, Mobile Search Stacking, & Multi-Pane Mobile Drill-Down", async () => {
  const {
    computeProfileMenuState,
    renderProfileMenu,
    shouldShowSsoGatePairButton,
    handleProfileMenuKeydown
  } = await import("../domains/portal/www/js/profile_menu.js?v=1796500060");
  const { EdgeClient } = await import("../domains/portal/www/js/crypto_edge.js?v=1796500060");
  const { EnterpriseShellManager } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");

  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  const prevLS = globalThis.localStorage;

  const lsMap = new Map();
  globalThis.localStorage = {
    getItem: (k) => (lsMap.has(k) ? lsMap.get(k) : null),
    setItem: (k, v) => lsMap.set(k, String(v)),
    removeItem: (k) => lsMap.delete(k),
  };

  function makeClassList(el) {
    const set = new Set();
    const syncFromStr = (str) => {
      set.clear();
      for (const p of String(str || "").split(/\s+/)) if (p) set.add(p);
    };
    return {
      _syncFromStr: syncFromStr,
      add(...cls) { cls.forEach((c) => { if (c) set.add(c); }); },
      remove(...cls) { cls.forEach((c) => set.delete(c)); },
      toggle(c, force) {
        if (force === true) { set.add(c); return true; }
        if (force === false) { set.delete(c); return false; }
        if (set.has(c)) { set.delete(c); return false; }
        set.add(c);
        return true;
      },
      contains: (c) => set.has(c),
      toString: () => Array.from(set).join(" "),
    };
  }

  function makeEl(tagName = "div") {
    const listeners = {};
    const attrs = {};
    const el = {
      tagName: String(tagName || "div").toUpperCase(),
      children: [],
      childNodes: [],
      dataset: {},
      style: {},
      attrs,
      listeners,
      parentNode: null,
      textContent: "",
      disabled: false,
      focused: false,
      classList: null,
      get firstChild() { return el.children[0] || null; },
      get className() { return el.classList.toString(); },
      set className(v) { el.classList._syncFromStr(v); },
      get id() { return attrs.id || ""; },
      set id(v) { attrs.id = String(v); },
      focus() { el.focused = true; mockDoc.activeElement = el; },
      setAttribute(k, v) {
        attrs[k] = String(v);
        if (k === "class") el.className = v;
        if (k === "id") el.id = v;
        if (k.startsWith("data-")) {
          const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
          el.dataset[camel] = String(v);
        }
      },
      getAttribute: (k) => (k in attrs ? attrs[k] : null),
      appendChild(child) {
        if (!child) return child;
        if (child.tagName === "#FRAGMENT") {
          for (const ch of child.children.splice(0)) el.appendChild(ch);
          return child;
        }
        child.parentNode = el;
        el.children.push(child);
        el.childNodes.push(child);
        return child;
      },
      insertBefore(node, ref) {
        const idx = el.children.indexOf(ref);
        node.parentNode = el;
        if (idx >= 0) {
          el.children.splice(idx, 0, node);
          el.childNodes.splice(idx, 0, node);
        } else {
          el.appendChild(node);
        }
        return node;
      },
      prepend(node) {
        node.parentNode = el;
        el.children.unshift(node);
        el.childNodes.unshift(node);
      },
      replaceChildren(...items) {
        el.children.length = 0;
        el.childNodes.length = 0;
        items.forEach((x) => el.appendChild(x));
      },
      addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
      removeEventListener(type, fn) {
        if (listeners[type]) listeners[type] = listeners[type].filter((f) => f !== fn);
      },
      querySelectorAll(sel) {
        const out = [];
        const walk = (node) => {
          for (const ch of node.children || []) {
            if (
              (sel === '[role="menuitem"]' && ch.getAttribute?.("role") === "menuitem") ||
              (sel === ".ent-mobile-detail-tab" && ch.classList?.contains?.("ent-mobile-detail-tab")) ||
              (sel.startsWith("#") && ch.id === sel.slice(1))
            ) {
              out.push(ch);
            }
            walk(ch);
          }
        };
        walk(el);
        return out;
      },
      querySelector(sel) { return el.querySelectorAll(sel)[0] || null; },
    };
    el.classList = makeClassList(el);
    return el;
  }

  const backRef = { actionsEl: null };
  const mockDoc = {
    title: "FlockV",
    hidden: false,
    activeElement: null,
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    createDocumentFragment: () => makeEl("#FRAGMENT"),
    createTextNode: (txt) => ({ nodeType: 3, textContent: String(txt || "") }),
    addEventListener() {},
    removeEventListener() {},
    getElementById: (id) => (id === "ent-mobile-back-btn" ? (backRef.actionsEl?.querySelector("#ent-mobile-back-btn") || null) : null),
  };
  globalThis.document = mockDoc;

  try {
    // 1. All 7 protocol/session states in computeProfileMenuState()
    const pureOidcAuth = computeProfileMenuState({
      authMode: "oidc", serverAuthMode: "oidc", oidcEnabled: true, disableLegacySchnorr: true,
      principalId: "ident_alice", displayName: "Alice", role: "member",
    });
    assert.deepEqual(pureOidcAuth.items.map((i) => i.id), ["profile", "logout"]);
    assert.equal(pureOidcAuth.header.authBadge.label, "Enterprise SSO");

    const pureOidcUnauth = computeProfileMenuState({
      authMode: "unauthenticated", serverAuthMode: "oidc", oidcEnabled: true, disableLegacySchnorr: true,
      principalId: "guest", displayName: "Guest", role: "guest",
    });
    assert.deepEqual(pureOidcUnauth.items.map((i) => i.id), ["sso_login"]);
    assert.equal(pureOidcUnauth.header.authBadge.label, "SSO Required");

    const pureSchnorrGuest = computeProfileMenuState({
      authMode: "schnorr", serverAuthMode: "schnorr", oidcEnabled: false, disableLegacySchnorr: false,
      principalId: "guest", displayName: "Visitor", role: "guest",
    });
    assert.deepEqual(pureSchnorrGuest.items.map((i) => i.id), ["profile", "pair"]);
    assert.equal(pureSchnorrGuest.items[1].pairMode, "generate");
    assert.equal(pureSchnorrGuest.header.authBadge.label, "Local Auth");

    const pureSchnorrMember = computeProfileMenuState({
      authMode: "schnorr", serverAuthMode: "schnorr", oidcEnabled: false, disableLegacySchnorr: false,
      principalId: "ident_bob", displayName: "Bob", role: "member",
    });
    assert.deepEqual(pureSchnorrMember.items.map((i) => i.id), ["profile", "pair"]);
    assert.equal(pureSchnorrMember.items[1].pairMode, "claim");

    const breakGlassAdmin = computeProfileMenuState({
      authMode: "oidc", serverAuthMode: "schnorr", oidcEnabled: false, disableLegacySchnorr: false,
      principalId: "principal_operator", displayName: "Operator", role: "admin",
    });
    assert.deepEqual(breakGlassAdmin.items.map((i) => i.id), ["profile", "pair", "logout"]);
    assert.equal(breakGlassAdmin.items[1].pairMode, "claim");
    assert.equal(breakGlassAdmin.header.authBadge.label, "Break-Glass Session");

    const hybridLocalGuest = computeProfileMenuState({
      authMode: "schnorr", serverAuthMode: "hybrid", oidcEnabled: true, disableLegacySchnorr: false,
      principalId: "guest", displayName: "Guest", role: "guest",
    });
    assert.deepEqual(hybridLocalGuest.items.map((i) => i.id), ["profile", "sso_login", "pair"]);
    assert.equal(hybridLocalGuest.items[2].pairMode, "generate");

    const hybridSsoAdmin = computeProfileMenuState({
      authMode: "oidc", serverAuthMode: "hybrid", oidcEnabled: true, disableLegacySchnorr: false,
      principalId: "ident_admin", displayName: "Admin", role: "admin",
    });
    assert.deepEqual(hybridSsoAdmin.items.map((i) => i.id), ["profile", "pair", "logout"]);
    assert.equal(hybridSsoAdmin.items[1].pairMode, "claim");

    const hybridSsoGuest = computeProfileMenuState({
      authMode: "oidc", serverAuthMode: "hybrid", oidcEnabled: true, disableLegacySchnorr: false,
      principalId: "guest", displayName: "SSO Guest", role: "guest",
    });
    assert.deepEqual(hybridSsoGuest.items.map((i) => i.id), ["profile", "switch_to_pairing", "logout"]);

    // 2. SSO gate fallback button gating
    assert.equal(shouldShowSsoGatePairButton({ disableLegacySchnorr: false, serverAuthMode: "hybrid" }), true);
    assert.equal(shouldShowSsoGatePairButton({ disableLegacySchnorr: false, serverAuthMode: "schnorr" }), true);
    assert.equal(shouldShowSsoGatePairButton({ disableLegacySchnorr: true, serverAuthMode: "hybrid" }), false);
    assert.equal(shouldShowSsoGatePairButton({ disableLegacySchnorr: false, serverAuthMode: "oidc" }), false);

    // 3. Pure-DOM renderProfileMenu + click dispatch + keyboard nav / Escape focus return
    const menuEl = makeEl("div");
    const triggerEl = makeEl("button");
    const triggered = [];
    let closedCount = 0;
    const { itemButtons } = renderProfileMenu(menuEl, {
      authMode: "schnorr", serverAuthMode: "hybrid", oidcEnabled: true, disableLegacySchnorr: false,
      principalId: "guest", displayName: "Visitor", role: "guest",
    }, {
      handleAction: (item) => triggered.push(item.id),
    });
    assert.equal(itemButtons.length, 3);
    itemButtons[1].listeners.click[0]({ stopPropagation() {} });
    assert.deepEqual(triggered, ["sso_login"]);

    itemButtons[0].focus();
    handleProfileMenuKeydown({ key: "ArrowDown", preventDefault() {}, stopPropagation() {} }, {
      menuEl, triggerEl, closeMenu: () => { closedCount += 1; },
    });
    assert.equal(mockDoc.activeElement, itemButtons[1]);
    handleProfileMenuKeydown({ key: "End", preventDefault() {}, stopPropagation() {} }, {
      menuEl, triggerEl, closeMenu: () => { closedCount += 1; },
    });
    assert.equal(mockDoc.activeElement, itemButtons[2]);
    handleProfileMenuKeydown({ key: "ArrowDown", preventDefault() {}, stopPropagation() {} }, {
      menuEl, triggerEl, closeMenu: () => { closedCount += 1; },
    });
    assert.equal(mockDoc.activeElement, itemButtons[0]);
    handleProfileMenuKeydown({ key: "ArrowUp", preventDefault() {}, stopPropagation() {} }, {
      menuEl, triggerEl, closeMenu: () => { closedCount += 1; },
    });
    assert.equal(mockDoc.activeElement, itemButtons[2]);
    handleProfileMenuKeydown({ key: "Home", preventDefault() {}, stopPropagation() {} }, {
      menuEl, triggerEl, closeMenu: () => { closedCount += 1; },
    });
    assert.equal(mockDoc.activeElement, itemButtons[0]);
    handleProfileMenuKeydown({ key: "Escape", preventDefault() {}, stopPropagation() {} }, {
      menuEl, triggerEl, closeMenu: () => { closedCount += 1; },
    });
    assert.equal(closedCount, 1);
    assert.equal(triggerEl.focused, true);

    // 4. logoutOidc({ skipIdpRedirect: true }) skips end_session_url redirect and reloads
    const navCalls = [];
    let reloadCount = 0;
    globalThis.window = {
      location: {
        assign: (u) => navCalls.push(String(u)),
        reload: () => { reloadCount += 1; },
      },
    };
    globalThis.fetch = async () => ({
      ok: true,
      status: 200,
      json: async () => ({ ok: true, end_session_url: "https://idp.example.com/logout" }),
    });
    const cli = new EdgeClient();
    cli.authMode = "oidc";
    cli.csrfToken = "csrf_abc";
    await cli.logoutOidc({ skipIdpRedirect: true });
    assert.deepEqual(navCalls, []);
    assert.equal(reloadCount, 1);
    assert.equal(cli.csrfToken, "");

    cli.authMode = "oidc";
    cli.csrfToken = "csrf_def";
    await cli.logoutOidc();
    assert.deepEqual(navCalls, ["https://idp.example.com/logout"]);
    assert.equal(reloadCount, 1);

    // 5. HTML / CSS / JS static contract checks
    const entHtml = fs.readFileSync(path.resolve("domains/portal/www/enterprise.html"), "utf8");
    assert.ok(entHtml.includes('id="ent-profile-wrap"'));
    assert.ok(entHtml.includes('id="ent-profile-menu"'));
    assert.ok(entHtml.includes('id="sso-gate-pair-btn"'));
    assert.ok(entHtml.includes('id="ent-theme-toggle"'));
    assert.ok(entHtml.includes('id="dmz-auth-badge"'));
    for (const removedId of ["open-pair-btn", "sso-login-btn", "sso-logout-btn", "ent-mobile-pair-btn", "ent-mobile-logout-btn"]) {
      assert.equal(entHtml.includes(`id="${removedId}"`), false, `enterprise.html must remove #${removedId}`);
    }

    const idxHtml = fs.readFileSync(path.resolve("domains/portal/www/index.html"), "utf8");
    for (const keptId of ["open-pair-btn", "sso-login-btn", "sso-logout-btn"]) {
      assert.ok(idxHtml.includes(`id="${keptId}"`), `index.html (Docking Workspace) must keep #${keptId}`);
    }

    const cssSrc = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
    const topbarBlock = cssSrc.slice(cssSrc.indexOf(".ent-topbar {"), cssSrc.indexOf(".ent-topbar-left {"));
    assert.ok(topbarBlock.includes("z-index: 85;"), ".ent-topbar must raise z-index above .ent-page-hdr (40)");
    const mobSlice = cssSrc.slice(cssSrc.indexOf("@media (max-width: 960px)"));
    assert.ok(mobSlice.includes("z-index: 86;"), "mobile search overlay must sit at z-index: 86");
    assert.equal(mobSlice.includes("#open-pair-btn"), false, "stale #open-pair-btn CSS rule must be removed");
    assert.equal(mobSlice.includes("#sso-logout-btn"), false, "stale #sso-logout-btn CSS rule must be removed");
    assert.ok(mobSlice.includes('.ent-layout-personas-3pane[data-mobile-pane="detail"][data-mobile-detail-pane="detail"]'));
    assert.ok(mobSlice.includes('.ent-layout-studio-3pane[data-mobile-pane="detail"][data-mobile-detail-pane="primary"]'));
    assert.ok(mobSlice.includes('.ent-layout-personas-2pane > .ent-mobile-detail-tabs'));

    const gcSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_c_identity_cognition.js"), "utf8");
    assert.ok(gcSrc.includes("display:flex;align-items:center;justify-content:flex-start;gap:6px;"), "#vc-oidc-slot header must align left");

    // 6. Live multi-pane mobile drill-down for personas (3pane <-> 2pane) and workflows (studio_3pane)
    const handlers = {};
    const bus = {
      sharedState: {},
      on(ev, fn) { (handlers[ev] ||= []).push(fn); return () => { handlers[ev] = (handlers[ev] || []).filter((f) => f !== fn); }; },
      emit(ev, payload) { for (const fn of [...(handlers[ev] || [])]) fn(payload); },
      getState(k) { return bus.sharedState[k]; },
      setState(k, v) { bus.sharedState[k] = v; },
    };
    const multiModules = [
      { class_path: "ui.identity.directory", title: "Directory", enabled: true, nav: { section: "s", section_label: "S", section_order: 1, page: "personas", page_label: "Identities", page_icon: "users", page_order: 1, layout: "studio_3pane", role: "master" } },
      { class_path: "ui.identity.visual_card", title: "Visual Card", enabled: true, nav: { section: "s", section_label: "S", section_order: 1, page: "personas", page_label: "Identities", page_icon: "users", page_order: 2, layout: "studio_3pane", role: "primary" } },
      { class_path: "ui.identity.mechanics", title: "Mechanics", enabled: true, nav: { section: "s", section_label: "S", section_order: 1, page: "personas", page_label: "Identities", page_icon: "users", page_order: 3, layout: "studio_3pane", role: "detail" } },
      { class_path: "ui.workflow.directory", title: "WF Dir", enabled: true, nav: { section: "s", section_label: "S", section_order: 1, page: "workflows", page_label: "Workflows", page_icon: "git-branch", page_order: 1, layout: "studio_3pane", role: "master" } },
      { class_path: "ui.workflow.dag_canvas", title: "DAG", enabled: true, nav: { section: "s", section_label: "S", section_order: 1, page: "workflows", page_label: "Workflows", page_icon: "git-branch", page_order: 2, layout: "studio_3pane", role: "primary" } },
      { class_path: "ui.workflow.step_inspector", title: "Inspector", enabled: true, nav: { section: "s", section_label: "S", section_order: 1, page: "workflows", page_label: "Workflows", page_icon: "git-branch", page_order: 3, layout: "studio_3pane", role: "detail" } },
    ];
    const stageEl = makeEl("main");
    const actionsEl = makeEl("div");
    backRef.actionsEl = actionsEl;
    const shell = new EnterpriseShellManager({
      client: { principalId: "principal_operator", role: "admin", authMode: "schnorr", capabilities: ["*"], uiModules: multiModules },
      bus,
      shellEl: makeEl("div"),
      navEl: makeEl("nav"),
      stageEl,
      pageTitleEl: makeEl("h1"),
      pageSectionEl: makeEl("span"),
      pageActionsEl: actionsEl,
      drawerBackdropEl: makeEl("div"),
      drawerEl: makeEl("aside"),
      drawerTitleEl: makeEl("div"),
      drawerBodyEl: makeEl("div"),
      drawerCloseBtn: makeEl("button"),
    });
    for (const m of multiModules) shell.registerModule(m.class_path, m.class_path, () => ({ mount() {}, unmount() {} }));
    shell.rebuildNavigation();

    // Personas: starts in master; selecting persona drills down with visible detail tabs
    shell.navigateToPage("personas");
    let wrap = stageEl.children[0];
    let backBtn = actionsEl.querySelector("#ent-mobile-back-btn");
    assert.equal(wrap.dataset.mobilePane, "master");
    assert.equal(backBtn.children[1].textContent, "Identities");
    let tabBtns = wrap.querySelectorAll(".ent-mobile-detail-tab");
    assert.equal(tabBtns.length, 2);
    assert.equal(tabBtns[0].children[1].textContent, "Visual Card");
    assert.equal(tabBtns[1].children[1].textContent, "Mechanics");

    bus.emit("state:activeIdentity", { principal_id: "ident_robin", type: "persona" });
    assert.equal(wrap.dataset.mobilePane, "detail");
    assert.equal(wrap.className, "ent-layout-personas-3pane");
    assert.equal(wrap.children[0].classList.contains("is-hidden"), false);

    tabBtns[1].listeners.click[0]();
    assert.equal(wrap.dataset.mobileDetailPane, "detail");
    assert.equal(tabBtns[1].getAttribute("aria-selected"), "true");

    // Switching to human user collapses to 2pane, hides detail tabs, forces primary
    bus.emit("state:activeIdentity", { principal_id: "ident_alice", type: "user" });
    assert.equal(wrap.className, "ent-layout-personas-2pane");
    assert.equal(wrap.children[0].classList.contains("is-hidden"), true);
    assert.equal(wrap.dataset.mobileDetailPane, "primary");

    backBtn.listeners.click[0]();
    assert.equal(wrap.dataset.mobilePane, "master");

    // Workflows: studio_3pane drill-down via .wf-dir-item click + tab toggle + back
    shell.navigateToPage("workflows");
    wrap = stageEl.children[0];
    backBtn = actionsEl.querySelector("#ent-mobile-back-btn");
    assert.equal(wrap.className, "ent-layout-studio-3pane");
    assert.equal(wrap.dataset.mobilePane, "master");
    assert.equal(backBtn.children[1].textContent, "Workflows");
    tabBtns = wrap.querySelectorAll(".ent-mobile-detail-tab");
    assert.equal(tabBtns[0].children[1].textContent, "DAG Canvas");
    assert.equal(tabBtns[1].children[1].textContent, "Step Inspector");

    const wfMaster = wrap.children.find((c) => c.dataset?.role === "master");
    // Empty master click MUST NOT drill down
    wfMaster.listeners.click[0]({ target: { closest: () => null } });
    assert.equal(wrap.dataset.mobilePane, "master");
    // .wf-dir-item click drills down to detail/primary
    wfMaster.listeners.click[0]({
      target: { closest: (sel) => (sel.includes(".wf-dir-item") ? {} : null) },
    });
    assert.equal(wrap.dataset.mobilePane, "detail");
    assert.equal(wrap.dataset.mobileDetailPane, "primary");
    tabBtns[1].listeners.click[0]();
    assert.equal(wrap.dataset.mobileDetailPane, "detail");
    backBtn.listeners.click[0]();
    assert.equal(wrap.dataset.mobilePane, "master");
    bus.emit("state:activeWorkflow", { class_path: "system.mode.status" });
    assert.equal(wrap.dataset.mobilePane, "detail");

    shell.destroy();
  } finally {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.fetch = prevFetch;
    globalThis.localStorage = prevLS;
  }
});

test("Batch 16A: Package Manager & Installed Packs Pure-DOM UI Asset Counts", async () => {
  const { formatPackageImportSummary } = await import("../domains/portal/www/js/modules/core_rooms_admin.js?v=1796500060");
  const { renderInstalledTrustTab } = await import("../domains/portal/www/js/modules/package_manager_tabs.js?v=1796500060");

  // 1. Sealed & unsealed Dry-Run Preview and Apply summaries surface UI asset counts
  const sealedDry = formatPackageImportSummary({
    sealed_pack: true,
    pack_id: "triage",
    pack_version: "1.1.0",
    pack_seq: 2,
    nodes_to_upsert: ["triage", "triage.console"],
    nodes_to_prune: [],
    ui_assets_to_upsert: ["triage_queue.js"],
    counts: { to_upsert: 2, to_prune: 0, blocked_prunes: 0, ui_assets: 1 },
  }, "merge", true);
  assert.ok(sealedDry.statusText.includes("+1 UI asset"));
  assert.ok(sealedDry.previewText.includes("UI Assets: 1 (triage_queue.js)"));

  const sealedApplied = formatPackageImportSummary({
    sealed_pack: true,
    pack_id: "triage",
    pack_version: "1.1.0",
    pack_seq: 2,
    counts: { upserted: 2, pruned: 0, blocked_prunes: 0, ui_assets: 1 },
  }, "merge", false);
  assert.ok(sealedApplied.statusText.includes("1 UI asset synced"));

  const unsealedDry = formatPackageImportSummary({
    import_mode: "merge",
    scope_mode: "domains",
    to_insert: ["demo"],
    to_update: [],
    to_prune: [],
    ui_assets_to_upsert: ["style.css", "widget.js"],
    counts: { to_insert: 1, to_update: 0, to_seed_settings: 0, to_keep_settings: 0, to_prune: 0, blocked_prunes: 0, ui_assets: 2 },
  }, "merge", true);
  assert.ok(unsealedDry.statusText.includes("+2 UI assets"));
  assert.ok(unsealedDry.previewText.includes("UI Assets: 2 (style.css, widget.js)"));

  // 2. renderInstalledTrustTab renders pure-DOM UI asset pills on sealed packs and unsealed domains
  const prevDoc = globalThis.document;
  function mkEl(tag) {
    const el = {
      tagName: String(tag || "div").toUpperCase(),
      children: [],
      dataset: {},
      style: {},
      className: "",
      textContent: "",
      setAttribute() {},
      addEventListener() {},
      appendChild(ch) {
        if (!ch) return ch;
        if (ch.tagName === "#FRAGMENT") {
          for (const c of ch.children.splice(0)) el.children.push(c);
          return ch;
        }
        el.children.push(ch);
        return ch;
      },
      replaceChildren(...xs) {
        el.children.length = 0;
        xs.forEach((x) => el.appendChild(x));
      },
    };
    return el;
  }
  globalThis.document = {
    createElement: mkEl,
    createElementNS: (_ns, t) => mkEl(t),
    createDocumentFragment: () => mkEl("#FRAGMENT"),
    createTextNode: (t) => ({ nodeType: 3, textContent: String(t || "") }),
  };
  try {
    const host = mkEl("div");
    renderInstalledTrustTab(host, {
      data: {
        core_version: "0.13.0",
        sealed_packs: [{
          pack_id: "triage",
          pack_version: "1.1.0",
          pack_seq: 2,
          publisher_id: "pub_triage",
          key_id: "k1",
          live_owned_count: 20,
          expected_node_count: 20,
          integrity_ok: true,
          ui_asset_count: 1,
          installed_at: 1797000000,
        }],
        unsealed_domains: [{
          domain: "smoke16b",
          node_count: 2,
          workflow_count: 1,
          setting_count: 0,
          ui_module_count: 0,
          worker_count: 0,
          data_record_count: 0,
          ui_asset_count: 2,
        }],
        trust_store: { active_count: 0, publishers: [] },
      },
    });
    const texts = [];
    const walk = (n) => {
      if (!n) return;
      if (n.textContent) texts.push(n.textContent);
      for (const ch of n.children || []) walk(ch);
    };
    walk(host);
    assert.ok(texts.includes("1 UI asset"), "sealed pack row must render 1 UI asset pill");
    assert.ok(texts.includes("2 UI assets"), "unsealed domain row must render 2 UI assets pill");
  } finally {
    globalThis.document = prevDoc;
  }
});

test("Batch 16B: Pure-DOM license banner, Installed tab licensing/key_usage/Pinned badges, activate modal & nav order", async () => {
  const {
    renderLicenseAlertBanner,
    renderInstalledTrustTab,
    openLicenseActivateModal,
  } = await import("../domains/portal/www/js/modules/package_manager_tabs.js?v=1796500060");
  const { buildNavigationTree } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");

  const mkEl = (tag) => {
    const attrs = {};
    const listeners = {};
    const clsSet = new Set();
    const el = {
      tagName: String(tag || "").toUpperCase(),
      nodeType: tag === "#FRAGMENT" ? 11 : 1,
      style: { cssText: "", display: "" },
      dataset: {},
      children: [],
      textContent: "",
      value: "",
      disabled: false,
      parentNode: null,
      classList: {
        add: (...names) => names.forEach((n) => n && clsSet.add(n)),
        remove: (...names) => names.forEach((n) => clsSet.delete(n)),
        contains: (n) => clsSet.has(n),
      },
      setAttribute: (k, v) => {
        attrs[k] = String(v);
        if (k === "class") {
          clsSet.clear();
          String(v).split(/\s+/).filter(Boolean).forEach((c) => clsSet.add(c));
        }
      },
      getAttribute: (k) => attrs[k] || null,
      appendChild: (ch) => {
        if (!ch) return ch;
        if (ch.nodeType === 11) {
          for (const sub of ch.children) el.appendChild(sub);
          ch.children = [];
        } else {
          ch.parentNode = el;
          el.children.push(ch);
        }
        return ch;
      },
      removeChild: (ch) => {
        const idx = el.children.indexOf(ch);
        if (idx >= 0) el.children.splice(idx, 1);
        if (ch) ch.parentNode = null;
        return ch;
      },
      replaceChildren: (...nodes) => {
        el.children = [];
        el.textContent = "";
        for (const n of nodes) el.appendChild(n);
      },
      addEventListener: (ev, fn) => {
        (listeners[ev] ||= []).push(fn);
      },
      removeEventListener: (ev, fn) => {
        listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn);
      },
      click: () => {
        for (const fn of listeners.click || []) fn({ target: el });
      },
      focus: () => {},
      get className() { return Array.from(clsSet).join(" "); },
      set className(v) {
        clsSet.clear();
        String(v || "").split(/\s+/).filter(Boolean).forEach((c) => clsSet.add(c));
      },
      querySelector: () => null,
      querySelectorAll: () => [],
    };
    return el;
  };
  const walkTexts = (n, out = []) => {
    if (!n) return out;
    if (n.textContent) out.push(n.textContent);
    for (const ch of n.children || []) walkTexts(ch, out);
    return out;
  };

  const prevDoc = globalThis.document;
  const body = mkEl("body");
  globalThis.document = {
    body,
    createElement: mkEl,
    createElementNS: (_ns, t) => mkEl(t),
    createDocumentFragment: () => mkEl("#FRAGMENT"),
    createTextNode: (t) => ({ nodeType: 3, textContent: String(t || "") }),
    getElementById: (id) => body.children.find((c) => c.id === id) || null,
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  try {
    // 1. Banner hidden when active, amber on grace_amber, red on grace_red/expired
    const banner = mkEl("div");
    renderLicenseAlertBanner(banner, {
      licenses: [{ pack_id: "acme.pro", requires_license: true, state: "active" }],
    });
    assert.strictEqual(banner.style.display, "none");

    let opened = false;
    renderLicenseAlertBanner(banner, {
      licenses: [{ pack_id: "acme.pro", requires_license: true, state: "grace_amber", grace_days_left: 11 }],
    }, () => { opened = true; });
    assert.strictEqual(banner.style.display, "flex");
    assert.ok(banner.classList.contains("is-amber"));
    assert.ok(walkTexts(banner).join(" ").includes("11 days left"));
    const manageBtn = banner.children.find((c) => c.tagName === "BUTTON");
    assert.ok(manageBtn);
    manageBtn.click();
    assert.strictEqual(opened, true);

    renderLicenseAlertBanner(banner, {
      licenses: [{ pack_id: "acme.pro", requires_license: true, state: "expired", grace_days_left: 0 }],
    });
    assert.ok(banner.classList.contains("is-red"));
    assert.ok(walkTexts(banner).join(" ").includes("expired"));

    // 2. Installed tab renders Node Instance ID, key_usage, Pinned, and license pill
    const host = mkEl("div");
    renderInstalledTrustTab(host, {
      data: {
        core_version: "0.13.0",
        sealed_packs: [{
          pack_id: "acme.pro",
          pack_version: "1.0.0",
          pack_seq: 1,
          publisher_id: "acme",
          key_id: "seal-1",
          live_owned_count: 4,
          expected_node_count: 4,
          integrity_ok: true,
          requires_license: true,
          installed_at: 1797000000,
        }],
        unsealed_domains: [],
        trust_store: {
          active_count: 2,
          publishers: [
            {
              publisher_id: "acme",
              key_id: "seal-1",
              key_usage: "pack_seal",
              source: "pinned",
              status: "active",
              suite: "cnsa2-mldsa87-sha512",
              allowed_prefixes: ["acme."],
              not_after: "2030-01-01T00:00:00Z",
              spki_fingerprint: "1111:2222:3333:4444",
            },
            {
              publisher_id: "acme",
              key_id: "lic-1",
              key_usage: "license_lease",
              source: "local",
              status: "active",
              suite: "cnsa2-mldsa87-sha512",
              allowed_prefixes: ["acme."],
              not_after: "2030-01-01T00:00:00Z",
              spki_fingerprint: "5555:6666:7777:8888",
            },
          ],
        },
      },
      licenseStatus: {
        instance_id: "flk_inst_0123456789abcdef01234567",
        summary: { total_licensed: 1, active_count: 0, grace_amber_count: 0, grace_red_count: 1, expired_count: 0, missing_count: 0, invalid_count: 0 },
        licenses: [{
          pack_id: "acme.pro",
          requires_license: true,
          state: "grace_red",
          grace_days_left: 3,
          customer: "Acme Corp",
        }],
      },
      handleRefreshLicenses: () => {},
      handleActivateLicense: () => {},
    });
    const txt = walkTexts(host).join(" | ");
    assert.ok(txt.includes("flk_inst_0123456789abcdef01234567"), "must show instance_id");
    assert.ok(txt.includes("Grace Urgent (3d left)"), "must show red grace pill");
    assert.ok(txt.includes("license_lease"), "must show license_lease key_usage pill");
    assert.ok(txt.includes("Pinned"), "must show Pinned badge on pinned publisher");
    assert.ok(txt.includes("Activate License"), "must show Activate License button");

    // 3. Activate modal opens in pure DOM, defaults offline when no server URL & online when server URL is set
    const findById = (node, id) => {
      if (!node) return null;
      if (node.id === id) return node;
      for (const ch of node.children || []) {
        const hit = findById(ch, id);
        if (hit) return hit;
      }
      return null;
    };
    let modalDone = false;
    const p = openLicenseActivateModal({
      packId: "acme.pro",
      instanceId: "flk_inst_0123456789abcdef01234567",
      licenseServerUrl: "",
    }).then((r) => {
      modalDone = true;
      return r;
    });
    assert.strictEqual(body.children.length, 1);
    const backdrop = body.children[0];
    assert.strictEqual(backdrop.id, "pkg-license-activate-backdrop");
    assert.strictEqual(findById(backdrop, "pkg-lic-mode-sel").value, "offline");
    assert.strictEqual(findById(backdrop, "pkg-lic-lease-inp").parentNode.style.display, "flex");
    assert.strictEqual(findById(backdrop, "pkg-lic-key-inp").parentNode.style.display, "none");
    // Click backdrop to close cleanly
    backdrop.click();
    const res = await p;
    assert.strictEqual(modalDone, true);
    assert.strictEqual(res.submitted, false);

    // 3b. With licenseServerUrl set, default activation mode is "online" and key input is visible
    const pOnline = openLicenseActivateModal({
      packId: "acme.pro",
      instanceId: "flk_inst_0123456789abcdef01234567",
      licenseServerUrl: "https://theongoings.com/api/distributor/v1/lease",
    });
    assert.strictEqual(body.children.length, 1);
    const bdOnline = body.children[0];
    assert.strictEqual(findById(bdOnline, "pkg-lic-mode-sel").value, "online");
    assert.strictEqual(findById(bdOnline, "pkg-lic-key-inp").parentNode.style.display, "flex");
    assert.strictEqual(findById(bdOnline, "pkg-lic-lease-inp").parentNode.style.display, "none");
    bdOnline.click();
    const resOnline = await pOnline;
    assert.strictEqual(resOnline.submitted, false);

    // 4. buildNavigationTree honors Knowledge, Automation, Administration, and System Health ordering
    const tree = buildNavigationTree([
      { class_path: "ui.system.reports", nav: { section: "knowledge", section_label: "Knowledge & Data", section_order: 30, page: "reports", page_label: "Reports", page_order: 30, role: "primary" } },
      { class_path: "ui.data.explorer", nav: { section: "knowledge", section_label: "Knowledge & Data", section_order: 30, page: "data_explorer", page_label: "Data Explorer", page_order: 20, role: "primary" } },
      { class_path: "ui.system.class_explorer", nav: { section: "knowledge", section_label: "Knowledge & Data", section_order: 30, page: "class_explorer", page_label: "Catalog Browser", page_order: 10, role: "primary" } },
      { class_path: "ui.workflow.approvals", nav: { section: "automation", section_label: "Automation", section_order: 20, page: "approvals", page_label: "Approvals", page_order: 40, role: "primary" } },
      { class_path: "ui.sdlc.jobs", nav: { section: "automation", section_label: "Automation", section_order: 20, page: "sdlc", page_label: "SDLC Studio", page_order: 30, role: "primary" } },
      { class_path: "ui.workflow.run_monitor", nav: { section: "automation", section_label: "Automation", section_order: 20, page: "runs", page_label: "Run History", page_order: 20, role: "primary" } },
      { class_path: "ui.workflow.dag_canvas", nav: { section: "automation", section_label: "Automation", section_order: 20, page: "workflows", page_label: "Workflow Studio", page_order: 10, role: "primary" } },
      { class_path: "ui.identity.role_editor", nav: { section: "administration", section_label: "Administration", section_order: 50, page: "roles", page_label: "Roles & Access", page_order: 10, role: "primary" } },
      { class_path: "ui.identity.invites", nav: { section: "administration", section_label: "Administration", section_order: 50, page: "invites", page_label: "Invites", page_order: 15, role: "primary" } },
      { class_path: "ui.system.package_manager", nav: { section: "administration", section_label: "Administration", section_order: 50, page: "packages", page_label: "Pack Manager", page_order: 20, role: "primary" } },
      { class_path: "ui.system.ui_control_panel", nav: { section: "administration", section_label: "Administration", section_order: 50, page: "ui_modules", page_label: "UI Modules", page_order: 30, role: "primary" } },
      { class_path: "ui.system.topology_rings", nav: { section: "system_health", section_label: "System Health", section_order: 60, page: "topology", page_label: "Topology", page_order: 10, role: "primary" } },
      { class_path: "ui.system.hypervisor", nav: { section: "system_health", section_label: "System Health", section_order: 60, page: "hosts", page_label: "Containers & Hosts", page_order: 20, role: "primary" } },
      { class_path: "ui.system.logs", nav: { section: "system_health", section_label: "System Health", section_order: 60, page: "logs", page_label: "System Logs", page_order: 30, role: "primary" } },
    ], ["*"]);
    const kPages = tree.sections.find((s) => s.id === "knowledge").pages.map((p) => p.label);
    const aPages = tree.sections.find((s) => s.id === "automation").pages.map((p) => p.label);
    const adminIdx = tree.sections.findIndex((s) => s.id === "administration");
    const healthIdx = tree.sections.findIndex((s) => s.id === "system_health");
    assert.strictEqual(healthIdx, adminIdx + 1, "System Health must appear immediately after Administration");
    const adminPages = tree.sections[adminIdx].pages.map((p) => p.label);
    const healthPages = tree.sections[healthIdx].pages.map((p) => p.label);
    assert.deepStrictEqual(kPages, ["Catalog Browser", "Data Explorer", "Reports"]);
    assert.deepStrictEqual(aPages, ["Workflow Studio", "Run History", "SDLC Studio", "Approvals"]);
    assert.deepStrictEqual(adminPages, ["Roles & Access", "Invites", "Pack Manager", "UI Modules"]);
    assert.deepStrictEqual(healthPages, ["Topology", "Containers & Hosts", "System Logs"]);
  } finally {
    globalThis.document = prevDoc;
  }
});

test("Batch 16C: resolveAccessiblePortals URL resolution, scheme guard, RBAC, and ?v=1796500060", async () => {
  const { resolveAccessiblePortals, isLocalOrPrivateHostname } = await import("../domains/portal/www/js/enterprise_shell.js?v=1796500060");
  const sample = [
    {
      class_path: "http.portal",
      domain: "http",
      title: "Primary",
      zone: "wan",
      public_host: "flockv.com",
      port: 8085,
      tls_port: 8485,
      tls_enabled: false,
      port_offset: 10000,
      caddy_enabled: true,
      caddy_https_port: 443,
      allowed_class_paths: ["*"],
    },
    {
      class_path: "household.gateway",
      domain: "household",
      title: "Household Hub",
      zone: "lan",
      public_host: "",
      port: 8090,
      tls_port: 8443,
      tls_enabled: true,
      port_offset: 10000,
      caddy_enabled: true,
      caddy_https_port: 443,
      allowed_class_paths: ["household.*", "identity.*"],
    },
    {
      class_path: "legislation.portal",
      domain: "legislation",
      title: "Legislation",
      zone: "wan",
      public_host: "gov.flockv.com",
      port: 8095,
      tls_port: 8495,
      tls_enabled: false,
      port_offset: 10000,
      caddy_enabled: true,
      caddy_https_port: 443,
      allowed_class_paths: ["legislation.dashboard.*"],
    },
    {
      class_path: "news.portal",
      domain: "news",
      title: "News Digest",
      zone: "wan",
      public_host: "news.flockv.com",
      port: 8096,
      tls_port: 8496,
      tls_enabled: false,
      port_offset: 0,
      caddy_enabled: false,
      caddy_https_port: 443,
      allowed_class_paths: ["news.dashboard.*"],
    },
    {
      class_path: "evil.portal",
      domain: "evil",
      title: "Evil",
      zone: "wan",
      public_host: "javascript:alert(1)//",
      port: 8099,
      tls_port: 0,
      tls_enabled: false,
      port_offset: 0,
      caddy_enabled: true,
      caddy_https_port: 443,
      allowed_class_paths: ["*"],
    },
  ];

  // Admin sees 3 valid external portals on a private LAN IP (excludes http.portal and invalid host)
  const adminList = resolveAccessiblePortals(sample, ["*"], { hostname: "192.168.50.10" });
  assert.deepStrictEqual(adminList.map((p) => p.class_path), ["household.gateway", "legislation.portal", "news.portal"]);
  assert.strictEqual(adminList[0].url, "https://192.168.50.10:18443");
  assert.strictEqual(adminList[0].icon, "home");
  assert.strictEqual(adminList[1].url, "https://gov.flockv.com:10443");
  assert.strictEqual(adminList[1].icon, "landmark");
  assert.strictEqual(adminList[2].url, "http://news.flockv.com:8096");
  assert.strictEqual(adminList[2].icon, "newspaper");

  // Prod Caddy port 443 omits :443
  const prodList = resolveAccessiblePortals(
    [{ ...sample[2], port_offset: 0 }],
    ["workflow.legislation.dashboard.*"],
    { hostname: "flockv.com" }
  );
  assert.strictEqual(prodList.length, 1);
  assert.strictEqual(prodList[0].url, "https://gov.flockv.com");

  // Unprivileged user with only news access sees only News Digest
  const newsOnly = resolveAccessiblePortals(sample, ["news.dashboard.*"], { hostname: "localhost" });
  assert.deepStrictEqual(newsOnly.map((p) => p.class_path), ["news.portal"]);

  // Virgin Core (0 external workers) returns empty array
  assert.deepStrictEqual(resolveAccessiblePortals([], ["*"], { hostname: "localhost" }), []);

  // Batch 16D: isLocalOrPrivateHostname matrix + hide LAN portals on WAN hosts + portal_label
  for (const okHost of [
    "localhost", "mybox.local", "::1", "[::1]", "127.0.0.1", "10.0.0.5",
    "192.168.50.10", "172.16.0.1", "172.31.255.254", "[fc00::1]", "[fd12:3456::1]", "[fe80::1]",
  ]) {
    assert.strictEqual(isLocalOrPrivateHostname(okHost), true, `Expected private/local for ${okHost}`);
  }
  for (const pubHost of [
    "", "theongoings.com", "flockv.com", "192.0.2.50", "172.15.0.1", "172.32.0.1",
    "8.8.8.8", "[2001:db8::1]", ".local",
  ]) {
    assert.strictEqual(isLocalOrPrivateHostname(pubHost), false, `Expected public/non-local for ${pubHost}`);
  }

  const wanList = resolveAccessiblePortals(sample, ["*"], { hostname: "theongoings.com" });
  assert.deepStrictEqual(wanList.map((p) => p.class_path), ["legislation.portal", "news.portal"]);
  const docIpList = resolveAccessiblePortals(sample, ["*"], { hostname: "192.0.2.50" });
  assert.deepStrictEqual(docIpList.map((p) => p.class_path), ["legislation.portal", "news.portal"]);
  const localList = resolveAccessiblePortals(sample, ["*"], { hostname: "localhost" });
  assert.deepStrictEqual(localList.map((p) => p.class_path), ["household.gateway", "legislation.portal", "news.portal"]);

  const labelSample = [
    { ...sample[1], title: "Household Micro-UI Gateway", portal_label: "Home Apps" },
    { ...sample[2], title: "FlockV Legislation Public Portal" },
    { ...sample[3], title: "FlockV News Digest Reader" },
  ];
  const labeled = resolveAccessiblePortals(labelSample, ["*"], { hostname: "localhost" });
  assert.strictEqual(labeled[0].label, "Home Apps");
  assert.strictEqual(labeled[0].title, "Household Micro-UI Gateway");
  assert.strictEqual(labeled[1].label, "Legislation");
  assert.strictEqual(labeled[1].title, "FlockV Legislation Public Portal");
  assert.strictEqual(labeled[2].label, "News Digest");
  assert.strictEqual(labeled[2].title, "FlockV News Digest Reader");

  // Zero stale 1796500054, 1796500055, or 1796500056 across Portal HTML/CSS/JS
  const fsMod = await import("node:fs");
  const pathMod = await import("node:path");
  const scan = (dir) => {
    for (const ent of fsMod.readdirSync(dir, { withFileTypes: true })) {
      const fp = pathMod.join(dir, ent.name);
      if (ent.isDirectory()) scan(fp);
      else if (/\.(js|html|css)$/.test(ent.name)) {
        const txt = fsMod.readFileSync(fp, "utf8");
        assert.ok(!txt.includes("1796500054"), `Stale cache-buster 1796500054 in ${fp}`);
        assert.ok(!txt.includes("1796500055"), `Stale cache-buster 1796500055 in ${fp}`);
        assert.ok(!txt.includes("1796500056"), `Stale cache-buster 1796500056 in ${fp}`);
        assert.ok(!txt.includes("1796500057"), `Stale cache-buster 1796500057 in ${fp}`);
        assert.ok(!txt.includes("1796500058"), `Stale cache-buster 1796500058 in ${fp}`);
        assert.ok(!txt.includes("1796500059"), `Stale cache-buster 1796500059 in ${fp}`);
      }
    }
  };
  scan("domains/portal/www");
});

test("Batch 17C: Table editor, Catalog Browser graph unmount/remount, inline Registry URL bar, & Pairing copy buttons", async () => {
  const {
    mountTableSpreadsheetEditor,
    parseTableData,
    serializeTableData,
  } = await import("../domains/portal/www/js/modules/group_a_rooms_files.js?v=1796500060");
  const { renderRegistryTab } = await import("../domains/portal/www/js/modules/package_manager_tabs.js?v=1796500060");
  const { renderPairingCodeActions } = await import("../domains/portal/www/js/crypto_edge.js?v=1796500060");

  const mkMiniDoc = () => {
    class MiniEl {
      constructor(tag) {
        this.nodeType = 1;
        this.tagName = String(tag).toUpperCase();
        this.children = [];
        this.parentNode = null;
        this._dataset = {};
        this.attrs = {};
        this.listeners = {};
        this.style = { cssText: "", display: "", flex: "" };
        this.className = "";
        this.value = "";
        this.disabled = false;
        this.readOnly = false;
        this.isConnected = true;
        this._text = "";
        this.id = "";
      }
      get dataset() { return this._dataset; }
      setAttribute(k, v) { this.attrs[k] = String(v); if (k === "id") this.id = String(v); }
      getAttribute(k) { return this.attrs[k] ?? null; }
      removeAttribute(k) { delete this.attrs[k]; }
      addEventListener(evt, fn) { (this.listeners[evt] ||= []).push(fn); }
      appendChild(n) {
        if (!n) return n;
        if (n.nodeType === 11) {
          for (const c of [...n.children]) this.appendChild(c);
          return n;
        }
        n.parentNode = this;
        this.children.push(n);
        return n;
      }
      replaceChildren(...nodes) {
        for (const c of this.children) if (c) c.parentNode = null;
        this.children = [];
        for (const n of nodes) this.appendChild(n);
      }
      remove() {
        if (this.parentNode) {
          this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
          this.parentNode = null;
        }
      }
      set textContent(t) { this._text = String(t); this.children = []; }
      get textContent() { return this.children.length ? this.children.map((c) => c.textContent ?? c.data ?? "").join("") : this._text; }
      set innerHTML(s) { this._html = String(s); this.children = []; }
      get innerHTML() { return this._html || ""; }
      *walk() {
        yield this;
        for (const c of this.children) if (c instanceof MiniEl) yield* c.walk();
      }
      matches(sel) {
        if (sel.startsWith(".")) return this.className.split(/\s+/).includes(sel.slice(1));
        if (sel.startsWith("#")) return this.id === sel.slice(1);
        return this.tagName === sel.toUpperCase();
      }
      querySelector(sel) {
        for (const el of this.walk()) if (el !== this && el.matches(sel)) return el;
        return null;
      }
      querySelectorAll(sel) {
        return [...this.walk()].filter((el) => el !== this && el.matches(sel));
      }
      focus() {}
      setSelectionRange() {}
      fire(evt, payload = {}) {
        for (const fn of [...(this.listeners[evt] || [])]) {
          fn({ target: this, preventDefault() {}, stopPropagation() {}, key: "", ...payload });
        }
      }
    }
    const byId = new Map();
    const doc = {
      body: new MiniEl("body"),
      documentElement: new MiniEl("html"),
      activeElement: null,
      createElement: (t) => new MiniEl(t),
      createElementNS: (_ns, t) => new MiniEl(t),
      createTextNode: (t) => ({ nodeType: 3, data: String(t), textContent: String(t) }),
      createDocumentFragment: () => {
        const frag = new MiniEl("fragment");
        frag.nodeType = 11;
        return frag;
      },
      getElementById: (id) => byId.get(id) || doc.body.querySelector(`#${id}`),
      _registerId: (id, el) => byId.set(id, el),
    };
    return { MiniEl, doc };
  };

  const prevDocDesc = Object.getOwnPropertyDescriptor(globalThis, "document");
  const prevCyDesc = Object.getOwnPropertyDescriptor(globalThis, "cytoscape");
  const prevRaf = globalThis.requestAnimationFrame;
  const prevCancelRaf = globalThis.cancelAnimationFrame;
  const prevLsDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const { MiniEl, doc } = mkMiniDoc();
  Object.defineProperty(globalThis, "document", { value: doc, configurable: true, writable: true });

  try {
    // 1. Table/CSV editor (0 B empty CSV init + inline add/delete row & col + compact single-line toolbar)
    const emptyHost = new MiniEl("div");
    const emptyParsed = parseTableData("", "text/csv", "empty.csv");
    const emptyCtrl = mountTableSpreadsheetEditor(emptyHost, emptyParsed, { editable: true, showSave: false });
    assert.equal(emptyCtrl.getState().rows.length, 2);
    assert.equal(emptyCtrl.getState().headers.length, 3);
    assert.equal(emptyHost.querySelector(".tbl-save-btn"), null, "Starter grid omits inner Save Table button");
    assert.ok(emptyHost.querySelector(".tbl-toolbar") && emptyHost.querySelector(".tbl-dim-badge").textContent.includes("2×3"));
    assert.equal(emptyHost.querySelector(".tbl-toolbar").querySelector(".tbl-del-row-btn"), null, "Top toolbar has no - Row button");
    assert.equal(emptyHost.querySelector(".tbl-toolbar").querySelector(".tbl-del-col-btn"), null, "Top toolbar has no - Col button");
    assert.equal(emptyHost.querySelector(".tbl-toolbar").querySelector(".tbl-add-row-btn"), null, "Top toolbar has no + Row button");
    assert.equal(emptyHost.querySelector(".tbl-toolbar").querySelector(".tbl-add-col-btn"), null, "Top toolbar has no + Col button");

    const tblHost = new MiniEl("div");
    const parsed0 = parseTableData("Name,Score,Note\nAlice,10,ok\nBob,20,good", "text/csv", "t.csv");
    const ctrl = mountTableSpreadsheetEditor(tblHost, parsed0, { editable: true, showSave: true });
    assert.ok(tblHost.querySelector(".tbl-toolbar").querySelector(".tbl-save-btn"), "Inline toolbar keeps Save Table button");
    const cell00 = tblHost.querySelectorAll(".tbl-cell-inp")[0];
    cell00.value = "Alice-Edited";
    cell00.fire("input");
    const cell10Init = tblHost.querySelectorAll(".tbl-cell-inp")[3];
    cell10Init.value = "Bob-Kept";
    cell10Init.fire("input");
    // Delete row 0 specifically -> preserves row 1 ("Bob-Kept")
    tblHost.querySelectorAll(".tbl-del-row-btn")[0].fire("click");
    assert.equal(ctrl.getState().rows.length, 1);
    assert.equal(ctrl.getState().rows[0][0], "Bob-Kept");
    // Delete button hidden & disabled at 1-row minimum
    const lastRowDel = tblHost.querySelectorAll(".tbl-del-row-btn")[0];
    assert.equal(lastRowDel.disabled, true);
    assert.equal(lastRowDel.style.display, "none");
    lastRowDel.fire("click");
    assert.equal(ctrl.getState().rows.length, 1);
    // Inline + Add row works again from 1 row and preserves existing row edits
    tblHost.querySelector(".tbl-add-row-btn").fire("click");
    assert.equal(ctrl.getState().rows.length, 2);
    assert.equal(ctrl.getState().rows[0][0], "Bob-Kept");
    // Inline + add column appends 4th col while preserving both rows
    tblHost.querySelector(".tbl-add-col-btn").fire("click");
    assert.equal(ctrl.getState().headers.length, 4);
    assert.equal(ctrl.getState().rows.length, 2);
    // Delete specific middle column (index 1: "Score") -> preserves Name, Note, Column 4 and both rows
    tblHost.querySelectorAll(".tbl-del-col-btn")[1].fire("click");
    assert.deepEqual(ctrl.getState().headers, ["Name", "Note", "Column 4"]);
    assert.equal(ctrl.getState().rows.length, 2);
    assert.equal(ctrl.getState().rows[0][0], "Bob-Kept");
    assert.equal(ctrl.getState().rows[0][1], "good");
    // Delete down to 1 col -> stops safely and hides/disables delete button
    for (let i = 0; i < 3; i += 1) {
      const delBtns = tblHost.querySelectorAll(".tbl-del-col-btn");
      delBtns[delBtns.length - 1].fire("click");
    }
    assert.equal(ctrl.getState().headers.length, 1);
    assert.equal(ctrl.getState().rows.length, 2);
    assert.equal(ctrl.getState().rows[0][0], "Bob-Kept");
    const lastColDel = tblHost.querySelectorAll(".tbl-del-col-btn")[0];
    assert.equal(lastColDel.disabled, true);
    assert.equal(lastColDel.style.display, "none");
    const cell10 = tblHost.querySelectorAll(".tbl-cell-inp")[1];
    cell10.value = "Carol";
    cell10.fire("input");
    const filledCsv = serializeTableData(ctrl.getState());
    assert.equal(filledCsv, "Name\nBob-Kept\nCarol");
    const reParsed = parseTableData(filledCsv, "text/csv", "t.csv");
    assert.equal(reParsed.headers.length, 1);
    assert.equal(reParsed.rows.length, 2);
    assert.equal(reParsed.rows[0][0], "Bob-Kept");
    assert.equal(reParsed.rows[1][0], "Carol");

    // 1b. Batch 17D Light + Dark danger tokens, zero --status-error, & left-aligned Settings (N) pills
    const tokensCss = fs.readFileSync(path.resolve("domains/portal/www/css/portal_tokens.css"), "utf8");
    const lightBlock = tokensCss.match(/:root\[data-theme="light"\]\s*\{([\s\S]*?)\}/)?.[1] || "";
    const darkBlock = tokensCss.match(/:root\[data-theme="dark"\]\s*\{([\s\S]*?)\}/)?.[1] || "";
    for (const tok of ["--status-danger:", "--status-danger-bg:", "--status-danger-border:", "--text-inverse:"]) {
      assert.ok(lightBlock.includes(tok), `Light theme missing ${tok}`);
      assert.ok(darkBlock.includes(tok), `Dark theme missing ${tok}`);
    }
    const entCss = fs.readFileSync(path.resolve("domains/portal/www/css/enterprise_shell.css"), "utf8");
    const btnDangerRule = entCss.match(/\.btn-danger\s*\{([\s\S]*?)\}/)?.[1] || "";
    assert.ok(
      btnDangerRule.includes("var(--status-danger-bg)") &&
      btnDangerRule.includes("var(--status-danger-border)") &&
      btnDangerRule.includes("var(--status-danger)"),
      ".btn-danger must use semantic Light+Dark danger tokens"
    );
    const pkgTabsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/package_manager_tabs.js"), "utf8");
    assert.equal(pkgTabsSrc.includes("--status-error"), false, "package_manager_tabs.js must not reference undefined --status-error");
    const cxSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/class_explorer.js"), "utf8");
    const bulkBtnLine = cxSrc.split("\n").find((l) => l.includes("cx-desc-bulk-btn") && l.includes("margin-left:")) || "";
    assert.ok(bulkBtnLine.includes("margin-left:8px") && !bulkBtnLine.includes("margin-left:auto"), "cx-desc-bulk-btn sits inline on the left");
    const roomsSrc = fs.readFileSync(path.resolve("domains/portal/www/js/modules/group_a_rooms_files.js"), "utf8");
    assert.equal(/\.dataset\s*=/.test(roomsSrc), false, "group_a_rooms_files.js must never assign getter-only .dataset");

    // 2. Catalog Browser graph unmount/remount with detached host + unsaved modal (zero x1 error)
    let rafId = 0;
    const rafQueue = new Map();
    const cancelledRafs = [];
    globalThis.requestAnimationFrame = (fn) => {
      const id = ++rafId;
      rafQueue.set(id, fn);
      return id;
    };
    globalThis.cancelAnimationFrame = (id) => {
      cancelledRafs.push(id);
      rafQueue.delete(id);
    };
    let cyDestroyed = 0;
    let cyInitCalls = 0;
    Object.defineProperty(globalThis, "cytoscape", {
      configurable: true,
      writable: true,
      value: (opts) => {
        cyInitCalls += 1;
        let destroyed = false;
        return {
          _container: opts.container,
          container: () => opts.container,
          destroyed: () => destroyed,
          destroy: () => { destroyed = true; cyDestroyed += 1; },
          on: () => {},
          elements: () => ({ length: (opts.elements || []).length, removeClass: () => {} }),
          nodes: () => ({ removeClass: () => {} }),
          $id: () => ({ length: 0, addClass: () => {} }),
          width: () => (opts.container?.isConnected ? 800 : NaN),
          height: () => (opts.container?.isConnected ? 600 : NaN),
          resize: () => {},
          fit: () => {
            if (!opts.container?.isConnected) throw new TypeError("Cannot read properties of undefined (reading 'x1')");
          },
          layout: (lOpts) => ({
            run: () => {
              if (!opts.container?.isConnected && !lOpts.boundingBox) {
                throw new TypeError("Cannot read properties of undefined (reading 'x1')");
              }
            },
            stop: () => {},
          }),
          style: () => ({ update: () => {} }),
        };
      },
    });
    const lsMap = new Map([["flock_cx_cy_prefs", JSON.stringify({ currentLayout: "cose", activeKinds: ["domain", "setting"] })]]);
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      writable: true,
      value: {
        getItem: (k) => lsMap.get(k) ?? null,
        setItem: (k, v) => lsMap.set(k, String(v)),
      },
    });
    const cxBusState = new Map([["classExplorerMode", "graph"]]);
    const cxBus = {
      getState: (k) => cxBusState.get(k),
      setState: (k, v) => cxBusState.set(k, v),
      on: () => () => {},
      emit: () => {},
    };
    const cxClient = {
      role: "admin",
      principalId: "principal_operator",
      call: async (p) => {
        if (p === "system/class/explore") {
          return {
            status: "ok",
            result: {
              instance: "flock",
              classes: [
                { class_path: "flock", parent_class_path: null, kind: "instance", domain: "system", title: "Flock" },
                { class_path: "system", parent_class_path: "flock", kind: "domain", domain: "system", title: "System" },
              ],
              edges: [],
            },
          };
        }
        if (p === "system/database/schema") return { status: "ok", result: { virtual_schemas: [], columns: [] } };
        return { status: "ok", result: {} };
      },
      unwrapResult: (r) => r?.result,
    };
    const mkCxHost = (connected) => {
      const host = new MiniEl("div");
      host.isConnected = connected;
      const stubs = new Map();
      const getStub = (id) => {
        if (!stubs.has(id)) {
          const el = new MiniEl("div");
          el.id = id;
          el.isConnected = connected;
          stubs.set(id, el);
        }
        return stubs.get(id);
      };
      host.querySelector = (sel) => {
        if (sel.startsWith("#")) return getStub(sel.slice(1));
        return null;
      };
      host.querySelectorAll = () => [];
      return host;
    };
    const cxMod = createClassExplorerModule({ client: cxClient, bus: cxBus });
    const detachedHost = mkCxHost(false);
    cxMod.mount(detachedHost);
    // Simulate an unsaved node modal left open on navigation away
    const staleModal = doc.createElement("div");
    staleModal.id = "cx-node-modal";
    doc.body.appendChild(staleModal);
    doc._registerId("cx-node-modal", staleModal);
    assert.ok(doc.getElementById("cx-node-modal"), "stale modal present before unmount");
    cxMod.unmount();
    doc._registerId("cx-node-modal", null);
    assert.equal(doc.body.querySelector("#cx-node-modal"), null, "unmount removes open cx-node-modal");
    assert.ok(cancelledRafs.length >= 1, "deferred detached mount rAF cancelled on unmount");

    // Remount on connected host -> zero x1 errors, cytoscape initialized & destroyed cleanly
    const liveHost = mkCxHost(true);
    cxMod.mount(liveHost);
    await new Promise((r) => setTimeout(r, 15));
    for (const [, fn] of [...rafQueue.entries()]) fn();
    cxMod.unmount();
    assert.ok(cyInitCalls >= 1 && cyDestroyed >= 1, "connected remount initializes & cleans up cytoscape");

    // 3. Inline Pack Registry URL bar in both air-gap & configured states
    const savedUrls = [];
    const regHost = new MiniEl("div");
    renderRegistryTab(regHost, {
      data: { configured: false, packs: [], registry_url: "" },
      registryUrl: "",
      onSaveRegistryUrl: (u) => savedUrls.push(u),
    });
    const urlInp = regHost.querySelector(".pkg-registry-url-input");
    assert.ok(urlInp && regHost.querySelector(".pkg-registry-url-save-btn") && regHost.querySelector(".pkg-registry-url-clear-btn"));
    assert.ok(regHost.querySelector(".pkg-open-registry-setting-btn"), "air-gap explorer link preserved");
    urlInp.value = "http://insecure.example/index.json";
    regHost.querySelector(".pkg-registry-url-save-btn").fire("click");
    assert.equal(savedUrls.length, 0, "insecure http:// URL rejected inline");
    assert.ok(regHost.querySelector(".pkg-registry-url-err").textContent.includes("https://"));

    urlInp.value = "https://raw.githubusercontent.com/BLuDaDog/flockv-community-packs/main/index.json";
    regHost.querySelector(".pkg-registry-url-save-btn").fire("click");
    assert.deepEqual(savedUrls, ["https://raw.githubusercontent.com/BLuDaDog/flockv-community-packs/main/index.json"]);

    renderRegistryTab(regHost, {
      data: { configured: true, packs: [], registry_url: savedUrls[0], core_version: "0.15.9" },
      registryUrl: savedUrls[0],
      onSaveRegistryUrl: (u) => savedUrls.push(u),
    });
    assert.equal(regHost.querySelector(".pkg-registry-url-input").value, savedUrls[0]);
    regHost.querySelector(".pkg-registry-url-clear-btn").fire("click");
    assert.deepEqual(savedUrls, [
      "https://raw.githubusercontent.com/BLuDaDog/flockv-community-packs/main/index.json",
      "",
    ]);

    // 4. Pairing code one-click copy buttons
    const copied = [];
    const pairHost = new MiniEl("div");
    renderPairingCodeActions(pairHost, "ABCD-EFGH-JKLM-NPQR", {
      copyFn: async (v) => { copied.push(v); return true; },
      resetMs: 5000,
    });
    const copyCodeBtn = pairHost.querySelector(".pair-copy-code-btn");
    const copyCliBtn = pairHost.querySelector(".pair-copy-cli-btn");
    assert.ok(copyCodeBtn && copyCliBtn, "both copy buttons rendered");
    copyCodeBtn.fire("click");
    await Promise.resolve();
    copyCliBtn.fire("click");
    await Promise.resolve();
    assert.deepEqual(copied, ["ABCD-EFGH-JKLM-NPQR", "./fos pair-admin ABCD-EFGH-JKLM-NPQR"]);
    assert.equal(copyCodeBtn.textContent, "Copied");
    assert.equal(copyCliBtn.textContent, "Copied");
  } finally {
    if (prevDocDesc) Object.defineProperty(globalThis, "document", prevDocDesc);
    else delete globalThis.document;
    if (prevCyDesc) Object.defineProperty(globalThis, "cytoscape", prevCyDesc);
    else delete globalThis.cytoscape;
    if (prevLsDesc) Object.defineProperty(globalThis, "localStorage", prevLsDesc);
    else delete globalThis.localStorage;
    globalThis.requestAnimationFrame = prevRaf;
    globalThis.cancelAnimationFrame = prevCancelRaf;
  }
});
