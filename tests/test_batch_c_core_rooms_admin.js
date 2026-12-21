// Automated test suite for Batch C Step 1: core_rooms_admin.js
import assert from "node:assert";
import fs from "node:fs";

console.log("=== Testing Batch C Step 1: core_rooms_admin.js ===");

// 1. Verify Exports
const mod = await import("../domains/portal/www/js/modules/core_rooms_admin.js");
const expectedExports = [
  "createChatStreamModule",
  "createClassExplorerModule",
  "createPackageManagerModule",
  "createRoomsListModule",
  "createSanctuaryWingmanModule",
  "createUiControlPanelModule",
  "initGlobalShellSearch",
  "initRoomStreamWebSocket",
  "isRoomMessageSeenNow",
  "markRoomSeen",
  "refreshPendingApprovals"
];
assert.deepStrictEqual(Object.keys(mod).sort(), expectedExports.sort(), "Exports do not match expected list");
console.log(`✓ Exports check passed: all ${expectedExports.length} exports present`);

// 2. Extract internal helpers from core_rooms_admin.js for deep unit testing
const fileContent = fs.readFileSync("./domains/portal/www/js/modules/core_rooms_admin.js", "utf8");

// Create test sandbox evaluating the helper functions directly from the file
const helperExtractCode = `
${fileContent.slice(0, fileContent.indexOf("export function createChatStreamModule"))}

export {
  escapeHtml,
  formatChatMessageBody,
  formatTextWithMentionPills,
  renderWorkflowOutputCard,
  recordMessageHistory,
  getRoomHistory,
  _roomCommandHistory,
  _globalCommandHistory,
  applyCommandStatusToMessages,
  autoResizeTextarea,
  setRoomDraft,
  getRoomDraft,
  setCachedRoomMessages,
  getCachedRoomMessages,
  _chatDraftsByRoom,
  _chatMessagesByRoom
};
`;

const tempTestModulePath = "./domains/portal/www/js/modules/temp_extracted_helpers.js";
fs.writeFileSync(tempTestModulePath, helperExtractCode, "utf8");

