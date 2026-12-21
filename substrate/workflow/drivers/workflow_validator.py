# SPDX-License-Identifier: Apache-2.0
"""
Deterministic Static, SQL PREPARE, Reference Integrity, & Pure-Prefix Smoke Validator
for declarative FlockV Workflow DAG drafts.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
import os
import re
from typing import Any, Optional

import jinja2
import jinja2.meta
import jinja2.nodes

from sdk.ipc.client import UdsClient
from substrate.workflow.drivers import workflow_graph as wg

VALID_SURFACES = frozenset({"uds", "http", "bus", "cron", "edge"})
VALID_ROLES = frozenset({"admin", "member", "guest"})
CLASS_PATH_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+$")
VALID_FILTER_BUILTIN_SAFE = frozenset({
    "abs", "attr", "batch", "bool", "capitalize", "center",
    "dictsort", "e", "escape", "filesizeformat", "first", "float", "forceescape",
    "format", "groupby", "indent", "int", "items", "join", "last", "length",
    "list", "lower", "map", "max", "min", "pprint", "random", "reject",
    "rejectattr", "replace", "reverse", "round", "safe", "select", "selectattr",
    "slice", "sort", "string", "striptags", "sum", "title", "tojson", "trim",
    "truncate", "unique", "upper", "urlencode", "urlize", "wordcount", "wordwrap",
})

ZERO_DEFAULT_RE = re.compile(r"\|\s*(?:default|d)\s*\(|\|\s*default\s*:")
TEMPLATE_IN_SQL_RE = re.compile(r"\{\{|\{%|\$\{")
SQL_PLACEHOLDER_RE = re.compile(r"\$(\d+)\b")
SQL_MUTATE_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|GRANT|REVOKE|COPY|VACUUM|REINDEX|CLUSTER|COMMENT)\b",
    re.IGNORECASE,
)
SQL_READ_ACTIONS = frozenset({"database.query", "database.query_one"})
SQL_WRITE_ACTIONS = frozenset({"database.execute", "database.execute_returning"})
SQL_ENTITY_WRITE_ACTIONS = frozenset({"database.put_entity", "database.delete_entity"})
DB_KNOWN_ACTIONS = frozenset({
    "query", "query_one", "execute", "execute_returning",
    "prepare_sql", "get_entity", "list_entities", "put_entity", "delete_entity",
    "introspect", "health", "ping",
})
SUBSTRATE_KNOWN_ACTIONS: dict[str, frozenset[str]] = {
    "database": DB_KNOWN_ACTIONS,
    "ekv": frozenset({"get", "set", "delete", "exists", "keys", "ttl", "expire", "incr", "health", "introspect"}),
    "hypervisor": frozenset({"list_containers", "list_active", "get_host_telemetry", "get_container_logs", "introspect"}),
    "identity": frozenset({"get_npub", "get_public_key", "get_node_pubkey", "resolve_principal", "sign_event", "verify_event", "introspect"}),
    "inference": frozenset({"generate", "embed", "health", "introspect", "list_models", "discover_models", "resolve_profile", "stream_generate"}),
    "http": frozenset({"request", "http_request"}),
    "workflow": frozenset({
        "execute", "trigger_run", "resume_run", "cancel_run", "get_run_status", "get_run_state",
        "list_runs", "validate_workflow", "http_request", "web_fetch",
        "revoke_principal_sessions",
        "inspect_tool_catalog", "discover_mesh", "health", "introspect",
    }),
}
LIST_OUTPUT_ATTR_RE = re.compile(r"\bsteps\.([A-Za-z_][A-Za-z0-9_]*)\.output\.([A-Za-z_][A-Za-z0-9_]*)\b")
LIST_SAFE_METHODS = frozenset({"append", "count", "index", "copy", "extend", "pop", "sort", "reverse"})
WF_CALL_META_KEYS = frozenset({
    "class_path", "tag_or_id", "workflow", "workflow_tag", "workflow_id",
    "detached", "background", "sync", "output_key",
})
WF_CALL_BAD_TARGET_KEYS = (
    "workflow_class_path", "target", "target_workflow",
    "workflow_name", "workflow_path", "sub_workflow",
)

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI-style API key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("Private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    ("Hardcoded Bearer secret", re.compile(r"\bBearer\s+(?!\{\{)[A-Za-z0-9._-]{24,}\b")),
)

PURE_SMOKE_NODE_TYPES = frozenset({"transform", "condition", "switch", "fail", "merge", "join", "noop"})
DOCUMENTED_STEP_TYPES = (
    "service_dispatch",
    "workflow_call",
    "transform",
    "condition",
    "switch",
    "loop",
    "fail",
    "approval_gate",
    "bus_publish",
    "ephemeral_state",
)
UNSUPPORTED_STEP_TYPE_HINT = (
    "Valid step 'type' values: "
    + ", ".join(DOCUMENTED_STEP_TYPES)
    + ". Hint: database/HTTP/inference calls MUST use type='service_dispatch' with "
    "'substrate' (e.g. 'database', 'http', 'inference'), 'action' (e.g. 'database.query', 'database.execute'), "
    "and 'params' ({'query': '...', 'params': [...]}); output formatting/mapping MUST use "
    "type='transform' with 'depends_on', 'mapping', and 'output_key' (never 'database.query', 'sql', 'http.request', or 'set_output' as step type)."
)


def _format_dag_schema_error(exc: Exception, steps: list[Any]) -> tuple[str, Optional[str]]:
    """Enriches unsupported-step DAG schema errors with corrective schema hints."""
    msg = str(exc).strip()
    m = re.search(r"in step '([^']+)'", msg)
    step_id = m.group(1) if m else None
    if "unsupported step type" in msg.lower():
        return f"{msg}. {UNSUPPORTED_STEP_TYPE_HINT}", step_id
    return msg, step_id


def _issue(code: str, message: str, *, step_id: Optional[str] = None, field: Optional[str] = None) -> dict[str, Any]:
    return {"code": code, "step_id": step_id, "field": field, "message": message}


def _resolve_full_action(step: dict[str, Any]) -> str:
    """Combines split substrate + action declarations into canonical `<substrate>.<action>` form."""
    sub = str(step.get("substrate") or "").strip()
    act = str(step.get("action") or "").strip()
    if sub and act and "." not in act:
        return f"{sub}.{act}"
    return act


def _strip_sql_literals_and_comments(sql: str) -> str:
    """Replaces SQL string literals, dollar-quoted blocks, and comments with spaces while preserving $N placeholders."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            end = sql.find("\n", i + 2)
            i = n if end == -1 else end + 1
            out.append(" ")
        elif ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")
        elif ch == "'":
            i += 1
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            out.append("''")
        elif ch == "$":
            m = re.match(r"^\$([A-Za-z_][A-Za-z0-9_]*)?\$", sql[i:])
            if m:
                tag = m.group(0)
                end = sql.find(tag, i + len(tag))
                i = n if end == -1 else end + len(tag)
                out.append("''")
                continue
            out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _iter_all_steps(steps: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """Flattens top-level and nested container steps (loop, scope, parallel) for inspection."""
    collected: list[tuple[str, dict[str, Any]]] = []

    def _walk(seq: Any) -> None:
        if not isinstance(seq, list):
            return
        for idx, item in enumerate(seq):
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or item.get("step_id") or f"step_{idx}").strip()
            collected.append((sid, item))
            for sub_key in ("steps", "body", "sub_steps", "branches", "on_error_steps"):
                sub = item.get(sub_key)
                if isinstance(sub, list):
                    if sub and all(isinstance(x, list) for x in sub):
                        for branch in sub:
                            _walk(branch)
                    else:
                        _walk(sub)

    _walk(steps)
    return collected


def _iter_strings(obj: Any, path: str = "") -> list[tuple[str, str]]:
    """Collects every (json_path, string_value) leaf from a step dictionary."""
    out: list[tuple[str, str]] = []
    if isinstance(obj, str):
        out.append((path, obj))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            out.extend(_iter_strings(item, f"{path}[{i}]"))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            sub = f"{path}.{k}" if path else str(k)
            out.extend(_iter_strings(v, sub))
    return out


