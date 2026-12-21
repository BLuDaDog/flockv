#!/usr/bin/env bash
set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info() { echo -e "${BLUE}[TEST]${NC} $1"; }
log_pass() { echo -e "${GREEN}[PASS]${NC} $1"; }
log_fail() { echo -e "${RED}[FAIL]${NC} $1"; exit 1; }

WORKFLOW_CONTAINER="flock_workflow"
POSTGRES_CONTAINER="flock_postgres"
EKV_CONTAINER="flock_ekv"

# ── 1. Static Code Hygiene & AST Syntax Check ────────────────────────
log_info "1. Verifying Python AST syntax and driver hygiene..."

# In-memory syntax validation (bypasses __pycache__ write on :ro mount)
docker exec -i "$WORKFLOW_CONTAINER" python3 -c '
import ast
with open("substrate/workflow/drivers/dag_engine_driver.py", "r", encoding="utf-8") as f:
    ast.parse(f.read())
' || log_fail "Syntax error in dag_engine_driver.py"

# Assert removal of hardcoded lists, domain logic, and verify additions
docker exec -i "$WORKFLOW_CONTAINER" python3 -c '
with open("substrate/workflow/drivers/dag_engine_driver.py", "r", encoding="utf-8") as f:
    code = f.read()

assert "patterns = [" not in code, "Static patterns array still present in listener loop."
assert "_bus_channel_domain" not in code, "Legacy _bus_channel_domain heuristic still present."
assert "if domain == \"room\":" not in code and "if domain == '\''room\'':" not in code, "Hardcoded room domain unboxing still present."

assert "fnmatch" in code, "fnmatch pattern matching is missing."
assert "unsubscribe" in code, "Unsubscribe delta tracking is missing."
' || log_fail "Code hygiene assertions failed (legacy patterns still present or new patterns missing)."
log_pass "AST parsed cleanly and legacy hardcoded patterns removed."

# ── 2. Reload Workflow Driver ─────────────────────────────────────────
log_info "2. Reloading workflow container to activate latest code..."
docker restart "$WORKFLOW_CONTAINER" >/dev/null
sleep 6

# ── 3. Dynamic Subscription Sync (Additive) ───────────────────────────
log_info "3. Testing dynamic pattern subscription sync..."

INITIAL_NUMPAT=$(docker exec -i "$EKV_CONTAINER" redis-cli PUBSUB NUMPAT | tr -d '\r')

docker exec -i "$POSTGRES_CONTAINER" psql -U flock -d flock -c "
INSERT INTO workflows (workflow_id, domain, tag, name, event_channel, allowed_surfaces, enabled, steps_json)
VALUES (
  'wf_audit_event_test',
  'audit',
  'test_ingress_trigger',
  'Audit Ingress Trigger Test',
  'audit:ingress:*',
  ARRAY['bus'],
  TRUE,
  '[{\"id\": \"step_noop\", \"type\": \"transform\", \"mapping\": {\"ok\": true}}]'::jsonb
) ON CONFLICT (workflow_id) DO UPDATE SET
  event_channel = 'audit:ingress:*',
  allowed_surfaces = ARRAY['bus'],
  enabled = TRUE;
" >/dev/null

log_info "Waiting for periodic sync loop to register pattern (up to 35s)..."
SYNCED=false
for i in {1..18}; do
    CURRENT_NUMPAT=$(docker exec -i "$EKV_CONTAINER" redis-cli PUBSUB NUMPAT | tr -d '\r')
    if [ "$CURRENT_NUMPAT" -gt "$INITIAL_NUMPAT" ]; then
        SYNCED=true
        break
    fi
    sleep 2
done

[ "$SYNCED" = true ] || log_fail "Redis PUBSUB NUMPAT did not increment after workflow registration."
log_pass "Dynamic subscription sync verified. Redis registered pattern."

# ── 4. Unsubscription Delta Verification ──────────────────────────────
log_info "4. Testing unsubscription delta tracking..."

docker exec -i "$POSTGRES_CONTAINER" psql -U flock -d flock -c "
UPDATE workflows SET event_channel = NULL WHERE workflow_id = 'wf_audit_event_test';
" >/dev/null