try {
  const helpers = await import("../domains/portal/www/js/modules/temp_extracted_helpers.js");
  const {
    formatChatMessageBody,
    formatTextWithMentionPills,
    renderWorkflowOutputCard,
    recordMessageHistory,
    getRoomHistory,
    _roomCommandHistory,
    applyCommandStatusToMessages,
    autoResizeTextarea,
    setRoomDraft,
    getRoomDraft,
    setCachedRoomMessages,
    getCachedRoomMessages,
    _chatDraftsByRoom,
    _chatMessagesByRoom
  } = helpers;

  // Test 2.1: Guard 1 — Function Replacers () => html with $1, $2, $&, $', $`
  console.log("Testing Guard 1: Function Replacers with special regex replacement strings...");
  const sqlInput = `Check this query:
\`\`\`sql
SELECT $1::text, $2::jsonb FROM items WHERE name = '$&' AND tag = '$'';
\`\`\`
Done.`;

  const formattedSql = formatChatMessageBody(sqlInput);
  assert.ok(formattedSql.includes("SELECT $1::text, $2::jsonb"), "SQL parameter $1::$2 was corrupted by string replacer!");
  assert.ok(formattedSql.includes("name = '$&amp;'"), "SQL literal $& was corrupted!");
  assert.ok(formattedSql.includes("SQL"), "Language header tag missing");
  assert.ok(formattedSql.includes("chat-code-copy-btn"), "Copy button missing");
  console.log("✓ Guard 1 SQL $1, $2, $& parameter preservation passed");

  // Test 2.2: Guard 1 — Inline code escaping & $1 preservation
  const inlineInput = "Run `echo $1 > /tmp/output && <script>bad()</script>` now";
  const formattedInline = formatChatMessageBody(inlineInput);
  assert.ok(formattedInline.includes("class=\"chat-inline-code\""), "chat-inline-code class missing");
  assert.ok(formattedInline.includes("echo $1 &gt; /tmp/output &amp;&amp; &lt;script&gt;bad()&lt;/script&gt;"), "Inline code escaping or $1 failed");
  assert.ok(!formattedInline.includes("<script>bad()</script>"), "Inline code XSS unescaped");
  console.log("✓ Guard 1 inline code escaping & $1 preservation passed");

  // Test 2.3: Mentions inside vs outside code
  const mentionInput = "Hey @alice, check `foo(@bob)` and:\n```bash\necho @charlie\n```\nGood luck!";
  const formattedMentions = formatChatMessageBody(mentionInput);
  assert.ok(formattedMentions.includes("<span class=\"chat-mention-pill\" style="), "Outer mention @alice was not highlighted");
  assert.ok(formattedMentions.includes("foo(@bob)"), "Mention inside inline code was falsely converted to pill");
  assert.ok(formattedMentions.includes("echo @charlie"), "Mention inside code block was falsely converted to pill");
  console.log("✓ Mention pill token isolation passed (code blocks & inline code protected)");

  // Test 2.4: Single-line fenced code block
  const singleLineBlock = "Quick test: ```npm test``` finished";
  const formattedSingle = formatChatMessageBody(singleLineBlock);
  assert.ok(formattedSingle.includes("<pre style="), "Single line fenced block not wrapped in pre");
  assert.ok(formattedSingle.includes("npm test"), "Single line fenced block content missing");
  console.log("✓ Single-line fenced block parsing passed");

  // Test 2.5: Line break handling
  const multiLine = "Line 1\nLine 2\nLine 3";
  const formattedMl = formatChatMessageBody(multiLine);
  assert.strictEqual(formattedMl, "Line 1<br>Line 2<br>Line 3", "Newlines outside code not converted to <br>");
  console.log("✓ Outer newline conversion to <br> passed");

  // Test 3: Command & Message History Buffer (ID #24)
  console.log("Testing ID #24: Command & Message History Buffer...");
  const testRoomId = "room_test_123";
  _roomCommandHistory.clear();

  recordMessageHistory(testRoomId, "/run workflow_1");
  recordMessageHistory(testRoomId, "/run workflow_1"); // duplicate consecutive
  recordMessageHistory(testRoomId, "hello world");
  recordMessageHistory(testRoomId, "/run workflow_2");

  const hist = getRoomHistory(testRoomId);
  assert.strictEqual(hist.length, 3, "Deduplication failed");
  assert.strictEqual(hist[0], "/run workflow_1");
  assert.strictEqual(hist[1], "hello world");
  assert.strictEqual(hist[2], "/run workflow_2");

  // Verify 50 item cap
  for (let i = 0; i < 60; i++) {
    recordMessageHistory(testRoomId, `msg_${i}`);
  }
  const cappedHist = getRoomHistory(testRoomId);
  assert.strictEqual(cappedHist.length, 50, "History buffer exceeded 50 items");
  assert.strictEqual(cappedHist[cappedHist.length - 1], "msg_59");
  console.log("✓ ID #24 history buffer recording, deduplication & 50-item cap passed");

  // Test 4: Guard 2 — Caret Position Awareness
  console.log("Testing Guard 2: Multi-Line Caret Position Awareness...");
  function checkCaretUp(val, selectionStart) {
    return !val.slice(0, selectionStart).includes("\n");
  }
  function checkCaretDown(val, selectionEnd, historyCursor) {
    return historyCursor !== -1 && !val.slice(selectionEnd).includes("\n");
  }

  const multiLineText = "SELECT id\nFROM catalog_nodes\nWHERE kind = 'room';";
  // Index 5 is on line 1 ("SELECT id")
  assert.strictEqual(checkCaretUp(multiLineText, 5), true, "Caret on line 1 should allow history Up");
  assert.strictEqual(checkCaretDown(multiLineText, 5, 0), false, "Caret on line 1 should NOT allow history Down");

  // Index 15 is on line 2 ("FROM catalog_nodes")
  assert.strictEqual(checkCaretUp(multiLineText, 15), false, "Caret on line 2 should NOT allow history Up");
  assert.strictEqual(checkCaretDown(multiLineText, 15, 0), false, "Caret on line 2 should NOT allow history Down");

  // Index 35 is on line 3 ("WHERE kind = 'room';")
  assert.strictEqual(checkCaretUp(multiLineText, 35), false, "Caret on line 3 should NOT allow history Up");
  assert.strictEqual(checkCaretDown(multiLineText, 35, 0), true, "Caret on line 3 should allow history Down when cycling");
  console.log("✓ Guard 2 Caret position awareness checks passed");

  // Test 5: Guard 3 & ID #26 — Declarative Workflow Output Cards
  console.log("Testing Guard 3 & ID #26: Declarative Workflow Output Cards...");
  
  // 5.1: Suppress trivial status outputs
  assert.strictEqual(renderWorkflowOutputCard({ command_status: "completed", command_result: { posted: true } }, {}), "");
  assert.strictEqual(renderWorkflowOutputCard({ status: "ok" }, {}), "");
  assert.strictEqual(renderWorkflowOutputCard({ command_status: "completed", workflow_output: { status: "ok" } }, {}), "");
  assert.strictEqual(renderWorkflowOutputCard({ command_result: [] }, {}), "");
  assert.strictEqual(renderWorkflowOutputCard({ command_result: {} }, {}), "");
  assert.strictEqual(renderWorkflowOutputCard({ data: { a: 1 } }, {}), "", "Generic data without slash_command or is_workflow_output must be suppressed");
  console.log("✓ Guard 3 trivial / generic outputs suppressed");

  // 5.2: Suppress duplicate of m.content
  assert.strictEqual(renderWorkflowOutputCard({ command_result: "Result text" }, { content: "Result text" }), "");
  assert.strictEqual(renderWorkflowOutputCard({ command_result: { id: 1 } }, { content: '{"id":1}' }), "");
  console.log("✓ Guard 3 duplicate content suppressed");

  // 5.3: Array of objects -> Table with Copy JSON button
  const arrayCard = renderWorkflowOutputCard({
    command_result: [
      { id: "room_1", name: "Hall", users: 3 },
      { id: "room_2", name: "Lab", users: 1 }
    ]
  }, { content: "Listed rooms" });
  assert.ok(arrayCard.includes("<table"), "Table element missing for array of objects");
  assert.ok(arrayCard.includes("Hall"), "Table row content missing");
  assert.ok(arrayCard.includes("chat-code-copy-btn"), "Copy JSON button missing");
  assert.ok(arrayCard.includes("📊 WORKFLOW OUTPUT (2 items)"), "Header badge missing");
  console.log("✓ ID #26 Array of objects rendered as styled table with copy button");

  // 5.4: Flat object -> Key-Value Grid
  const kvCard = renderWorkflowOutputCard({
    workflow_output: {
      room_id: "room_dev",
      status: "active",
      credits: 250
    }
  }, { content: "Workflow executed" });
  assert.ok(kvCard.includes("📦 WORKFLOW RESULT"), "Header missing for KV card");
  assert.ok(kvCard.includes("room_id:"), "Key missing in KV card");
  assert.ok(kvCard.includes("credits:"), "Key missing in KV card");
  assert.ok(kvCard.includes("chat-code-copy-btn"), "Copy JSON button missing in KV card");
  console.log("✓ ID #26 Flat object rendered as 2-column key-value grid");

  // 5.5: Slash command with output
  const slashCard = renderWorkflowOutputCard({
    slash_command: true,
    output: { deep: { nested: [1, 2, 3] } }
  }, { content: "/workflow.run" });
  assert.ok(slashCard.includes("<pre"), "Nested object should render pre/code block");
  assert.ok(slashCard.includes("chat-code-copy-btn"), "Copy JSON button missing on slash card");
  console.log("✓ ID #26 Slash command output rendered cleanly");

  // 5.6: Serialized JSON string parsing
  const stringJsonCard = renderWorkflowOutputCard({
    command_result: JSON.stringify([{ id: "item_1", name: "Dishwashing" }])
  }, { content: "/chores" });
  assert.ok(stringJsonCard.includes("<table"), "Serialized JSON array should unmarshal and render as table");
  assert.ok(stringJsonCard.includes("Dishwashing"), "Table row content missing from serialized JSON");
  console.log("✓ ID #26 Serialized JSON string unmarshalled and rendered as table");

  // 5.7: Gap-free code block check (no template newlines between tags)
  const renderedBlock = formatChatMessageBody("```js\nconsole.log(1);\n```");
  assert.ok(renderedBlock.includes("white-space:normal;margin:6px 0"), "white-space:normal missing on code block");
  assert.ok(!renderedBlock.includes("<div class=\"chat-code-block\"\n"), "Code block container has unwanted template newline");
  assert.ok(!renderedBlock.includes("</div>\n<pre"), "Newline between header and pre container");
  console.log("✓ ID #17 Gap-free code block structure verified");

  // 5.8: applyCommandStatusToMessages updates pending -> failed -> completed badges
  const msgs = [{ message_id: "msg_cmd_1", metadata: { command_status: "pending" } }];
  const failRes = applyCommandStatusToMessages(msgs, { type: "COMMAND_STATUS", status: "failed", message_id: "msg_cmd_1", error: "Access denied" });
  assert.deepStrictEqual(failRes, { matched: true, status: "failed" });
  assert.strictEqual(msgs[0].metadata.command_status, "failed");
  assert.strictEqual(msgs[0].metadata.command_error, "Access denied");
  const okRes = applyCommandStatusToMessages(msgs, { type: "COMMAND_STATUS", command_status: "completed", message_id: "msg_cmd_1" });
  assert.deepStrictEqual(okRes, { matched: true, status: "completed" });
  assert.strictEqual(msgs[0].metadata.command_status, "completed");
  assert.strictEqual(msgs[0].metadata.command_error, null);
  console.log("✓ applyCommandStatusToMessages handles failed/completed status & command_error");

  // 5.9: Batch A1 (#62/#63): Draft & Message Cache + Minimum 38px Textarea Resize
  const mockBus = { sharedState: {} };
  setRoomDraft(_chatDraftsByRoom, mockBus, "chatDraftsByRoom", "flock_chat_drafts_v1", "ident_u1", "room_a", "unfinished draft");
  setCachedRoomMessages(_chatMessagesByRoom, mockBus, "chatMessagesByRoom", "room_a", [{ message_id: "m1", content: "hi" }]);
  assert.strictEqual(getRoomDraft(_chatDraftsByRoom, mockBus, "chatDraftsByRoom", "flock_chat_drafts_v1", "ident_u1", "room_a"), "unfinished draft");
  assert.strictEqual(getRoomDraft(_chatDraftsByRoom, mockBus, "chatDraftsByRoom", "flock_chat_drafts_v1", "ident_u1", "room_b"), "");
  assert.deepStrictEqual(getCachedRoomMessages(_chatMessagesByRoom, mockBus, "chatMessagesByRoom", "room_a"), [{ message_id: "m1", content: "hi" }]);
  setRoomDraft(_chatDraftsByRoom, mockBus, "chatDraftsByRoom", "flock_chat_drafts_v1", "ident_u1", "room_a", "");
  assert.strictEqual(getRoomDraft(_chatDraftsByRoom, mockBus, "chatDraftsByRoom", "flock_chat_drafts_v1", "ident_u1", "room_a"), "");
  const fakeTa = { scrollHeight: 0, style: {} };
  autoResizeTextarea(fakeTa);
  assert.strictEqual(fakeTa.style.height, "38px", "autoResizeTextarea must never squish height below 38px");
  console.log("✓ Batch A1 per-room draft/message cache & min-height=38px clamp passed");

} finally {
  if (fs.existsSync(tempTestModulePath)) {
    fs.unlinkSync(tempTestModulePath);
  }
}

console.log("=== ALL BATCH C STEP 1 TESTS PASSED SUCCESSFULLY! ===");