def _normalize_draft_input(raw_draft: Any) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    """Parses string/dict draft inputs and normalizes `steps` from list or JSON string."""
    errors: list[dict[str, Any]] = []
    if isinstance(raw_draft, str):
        try:
            raw_draft = json.loads(raw_draft)
        except Exception as exc:
            return None, [_issue("INVALID_DRAFT_JSON", f"[1004] Draft must be valid JSON object: {exc}")]
    if not isinstance(raw_draft, dict):
        return None, [_issue("INVALID_DRAFT", "[1004] Draft workflow specification must be a JSON object.")]

    draft = dict(raw_draft)
    steps_raw = draft.get("steps")
    if steps_raw is None and isinstance(draft.get("steps_json_str"), str):
        steps_raw = draft.get("steps_json_str")
    if isinstance(steps_raw, str):
        try:
            steps_raw = json.loads(steps_raw)
        except Exception as exc:
            errors.append(_issue("INVALID_STEPS_JSON", f"[1004] steps JSON parse error: {exc}", field="steps"))
            steps_raw = []
    if not isinstance(steps_raw, list) or not steps_raw:
        errors.append(_issue("EMPTY_STEPS", "[1004] Workflow draft requires a non-empty 'steps' array.", field="steps"))
        steps_raw = []
    draft["steps"] = steps_raw
    return draft, errors