log_info "Waiting for periodic sync to prune stale subscription (up to 35s)..."
UNSUBSCRIBED=false
for i in {1..18}; do
    CURRENT_NUMPAT=$(docker exec -i "$EKV_CONTAINER" redis-cli PUBSUB NUMPAT | tr -d '\r')
    if [ "$CURRENT_NUMPAT" -le "$INITIAL_NUMPAT" ]; then
        UNSUBSCRIBED=true
        break
    fi
    sleep 2
done

[ "$UNSUBSCRIBED" = true ] || log_fail "Redis PUBSUB NUMPAT did not decrement after clearing event_channel."
log_pass "Unsubscription verified. Stale pattern removed from Redis."

# ── 5. Pattern Matching (fnmatch) & Payload Preservation ─────────────
log_info "5. Testing fnmatch channel triggering and raw payload preservation..."

docker exec -i "$POSTGRES_CONTAINER" psql -U flock -d flock -c "
UPDATE workflows SET event_channel = 'audit:ingress:*' WHERE workflow_id = 'wf_audit_event_test';
" >/dev/null

for i in {1..18}; do
    CURRENT_NUMPAT=$(docker exec -i "$EKV_CONTAINER" redis-cli PUBSUB NUMPAT | tr -d '\r')
    if [ "$CURRENT_NUMPAT" -gt "$INITIAL_NUMPAT" ]; then break; fi
    sleep 2
done

TEST_ID="audit_run_$(date +%s)"
TEST_PAYLOAD=$(cat <<JSON
{"audit_id":"$TEST_ID","sender":"operator_tester","content":"arbitrary content string","metadata":{"deep_key":9999}}
JSON
)

docker exec -i "$EKV_CONTAINER" redis-cli PUBLISH "audit:ingress:partition_77" "$TEST_PAYLOAD" >/dev/null
sleep 3

docker exec -i "$POSTGRES_CONTAINER" psql -U flock -d flock -t -A -c "
SELECT context_json::text FROM workflow_runs 
WHERE workflow_id = 'wf_audit_event_test' 
ORDER BY created_at DESC LIMIT 1;
" | docker exec -i "$WORKFLOW_CONTAINER" python3 -c "
import sys, json
raw = sys.stdin.read().strip()
if not raw:
    sys.exit(1)
data = json.loads(raw)
ctx = data.get('context', {})

assert ctx.get('audit_id') == '$TEST_ID', f'Missing audit_id in context: {ctx}'
assert ctx.get('_channel') == 'audit:ingress:partition_77', f'Incorrect _channel metadata: {ctx}'
assert ctx.get('metadata', {}).get('deep_key') == 9999, f'Deep payload altered: {ctx}'
assert ctx.get('content') == 'arbitrary content string', f'Content missing: {ctx}'
" || log_fail "Workflow execution failed to receive raw unmolested payload."
log_pass "Workflow executed via fnmatch trigger. Raw payload preserved."

# ── 6. Echo Loop Guard Verification ───────────────────────────────────
log_info "6. Testing echo loop protection (assistant/system broadcasts)..."

ECHO_ID="echo_drop_$(date +%s)"
ECHO_PAYLOAD=$(cat <<JSON
{"audit_id":"$ECHO_ID","role":"assistant","sender":"flock","content":"I am a bot reply"}
JSON
)

docker exec -i "$EKV_CONTAINER" redis-cli PUBLISH "audit:ingress:partition_77" "$ECHO_PAYLOAD" >/dev/null
sleep 2

docker exec -i "$POSTGRES_CONTAINER" psql -U flock -d flock -t -A -c "
SELECT count(*) FROM workflow_runs 
WHERE workflow_id = 'wf_audit_event_test' 
  AND context_json::text LIKE '%$ECHO_ID%';
" | grep -q '^0$' || log_fail "Echo message was not dropped and triggered a run."
log_pass "Echo loop protection verified. Internal bot messages dropped."

# ── Cleanup ───────────────────────────────────────────────────────────
docker exec -i "$POSTGRES_CONTAINER" psql -U flock -d flock -c "
DELETE FROM workflow_runs WHERE workflow_id = 'wf_audit_event_test';
DELETE FROM workflows WHERE workflow_id = 'wf_audit_event_test';
" >/dev/null

echo ""
echo -e "${GREEN}======================================================${NC}"
echo -e "${GREEN} ALL 5 AUDIT VALIDATIONS PASSED SUCCESSFULLY          ${NC}"
echo -e "${GREEN}======================================================${NC}"