def _validate_metadata_and_schemas(
    driver: Any,
    draft: dict[str, Any],
    *,
    target_domain: Optional[str],
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> tuple[str, str]:
    class_path = str(draft.get("class_path") or "").strip()
    if not class_path or not CLASS_PATH_RE.match(class_path) or ".." in class_path or class_path.endswith("."):
        errors.append(_issue(
            "INVALID_CLASS_PATH",
            f"class_path '{class_path}' must follow lowercase domain-prefixed dotted format (e.g. 'domain.cat.name').",
            field="class_path",
        ))
        inferred_domain = str(draft.get("domain") or "").strip()
    else:
        inferred_domain = class_path.split(".", 1)[0]

    declared_domain = str(draft.get("domain") or "").strip()
    if declared_domain and inferred_domain and declared_domain != inferred_domain:
        errors.append(_issue(
            "DOMAIN_MISMATCH",
            f"Declared domain '{declared_domain}' does not match class_path prefix '{inferred_domain}'.",
            field="domain",
        ))
    if target_domain and inferred_domain and inferred_domain != str(target_domain).strip():
        errors.append(_issue(
            "TARGET_DOMAIN_MISMATCH",
            f"class_path domain '{inferred_domain}' violates requested target_domain '{target_domain}'.",
            field="class_path",
        ))

    if not str(draft.get("title") or draft.get("name") or "").strip():
        errors.append(_issue("MISSING_TITLE", "Workflow requires a non-empty 'title'.", field="title"))
    if not str(draft.get("description") or "").strip():
        warnings.append(_issue("MISSING_DESCRIPTION", "Workflow should include a concise 'description'.", field="description"))

    default_role = draft.get("default_role")
    if default_role is not None and str(default_role).strip() not in VALID_ROLES:
        errors.append(_issue(
            "INVALID_DEFAULT_ROLE",
            f"default_role '{default_role}' must be one of {sorted(VALID_ROLES)}.",
            field="default_role",
        ))

    raw_surfaces = draft.get("allowed_surfaces")
    surfaces_list = list(raw_surfaces) if isinstance(raw_surfaces, list) else []
    if not surfaces_list:
        errors.append(_issue(
            "MISSING_ALLOWED_SURFACES",
            "Workflow must declare non-empty 'allowed_surfaces' (e.g. ['uds', 'http']).",
            field="allowed_surfaces",
        ))
    else:
        for s in surfaces_list:
            s_norm = str(s or "").strip().lower()
            if s_norm not in VALID_SURFACES:
                errors.append(_issue(
                    "INVALID_SURFACE",
                    f"Surface '{s}' is not a valid FlockV transport surface {sorted(VALID_SURFACES)}.",
                    field="allowed_surfaces",
                ))

    for schema_key in ("input_schema", "output_schema"):
        sch = draft.get(schema_key)
        if sch is not None:
            if not isinstance(sch, dict):
                errors.append(_issue("INVALID_SCHEMA", f"{schema_key} must be a JSON Schema object.", field=schema_key))
                continue
            if sch.get("type") not in (None, "object"):
                errors.append(_issue("INVALID_SCHEMA_TYPE", f"{schema_key}.type must be 'object'.", field=schema_key))
            if "properties" in sch and not isinstance(sch["properties"], dict):
                errors.append(_issue("INVALID_SCHEMA_PROPS", f"{schema_key}.properties must be an object.", field=schema_key))
            if "required" in sch:
                req = sch["required"]
                if not isinstance(req, list) or not all(isinstance(x, str) and x.strip() for x in req):
                    errors.append(_issue("INVALID_SCHEMA_REQ", f"{schema_key}.required must be a list of non-empty field names.", field=schema_key))

    cron_expr = str(draft.get("cron_expression") or "").strip()
    has_cron_surface = any(str(s or "").strip().lower() == "cron" for s in surfaces_list)
    if has_cron_surface and not cron_expr:
        warnings.append(_issue("CRON_WITHOUT_SCHEDULE", "Workflow includes 'cron' surface but has no 'cron_expression'.", field="cron_expression"))
    if cron_expr:
        parts = cron_expr.split()
        if len(parts) != 5:
            errors.append(_issue("INVALID_CRON_EXPRESSION", f"cron_expression '{cron_expr}' must have 5 whitespace-separated fields.", field="cron_expression"))
        elif hasattr(driver, "_cron_matches"):
            try:
                driver._cron_matches(cron_expr, datetime.now(timezone.utc))
            except Exception as exc:
                errors.append(_issue("INVALID_CRON_EXPRESSION", f"Invalid cron_expression '{cron_expr}': {exc}", field="cron_expression"))

    return class_path, inferred_domain


def _validate_switch_step(
    sid: str,
    step: dict[str, Any],
    params: dict[str, Any],
    valid_targets: set[str],
    errors: list[dict[str, Any]],
) -> None:
    if "when" in step or "when" in params:
        errors.append(_issue(
            "SWITCH_WHEN_FORBIDDEN",
            "switch step must NOT use 'when'; use 'cases' list with 'expression' + 'target'.",
            step_id=sid,
            field="when",
        ))

    eval_mode = str(step.get("mode") or params.get("mode") or "distinct").strip().lower()
    if eval_mode == "classic":
        top_expr = step.get("expression") or step.get("input") or params.get("expression") or params.get("input")
        if not isinstance(top_expr, str) or not top_expr.strip():
            errors.append(_issue(
                "SWITCH_MISSING_EXPRESSION",
                "switch step in 'classic' mode requires a top-level 'expression' (or 'input').",
                step_id=sid,
                field="expression",
            ))

    cases = step.get("cases") if step.get("cases") is not None else params.get("cases")
    if not isinstance(cases, list) or not cases:
        errors.append(_issue(
            "SWITCH_INVALID_CASES",
            "switch step requires a non-empty 'cases' list of case objects ([{\"expression\": \"...\", \"target\": \"...\"}]).",
            step_id=sid,
            field="cases",
        ))
    else:
        for idx, case_obj in enumerate(cases):
            if not isinstance(case_obj, dict):
                errors.append(_issue(
                    "SWITCH_INVALID_CASE_ITEM",
                    f"switch cases[{idx}] must be an object.",
                    step_id=sid,
                    field=f"cases[{idx}]",
                ))
                continue
            if "when" in case_obj:
                errors.append(_issue(
                    "SWITCH_WHEN_FORBIDDEN",
                    f"switch cases[{idx}] must NOT use 'when'; DagEngineDriver requires 'expression' (distinct mode) or 'match'+'op' (classic mode).",
                    step_id=sid,
                    field=f"cases[{idx}].when",
                ))
            tgt = str(case_obj.get("target") or case_obj.get("then") or "").strip()
            if not tgt:
                errors.append(_issue(
                    "SWITCH_CASE_MISSING_TARGET",
                    f"switch cases[{idx}] requires a 'target' step ID.",
                    step_id=sid,
                    field=f"cases[{idx}].target",
                ))
            elif not wg.is_terminal(tgt) and tgt not in valid_targets:
                errors.append(_issue(
                    "UNKNOWN_BRANCH_TARGET",
                    f"switch cases[{idx}] points to unknown target step '{tgt}'.",
                    step_id=sid,
                    field=f"cases[{idx}].target",
                ))
            if eval_mode == "classic":
                if not any(k in case_obj for k in ("match", "val", "value")):
                    errors.append(_issue(
                        "SWITCH_CASE_MISSING_MATCH",
                        f"classic switch cases[{idx}] requires 'match' (or 'val'/'value').",
                        step_id=sid,
                        field=f"cases[{idx}]",
                    ))
            else:
                c_expr = case_obj.get("expression") or case_obj.get("cond")
                if not isinstance(c_expr, str) or not c_expr.strip():
                    errors.append(_issue(
                        "SWITCH_CASE_MISSING_EXPRESSION",
                        f"distinct switch cases[{idx}] requires a non-empty 'expression'.",
                        step_id=sid,
                        field=f"cases[{idx}].expression",
                    ))

    def_t = step.get("default") or params.get("default")
    if def_t and not wg.is_terminal(str(def_t)) and str(def_t) not in valid_targets:
        errors.append(_issue(
            "UNKNOWN_BRANCH_TARGET",
            f"switch default points to unknown step '{def_t}'.",
            step_id=sid,
            field="default",
        ))


def _validate_transform_step(
    sid: str,
    step: dict[str, Any],
    params: dict[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    """Enforces DagEngineDriver._node_transform contract (template/mapping/pipeline/params)."""
    tmpl = None
    for k in ("template", "string_template"):
        if k in step:
            tmpl = step.get(k)
            break
        if k in params:
            tmpl = params.get(k)
            break

    mapping = None
    has_map = False
    for k in ("mapping", "data"):
        if k in step:
            mapping = step.get(k)
            has_map = True
            break
        if k in params:
            mapping = params.get(k)
            has_map = True
            break

    ops = None
    has_ops = False
    for k in ("pipeline", "operations", "ops"):
        if k in step and (k != "ops" or k in step):
            ops = step.get(k)
            has_ops = True
            break
        if k != "ops" and k in params:
            ops = params.get(k)
            has_ops = True
            break

    if tmpl is not None and not isinstance(tmpl, str):
        errors.append(_issue(
            "INVALID_TRANSFORM_STEP",
            f"transform step '{sid}' 'template' must be a string; got {type(tmpl).__name__}.",
            step_id=sid,
            field="template",
        ))
    if has_map and mapping is not None and not isinstance(mapping, (dict, list, str)):
        errors.append(_issue(
            "INVALID_TRANSFORM_STEP",
            f"transform step '{sid}' 'mapping' must be a dict, list, or Jinja expression string; got {type(mapping).__name__}.",
            step_id=sid,
            field="mapping",
        ))
    if has_ops and (not isinstance(ops, list) or any(not isinstance(o, dict) or not o.get("op") for o in ops)):
        errors.append(_issue(
            "INVALID_TRANSFORM_STEP",
            f"transform step '{sid}' 'pipeline'/'operations' must be a list of objects each containing 'op'.",
            step_id=sid,
            field="pipeline",
        ))
    if tmpl is None and not has_map and not has_ops and not params:
        errors.append(_issue(
            "INVALID_TRANSFORM_STEP",
            f"transform step '{sid}' requires 'mapping' (JSON object or Jinja expression like {{{{ {{'ok': true}} }}}}), 'template' (string), or 'pipeline' (list).",
            step_id=sid,
            field="mapping",
        ))


def _validate_dag_and_branches(
    driver: Any,
    draft: dict[str, Any],
    class_path: str,
    errors: list[dict[str, Any]],
) -> Optional[wg.WorkflowGraph]:
    steps = draft.get("steps") or []
    if not steps:
        return None

    if hasattr(driver, "_validate_dag_schema"):
        try:
            validated = driver._validate_dag_schema(draft, class_path or "draft")
        except Exception as exc:
            err_msg, err_step_id = _format_dag_schema_error(exc, steps)
            errors.append(_issue("DAG_SCHEMA_ERROR", err_msg, step_id=err_step_id, field="steps"))
            validated = steps
    else:
        validated = steps

    all_steps = _iter_all_steps(validated)
    top_ids = {str(s.get("id") or s.get("step_id") or "").strip() for s in validated if isinstance(s, dict)}
    all_ids = {sid for sid, _ in all_steps}
    valid_targets = top_ids | all_ids

    for sid, step in all_steps:
        stype = str(step.get("type") or "").strip().lower()
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        if stype == "switch":
            _validate_switch_step(sid, step, params, valid_targets, errors)
        elif stype == "transform":
            _validate_transform_step(sid, step, params, errors)
        elif stype == "condition":
            expr = step.get("expression") or params.get("expression")
            if not isinstance(expr, str) or not expr.strip():
                errors.append(_issue(
                    "CONDITION_MISSING_EXPRESSION",
                    "condition step requires 'expression' (DagEngineDriver ignores 'condition'/'expr'/'when' keys).",
                    step_id=sid,
                    field="expression",
                ))
        elif stype == "approval_gate":
            for branch_k in ("on_approve", "on_reject"):
                bt = step.get(branch_k) or params.get(branch_k)
                if bt and not wg.is_terminal(str(bt)) and str(bt) not in valid_targets:
                    errors.append(_issue(
                        "UNKNOWN_BRANCH_TARGET",
                        f"approval_gate {branch_k} points to unknown step '{bt}'.",
                        step_id=sid,
                        field=branch_k,
                    ))

    try:
        return wg.compile_graph(validated)
    except Exception as exc:
        errors.append(_issue(
            "GRAPH_COMPILE_ERROR",
            f"DAG graph compilation failed: {exc}{_graph_error_hint(str(exc), validated)}",
            field="steps",
        ))
        return None


_UNKNOWN_DEP_RE = re.compile(r"depends on unknown step '([^']*)'")


def _graph_error_hint(msg: str, steps: Any) -> str:
    """Appends an actionable hint when depends_on references an output_key instead of a step id."""
    m = _UNKNOWN_DEP_RE.search(msg)
    if not m or not isinstance(steps, list):
        return ""
    name = m.group(1)
    ids: list[str] = []
    by_output_key: dict[str, str] = {}
    for idx, st in enumerate(steps):
        if not isinstance(st, dict):
            continue
        sid = str(st.get("id") or st.get("step_id") or f"step_{idx}").strip()
        ids.append(sid)
        p = st.get("params") if isinstance(st.get("params"), dict) else {}
        ok = st.get("output_key") or p.get("output_key")
        if isinstance(ok, str) and ok.strip():
            by_output_key.setdefault(ok.strip(), sid)
    if name in by_output_key:
        return (
            f" Hint: '{name}' is the output_key of step '{by_output_key[name]}'. "
            f"depends_on must list step 'id' values ({ids}), NOT 'output_key' values."
        )
    return f" Hint: depends_on must list existing step 'id' values; valid ids: {ids}."


BASE_TEMPLATE_ROOT_VARS = frozenset({
    "run", "steps", "loop", "item", "index", "context", "graph", "namespace", "_",
    "true", "false", "none", "True", "False", "None",
    "bool", "len", "int", "float", "str", "list", "dict", "set", "tuple",
    "min", "max", "sum", "abs", "round", "range", "any", "all",
    "cycler", "joiner", "lipsum",
})
COMMON_HALLUCINATED_ROOT_VARS = frozenset({
    "inputs", "input", "params", "args", "req", "request", "caller", "user",
})
LOCAL_JINJA_BINDING_RE = re.compile(
    r"\{%-?\s*(?:set|for)\s+([A-Za-z_][A-Za-z0-9_]*)\b"
)


def _extract_declared_input_names(draft: Optional[dict[str, Any]]) -> set[str]:
    if not isinstance(draft, dict):
        return set()
    isc = draft.get("input_schema")
    if not isinstance(isc, dict):
        return set()
    props = isc.get("properties")
    if isinstance(props, dict):
        return {str(k).strip() for k in props.keys() if str(k).strip()}
    if "type" in isc and "properties" not in isc:
        return set()
    return {
        str(k).strip()
        for k in isc.keys()
        if str(k).strip() not in ("type", "required", "properties", "additionalProperties")
    }


def _collect_step_bound_vars(all_steps: list[tuple[str, dict[str, Any]]]) -> set[str]:
    """Collects explicit top-level variables bound by loop aliases, transform output_key, and pipeline stages."""
    vars_out: set[str] = set()
    for _, step in all_steps:
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        for k in ("item_var", "as", "var", "loop_var", "index_var", "output_key"):
            v = step.get(k) or params.get(k)
            if isinstance(v, str) and v.strip():
                vars_out.add(v.strip())
        pipeline = step.get("pipeline") or params.get("pipeline")
        if isinstance(pipeline, list):
            for stage in pipeline:
                if isinstance(stage, dict):
                    sk = stage.get("key")
                    if isinstance(sk, str) and sk.strip():
                        vars_out.add(sk.strip())
    return vars_out


def _unknown_var_message(var_name: str, sid: str, path: str) -> str:
    if var_name in COMMON_HALLUCINATED_ROOT_VARS:
        return (
            f"Unknown top-level template variable '{var_name}' in step '{sid}' ({path}). "
            f"DagEngineDriver does NOT expose '{var_name}.*'. Use 'run.context.<field>' for workflow inputs, "
            "'run.principal.role_id' / 'run.principal.principal_id' for caller identity & RBAC, "
            "and 'steps.<step_id>.output' for prior step results."
        )
    return (
        f"Unknown top-level template variable '{var_name}' in step '{sid}' ({path}). "
        "Valid runtime roots are: run (run.context.*, run.principal.role_id, run.principal.principal_id, "
        "run.run_id, run.surface), steps.<step_id>.output, loop/item/index (inside loops), or declared input_schema properties."
    )


def _check_templates_and_secrets(
    driver: Any,
    all_steps: list[tuple[str, dict[str, Any]]],
    errors: list[dict[str, Any]],
    draft: Optional[dict[str, Any]] = None,
) -> None:
    if hasattr(driver, "_build_sandboxed_jinja_env"):
        jinja_env = driver._build_sandboxed_jinja_env(native=False)
    else:
        jinja_env = jinja2.Environment()
    allowed_filters = (set(jinja_env.filters.keys()) | VALID_FILTER_BUILTIN_SAFE) - {"default", "d"}
    allowed_roots = (
        set(BASE_TEMPLATE_ROOT_VARS)
        | set(jinja_env.globals.keys())
        | _extract_declared_input_names(draft)
        | _collect_step_bound_vars(all_steps)
    )

    for sid, step in all_steps:
        for path, text in _iter_strings(step):
            for secret_label, pat in SECRET_PATTERNS:
                if pat.search(text):
                    errors.append(_issue(
                        "SECRET_LEAK_DETECTED",
                        f"Potential hardcoded {secret_label} found in step '{sid}' ({path}); secrets belong in outbound.env / secret_env_key.",
                        step_id=sid,
                        field=path,
                    ))
            if ZERO_DEFAULT_RE.search(text):
                errors.append(_issue(
                    "ZERO_DEFAULT_VIOLATION",
                    f"Jinja '| default(...)' filter is forbidden by FlockV zero-default policy (found at '{path}'). Use explicit settings or fail-closed [1004] guards.",
                    step_id=sid,
                    field=path,
                ))
            if "{{" in text or "{%" in text or "{#" in text:
                try:
                    parsed = jinja_env.parse(text)
                except jinja2.TemplateSyntaxError as exc:
                    errors.append(_issue(
                        "JINJA_SYNTAX_ERROR",
                        f"Jinja2 syntax error in '{path}': {exc}",
                        step_id=sid,
                        field=path,
                    ))
                    continue
                has_filter_err = False
                for f_node in parsed.find_all(jinja2.nodes.Filter):
                    if f_node.name in ("default", "d"):
                        has_filter_err = True
                        errors.append(_issue(
                            "ZERO_DEFAULT_VIOLATION",
                            f"Jinja '| {f_node.name}(...)' filter is forbidden at '{path}'.",
                            step_id=sid,
                            field=path,
                        ))
                    elif f_node.name not in allowed_filters:
                        has_filter_err = True
                        errors.append(_issue(
                            "UNREGISTERED_JINJA_FILTER",
                            f"Jinja filter '| {f_node.name}' at '{path}' is not registered in DagEngineDriver.",
                            step_id=sid,
                            field=path,
                        ))
                if not has_filter_err and not path.endswith("query"):
                    local_bindings = set(LOCAL_JINJA_BINDING_RE.findall(text))
                    try:
                        undeclared = jinja2.meta.find_undeclared_variables(parsed) - allowed_roots - local_bindings
                    except jinja2.TemplateAssertionError:
                        undeclared = set()
                    for var_name in sorted(undeclared):
                        errors.append(_issue(
                            "UNKNOWN_TEMPLATE_VARIABLE",
                            _unknown_var_message(var_name, sid, path),
                            step_id=sid,
                            field=path,
                        ))

        # Validate plain Python AST condition/switch expressions that lack Jinja braces
        stype = str(step.get("type") or "").strip().lower()
        params = step.get("params") if isinstance(step.get("params"), dict) else {}
        plain_exprs: list[tuple[str, str]] = []
        if stype == "condition":
            raw_e = step.get("expression") or params.get("expression")
            if isinstance(raw_e, str):
                plain_exprs.append(("expression", raw_e))
        elif stype == "switch":
            raw_e = step.get("expression") or params.get("expression")
            if isinstance(raw_e, str):
                plain_exprs.append(("expression", raw_e))
            raw_cases = step.get("cases") if isinstance(step.get("cases"), list) else (params.get("cases") if isinstance(params.get("cases"), list) else [])
            for idx, c in enumerate(raw_cases):
                if isinstance(c, dict):
                    ce = c.get("expression") or c.get("cond")
                    if isinstance(ce, str):
                        plain_exprs.append((f"cases[{idx}].expression", ce))
        for epath, etext in plain_exprs:
            if "{{" in etext or "{%" in etext:
                continue
            clean = re.sub(r"\$\{\s*([A-Za-z0-9_.\[\]]+)\s*\}", r"\1", etext).strip()
            if clean.lower() in ("", "true", "false", "1", "0"):
                continue
            try:
                tree = ast.parse(clean, mode="eval")
            except SyntaxError:
                continue
            unknown_names = {
                node.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in allowed_roots
            }
            for var_name in sorted(unknown_names):
                errors.append(_issue(
                    "UNKNOWN_TEMPLATE_VARIABLE",
                    _unknown_var_message(var_name, sid, epath),
                    step_id=sid,
                    field=epath,
                ))


def _check_query_list_output_access(
    all_steps: list[tuple[str, dict[str, Any]]],
    errors: list[dict[str, Any]],
) -> None:
    """Flags attribute access on database.query / database.execute_returning list outputs without [0]."""
    list_query_steps: dict[str, str] = {}
    for sid, step in all_steps:
        stype = str(step.get("type") or "").strip().lower()
        action = _resolve_full_action(step)
        if stype == "service_dispatch" and action in ("database.query", "database.execute_returning"):
            list_query_steps[sid] = action

    if not list_query_steps:
        return

    for sid, step in all_steps:
        for path, text in _iter_strings(step):
            if path == "params.query" or path.endswith(".query"):
                continue
            for m in LIST_OUTPUT_ATTR_RE.finditer(text):
                qsid, attr = m.group(1), m.group(2)
                if qsid in list_query_steps and attr not in LIST_SAFE_METHODS:
                    errors.append(_issue(
                        "DATABASE_QUERY_LIST_ACCESS",
                        f"Step '{sid}' accesses 'steps.{qsid}.output.{attr}', but '{qsid}' uses '{list_query_steps[qsid]}' which returns a list of row dicts. Use 'steps.{qsid}.output[0].{attr}' (guarded when empty) or switch '{qsid}' to 'database.query_one'.",
                        step_id=sid,
                        field=path,
                    ))


def _check_catalog_write_sql(
    sid: str,
    sql_raw: str,
    stripped: str,
    wf_domain: str,
    errors: list[dict[str, Any]],
) -> None:
    if wf_domain == "system" or not wf_domain:
        return
    if not re.search(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE\s+INTO)\s+(?:public\.)?catalog_nodes\b", stripped, re.IGNORECASE):
        return
    domain_literals = re.findall(r"domain\s*=\s*'([a-z0-9_]+)'", sql_raw, re.IGNORECASE)
    cp_literals = re.findall(r"class_path\s*(?:=|LIKE)\s*'([a-z0-9_]+)[.%']", sql_raw, re.IGNORECASE)
    for lit in domain_literals + cp_literals:
        if lit != wf_domain:
            errors.append(_issue(
                "CROSS_DOMAIN_CATALOG_WRITE",
                f"Domain '{wf_domain}' workflow cannot mutate catalog_nodes rows for domain '{lit}'.",
                step_id=sid,
                field="params.query",
            ))
    if not domain_literals and not cp_literals and wf_domain not in ("workflow", "system"):
        errors.append(_issue(
            "UNSCOPED_CATALOG_WRITE",
            f"Direct catalog_nodes mutation from domain '{wf_domain}' must scope explicitly to domain '{wf_domain}' or delegate to workflow.studio.save.",
            step_id=sid,
            field="params.query",
        ))


async def _validate_database_and_ownership(
    driver: Any,
    all_steps: list[tuple[str, dict[str, Any]]],
    wf_domain: str,
    *,
    check_prepare: bool,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> int:
    db_sock = driver._resolve_substrate_socket("database") if hasattr(driver, "_resolve_substrate_socket") else "/tmp/flock_ipc/database.sock"
    db_client: Optional[UdsClient] = UdsClient(db_sock, timeout=10.0) if (check_prepare and os.path.exists(db_sock)) else None
    prepared_count = 0

    try:
        for sid, step in all_steps:
            stype = str(step.get("type") or "").strip().lower()
            action = _resolve_full_action(step)
            params = step.get("params") if isinstance(step.get("params"), dict) else {}

            if stype in ("ephemeral_state", "state_op") or action in SQL_ENTITY_WRITE_ACTIONS:
                op = str(step.get("op") or params.get("op") or action.split(".")[-1]).strip().lower()
                is_write = op in ("set", "put", "put_entity", "delete", "delete_entity", "incr", "write")
                key = str(
                    step.get("key") or params.get("key") or params.get("entity_key") or params.get("scope_id") or ""
                ).strip()
                if is_write and wf_domain and wf_domain != "system" and key and "{{" not in key:
                    if ":" in key or "." in key:
                        prefix = re.split(r"[:.]", key, maxsplit=1)[0].strip().lower()
                        if prefix and prefix != wf_domain:
                            errors.append(_issue(
                                "CROSS_DOMAIN_STATE_WRITE",
                                f"Domain '{wf_domain}' cannot write state key '{key}' owned by '{prefix}'.",
                                step_id=sid,
                                field="params",
                            ))

            if action not in (SQL_READ_ACTIONS | SQL_WRITE_ACTIONS | {"database.prepare_sql"}):
                continue

            sql_raw = params.get("query")
            if not isinstance(sql_raw, str) or not sql_raw.strip():
                errors.append(_issue("EMPTY_SQL_QUERY", f"Step '{sid}' database action '{action}' requires non-empty SQL 'query'.", step_id=sid, field="params.query"))
                continue

            if TEMPLATE_IN_SQL_RE.search(sql_raw):
                errors.append(_issue(
                    "SQL_TEMPLATE_INTERPOLATION_FORBIDDEN",
                    "SQL query contains template syntax ({{ / {% / ${); use strictly parameterized $1::type binds in 'params.params'.",
                    step_id=sid,
                    field="params.query",
                ))
                continue

            stripped = _strip_sql_literals_and_comments(sql_raw)
            if "?" in stripped:
                errors.append(_issue(
                    "RAW_JSONB_QUESTION_FORBIDDEN",
                    "Raw '?' operator is forbidden in asyncpg SQL queries (breaks $N binds); use jsonb_exists(col, $N::text) or ->>.",
                    step_id=sid,
                    field="params.query",
                ))

            if action in SQL_READ_ACTIONS and SQL_MUTATE_RE.search(stripped):
                errors.append(_issue(
                    "DML_IN_READ_QUERY",
                    f"Action '{action}' contains write/DDL keywords; use 'database.execute' or 'database.execute_returning' instead.",
                    step_id=sid,
                    field="params.query",
                ))

            _check_catalog_write_sql(sid, sql_raw, stripped, wf_domain, errors)

            placeholders = [int(m) for m in SQL_PLACEHOLDER_RE.findall(stripped)]
            max_ph = max(placeholders) if placeholders else 0
            if placeholders:
                missing_phs = [idx for idx in range(1, max_ph + 1) if idx not in set(placeholders)]
                if missing_phs:
                    errors.append(_issue(
                        "SQL_NONCONTIGUOUS_PLACEHOLDERS",
                        f"SQL placeholders skip indices {missing_phs} (max=${max_ph}).",
                        step_id=sid,
                        field="params.query",
                    ))

            raw_bind_params = params.get("params")
            static_param_count: Optional[int] = None
            if raw_bind_params is None:
                static_param_count = 0
            elif isinstance(raw_bind_params, list):
                static_param_count = len(raw_bind_params)
            elif isinstance(raw_bind_params, str) and "{{" in raw_bind_params:
                static_param_count = None
            else:
                errors.append(_issue("INVALID_SQL_PARAMS", "Database 'params.params' must be a list of parameter expressions.", step_id=sid, field="params.params"))

            if static_param_count is not None and max_ph != static_param_count:
                errors.append(_issue(
                    "SQL_PARAM_COUNT_MISMATCH",
                    f"SQL references ${max_ph} placeholder(s) but 'params.params' provides {static_param_count} value(s).",
                    step_id=sid,
                    field="params.params",
                ))

            if db_client is not None:
                try:
                    prep = await db_client.call("prepare_sql", {"query": sql_raw})
                    prep_data = prep.get("data") if isinstance(prep, dict) and isinstance(prep.get("data"), dict) else prep
                    prepared_count += 1
                    if not isinstance(prep_data, dict) or not prep_data.get("valid"):
                        err_msg = (prep_data or {}).get("error") if isinstance(prep_data, dict) else str(prep)
                        err_text = str(err_msg or "")
                        full_err = f"PostgreSQL PREPARE failed: {err_text}"
                        if re.search(r"column .* does not exist", err_text, re.IGNORECASE) and re.search(
                            r"\b(?:catalog_nodes|data_records)\b", sql_raw, re.IGNORECASE
                        ):
                            full_err += (
                                " (Hint: runtime entity instances like tracker.ticket, legislation.bill, news.story, "
                                "sdlc.job live in public.data_records and read entity fields via JSONB (data->>'<field>'), not bare columns.)"
                            )
                        errors.append(_issue(
                            "SQL_PREPARE_FAILED",
                            full_err,
                            step_id=sid,
                            field="params.query",
                        ))
                    elif static_param_count is not None and int(prep_data.get("param_count") or 0) != static_param_count:
                        errors.append(_issue(
                            "SQL_PARAM_COUNT_MISMATCH",
                            f"PostgreSQL PREPARE expects {prep_data.get('param_count')} bind parameter(s), got {static_param_count}.",
                            step_id=sid,
                            field="params.params",
                        ))
                except Exception as exc:
                    warnings.append(_issue(
                        "SQL_PREPARE_UNAVAILABLE",
                        f"Could not run live database.prepare_sql for step '{sid}': {exc}",
                        step_id=sid,
                    ))
    finally:
        if db_client is not None:
            await db_client.close()

    return prepared_count


def _decode_jsonb_obj(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    return val


async def _load_substrate_action_map(client: Optional[UdsClient]) -> dict[str, set[str]]:
    """Merges live enabled `kind='substrate'` manifest actions over static baseline fallback."""
    merged: dict[str, set[str]] = {k: set(v) for k, v in SUBSTRATE_KNOWN_ACTIONS.items()}
    if client is None:
        return merged
    try:
        res = await client.call("query", {
            "query": """
                SELECT class_path, data->'actions' AS actions
                FROM catalog_nodes
                WHERE kind = 'substrate' AND enabled = true;
            """,
            "params": [],
        })
        rows = res.get("data", []) if isinstance(res, dict) else []
        for row in rows:
            cp = str(row.get("class_path") or "").strip()
            sub_name = cp.split(".", 1)[1] if cp.startswith("substrate.") else cp
            if not sub_name:
                continue
            bucket = merged.setdefault(sub_name, set())
            acts = _decode_jsonb_obj(row.get("actions"))
            if isinstance(acts, dict):
                bucket.update(str(k).strip() for k in acts.keys() if str(k).strip())
    except Exception:
        pass
    return merged


def _extract_wf_call_context(step: dict[str, Any]) -> tuple[Optional[dict[str, Any]], bool, bool]:
    """Mirrors DagEngineDriver._node_workflow_call context resolution and meta-key stripping."""
    explicit_context = step.get("context") is not None
    raw_ctx = (
        step.get("context")
        if explicit_context
        else (step.get("inputs") if step.get("inputs") is not None else step.get("params", {}))
    )
    if isinstance(raw_ctx, str):
        parsed = _decode_jsonb_obj(raw_ctx)
        if not isinstance(parsed, dict):
            return None, explicit_context, False
        raw_ctx = parsed
    if not isinstance(raw_ctx, dict):
        return None, explicit_context, False

    ctx_out = dict(raw_ctx)
    had_class_path_before_pop = "class_path" in ctx_out
    if isinstance(ctx_out.get("context"), dict) and all(
        k in (WF_CALL_META_KEYS | {"context"}) for k in ctx_out
    ):
        ctx_out = dict(ctx_out["context"])
    elif not explicit_context:
        for mk in WF_CALL_META_KEYS:
            ctx_out.pop(mk, None)
    return ctx_out, explicit_context, had_class_path_before_pop


def _validate_wf_call_params(
    sid: str,
    tgt: str,
    step: dict[str, Any],
    row: dict[str, Any],
    errors: list[dict[str, Any]],
) -> None:
    """Checks workflow_call arguments against callee's declared and required input_schema keys."""
    schema = _decode_jsonb_obj(row.get("input_schema"))
    if not isinstance(schema, dict) or not schema:
        schema = _decode_jsonb_obj(row.get("data_input_schema"))
    if not isinstance(schema, dict) or not schema:
        return

    resolved_ctx, explicit_context, had_cp_before_pop = _extract_wf_call_context(step)
    if resolved_ctx is None:
        return

    if isinstance(schema.get("required"), list):
        required_keys = [str(k).strip() for k in schema["required"] if str(k).strip()]
    else:
        required_keys = [
            str(k).strip()
            for k, v in schema.items()
            if isinstance(v, dict) and v.get("required") is True
        ]

    if isinstance(schema.get("properties"), dict):
        declared_keys = {str(k).strip() for k in schema["properties"].keys() if str(k).strip()}
    elif "type" not in schema:
        declared_keys = {
            str(k).strip()
            for k in schema.keys()
            if str(k).strip() and str(k).strip() not in ("type", "required", "properties", "additionalProperties")
        }
    else:
        declared_keys = set()

    provided_keys = set(resolved_ctx.keys())
    if required_keys:
        missing = [k for k in required_keys if k not in provided_keys]
        if missing:
            hint = ""
            if not explicit_context and had_cp_before_pop and "class_path" in missing:
                hint = " Hint: pass child inputs under step['context']={...} because 'class_path' inside 'params' is stripped as target metadata when 'context' is omitted."
            errors.append(_issue(
                "MISSING_WORKFLOW_CALL_PARAMS",
                f"Step '{sid}' workflow_call to '{tgt}' is missing required parameter(s) {missing}. Declared input_schema keys: {sorted(declared_keys or set(required_keys))}.{hint}",
                step_id=sid,
                field="params",
            ))
            return

    if declared_keys:
        unknown = sorted(provided_keys - declared_keys)
        omitted_declared = declared_keys - provided_keys
        if unknown and (omitted_declared or schema.get("additionalProperties") is False):
            errors.append(_issue(
                "MISSING_WORKFLOW_CALL_PARAMS",
                f"Step '{sid}' workflow_call to '{tgt}' passes undeclared parameter(s) {unknown}; declared input_schema keys are {sorted(declared_keys)}.",
                step_id=sid,
                field="params",
            ))


async def _validate_catalog_references(
    driver: Any,
    all_steps: list[tuple[str, dict[str, Any]]],
    self_class_path: str,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> int:
    db_sock = driver._resolve_substrate_socket("database") if hasattr(driver, "_resolve_substrate_socket") else "/tmp/flock_ipc/database.sock"
    db_available = os.path.exists(db_sock)
    client: Optional[UdsClient] = UdsClient(db_sock, timeout=10.0) if db_available else None

    try:
        merged_substrates = await _load_substrate_action_map(client)
        refs_to_verify: list[tuple[str, str, str]] = []
        wf_call_checks: list[tuple[str, str, dict[str, Any]]] = []
        substrate_refs_checked = 0

        for sid, step in all_steps:
            stype = str(step.get("type") or "").strip().lower()
            action = _resolve_full_action(step)
            params = step.get("params") if isinstance(step.get("params"), dict) else {}

            if stype in ("workflow_call", "sub_workflow_call") or action in ("workflow.execute", "workflow.trigger_run"):
                tgt = str(
                    step.get("class_path")
                    or step.get("tag_or_id")
                    or step.get("workflow")
                    or step.get("workflow_tag")
                    or step.get("workflow_id")
                    or params.get("class_path")
                    or params.get("tag_or_id")
                    or params.get("workflow")
                    or params.get("workflow_tag")
                    or params.get("workflow_id")
                    or ""
                ).strip()
                if not tgt:
                    bad_key = next(
                        (k for k in WF_CALL_BAD_TARGET_KEYS if k in step or k in params),
                        None,
                    )
                    if bad_key:
                        errors.append(_issue(
                            "MISSING_WORKFLOW_CALL_TARGET",
                            f"Step '{sid}' uses unsupported workflow_call target key '{bad_key}'; DagEngineDriver requires 'class_path' (or 'tag_or_id' / 'workflow').",
                            step_id=sid,
                            field="class_path",
                        ))
                    else:
                        errors.append(_issue(
                            "MISSING_WORKFLOW_CALL_TARGET",
                            f"Step '{sid}' workflow_call requires target 'class_path' (or 'tag_or_id' / 'workflow').",
                            step_id=sid,
                            field="class_path",
                        ))
                elif "{{" not in tgt and tgt != self_class_path:
                    refs_to_verify.append((sid, "workflow", tgt))
                    if stype in ("workflow_call", "sub_workflow_call"):
                        wf_call_checks.append((sid, tgt, step))

            elif stype == "cognitive_turn" or action == "inference.generate":
                if action == "inference.generate":
                    substrate_refs_checked += 1
                prof = str(step.get("model_profile") or params.get("model_profile") or params.get("profile") or "").strip()
                if prof and "{{" not in prof and prof != "default":
                    refs_to_verify.append((sid, "cognitive_profile", prof))

            elif stype == "service_dispatch" and action:
                if "." not in action:
                    errors.append(_issue("INVALID_ACTION_NAME", f"service_dispatch action '{action}' must resolve to '<substrate>.<method>' or a workflow class_path.", step_id=sid, field="action"))
                    continue
                sub_name, act_name = action.split(".", 1)
                known_sub = merged_substrates.get(sub_name)
                if known_sub is not None:
                    if act_name in known_sub:
                        substrate_refs_checked += 1
                    elif "." in act_name:
                        refs_to_verify.append((sid, "workflow", action))
                    else:
                        errors.append(_issue(
                            "UNKNOWN_SUBSTRATE_ACTION",
                            f"Unknown action '{action}' on substrate '{sub_name}'. Known: {sorted(known_sub)}.",
                            step_id=sid,
                            field="action",
                        ))
                else:
                    refs_to_verify.append((sid, "workflow", action))

            sql_raw = str(params.get("query") or "")
            for setting_cp in re.findall(r"fn_resolve_setting\s*\(\s*'([a-z][a-z0-9_.]+)'", sql_raw):
                refs_to_verify.append((sid, "setting", setting_cp))

        if not refs_to_verify:
            return substrate_refs_checked

        if client is None:
            warnings.append(_issue("CATALOG_REF_SKIPPED", "database.sock unavailable; skipped catalog reference verification."))
            return substrate_refs_checked

        unique_targets = sorted({val for _, _, val in refs_to_verify})
        res = await client.call("query", {
            "query": """
                SELECT c.class_path, c.node_id, c.kind,
                       CASE
                           WHEN c.kind = 'cognitive_profile' THEN COALESCE(vp.enabled, false)
                           ELSE c.enabled
                       END AS enabled,
                       c.input_schema,
                       c.data->'input_schema' AS data_input_schema,
                       c.data->>'tag' AS tag,
                       c.data->>'profile_name' AS profile_name,
                       c.data->>'pool_id' AS pool_id
                FROM catalog_nodes c
                LEFT JOIN public.v_cognitive_profiles_resolved vp
                  ON c.kind = 'cognitive_profile' AND vp.class_path = c.class_path
                WHERE c.class_path = ANY($1::text[])
                   OR c.node_id = ANY($1::text[])
                   OR c.data->>'tag' = ANY($1::text[])
                   OR (c.kind = 'cognitive_profile' AND c.data->>'profile_name' = ANY($1::text[]))
                   OR (c.kind = 'workpool' AND (c.data->>'pool_id' = ANY($1::text[]) OR c.class_path = ANY($1::text[]) OR c.node_id = ANY($1::text[])));
            """,
            "params": [unique_targets],
        })

        rows = res.get("data", []) if isinstance(res, dict) else []
        by_key: dict[str, dict[str, Any]] = {}

        def _ref_priority(r: dict[str, Any]) -> tuple[int, int]:
            return (1 if r.get("enabled") is True else 0, 1 if r.get("kind") == "workpool" else 0)

        for row in rows:
            for k in (row.get("class_path"), row.get("node_id"), row.get("tag"), row.get("profile_name"), row.get("pool_id")):
                if k:
                    sk = str(k)
                    if sk not in by_key or _ref_priority(row) > _ref_priority(by_key[sk]):
                        by_key[sk] = row

        for sid, ref_type, val in refs_to_verify:
            row = by_key.get(val)
            if not row:
                msg = f"Step '{sid}' references missing {ref_type} '{val}' in public.catalog_nodes."
                if ref_type == "workflow" and "." in val:
                    sub_n, act_n = val.split(".", 1)
                    if sub_n in merged_substrates and act_n in merged_substrates[sub_n]:
                        msg += (
                            f" Hint: '{val}' is a substrate action, not a workflow. Use "
                            f"type='service_dispatch', substrate='{sub_n}', action='{act_n}' "
                            "with params={...} instead of workflow_call."
                        )
                errors.append(_issue(
                    "MISSING_CATALOG_REF",
                    msg,
                    step_id=sid,
                    field="action" if ref_type == "workflow" else "params",
                ))
            elif row.get("enabled") is False:
                warnings.append(_issue(
                    "DISABLED_CATALOG_REF",
                    f"Step '{sid}' references disabled {ref_type} '{val}'.",
                    step_id=sid,
                ))

        for sid, tgt, step in wf_call_checks:
            row = by_key.get(tgt)
            if row:
                _validate_wf_call_params(sid, tgt, step, row, errors)

        return len(unique_targets) + substrate_refs_checked
    finally:
        if client is not None:
            await client.close()


def _eval_switch_target(driver: Any, step: dict[str, Any], ctx: dict[str, Any]) -> list[str]:
    """Mirrors DagEngineDriver._node_switch case selection against distinct/classic list cases."""
    params = step.get("params") if isinstance(step.get("params"), dict) else {}
    eval_mode = str(step.get("mode") or params.get("mode") or "distinct").strip().lower()
    flow_mode = str(step.get("flow") or params.get("flow") or "break").strip().lower()
    cases = step.get("cases") if isinstance(step.get("cases"), list) else (params.get("cases") if isinstance(params.get("cases"), list) else [])
    default_branch = step.get("default") or params.get("default")

    matched: list[str] = []
    if eval_mode == "classic":
        test_expr = str(step.get("expression") or step.get("input") or params.get("expression") or params.get("input") or "")
        test_val = driver._evaluate_condition(test_expr, ctx) if (test_expr and hasattr(driver, "_evaluate_condition")) else None
        for c in cases:
            if not isinstance(c, dict):
                continue
            target_dest = c.get("target") or c.get("then")
            match_val = c.get("match") if "match" in c else (c.get("val") if "val" in c else c.get("value"))
            op = str(c.get("operator") or c.get("op") or "eq").lower()
            if op in ("eq", "=="):
                is_match = (str(test_val) == str(match_val)) or (test_val == match_val)
            elif op in ("neq", "!="):
                is_match = test_val != match_val
            elif op in ("contains", "in"):
                is_match = match_val in test_val if (test_val is not None and hasattr(test_val, "__contains__")) else False
            elif op in ("startswith", "starts_with"):
                is_match = str(test_val or "").startswith(str(match_val or ""))
            elif op in ("endswith", "ends_with"):
                is_match = str(test_val or "").endswith(str(match_val or ""))
            elif op == "regex":
                is_match = bool(re.search(str(match_val or ""), str(test_val or "")))
            else:
                is_match = False
            if is_match and target_dest:
                matched.append(str(target_dest))
                if flow_mode == "break":
                    break
    else:
        for c in cases:
            if not isinstance(c, dict):
                continue
            target_dest = c.get("target") or c.get("then")
            c_expr = str(c.get("expression") or c.get("cond") or "")
            cond_hit = bool(driver._evaluate_condition(c_expr, ctx)) if (c_expr and hasattr(driver, "_evaluate_condition")) else False
            if target_dest and cond_hit:
                matched.append(str(target_dest))
                if flow_mode == "break":
                    break

    selected = matched[:1] if flow_mode == "break" else matched
    if not selected and default_branch:
        selected = [str(default_branch)]
    return selected


def _run_empty_input_smoke_guard(
    driver: Any,
    draft: dict[str, Any],
    graph: Optional[wg.WorkflowGraph],
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    Side-effect-free in-memory {} smoke guard:
    Executes only leading pure nodes (transform, condition, switch, fail) against empty context {},
    halting immediately before any DB/HTTP/EKV/inference/sub-workflow/approval barrier.
    """
    report: dict[str, Any] = {
        "outcome": "skipped",
        "executed_steps": [],
        "stopped_at_step": None,
        "barrier_type": None,
        "guarded_fail_closed": False,
        "guard_error": None,
    }
    if graph is None or not graph.order:
        return report

    gstate = wg.init_state(graph)
    ctx: dict[str, Any] = {
        "run": {
            "context": {},
            "run_id": "smoke_dry_run",
            "surface": "uds",
            "principal": {"principal_id": "smoke_probe", "role_id": "guest", "capabilities": []},
        },
        "steps": {},
        "context": {},
    }
    has_required = bool((draft.get("input_schema") or {}).get("required")) if isinstance(draft.get("input_schema"), dict) else False

    for _ in range(50):
        ready = wg.ready_nodes(graph, gstate)
        if not ready or gstate.get("terminated"):
            if report["outcome"] == "skipped":
                report["outcome"] = "pure_graph_completed"
            return report

        nid = ready[0]
        step = graph.nodes[nid]
        stype = str(step.get("type") or "").strip().lower()
        if stype not in PURE_SMOKE_NODE_TYPES:
            report["outcome"] = "halted_at_side_effect_boundary"
            report["stopped_at_step"] = nid
            report["barrier_type"] = stype
            if has_required and not report["executed_steps"]:
                warnings.append(_issue(
                    "MISSING_EMPTY_INPUT_GUARD",
                    f"Workflow has required inputs {draft['input_schema'].get('required')} but hits side-effect step '{nid}' before any [1004] validation condition.",
                    step_id=nid,
                ))
            return report

        report["executed_steps"].append(nid)
        try:
            if stype == "transform":
                params = step.get("params") if isinstance(step.get("params"), dict) else {}
                tmpl = step.get("template") or step.get("string_template") or params.get("template") or params.get("string_template")
                mapping = step.get("mapping") or step.get("data") or params.get("mapping") or params.get("data")
                out_key = str(step.get("output_key") or params.get("output_key") or "transformed")
                if tmpl is not None and hasattr(driver, "_interpolate_string"):
                    res_val: Any = driver._interpolate_string(tmpl, ctx)
                elif mapping is not None and hasattr(driver, "_interpolate_value"):
                    res_val = driver._interpolate_value(mapping, ctx)
                elif hasattr(driver, "_interpolate_value"):
                    res_val = driver._interpolate_value(params, ctx)
                else:
                    res_val = {}
                rec = dict(res_val) if isinstance(res_val, dict) else {"output": res_val}
                rec.setdefault("output", res_val)
                if out_key:
                    rec[out_key] = res_val
                    ctx["run"]["context"][out_key] = res_val
                    ctx[out_key] = res_val
                ctx["steps"][nid] = rec
            elif stype == "condition":
                params = step.get("params") if isinstance(step.get("params"), dict) else {}
                expr = str(step.get("expression") or params.get("expression") or "")
                passed_cond = bool(driver._evaluate_condition(expr, ctx)) if hasattr(driver, "_evaluate_condition") else False
                tgt = (step.get("on_true") or step.get("then") or params.get("on_true") or params.get("then")) if passed_cond else (step.get("on_false") or step.get("else") or params.get("on_false") or params.get("else"))
                selected = [str(tgt)] if tgt else []
                gstate["nodes"][nid] = wg.COMPLETED
                gstate["selected"][nid] = selected
                ctx["steps"][nid] = {"result": passed_cond, "selected_branch": selected[0] if selected else None}
                if any(wg.is_terminal(t) for t in selected):
                    wg.terminate(graph, gstate)
                    report["outcome"] = "pure_terminal_reached"
                    return report
                wg.advance(graph, gstate, nid)
                continue
            elif stype == "switch":
                selected = _eval_switch_target(driver, step, ctx)
                gstate["nodes"][nid] = wg.COMPLETED
                gstate["selected"][nid] = selected
                ctx["steps"][nid] = {"selected_branch": selected[0] if selected else None, "selected_branches": selected}
                if any(wg.is_terminal(t) for t in selected):
                    wg.terminate(graph, gstate)
                    report["outcome"] = "pure_terminal_reached"
                    return report
                wg.advance(graph, gstate, nid)
                continue
            elif stype == "fail":
                params = step.get("params") if isinstance(step.get("params"), dict) else {}
                raw_msg = step.get("error") or step.get("error_message") or step.get("message") or params.get("error") or params.get("error_message") or params.get("message") or ""
                msg = str(driver._interpolate_string(raw_msg, ctx) if (raw_msg and hasattr(driver, "_interpolate_string")) else raw_msg)
                err_code = str(step.get("error_code") or "").strip()
                report["outcome"] = "guarded_1004_fail_closed" if (err_code == "1004" or "[1004]" in msg) else "guarded_fail_closed"
                report["stopped_at_step"] = nid
                report["guarded_fail_closed"] = True
                report["guard_error"] = msg
                return report

            gstate["nodes"][nid] = wg.COMPLETED
            wg.advance(graph, gstate, nid)
        except Exception as exc:
            errors.append(_issue(
                "SMOKE_PREFIX_CRASH",
                f"Side-effect-free {{}} smoke guard crashed at pure step '{nid}': {exc}",
                step_id=nid,
            ))
            report["outcome"] = "crashed"
            report["stopped_at_step"] = nid
            report["guard_error"] = str(exc)
            return report

    report["outcome"] = "smoke_step_budget_reached"
    return report


async def validate_workflow_draft(
    driver: Any,
    draft: Any,
    *,
    target_domain: Optional[str] = None,
    check_prepare: bool = True,
    check_refs: bool = True,
    run_smoke: bool = True,
    requested_default_role: Optional[str] = None,
) -> dict[str, Any]:
    """
    Validates a FlockV workflow draft across static schema/graph, Jinja sandbox + zero-default policy,
    secret scanning, SQL bind/ownership + live Postgres PREPARE, catalog reference integrity, and
    side-effect-free {} prefix execution.
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    norm_draft, norm_errors = _normalize_draft_input(draft)
    errors.extend(norm_errors)
    if norm_draft is None:
        return {
            "passed": False,
            "errors": errors,
            "warnings": warnings,
            "stats": {"step_count": 0, "sql_prepared": 0, "refs_checked": 0},
            "smoke_report": {"outcome": "skipped"},
        }

    req_role = str(requested_default_role or "").strip().lower()
    if req_role:
        got_role = str(norm_draft.get("default_role") or "").strip().lower()
        if got_role != req_role:
            errors.append(_issue(
                "DEFAULT_ROLE_MISMATCH",
                f"Draft default_role '{got_role or '(missing)'}' must equal the requested default_role '{req_role}' verbatim.",
                field="default_role",
            ))

    class_path, inferred_domain = _validate_metadata_and_schemas(
        driver, norm_draft, target_domain=target_domain, errors=errors, warnings=warnings
    )
    graph = _validate_dag_and_branches(driver, norm_draft, class_path, errors)
    all_steps = _iter_all_steps(norm_draft.get("steps") or [])

    _check_templates_and_secrets(driver, all_steps, errors, draft=norm_draft)
    _check_query_list_output_access(all_steps, errors)
    sql_prepared = await _validate_database_and_ownership(
        driver, all_steps, inferred_domain, check_prepare=check_prepare, errors=errors, warnings=warnings
    )
    refs_checked = (
        await _validate_catalog_references(driver, all_steps, class_path, errors, warnings)
        if check_refs
        else 0
    )
    smoke_report = (
        _run_empty_input_smoke_guard(driver, norm_draft, graph, errors, warnings)
        if run_smoke
        else {"outcome": "skipped"}
    )

    return {
        "passed": len(errors) == 0,
        "class_path": class_path,
        "domain": inferred_domain,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "step_count": len(all_steps),
            "sql_prepared": sql_prepared,
            "refs_checked": refs_checked,
        },
        "smoke_report": smoke_report,
    }
