# SPDX-License-Identifier: Apache-2.0
"""Production DAG Workflow Engine Driver for FlockV OS."""

from __future__ import annotations

class LoopBreak(Exception):
    """Raised by step_type == 'break' to immediately exit the active loop container."""
    pass

class LoopContinue(Exception):
    """Raised by step_type == 'continue' to skip remainder of current loop iteration."""
    pass


import ast
import asyncio
import copy
import fnmatch
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import shlex
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sdk.crypto.bech32 import bech32_decode, bech32_encode, convertbits
from sdk.crypto.schnorr import Schnorr
import jinja2
from jinja2.nativetypes import NativeEnvironment as _JinjaNativeEnvironment
from jinja2.sandbox import SandboxedEnvironment as _JinjaSandboxedEnvironment, SecurityError as _JinjaSecurityError
from sdk.edge_gateway import build_endpoint_context, match_inbound_endpoint
from sdk.exceptions import (
    ApprovalRequiredException,
    CapabilityDeniedException,
    DriverError,
    FlockError,
    InvalidParamsError,
    QuotaExceededError,
    SealedPackIntegrityError,
    SecurityCapabilityError,
    TaskExecutionError,
)
from sdk.crypto_pqc import crypto_inventory as build_pqc_crypto_inventory
from sdk.pack_seal import (
    BUNDLE_NODE_SECTIONS,
    CORE_DENIED_DOMAINS,
    FLOCK_CORE_VERSION,
    _PACK_ID_RE,
    _UI_ASSET_FILENAME_RE,
    clear_manifest_verify_cache,
    compute_node_digest,
    compute_ui_asset_digest,
    decrypt_license_key,
    encrypt_license_key,
    enforce_publisher_scope,
    evaluate_lease_entitlement,
    extract_bundle_nodes,
    inspect_publisher_trust_store,
    matches_extension_hook,
    mint_license_lease,
    resolve_instance_id,
    resolve_license_lease_private_key,
    resolve_pack_ipc_token,
    validate_manifest_licensing,
    validate_ui_assets,
    verify_license_lease,
    verify_manifest_signature,
    verify_sealed_bundle,
)
from sdk.interfaces.substrate import AbstractSubstrateDriver
from sdk.interfaces.workflow import AbstractWorkflowDriver
from sdk.ipc.client import UdsClient
from sdk.utils import sanitize_tool_syntax, strip_think_blocks
from substrate.workflow.drivers import workflow_graph as wg
from substrate.workflow.drivers.cron_eval import CronExpressionError, cron_matches, next_cron_occurrence
from substrate.workflow.drivers.fs_search import search_files as sandboxed_search_files
from substrate.workflow.drivers.http_client import (
    EndpointContractError,
    _resolve_pinned_entries,
    _validate_public_host_literal_and_shape,
    execute_outbound_http_request,
    resolve_inbound_secret_value,
    resolve_secret_value,
    validate_inbound_endpoint_contract,
)
from substrate.workflow.drivers.public_web_fetch import (
    PinnedPublicResolver,
    PublicFetchError,
    fetch_public_json_https,
    fetch_public_url,
)
from substrate.inference.drivers.cloud_api_client import (
    generate_cloud,
    is_cloud_backend,
)
from substrate.inference.drivers.workpool_router import dispatch_via_workpool_or_profile
from substrate.workflow.drivers.token_quota import (
    check_quota_preflight,
    load_quota_runtime_config,
    record_token_usage,
    resolve_principal_quota,
)
from substrate.workflow.drivers.oidc_auth import (
    OidcAuthEngine,
    OidcAuthError,
)

PermissionDeniedError = CapabilityDeniedException

logger = logging.getLogger("flock.substrate.workflow.dag_engine")

# Workflows declare *transport* surfaces only. Room/Sanctuary semantics are resolved
# inside workflows (rooms.type), never by the trigger surface.
TRANSPORT_SURFACES = ("boot", "cron", "bus", "uds", "http", "edge")
LEGACY_SURFACE_ALIASES = {
    "room": "bus",
    "sanctuary": "bus",
    "stream": "bus",
    "event": "bus",
    "workflow": "uds",
    "system": "uds",
    "on_boot": "boot",
}

RESERVED_CONTEXT_KEYS = frozenset({
    "dag", "workflow", "dag_definition", "definition", "workflows", "dags",
    "steps", "dag_steps", "steps_json", "caller", "principal", "principal_info",
    "background", "detached", "sync", "wait", "substrates",
    "_from_scheduled_task", "from_scheduled_task",
})

LEGACY_CLASS_PATH_ALIASES: dict[str, str] = {
    "room.room_turn": "room.orchestration.turn",
    "room_turn": "room.orchestration.turn",
    "room.turn": "room.orchestration.turn",
    "sanctuary.turn": "room.orchestration.turn",
    "sanctuary_turn": "room.orchestration.turn",
    "agent.cognitive_core": "cognition.core.turn",
    "cognition.cognitive_core": "cognition.core.turn",
    "cognitive_core": "cognition.core.turn",
    "cognition.turn": "cognition.core.turn",
    "agent.tool_loop": "cognition.core.tool_loop",
    "sync_manifests": "system.substrate.sync_manifests",
    "http.client.request": "http.request",
}

SYSTEM_WORKFLOW_OWNERS = frozenset({"system", "principal_system", "principal_operator"})
_PERSONAL_WORKFLOW_CP_RE = re.compile(r"^identity\.user\.([^.]+)(?:\.|$)")


def _extract_personal_workflow_owner(dag_def: dict[str, Any], class_path: str = "") -> str:
    """Returns owning principal_id when a workflow is personal (non-system owner or identity.user.<pid>.*), else ''."""
    owner_id = str((dag_def or {}).get("owner_principal_id") or "").strip()
    if owner_id and owner_id not in SYSTEM_WORKFLOW_OWNERS:
        return owner_id
    cp = str(class_path or (dag_def or {}).get("class_path") or "").strip()
    m = _PERSONAL_WORKFLOW_CP_RE.match(cp)
    if m:
        return m.group(1)
    if cp.startswith("identity.user."):
        return "__unowned_personal__"
    return ""

_EKV_READ_OPS = frozenset({
    "get", "hget", "hgetall", "lrange", "smembers", "sismember", "exists", "keys", "keys_ttl",
})
_EKV_WRITE_OPS = frozenset({
    "set", "hset", "del", "del_key", "delete", "getdel", "hdel", "hdel_field",
    "incr", "increment", "lpush", "rpush", "sadd", "srem", "expire",
})

_SQL_WRITE_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke)\b",
    re.IGNORECASE,
)

_SQL_LITERAL_OR_COMMENT_RE = re.compile(
    r"'(?:''|[^'])*'"
    r"|\$\$[\s\S]*?\$\$"
    r"|/\*[\s\S]*?\*/"
    r"|--[^\n]*",
)


def _strip_sql_literals_and_comments(sql: str) -> str:
    """Strip closed SQL string literals and comments in a single pass before write-keyword matching."""
    return _SQL_LITERAL_OR_COMMENT_RE.sub(" ", str(sql or ""))

_SUBSTRATE_DAEMON_NAMES: frozenset[str] = frozenset({
    "database", "ekv", "ephemeral_state", "bus", "fs",
    "gameserver", "hypervisor", "identity", "inference", "workflow",
})


class AwaitableString(str):
    """String subclass that is also an awaitable, for dual sync/async compatibility."""

    def __await__(self) -> Any:
        async def _resolve() -> str:
            return self

        return _resolve().__await__()


class StepStringOutput(str):
    """String output that also provides attribute/dict access to sibling step properties."""

    def __new__(cls, val: str = "", parent: Optional[dict[str, Any]] = None):
        obj = str.__new__(cls, val)
        obj._parent = parent if parent is not None else {}
        return obj

    def __deepcopy__(self, memo: Any) -> "StepStringOutput":
        return StepStringOutput(str(self), copy.deepcopy(getattr(self, "_parent", None), memo))

    def __reduce__(self) -> tuple[Any, ...]:
        return (StepStringOutput, (str(self), getattr(self, "_parent", None)))

    def __getitem__(self, key: Any) -> Any:
        try:
            return super().__getitem__(key)
        except (TypeError, KeyError, IndexError):
            parent = getattr(self, "_parent", None)
            if parent and isinstance(parent, dict) and key in parent:
                return parent[key]
            raise

    def __getattr__(self, name: str) -> Any:
        parent = getattr(self, "_parent", None)
        if parent and isinstance(parent, dict) and name in parent:
            return parent[name]
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


class StepOutput(dict):
    """Dictionary wrapper for step execution outputs that supports indexing, attribute, and nested access."""

    def __init__(self, data: Any):
        super().__init__()
        self["output"] = data
        self["data"] = data
        if isinstance(data, dict):
            self.update(data)
        elif isinstance(data, list):
            for idx, item in enumerate(data):
                self[str(idx)] = item
                self[idx] = item

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            if key in self:
                return super().__getitem__(key)
            return super().__getitem__(str(key))
        elif isinstance(key, str) and key.isdigit():
            if key in self:
                return super().__getitem__(key)
            int_k = int(key)
            if int_k in self:
                return super().__getitem__(int_k)
        return super().__getitem__(key)

class _EpochHelper:
    """Helper representing current unix epoch, usable as a function or value."""
    def __call__(self) -> float:
        return time.time()
    def __str__(self) -> str:
        return str(time.time())
    def __float__(self) -> float:
        return time.time()


# ── DECLARATIVE STEP PRIMITIVES SCHEMA REGISTRY (Track 9) ──────────────────
STEP_PRIMITIVES_SCHEMA: dict[str, Any] = {
    "fs": {
        "type": "fs",
        "category": "connectors",
        "description": "Sandboxed filesystem operations with read/write boundary enforcement.",
        "parameters": {
            "op": {"type": "string", "enum": ["read", "write", "append", "list", "exists", "mkdir", "delete"], "default": "read"},
            "path": {"type": "string", "required": True, "description": "Target absolute path"},
            "content": {"type": "any", "required": False, "description": "Data payload for write/append"},
            "output_key": {"type": "string", "default": "fs_result", "description": "Variable destination"}
        }
    },
    "file_op": {
        "type": "file_op",
        "category": "connectors",
        "description": "Alias for fs primitive.",
        "parameters": {}
    },
    "scope": {
        "type": "scope",
        "category": "flow_control",
        "description": "Resilient execution boundary with automatic retry, backoff, and isolation.",
        "parameters": {
            "policy": {
                "type": "dict",
                "required": False,
                "schema": {
                    "retry": {
                        "max_attempts": {"type": "int", "default": 1, "description": "Maximum execution attempts"},
                        "backoff": {"type": "string", "enum": ["constant", "exponential"], "default": "constant"},
                        "factor": {"type": "float", "default": 1.0, "description": "Exponential backoff multiplier"},
                        "delay": {"type": "float", "default": 0.5, "description": "Delay in seconds between retries"}
                    },
                    "circuit_breaker": {
                        "error_threshold": {"type": "float", "description": "Error rate tripping open state"},
                        "reset_timeout_s": {"type": "float", "description": "Cooldown before half-open retry"}
                    }
                }
            },
            "on_failure": {"type": "string", "required": False, "description": "Fallback step ID if all retry attempts are exhausted"},
            "steps": {"type": "list[dict]", "required": True, "description": "Encapsulated sub-steps to execute within the isolated failure boundary"}
        },
        "example": {
            "id": "resilient_network_call",
            "type": "scope",
            "policy": {"retry": {"max_attempts": 3, "backoff": "exponential", "factor": 2.0, "delay": 0.5}},
            "on_failure": "notify_failure",
            "steps": [{"id": "telemetry_check", "type": "service_dispatch", "action": "hypervisor.get_host_telemetry", "params": {}}]
        }
    },
    "transform": {
        "type": "transform",
        "category": "data_transform",
        "description": "Sequential data transformation, extraction, and rule pipeline chaining.",
        "parameters": {
            "pipeline": {
                "type": "list[dict]",
                "required": False,
                "description": "Sequential transformation operations where rule N can reference rules 0..N-1",
                "item_schema": {
                    "key": {"type": "string", "required": True, "description": "Output variable key for step context"},
                    "op": {"type": "string", "enum": ["regex_match", "regex_extract_all", "split", "slice", "left", "right", "strip", "coalesce", "json_extract", "uppercase", "lowercase", "string_template"], "required": True},
                    "input": {"type": "any", "required": False, "description": "Input value or template path"},
                    "pattern": {"type": "string", "required": False, "description": "Regular expression pattern"},
                    "delimiter": {"type": "string", "default": " ", "description": "Split delimiter"},
                    "index": {"type": "int", "required": False, "description": "Element index after split"},
                    "default": {"type": "any", "required": False, "description": "Fallback if extraction is empty"}
                }
            },
            "output_key": {"type": "string", "default": "transformed", "description": "Variable destination in execution context"}
        },
        "example": {
            "id": "parse_intent",
            "type": "transform",
            "pipeline": [
                {"key": "command", "op": "regex_match", "input": "{{ run.context.content }}", "pattern": "^/([a-zA-Z0-9_-]+)"},
                {"key": "target", "op": "regex_match", "input": "{{ run.context.content }}", "pattern": "@([a-zA-Z0-9_.-]+)"}
            ]
        }
    },
    "switch": {
        "type": "switch",
        "category": "flow_control",
        "description": "Multi-branch execution router supporting classic value matching or distinct expressions.",
        "parameters": {
            "mode": {"type": "string", "enum": ["classic", "distinct"], "default": "classic"},
            "input": {"type": "any", "required": False, "description": "Value to match against in classic mode"},
            "cases": {
                "type": "list[dict]",
                "required": True,
                "item_schema": {
                    "match": {"type": "any", "required": False, "description": "Value comparison target (classic mode)"},
                    "operator": {"type": "string", "enum": ["eq", "in", "contains", "startswith", "regex"], "default": "eq"},
                    "expression": {"type": "string", "required": False, "description": "Boolean expression (distinct mode)"},
                    "target": {"type": "string", "required": True, "description": "Destination step ID to branch to"}
                }
            },
            "default": {"type": "string", "required": False, "description": "Fallback step ID if no cases match"}
        },
        "example": {
            "id": "route_command",
            "type": "switch",
            "mode": "classic",
            "input": "{{ steps.parse_intent.output.command }}",
            "cases": [
                {"match": "deploy", "target": "step_deploy"},
                {"match": "status", "target": "step_status"}
            ],
            "default": "step_unknown"
        }
    },
    "loop": {
        "type": "loop",
        "category": "flow_control",
        "description": "Cyclic sub-step iterator evaluating arrays or bounded numeric ranges.",
        "parameters": {
            "items": {"type": "list | template_string", "required": False, "description": "Iterable collection"},
            "range": {"type": "dict", "required": False, "description": "Bounded loop range with start, stop, and step"},
            "count": {"type": "int", "required": False, "description": "Fixed numeric iteration count"},
            "item_var": {"type": "string", "default": "item", "description": "Variable alias for current element"},
            "index_var": {"type": "string", "default": "idx", "description": "Variable alias for current iteration index"},
            "steps": {"type": "list[dict]", "required": True, "description": "Sub-steps evaluated on each iteration"}
        },
        "example": {
            "id": "hydrate_each_substrate",
            "type": "loop",
            "items": "{{ steps.discover.output }}",
            "item_var": "sub_slug",
            "steps": [
                {"id": "introspect_node", "type": "service_dispatch", "action": "{{ sub_slug }}.introspect", "params": {}}
            ]
        }
    },
    "condition": {
        "type": "condition",
        "category": "flow_control",
        "description": "Binary conditional branch evaluating an AST boolean expression.",
        "parameters": {
            "expression": {"type": "string", "required": True, "description": "Comparison expression (e.g., status == 200)"},
            "on_true": {"type": "string", "required": False, "description": "Step ID to jump to if true"},
            "on_false": {"type": "string", "required": False, "description": "Step ID to jump to if false"}
        },
        "example": {
            "id": "check_auth",
            "type": "condition",
            "expression": "run.context.authenticated == True",
            "on_true": "proceed",
            "on_false": "reject"
        }
    },
    "service_dispatch": {
        "type": "service_dispatch",
        "category": "connectors",
        "description": "Cross-substrate IPC Remote Procedure Call via Unix Domain Socket.",
        "parameters": {
            "action": {"type": "string", "required": True, "description": "Target endpoint formatted as <substrate>.<method>"},
            "target_substrate": {"type": "string", "required": False, "description": "Explicit substrate override slug"},
            "params": {"type": "dict", "default": {}, "description": "Invocation arguments passed to the RPC endpoint"},
            "output_key": {"type": "string", "required": False, "description": "Key to store output in execution context"}
        },
        "example": {
            "id": "query_users",
            "type": "service_dispatch",
            "action": "database.query",
            "params": {"query": "SELECT * FROM catalog_nodes WHERE kind = $1;", "params": ["persona"]}
        }
    },
    "cognitive_turn": {
        "type": "cognitive_turn",
        "category": "agentic",
        "description": "Multi-turn LLM inference dispatch with dynamic tool calling and observation loops.",
        "parameters": {
            "prompt_template": {"type": "string", "required": True, "description": "Jinja-interpolated prompt text"},
            "model_profile": {"type": "string", "default": "default", "description": "Target model or reasoning profile"},
            "sampling_params": {"type": "dict", "default": {}, "description": "Temperature, max_tokens, stop sequences"},
            "enable_tools": {"type": "bool", "default": True, "description": "Expose authorized substrate tools to the model"},
            "output_key": {"type": "string", "default": "reply", "description": "Destination variable for the synthesis text"}
        },
        "example": {
            "id": "plan_architecture",
            "type": "cognitive_turn",
            "prompt_template": "Analyze requirements for: {{ run.context.goal }}",
            "model_profile": "heavy_reasoning"
        }
    },
    "ephemeral_state": {
        "type": "ephemeral_state",
        "category": "data_transform",
        "description": "Hot memory operations against the EKV in-memory data store.",
        "parameters": {
            "op": {"type": "string", "enum": ["get", "set", "hget", "hset", "hgetall", "del", "del_key", "expire", "incr", "increment", "keys"], "default": "hset"},
            "key": {"type": "string", "required": False, "description": "Storage namespace key"},
            "field": {"type": "string", "required": False, "description": "Hash map field name"},
            "value": {"type": "any", "required": False, "description": "Data payload to persist"},
            "amount": {"type": "int", "required": False, "description": "Increment step amount"},
            "pattern": {"type": "string", "required": False, "description": "Key match pattern for keys op"},
            "ttl": {"type": "int", "required": False, "description": "Time-to-live expiration in seconds"}
        },
        "example": {
            "id": "cache_passport",
            "type": "ephemeral_state",
            "op": "set",
            "key": "passport:session:{{ run.context.session_id }}",
            "value": "{{ run.context.token }}",
            "ttl": 3600
        }
    },
    "bus_publish": {
        "type": "bus_publish",
        "category": "connectors",
        "description": "Broadcast an event envelope to an EKV Pub/Sub channel.",
        "parameters": {
            "channel": {"type": "string", "required": True, "description": "Target pub/sub channel path"},
            "payload": {"type": "dict | any", "required": True, "description": "Message data payload to broadcast"}
        },
        "example": {
            "id": "emit_telemetry",
            "type": "bus_publish",
            "channel": "telemetry:workflow:status",
            "payload": {"run_id": "{{ run.run_id }}", "status": "completed"}
        }
    },
    "approval_gate": {
        "type": "approval_gate",
        "category": "agentic",
        "description": "Human-in-the-loop suspension gate requiring cryptographic or operator approval.",
        "parameters": {
            "action": {"type": "string", "default": "workflow.advance", "description": "Capability gate action signature"},
            "target_role": {"type": "string", "default": "admin", "description": "Required authorization role"},
            "timeout": {"type": "int", "default": 86400, "description": "Gate timeout before automatic rejection"}
        },
        "example": {
            "id": "gate_deployment",
            "type": "approval_gate",
            "action": "production.deploy",
            "target_role": "operator"
        }
    },
    "fail": {
        "type": "fail",
        "category": "flow_control",
        "description": "Explicitly halts workflow execution and raises an error.",
        "parameters": {
            "error": {"type": "string", "required": False, "description": "Error message to raise"},
            "message": {"type": "string", "required": False, "description": "Alias for error message"}
        },
        "example": {
            "id": "reject_missing_room",
            "type": "fail",
            "error": "Room not found: {{ run.context.room_id }}"
        }
    }
}

TEMPLATE_HELPERS_SCHEMA: dict[str, Any] = {
    "regex_search": {"signature": "regex_search(pattern: str, text: str, group: int = 1) -> str", "description": "Extract first capture group or match from text."},
    "regex_all": {"signature": "regex_all(pattern: str, text: str) -> list[str]", "description": "Find all matching occurrences or groups in text."},
    "split": {"signature": "split(text: str, delimiter: str = ' ', index: int = None) -> list | str", "description": "Split text by delimiter, optionally extracting a single index."},
    "slice": {"signature": "slice(text: str, start: int = 0, end: int = None) -> str", "description": "Extract substring from start to end index."},
    "left": {"signature": "left(text: str, n: int = 1) -> str", "description": "Take first N characters from text."},
    "right": {"signature": "right(text: str, n: int = 1) -> str", "description": "Take last N characters from text."},
    "strip": {"signature": "strip(text: str, chars: str = None) -> str", "description": "Trim leading and trailing whitespace or characters."},
    "coalesce": {"signature": "coalesce(*values: Any) -> Any", "description": "Return the first non-empty, non-null value from the argument list."}
}

class _FlockSandboxedEnvironment(_JinjaSandboxedEnvironment):
    """Jinja2 sandbox that fails closed on unsafe attributes and dunder subscript access."""

    def unsafe_undefined(self, obj: Any, attribute: str) -> Any:
        raise _JinjaSecurityError(f"Access to unsafe attribute '{attribute}' is forbidden in sandbox.")

    def getitem(self, obj: Any, argument: Any) -> Any:
        if isinstance(argument, str) and argument.startswith("__"):
            raise _JinjaSecurityError(f"Access to dunder key '{argument}' is forbidden in sandbox.")
        return super().getitem(obj, argument)


class _FlockSandboxedNativeEnvironment(_JinjaSandboxedEnvironment, _JinjaNativeEnvironment):
    """Jinja2 NativeEnvironment sandbox (MRO enforces sandbox hooks before native rendering)."""

    def unsafe_undefined(self, obj: Any, attribute: str) -> Any:
        raise _JinjaSecurityError(f"Access to unsafe attribute '{attribute}' is forbidden in sandbox.")

    def getitem(self, obj: Any, argument: Any) -> Any:
        if isinstance(argument, str) and argument.startswith("__"):
            raise _JinjaSecurityError(f"Access to dunder key '{argument}' is forbidden in sandbox.")
        return super().getitem(obj, argument)


_SENSITIVE_AUDIT_KEY_RE = re.compile(
    r"(?:^|_)(?:pin|password|passwd|secret|token|api_key|apikey|authorization|cookie|set_cookie|nsec|private_key|credential|credentials|auth_header|endpoint_secret|pairing_pin|pairing_code|resolution_secret|signing_key|sig|invite_url|invite_link|invite_token|license_key|license_key_enc|key_hash)$",
    re.IGNORECASE,
)
_SENSITIVE_AUDIT_VALUE_RE = re.compile(
    r"(?:\bnsec1[0-9a-z]{50,}|(?i:\bbearer\s+[A-Za-z0-9._~+/=-]{6,})|(?i:\bbasic\s+[A-Za-z0-9+/=]{8,})|\bFLOCK_SECRET_[A-Z0-9_]+\b|[?&]invite=[A-Za-z0-9_-]{16,})"
)


class DagEngineDriver(AbstractWorkflowDriver, AbstractSubstrateDriver):
    """
    Asynchronous DAG Workflow Engine Driver.
    Orchestrates sequential step execution, branching, human-in-the-loop gates,
    transformations, and substrate IPC dispatches without hardcoded DAG schemas.
    """

    NON_RPC_METHODS = frozenset({
        "mint_break_glass_session",
    })

    def __init__(
        self,
        db_socket_path: str = "/tmp/flock_ipc/database.sock",
        inference_socket_path: str = "/tmp/flock_ipc/inference.sock",
        hypervisor_socket_path: str = "/tmp/flock_ipc/hypervisor.sock",
        **kwargs: Any,
    ) -> None:
        self.db_socket_path = db_socket_path
        self.inference_socket_path = inference_socket_path
        self.hypervisor_socket_path = hypervisor_socket_path
        raw_writable = kwargs.get("writable_paths") or ["/data/rooms", "/tmp/flock_workspaces"]
        self.writable_paths = [os.path.realpath(p) for p in raw_writable]
        self.ipc_dir = os.path.dirname(db_socket_path)
        self._active_runs: dict[str, dict[str, Any]] = {}
        self.db = kwargs.get("db") or kwargs.get("database_driver")
        self.bus = kwargs.get("bus") or kwargs.get("bus_driver")
        self.state = kwargs.get("state") or kwargs.get("state_driver")
        self._state_url = kwargs.get("state_url") or os.environ.get("FLOCK_STATE_URL")
        if not self._state_url:
            raise ValueError("FLOCK_STATE_URL is required for DagEngineDriver (via config kwargs or FLOCK_STATE_URL environment variable)")
        self._cron_task: asyncio.Task | None = None
        self._boot_task: asyncio.Task | None = None
        self._post_boot_resync_task: asyncio.Task | None = None
        self._cron_interval_sec: float = 60.0
        self._cron_last_fired: dict[str, tuple[int, int, int, int, int]] = {}
        self._cron_warned_invalid: dict[str, str] = {}
        self._running: bool = True
        self._bus_triggers: list[dict[str, Any]] = []
        self._subscribed_patterns: set[str] = set()
        self._pattern_sub_ids: dict[str, str] = {}
        self._executed_approval_ids: set[str] = set()
        self._http_endpoints_by_worker: dict[str, list[dict[str, Any]]] = {}
        self._http_endpoints_flat: list[dict[str, Any]] = []
        self._last_endpoint_sync_ts: float = 0.0
        self._workers_by_channel_key: dict[tuple[str, str], str] = {}
        self._ws_enabled_channels: set[tuple[str, str]] = set()
        self._oidc_enabled_channels: set[tuple[str, str]] = set()
        self._last_reconciled_mode_cp: Optional[str] = None
        self._mode_reconcile_lock = asyncio.Lock()
        self._bg_mode_tasks: set[asyncio.Task[Any]] = set()
        self._bg_sched_tasks: set[asyncio.Task[Any]] = set()
        self._cached_instance_root: Optional[str] = None
        self._license_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._license_http_fetcher: Any = None
        self.oidc_auth = OidcAuthEngine(self)

    # ── Context Resolution & Interpolation ─────────────────────────

    def _resolve_var_path(self, path: str, context: dict[str, Any]) -> Any:
        """Resolves dot-delimited variable references like step.step_id.output or run.context.var."""
        clean_path = path.strip()
        if clean_path.startswith("step."):
            clean_path = "steps." + clean_path[5:]
        elif clean_path.startswith("context."):
            clean_path = "run.context." + clean_path[8:]

        clean_path = re.sub(r"\[(\d+)\]", r".\1", clean_path)

        parts = clean_path.split(".")
        curr: Any = context
        for i, p in enumerate(parts):
            if isinstance(curr, list) and p.isdigit():
                idx = int(p)
                if 0 <= idx < len(curr):
                    curr = curr[idx]
                    continue
                return ""

            if not isinstance(curr, dict):
                return ""

            if p in curr:
                if p == "output" and i + 1 < len(parts):
                    next_p = parts[i + 1]
                    if isinstance(curr.get("output"), dict) and next_p in curr["output"]:
                        curr = curr["output"]
                    elif isinstance(curr.get("output"), list) and next_p.isdigit():
                        curr = curr["output"]
                    elif next_p in curr:
                        continue
                    else:
                        curr = curr.get("output", "")
                else:
                    curr = curr[p]
            elif p == "output" and "output" in curr:
                curr = curr["output"]
            else:
                # Check directly in run.context
                if "run" in context and isinstance(context["run"], dict) and "context" in context["run"]:
                    rc = context["run"]["context"]
                    if isinstance(rc, dict) and p in rc:
                        curr = rc[p]
                        continue
                return ""

        return curr

    @staticmethod
    def _build_sandboxed_jinja_env(*, native: bool) -> jinja2.Environment:
        undef = getattr(jinja2, "ChainableUndefined", jinja2.Undefined)
        env = (
            _FlockSandboxedNativeEnvironment(undefined=undef)
            if native
            else _FlockSandboxedEnvironment(undefined=undef)
        )

        def _filter_clean_json(val: Any) -> str:
            if isinstance(val, (dict, list)):
                return json.dumps(val)
            s = str(val or "").strip()
            try:
                json.loads(s)
                return s
            except Exception:
                pass
            m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.DOTALL)
            if m:
                try:
                    json.loads(m.group(1))
                    return m.group(1)
                except Exception:
                    pass
            matches = list(re.finditer(r"(\{.*?\})", s, re.DOTALL))
            for m in reversed(matches):
                try:
                    parsed = json.loads(m.group(1))
                    if parsed and isinstance(parsed, dict) and any(parsed.values()):
                        return m.group(1)
                except Exception:
                    pass
            for m in matches:
                try:
                    json.loads(m.group(1))
                    return m.group(1)
                except Exception:
                    pass
            return "{}"

        def _filter_from_json(val: Any) -> Any:
            if isinstance(val, (dict, list)):
                return val
            if val is None or isinstance(val, jinja2.Undefined):
                return {}
            clean = _filter_clean_json(val)
            try:
                return json.loads(clean)
            except Exception:
                return {}

        def _filter_tojson(val: Any, indent: Optional[int] = None) -> str:
            if isinstance(val, jinja2.Undefined) or val is None:
                return "null"

            def _json_default(obj: Any) -> Any:
                if isinstance(obj, jinja2.Undefined):
                    return None
                if isinstance(obj, dict):
                    return dict(obj)
                return str(obj)

            return json.dumps(val, indent=indent, default=_json_default)

        def _filter_regex_replace(val: Any, pattern: str, repl: str = "") -> str:
            if isinstance(val, jinja2.Undefined) or val is None:
                return ""
            try:
                return re.sub(str(pattern), str(repl), str(val))
            except Exception:
                return str(val)

        def _filter_split(val: Any, sep: str = " ", idx: Any = None) -> Any:
            parts = str(val or "").split(sep)
            if idx is not None:
                try:
                    return parts[int(idx)]
                except (IndexError, ValueError):
                    return ""
            return parts

        def _filter_slice(val: Any, start: int = 0, end: Optional[int] = None) -> str:
            s = str(val or "")
            start_i = int(start) if start is not None else 0
            end_i = int(end) if end is not None else None
            return s[start_i:end_i]

        def _filter_left(val: Any, n: int = 1) -> str:
            return str(val or "")[: int(n)]

        def _filter_right(val: Any, n: int = 1) -> str:
            count = int(n)
            return str(val or "")[-count:] if count > 0 else ""

        def _filter_trim(val: Any, chars: Optional[str] = None) -> str:
            return str(val or "").strip(chars)

        def _filter_regex_search(val: Any, pattern: str, group: Any = 1) -> str:
            if isinstance(val, jinja2.Undefined) or val is None:
                return ""
            try:
                m = re.search(str(pattern), str(val))
                if not m:
                    return ""
                grp = int(group) if isinstance(group, int) or (isinstance(group, str) and group.isdigit()) else group
                return str(m.group(grp) or "")
            except Exception:
                return ""

        def _filter_regex_all(val: Any, pattern: str) -> list[Any]:
            return re.findall(pattern, str(val or ""))

        def _filter_coalesce(*args: Any) -> Any:
            for a in args:
                if a is not None and a != "":
                    return a
            return ""

        helpers = {
            "split": _filter_split,
            "slice": _filter_slice,
            "left": _filter_left,
            "right": _filter_right,
            "trim": _filter_trim,
            "strip": _filter_trim,
            "regex_search": _filter_regex_search,
            "regex_replace": _filter_regex_replace,
            "regex_all": _filter_regex_all,
            "coalesce": _filter_coalesce,
            "clean_json": _filter_clean_json,
            "extract_json": _filter_clean_json,
            "current_epoch": _EpochHelper(),
            "time": time.time,
            "bool": bool,
            "int": int,
            "float": float,
            "str": str,
            "len": len,
            "list": list,
            "dict": dict,
            "min": min,
            "max": max,
            "abs": abs,
        }
        env.filters["from_json"] = _filter_from_json
        env.filters["json_decode"] = _filter_from_json
        env.filters["clean_json"] = _filter_clean_json
        env.filters["extract_json"] = _filter_clean_json
        env.filters["tojson"] = _filter_tojson
        env.filters.update(helpers)
        env.globals.update(helpers)
        return env

    def _interpolate_string(self, text: str, context: dict[str, Any]) -> Any:
        """
        Interpolates template strings using ImmutableSandboxedEnvironment (never unsandboxed Jinja2).
        """
        if not isinstance(text, str):
            return text

        # If text is purely a single variable reference, return raw resolved object
        full_match = re.fullmatch(r"(?:\$\{|\{\{\s*)([a-zA-Z0-9_\.\[\]]+)(?:\}|\s*\}\})", text.strip())
        if full_match:
            resolved = self._resolve_var_path(full_match.group(1), context)
            if resolved != "":
                return resolved

        # Normalize legacy '| default: val' into valid Jinja2 '| default("val")'
        if "| default:" in text or "|default:" in text:
            def _fix_default(m: re.Match) -> str:
                var = m.group(1).strip()
                default_val = m.group(2).strip().strip("'\"")
                return f"{{{{ {var} | default({json.dumps(default_val)}) }}}}"
            text = re.sub(r"\{\{\s*([a-zA-Z0-9_\.]+)\s*\|\s*default\s*:\s*([^}]+?)\s*\}\}", _fix_default, text)

        # Normalize ${var} syntax into standard Jinja {{ var }}, preserving hypervisor runtime tokens
        if "${" in text:
            text = re.sub(
                r"\$\{\s*(?!(?:FLOCK_HOST_ROOT|FLOCK_IPC_DIR|FLOCK_INSTANCE|FLOCK_GAMESERVER_DIR|FLOCK_HF_CACHE_DIR|ROOT|IPC_DIR|INSTANCE)\s*\})([a-zA-Z0-9_\.\[\]]+)\s*\}",
                r"{{ \1 }}",
                text,
            )

        try:
            use_native = (
                text.strip().startswith("{{")
                and text.strip().endswith("}}")
                and text.count("{{") == 1
                and "{%" not in text
            )
            env = self._build_sandboxed_jinja_env(native=use_native)
            render_context = dict(context)
            if "steps" in render_context and isinstance(render_context["steps"], dict):
                steps_obj = dict(render_context["steps"])
                for s_id, s_val in list(steps_obj.items()):
                    if isinstance(s_val, dict):
                        parent = dict(s_val)
                        out_v = parent.get("output")
                        if isinstance(out_v, list):
                            for idx, item in enumerate(out_v):
                                parent[idx] = item
                                parent[str(idx)] = item
                        elif isinstance(out_v, str):
                            parent["output"] = StepStringOutput(out_v, parent)
                        elif "output" not in parent:
                            parent["output"] = parent
                        steps_obj[s_id] = parent
                render_context["steps"] = steps_obj
                if "step" not in render_context:
                    render_context["step"] = steps_obj
            elif "step" in render_context and "steps" not in render_context:
                render_context["steps"] = render_context["step"]

            if "run" in render_context and isinstance(render_context["run"], dict):
                if "context" in render_context["run"] and "context" not in render_context:
                    render_context["context"] = render_context["run"]["context"]

            tmpl = env.from_string(text)
            res = tmpl.render(**render_context)
            if isinstance(res, jinja2.Undefined):
                return ""
            return res
        except _JinjaSecurityError as sec_err:
            logger.error("Jinja2 sandbox violation in '%s': %s", text, sec_err)
            raise SecurityCapabilityError(f"Template sandbox violation: {sec_err}") from sec_err
        except (jinja2.TemplateSyntaxError, jinja2.UndefinedError) as syntax_or_undef_err:
            logger.error("Jinja template error in '%s': %s (%s)", text, syntax_or_undef_err, type(syntax_or_undef_err).__name__)
        except Exception as jinja_err:
            logger.warning("Jinja interpolation failure in '%s': %s", text, jinja_err)

        # If string is purely a single reference, preserve original object type
        full_match = re.fullmatch(r"(?:\$\{|\{\{)\s*([a-zA-Z0-9_\.]+)\s*(?:\}|\}\})", text.strip())
        if full_match:
            return self._resolve_var_path(full_match.group(1), context)

        if "{%" in text:
            def if_repl(m: re.Match) -> str:
                cond_var = m.group(1).strip()
                inner = m.group(2)
                val = self._resolve_var_path(cond_var, context)
                return inner if val else ""

            text = re.sub(r"\{%\s*if\s+([a-zA-Z0-9_\.]+)\s*%\}(.*?)\{%\s*endif\s*%\}", if_repl, text, flags=re.DOTALL)

        pattern = (
            r"\$\{\s*(?!(?:FLOCK_HOST_ROOT|FLOCK_IPC_DIR|FLOCK_INSTANCE|FLOCK_GAMESERVER_DIR|FLOCK_HF_CACHE_DIR|ROOT|IPC_DIR|INSTANCE)\s*\})([a-zA-Z0-9_\.]+)\s*\}"
            r"|\{\{\s*([a-zA-Z0-9_\.]+)\s*\}\}"
        )

        def repl(m: re.Match) -> str:
            v = m.group(1) or m.group(2)
            val = self._resolve_var_path(v, context)
            return str(val) if val is not None else ""

        return re.sub(pattern, repl, text)

    def _interpolate_value(self, val: Any, context: dict[str, Any]) -> Any:
        """Recursively interpolates strings inside dictionaries, lists, or primitives."""
        if isinstance(val, dict):
            return {str(self._interpolate_value(k, context)): self._interpolate_value(v, context) for k, v in val.items()}
        elif isinstance(val, list):
            return [self._interpolate_value(x, context) for x in val]
        elif isinstance(val, str):
            res = self._interpolate_string(val, context)
            if isinstance(res, str) and (
                res in ("[]", "{}")
                or res.startswith(("{'", "['", '{"', '["'))
            ):
                try:
                    import ast
                    return ast.literal_eval(res)
                except Exception:
                    try:
                        return json.loads(res)
                    except Exception:
                        pass
            return res
        return val

    def _evaluate_condition(self, expr: str, context: dict[str, Any]) -> bool:
        """
        Safely evaluates boolean condition expressions:
        - Jinja2 templates evaluate exclusively inside ImmutableSandboxedEnvironment (never re-parsed as Python AST).
        - Plain expressions normalize ${var.path} references to AST names and reject `_` attributes and arbitrary calls.
        """
        if not expr:
            return True

        expr_str = str(expr)
        if "{{" in expr_str or "{%" in expr_str or ("|" in expr_str and "||" not in expr_str):
            if "{{" not in expr_str and ("|" in expr_str or "default(" in expr_str):
                expr_to_eval = f"{{{{ {expr_str} }}}}"
            else:
                expr_to_eval = expr_str
            resolved_jinja = self._interpolate_string(expr_to_eval, context)
            if isinstance(resolved_jinja, bool):
                return resolved_jinja
            if isinstance(resolved_jinja, (int, float)):
                return bool(resolved_jinja)
            if isinstance(resolved_jinja, str):
                low = resolved_jinja.strip().lower()
                if low in ("true", "1"):
                    return True
                if low in ("false", "0", ""):
                    return False
                return bool(low)
            return bool(resolved_jinja)

        # Safely map ${path.to.var} into AST attribute/name lookup without interpolating untrusted text into AST code
        clean = re.sub(r"\$\{\s*([a-zA-Z0-9_\.\[\]]+)\s*\}", r"\1", expr_str).strip()
        if clean.lower() in ("true", "1"):
            return True
        if clean.lower() in ("false", "0", ""):
            return False

        try:
            tree = ast.parse(clean, mode="eval")

            SAFE_BUILTINS = {"bool": bool, "len": len, "str": str, "int": int, "float": float}

            def _resolve_target(node: ast.AST) -> Any:
                if isinstance(node, ast.Name):
                    if node.id == "True":
                        return True
                    elif node.id == "False":
                        return False
                    elif node.id == "None":
                        return None
                    if node.id in SAFE_BUILTINS:
                        return SAFE_BUILTINS[node.id]
                    return context.get(node.id)
                elif isinstance(node, ast.Attribute):
                    if node.attr.startswith("_"):
                        raise SecurityCapabilityError(
                            f"Forbidden underscore attribute '{node.attr}' in condition expression."
                        )
                    val = _resolve_target(node.value)
                    if isinstance(val, dict):
                        return val.get(node.attr)
                    return getattr(val, node.attr, None)
                elif isinstance(node, ast.Subscript):
                    val = _resolve_target(node.value)
                    key = _resolve_target(node.slice)
                    if isinstance(key, str) and key.startswith("__"):
                        raise SecurityCapabilityError(
                            f"Forbidden dunder subscript key '{key}' in condition expression."
                        )
                    if isinstance(val, (dict, list)) and key is not None:
                        try:
                            return val[key]
                        except Exception:
                            return None
                    return None
                elif isinstance(node, ast.Constant):
                    return node.value
                return _eval_node(node)

            def _coerce_bool(val: Any) -> Any:
                if isinstance(val, str):
                    if val.lower() in ("true", "1"):
                        return True
                    elif val.lower() in ("false", "0", ""):
                        return False
                return val

            def _compare_eq(l: Any, r: Any) -> bool:
                if l == r:
                    return True
                cl, cr = _coerce_bool(l), _coerce_bool(r)
                if isinstance(cl, bool) and isinstance(cr, bool):
                    return cl == cr
                return False

            def _eval_node(node: ast.AST) -> Any:
                if isinstance(node, ast.Expression):
                    return _eval_node(node.body)
                elif isinstance(node, ast.Constant):
                    return node.value
                elif isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)):
                    return _resolve_target(node)
                elif isinstance(node, ast.Call):
                    if not isinstance(node.func, ast.Name) or node.func.id not in SAFE_BUILTINS:
                        raise SecurityCapabilityError(
                            "Forbidden function call in condition expression: only bool/len/str/int/float are allowed."
                        )
                    func_obj = SAFE_BUILTINS[node.func.id]
                    if _resolve_target(node.func) is not func_obj:
                        raise SecurityCapabilityError("Condition call target identity check failed.")
                    if node.keywords:
                        raise SecurityCapabilityError("Keyword arguments are forbidden in condition calls.")
                    args = [_eval_node(a) for a in node.args]
                    return func_obj(*args)
                elif isinstance(node, ast.Compare):
                    left = _resolve_target(node.left)
                    for op, comp in zip(node.ops, node.comparators):
                        right = _resolve_target(comp)
                        if isinstance(op, ast.Eq) and not _compare_eq(left, right):
                            return False
                        elif isinstance(op, ast.NotEq) and _compare_eq(left, right):
                            return False
                        elif isinstance(op, ast.Lt) and not (left < right):
                            return False
                        elif isinstance(op, ast.LtE) and not (left <= right):
                            return False
                        elif isinstance(op, ast.Gt) and not (left > right):
                            return False
                        elif isinstance(op, ast.GtE) and not (left >= right):
                            return False
                        elif isinstance(op, ast.In) and not (left is not None and right is not None and left in right):
                            return False
                        elif isinstance(op, ast.NotIn) and not (left is not None and right is not None and left not in right):
                            return False
                        left = right
                    return True
                elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                    v = _eval_node(node.operand)
                    cv = _coerce_bool(v)
                    return not bool(cv)
                elif isinstance(node, ast.BoolOp):
                    if isinstance(node.op, ast.And):
                        res = True
                        for v in node.values:
                            res = _eval_node(v)
                            if not res:
                                return res
                        return res
                    elif isinstance(node.op, ast.Or):
                        res = False
                        for v in node.values:
                            res = _eval_node(v)
                            if res:
                                return res
                        return res
                elif isinstance(node, ast.BinOp):
                    left = _resolve_target(node.left)
                    right = _resolve_target(node.right)
                    if isinstance(node.op, ast.Add):
                        return left + right
                    elif isinstance(node.op, ast.Sub):
                        return left - right
                return False

            res = _eval_node(tree)
            return bool(res)
        except SecurityCapabilityError:
            raise
        except Exception:
            return False

    def _execute_transform_operations(self, ops: list[dict[str, Any]], context: dict[str, Any]) -> Any:
        """Executes declarative transform operations sequentially with pipeline rule chaining."""
        curr: Any = None
        pipeline_results: dict[str, Any] = {}
        eval_scope = copy.deepcopy(context) if isinstance(context, dict) else {}
        if "pipeline" not in eval_scope:
            eval_scope["pipeline"] = pipeline_results

        for op in ops:
            op_type = (op.get("type") or op.get("op") or "").lower()
            target_key = op.get("key") or op.get("output_key")
            raw_input = op.get("input") if "input" in op else op.get("input_data")

            if raw_input is not None:
                src = self._interpolate_value(raw_input, eval_scope)
            else:
                src = curr

            if op_type == "json_extract":
                path = op.get("path", "")
                val = src
                if isinstance(val, str):
                    cleaned = val.strip().strip("`").strip()
                    if cleaned.lower().startswith("json"):
                        cleaned = cleaned[4:].strip()
                    try:
                        val = json.loads(cleaned)
                    except Exception:
                        pass
                if path:
                    curr = self._resolve_var_path(path, val if isinstance(val, dict) else {"data": val})
                else:
                    curr = val

            elif op_type in ("extract_tool_call", "parse_tool_call"):
                target_str = str(src or "")
                parsed_tc = self._extract_tool_call_detailed(target_str)
                t_name = str(parsed_tc.get("tool_name") or "")
                t_args = parsed_tc.get("tool_arguments") if isinstance(parsed_tc.get("tool_arguments"), dict) else {}
                curr = {
                    "has_tool": bool(parsed_tc.get("has_tool")),
                    "tool_name": t_name,
                    "tool_arguments": t_args,
                    "clean_text": str(parsed_tc.get("clean_text") or ""),
                    "raw_tool_block": str(parsed_tc.get("raw_tool_block") or ""),
                    "malformed": bool(parsed_tc.get("malformed")),
                    "parse_error": str(parsed_tc.get("parse_error") or ""),
                    "extra_tool_calls_count": int(parsed_tc.get("extra_tool_calls_count") or 0),
                }
                eval_scope["tool_name"] = t_name
                eval_scope["tool_arguments"] = t_args
                eval_scope["has_tool"] = curr["has_tool"]
                eval_scope["clean_text"] = curr["clean_text"]
                eval_scope["raw_tool_block"] = curr["raw_tool_block"]
                eval_scope["malformed"] = curr["malformed"]
                eval_scope["parse_error"] = curr["parse_error"]
                eval_scope["extra_tool_calls_count"] = curr["extra_tool_calls_count"]

            elif op_type in ("sanitize_tool_syntax", "strip_tool_syntax", "clean_tool_syntax"):
                target_str = str(src or "")
                clean_text = sanitize_tool_syntax(target_str)
                fallback = op.get("default", op.get("fallback", ""))
                curr = clean_text if clean_text else (self._interpolate_value(fallback, eval_scope) if fallback else "")

            elif op_type in ("regex_replace", "sub"):
                pattern = op.get("pattern", "")
                repl = op.get("replacement", op.get("repl", ""))
                target_str = str(src or "")
                curr = re.sub(pattern, repl, target_str)

            elif op_type in ("replace", "string_replace"):
                old = op.get("old", op.get("from", ""))
                new = op.get("new", op.get("to", ""))
                target_str = str(src or "")
                curr = target_str.replace(old, new)

            elif op_type in ("string_template", "template"):
                tmpl = op.get("template", "")
                curr = self._interpolate_string(tmpl, eval_scope)

            elif op_type == "regex_match":
                pattern = op.get("pattern", "")
                target_str = str(src or "")
                m = re.search(pattern, target_str)
                curr = m.group(1) if (m and m.groups()) else (m.group(0) if m else op.get("default", None))

            elif op_type in ("regex_extract_all", "regex_findall", "regex_all"):
                pattern = op.get("pattern", "")
                target_str = str(src or "")
                curr = re.findall(pattern, target_str)

            elif op_type in ("split", "string_split"):
                delimiter = op.get("delimiter", op.get("sep", " "))
                idx = op.get("index")
                target_str = str(src or "")
                parts = target_str.split(delimiter)
                if idx is not None:
                    try:
                        idx_int = int(idx)
                        curr = parts[idx_int] if (0 <= idx_int < len(parts) or -len(parts) <= idx_int < 0) else op.get("default", "")
                    except (ValueError, TypeError):
                        curr = parts
                else:
                    curr = parts

            elif op_type in ("slice", "substring", "substr"):
                start = op.get("start", op.get("from", 0))
                end = op.get("end", op.get("to", None))
                target_str = str(src or "")
                curr = target_str[int(start):int(end) if end is not None else None]

            elif op_type in ("left", "take_left"):
                count = int(op.get("length", op.get("count", op.get("n", 1))))
                target_str = str(src or "")
                curr = target_str[:count]

            elif op_type in ("right", "take_right"):
                count = int(op.get("length", op.get("count", op.get("n", 1))))
                target_str = str(src or "")
                curr = target_str[-count:] if count > 0 else ""

            elif op_type in ("strip", "trim"):
                chars = op.get("chars")
                curr = str(src or "").strip(chars)

            elif op_type in ("coalesce", "default"):
                values = op.get("values")
                resolved_val = None
                if isinstance(values, list):
                    for v in values:
                        res = self._interpolate_value(v, eval_scope)
                        if res not in (None, ""):
                            resolved_val = res
                            break
                    if resolved_val is None and "default" in op:
                        resolved_val = self._interpolate_value(op.get("default"), eval_scope)
                elif src not in (None, ""):
                    resolved_val = src
                else:
                    resolved_val = self._interpolate_value(op.get("default"), eval_scope)
                curr = resolved_val

            elif op_type in ("uppercase", "to_upper"):
                curr = str(src or "").upper()

            elif op_type in ("lowercase", "to_lower"):
                curr = str(src or "").lower()

            if target_key:
                pipeline_results[target_key] = curr
                eval_scope[target_key] = curr
                eval_scope["pipeline"][target_key] = curr
                if isinstance(curr, dict) and op_type in ("extract_tool_call", "parse_tool_call"):
                    for subk, subv in curr.items():
                        pipeline_results[subk] = subv
                        eval_scope[subk] = subv

        return pipeline_results if pipeline_results else curr

    def _resolve_substrate_socket(self, substrate: str) -> str:
        """Maps substrate slug to its local UDS socket path."""
        ipc_dir = getattr(self, "ipc_dir", "/tmp/flock_ipc")
        if substrate == "database":
            return getattr(self, "db_socket_path", None) or os.path.join(ipc_dir, "database.sock")
        elif substrate == "inference":
            return getattr(self, "inference_socket_path", None) or os.path.join(ipc_dir, "inference.sock")
        elif substrate == "hypervisor":
            return getattr(self, "hypervisor_socket_path", None) or os.path.join(ipc_dir, "hypervisor.sock")
        return os.path.join(ipc_dir, f"{substrate}.sock")

    async def _dispatch_inference_generate(
        self,
        prompt: str,
        model_profile: str,
        sampling_params: Optional[dict[str, Any]] = None,
        *,
        timeout: float = 180.0,
        allow_offline_fallback: bool = False,
        principal: Optional[dict[str, Any]] = None,
        room_id: Optional[str] = None,
        workflow_class_path: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Dispatch inference.generate via named cognitive workpools or direct profiles with token quota governance."""
        if self.state is None and getattr(self, "_state_url", None):
            try:
                from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
                self.state = RedisStateDriver(url=self._state_url)
                if hasattr(self.state, "connect") and asyncio.iscoroutinefunction(self.state.connect):
                    await self.state.connect()
            except Exception as init_err:
                logger.debug("Optional EKV init deferred for inference dispatch: %s", init_err)

        prof_name = str(model_profile or "default").strip() or "default"
        db_sock = self._resolve_substrate_socket("database")
        has_db = (self.db is not None) or (bool(db_sock) and os.path.exists(db_sock))
        quota_cache: dict[str, Any] = {}

        async def _db_exec(query: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
            return await self._execute_database_query(query, params, action="execute")

        async def _preflight(
            *,
            is_cloud: bool,
            backend: str,
            engine_id: str,
            profile_id: str,
            workpool_id: Optional[str],
        ) -> dict[str, Any]:
            if "config" not in quota_cache:
                quota_cache["config"] = await load_quota_runtime_config(self._query_database_all)
            if "resolved" not in quota_cache:
                quota_cache["resolved"] = await resolve_principal_quota(self._query_database_all, principal)
            return await check_quota_preflight(
                self._query_database_all,
                self.state,
                principal,
                is_cloud,
                backend=backend,
                engine_id=engine_id,
                config=quota_cache["config"],
                resolved=quota_cache["resolved"],
            )

        res = await dispatch_via_workpool_or_profile(
            prompt=prompt,
            model_profile=prof_name,
            sampling_params=sampling_params if isinstance(sampling_params, dict) else None,
            db_sock=db_sock,
            inf_sock=self._resolve_substrate_socket("inference"),
            state=self.state,
            timeout=timeout,
            allow_offline_fallback=allow_offline_fallback,
            quota_preflight=_preflight if has_db else None,
            _cloud_caller=generate_cloud,
        )

        if has_db and isinstance(res, dict) and res.get("status") == "ok":
            d = res.get("data") if isinstance(res.get("data"), dict) else {}
            used_backend = str(d.get("backend") or "unknown")
            used_cloud = bool(d.get("is_cloud")) if "is_cloud" in d else is_cloud_backend(used_backend)
            await record_token_usage(
                _db_exec,
                self._query_database_all,
                self.state,
                principal,
                is_cloud=used_cloud,
                backend=used_backend,
                engine_id=str(d.get("engine_used") or d.get("engine_id") or "unknown"),
                profile_id=str(d.get("profile_used") or prof_name),
                workpool_id=d.get("workpool_id"),
                workflow_class_path=workflow_class_path,
                room_id=room_id,
                usage=d.get("usage") if isinstance(d.get("usage"), dict) else None,
                prompt_text=str(prompt or ""),
                completion_text=str(d.get("text") or ""),
                config=quota_cache.get("config"),
            )
        return res

    async def _broadcast_ui_event(self, event_type: str, payload: dict[str, Any]) -> None:
        """
        Dispatches lightweight UI broadcast strictly to room-scoped or admin-global EKV channels:
        - Room events (room_id set, non-approval) publish ONLY to `room:<room_id>:stream`.
        - Approval / global events publish ONLY to `portal:events:broadcast` with `invocation_params` stripped.
        """
        if self.bus and hasattr(self.bus, "publish"):
            try:
                safe_payload = dict(payload) if isinstance(payload, dict) else payload
                if isinstance(safe_payload, dict):
                    safe_payload.pop("invocation_params", None)
                envelope = {
                    "type": event_type,
                    "event_type": event_type,
                    "payload": safe_payload,
                    "timestamp": time.time(),
                }
                if isinstance(safe_payload, dict):
                    for k in ("room_id", "message_id", "content", "metadata", "message"):
                        if k in safe_payload and k not in envelope:
                            envelope[k] = safe_payload[k]
                msg_str = json.dumps(envelope)
                publish_fn = getattr(self.bus, "publish")
                room_id = safe_payload.get("room_id") if isinstance(safe_payload, dict) else None
                is_global_portal_event = (
                    str(event_type or "").startswith("workflow:approval:")
                    or str(event_type or "") in ("APPROVAL_RESOLVED", "SDLC_JOB_UPDATED")
                )
                if room_id and not is_global_portal_event:
                    channels = [f"room:{room_id}:stream"]
                else:
                    channels = ["portal:events:broadcast"]
                for ch in channels:
                    if asyncio.iscoroutinefunction(publish_fn):
                        await publish_fn(ch, msg_str)
                    else:
                        publish_fn(ch, msg_str)
            except Exception as exc:
                logger.debug("Failed publishing to bus: %s", exc)

    async def _handle_message_mutation_broadcast(
        self,
        query: str,
        sql_params: list[Any],
        step_output: Any,
        context: Optional[dict[str, Any]] = None,
    ) -> None:
        """
        Inspects SQL queries executed against the database; if INSERT INTO messages or
        UPDATE messages is detected, dispatches a live ROOM_MESSAGE or MESSAGE_MUTATED event.
        """
        if not query or not isinstance(query, str):
            return

        query_lower = query.strip().lower()
        context = context or {}

        # ── 1. INSERT INTO messages ──
        if "insert into messages" in query_lower:
            try:
                m_cols = re.search(r"insert\s+into\s+messages\s*\(([^)]+)\)", query, re.IGNORECASE)
                m_vals = re.search(r"values\s*\(([^)]+)\)", query, re.IGNORECASE)
                val_map: dict[str, Any] = {}
                if m_cols and m_vals:
                    cols = [c.strip().lower() for c in m_cols.group(1).split(",")]
                    vals = [v.strip() for v in m_vals.group(1).split(",")]
                    for col, val in zip(cols, vals):
                        p_match = re.search(r"\$(\d+)", val)
                        if p_match:
                            pidx = int(p_match.group(1)) - 1
                            if 0 <= pidx < len(sql_params):
                                val_map[col] = sql_params[pidx]
                        else:
                            val_map[col] = val.strip("'\"")
                elif m_cols:
                    cols = [c.strip().lower() for c in m_cols.group(1).split(",")]
                    for idx, col in enumerate(cols):
                        if idx < len(sql_params):
                            val_map[col] = sql_params[idx]

                room_id = val_map.get("room_id")
                if not room_id:
                    room_id = context.get("room_id") or context.get("run", {}).get("context", {}).get("room_id")

                author_id = val_map.get("author_principal_id") or context.get("persona_id")
                role = val_map.get("role", "assistant")
                content = val_map.get("content", "")
                raw_meta = val_map.get("metadata", {})
                if isinstance(raw_meta, str):
                    try:
                        raw_meta = json.loads(raw_meta)
                    except Exception:
                        pass

                msg_id = None
                if isinstance(step_output, list) and step_output and isinstance(step_output[0], dict):
                    msg_id = step_output[0].get("message_id")
                elif isinstance(step_output, dict):
                    msg_id = step_output.get("message_id")

                row = {
                    "message_id": msg_id,
                    "room_id": room_id,
                    "author_principal_id": author_id,
                    "role": role,
                    "content": content,
                    "metadata": raw_meta,
                    "created_at": time.time(),
                }
                if isinstance(step_output, list) and step_output and isinstance(step_output[0], dict):
                    row.update(step_output[0])

                await self._broadcast_ui_event("ROOM_MESSAGE", {
                    "type": "ROOM_MESSAGE",
                    "room_id": room_id,
                    "message": row,
                })
            except Exception as exc:
                logger.debug("Error broadcasting ROOM_MESSAGE: %s", exc)

        # ── 2. UPDATE messages ──
        elif "update messages" in query_lower:
            try:
                content_match = re.search(r"content\s*=\s*\$(\d+)", query, re.IGNORECASE)
                meta_match = re.search(r"metadata\s*=\s*\$(\d+)", query, re.IGNORECASE)
                msg_id_match = re.search(r"message_id\s*=\s*\$(\d+)", query, re.IGNORECASE)
                room_match = re.search(r"room_id\s*=\s*\$(\d+)", query, re.IGNORECASE)

                new_content = sql_params[int(content_match.group(1)) - 1] if content_match and int(content_match.group(1)) <= len(sql_params) else None
                raw_meta = sql_params[int(meta_match.group(1)) - 1] if meta_match and int(meta_match.group(1)) <= len(sql_params) else None
                message_id = sql_params[int(msg_id_match.group(1)) - 1] if msg_id_match and int(msg_id_match.group(1)) <= len(sql_params) else None
                room_id = sql_params[int(room_match.group(1)) - 1] if room_match and int(room_match.group(1)) <= len(sql_params) else None

                if new_content is None and len(sql_params) >= 1:
                    new_content = sql_params[0]
                if raw_meta is None and len(sql_params) >= 2:
                    raw_meta = sql_params[1]
                if message_id is None and len(sql_params) >= 3:
                    message_id = sql_params[2]

                if not room_id:
                    room_id = context.get("room_id") or context.get("run", {}).get("context", {}).get("room_id")

                if not room_id and message_id:
                    db_sock = self._resolve_substrate_socket("database")
                    if os.path.exists(db_sock):
                        try:
                            db_client = UdsClient(db_sock, timeout=3.0)
                            try:
                                r_res = await db_client.call("query", {
                                    "query": "SELECT room_id FROM messages WHERE message_id = $1 LIMIT 1;",
                                    "params": [message_id],
                                })
                                rows = r_res.get("data", r_res) if isinstance(r_res, dict) else r_res
                                if rows and isinstance(rows, list) and isinstance(rows[0], dict):
                                    room_id = rows[0].get("room_id")
                            finally:
                                await db_client.close()
                        except Exception:
                            pass

                if isinstance(raw_meta, str):
                    try:
                        raw_meta = json.loads(raw_meta)
                    except Exception:
                        pass

                await self._broadcast_ui_event("MESSAGE_MUTATED", {
                    "type": "MESSAGE_MUTATED",
                    "room_id": room_id,
                    "message_id": message_id,
                    "content": new_content,
                    "metadata": raw_meta,
                })
            except Exception as exc:
                logger.debug("Error broadcasting MESSAGE_MUTATED: %s", exc)

    # ── Unified CBAC, Principal Resolution & Context Sanitization ───

    def _sanitize_ingress_context(
        self, raw_context: dict[str, Any], origin_surface: str, principal: dict[str, Any]
    ) -> dict[str, Any]:
        """Strips reserved control keys and _-prefixed keys, and binds verified identity fields (Fixes H3)."""
        if not isinstance(raw_context, dict):
            raise InvalidParamsError("Workflow context must be a dictionary")
        cleaned = {
            k: copy.deepcopy(v)
            for k, v in raw_context.items()
            if not str(k).startswith("_") and str(k) not in RESERVED_CONTEXT_KEYS
        }
        if origin_surface in ("edge", "http"):
            cleaned["author_principal_id"] = principal["principal_id"]
            cleaned["sender"] = principal["principal_id"]
            if isinstance(cleaned.get("message"), dict):
                cleaned["message"]["author_principal_id"] = principal["principal_id"]
        return cleaned

    @staticmethod
    def _check_trigger_caps(
        caps: list[str],
        class_path: str,
        canonical_full: str,
        canonical_short: str,
        domain: str,
    ) -> bool:
        if not isinstance(caps, list) or len(caps) == 0:
            return False
        candidates = tuple(dict.fromkeys(c for c in (class_path, canonical_full, canonical_short) if c))
        for cap in caps:
            if not isinstance(cap, str) or not cap:
                continue
            if cap in ("*", "all", "workflow:*", "workflow.*", "dispatch:workflow:trigger", "dispatch:workflow:trigger:*"):
                return True
            pattern = ""
            if cap.startswith("dispatch:workflow:trigger:"):
                pattern = cap.split("dispatch:workflow:trigger:", 1)[1]
            elif cap.startswith("workflow:trigger:"):
                pattern = cap.split("workflow:trigger:", 1)[1]
            elif cap.startswith("workflow."):
                pattern = cap.split("workflow.", 1)[1]
            elif "." in cap and not cap.startswith(("substrate.", "state.", "dispatch:", "hypervisor:", "database:", "ekv:", "fs:")):
                pattern = cap
            if pattern:
                if pattern == "public":
                    if domain == "public":
                        return True
                    continue
                if any(fnmatch.fnmatchcase(cand, pattern) for cand in candidates):
                    return True
        return False

    def _authorize_workflow_trigger(
        self,
        principal: dict[str, Any],
        dag_def: dict[str, Any],
        target_hint: str = "",
        parent_state: Optional[dict[str, Any]] = None,
        _require_tag: Optional[str] = None,
        _disable_intra_domain_delegation: bool = False,
    ) -> None:
        """Enforces target-scoped workflow trigger CBAC using canonical class_path and dot-stem patterns (Fixes R1)."""
        if not isinstance(principal, dict) or not principal.get("principal_id"):
            raise CapabilityDeniedException("Workflow trigger rejected: missing verified principal")
        caps = principal.get("capabilities")
        if not isinstance(caps, list) or len(caps) == 0:
            raise CapabilityDeniedException(
                f"Principal '{principal.get('principal_id')}' has no capabilities"
            )

        domain = str(dag_def.get("domain") or "").strip()
        category = str(dag_def.get("category") or "").strip()
        tag = str(dag_def.get("tag") or "").strip()
        canonical_full = ".".join(p for p in (domain, category, tag) if p)
        canonical_short = ".".join(p for p in (domain, tag) if p)
        class_path = str(dag_def.get("class_path") or "").strip() or canonical_full
        if not domain and "." in class_path:
            domain = class_path.split(".", 1)[0]
        target_tier = self._resolve_workflow_tier(dag_def, class_path)

        if _require_tag:
            raw_tags = dag_def.get("tags")
            if isinstance(raw_tags, str):
                try:
                    raw_tags = json.loads(raw_tags)
                except Exception:
                    raw_tags = []
            tag_set = {str(t).strip() for t in (raw_tags or [])} if isinstance(raw_tags, list) else set()
            if _require_tag not in tag_set:
                raise CapabilityDeniedException(
                    f"[1003] Workflow '{class_path or canonical_full or target_hint}' lacks required tag '{_require_tag}'."
                )

        personal_owner = _extract_personal_workflow_owner(dag_def, class_path)
        caller_pid = str(principal.get("principal_id") or "").strip()
        caller_role = str(principal.get("role_id") or principal.get("role") or "").strip().lower()
        req_default_role = str(dag_def.get("default_role") or "").strip().lower()

        if req_default_role == "admin" and caller_role != "admin" and caller_pid not in ("system", "principal_system"):
            raise CapabilityDeniedException(
                f"[1003] Workflow '{class_path or canonical_full or target_hint}' requires admin role (caller role: '{caller_role or 'unknown'}')."
            )

        if personal_owner and caller_pid not in (personal_owner, "system"):
            raise CapabilityDeniedException(
                "[1003] Personal workflow belongs to another user. Save a copy to your personal workflows to invoke it."
            )

        origin_surface = str(principal.get("origin_surface") or "").strip().lower()
        if dag_def.get("allowed_surfaces") is not None:
            allowed_surfaces = self._normalize_surfaces(dag_def.get("allowed_surfaces"))
            if origin_surface in ("edge", "http") and (not isinstance(parent_state, dict) or _disable_intra_domain_delegation):
                if origin_surface not in allowed_surfaces:
                    raise CapabilityDeniedException(
                        f"Workflow '{class_path or canonical_full or target_hint}' rejects surface '{origin_surface}'. Declared allowed_surfaces: {allowed_surfaces}"
                    )
            if _disable_intra_domain_delegation and caller_role != "admin" and caller_pid not in ("system", "principal_system"):
                if "edge" not in allowed_surfaces and "http" not in allowed_surfaces:
                    raise CapabilityDeniedException(
                        f"[1003] Command dispatch cannot invoke internal-only workflow '{class_path or canonical_full or target_hint}'."
                    )

        # Intra-domain T1 (primitive) delegation: non-user domain workflows may invoke intra-domain primitives
        # while per-step CBAC still runs on every primitive step. Personal (identity.user.*) T2 workflows
        # and explicit command dispatch (_disable_intra_domain_delegation) never inherit implicit delegation.
        parent_cp = (
            str(parent_state.get("class_path") or parent_state.get("workflow_class_path") or "").strip()
            if isinstance(parent_state, dict)
            else ""
        )
        if (
            not _disable_intra_domain_delegation
            and isinstance(parent_state, dict)
            and not self._is_user_namespace(parent_cp)
            and str(parent_state.get("workflow_tier") or "").strip().lower() == "primitive"
            and target_tier == "primitive"
            and not (req_default_role == "admin" and caller_role != "admin")
        ):
            parent_domain = str(parent_state.get("workflow_domain") or "").strip()
            if parent_domain and parent_domain == domain:
                return
            if parent_domain and class_path.startswith("system.data."):
                return
            if parent_domain and class_path in ("system.settings.get", "system.settings.list", "system.settings.set"):
                return
            if parent_domain == "gameserver" and class_path == "room.primitive.append_message":
                if any(
                    c in ("*", "all", "state:write:room:*", "state:write:*", "state.room.write", "state.room.*", "state.*.write", "state.*")
                    for c in caps
                ):
                    return

        if req_default_role == "member" and caller_role in ("guest", "", "unknown") and caller_pid not in ("system", "principal_system"):
            raise CapabilityDeniedException(
                f"[1003] Workflow '{class_path or canonical_full or target_hint}' requires member role (guest access denied)."
            )

        ok = self._check_trigger_caps(caps, class_path, canonical_full, canonical_short, domain)
        if ok and isinstance(principal.get("_caller_capabilities"), list):
            ok = self._check_trigger_caps(
                principal["_caller_capabilities"], class_path, canonical_full, canonical_short, domain
            )
        if ok and isinstance(principal.get("_persona_capabilities"), list):
            ok = self._check_trigger_caps(
                principal["_persona_capabilities"], class_path, canonical_full, canonical_short, domain
            )
        if not ok:
            raise CapabilityDeniedException(
                f"Principal '{principal.get('principal_id')}' (role '{principal.get('role_id')}') "
                f"lacks capability to trigger workflow '{class_path or canonical_full or target_hint}'"
            )

    @staticmethod
    def _is_user_namespace(class_path: Optional[str]) -> bool:
        """True strictly for identity.user / identity.user.* workflows (Tier 2 composite)."""
        cp = str(class_path or "").strip().lower()
        return cp == "identity.user" or cp.startswith("identity.user.")

    @staticmethod
    def _resolve_workflow_tier(dag_def: Optional[dict[str, Any]], class_path: Optional[str]) -> str:
        """Returns 'primitive' strictly when not in identity.user.* and explicitly declared tier='primitive'."""
        if DagEngineDriver._is_user_namespace(class_path):
            return "composite"
        raw_tier = str((dag_def or {}).get("tier") or "").strip().lower()
        return "primitive" if raw_tier == "primitive" else "composite"

    @classmethod
    def _resolve_background_principal(cls, class_path: str, owner_principal_id: str = "") -> Optional[str]:
        """Binds identity.user.<owner>.* background runs strictly to <owner>; never escalates to 'system'."""
        cp = str(class_path or "").strip()
        if cls._is_user_namespace(cp):
            m = _PERSONAL_WORKFLOW_CP_RE.match(cp)
            if not m:
                return None
            cp_owner = m.group(1).strip()
            db_owner = str(owner_principal_id or "").strip()
            if not cp_owner or (db_owner and db_owner != cp_owner):
                return None
            return cp_owner
        return "system"

    @staticmethod
    def _enforce_ekv_domain_ownership(
        op: str,
        key: str,
        workflow_domain: Optional[str],
        batch_items: Any = None,
    ) -> None:
        """
        Enforces EKV domain write-ownership:
        - EKV Reads (get, hget, hgetall, lrange, smembers, exists, keys) are permitted across domains.
        - EKV Writes (set, hset, del, delete, hdel, incr, lpush, rpush, sadd, srem, expire) are strictly
          restricted to keys owned by workflow_domain (identity owns auth:* and identity:*;
          system owns catalog:*, system:*, and security:*; domain X owns X:*).
        """
        op_low = str(op or "").strip().lower()
        if op_low in _EKV_READ_OPS:
            return
        if op_low not in _EKV_WRITE_OPS:
            return

        dom = str(workflow_domain or "").strip().lower()
        if not dom:
            raise CapabilityDeniedException(
                f"EKV Domain Ownership Violation: write op '{op_low}' rejected (missing workflow domain)"
            )

        if dom == "identity":
            allowed_prefixes: tuple[str, ...] = ("identity:", "auth:")
        elif dom == "system":
            allowed_prefixes = ("system:", "catalog:", "security:")
        else:
            allowed_prefixes = (f"{dom}:",)

        keys_to_check: list[str] = []
        if key:
            keys_to_check.append(str(key).strip())
        if op_low == "set" and isinstance(batch_items, list):
            for item in batch_items:
                if isinstance(item, dict):
                    b_k = str(item.get("field") or item.get("key") or "").strip()
                    if b_k:
                        keys_to_check.append(b_k)

        if not keys_to_check:
            raise CapabilityDeniedException(
                f"EKV Domain Ownership Violation: workflow in domain '{dom}' attempted write op '{op_low}' with empty key"
            )

        for k_chk in keys_to_check:
            if not k_chk.startswith(allowed_prefixes):
                raise CapabilityDeniedException(
                    f"EKV Domain Ownership Violation: workflow in domain '{dom}' cannot execute write op '{op_low}' "
                    f"on key '{k_chk}' (allowed prefixes: {allowed_prefixes})"
                )

    @staticmethod
    def _enforce_database_domain_ownership(
        action_name: str,
        workflow_domain: Optional[str],
        step_params: Any = None,
    ) -> None:
        """
        Enforces Database entity domain write-ownership on database.put_entity and database.delete_entity:
        - `system` domain workflows may write across domains.
        - Non-`system` workflows may only write to entities whose target domain (`scope_type`, `domain`,
          or prefix of `scope`) matches `workflow_domain`.
        """
        act_low = str(action_name or "").strip().lower()
        if act_low not in ("put_entity", "delete_entity"):
            return

        dom = str(workflow_domain or "").strip().lower()
        if dom == "system":
            return

        target_dom = ""
        if isinstance(step_params, dict):
            raw_dom = step_params.get("scope_type") or step_params.get("domain")
            if not raw_dom and isinstance(step_params.get("scope"), str):
                scope_val = step_params["scope"].strip()
                if ":" in scope_val:
                    raw_dom = scope_val.split(":", 1)[0]
                elif "." in scope_val:
                    raw_dom = scope_val.split(".", 1)[0]
                else:
                    raw_dom = scope_val
            target_dom = str(raw_dom or "").strip().lower()

        if not dom or not target_dom or target_dom != dom:
            raise CapabilityDeniedException(
                f"[2000] Database Domain Ownership Violation: workflow in domain '{dom or 'unknown'}' "
                f"cannot execute '{act_low}' against domain '{target_dom or 'unknown'}'"
            )

    @staticmethod
    def _enforce_hypervisor_monitor_ownership(
        action_name: str,
        workflow_domain: Optional[str],
        step_params: Any = None,
    ) -> None:
        """
        Enforces strict domain ownership for Hypervisor stream monitors:
        - `system` domain workflows may manage any monitor_id / publish_channel.
        - Non-`system` workflows (domain `D`) calling `start_monitor` or `stop_monitor`
          must scope `monitor_id` to `{D}:*`, and on `start_monitor` must also scope
          `publish_channel` to `{D}:*`.
        """
        act_low = str(action_name or "").strip().lower()
        if act_low not in ("start_monitor", "stop_monitor"):
            return

        dom = str(workflow_domain or "").strip().lower()
        if dom == "system":
            return
        if not dom:
            raise CapabilityDeniedException(
                f"[2000] Hypervisor Monitor Ownership Violation: '{act_low}' rejected (missing workflow domain)"
            )

        prefix = f"{dom}:"
        params = step_params if isinstance(step_params, dict) else {}
        mon_id = str(params.get("monitor_id") or "").strip()
        if not mon_id.startswith(prefix):
            raise CapabilityDeniedException(
                f"[2000] Hypervisor Monitor Ownership Violation: workflow in domain '{dom}' "
                f"cannot execute '{act_low}' on monitor_id '{mon_id}' (must start with '{prefix}')"
            )

        if act_low == "start_monitor":
            pub_ch = str(params.get("publish_channel") or "").strip()
            if not pub_ch.startswith(prefix):
                raise CapabilityDeniedException(
                    f"[2000] Hypervisor Monitor Ownership Violation: workflow in domain '{dom}' "
                    f"cannot publish monitor events to '{pub_ch}' (must start with '{prefix}')"
                )

    @staticmethod
    def _explicit_approvals(appr: Any) -> list[str]:
        if not isinstance(appr, list):
            return []
        return [
            a for a in appr
            if isinstance(a, str)
            and a
            and a not in ("*", "all", "substrate:*", "substrate.*", "dispatch:*", "dispatch.*")
        ]

    @classmethod
    def _is_substrate_rpc_target(
        cls,
        target_substrate: str,
        action_name: str,
        ipc_dir: Optional[str] = None,
    ) -> bool:
        """
        True strictly when `<target_substrate>.<action_name>` addresses a substrate daemon RPC
        (flat single-token action_name on a registered or live substrate prefix) rather than an
        N-segment domain workflow class_path.
        """
        sub = str(target_substrate or "").strip().lower()
        act = str(action_name or "").strip()
        if not sub or not act or "." in act:
            return False
        if sub in _SUBSTRATE_DAEMON_NAMES:
            return True
        if ipc_dir and os.path.exists(os.path.join(ipc_dir, f"{sub}.sock")):
            return True
        return False

    @classmethod
    def _check_caps_for_action(
        cls,
        caps: Any,
        target_substrate: str,
        action_name: str,
        workflow_domain: Optional[str] = None,
        is_direct_tool_call: bool = False,
        step_params: Any = None,
        require_approval_for: Any = None,
        workflow_class_path: Optional[str] = None,
        workflow_tier: Optional[str] = None,
        workflow_is_locked: bool = False,
    ) -> bool:
        base_caps = list(caps) if isinstance(caps, list) else []
        explicit_appr = cls._explicit_approvals(require_approval_for)
        effective_caps = base_caps + [a for a in explicit_appr if a not in base_caps]
        if len(effective_caps) == 0:
            return False

        # Restrict raw `workflow.web_fetch` strictly to governed T1 domain workflows (web / legislation)
        # or explicit substrate.workflow.* grants; broad `workflow.*` agent caps never permit direct invocation.
        if target_substrate == "workflow" and action_name == "web_fetch":
            wf_dom_norm = str(workflow_domain or "").strip().lower()
            if not is_direct_tool_call and wf_dom_norm in ("web", "legislation"):
                return any(
                    isinstance(c, str)
                    and (
                        c in ("*", "all", "substrate:*", "substrate.*", "substrate.workflow.*", "substrate:workflow:*", "workflow.*", "workflow:*", "dispatch:workflow:trigger:*")
                        or c.startswith(("workflow.web.", "workflow.legislation.", "dispatch:workflow:trigger:web.", "dispatch:workflow:trigger:legislation.", "substrate.workflow."))
                    )
                    for c in effective_caps
                )
            return any(
                isinstance(c, str)
                and c in ("*", "all", "substrate:*", "substrate.*", "substrate.workflow.*", "substrate:workflow:*", "substrate.workflow.web_fetch", "substrate:workflow:web_fetch")
                for c in effective_caps
            )

        if target_substrate == "workflow" and action_name == "mint_break_glass_session":
            return False

        if target_substrate == "workflow" and action_name == "revoke_principal_sessions":
            if is_direct_tool_call:
                return False
            wf_cp_norm = str(workflow_class_path or "").strip()
            if wf_cp_norm not in ("identity.oidc.unlink_user", "identity.oidc.revoke_sessions"):
                return False
            return any(
                isinstance(c, str)
                and c in ("*", "all", "substrate:*", "substrate.*", "substrate.workflow.*", "substrate:workflow:*", "workflow.*", "workflow:*", "dispatch:workflow:trigger:*")
                for c in effective_caps
            )

        if target_substrate == "workflow" and action_name in ("oidc_create_invite", "oidc_list_invites", "oidc_revoke_invite"):
            if is_direct_tool_call:
                return False
            expected_wf = {
                "oidc_create_invite": "identity.invite.create",
                "oidc_list_invites": "identity.invite.list",
                "oidc_revoke_invite": "identity.invite.revoke",
            }[action_name]
            if str(workflow_class_path or "").strip() != expected_wf:
                return False
            return any(
                isinstance(c, str)
                and c in ("*", "all", "substrate:*", "substrate.*", "substrate.workflow.*", "substrate:workflow:*", "workflow.*", "workflow:*", "dispatch:workflow:trigger:*")
                for c in effective_caps
            )

        if target_substrate == "workflow" and action_name == "uninstall_package_domain":
            if is_direct_tool_call:
                return False
            if str(workflow_class_path or "").strip() != "system.package.uninstall_domain":
                return False
            return any(
                isinstance(c, str)
                and c in ("*", "all", "substrate:*", "substrate.*", "substrate.workflow.*", "substrate:workflow:*", "workflow.*", "workflow:*", "dispatch:workflow:trigger:*")
                for c in effective_caps
            )

        if target_substrate == "workflow" and action_name in ("license_status", "license_activate", "license_refresh"):
            if is_direct_tool_call:
                return False
            expected_lic_wf = {
                "license_status": "system.license.status",
                "license_activate": "system.license.activate",
                "license_refresh": "system.license.refresh",
            }[action_name]
            if str(workflow_class_path or "").strip() != expected_lic_wf:
                return False
            return any(
                isinstance(c, str)
                and c in ("*", "all", "substrate:*", "substrate.*", "substrate.workflow.*", "substrate:workflow:*", "workflow.*", "workflow:*", "dispatch:workflow:trigger:*")
                for c in effective_caps
            )

        if target_substrate == "workflow" and action_name == "sign_license_lease":
            return (
                (not is_direct_tool_call)
                and (workflow_is_locked is True)
                and str(workflow_tier or "").strip().lower() == "primitive"
                and str(workflow_class_path or "").strip() == "distributor.license.refresh_lease"
            )

        is_db_read = False
        is_db_write = False
        if target_substrate == "database":
            if action_name in ("execute", "execute_returning", "put_entity", "delete_entity"):
                is_db_write = True
            elif action_name in ("query", "query_one", "prepare_sql", "get_entity", "list_entities"):
                q_str = str(step_params.get("query") or "") if isinstance(step_params, dict) else ""
                if _SQL_WRITE_RE.search(_strip_sql_literals_and_comments(q_str)):
                    is_db_write = True
                else:
                    is_db_read = True
            # Locked non-user T1 primitive workflows whose entry already passed _authorize_workflow_trigger
            # may execute their own hardcoded internal database.* steps without granting raw database.*
            # or state.<domain>.write to caller/agent roles (still subject to _enforce_database_domain_ownership).
            wf_cp_norm = str(workflow_class_path or "").strip()
            if (
                not is_direct_tool_call
                and workflow_is_locked is True
                and str(workflow_tier or "").strip().lower() == "primitive"
                and bool(wf_cp_norm)
                and not cls._is_user_namespace(wf_cp_norm)
                and action_name in (
                    "query", "query_one", "prepare_sql", "execute", "execute_returning",
                    "get_entity", "list_entities", "put_entity", "delete_entity", "introspect",
                )
                and any(isinstance(c, str) and c for c in base_caps)
            ):
                return True

        full_dot = f"{target_substrate}.{action_name}"
        full_col = f"{target_substrate}:{action_name}"
        disp_col = f"dispatch:{target_substrate}:{action_name}"
        disp_dot = f"dispatch:{target_substrate}.{action_name}"
        sub_dot = f"substrate.{target_substrate}.{action_name}"
        sub_col = f"substrate:{target_substrate}:{action_name}"

        for cap in effective_caps:
            if not isinstance(cap, str) or not cap:
                continue
            if cap in ("*", "all", "substrate:*", "substrate.*", "dispatch:*", "dispatch.*"):
                return True
            is_workflow_sub = target_substrate == "workflow"
            exact_tokens = [
                f"dispatch:{target_substrate}:*",
                f"dispatch:{target_substrate}.*",
                f"substrate.{target_substrate}.*",
                f"substrate:{target_substrate}:*",
                disp_col,
                disp_dot,
                sub_dot,
                sub_col,
            ]
            if not is_workflow_sub:
                exact_tokens.extend([
                    f"{target_substrate}:*",
                    f"{target_substrate}.*",
                    full_dot,
                    full_col,
                ])
            elif action_name != "*" and cap in (full_dot, full_col):
                return True
            if cap in exact_tokens:
                return True
            if (
                (not is_workflow_sub and (fnmatch.fnmatchcase(full_dot, cap) or fnmatch.fnmatchcase(full_col, cap)))
                or fnmatch.fnmatchcase(disp_col, cap)
                or fnmatch.fnmatchcase(sub_dot, cap)
                or fnmatch.fnmatchcase(sub_col, cap)
            ):
                return True

            if target_substrate == "inference":
                if (cap.startswith("dispatch:inference:") or cap.startswith("substrate.inference.")) and action_name in (
                    "generate", "stream_generate", "embed", "list_models",
                    "resolve_profile", "discover_hardware", "introspect",
                ):
                    return True
            elif target_substrate == "workflow":
                if action_name == "introspect" and (
                    cap in (
                        "workflow:*", "workflow.*", "dispatch:workflow:trigger",
                        "dispatch:workflow:trigger:*", "substrate.workflow.introspect",
                    )
                    or cap.startswith("dispatch:workflow:trigger:")
                    or cap.startswith("workflow:trigger:")
                    or cap.startswith("workflow.")
                ):
                    return True
                if not is_direct_tool_call:
                    wf_dom_norm = str(workflow_domain or "").strip().lower()
                    if action_name == "trigger_run" and (
                        cap in ("workflow:*", "workflow.*", "dispatch:workflow:trigger", "dispatch:workflow:trigger:*")
                        or cap.startswith("dispatch:workflow:trigger:")
                        or cap.startswith("workflow:trigger:")
                        or cap.startswith("workflow.")
                    ):
                        return True
                    if action_name == "http_request" and wf_dom_norm in ("http", "web", "legislation", "news") and (
                        cap in (
                            "workflow:*", "workflow.*", "dispatch:workflow:trigger", "dispatch:workflow:trigger:*",
                            f"workflow.{wf_dom_norm}.*", f"dispatch:workflow:trigger:{wf_dom_norm}.*",
                        )
                        or cap.startswith(f"workflow.{wf_dom_norm}.")
                        or cap.startswith(f"dispatch:workflow:trigger:{wf_dom_norm}.")
                        or cap.startswith("workflow.http.")
                        or cap.startswith("dispatch:workflow:trigger:http.")
                    ):
                        return True
                    if action_name == "inspect_tool_catalog" and wf_dom_norm in ("cognition", "system") and (
                        cap in (
                            "workflow:*", "workflow.*", "dispatch:workflow:trigger", "dispatch:workflow:trigger:*",
                            "substrate.workflow.introspect", "workflow.cognition.*",
                            "workflow.cognition.prompt.simulate", "dispatch:workflow:trigger:cognition.*",
                        )
                        or cap.startswith("workflow.cognition.")
                        or cap.startswith("dispatch:workflow:trigger:cognition.")
                    ):
                        return True
                    if action_name == "validate_workflow" and (
                        workflow_is_locked is True
                        or wf_dom_norm in ("sdlc", "workflow", "system")
                    ) and (
                        cap in (
                            "workflow:*", "workflow.*", "dispatch:workflow:trigger", "dispatch:workflow:trigger:*",
                            "substrate.workflow.introspect", "substrate.workflow.validate_workflow",
                            "workflow.sdlc.*", "dispatch:workflow:trigger:sdlc.*",
                        )
                        or cap.startswith("workflow.sdlc.")
                        or cap.startswith("dispatch:workflow:trigger:sdlc.")
                        or cap.startswith("workflow.workflow.")
                        or cap.startswith("dispatch:workflow:trigger:workflow.")
                    ):
                        return True
            elif target_substrate == "hypervisor":
                if (cap.startswith("hypervisor:read:") or cap.startswith("substrate.hypervisor.read")) and (
                    "get" in action_name or "list" in action_name or action_name == "introspect"
                ):
                    return True
            elif target_substrate == "database":
                if is_db_read:
                    if cap in ("state:read:*", "database:read:*", "state.*.read", "state.*"):
                        return True
                    if not is_direct_tool_call and workflow_domain and cap in (
                        f"state:read:{workflow_domain}:*",
                        f"state:read:{workflow_domain}",
                        f"state.{workflow_domain}.read",
                        f"state.{workflow_domain}.*",
                    ):
                        return True
                if is_db_write:
                    if cap in ("state:write:*", "database:write:*", "state.*.write", "state.*"):
                        return True
                    if not is_direct_tool_call and workflow_domain and cap in (
                        f"state:write:{workflow_domain}:*",
                        f"state:write:{workflow_domain}",
                        f"state.{workflow_domain}.write",
                        f"state.{workflow_domain}.*",
                    ):
                        return True
                if action_name == "introspect" and (
                    cap.startswith("state:read:")
                    or cap.startswith("state:write:")
                    or cap.startswith("state.")
                ):
                    return True
            elif target_substrate in ("ekv", "ephemeral_state"):
                is_ekv_read = action_name in _EKV_READ_OPS
                is_ekv_write = action_name in _EKV_WRITE_OPS
                ekv_key = str(step_params.get("key") or "").strip() if isinstance(step_params, dict) else ""
                if is_ekv_read:
                    if cap in ("state:read:*", "ekv:read:*", "state.*.read", "state.*"):
                        return True
                    if not is_direct_tool_call and ekv_key and cap.startswith("state:read:"):
                        if fnmatch.fnmatchcase(ekv_key, cap[len("state:read:"):]):
                            return True
                    if not is_direct_tool_call and (
                        cap.startswith("state:read:")
                        or cap.startswith("state:write:")
                        or cap.startswith("state.")
                        or cap.startswith("dispatch:workflow:trigger:")
                        or cap.startswith("workflow:trigger:")
                        or cap.startswith("workflow.")
                    ):
                        return True
                if is_ekv_write:
                    if cap in ("state:write:*", "ekv:write:*", "state.*.write", "state.*"):
                        return True
                    if not is_direct_tool_call and ekv_key and cap.startswith("state:write:"):
                        if fnmatch.fnmatchcase(ekv_key, cap[len("state:write:"):]):
                            return True
                    if not is_direct_tool_call and workflow_domain and cap in (
                        f"state:write:{workflow_domain}:*",
                        f"state:write:{workflow_domain}",
                        f"state.{workflow_domain}.write",
                        f"state.{workflow_domain}.*",
                    ):
                        return True
                    if (
                        not is_direct_tool_call
                        and workflow_domain in ("room", "cognition", "agent", "context")
                        and cap in ("state:write:room:*", "state.room.write", "state.room.*")
                    ):
                        return True
            elif target_substrate == "bus":
                if action_name in ("publish", "broadcast", "broadcast_ui"):
                    if cap in ("state:write:*", "state.*.write", "state.*", "bus:*", "bus.*", "bus.publish", "substrate.bus.publish"):
                        return True
                    if not is_direct_tool_call and workflow_domain and cap in (
                        f"state:write:{workflow_domain}:*",
                        f"state:write:{workflow_domain}",
                        f"state.{workflow_domain}.write",
                        f"state.{workflow_domain}.*",
                    ):
                        return True
                    if (
                        not is_direct_tool_call
                        and workflow_domain in ("room", "cognition", "agent", "gameserver")
                        and cap in ("state:write:room:*", "state.room.write", "state.room.*")
                    ):
                        return True
            elif target_substrate == "fs":
                is_fs_read = action_name in ("read", "list", "exists", "search")
                is_fs_write = action_name in ("write", "append", "mkdir", "delete")
                if is_fs_read:
                    if cap in ("state:read:*", "state.*.read", "state.*", "fs:read:*", "fs:*", "fs.*"):
                        return True
                    if not is_direct_tool_call and workflow_domain and cap in (
                        f"state:read:{workflow_domain}:*",
                        f"state.{workflow_domain}.read",
                        f"state.{workflow_domain}.*",
                    ):
                        return True
                if is_fs_write:
                    if cap in ("state:write:*", "state.*.write", "state.*", "fs:write:*", "fs:*", "fs.*"):
                        return True
                    if not is_direct_tool_call and workflow_domain and cap in (
                        f"state:write:{workflow_domain}:*",
                        f"state.{workflow_domain}.write",
                        f"state.{workflow_domain}.*",
                    ):
                        return True

        # Generic N-segment workflow class_path / domain capability matching:
        # - Non-substrate targets (`not _is_substrate_rpc_target`), regardless of segment depth (2, 3, or N+),
        #   authorize cleanly via _check_trigger_caps.
        # - Flat substrate RPC targets (`<substrate>.<action>`) only match non-wildcard scoped workflow caps
        #   so broad `workflow.*` wildcards never unlock raw substrate daemon RPCs.
        if not cls._is_substrate_rpc_target(target_substrate, action_name):
            if cls._check_trigger_caps(effective_caps, full_dot, full_dot, full_dot, target_substrate):
                return True
        else:
            scoped_wf_caps = [
                c for c in effective_caps
                if isinstance(c, str)
                and c not in ("*", "all", "workflow:*", "workflow.*", "dispatch:workflow:trigger", "dispatch:workflow:trigger:*")
            ]
            if scoped_wf_caps and cls._check_trigger_caps(scoped_wf_caps, full_dot, full_dot, full_dot, target_substrate):
                return True

        return False

    def _authorize_action(
        self,
        principal: Optional[dict[str, Any]],
        target_substrate: str,
        action_name: str,
        workflow_domain: Optional[str] = None,
        is_direct_tool_call: bool = False,
        step_params: Any = None,
        workflow_class_path: Optional[str] = None,
        workflow_tier: Optional[str] = None,
        workflow_is_locked: bool = False,
    ) -> None:
        """Single unified CBAC gate for all substrate actions and workflow steps (Fixes R3 & M1)."""
        if not isinstance(principal, dict) or not principal.get("principal_id"):
            raise CapabilityDeniedException(
                f"CBAC Denied: Missing verified principal for '{target_substrate}.{action_name}'"
            )
        caps = principal.get("capabilities")
        appr = principal.get("require_approval_for")
        authorized = self._check_caps_for_action(
            caps,
            target_substrate,
            action_name,
            workflow_domain=workflow_domain,
            is_direct_tool_call=is_direct_tool_call,
            step_params=step_params,
            require_approval_for=appr,
            workflow_class_path=workflow_class_path,
            workflow_tier=workflow_tier,
            workflow_is_locked=workflow_is_locked,
        )
        if authorized and isinstance(principal.get("_caller_capabilities"), list):
            authorized = self._check_caps_for_action(
                principal["_caller_capabilities"],
                target_substrate,
                action_name,
                workflow_domain=workflow_domain,
                is_direct_tool_call=is_direct_tool_call,
                step_params=step_params,
                require_approval_for=principal.get("_caller_require_approval_for"),
                workflow_class_path=workflow_class_path,
                workflow_tier=workflow_tier,
                workflow_is_locked=workflow_is_locked,
            )
        if authorized and isinstance(principal.get("_persona_capabilities"), list):
            authorized = self._check_caps_for_action(
                principal["_persona_capabilities"],
                target_substrate,
                action_name,
                workflow_domain=workflow_domain,
                is_direct_tool_call=is_direct_tool_call,
                step_params=step_params,
                require_approval_for=principal.get("_persona_require_approval_for"),
                workflow_class_path=workflow_class_path,
                workflow_tier=workflow_tier,
                workflow_is_locked=workflow_is_locked,
            )
        if not authorized:
            raise CapabilityDeniedException(
                f"CBAC Denied: Principal '{principal.get('principal_id')}' lacks capability for "
                f"'{target_substrate}.{action_name}' (held: {caps})"
            )

    @staticmethod
    def _intersect_principals(
        caller_principal: dict[str, Any], persona_info: Optional[dict[str, Any]]
    ) -> dict[str, Any]:
        """Intersects caller principal capabilities with persona capabilities and unions require_approval_for (Fixes R5)."""
        if not isinstance(caller_principal, dict) or not caller_principal.get("principal_id"):
            raise CapabilityDeniedException("Cannot intersect principal: caller principal is missing")
        caller_caps = caller_principal.get("capabilities")
        if not isinstance(caller_caps, list) or len(caller_caps) == 0:
            raise CapabilityDeniedException(
                f"Principal '{caller_principal.get('principal_id')}' has no capabilities"
            )
        caller_appr = (
            caller_principal.get("require_approval_for")
            if isinstance(caller_principal.get("require_approval_for"), list)
            else []
        )

        if not isinstance(persona_info, dict) or not persona_info:
            res = copy.deepcopy(caller_principal)
            res["_caller_capabilities"] = list(caller_caps)
            res["_caller_require_approval_for"] = list(caller_appr)
            return res

        persona_caps = persona_info.get("capabilities")
        caller_role = str(caller_principal.get("role_id") or caller_principal.get("role") or "").strip().lower()
        persona_role = str(persona_info.get("role_id") or persona_info.get("role") or "").strip().lower()

        if not isinstance(persona_caps, list) or len(persona_caps) == 0:
            effective_caps: list[str] = []
        elif "*" in caller_caps or "all" in caller_caps:
            effective_caps = list(persona_caps)
        elif "*" in persona_caps or "all" in persona_caps:
            effective_caps = list(caller_caps)
        elif persona_role == "agent" and caller_role in ("admin", "member", "agent"):
            # Authenticated member/admin delegating to an autonomous agent persona:
            # grant the persona's bounded read/discovery capabilities while enforcing
            # the union of caller and persona require_approval_for lists.
            effective_caps = list(dict.fromkeys(list(persona_caps) + list(caller_caps)))
        else:
            effective_caps = []
            for c in caller_caps:
                if any(
                    c == p or fnmatch.fnmatchcase(c, p) or fnmatch.fnmatchcase(p, c)
                    for p in persona_caps
                ):
                    if c not in effective_caps:
                        effective_caps.append(c)
            for p in persona_caps:
                if any(
                    p == c or fnmatch.fnmatchcase(p, c)
                    for c in caller_caps
                ):
                    if p not in effective_caps:
                        effective_caps.append(p)

        persona_appr = (
            persona_info.get("require_approval_for")
            if isinstance(persona_info.get("require_approval_for"), list)
            else []
        )
        merged_appr = list(dict.fromkeys(list(caller_appr) + list(persona_appr)))

        merged = copy.deepcopy(persona_info)
        merged["principal_id"] = caller_principal["principal_id"]
        merged["persona_principal_id"] = persona_info.get("principal_id")
        merged["role_id"] = caller_principal.get("role_id") or caller_principal.get("role")
        merged["origin_surface"] = caller_principal.get("origin_surface")
        merged["hop_surface"] = caller_principal.get("hop_surface")
        merged["parent_run_id"] = caller_principal.get("parent_run_id")
        merged["capabilities"] = effective_caps
        merged["require_approval_for"] = merged_appr
        if persona_role == "agent" and caller_role in ("admin", "member", "agent"):
            merged["_caller_capabilities"] = list(effective_caps)
            merged["_caller_require_approval_for"] = list(merged_appr)
        else:
            merged["_caller_capabilities"] = list(caller_caps)
            merged["_caller_require_approval_for"] = list(caller_appr)
        if isinstance(persona_caps, list):
            merged["_persona_capabilities"] = list(persona_caps)
        merged["_persona_require_approval_for"] = list(persona_appr)
        return merged

    async def _load_principal_from_db(
        self,
        principal_id: str,
        origin_surface: str,
        hop_surface: str,
        parent_run_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Resolves a principal strictly from PostgreSQL catalog_nodes (fail-closed)."""
        pid = str(principal_id or "").strip()
        if not pid:
            raise CapabilityDeniedException("Authentication failed: empty principal_id")
        if pid == "system":
            return {
                "principal_id": "system",
                "display_name": "FlockV System",
                "type": "system",
                "role": "admin",
                "role_id": "admin",
                "capabilities": ["*"],
                "require_approval_for": [],
                "metadata": {},
                "npub": "",
                "origin_surface": origin_surface,
                "hop_surface": hop_surface,
                "parent_run_id": parent_run_id,
            }
        if self.state and hasattr(self.state, "hget"):
            try:
                mapped_pid = await self.state.hget("auth:platform_to_user", pid)
                if mapped_pid:
                    pid = str(mapped_pid).strip()
            except Exception:
                pass
        if pid == "system":
            return {
                "principal_id": "system",
                "display_name": "FlockV System",
                "type": "system",
                "role": "admin",
                "role_id": "admin",
                "capabilities": ["*"],
                "require_approval_for": [],
                "metadata": {},
                "npub": "",
                "origin_surface": origin_surface,
                "hop_surface": hop_surface,
                "parent_run_id": parent_run_id,
            }

        row: Optional[dict[str, Any]] = None
        try:
            row = await self._query_database(
                "SELECT i.node_id AS principal_id, i.title AS display_name, i.kind AS type, "
                "i.data->>'role' AS role_id, r.data->'capabilities' AS capabilities, "
                "r.data->'require_approval_for' AS require_approval_for, i.data AS metadata "
                "FROM catalog_nodes i "
                "JOIN catalog_nodes r ON r.kind = 'role' AND r.node_id = i.data->>'role' "
                "WHERE i.kind IN ('persona', 'user') "
                "  AND i.enabled IS NOT FALSE "
                "  AND (i.node_id = $1 OR lower(i.node_id) = lower($1) OR i.class_path = $1) "
                "LIMIT 1;",
                [pid],
            )
            if isinstance(row, dict) and row.get("type") == "persona":
                eff_p = await self._query_database(
                    "SELECT public.fn_resolve_effective_persona($1::text) AS eff;",
                    [row.get("principal_id") or pid],
                )
                eff_data = eff_p.get("eff") if isinstance(eff_p, dict) else None
                if isinstance(eff_data, str):
                    try:
                        eff_data = json.loads(eff_data)
                    except Exception:
                        eff_data = None
                if isinstance(eff_data, dict) and eff_data.get("found"):
                    if eff_data.get("enabled") is False:
                        raise CapabilityDeniedException(
                            f"Persona '{row.get('principal_id') or pid}' is disabled in active operating mode"
                        )
                    if isinstance(eff_data.get("data"), dict):
                        row["metadata"] = eff_data["data"]
            if not row and pid.lower() == "guest":
                row = await self._query_database(
                    "SELECT i.node_id AS principal_id, i.title AS display_name, i.kind AS type, "
                    "i.data->>'role' AS role_id, r.data->'capabilities' AS capabilities, "
                    "r.data->'require_approval_for' AS require_approval_for, i.data AS metadata "
                    "FROM catalog_nodes i "
                    "JOIN catalog_nodes r ON r.kind = 'role' AND r.node_id = i.data->>'role' "
                    "WHERE i.kind IN ('persona', 'user') AND i.data->>'role' = 'guest' "
                    "LIMIT 1;",
                    [],
                )
        except CapabilityDeniedException:
            raise
        except Exception as exc:
            logger.warning("Principal lookup error for '%s': %s", pid, exc)
            row = None

        if (not row or not isinstance(row, dict) or not row.get("role_id")) and origin_surface in ("cron", "boot", "uds", "bus", "workflow"):
            return {
                "principal_id": "system",
                "display_name": "FlockV System",
                "type": "system",
                "role": "admin",
                "role_id": "admin",
                "capabilities": ["*"],
                "require_approval_for": [],
                "metadata": {},
                "npub": "",
                "origin_surface": origin_surface,
                "hop_surface": hop_surface,
                "parent_run_id": parent_run_id,
            }

        if not row or not isinstance(row, dict):
            raise CapabilityDeniedException(f"Principal '{pid}' does not exist or has no assigned role.")

        role_id = str(row.get("role_id") or "").strip()
        if not role_id or role_id == "banned":
            raise CapabilityDeniedException(f"Access denied for principal '{pid}' (role '{role_id}').")

        raw_caps = row.get("capabilities")
        caps = json.loads(raw_caps) if isinstance(raw_caps, str) else (raw_caps if isinstance(raw_caps, list) else [])
        if not isinstance(caps, list) or len(caps) == 0:
            raise CapabilityDeniedException(f"Principal '{pid}' (role '{role_id}') has no capabilities.")

        raw_appr = row.get("require_approval_for")
        appr = json.loads(raw_appr) if isinstance(raw_appr, str) else (raw_appr if isinstance(raw_appr, list) else [])
        raw_meta = row.get("metadata")
        meta = json.loads(raw_meta) if isinstance(raw_meta, str) else (raw_meta if isinstance(raw_meta, dict) else {})

        return {
            "principal_id": str(row.get("principal_id") or pid),
            "display_name": str(row.get("display_name") or pid),
            "type": str(row.get("type") or "user"),
            "role_id": role_id,
            "capabilities": caps,
            "require_approval_for": appr,
            "metadata": meta,
            "npub": str(meta.get("npub") or ""),
            "origin_surface": origin_surface,
            "hop_surface": hop_surface,
            "parent_run_id": parent_run_id,
        }

    async def _get_substrate_valid_actions(self, target_substrate: str) -> list[str]:
        """Returns sorted list of valid actions for a substrate from EKV cache, catalog_nodes, or live introspect."""
        sub = str(target_substrate or "").strip()
        if not sub:
            return []
        excluded = {
            "connect", "close", "ensure_worker", "transaction", "acquire", "prewarm",
            "run", "start", "stop", "shutdown", "initialize", "cleanup",
            "start_background_tasks", "stop_background_tasks",
        }
        actions_set: set[str] = set()

        def _collect_actions(raw_acts: Any) -> None:
            if isinstance(raw_acts, str) and raw_acts.strip().startswith(("{", "[")):
                try:
                    raw_acts = json.loads(raw_acts)
                except Exception:
                    raw_acts = None
            if isinstance(raw_acts, dict):
                actions_set.update(str(k).strip() for k in raw_acts.keys() if str(k).strip())
            elif isinstance(raw_acts, list):
                actions_set.update(str(k).strip() for k in raw_acts if str(k).strip())

        if self.state is not None and hasattr(self.state, "get"):
            try:
                raw_cat = await self.state.get(f"catalog:substrate:{sub}")
                if raw_cat:
                    cat_data = json.loads(raw_cat) if isinstance(raw_cat, str) else raw_cat
                    if isinstance(cat_data, dict):
                        _collect_actions(cat_data.get("actions"))
            except Exception:
                pass

        if not actions_set:
            try:
                db_row = await self._query_database(
                    "SELECT data->'actions' AS actions FROM catalog_nodes "
                    "WHERE kind = 'substrate' "
                    "  AND (class_path = 'substrate.' || $1::text OR data->>'substrate' = $1::text "
                    "       OR domain = $1::text OR node_id = 'sub_' || $1::text) "
                    "LIMIT 1;",
                    [sub],
                )
                if isinstance(db_row, dict):
                    _collect_actions(db_row.get("actions"))
            except Exception:
                pass

        manifest = self._load_substrate_manifest(sub)
        if isinstance(manifest, dict):
            _collect_actions(manifest.get("actions"))

        sock_path = self._resolve_substrate_socket(sub)
        if not actions_set and os.path.exists(sock_path):
            client = UdsClient(sock_path, timeout=3.0)
            try:
                intro = await client.call("introspect")
                if isinstance(intro, dict):
                    _collect_actions(intro.get("actions"))
                    if isinstance(intro.get("data"), dict):
                        _collect_actions(intro["data"].get("actions"))
            except Exception:
                pass
            finally:
                await client.close()

        if sub == "workflow" and not actions_set:
            for attr_name in dir(self):
                if attr_name.startswith("_") or attr_name in excluded:
                    continue
                try:
                    if callable(getattr(self, attr_name)):
                        actions_set.add(attr_name)
                except Exception:
                    pass

        if actions_set:
            actions_set.add("introspect")
        return sorted(a for a in actions_set if a not in excluded)

    @staticmethod
    def _build_approval_preview(tool_name: str, tool_args: Any) -> str:
        """Build a concise, secret-redacted, bounded HITL approval preview string."""
        args = (
            tool_args.get("context")
            if isinstance(tool_args, dict) and isinstance(tool_args.get("context"), dict)
            else (tool_args if isinstance(tool_args, dict) else {})
        )
        t_name = str(tool_name or "").strip()

        def _clip(text: str, limit: int = 220) -> str:
            clean = " ".join(str(text or "").split())
            return clean if len(clean) <= limit else (clean[: limit - 3] + "...")

        if t_name == "room.artifact.create":
            cls_cp = str(args.get("class_path") or "artifact").strip()
            art_name = str(args.get("name") or "untitled").strip()
            rid = str(args.get("room_id") or args.get("owner_id") or "").strip()
            loc = f" in {rid}" if rid else ""
            if cls_cp == "system.table":
                n_rows = len(args["rows"]) if isinstance(args.get("rows"), list) else 0
                return _clip(f"Create {cls_cp} '{art_name}'{loc} ({n_rows} rows)")
            n_chars = len(args["content"]) if isinstance(args.get("content"), str) else 0
            return _clip(f"Create {cls_cp} '{art_name}'{loc} ({n_chars} chars)")

        if t_name == "room.artifact.table_update":
            op = str(args.get("operation") or "update").strip()
            aid = str(args.get("artifact_id") or "").strip()
            rid = str(args.get("room_id") or "").strip()
            loc = f" in {rid}" if rid else ""
            payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
            if op == "append_rows" and isinstance(payload.get("rows"), list):
                detail = f"({len(payload['rows'])} rows)"
            elif op == "patch_cells" and isinstance(payload.get("patches"), list):
                detail = f"({len(payload['patches'])} patches)"
            elif op == "update_row" and payload.get("row_index") is not None:
                detail = f"(row {payload.get('row_index')})"
            else:
                detail = ""
            return _clip(f"{op} on {aid}{loc} {detail}".strip())

        if t_name == "room.artifact.doc_update":
            op = str(args.get("operation") or "update").strip()
            aid = str(args.get("artifact_id") or "").strip()
            rid = str(args.get("room_id") or "").strip()
            loc = f" in {rid}" if rid else ""
            heading = str(args.get("heading") or "").strip()
            n_chars = len(args["content"]) if isinstance(args.get("content"), str) else 0
            detail = f"(\"{heading}\", {n_chars} chars)" if heading else f"({n_chars} chars)"
            return _clip(f"{op} on {aid}{loc} {detail}")

        sensitive_markers = (
            "password", "passwd", "secret", "token", "api_key", "apikey",
            "private_key", "privkey", "nsec", "authorization", "cookie",
            "credential", "passphrase", "pin",
        )
        blob_keys = {"content", "rows", "data_uri", "base64", "body", "raw_text"}
        parts: list[str] = []
        for k, v in args.items():
            k_str = str(k or "").strip()
            k_low = k_str.lower()
            if not k_str or any(m in k_low for m in sensitive_markers):
                continue
            if k_low in blob_keys:
                if isinstance(v, str):
                    parts.append(f"{k_str}=<{len(v)} chars>")
                elif isinstance(v, list):
                    parts.append(f"{k_str}=<{len(v)} items>")
                continue
            if isinstance(v, (str, int, float, bool)) and v is not None:
                v_str = str(v).strip()
                if len(v_str) > 60:
                    v_str = v_str[:57] + "..."
                parts.append(f"{k_str}={v_str}")
            if len(parts) >= 4:
                break
        return _clip(", ".join(parts))

    async def _execute_substrate_tool(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        principal_info: dict[str, Any],
        run_id: str = "headless",
        step_id: str = "cognitive_turn",
    ) -> dict[str, Any]:
        parts = tool_name.split(".", 1)
        if len(parts) != 2:
            return {"error": f"Invalid tool format '{tool_name}'. Expected 'substrate.action' or workflow class_path"}
        target_substrate, action_name = parts[0], parts[1]

        # 0. Check substrate action existence ONLY when targeting a substrate daemon RPC (not N-segment workflows)
        is_sub_rpc = self._is_substrate_rpc_target(target_substrate, action_name, self.ipc_dir)
        if is_sub_rpc:
            valid_actions = await self._get_substrate_valid_actions(target_substrate)
            if valid_actions and action_name not in valid_actions:
                return {
                    "status": "error",
                    "error": f"Action '{action_name}' does not exist on substrate '{target_substrate}'.",
                    "available_actions": valid_actions,
                }

        # Intersect with run_state["principal"] if available so tools never exceed caller authority (Fixes R5)
        active_st = self._active_runs.get(run_id, {})
        run_principal = active_st.get("principal") if isinstance(active_st, dict) else None
        if isinstance(run_principal, dict) and run_principal.get("principal_id"):
            if principal_info and principal_info is not run_principal and "_caller_capabilities" not in principal_info:
                effective_principal = self._intersect_principals(run_principal, principal_info)
            else:
                effective_principal = principal_info if isinstance(principal_info, dict) and principal_info else run_principal
        else:
            effective_principal = principal_info if isinstance(principal_info, dict) else {}

        # 1. Enforce unified CBAC check FIRST before approval ticket creation or subworkflow fallback (Fixes R3, M1, C3)
        self._authorize_action(
            effective_principal,
            target_substrate,
            action_name,
            workflow_domain=None,
            is_direct_tool_call=True,
            step_params=tool_args,
        )

        now_ts = time.time()
        canonical_args = json.dumps(tool_args, sort_keys=True, separators=(",", ":"))
        unique_sig_base = f"{run_id}:{tool_name}:{canonical_args}"
        param_hash = hashlib.sha256(unique_sig_base.encode("utf-8")).hexdigest()

        req_approval: list[str] = []
        for p_obj in (effective_principal, run_principal):
            if isinstance(p_obj, dict) and isinstance(p_obj.get("require_approval_for"), list):
                for item in p_obj["require_approval_for"]:
                    if isinstance(item, str) and item not in req_approval:
                        req_approval.append(item)

        is_approval_required = any(
            g in (
                "*", "all",
                f"{target_substrate}.*", f"{target_substrate}:*",
                tool_name, f"{target_substrate}:{action_name}", f"substrate.{tool_name}",
            )
            or fnmatch.fnmatchcase(tool_name, g)
            for g in req_approval
        )

        db_sock = self._resolve_substrate_socket("database")
        approved_ticket_id = None

        # 2. Enforce require_approval_for gate SECOND (exact param_hash binding; zero wildcard bypass)
        if is_approval_required:
            has_approved_ticket = False
            approved_ticket_id = None
            approved_hashes: list[str] = []
            if isinstance(active_st, dict):
                for cand in (
                    active_st.get("approved_actions"),
                    (active_st.get("context") or {}).get("approved_actions"),
                    ((active_st.get("context") or {}).get("run") or {}).get("context", {}).get("approved_actions"),
                ):
                    if isinstance(cand, (list, set, tuple)):
                        approved_hashes.extend(str(a) for a in cand if a)

            if os.path.exists(db_sock) and run_id not in ("headless", ""):
                db_client = UdsClient(db_sock, timeout=5.0)
                try:
                    res = await db_client.call("query", {
                        "query": """
                            SELECT approval_id, param_hash, status, resolved_by_principal, executed_at
                            FROM workflow_approvals
                            WHERE (action = $1 OR action = $2)
                              AND run_id = $3
                              AND param_hash = $4
                              AND status = 'approved'
                              AND executed_at IS NULL
                            ORDER BY resolved_at DESC NULLS LAST, created_at DESC LIMIT 1;
                        """,
                        "params": [tool_name, f"substrate.{tool_name}", run_id, param_hash]
                    })
                    rows = res.get("data", []) if isinstance(res, dict) else []
                    if rows:
                        cand_aid = rows[0].get("approval_id")
                        cand_hash = str(rows[0].get("param_hash") or "")
                        if (
                            cand_aid
                            and cand_aid not in self._executed_approval_ids
                            and cand_hash
                            and hmac.compare_digest(cand_hash, param_hash)
                        ):
                            has_approved_ticket = True
                            approved_ticket_id = cand_aid
                            logger.info("Found valid signed approval ticket '%s' for run '%s' tool '%s'", approved_ticket_id, run_id, tool_name)
                except Exception as exc:
                    logger.warning("Error querying workflow_approvals: %s", exc)
                finally:
                    await db_client.close()
            elif any(hmac.compare_digest(h, param_hash) for h in approved_hashes):
                has_approved_ticket = True

            if not has_approved_ticket:
                approval_id = f"appr_{uuid.uuid4().hex[:12]}"
                if os.path.exists(db_sock):
                    db_client = UdsClient(db_sock, timeout=5.0)
                    try:
                        await db_client.call("execute", {
                            "query": """
                                INSERT INTO workflow_approvals (
                                    approval_id, run_id, step_id, requester_principal,
                                    target_role, action, invocation_params, param_hash,
                                    status, created_at
                                ) VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, 'pending', $9)
                                ON CONFLICT (approval_id) DO NOTHING;
                            """,
                            "params": [
                                approval_id, run_id, step_id,
                                effective_principal.get("principal_id"),
                                "admin", tool_name, json.dumps(tool_args),
                                param_hash, now_ts
                            ]
                        })
                        logger.info("Created pending approval ticket '%s' for tool '%s' (hash: %s)", approval_id, tool_name, param_hash[:12])
                    except Exception as exc:
                        logger.warning("Error creating workflow_approval record: %s", exc)
                    finally:
                        await db_client.close()

                # Resolve room_id across active run hierarchy for room stream notification
                target_room_id = None
                persona_pid = effective_principal.get("persona_principal_id") or effective_principal.get("principal_id")
                cur_st = active_st if isinstance(active_st, dict) else None
                visited_runs: set[str] = set()
                while isinstance(cur_st, dict):
                    c_ctx = cur_st.get("context") if isinstance(cur_st.get("context"), dict) else {}
                    r_ctx = (c_ctx.get("run") or {}).get("context") if isinstance(c_ctx.get("run"), dict) else {}
                    target_room_id = (
                        c_ctx.get("room_id")
                        or (r_ctx.get("room_id") if isinstance(r_ctx, dict) else None)
                    )
                    if target_room_id:
                        break
                    p_rid = str((cur_st.get("principal") or {}).get("parent_run_id") or cur_st.get("parent_run_id") or "").strip()
                    if not p_rid or p_rid in visited_runs:
                        break
                    visited_runs.add(p_rid)
                    cur_st = self._active_runs.get(p_rid)

                approval_preview = self._build_approval_preview(tool_name, tool_args)
                approval_payload = {
                    "approval_id": approval_id,
                    "run_id": run_id,
                    "step_id": step_id,
                    "room_id": target_room_id,
                    "action": tool_name,
                    "preview": approval_preview,
                    "requester_principal": effective_principal.get("principal_id"),
                    "persona_principal_id": persona_pid,
                    "target_role": "admin",
                    "param_hash": param_hash,
                    "status": "waiting_approval",
                    "created_at": now_ts,
                }

                if target_room_id and self.bus is not None:
                    try:
                        preview_suffix = f" — {approval_preview}" if approval_preview else ""
                        room_event = {
                            "type": "WORKFLOW_APPROVAL_REQUIRED",
                            "room_id": target_room_id,
                            "data": {
                                "role": "assistant",
                                "author_principal_id": persona_pid,
                                "content": f"⏸️ **Approval Required**: Action `{tool_name}` requires operator approval (ticket `{approval_id}`){preview_suffix}.",
                                "approval_id": approval_id,
                                "run_id": run_id,
                                "action": tool_name,
                                "status": "waiting_approval",
                                "metadata": {
                                    "type": "hitl_gate",
                                    "status": "pending",
                                    "card_id": approval_id,
                                    "approval_id": approval_id,
                                    "run_id": run_id,
                                    "action": tool_name,
                                    "preview": approval_preview,
                                },
                            },
                        }
                        await self.bus.publish(f"room:{target_room_id}:stream", json.dumps(room_event))
                    except Exception as b_exc:
                        logger.warning("Failed publishing approval event to room stream: %s", b_exc)

                await self._broadcast_ui_event("workflow:approval:pending", approval_payload)
                logger.info("Emitted 'workflow:approval:pending' event for ticket %s", approval_id)

                return {
                    "approval_required": True,
                    "approval_id": approval_id,
                    "action": tool_name,
                    "param_hash": param_hash,
                    "status": "waiting_approval",
                    "message": f"Action '{tool_name}' requires operator approval. Approval card '{approval_id}' registered with digest {param_hash[:16]}.",
                }

        # 3. N-segment workflow tool dispatch AFTER CBAC and approval verification (Fixes C3)
        sock_path = self._resolve_substrate_socket(target_substrate)
        if not is_sub_rpc or (not os.path.exists(sock_path) and not (target_substrate == "workflow" and hasattr(self, action_name))):
            matched_wf: Optional[dict[str, Any]] = None
            if os.path.exists(db_sock):
                db_client = UdsClient(db_sock, timeout=5.0)
                try:
                    res = await db_client.call("query", {
                        "query": (
                            "SELECT node_id AS workflow_id, class_path, domain, data->>'tag' AS tag "
                            "FROM catalog_nodes "
                            "WHERE kind = 'workflow' "
                            "  AND (enabled IS NOT FALSE) "
                            "  AND COALESCE((data->>'ai_invokable')::boolean, false) = TRUE "
                            "  AND ("
                            "      class_path = $1::text "
                            "      OR node_id = $1::text "
                            "      OR ($2::text = 'system' AND domain = 'system' AND data->>'tag' = $3::text)"
                            "  ) "
                            "ORDER BY (class_path = $1::text) DESC, (node_id = $1::text) DESC "
                            "LIMIT 1;"
                        ),
                        "params": [tool_name, target_substrate, action_name.split(".")[-1]],
                    })
                    rows = res.get("data", []) if isinstance(res, dict) else []
                    if rows:
                        matched_wf = rows[0]
                except PermissionError:
                    raise
                except Exception as w_exc:
                    logger.debug("Workflow check in tool execution failed: %s", w_exc)
                finally:
                    await db_client.close()

            if matched_wf is not None:
                target_handle = matched_wf.get("class_path") or matched_wf.get("workflow_id")
                wf_context = tool_args.get("context", tool_args)
                if not isinstance(wf_context, dict):
                    wf_context = {"input": tool_args}
                try:
                    wf_res = await self.trigger_run(
                        tag_or_id=target_handle,
                        context=wf_context,
                        caller=f"workflow:{run_id}",
                        _parent_run_id=run_id,
                    )
                except (PermissionError, CapabilityDeniedException, ApprovalRequiredException):
                    raise
                except Exception as wf_exc:
                    err_str = str(wf_exc)
                    err_payload: dict[str, Any] = {
                        "status": "failed",
                        "workflow": target_handle,
                        "error": err_str,
                    }
                    raw_code = getattr(wf_exc, "code", None)
                    if raw_code is None:
                        raw_code = getattr(wf_exc, "error_code", None)
                    if raw_code is None:
                        m_code = re.match(r"^\s*\[(\d{4})\]", err_str)
                        if m_code:
                            raw_code = int(m_code.group(1))
                    if raw_code is not None:
                        try:
                            err_payload["error_code"] = int(raw_code)
                        except (TypeError, ValueError):
                            pass
                    return err_payload
                return {"status": "ok", "workflow": target_handle, "result": wf_res}

            if not is_sub_rpc:
                return {"error": f"Workflow '{tool_name}' not found or disabled"}
            return {"error": f"Target substrate socket '{sock_path}' not found"}

        # Sanitize database parameters if needed
        if target_substrate == "database" or action_name in ("query", "execute", "execute_returning"):
            if isinstance(tool_args, dict):
                query_str = str(tool_args.get("query", ""))
                is_msg_insert = "insert into messages" in query_str.lower()
                for k, v in list(tool_args.items()):
                    val = v
                    if isinstance(val, str) and val.strip().startswith("```"):
                        cleaned = val.strip().strip("`").strip()
                        if cleaned.lower().startswith("json"):
                            cleaned = cleaned[4:].strip()
                        elif cleaned.lower().startswith("sql"):
                            cleaned = cleaned[3:].strip()
                        val = cleaned
                    tool_args[k] = val
                if "params" in tool_args and isinstance(tool_args["params"], list):
                    sanitized_params = []
                    for p in tool_args["params"]:
                        val = p
                        if isinstance(val, str) and val.strip().startswith("```"):
                            cleaned = val.strip().strip("`").strip()
                            if cleaned.lower().startswith("json"):
                                cleaned = cleaned[4:].strip()
                            elif cleaned.lower().startswith("sql"):
                                cleaned = cleaned[3:].strip()
                            val = cleaned
                        if is_msg_insert and isinstance(val, str) and "tool_call" in val:
                            val = sanitize_tool_syntax(val)
                        if isinstance(val, list) and val and isinstance(val[0], (float, int)):
                            sanitized_params.append(str(val))
                        else:
                            sanitized_params.append(val)
                    tool_args["params"] = sanitized_params

        # Dispatch IPC Call
        client = UdsClient(sock_path, timeout=60.0)
        try:
            res = await client.call(action_name, tool_args)

            # Record execution timestamp without overwriting status='approved' (prevents replay while preserving UI audit state)
            if is_approval_required and approved_ticket_id:
                self._executed_approval_ids.add(approved_ticket_id)
                if os.path.exists(db_sock):
                    db_client = UdsClient(db_sock, timeout=5.0)
                    try:
                        await db_client.call("execute", {
                            "query": "UPDATE workflow_approvals SET executed_at = $2 WHERE approval_id = $1 AND status = 'approved';",
                            "params": [approved_ticket_id, time.time()]
                        })
                        logger.info("Recorded execution timestamp on approved ticket '%s'", approved_ticket_id)
                    except Exception as e:
                        logger.warning("Failed recording executed_at on ticket '%s': %s", approved_ticket_id, e)
                    finally:
                        await db_client.close()

            output_val = res.get("data", res) if isinstance(res, dict) else res
            if target_substrate == "database" or action_name in ("execute", "execute_returning", "query"):
                run_state = self._active_runs.get(run_id, {})
                await self._handle_message_mutation_broadcast(
                    str(tool_args.get("query", "")),
                    tool_args.get("params", []),
                    output_val,
                    run_state.get("context", {}) if isinstance(run_state, dict) else {},
                )
            return output_val
        except Exception as exc:
            return {"error": f"Substrate invocation error: {exc}"}
        finally:
            await client.close()

    @staticmethod
    def _normalize_tool_call_obj(candidate: Any) -> Optional[dict[str, Any]]:
        """Validate and normalize a decoded {"tool_call": ...} dictionary."""
        if not isinstance(candidate, dict) or not isinstance(candidate.get("tool_call"), dict):
            return None
        tc = dict(candidate["tool_call"])
        raw_name = tc.get("name") if "name" in tc else tc.get("tool_name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return None
        name = raw_name.strip()
        if "arguments" in tc:
            args = tc["arguments"]
        elif "tool_arguments" in tc:
            args = tc["tool_arguments"]
        else:
            args = {}
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return None
        tc["name"] = name
        tc["tool_name"] = name
        tc["arguments"] = args
        tc["tool_arguments"] = args
        return {"tool_call": tc}

    def _extract_tool_call_detailed(self, text: str) -> dict[str, Any]:
        """
        Extracts the first valid {"tool_call": {"name": ..., "arguments": ...}} payload
        while isolating individual fenced code blocks, counting multi-call blocks, and
        surfacing explicit parse errors on malformed tool_call attempts.
        """
        cleaned_input = strip_think_blocks(text)
        if not cleaned_input or "tool_call" not in cleaned_input:
            return {
                "has_tool": False,
                "tool_data": None,
                "tool_name": "",
                "tool_arguments": {},
                "clean_text": cleaned_input,
                "raw_tool_block": "",
                "malformed": False,
                "parse_error": "",
                "extra_tool_calls_count": 0,
            }

        decoder = json.JSONDecoder()
        valid_fenced: list[tuple[dict[str, Any], str]] = []
        fence_errors: list[str] = []

        fence_re = re.compile(r"```(?:json)?[ \t]*\r?\n?([\s\S]*?)(```|\Z)")
        for fm in fence_re.finditer(cleaned_input):
            inner = fm.group(1)
            closing = fm.group(2)
            if '"tool_call"' not in inner and "tool_call" not in inner:
                continue
            if '"tool_call"' not in inner and not re.search(r"\{\s*['\"]?tool_call", inner):
                continue

            has_closing = closing == "```"
            inner_stripped = inner.strip()
            block_calls: list[dict[str, Any]] = []
            idx = 0
            n = len(inner)
            block_err = ""
            while idx < n:
                while idx < n and inner[idx].isspace():
                    idx += 1
                if idx >= n:
                    break
                if inner[idx] != "{":
                    brace_pos = inner.find("{", idx)
                    if brace_pos == -1:
                        break
                    idx = brace_pos
                try:
                    obj, end_idx = decoder.raw_decode(inner, idx)
                    idx = end_idx
                    norm = self._normalize_tool_call_obj(obj)
                    if norm is not None:
                        block_calls.append(norm)
                    elif isinstance(obj, dict) and "tool_call" in obj and not block_err:
                        block_err = "tool_call must be an object with non-empty string 'name' and object 'arguments'"
                except json.JSONDecodeError as exc:
                    if not block_err:
                        block_err = f"JSON syntax error inside fenced tool_call block: {exc.msg} at char {exc.pos}"
                    break

            if block_calls and has_closing:
                for c in block_calls:
                    valid_fenced.append((c, fm.group(0)))
            elif block_calls and not has_closing and len(block_calls) == 1 and inner_stripped.endswith("}"):
                # Single balanced valid object even if trailing ``` was cut off by stop token
                valid_fenced.append((block_calls[0], fm.group(0)))
            else:
                if not block_err:
                    block_err = "Unclosed or incomplete fenced tool_call block" if not has_closing else "Malformed fenced tool_call JSON"
                fence_errors.append(block_err)

        if valid_fenced:
            first_data, _matched_block = valid_fenced[0]
            tc = first_data["tool_call"]
            return {
                "has_tool": True,
                "tool_data": first_data,
                "tool_name": tc["name"],
                "tool_arguments": tc["arguments"],
                "clean_text": sanitize_tool_syntax(cleaned_input),
                "raw_tool_block": json.dumps(first_data),
                "malformed": False,
                "parse_error": "",
                "extra_tool_calls_count": len(valid_fenced) - 1,
            }

        # Fallback: scan ALL occurrences of "tool_call" outside clean fences
        valid_unfenced: list[dict[str, Any]] = []
        unfenced_errors: list[str] = []
        search_pos = 0
        while True:
            kw_idx = cleaned_input.find('"tool_call"', search_pos)
            if kw_idx == -1:
                break
            search_pos = kw_idx + 11
            start_idx = cleaned_input.rfind("{", 0, kw_idx)
            if start_idx == -1:
                if re.match(r'\s*:', cleaned_input[kw_idx + 11:]):
                    unfenced_errors.append("Missing opening '{' before tool_call")
                continue

            depth = 0
            in_str = False
            esc = False
            end_pos = -1
            for i in range(start_idx, len(cleaned_input)):
                ch = cleaned_input[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            end_pos = i + 1
                            break

            if end_pos == -1:
                unfenced_errors.append("Unbalanced braces in tool_call JSON")
                break

            candidate = cleaned_input[start_idx:end_pos]
            try:
                decoded = json.loads(candidate)
                norm = self._normalize_tool_call_obj(decoded)
                if norm is not None:
                    valid_unfenced.append(norm)
                    search_pos = max(search_pos, end_pos)
                elif isinstance(decoded, dict) and "tool_call" in decoded:
                    unfenced_errors.append("tool_call must have non-empty string 'name' and object 'arguments'")
            except json.JSONDecodeError as exc:
                unfenced_errors.append(f"JSON syntax error in tool_call: {exc.msg} at char {exc.pos}")

        if valid_unfenced:
            first_data = valid_unfenced[0]
            tc = first_data["tool_call"]
            return {
                "has_tool": True,
                "tool_data": first_data,
                "tool_name": tc["name"],
                "tool_arguments": tc["arguments"],
                "clean_text": sanitize_tool_syntax(cleaned_input),
                "raw_tool_block": json.dumps(first_data),
                "malformed": False,
                "parse_error": "",
                "extra_tool_calls_count": len(valid_unfenced) - 1,
            }

        has_syntax_attempt = bool(
            fence_errors
            or unfenced_errors
            or re.search(r'\{\s*"tool_call"\s*:', cleaned_input)
        )
        err_msg = ""
        if has_syntax_attempt:
            err_msg = (fence_errors or unfenced_errors or ["Invalid JSON syntax in tool_call payload"])[0]
        return {
            "has_tool": False,
            "tool_data": None,
            "tool_name": "",
            "tool_arguments": {},
            "clean_text": cleaned_input,
            "raw_tool_block": "",
            "malformed": has_syntax_attempt,
            "parse_error": err_msg,
            "extra_tool_calls_count": 0,
        }

    def _extract_tool_call(self, text: str) -> tuple[Optional[dict[str, Any]], str]:
        """
        Extracts the first valid {"tool_call": ...} invocation after stripping think blocks.
        Returns (tool_data, text_with_tool_call_stripped).
        """
        res = self._extract_tool_call_detailed(text)
        if res["has_tool"]:
            return res["tool_data"], res["clean_text"]
        return None, res["clean_text"]

    # ── Progressive Hierarchical Introspection ─────────────────────

    async def discover_mesh(self, **kwargs) -> list[str]:
        """Dynamically scans /tmp/flock_ipc/*.sock and returns active substrate slugs."""
        if not os.path.isdir(self.ipc_dir):
            return []
        return sorted([
            f[:-5] for f in os.listdir(self.ipc_dir)
            if f.endswith(".sock")
        ])

    async def introspect(self, target: Optional[str] = None) -> dict[str, Any]:
        """
        Progressive introspection for Workflow DAG engine substrate.
        - target=None or target="summary": Category index, primitives list, helpers, and workflow tags.
        - target="primitive:<name>": Isolated JSON parameter schema and usage example for that block.
        - target="helpers": Signatures, descriptions, and syntax for template filter functions.
        - target="<workflow_tag>": Step graph and configuration of a registered workflow.
        """
        # 1. Targeted Primitive Schema Inspection
        if target and target.startswith("primitive:"):
            prim_name = target.split(":", 1)[1].strip().lower()
            if prim_name in STEP_PRIMITIVES_SCHEMA:
                return {
                    "substrate": "workflow",
                    "object": target,
                    "primitive": prim_name,
                    "schema": STEP_PRIMITIVES_SCHEMA[prim_name]
                }
            return {
                "substrate": "workflow",
                "error": f"Unknown primitive '{prim_name}'. Available: {sorted(list(STEP_PRIMITIVES_SCHEMA.keys()))}"
            }

        # 2. Template Helpers Catalog Inspection
        if target in ("helpers", "template_helpers", "functions"):
            return {
                "substrate": "workflow",
                "object": "template_helpers",
                "helpers": TEMPLATE_HELPERS_SCHEMA
            }

        # 3. Lightweight Workflow Catalog (discoverability without parsing step graphs)
        if target in ("catalog", "workflows"):
            return {
                "substrate": "workflow",
                "object": "catalog",
                "catalog": await self._query_workflow_catalog(),
            }

        # 4. High-Level Summary Index
        if not target or target == "summary":
            catalog = await self._query_workflow_catalog()

            categorized_primitives: dict[str, list[str]] = {
                "flow_control": ["switch", "loop", "scope", "condition", "break", "continue"],
                "data_transform": ["transform", "ephemeral_state"],
                "agentic": ["cognitive_turn", "approval_gate"],
                "connectors": ["service_dispatch", "bus_publish", "fs"]
            }

            return {
                "substrate": "workflow",
                "actions": {
                    "trigger_run": "Initialize and execute a workflow (tag_or_id: str, context: dict).",
                    "resume_run": "Resumes an awaiting_approval DAG and executes remaining steps.",
                    "cancel_run": "Marks a running workflow cancelled.",
                    "get_run_status": "Inspect execution state and step checkpoints.",
                    "get_run_state": "Return full execution snapshot and context for a run.",
                    "discover_mesh": "List online substrate UDS sockets across the IPC bus.",
                    "http_request": "Execute SSRF-validated outbound HTTP request against an endpoint contract.",
                    "web_fetch": "Execute SSRF-hardened public URL fetch and pure-HTML text extraction (T1 primitive action).",
                    "inspect_tool_catalog": "Read-only CBAC inspection of authorized, approval-gated, and denied tools for a (caller_principal_id, persona_id) pair.",
                    "validate_workflow": "Deterministic static + database.prepare_sql + reference integrity + pure-prefix {} smoke validator for workflow drafts.",
                    "revoke_principal_sessions": "Revoke all active OIDC/break-glass sessions and WebSockets for a principal (T1-gated to identity.oidc.* admin workflows).",
                    "oidc_create_invite": "Create a single-use OIDC invite link storing only SHA-256 hash (T1-gated to identity.invite.create).",
                    "oidc_list_invites": "List OIDC invites without tokens or hashes (T1-gated to identity.invite.list).",
                    "oidc_revoke_invite": "Atomically revoke a pending OIDC invite (T1-gated to identity.invite.revoke).",
                    "uninstall_package_domain": "Atomically uninstall an unsealed non-Core domain via fn_package_uninstall_domain (T1-gated to system.package.uninstall_domain).",
                    "license_status": "Inspect node instance_id and commercial pack license states (T1-gated to system.license.status).",
                    "license_activate": "Activate a commercial pack license online or offline (T1-gated to system.license.activate).",
                    "license_refresh": "Renew online-keyed commercial pack leases over SSRF-pinned HTTPS (T1-gated to system.license.refresh).",
                    "sign_license_lease": "Sign an ML-DSA-87 FLK1 license lease using optional /run/secrets/license_lease.priv.der:ro (T1-gated to the locked commercial lease-refresh workflow).",
                },
                "primitives": categorized_primitives,
                "template_helpers": list(TEMPLATE_HELPERS_SCHEMA.keys()),
                "catalog": catalog,
                "objects": {w["tag"]: (w.get("description") or w.get("name", "")) for w in catalog},
            }

        # 5. Drill-Down into Registered Workflow
        try:
            dag = await self._load_workflow_definition(target)
            return {
                "substrate": "workflow",
                "object": target,
                "workflow_id": dag.get("workflow_id"),
                "domain": dag.get("domain"),
                "category": dag.get("category"),
                "tag": dag.get("tag"),
                "name": dag.get("name"),
                "description": dag.get("description"),
                "input_schema": self._coerce_input_schema(dag.get("input_schema")),
                "render_mode": dag.get("render_mode"),
                "allowed_surfaces": dag.get("allowed_surfaces"),
                "event_channel": dag.get("event_channel"),
                "cron_expression": dag.get("cron_expression"),
                "steps": dag.get("steps") or dag.get("steps_json") or [],
            }
        except Exception as exc:
            return {"error": f"Workflow '{target}' not found: {exc}"}

    @staticmethod
    def _coerce_input_schema(raw: Any) -> dict[str, Any]:
        """Normalizes a workflow input_schema (jsonb may arrive as a JSON string) into a dict."""
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else {}
            except ValueError:
                return {}
        return raw if isinstance(raw, dict) else {}

    async def _query_workflow_catalog(self) -> list[dict[str, Any]]:
        """
        Returns the lightweight workflow catalog: one entry per enabled workflow with its
        callable handle (`domain.tag`, or bare tag for the system domain), name, description,
        and declared input_schema. Never includes step graphs.
        """
        db_sock = self._resolve_substrate_socket("database")
        if not os.path.exists(db_sock):
            return []
        client = UdsClient(db_sock, timeout=5.0)
        try:
            res = await client.call("query", {
                "query": "SELECT node_id AS workflow_id, data->>'tag' AS tag, title AS name, description, domain, input_schema, enabled "
                         "FROM catalog_nodes WHERE kind = 'workflow' ORDER BY domain ASC, title ASC;",
                "params": [],
            })
            rows = res.get("data", []) if isinstance(res, dict) else []
        except Exception as exc:
            logger.warning("Error querying workflow catalog in introspect: %s", exc)
            return []
        finally:
            await client.close()

        catalog: list[dict[str, Any]] = []
        for w in rows or []:
            if not isinstance(w, dict) or w.get("enabled") is False:
                continue
            dom = w.get("domain") or "system"
            tag = w.get("tag") or ""
            catalog.append({
                "tag": f"{dom}.{tag}" if dom != "system" else tag,
                "name": w.get("name") or tag,
                "description": w.get("description") or "",
                "input_schema": self._coerce_input_schema(w.get("input_schema")),
            })
        return catalog

    def _load_substrate_manifest(self, substrate_name: str) -> dict[str, Any]:
        """Loads manifest.json for a substrate from disk."""
        candidates = [
            Path(__file__).resolve().parent.parent.parent / substrate_name / "manifest.json",
            Path(f"/flockvos/substrate/{substrate_name}/manifest.json"),
            Path("substrate") / substrate_name / "manifest.json",
        ]
        for path in candidates:
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception:
                    pass
        return {}

    def _build_system_directory(self) -> AwaitableString:
        """
        Dynamically ingests running substrates from the IPC socket directory
        and formats their domain boundaries directly from their manifests.
        """
        active_substrates: dict[str, str] = {}
        if os.path.isdir(self.ipc_dir):
            for fname in sorted(os.listdir(self.ipc_dir)):
                if fname.endswith(".sock"):
                    sub_name = fname[:-5]
                    manifest = self._load_substrate_manifest(sub_name)
                    desc = (
                        manifest.get("description")
                        or manifest.get("name")
                        or f"{sub_name.capitalize()} Substrate"
                    )
                    active_substrates[sub_name] = desc

        # Fallback if headless or cold bootstrap
        if not active_substrates:
            for sub_name in ("database", "hypervisor", "workflow", "inference", "http"):
                manifest = self._load_substrate_manifest(sub_name)
                desc = (
                    manifest.get("description")
                    or manifest.get("name")
                    or f"{sub_name.capitalize()} Substrate"
                )
                active_substrates[sub_name] = desc

        sub_lines = [f"- {name}: {desc}" for name, desc in active_substrates.items()]
        header = (
            "[SYSTEM DIRECTORY]\n"
            "Active Substrates & Domain Boundaries:\n"
            + "\n".join(sub_lines) + "\n\n"
            "Discovery & Tool-Execution Protocol:\n"
            "1. To discover actions, schemas, or entities a substrate supports, invoke its introspect tool:\n"
            '```json\n{"tool_call": {"name": "<substrate>.introspect", "arguments": {}}}\n```\n'
            "2. To execute an action, output ONLY the tool call block with the required arguments:\n"
            '```json\n{"tool_call": {"name": "<substrate>.<action>", "arguments": {<args>}}}\n```\n'
            "Do not include conversational filler when calling a tool."
        )
        return AwaitableString(header)

    async def _get_authorized_tool_catalog(self, principal_info: dict[str, Any]) -> list[dict[str, Any]]:
        """
        Dynamically introspects mounted substrates and returns schemas for tools
        the principal is authorized to invoke. Never defaults empty capabilities to '*'.
        """
        if not isinstance(principal_info, dict):
            return []
        caps = principal_info.get("capabilities")
        if not isinstance(caps, list) or len(caps) == 0:
            return []

        # Discover all active substrates on the IPC bus dynamically
        active_substrates: list[str] = []
        try:
            if os.path.isdir(self.ipc_dir):
                active_substrates = [
                    f[:-5] for f in os.listdir(self.ipc_dir)
                    if f.endswith(".sock")
                ]
        except OSError:
            pass
        if not active_substrates:
            active_substrates = ["hypervisor", "database", "inference", "workflow"]

        catalog: list[dict[str, Any]] = []

        # 1. Expose <substrate>.introspect for all active substrates on the bus
        for sub in active_substrates:
            introspect_tool_name = f"{sub}.introspect"
            allowed = self._check_caps_for_action(caps, sub, "introspect", is_direct_tool_call=True)
            if allowed and isinstance(principal_info.get("_caller_capabilities"), list):
                allowed = self._check_caps_for_action(
                    principal_info["_caller_capabilities"], sub, "introspect", is_direct_tool_call=True
                )
            if allowed and isinstance(principal_info.get("_persona_capabilities"), list):
                allowed = self._check_caps_for_action(
                    principal_info["_persona_capabilities"], sub, "introspect", is_direct_tool_call=True
                )

            if allowed:
                catalog.append({
                    "name": introspect_tool_name,
                    "doc": f"Introspect {sub} substrate actions, schema, tables, or runtime state. Pass target for drill-down.",
                    "arguments": ["target"],
                    "parameters": {
                        "target": {
                            "type": "str",
                            "default": None,
                            "required": False,
                        }
                    },
                })

        # 2. Expose core domain RPC actions (database.query, workflow.trigger_run, etc.)
        for sub in active_substrates:
            sock_path = self._resolve_substrate_socket(sub)
            actions: dict[str, Any] = {}

            if os.path.exists(sock_path):
                client = UdsClient(sock_path, timeout=5.0)
                try:
                    intro = await client.call("introspect")
                    if isinstance(intro, dict):
                        if isinstance(intro.get("actions"), dict):
                            actions = intro["actions"]
                        elif isinstance(intro.get("data"), dict) and isinstance(intro["data"].get("actions"), dict):
                            actions = intro["data"]["actions"]
                except Exception as exc:
                    logger.warning("Failed introspecting substrate %s for catalog: %s", sub, exc)
                finally:
                    await client.close()
            elif sub == "workflow":
                try:
                    intro = await self.introspect()
                    if isinstance(intro, dict) and isinstance(intro.get("actions"), dict):
                        actions = {
                            act: {"doc": desc, "arguments": [], "parameters": {}}
                            for act, desc in intro["actions"].items()
                        }
                except Exception as exc:
                    logger.warning("Failed local workflow introspect for catalog: %s", exc)

            for act_name, act_meta in actions.items():
                if isinstance(act_meta, str):
                    act_meta = {"doc": act_meta, "arguments": [], "parameters": {}}
                elif not isinstance(act_meta, dict):
                    act_meta = {"doc": "", "arguments": [], "parameters": {}}
                if act_name in ("connect", "close", "ensure_worker", "stream_generate", "introspect"):
                    continue

                full_tool_name = f"{sub}.{act_name}"
                allowed = self._check_caps_for_action(
                    caps, sub, act_name, is_direct_tool_call=True,
                    require_approval_for=principal_info.get("require_approval_for"),
                )
                if allowed and isinstance(principal_info.get("_caller_capabilities"), list):
                    allowed = self._check_caps_for_action(
                        principal_info["_caller_capabilities"], sub, act_name, is_direct_tool_call=True,
                        require_approval_for=principal_info.get("_caller_require_approval_for"),
                    )
                if allowed and isinstance(principal_info.get("_persona_capabilities"), list):
                    allowed = self._check_caps_for_action(
                        principal_info["_persona_capabilities"], sub, act_name, is_direct_tool_call=True,
                        require_approval_for=principal_info.get("_persona_require_approval_for"),
                    )

                if allowed:
                    if isinstance(act_meta, dict):
                        doc = act_meta.get("doc", act_meta.get("docstring", ""))
                    elif isinstance(act_meta, str):
                        doc = act_meta
                    else:
                        doc = ""
                    if full_tool_name in ("database.query", "database.query_one"):
                        schema_note = (
                            "\nTable schemas:\n"
                            "- catalog_nodes: (class_path, parent_class_path, node_id, kind, domain, tier, title, description, allowed_surfaces, input_schema, output_schema, data)\n"
                            "- catalog_edges: (edge_id, source_class_path, rel_type, target_class_path, metadata)\n"
                            "- workflow_runs: (run_id, workflow_id, tag, status, source_room_id, created_at, completed_at)"
                        )
                        doc = (doc + schema_note).strip()

                    catalog.append({
                        "name": full_tool_name,
                        "doc": doc,
                        "arguments": act_meta.get("arguments", act_meta.get("expected_arguments", [])) if isinstance(act_meta, dict) else [],
                        "parameters": act_meta.get("parameters", {}),
                    })

        # 3. Expose available workflows as callable tools formatted as {domain}.{tag} (or tag if system)
        db_sock = self._resolve_substrate_socket("database")
        if os.path.exists(db_sock):
            db_client = UdsClient(db_sock, timeout=5.0)
            try:
                wf_res = await db_client.call("query", {
                    "query": "SELECT node_id AS workflow_id, class_path, tier, domain, data->>'category' AS category, data->>'tag' AS tag, title AS name, description, input_schema, (data->>'ai_invokable')::boolean AS ai_invokable, owner_principal_id FROM catalog_nodes WHERE kind = 'workflow' AND (data->>'ai_invokable')::boolean = TRUE AND (enabled IS NOT FALSE) ORDER BY domain ASC, title ASC;",
                    "params": []
                })
                wf_rows = wf_res.get("data", []) if isinstance(wf_res, dict) else []
                caller_pid = str(principal_info.get("principal_id") or "").strip()
                for w in wf_rows:
                    dom = w.get("domain") or "system"
                    cat = w.get("category") or ""
                    tag = w.get("tag") or ""
                    handle = f"{dom}.{tag}" if dom != "system" else tag
                    c_full = ".".join(p for p in (dom, cat, tag) if p)
                    c_short = ".".join(p for p in (dom, tag) if p)
                    c_path = str(w.get("class_path") or "").strip() or c_full

                    personal_owner = _extract_personal_workflow_owner(w, c_path)
                    if personal_owner and caller_pid not in (personal_owner, "system"):
                        continue

                    allowed = (
                        self._check_trigger_caps(caps, c_path, c_full, c_short, dom)
                        or self._check_caps_for_action(caps, dom, tag, is_direct_tool_call=True)
                    )
                    if allowed and isinstance(principal_info.get("_caller_capabilities"), list):
                        c_caps = principal_info["_caller_capabilities"]
                        allowed = (
                            self._check_trigger_caps(c_caps, c_path, c_full, c_short, dom)
                            or self._check_caps_for_action(c_caps, dom, tag, is_direct_tool_call=True)
                        )
                    if allowed and isinstance(principal_info.get("_persona_capabilities"), list):
                        p_caps = principal_info["_persona_capabilities"]
                        allowed = (
                            self._check_trigger_caps(p_caps, c_path, c_full, c_short, dom)
                            or self._check_caps_for_action(p_caps, dom, tag, is_direct_tool_call=True)
                        )

                    if allowed:
                        input_schema = self._coerce_input_schema(w.get("input_schema"))
                        ctx_param: dict[str, Any] = {
                            "type": "dict",
                            "default": {},
                            "required": bool(input_schema),
                            "description": "Invocation context payload for workflow",
                        }
                        if input_schema:
                            ctx_param["properties"] = input_schema
                            ctx_param["description"] = "Invocation context; expected keys: " + ", ".join(
                                f"{k} ({v if isinstance(v, str) else 'object'})" for k, v in input_schema.items()
                            )
                        catalog.append({
                            "name": handle,
                            "doc": f"Workflow ({handle}): {w.get('description') or w.get('name')}",
                            "arguments": ["context"],
                            "parameters": {"context": ctx_param},
                        })
            except Exception as exc:
                logger.warning("Failed querying workflows for authorized tool catalog: %s", exc)
            finally:
                await db_client.close()

        return catalog

    async def validate_workflow(
        self,
        draft: Any,
        target_domain: Optional[str] = None,
        check_prepare: bool = True,
        check_refs: bool = True,
        run_smoke: bool = True,
        requested_default_role: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Deterministically validates a workflow draft across DAG compilation, Jinja sandbox,
        zero-default policy, SQL bind/ownership + live database.prepare_sql, catalog reference
        integrity, and side-effect-free {} empty-input smoke execution.
        """
        from substrate.workflow.drivers.workflow_validator import validate_workflow_draft

        return await validate_workflow_draft(
            self,
            draft,
            target_domain=target_domain,
            check_prepare=bool(check_prepare),
            check_refs=bool(check_refs),
            run_smoke=bool(run_smoke),
            requested_default_role=requested_default_role,
        )

    async def inspect_tool_catalog(
        self,
        caller_principal_id: str,
        persona_id: str,
        active_skill_stems: Optional[Any] = None,
        include_denied: Optional[Any] = None,
        _run_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        Read-only CBAC inspection of all substrate actions and ai_invokable workflows
        for a (caller_principal_id, persona_id) pair. Evaluates exact runtime parity
        with _intersect_principals, _get_authorized_tool_catalog, and require_approval_for.
        """
        caller_pid = str(caller_principal_id or "").strip()
        p_id = str(persona_id or "").strip()
        if not caller_pid or not p_id:
            raise InvalidParamsError(
                "[1004] Missing required parameter: 'caller_principal_id' and 'persona_id' are required."
            )

        if isinstance(include_denied, bool):
            incl_denied = include_denied
        elif isinstance(include_denied, str) and include_denied.strip().lower() in ("true", "false"):
            incl_denied = include_denied.strip().lower() == "true"
        else:
            raise InvalidParamsError("[1004] Parameter 'include_denied' must be an explicit boolean.")

        if isinstance(_run_principal, dict):
            run_pid = str(_run_principal.get("principal_id") or "").strip()
            run_role = str(_run_principal.get("role_id") or _run_principal.get("role") or "").strip().lower()
            if caller_pid != run_pid and run_role != "admin" and run_pid != "system":
                raise CapabilityDeniedException(
                    "[1003] Forbidden: only admins may inspect another principal's CBAC tool catalog."
                )

        if isinstance(active_skill_stems, str):
            raw_stems = active_skill_stems.strip()
            if raw_stems.startswith("["):
                try:
                    parsed_stems = json.loads(raw_stems)
                except ValueError:
                    parsed_stems = []
            elif raw_stems:
                parsed_stems = [s.strip() for s in raw_stems.split(",")]
            else:
                parsed_stems = []
        elif isinstance(active_skill_stems, (list, tuple, set)):
            parsed_stems = list(active_skill_stems)
        else:
            parsed_stems = []
        skill_stems = [str(s).strip() for s in parsed_stems if isinstance(s, (str, int, float)) and str(s).strip()]

        # Fail closed before _load_principal_from_db so unknown IDs never trigger a fallback.
        if caller_pid != "system":
            caller_exists = await self._query_database(
                "SELECT node_id FROM catalog_nodes "
                "WHERE kind IN ('user', 'persona') AND (enabled IS NOT FALSE) "
                "  AND (node_id = $1 OR lower(node_id) = lower($1) OR class_path = $1) "
                "LIMIT 1;",
                [caller_pid],
            )
            if not caller_exists:
                raise InvalidParamsError(f"[1004] Unknown or disabled caller principal '{caller_pid}'.")

        persona_exists = await self._query_database(
            "SELECT node_id FROM catalog_nodes "
            "WHERE kind = 'persona' AND (enabled IS NOT FALSE) "
            "  AND (node_id = $1 OR lower(node_id) = lower($1) OR class_path = $1) "
            "LIMIT 1;",
            [p_id],
        )
        if not persona_exists:
            raise InvalidParamsError(f"[1004] Unknown or disabled persona '{p_id}'.")

        caller_principal = await self._load_principal_from_db(caller_pid, origin_surface="edge", hop_surface="uds")
        persona_info = await self._load_principal_from_db(p_id, origin_surface="edge", hop_surface="uds")
        effective = self._intersect_principals(caller_principal, persona_info)

        caps = effective.get("capabilities")
        caps_list = caps if isinstance(caps, list) else []

        req_approval: list[str] = []
        for p_obj in (effective, caller_principal):
            if isinstance(p_obj, dict) and isinstance(p_obj.get("require_approval_for"), list):
                for item in p_obj["require_approval_for"]:
                    if isinstance(item, str) and item not in req_approval:
                        req_approval.append(item)

        def _matches_approval(target_sub: str, act_name: str, full_name: str, extra_names: tuple[str, ...] = ()) -> bool:
            exact_candidates = {
                "*",
                "all",
                f"{target_sub}.*",
                f"{target_sub}:*",
                full_name,
                f"{target_sub}:{act_name}",
                f"substrate.{full_name}",
                *extra_names,
            }
            match_targets = (full_name, *extra_names)
            for gate in req_approval:
                if gate in exact_candidates:
                    return True
                if any(fnmatch.fnmatchcase(tgt, gate) for tgt in match_targets if tgt):
                    return True
            return False

        def _matched_stems(candidates: tuple[str, ...]) -> list[str]:
            if not skill_stems:
                return []
            clean_cands = [c for c in candidates if c]
            hits: list[str] = []
            for stem in skill_stems:
                if any(fnmatch.fnmatchcase(cand, stem) for cand in clean_cands):
                    hits.append(stem)
            return hits

        def _schema_metrics(schema_obj: Any) -> tuple[int, int]:
            serialized = json.dumps(schema_obj, sort_keys=True, separators=(",", ":"))
            chars = len(serialized)
            return chars, math.ceil(chars / 4) if chars > 0 else 0

        def _classify_substrate_action(sub: str, act: str) -> tuple[str, str]:
            full_name = f"{sub}.{act}"
            allowed = self._check_caps_for_action(
                caps_list,
                sub,
                act,
                is_direct_tool_call=True,
                require_approval_for=effective.get("require_approval_for"),
            )
            if not allowed:
                return "denied", "missing_effective_capability"
            if isinstance(effective.get("_caller_capabilities"), list):
                allowed = self._check_caps_for_action(
                    effective["_caller_capabilities"],
                    sub,
                    act,
                    is_direct_tool_call=True,
                    require_approval_for=effective.get("_caller_require_approval_for"),
                )
                if not allowed:
                    return "denied", "missing_caller_capability"
            if isinstance(effective.get("_persona_capabilities"), list):
                allowed = self._check_caps_for_action(
                    effective["_persona_capabilities"],
                    sub,
                    act,
                    is_direct_tool_call=True,
                    require_approval_for=effective.get("_persona_require_approval_for"),
                )
                if not allowed:
                    return "denied", "missing_persona_capability"
            if _matches_approval(sub, act, full_name):
                return "requires_approval", "require_approval_for_gate"
            return "allowed", "granted_by_cbac"

        active_substrates: list[str] = []
        try:
            if os.path.isdir(self.ipc_dir):
                active_substrates = sorted(
                    f[:-5] for f in os.listdir(self.ipc_dir) if f.endswith(".sock")
                )
        except OSError:
            pass
        if not active_substrates:
            active_substrates = ["hypervisor", "database", "inference", "workflow"]

        substrates_map: dict[str, str] = {}
        all_tools: list[dict[str, Any]] = []

        for sub in active_substrates:
            manifest = self._load_substrate_manifest(sub)
            desc = (
                manifest.get("description")
                or manifest.get("name")
                or f"{sub.capitalize()} Substrate"
            )
            substrates_map[sub] = desc

            intro_name = f"{sub}.introspect"
            cbac_status, reason = _classify_substrate_action(sub, "introspect")
            intro_schema = {
                "name": intro_name,
                "doc": f"Introspect {sub} substrate actions, schema, tables, or runtime state. Pass target for drill-down.",
                "arguments": ["target"],
                "parameters": {"target": {"type": "str", "default": None, "required": False}},
            }
            s_chars, s_toks = _schema_metrics(intro_schema)
            all_tools.append({
                "name": intro_name,
                "source": "substrate_introspect",
                "class_path": f"substrate.{sub}.introspect",
                "domain": sub,
                "description": intro_schema["doc"],
                "matched_skill_stems": _matched_stems((intro_name, f"substrate.{intro_name}")),
                "cbac_status": cbac_status,
                "reason": reason,
                "schema_chars": s_chars,
                "est_tokens": s_toks,
            })

            actions: dict[str, Any] = {}
            if sub == "workflow":
                try:
                    intro = await self.introspect()
                    if isinstance(intro, dict) and isinstance(intro.get("actions"), dict):
                        actions = {
                            act: {"doc": doc, "arguments": [], "parameters": {}}
                            for act, doc in intro["actions"].items()
                        }
                except Exception as exc:
                    logger.warning("Failed local workflow introspect in inspect_tool_catalog: %s", exc)
            else:
                sock_path = self._resolve_substrate_socket(sub)
                if os.path.exists(sock_path):
                    client = UdsClient(sock_path, timeout=5.0)
                    try:
                        intro = await client.call("introspect")
                        if isinstance(intro, dict):
                            if isinstance(intro.get("actions"), dict):
                                actions = intro["actions"]
                            elif isinstance(intro.get("data"), dict) and isinstance(intro["data"].get("actions"), dict):
                                actions = intro["data"]["actions"]
                    except Exception as exc:
                        logger.warning("Failed introspecting substrate %s in inspect_tool_catalog: %s", sub, exc)
                    finally:
                        await client.close()

            for act_name in sorted(actions.keys()):
                if act_name in ("connect", "close", "ensure_worker", "stream_generate", "introspect"):
                    continue
                act_meta = actions[act_name]
                if isinstance(act_meta, str):
                    act_meta = {"doc": act_meta, "arguments": [], "parameters": {}}
                elif not isinstance(act_meta, dict):
                    act_meta = {"doc": "", "arguments": [], "parameters": {}}

                full_tool_name = f"{sub}.{act_name}"
                cbac_status, reason = _classify_substrate_action(sub, act_name)
                doc = str(act_meta.get("doc") or act_meta.get("docstring") or "").strip()
                tool_schema = {
                    "name": full_tool_name,
                    "doc": doc,
                    "arguments": act_meta.get("arguments", act_meta.get("expected_arguments", [])),
                    "parameters": act_meta.get("parameters", {}),
                }
                s_chars, s_toks = _schema_metrics(tool_schema)
                all_tools.append({
                    "name": full_tool_name,
                    "source": "substrate_action",
                    "class_path": f"substrate.{full_tool_name}",
                    "domain": sub,
                    "description": doc,
                    "matched_skill_stems": _matched_stems((full_tool_name, f"substrate.{full_tool_name}")),
                    "cbac_status": cbac_status,
                    "reason": reason,
                    "schema_chars": s_chars,
                    "est_tokens": s_toks,
                })

        db_sock = self._resolve_substrate_socket("database")
        if os.path.exists(db_sock):
            db_client = UdsClient(db_sock, timeout=5.0)
            try:
                wf_res = await db_client.call("query", {
                    "query": (
                        "SELECT node_id AS workflow_id, class_path, tier, domain, "
                        "data->>'category' AS category, data->>'tag' AS tag, title AS name, "
                        "description, input_schema, owner_principal_id, "
                        "COALESCE(data->>'default_role', 'member') AS default_role "
                        "FROM catalog_nodes "
                        "WHERE kind = 'workflow' AND (data->>'ai_invokable')::boolean = TRUE "
                        "  AND (enabled IS NOT FALSE) "
                        "ORDER BY domain ASC, class_path ASC;"
                    ),
                    "params": [],
                })
                wf_rows = wf_res.get("data", []) if isinstance(wf_res, dict) else []
                eff_pid = str(effective.get("principal_id") or caller_pid).strip()
                caller_own_caps = (
                    caller_principal.get("capabilities")
                    if isinstance(caller_principal.get("capabilities"), list)
                    else []
                )
                caller_own_role = str(
                    caller_principal.get("role_id") or caller_principal.get("role") or ""
                ).strip().lower()
                for w in wf_rows:
                    dom = w.get("domain") or "system"
                    cat = w.get("category") or ""
                    tag = w.get("tag") or ""
                    handle = f"{dom}.{tag}" if dom != "system" else tag
                    c_full = ".".join(p for p in (dom, cat, tag) if p)
                    c_short = ".".join(p for p in (dom, tag) if p)
                    c_path = str(w.get("class_path") or "").strip() or c_full
                    input_schema = self._coerce_input_schema(w.get("input_schema"))
                    wf_doc = f"Workflow ({handle}): {w.get('description') or w.get('name')}"
                    ctx_param: dict[str, Any] = {
                        "type": "dict",
                        "default": {},
                        "required": bool(input_schema),
                        "description": "Invocation context payload for workflow",
                    }
                    if input_schema:
                        ctx_param["properties"] = input_schema
                    tool_schema = {
                        "name": handle,
                        "doc": wf_doc,
                        "arguments": ["context"],
                        "parameters": {"context": ctx_param},
                    }
                    s_chars, s_toks = _schema_metrics(tool_schema)

                    personal_owner = _extract_personal_workflow_owner(w, c_path)
                    wf_def_role = str(w.get("default_role") or "member").strip().lower()
                    if personal_owner and eff_pid not in (personal_owner, "system"):
                        cbac_status, reason = "denied", "personal_workflow_owner_mismatch"
                    elif wf_def_role == "admin" and caller_own_role != "admin" and eff_pid != "system":
                        cbac_status, reason = "denied", "admin_role_required"
                    else:
                        allowed = (
                            self._check_trigger_caps(caps_list, c_path, c_full, c_short, dom)
                            or self._check_caps_for_action(caps_list, dom, tag, is_direct_tool_call=True)
                        )
                        caller_allowed = (
                            self._check_trigger_caps(caller_own_caps, c_path, c_full, c_short, dom)
                            or self._check_caps_for_action(caller_own_caps, dom, tag, is_direct_tool_call=True)
                        )
                        if not allowed:
                            cbac_status, reason = "denied", "missing_trigger_capability"
                        elif not caller_allowed:
                            cbac_status, reason = "denied", "missing_caller_trigger_capability"
                        elif isinstance(effective.get("_caller_capabilities"), list) and not (
                            self._check_trigger_caps(effective["_caller_capabilities"], c_path, c_full, c_short, dom)
                            or self._check_caps_for_action(effective["_caller_capabilities"], dom, tag, is_direct_tool_call=True)
                        ):
                            cbac_status, reason = "denied", "missing_caller_trigger_capability"
                        elif isinstance(effective.get("_persona_capabilities"), list) and not (
                            self._check_trigger_caps(effective["_persona_capabilities"], c_path, c_full, c_short, dom)
                            or self._check_caps_for_action(effective["_persona_capabilities"], dom, tag, is_direct_tool_call=True)
                        ):
                            cbac_status, reason = "denied", "missing_persona_trigger_capability"
                        elif _matches_approval(
                            dom,
                            tag,
                            handle,
                            extra_names=(c_path, c_full, c_short, f"workflow.{c_path}"),
                        ):
                            cbac_status, reason = "requires_approval", "require_approval_for_gate"
                        else:
                            cbac_status, reason = "allowed", "granted_by_cbac"

                    all_tools.append({
                        "name": handle,
                        "source": "ai_invokable_workflow",
                        "class_path": c_path,
                        "domain": dom,
                        "description": wf_doc,
                        "matched_skill_stems": _matched_stems((handle, c_path, f"workflow.{c_path}")),
                        "cbac_status": cbac_status,
                        "reason": reason,
                        "schema_chars": s_chars,
                        "est_tokens": s_toks,
                    })
            except Exception as exc:
                logger.warning("Failed querying ai_invokable workflows in inspect_tool_catalog: %s", exc)
            finally:
                await db_client.close()

        allowed_cnt = sum(1 for t in all_tools if t["cbac_status"] == "allowed")
        appr_cnt = sum(1 for t in all_tools if t["cbac_status"] == "requires_approval")
        denied_cnt = sum(1 for t in all_tools if t["cbac_status"] == "denied")
        ai_auth_chars = sum(
            t["schema_chars"] for t in all_tools
            if t["source"] == "ai_invokable_workflow" and t["cbac_status"] in ("allowed", "requires_approval")
        )
        ai_auth_cnt = sum(
            1 for t in all_tools
            if t["source"] == "ai_invokable_workflow" and t["cbac_status"] in ("allowed", "requires_approval")
        )
        auth_total_chars = sum(
            t["schema_chars"] for t in all_tools if t["cbac_status"] in ("allowed", "requires_approval")
        )

        tools_out = all_tools if incl_denied else [t for t in all_tools if t["cbac_status"] != "denied"]
        return {
            "effective_principal": {
                "caller_principal_id": caller_principal.get("principal_id") or caller_pid,
                "caller_role": caller_principal.get("role_id") or caller_principal.get("role") or "",
                "persona_id": persona_info.get("principal_id") or p_id,
                "persona_role": persona_info.get("role_id") or persona_info.get("role") or "",
                "effective_cap_count": len(caps_list),
                "require_approval_for": req_approval,
            },
            "substrates": substrates_map,
            "tools": tools_out,
            "summary": {
                "total_count": len(all_tools),
                "allowed_count": allowed_cnt,
                "requires_approval_count": appr_cnt,
                "denied_count": denied_cnt,
                "ai_invokable_allowed_count": ai_auth_cnt,
                "ai_invokable_schema_chars": ai_auth_chars,
                "ai_invokable_est_tokens": math.ceil(ai_auth_chars / 4) if ai_auth_chars > 0 else 0,
                "authorized_total_schema_chars": auth_total_chars,
                "authorized_total_est_tokens": math.ceil(auth_total_chars / 4) if auth_total_chars > 0 else 0,
            },
        }

    # ── DAG Resolution & Schema Validation ─────────────────────────

    @staticmethod
    def _normalize_definition(data: dict[str, Any]) -> dict[str, Any]:
        """Normalizes workflow definition fields so steps, class_path, tier, and allowed_surfaces are consistently typed."""
        if not isinstance(data, dict):
            return data
        res = dict(data)
        steps = res.get("steps")
        if steps is None:
            steps = res.get("steps_json")
        if steps is None:
            steps = res.get("dag_steps")
        if isinstance(steps, str):
            try:
                steps = json.loads(steps)
            except Exception:
                pass
        if steps is not None:
            res["steps"] = steps
            res["steps_json"] = steps

        dom = str(res.get("domain") or "").strip()
        cat = str(res.get("category") or "").strip()
        tag = str(res.get("tag") or "").strip()
        if not res.get("class_path"):
            res["class_path"] = ".".join(p for p in (dom, cat, tag) if p) or str(res.get("workflow_id") or "")
        res["tier"] = DagEngineDriver._resolve_workflow_tier(res, res.get("class_path"))
        if "is_locked" in res:
            res["is_locked"] = bool(res.get("is_locked"))
        if isinstance(res.get("tags"), str):
            try:
                res["tags"] = json.loads(res["tags"])
            except Exception:
                res["tags"] = []

        if "allowed_surfaces" in res:
            raw = res.get("allowed_surfaces")
            raw_list = raw if isinstance(raw, list) else str(raw or "").strip("{}[]").replace('"', "").split(",")
            if any(str(s).strip().lower() == "system" for s in raw_list):
                # Legacy `system` meant a detached background job; keep that as an explicit policy.
                res.setdefault("background", True)
            res["allowed_surfaces"] = DagEngineDriver._normalize_surfaces(raw)

        for s_key in ("input_schema", "output_schema", "output_mapping"):
            if isinstance(res.get(s_key), str):
                try:
                    res[s_key] = json.loads(res[s_key])
                except Exception:
                    pass

        return res

    async def _query_database(self, query: str, params: Optional[list[Any]] = None) -> Optional[dict[str, Any]]:
        """Queries the database via direct driver or IPC socket, returning a single row dict if found."""
        p = params or []
        if self.db is not None:
            try:
                if hasattr(self.db, "query_one"):
                    row = await self.db.query_one(query, p)
                    if row:
                        return dict(row)
                elif hasattr(self.db, "query"):
                    rows = await self.db.query(query, p)
                    if rows and len(rows) > 0:
                        return dict(rows[0])
            except Exception as exc:
                logger.debug("Direct db handle query failed: %s", exc)

        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call("query_one", {"query": query, "params": p})
                row = res.get("data")
                if row and isinstance(row, dict):
                    return row
                if not row:
                    res = await client.call("query", {"query": query, "params": p})
                    rows = res.get("data")
                    if isinstance(rows, list) and len(rows) > 0 and isinstance(rows[0], dict):
                        return rows[0]
            except Exception as exc:
                logger.warning("Database IPC query error: %s", exc)
            finally:
                await client.close()

        return None

    async def _query_database_all(self, query: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        """Queries the database via direct driver or IPC socket, returning all matching rows."""
        p = params or []
        if self.db is not None and hasattr(self.db, "query"):
            try:
                rows = await self.db.query(query, p)
                if isinstance(rows, list):
                    return [dict(r) for r in rows if isinstance(r, dict)]
            except Exception as exc:
                logger.debug("Direct db handle query_all failed: %s", exc)

        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call("query", {"query": query, "params": p})
                rows = res.get("data") if isinstance(res, dict) else []
                if isinstance(rows, list):
                    return [r for r in rows if isinstance(r, dict)]
            except Exception as exc:
                logger.warning("Database IPC query_all error: %s", exc)
            finally:
                await client.close()

        return []

    async def _execute_database_query(
        self,
        query: str,
        params: Optional[list[Any]] = None,
        action: str = "query",
    ) -> list[dict[str, Any]]:
        """Executes query / execute_returning / execute against direct db handle or IPC database socket."""
        p = params or []
        act = str(action or "query").strip().lower()
        if act not in ("query", "execute_returning", "execute"):
            raise ValueError(f"Unsupported database action '{action}'")

        if self.db is not None:
            fn = getattr(self.db, act, None) or getattr(self.db, "query", None)
            if fn is not None:
                res = await fn(query, p)
                if isinstance(res, list):
                    return [dict(r) for r in res if isinstance(r, dict)]
                return []

        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=10.0)
            try:
                res = await client.call(act, {"query": query, "params": p})
                if isinstance(res, dict) and res.get("status") == "error":
                    raise DriverError(str(res.get("error") or f"Database {act} failed"))
                rows = res.get("data") if isinstance(res, dict) else []
                if isinstance(rows, list):
                    return [dict(r) for r in rows if isinstance(r, dict)]
            finally:
                await client.close()

        return []

    async def _get_entity_fallback(self, tag_or_id: str) -> Optional[dict[str, Any]]:
        """Fallback lookup in entities store (for mock test environments)."""
        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                res = await client.call("get_entity", {
                    "scope_type": "workflow",
                    "scope_id": "definitions",
                    "entity_key": tag_or_id,
                })
                data = res.get("data")
                if data and isinstance(data, dict):
                    return data
            except Exception:
                pass
            finally:
                await client.close()

        if self.db is not None and hasattr(self.db, "get_entity"):
            try:
                ent = await self.db.get_entity("workflow", "definitions", tag_or_id)
                if ent and isinstance(ent, dict):
                    return ent
            except Exception:
                pass
        return None

    async def _load_workflow_definition(
        self, tag_or_id: str, principal_id: Optional[str] = None
    ) -> dict[str, Any]:
        """
        Loads workflow definition strictly from PostgreSQL catalog_nodes
        (with in-memory/mock entities store fallback for unit tests only; no filesystem fallback).
        """
        clean_id = tag_or_id.strip()
        if clean_id.startswith("/"):
            clean_id = clean_id.lstrip("/")
        lookup_id = LEGACY_CLASS_PATH_ALIASES.get(clean_id, clean_id)
        parts = lookup_id.split(".")
        caller_pid = str(principal_id or "").strip()

        select_cols = (
            "SELECT node_id AS workflow_id, class_path, COALESCE(NULLIF(data->>'tier', ''), tier) AS tier, "
            "is_locked, COALESCE(data->'tags', '[]'::jsonb) AS tags, domain, data->>'category' AS category, "
            "data->>'tag' AS tag, title AS name, description, input_schema, output_schema, data->'steps' AS steps_json, "
            "allowed_surfaces, data->>'default_role' AS default_role, data->>'render_mode' AS render_mode, "
            "data->>'event_channel' AS event_channel, data->>'cron_expression' AS cron_expression, "
            "owner_principal_id, COALESCE((data->>'is_template')::boolean, false) AS is_template, "
            "COALESCE(data->'aliases', '[]'::jsonb) AS aliases, "
            "data->>'output_key' AS output_key, data->'output_mapping' AS output_mapping "
            "FROM catalog_nodes "
        )

        # 1. Primary lookup by canonical class_path, workflow_id, or caller-isolated alias in data->'aliases'
        row = await self._query_database(
            select_cols + (
                "WHERE kind = 'workflow' "
                "AND (enabled IS NOT FALSE) "
                "AND (class_path = $1::text OR node_id = $1::text OR ("
                "jsonb_typeof(data->'aliases') = 'array' AND (data->'aliases') @> to_jsonb($1::text) "
                "AND (($2::text != '' AND owner_principal_id = $2::text) OR (owner_principal_id IN ('system', 'principal_system', 'principal_operator') AND class_path NOT LIKE 'identity.user.%'))"
                ")) "
                "ORDER BY (class_path = $1::text) DESC, (node_id = $1::text) DESC, ($2::text != '' AND owner_principal_id = $2::text) DESC "
                "LIMIT 1;"
            ),
            [lookup_id, caller_pid],
        )
        # Unified N-segment (len >= 2) <domain>.[...].<tag> fallback
        if not row and len(parts) >= 2:
            cat_hint = parts[1] if len(parts) >= 3 else ""
            row = await self._query_database(
                select_cols + (
                    "WHERE kind = 'workflow' AND (domain = $1::text AND data->>'tag' = $2::text) "
                    "AND (class_path NOT LIKE 'identity.user.%' OR ($3::text != '' AND owner_principal_id = $3::text)) "
                    "AND (enabled IS NOT FALSE) "
                    "ORDER BY ($4::text != '' AND COALESCE(data->>'category', '') = $4::text) DESC "
                    "LIMIT 1;"
                ),
                [parts[0], parts[-1], caller_pid, cat_hint],
            )
        # Single fallback for 1-part bare tag (caller-isolated for personal workflows)
        if not row and len(parts) == 1:
            row = await self._query_database(
                select_cols + (
                    "WHERE kind = 'workflow' AND (data->>'tag' = $1 OR node_id = $2) AND (enabled IS NOT FALSE) "
                    "AND (($3::text != '' AND owner_principal_id = $3::text) OR (owner_principal_id IN ('system', 'principal_system', 'principal_operator') AND class_path NOT LIKE 'identity.user.%')) "
                    "ORDER BY ($3::text != '' AND owner_principal_id = $3::text) DESC LIMIT 1;"
                ),
                [lookup_id, f"wf_{lookup_id}", caller_pid],
            )
        if row:
            return self._normalize_definition(row)

        # Distinguish disabled drafts in catalog_nodes from missing workflows
        disabled_row = await self._query_database(
            "SELECT class_path FROM catalog_nodes "
            "WHERE kind = 'workflow' AND enabled IS FALSE "
            "AND (class_path = $1::text OR node_id = $1::text) "
            "LIMIT 1;",
            [lookup_id],
        )
        if not disabled_row and len(parts) >= 2:
            disabled_row = await self._query_database(
                "SELECT class_path FROM catalog_nodes "
                "WHERE kind = 'workflow' AND enabled IS FALSE "
                "AND domain = $1::text AND data->>'tag' = $2::text "
                "LIMIT 1;",
                [parts[0], parts[-1]],
            )
        if disabled_row:
            disabled_cp = str(disabled_row.get("class_path") or lookup_id).strip()
            raise InvalidParamsError(
                f"Workflow '{disabled_cp}' is currently disabled (draft). Enable it in Workflow Studio before running."
            )

        # Fallback to entities store (for mock test environments)
        ent = await self._get_entity_fallback(tag_or_id)
        if ent:
            return self._normalize_definition(ent)

        raise ValueError(f"Workflow '{tag_or_id}' not found in catalog_nodes registry.")

    async def _resolve_dag(
        self, tag_or_id: str, principal_id: Optional[str] = None
    ) -> dict[str, Any]:
        """
        Resolves a workflow strictly from the canonical 3-tier registries (DB -> /data -> repo).
        Never accepts inline DAG definitions from runtime context (Fixes C1).
        """
        if not tag_or_id or not isinstance(tag_or_id, str):
            raise InvalidParamsError("tag_or_id must be a non-empty string")
        try:
            dag_def = await self._load_workflow_definition(
                tag_or_id.strip(), principal_id=principal_id
            )
        except InvalidParamsError:
            raise
        except ValueError as exc:
            raise InvalidParamsError(f"Workflow DAG '{tag_or_id}' not found in registry") from exc
        if not dag_def:
            raise InvalidParamsError(f"Workflow DAG '{tag_or_id}' not found in registry")

        wf_cp = str(dag_def.get("class_path") or "").strip()
        if wf_cp:
            seal_ctx = await self._verify_runtime_pack_seal(wf_cp, actor_pid=principal_id)
            if seal_ctx is not None:
                await self._enforce_pack_license(seal_ctx, wf_cp)
                dag_def["_sealed_pack_ctx"] = seal_ctx
        return dag_def

    def _validate_dag_schema(self, dag: dict[str, Any], tag_or_id: str) -> list[dict[str, Any]]:
        """Strictly validates DAG steps schema, ensuring required fields and known primitive types."""
        if not isinstance(dag, dict):
            raise InvalidParamsError(f"Malformed DAG schema: definition for '{tag_or_id}' must be a dictionary")

        raw_steps = dag.get("steps")
        if raw_steps is None:
            raw_steps = dag.get("dag_steps")
        if raw_steps is None:
            raw_steps = dag.get("steps_json")

        if raw_steps is None:
            raise InvalidParamsError(f"Malformed DAG schema: missing 'steps' or 'dag_steps' in workflow '{tag_or_id}'")

        if isinstance(raw_steps, str):
            try:
                raw_steps = json.loads(raw_steps)
            except Exception as exc:
                raise InvalidParamsError(f"Malformed DAG schema: invalid JSON in 'steps': {exc}") from exc

        if not isinstance(raw_steps, list):
            raise InvalidParamsError(f"Malformed DAG schema: 'steps' must be a list in workflow '{tag_or_id}'")

        if len(raw_steps) == 0:
            raise InvalidParamsError(f"Malformed DAG schema: step list is empty in workflow '{tag_or_id}'")

        valid_types = {
            "fs",
            "file_op",
            "cognitive_turn",
            "service_dispatch",
            "workflow_call",
            "sub_workflow_call",
            "approval_gate",
            "transform",
            "condition",
            "switch",
            "ephemeral_state",
            "state_op",
            "loop",
            "break",
            "continue",
            "bus_publish",
            "scope",
            "fail",
        }

        validated_steps: list[dict[str, Any]] = []
        step_ids: set[str] = set()

        for idx, step in enumerate(raw_steps):
            if not isinstance(step, dict):
                raise InvalidParamsError(f"Malformed DAG schema: step at index {idx} must be a dictionary")

            step_id = step.get("id") or step.get("step_id")
            if not step_id or not isinstance(step_id, str):
                raise InvalidParamsError(f"Malformed DAG schema: step at index {idx} missing valid 'id' or 'step_id'")

            if step_id in step_ids:
                raise InvalidParamsError(f"Malformed DAG schema: duplicate step id '{step_id}' in workflow '{tag_or_id}'")
            step_ids.add(step_id)

            step_type = step.get("type")
            if not step_type or not isinstance(step_type, str):
                raise InvalidParamsError(f"Malformed DAG schema: step '{step_id}' missing required 'type'")

            if step_type not in valid_types:
                raise InvalidParamsError(f"Malformed DAG schema: unsupported step type '{step_type}' in step '{step_id}'")

            validated_steps.append(step)

        return validated_steps

    @classmethod
    def _sanitize_audit_value(
        cls,
        val: Any,
        *,
        max_str_chars: int = 4096,
        max_list_items: int = 25,
        keep_list_items: int = 20,
        max_depth: int = 8,
        truncate: bool = True,
        _depth: int = 0,
    ) -> Any:
        """Recursively redacts secrets/PINs/tokens and optionally bounds strings/lists for workflow_runs audit persistence."""
        if _depth >= max_depth:
            return "[truncated depth]" if truncate else val
        if isinstance(val, str):
            redacted = _SENSITIVE_AUDIT_VALUE_RE.sub("[REDACTED]", val)
            if truncate and len(redacted) > 256 and redacted.startswith("data:") and ";base64," in redacted[:96]:
                header = redacted.split(",", 1)[0]
                return f"[truncated {header}, ({len(redacted)} chars)]"
            if truncate and len(redacted) > max_str_chars:
                return f"{redacted[:max_str_chars]}... [truncated ({len(redacted)} chars total)]"
            return redacted
        if isinstance(val, (list, tuple)):
            items = list(val)
            if truncate and len(items) > max_list_items:
                kept = [
                    cls._sanitize_audit_value(
                        item,
                        max_str_chars=max_str_chars,
                        max_list_items=max_list_items,
                        keep_list_items=keep_list_items,
                        max_depth=max_depth,
                        truncate=truncate,
                        _depth=_depth + 1,
                    )
                    for item in items[:keep_list_items]
                ]
                kept.append({"_truncated_items": len(items) - keep_list_items, "_total_items": len(items)})
                return kept
            return [
                cls._sanitize_audit_value(
                    item,
                    max_str_chars=max_str_chars,
                    max_list_items=max_list_items,
                    keep_list_items=keep_list_items,
                    max_depth=max_depth,
                    truncate=truncate,
                    _depth=_depth + 1,
                )
                for item in items
            ]
        if isinstance(val, dict):
            out: dict[str, Any] = {}
            for k, v in val.items():
                sk = str(k)
                if _SENSITIVE_AUDIT_KEY_RE.search(sk):
                    out[sk] = "[REDACTED]"
                else:
                    out[sk] = cls._sanitize_audit_value(
                        v,
                        max_str_chars=max_str_chars,
                        max_list_items=max_list_items,
                        keep_list_items=keep_list_items,
                        max_depth=max_depth,
                        truncate=truncate,
                        _depth=_depth + 1,
                    )
            return out
        return val

    @classmethod
    def _sanitize_audit_steps(
        cls,
        raw_steps: Any,
        *,
        max_step_bytes: int = 16384,
    ) -> dict[str, Any]:
        """Sanitizes ctx['steps'] per-step so each serialized step stays bounded without losing status/error/preview."""
        if not isinstance(raw_steps, dict):
            return {}
        out: dict[str, Any] = {}
        for step_id, step_val in raw_steps.items():
            base = dict(step_val) if isinstance(step_val, dict) else step_val
            san = cls._sanitize_audit_value(base)
            try:
                encoded = json.dumps(san, default=str)
            except Exception:
                encoded = str(san)
            if len(encoded) > max_step_bytes:
                summary_out = {
                    "_truncated": True,
                    "_original_bytes": len(encoded),
                    "_preview": encoded[:1024],
                }
                if isinstance(base, dict):
                    compact: dict[str, Any] = {"output": summary_out}
                    for meta_k in ("status", "error", "reason"):
                        if meta_k in base and base[meta_k] is not None:
                            compact[meta_k] = cls._sanitize_audit_value(base[meta_k], max_str_chars=1024)
                    out[str(step_id)] = compact
                else:
                    out[str(step_id)] = summary_out
            else:
                out[str(step_id)] = san
        return out

    @classmethod
    def _compact_step_log(cls, step_log: Any) -> list[dict[str, Any]]:
        """Retains lightweight step execution telemetry entries without oversized embedded blobs."""
        if not isinstance(step_log, list):
            return []
        keep_keys = ("step_id", "type", "status", "error", "reason", "timestamp", "duration_ms", "target_substrate")
        compact: list[dict[str, Any]] = []
        for entry in step_log:
            if not isinstance(entry, dict):
                continue
            item: dict[str, Any] = {}
            for k in keep_keys:
                if k in entry and entry[k] is not None:
                    item[k] = cls._sanitize_audit_value(entry[k], max_str_chars=1024)
            if item:
                compact.append(item)
        return compact

    @classmethod
    def _strip_nul_chars(cls, val: Any) -> Any:
        """Recursively removes NUL bytes (\x00) that PostgreSQL jsonb rejects as \u0000."""
        if isinstance(val, str):
            return val.replace("\x00", "") if "\x00" in val else val
        if isinstance(val, dict):
            return {
                (k.replace("\x00", "") if isinstance(k, str) and "\x00" in k else k): cls._strip_nul_chars(v)
                for k, v in val.items()
            }
        if isinstance(val, (list, tuple)):
            return [cls._strip_nul_chars(v) for v in val]
        return val

    async def _persist_run_transition(self, run_id: str, run_state: dict[str, Any]) -> None:
        """Persists run state snapshot directly into workflow_runs table."""
        now = time.time()
        status = run_state.get("status", "running")
        completed_at = now if status in ("completed", "failed", "cancelled") else None
        is_suspended = status in ("waiting_approval", "awaiting_approval", "waiting")

        ctx = run_state.get("context", {}) if isinstance(run_state.get("context"), dict) else {}
        run_principal = run_state.get("principal") if isinstance(run_state.get("principal"), dict) else {}
        run_inner = ctx.get("run") if isinstance(ctx.get("run"), dict) else {}
        run_meta = {
            "context": self._sanitize_audit_value(run_inner.get("context", {})),
            "principal": {
                "principal_id": run_principal.get("principal_id")
                or (run_inner.get("principal") or {}).get("principal_id"),
                "role_id": run_principal.get("role_id")
                or (run_inner.get("principal") or {}).get("role_id"),
            },
        }
        sanitized_steps = self._sanitize_audit_steps(ctx.get("steps", {}))
        persisted_ctx = self._sanitize_audit_value(ctx, truncate=False) if is_suspended else {"run": run_meta}

        telemetry_context = {
            "context": persisted_ctx,
            "run": run_meta,
            "steps": sanitized_steps,
            "step_log": self._compact_step_log(run_state.get("step_log", [])),
            "graph": run_state.get("graph"),
            "error": self._sanitize_audit_value(run_state.get("error"), max_str_chars=2048),
            "caller": run_state.get("caller"),
            "source_surface": run_state.get("source_surface"),
            "principal": run_state.get("principal"),
            "principal_info": run_state.get("principal_info"),
            "workflow_domain": run_state.get("workflow_domain"),
            "class_path": run_state.get("class_path"),
            "workflow_tier": run_state.get("workflow_tier"),
            "workflow_is_locked": bool(run_state.get("workflow_is_locked")),
            "sealed_pack_ctx": run_state.get("sealed_pack_ctx"),
            "awaiting_step": run_state.get("awaiting_step"),
            "suspended_step_id": run_state.get("suspended_step_id") or run_state.get("awaiting_step"),
            "waiting_on_child_run_id": run_state.get("waiting_on_child_run_id"),
            "approval_id": run_state.get("approval_id"),
            "approved_actions": run_state.get("approved_actions", []),
            "parent_run_id": run_state.get("parent_run_id") or run_principal.get("parent_run_id"),
        }
        telemetry_context = self._strip_nul_chars(telemetry_context)

        query = """
            INSERT INTO workflow_runs (
                run_id,
                workflow_id,
                tag,
                source_surface,
                source_room_id,
                triggered_by_principal,
                current_step_id,
                current_step_index,
                status,
                context_json,
                error_message,
                created_at,
                updated_at,
                completed_at
            ) VALUES (
                $1,
                $2,
                $3,
                $4,
                $5,
                $6,
                $7,
                $8,
                $9,
                $10::jsonb,
                $11,
                $12,
                $13,
                $14
            )
            ON CONFLICT (run_id) DO UPDATE SET
                status = EXCLUDED.status,
                current_step_id = EXCLUDED.current_step_id,
                current_step_index = EXCLUDED.current_step_index,
                context_json = EXCLUDED.context_json,
                error_message = EXCLUDED.error_message,
                updated_at = EXCLUDED.updated_at,
                completed_at = EXCLUDED.completed_at;
        """

        caller = run_state.get("source_surface") or run_state.get("caller") or "uds"
        room_id = run_state.get("context", {}).get("run", {}).get("context", {}).get("room_id") or run_state.get("context", {}).get("room_id")
        run_principal = run_state.get("principal") if isinstance(run_state.get("principal"), dict) else {}
        author = (
            run_principal.get("principal_id")
            or run_state.get("context", {}).get("run", {}).get("context", {}).get("author_principal_id")
            or run_state.get("context", {}).get("author_principal_id")
            or "unknown"
        )
        step_id = run_state.get("awaiting_step") or run_state.get("current_step_id")
        err = run_state.get("error")
        err_msg = str(err) if err else None

        params = [
            run_id,
            run_state.get("workflow_id") or run_state.get("tag") or "unknown",
            run_state.get("tag") or "unknown",
            caller,
            room_id,
            author,
            step_id,
            run_state.get("current_step_index", 0),
            status,
            json.dumps(telemetry_context, default=str),
            err_msg,
            now,
            now,
            completed_at
        ]

        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                await client.call("execute", {"query": query, "params": params})
                if status in ("completed", "failed", "cancelled"):
                    await client.call(
                        "execute",
                        {
                            "query": """
                                UPDATE workflow_approvals
                                SET status = 'expired',
                                    resolved_at = COALESCE(resolved_at, $2)
                                WHERE run_id = $1
                                  AND status IN ('pending', 'waiting', 'waiting_approval');
                            """,
                            "params": [run_id, now],
                        },
                    )
            except Exception as exc:
                logger.warning("Failed to persist run transition to workflow_runs for %s: %s", run_id, exc)
            finally:
                await client.close()
        elif self.db is not None:
            if hasattr(self.db, "execute"):
                try:
                    await self.db.execute(query, params)
                except Exception as exc:
                    logger.warning("Direct execute failed for workflow_runs %s: %s", run_id, exc)
            elif hasattr(self.db, "put_entity"):
                try:
                    payload = {
                        "run_id": run_id,
                        "workflow_id": run_state.get("workflow_id"),
                        "tag": run_state.get("tag"),
                        "status": run_state.get("status"),
                        "current_step_index": run_state.get("current_step_index", 0),
                        "awaiting_step": run_state.get("awaiting_step"),
                        "step_log": run_state.get("step_log", []),
                        "context": run_state.get("context", {}),
                        "principal": run_state.get("principal"),
                        "principal_info": run_state.get("principal_info"),
                        "workflow_domain": run_state.get("workflow_domain"),
                        "error": run_state.get("error"),
                        "updated_at": time.time(),
                    }
                    await self.db.put_entity("workflow", "runs", run_id, payload)
                except Exception as exc:
                    logger.warning("Direct database put_entity failed for run %s: %s", run_id, exc)

    async def _step_cognitive_turn(
        self,
        step: dict[str, Any],
        run_state: dict[str, Any],
        run_id: str = "headless",
        step_id: Optional[str] = None,
    ) -> str:
        """
        Executes a cognitive turn with deterministic multi-round tool extraction,
        IPC dispatch, observation feedback, and clean final synthesis.
        """
        sid = step_id or step.get("id") or step.get("step_id") or "cognitive_turn"
        tmpl = (
            step.get("prompt_template")
            or step.get("prompt")
            or step.get("params", {}).get("user_prompt")
            or step.get("params", {}).get("prompt")
            or ""
        )
        eval_ctx = {
            "run": {"context": run_state.get("context", {})},
            "steps": run_state.get("context", {}).get("steps", {}),
            **run_state.get("context", {})
        }
        prompt = str(self._interpolate_string(tmpl, eval_ctx))
        out_key = step.get("output_key") or step.get("params", {}).get("output_key") or "reply"
        ctx = run_state.get("context", {}) if isinstance(run_state, dict) else {}
        raw_profile = step.get("model_profile") or step.get("params", {}).get("model_profile") or "default"
        model_profile = str(self._interpolate_string(str(raw_profile), ctx)) if "{" in str(raw_profile) else str(raw_profile)

        if model_profile in ("default", ""):
            steps_res = ctx.get("steps", {})
            resolved_persona = steps_res.get("resolve_persona") if isinstance(steps_res, dict) else None
            if isinstance(resolved_persona, list) and len(resolved_persona) > 0 and isinstance(resolved_persona[0], dict):
                meta = resolved_persona[0].get("metadata") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except Exception:
                        meta = {}
                if isinstance(meta, dict) and meta.get("cognitive_profile_id"):
                    model_profile = meta["cognitive_profile_id"]
            elif isinstance(ctx, dict) and ctx.get("cognitive_profile_id"):
                model_profile = ctx["cognitive_profile_id"]
        sampling_params = step.get("sampling_params") or step.get("params", {}).get("sampling_params") or {}
        enable_tools = step.get("enable_tools", False)

        # 1. Resolve Principal CBAC & intersect caller principal with persona (Fixes R5)
        run_principal = run_state.get("principal")
        if not isinstance(run_principal, dict) or not run_principal.get("principal_id"):
            raise CapabilityDeniedException("Cognitive turn rejected: run_state missing verified principal")

        persona_id = run_state["context"].get("persona_id")
        persona_info: dict[str, Any] = {}
        id_sock = self._resolve_substrate_socket("identity")
        if persona_id:
            if os.path.exists(id_sock):
                id_client = UdsClient(id_sock, timeout=5.0)
                try:
                    p_res = await id_client.call("resolve_principal", {"identifier": persona_id})
                    persona_info = p_res.get("data", {}) if isinstance(p_res, dict) else {}
                except Exception as p_exc:
                    logger.warning("Failed resolving persona principal via identity.sock: %s", p_exc)
                finally:
                    await id_client.close()
            if not persona_info:
                try:
                    persona_info = await self._load_principal_from_db(
                        str(persona_id),
                        origin_surface=str(run_principal.get("origin_surface") or "uds"),
                        hop_surface="uds",
                        parent_run_id=run_id,
                    )
                except Exception as db_p_exc:
                    logger.warning("Failed resolving persona principal via DB: %s", db_p_exc)
            else:
                try:
                    eff_row = await self._query_database(
                        "SELECT public.fn_resolve_effective_persona($1::text) AS eff;",
                        [persona_info.get("principal_id") or str(persona_id)],
                    )
                    eff_p = eff_row.get("eff") if isinstance(eff_row, dict) else None
                    if isinstance(eff_p, str):
                        try:
                            eff_p = json.loads(eff_p)
                        except Exception:
                            eff_p = None
                    if isinstance(eff_p, dict) and eff_p.get("found"):
                        if eff_p.get("enabled") is False:
                            raise CapabilityDeniedException(
                                f"Persona '{persona_info.get('principal_id') or persona_id}' is disabled in active operating mode"
                            )
                        eff_prof = str(eff_p.get("cognitive_profile_id") or "").strip()
                        if isinstance(eff_p.get("data"), dict):
                            persona_info["metadata"] = eff_p["data"]
                        if eff_prof and str(step.get("model_profile") or step.get("params", {}).get("model_profile") or "default") in ("default", ""):
                            model_profile = eff_prof
                except CapabilityDeniedException:
                    raise
                except Exception as eff_exc:
                    logger.debug("Effective persona overlay skipped for '%s': %s", persona_id, eff_exc)

        principal_info = self._intersect_principals(run_principal, persona_info if persona_info else None)
        run_state["principal_info"] = principal_info

        p_meta = (persona_info or principal_info).get("metadata", {})
        if isinstance(p_meta, str):
            try:
                p_meta = json.loads(p_meta)
            except Exception:
                p_meta = {}
        p_cadence = p_meta.get("cadence", {}) if isinstance(p_meta, dict) else {}
        run_state["context"]["persona"] = persona_info or principal_info
        run_state["context"]["persona_display_name"] = (persona_info or principal_info).get("display_name", persona_id)
        run_state["context"]["persona_biography"] = p_meta.get("biography", "") if isinstance(p_meta, dict) else ""
        run_state["context"]["cadence"] = {
            "candor": float(p_cadence.get("candor", 0.50)),
            "banter": float(p_cadence.get("banter", 0.50)),
            "verbosity": float(p_cadence.get("verbosity", 0.50)),
            "agency": float(p_cadence.get("agency", 0.50)),
            "tone_cadence": float(p_cadence.get("tone_cadence", 0.50)),
            "epistemic": float(p_cadence.get("epistemic", 0.50)),
            "affect": float(p_cadence.get("affect", 0.50)),
        }
        if isinstance(run_state["context"].get("run"), dict) and isinstance(run_state["context"]["run"].get("context"), dict):
            run_state["context"]["run"]["context"]["persona"] = run_state["context"]["persona"]
            run_state["context"]["run"]["context"]["persona_display_name"] = run_state["context"]["persona_display_name"]
            run_state["context"]["run"]["context"]["persona_biography"] = run_state["context"]["persona_biography"]
            run_state["context"]["run"]["context"]["cadence"] = run_state["context"]["cadence"]

        prompt = str(self._interpolate_string(tmpl, run_state["context"]))

        if enable_tools:
            tools = await self._get_authorized_tool_catalog(principal_info)
            if tools:
                prompt_with_tools = prompt + "\n\n" + str(self._build_system_directory())
            else:
                prompt_with_tools = prompt
        else:
            prompt_with_tools = prompt

        text_out = ""
        data = {}
        current_prompt = prompt_with_tools
        for round_num in range(3):
            inf_res = await self._dispatch_inference_generate(
                current_prompt,
                model_profile,
                sampling_params,
                timeout=300.0,
                allow_offline_fallback=True,
                principal=run_state.get("principal"),
                room_id=str((run_state.get("context") or {}).get("room_id") or "").strip() or None,
                workflow_class_path=str(run_state.get("class_path") or "").strip() or None,
            )
            if inf_res is None:
                text_out = f"synthesized_response_for: {prompt}" if round_num == 0 else sanitize_tool_syntax(text_out)
                break
            data = inf_res.get("data", {})
            text_out = data.get("text") if isinstance(data, dict) else str(data or "")

            # 1. Deterministic tool extraction using unanchored regex
            tool_data, stripped_text = self._extract_tool_call(text_out)
            if not (tool_data and "tool_call" in tool_data):
                # Final conversational turn reached
                text_out = sanitize_tool_syntax(text_out)
                break

            t_name = tool_data["tool_call"].get("name", "")
            t_args = tool_data["tool_call"].get("arguments", {})
            logger.info("Cognitive turn round %d requested tool call: %s", round_num + 1, t_name)

            # 2. Dispatch tool call over IPC
            tool_res = await self._execute_substrate_tool(
                t_name, t_args, principal_info, run_id=run_id, step_id=sid
            )

            if isinstance(tool_res, dict) and tool_res.get("approval_required"):
                logger.info("Suspending run '%s' at step '%s' awaiting approval for tool '%s'", run_id, sid, t_name)
                run_state["status"] = "awaiting_approval"
                run_state["awaiting_step"] = sid
                run_state["principal_info"] = principal_info
                run_state["context"]["suspended_tool"] = {
                    "name": t_name,
                    "args": t_args,
                    "prompt": current_prompt,
                    "model_profile": model_profile,
                    "sampling_params": sampling_params,
                    "approval_id": tool_res.get("approval_id"),
                    "output_key": out_key,
                }
                if run_id not in ("headless", ""):
                    await self._persist_run_transition(run_id, run_state)
                return ""

            # 3. Strip the tool JSON block and markdown wrapping completely from text_out
            text_out = stripped_text

            # If this was the last allowed cognitive round (round_num == 2),
            # disable further tool calling and execute a text-synthesis pass
            if round_num == 2:
                obs_json = json.dumps(tool_res, indent=2)
                synth_prompt = (
                    f"{current_prompt}\n\n"
                    f"[TOOL OBSERVATION from {t_name}]\n{obs_json}\n\n"
                    f"Tool execution completed. Synthesize your final plain text response using this observation without any further tool calls."
                )
                try:
                    synth_res = await self._dispatch_inference_generate(
                        synth_prompt,
                        model_profile,
                        sampling_params,
                        timeout=300.0,
                        allow_offline_fallback=True,
                        principal=run_state.get("principal"),
                        room_id=str((run_state.get("context") or {}).get("room_id") or "").strip() or None,
                        workflow_class_path=str(run_state.get("class_path") or "").strip() or None,
                    )
                    synth_data = synth_res.get("data", {}) if isinstance(synth_res, dict) else {}
                    raw_synth = synth_data.get("text") if isinstance(synth_data, dict) else str(synth_data or "")
                    _, clean_synth = self._extract_tool_call(raw_synth)
                    text_out = sanitize_tool_syntax(clean_synth)
                except Exception as synth_err:
                    logger.warning("Synthesis pass failed: %s", synth_err)
                    text_out = sanitize_tool_syntax(stripped_text)
                break

            # 4. Feed the tool observation back into the cognitive loop for the synthesis turn
            tool_call_json = json.dumps({"tool_call": {"name": t_name, "arguments": t_args}})
            obs_json = json.dumps(tool_res, indent=2)

            if "<|im_start|>" in current_prompt:
                cleaned_prompt = current_prompt.rstrip()
                if not cleaned_prompt.endswith("<|im_start|>assistant"):
                    cleaned_prompt += "\n<|im_start|>assistant"
                current_prompt = (
                    f"{cleaned_prompt}\n"
                    f"```json\n{tool_call_json}\n```<|im_end|>\n"
                    f"<|im_start|>user\n"
                    f"[TOOL OBSERVATION from {t_name}]\n{obs_json}\n\n"
                    f"Synthesize your final response using this observation.<|im_end|>\n"
                    f"<|im_start|>assistant\n"
                )
            else:
                current_prompt = (
                    f"{current_prompt}\n\n"
                    f"[OBSERVATION from {t_name}]\n{obs_json}\n\n"
                    f"Synthesize your final response using this observation:"
                )

        # Invariant enforcement: ensure tool syntax is stripped from text_out
        text_out = sanitize_tool_syntax(text_out)

        step_output = {"output": text_out, "text": text_out, "raw": data}
        step_record = StepOutput(step_output)
        if out_key:
            step_record[out_key] = text_out
        run_state["context"]["steps"][sid] = step_record
        run_state["context"]["run"]["context"][out_key] = text_out
        run_state["context"][out_key] = text_out
        run_state["step_log"].append({
            "step_id": sid,
            "type": "cognitive_turn",
            "status": "completed",
            "output": step_output,
            "timestamp": time.time(),
        })
        return text_out

    # ── Directed Cyclic Graph (DCG) Execution Engine ───────────────
    #
    # A run is scheduled purely from graph topology (see workflow_graph.py):
    # roots start immediately, a node becomes ready only when its incoming edges are
    # resolved, switch/condition selections gate branch edges, unselected paths are
    # skipped (dead-path elimination), and back-edges re-enter loop anchors under a
    # max_iterations budget. Independent ready nodes execute concurrently.

    def _compile_run_graph(self, run_state: dict[str, Any]) -> wg.WorkflowGraph:
        """Compiles (once) and caches the run's workflow graph."""
        graph = run_state.get("_graph")
        if graph is None:
            try:
                graph = wg.compile_graph(run_state["steps"], run_state.get("max_iterations"))
            except wg.GraphCompileError as exc:
                raise InvalidParamsError(
                    f"Malformed workflow graph '{run_state.get('tag') or run_state.get('workflow_id')}': {exc}"
                ) from exc
            run_state["_graph"] = graph
        return graph

    async def _execute_steps(self, run_id: str) -> None:
        """Schedules the run's workflow graph until quiescence, suspension, or failure."""
        run_state = self._active_runs.get(run_id)
        if not run_state:
            return
        await self._run_graph(run_id, run_state)
        if run_state["status"] == "running":
            run_state["status"] = "completed"
        await self._persist_run_transition(run_id, run_state)

    async def _run_graph(
        self,
        run_id: str,
        run_state: dict[str, Any],
        *,
        loop_body: bool = False,
        persist: bool = True,
    ) -> None:
        """
        Core DCG scheduler loop.

        loop_body: the graph is the body of a legacy `loop` container; break/continue
                   signals propagate to the container instead of being handled here.
        persist:   whether failures are persisted to workflow_runs (False for sub-graphs).
        """
        graph = self._compile_run_graph(run_state)
        gstate = run_state.get("graph")
        if not isinstance(gstate, dict) or set((gstate.get("nodes") or {}).keys()) != set(graph.order):
            gstate = wg.init_state(graph)
            run_state["graph"] = gstate
        run_state.setdefault("step_log", [])
        ctx = run_state["context"]
        ctx.setdefault("steps", {})
        ctx["graph"] = {"iterations": gstate["iterations"]}

        inflight: dict[asyncio.Task, str] = {}
        current: Optional[str] = None
        try:
            while True:
                if run_state["status"] == "running" and not gstate["terminated"]:
                    for nid in wg.ready_nodes(graph, gstate):
                        current = nid
                        inflight[self._launch_node(run_id, run_state, graph, gstate, nid)] = nid
                if not inflight:
                    break

                done, _ = await asyncio.wait(list(inflight.keys()), return_when=asyncio.FIRST_COMPLETED)
                for task in sorted(done, key=lambda t: graph.index(inflight[t])):
                    nid = inflight.pop(task)
                    current = nid
                    try:
                        outcome = task.result()
                    except LoopBreak:
                        if loop_body:
                            raise
                        outcome = {"status": wg.COMPLETED, "selected": ["end"]}
                    except LoopContinue:
                        if loop_body:
                            raise
                        outcome = {"status": wg.COMPLETED, "selected": None}
                    self._apply_node_outcome(run_state, graph, gstate, nid, outcome)

                if run_state["status"] == "cancelled":
                    await self._cancel_inflight(inflight)
                    break
        except (LoopBreak, LoopContinue):
            await self._cancel_inflight(inflight)
            raise
        except asyncio.CancelledError:
            await self._cancel_inflight(inflight)
            raise
        except Exception as exc:
            await self._cancel_inflight(inflight)
            node_type = graph.nodes.get(current or "", {}).get("type", "unknown")
            if current in gstate["nodes"]:
                gstate["nodes"][current] = "failed"
            run_state["status"] = "failed"
            run_state["error"] = str(exc)
            run_state["step_log"].append({
                "step_id": current,
                "type": node_type,
                "status": "failed",
                "error": str(exc),
                "timestamp": time.time(),
            })
            logger.exception("Run %s failed at step %s: %s", run_id, current, exc)
            if persist:
                await self._persist_run_transition(run_id, run_state)
            if isinstance(exc, (TaskExecutionError, PermissionError, CapabilityDeniedException, QuotaExceededError)):
                raise exc
            raise TaskExecutionError(f"Step '{current}' failed: {exc}") from exc

        # Anything still pending is unreachable from the activated paths.
        leftover = [n for n in graph.order if gstate["nodes"][n] in (wg.PENDING, wg.READY)]
        if leftover and run_state["status"] == "running":
            for n in leftover:
                gstate["nodes"][n] = wg.SKIPPED
            self._log_skipped_nodes(run_state, graph, leftover, "unreachable", None)

    def _launch_node(
        self,
        run_id: str,
        run_state: dict[str, Any],
        graph: wg.WorkflowGraph,
        gstate: dict[str, Any],
        nid: str,
    ) -> asyncio.Task:
        used = gstate["iterations"].get(nid, 0)
        limit = graph.max_iterations[nid]
        if used >= limit:
            raise wg.GraphIterationLimitError(f"Step '{nid}' exceeded max_iterations ({limit})")
        gstate["iterations"][nid] = used + 1
        gstate["nodes"][nid] = wg.RUNNING
        run_state["current_step_id"] = nid
        run_state["current_step_index"] = graph.index(nid)
        return asyncio.create_task(self._execute_node(run_id, run_state, graph.nodes[nid], nid))

    def _apply_node_outcome(
        self,
        run_state: dict[str, Any],
        graph: wg.WorkflowGraph,
        gstate: dict[str, Any],
        nid: str,
        outcome: dict[str, Any],
    ) -> None:
        """Records a node result and activates outgoing edges (forward, skip cascade, loops)."""
        status = outcome.get("status", wg.COMPLETED)
        if status == wg.AWAITING:
            gstate["nodes"][nid] = wg.AWAITING
            return

        gstate["nodes"][nid] = status
        selected = list(outcome.get("selected") or [])
        if graph.nodes[nid].get("type") in wg.BRANCHING_TYPES or selected:
            gstate["selected"][nid] = selected

        if any(wg.is_terminal(t) for t in selected):
            dropped = wg.terminate(graph, gstate)
            self._log_skipped_nodes(run_state, graph, dropped, "terminated", nid)
            return

        _ready, skipped = wg.advance(graph, gstate, nid)

        rearmed: set[str] = set()
        for dst in selected:
            if graph.is_loop_edge(nid, dst):
                reset = wg.reenter(graph, gstate, dst)
                rearmed.update(reset)
                rearmed.add(dst)
                run_state["step_log"].append({
                    "step_id": dst,
                    "type": "loop_reentry",
                    "status": "activated",
                    "source": nid,
                    "iteration": gstate["iterations"].get(dst, 0) + 1,
                    "reset": reset,
                    "timestamp": time.time(),
                })
        # Nodes re-armed by a back-edge are not dead paths.
        self._log_skipped_nodes(run_state, graph, [n for n in skipped if n not in rearmed], "dead_path", nid)

    async def _reverify_resumed_run_seal(self, run_state: dict[str, Any]) -> None:
        """
        Re-resolve and re-verify a resumed run's workflow DAG and runtime pack seal
        against Postgres and the publisher trust store before executing post-resume steps.
        """
        target = run_state.get("class_path") or run_state.get("tag") or run_state.get("workflow_id")
        caller_pid = str((run_state.get("principal") or {}).get("principal_id") or "").strip()
        prior_seal_ctx = run_state.get("sealed_pack_ctx")
        target_str = str(target or "").strip()

        if not target_str:
            if isinstance(prior_seal_ctx, dict):
                eff_pid = str(prior_seal_ctx.get("pack_id") or "unknown")
                await self._emit_pack_tamper(
                    eff_pid,
                    "",
                    "missing workflow identifier on resumed sealed run",
                    actor_pid=caller_pid or None,
                )
                raise SealedPackIntegrityError(
                    "[1005] Sealed pack integrity violation on resume: missing workflow identifier."
                )
            return

        try:
            dag_def = await self._resolve_dag(target_str, principal_id=caller_pid)
        except InvalidParamsError as exc:
            if isinstance(prior_seal_ctx, dict):
                eff_pid = str(prior_seal_ctx.get("pack_id") or "unknown")
                reason = f"sealed workflow missing or uninstalled while paused: {exc}"
                await self._emit_pack_tamper(eff_pid, target_str, reason, actor_pid=caller_pid or None)
                raise SealedPackIntegrityError(
                    f"[1005] Sealed pack integrity violation on '{target_str}': {reason}"
                ) from exc
            raise

        wf_cp = str(dag_def.get("class_path") or run_state.get("class_path") or "").strip()
        fresh_seal_ctx = dag_def.get("_sealed_pack_ctx")

        if fresh_seal_ctx is None and wf_cp and (
            isinstance(prior_seal_ctx, dict) or os.path.exists(self.db_socket_path) or self.db is not None
        ):
            fresh_seal_ctx = await self._verify_runtime_pack_seal(wf_cp, actor_pid=caller_pid or None)

        if isinstance(prior_seal_ctx, dict):
            if fresh_seal_ctx is None:
                eff_pid = str(prior_seal_ctx.get("pack_id") or "unknown")
                reason = "sealed pack metadata or pack_installs removed while paused"
                await self._emit_pack_tamper(
                    eff_pid, wf_cp or target_str, reason, actor_pid=caller_pid or None
                )
                raise SealedPackIntegrityError(
                    f"[1005] Sealed pack integrity violation on '{wf_cp or target_str}': {reason}"
                )
            prior_pack_id = str(prior_seal_ctx.get("pack_id") or "").strip()
            fresh_pack_id = str(fresh_seal_ctx.get("pack_id") or "").strip()
            prior_pub_id = str(prior_seal_ctx.get("publisher_id") or "").strip()
            fresh_pub_id = str(fresh_seal_ctx.get("publisher_id") or "").strip()
            if (prior_pack_id and prior_pack_id != fresh_pack_id) or (
                prior_pub_id and prior_pub_id != fresh_pub_id
            ):
                reason = (
                    f"sealed pack ownership changed while paused "
                    f"({prior_pack_id}/{prior_pub_id} -> {fresh_pack_id}/{fresh_pub_id})"
                )
                await self._emit_pack_tamper(
                    prior_pack_id or fresh_pack_id or "unknown",
                    wf_cp or target_str,
                    reason,
                    actor_pid=caller_pid or None,
                )
                raise SealedPackIntegrityError(
                    f"[1005] Sealed pack integrity violation on '{wf_cp or target_str}': {reason}"
                )

        if fresh_seal_ctx is not None and wf_cp:
            await self._enforce_pack_license(fresh_seal_ctx, wf_cp)

        run_state["sealed_pack_ctx"] = fresh_seal_ctx
        if not run_state.get("steps"):
            run_state["steps"] = self._validate_dag_schema(dag_def, target_str)
            run_state.setdefault("max_iterations", dag_def.get("max_iterations"))

    async def _advance_resumed_node(
        self,
        run_state: dict[str, Any],
        selected: Optional[list[str]] = None,
    ) -> None:
        """Marks the suspended node completed and activates its outgoing edges."""
        await self._reverify_resumed_run_seal(run_state)
        graph = self._compile_run_graph(run_state)
        gstate = run_state.get("graph")
        if not isinstance(gstate, dict) or set((gstate.get("nodes") or {}).keys()) != set(graph.order):
            gstate = wg.init_state(graph)
            run_state["graph"] = gstate
        awaiting = run_state.pop("awaiting_step", None) or run_state.get("current_step_id")
        if awaiting in gstate["nodes"]:
            self._apply_node_outcome(run_state, graph, gstate, awaiting, {"status": wg.COMPLETED, "selected": list(selected or [])})

    @staticmethod
    def _normalize_surfaces(surfaces: Any) -> list[str]:
        """Maps declared surfaces onto the transport surfaces (bus, uds, http, cron, edge)."""
        if isinstance(surfaces, str):
            try:
                surfaces = json.loads(surfaces)
            except ValueError:
                surfaces = [s.strip() for s in surfaces.strip("{}").split(",")]
        out: list[str] = []
        for s in surfaces or []:
            mapped = LEGACY_SURFACE_ALIASES.get(str(s).strip().lower(), str(s).strip().lower())
            if mapped in TRANSPORT_SURFACES and mapped not in out:
                out.append(mapped)
        return out

    @staticmethod
    def _log_skipped_nodes(
        run_state: dict[str, Any],
        graph: wg.WorkflowGraph,
        node_ids: list[str],
        reason: str,
        source: Optional[str],
    ) -> None:
        now = time.time()
        for n in node_ids:
            run_state["step_log"].append({
                "step_id": n,
                "type": graph.nodes[n].get("type"),
                "status": "skipped",
                "reason": reason,
                "source": source,
                "timestamp": now,
            })

    @staticmethod
    async def _cancel_inflight(inflight: dict[asyncio.Task, str]) -> None:
        for task in list(inflight):
            if not task.done():
                task.cancel()
        if inflight:
            await asyncio.gather(*inflight.keys(), return_exceptions=True)
        inflight.clear()

    def _node_executors(self) -> dict[str, Any]:
        return {
            "service_dispatch": self._node_service_dispatch,
            "workflow_call": self._node_workflow_call,
            "sub_workflow_call": self._node_workflow_call,
            "transform": self._node_transform,
            "switch": self._node_switch,
            "condition": self._node_condition,
            "bus_publish": self._node_bus_publish,
            "cognitive_turn": self._node_cognitive_turn,
            "approval_gate": self._node_approval_gate,
            "ephemeral_state": self._node_ephemeral_state,
            "state_op": self._node_ephemeral_state,
            "loop": self._node_loop,
            "scope": self._node_scope,
            "break": self._node_break,
            "continue": self._node_continue,
            "fail": self._node_fail,
            "fs": self._node_file_op,
            "file_op": self._node_file_op,
        }


    def _resolve_step_target_substrate(self, step: dict[str, Any], step_type: str, context: Optional[dict[str, Any]] = None) -> str:
        """Determines which substrate domain a step interacts with for topology telemetry."""
        if step_type == "cognitive_turn":
            return "inference"
        if step_type in ("ephemeral_state", "state_op", "bus_publish"):
            return "ekv"
        if step_type == "service_dispatch":
            ctx = context or {}
            sub = step.get("target_substrate") or step.get("substrate") or step.get("domain")
            if sub:
                if "{{" in str(sub):
                    try:
                        sub = self._interpolate_string(str(sub), ctx)
                    except Exception:
                        pass
                return str(sub).strip()
            act = str(step.get("action") or step.get("service") or "")
            if "{{" in act:
                try:
                    act = str(self._interpolate_string(act, ctx))
                except Exception:
                    pass
            if "." in act:
                return act.split(".", 1)[0].strip()
        return "workflow"

    async def _emit_step_telemetry(
        self,
        run_id: str,
        run_state: dict[str, Any],
        nid: str,
        step_type: str,
        target_substrate: str,
        status: str,
        duration_ms: float = 0.0,
        error_msg: Optional[str] = None,
    ) -> None:
        """Publishes domain-scoped step traffic and error logs to EKV bus."""
        if not self.bus or not hasattr(self.bus, "publish"):
            return
        try:
            wf_tag = run_state.get("tag") or run_state.get("workflow_id")
            ts = time.time()
            telem_payload = {
                "type": "step_telemetry",
                "run_id": run_id,
                "workflow": wf_tag,
                "step_id": nid,
                "step_type": step_type,
                "source_substrate": "workflow",
                "target_substrate": target_substrate,
                "status": status,
                "duration_ms": round(duration_ms, 2),
                "timestamp": ts,
            }
            await self.bus.publish("workflow:telemetry:step", json.dumps(telem_payload))
            if error_msg or status in ("failed", "error_ignored"):
                log_payload = {
                    "type": "system_log",
                    "timestamp": ts,
                    "source": "workflow",
                    "target": target_substrate,
                    "level": "ERROR" if status == "failed" else "WARN",
                    "workflow": wf_tag,
                    "run_id": run_id,
                    "step_id": nid,
                    "message": f"[{wf_tag}:{nid}] ({step_type} -> {target_substrate}) {error_msg or status}",
                }
                await self.bus.publish("workflow:logs", json.dumps(log_payload))
        except Exception:
            pass

    async def _execute_node(
        self,
        run_id: str,
        run_state: dict[str, Any],
        step: dict[str, Any],
        nid: str,
    ) -> dict[str, Any]:
        """
        Executes one node and returns {"status": completed|bypassed|awaiting, "selected": [...]|None}.
        Node-level policies:
          condition: <expr>      — false => node is bypassed (successors still run)
          on_error: "continue"   — failures are recorded as {"error": ...} instead of failing the run
        """
        step_type = step.get("type", "service_dispatch")
        cond_expr = step.get("condition")
        if cond_expr and not self._evaluate_condition(cond_expr, run_state["context"]):
            run_state["step_log"].append({
                "step_id": nid,
                "type": step_type,
                "status": "skipped",
                "reason": "condition_false",
                "timestamp": time.time(),
            })
            return {"status": wg.BYPASSED, "selected": None}

        executor = self._node_executors().get(step_type)
        if executor is None:
            raise InvalidParamsError(f"Unsupported step type '{step_type}' in step '{nid}'")

        # Enforce unified per-step CBAC and Tier 2 (identity.user.*) restrictions before executing nodes
        principal = run_state.get("principal")
        wf_domain = run_state.get("workflow_domain")
        wf_cp_chk = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
        wf_tier = self._resolve_workflow_tier({"tier": run_state.get("workflow_tier")}, wf_cp_chk)
        ctx = run_state.get("context", {})

        if wf_tier == "composite":
            if step_type in ("service_dispatch", "ephemeral_state", "state_op", "bus_publish", "file_op", "fs", "cognitive_turn"):
                raise CapabilityDeniedException(
                    "Access denied: Composite (Tier 2) workflows in identity.user.* may only execute control/transform steps and workflow_call"
                )

        target_sub = self._resolve_step_target_substrate(step, step_type, run_state.get("context"))
        t0 = time.time()
        await self._emit_step_telemetry(run_id, run_state, nid, step_type, target_sub, "started")
        try:
            if step_type == "service_dispatch":
                act_str = str(self._interpolate_string(step.get("action", ""), ctx) or "").strip()
                exp_sub = step.get("target_substrate")
                if exp_sub and "{{" in str(exp_sub):
                    exp_sub = str(self._interpolate_string(str(exp_sub), ctx) or "").strip()
                if exp_sub:
                    t_sub, a_name = str(exp_sub).strip(), act_str.split(".")[-1]
                elif "." in act_str:
                    t_sub, a_name = act_str.split(".", 1)
                else:
                    raw_s = step.get("substrate") or "hypervisor"
                    if "{{" in str(raw_s):
                        raw_s = str(self._interpolate_string(str(raw_s), ctx) or "").strip()
                    t_sub, a_name = str(raw_s).strip(), act_str
                is_tool = bool(nid == "execute_tool" or step.get("is_tool_call"))
                if is_tool and self._is_substrate_rpc_target(t_sub, a_name, self.ipc_dir):
                    valid_actions = await self._get_substrate_valid_actions(t_sub)
                    if valid_actions and a_name not in valid_actions:
                        dur = (time.time() - t0) * 1000.0
                        err = {
                            "status": "error",
                            "error": f"Action '{a_name}' does not exist on substrate '{t_sub}'.",
                            "available_actions": valid_actions,
                        }
                        run_state["context"]["steps"][nid] = StepOutput(err)
                        run_state["step_log"].append({
                            "step_id": nid,
                            "type": step_type,
                            "status": "error_ignored",
                            "error": err["error"],
                            "output": err,
                            "timestamp": time.time(),
                        })
                        await self._emit_step_telemetry(
                            run_id, run_state, nid, step_type, target_sub, "error_ignored", dur, err["error"]
                        )
                        return {"status": wg.COMPLETED, "selected": None}
                eff_p = (run_state.get("principal_info") or principal)
                res_p = self._interpolate_value(step.get("params", {}), ctx)
                if t_sub == "database":
                    self._enforce_database_domain_ownership(a_name, wf_domain, step_params=res_p)
                self._authorize_action(
                    eff_p,
                    t_sub,
                    a_name,
                    workflow_domain=None if is_tool else wf_domain,
                    is_direct_tool_call=is_tool,
                    step_params=res_p,
                    workflow_class_path=None if is_tool else wf_cp_chk,
                    workflow_tier=None if is_tool else wf_tier,
                    workflow_is_locked=False if is_tool else bool(run_state.get("workflow_is_locked") is True),
                )
            elif step_type in ("workflow_call", "sub_workflow_call"):
                self._authorize_action(principal, "workflow", "trigger_run", workflow_domain=wf_domain, is_direct_tool_call=False)
            elif step_type in ("ephemeral_state", "state_op"):
                params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
                op = str(step.get("op") or params.get("op") or "hset").lower()
                raw_k = step.get("key") or params.get("key") or ""
                interp_k = str(self._interpolate_string(raw_k, ctx) or "") if raw_k else ""
                raw_b = step.get("batch_items") or params.get("batch_items")
                interp_b = self._interpolate_value(raw_b, ctx) if raw_b else None
                self._enforce_ekv_domain_ownership(op, interp_k, wf_domain, batch_items=interp_b)
                self._authorize_action(
                    principal,
                    "ekv",
                    op,
                    workflow_domain=wf_domain,
                    is_direct_tool_call=False,
                    step_params={"key": interp_k},
                )
            elif step_type == "bus_publish":
                self._authorize_action(principal, "bus", "publish", workflow_domain=wf_domain, is_direct_tool_call=False)
            elif step_type in ("file_op", "fs"):
                params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
                op = str(step.get("op") or params.get("op") or "read").lower()
                self._authorize_action(principal, "fs", op, workflow_domain=wf_domain, is_direct_tool_call=False)
            elif step_type == "cognitive_turn":
                self._authorize_action(principal, "inference", "generate", workflow_domain=wf_domain, is_direct_tool_call=False)

            selected = await executor(run_id, run_state, step, nid)
            await self._emit_step_telemetry(
                run_id, run_state, nid, step_type, target_sub, "completed", (time.time() - t0) * 1000.0
            )
        except (LoopBreak, LoopContinue, asyncio.CancelledError):
            raise
        except ApprovalRequiredException as exc:
            dur = (time.time() - t0) * 1000.0
            if run_state.get("status") not in ("waiting_approval", "awaiting_approval"):
                run_state["status"] = "waiting_approval"
            run_state["awaiting_step"] = nid
            run_state["suspended_step_id"] = nid
            await self._emit_step_telemetry(
                run_id, run_state, nid, step_type, target_sub, "waiting_approval", dur, str(exc)
            )
            run_state["step_log"].append({
                "step_id": nid,
                "type": step_type,
                "status": "waiting_approval",
                "error": str(exc),
                "approval_id": run_state.get("approval_id"),
                "waiting_on_child_run_id": run_state.get("waiting_on_child_run_id"),
                "timestamp": time.time(),
            })
            await self._persist_run_transition(run_id, run_state)
            return {"status": wg.AWAITING, "selected": None}
        except (PermissionError, CapabilityDeniedException) as exc:
            dur = (time.time() - t0) * 1000.0
            is_slash_dispatcher = (
                nid == "dispatch_slash_command"
                and (
                    run_state.get("class_path") == "room.orchestration.turn"
                    or run_state.get("workflow_id") == "wf_room_orchestration"
                )
            )
            is_recoverable_tool = bool(
                (nid == "execute_tool" or step.get("is_tool_call") or is_slash_dispatcher)
                and str(step.get("on_error") or "fail").lower() == "continue"
            )
            if not is_recoverable_tool:
                await self._emit_step_telemetry(
                    run_id, run_state, nid, step_type, target_sub, "failed", dur, str(exc)
                )
                raise
            await self._emit_step_telemetry(
                run_id, run_state, nid, step_type, target_sub, "error_ignored", dur, str(exc)
            )
            logger.warning("Recoverable step %s failed with %s (on_error=continue): %s", nid, type(exc).__name__, exc)
            err = {"status": "failed", "error": str(exc), "error_type": type(exc).__name__}
            run_state["context"]["steps"][nid] = StepOutput(err)
            run_state["step_log"].append({
                "step_id": nid,
                "type": step_type,
                "status": "error_ignored",
                "error": str(exc),
                "output": err,
                "timestamp": time.time(),
            })
            selected = None
        except Exception as exc:
            dur = (time.time() - t0) * 1000.0
            if str(step.get("on_error") or "fail").lower() != "continue":
                await self._emit_step_telemetry(
                    run_id, run_state, nid, step_type, target_sub, "failed", dur, str(exc)
                )
                raise
            await self._emit_step_telemetry(
                run_id, run_state, nid, step_type, target_sub, "error_ignored", dur, str(exc)
            )
            logger.warning("Step %s failed with on_error=continue: %s", nid, exc)
            err = {"status": "failed", "error": str(exc), "error_type": type(exc).__name__}
            run_state["context"]["steps"][nid] = StepOutput(err)
            run_state["step_log"].append({
                "step_id": nid,
                "type": step_type,
                "status": "error_ignored",
                "error": str(exc),
                "output": err,
                "timestamp": time.time(),
            })
            selected = None

        if run_state.get("status") in ("awaiting_approval", "waiting_approval") and run_state.get("awaiting_step") == nid:
            return {"status": wg.AWAITING, "selected": None}
        return {"status": wg.COMPLETED, "selected": selected}

    # ── Node executors: pure primitives ─────────────────────────────

    @staticmethod
    def _project_subworkflow_output(child_run_result: Any) -> Any:
        """
        Extracts strictly the terminal output payload from a sub-workflow run result.
        Strips internal engine bookkeeping keys (steps, graph, run, context) to prevent context pollution.
        """
        if not isinstance(child_run_result, dict):
            return child_run_result

        # Unwrap IPC framing {"status": "ok", "data": ...}
        res_data = child_run_result.get("data") if isinstance(child_run_result.get("data"), dict) else child_run_result

        # Unwrap {"output": ...} from workflow run state
        sub_output = res_data.get("output", res_data) if isinstance(res_data, dict) else res_data
        if not isinstance(sub_output, dict):
            return sub_output

        d_out = None
        if isinstance(child_run_result, dict) and child_run_result.get("declarative_output") is not None:
            d_out = child_run_result["declarative_output"]
        elif isinstance(res_data, dict) and res_data.get("declarative_output") is not None:
            d_out = res_data["declarative_output"]
        elif isinstance(sub_output, dict) and sub_output.get("declarative_output") is not None:
            d_out = sub_output["declarative_output"]

        # Clean projection:
        # 1. If "reply" in sub_output and no internal bookkeeping keys, it is already clean
        if "reply" in sub_output and not any(k in sub_output for k in ("steps", "graph", "run", "context")):
            if d_out is not None and "declarative_output" not in sub_output:
                sub_output["declarative_output"] = d_out
            return sub_output

        # 2. If "reply" is present (e.g. from agent.cognitive_core or bundle_core_result)
        if "reply" in sub_output:
            raw_reply = sub_output.get("reply")
            if isinstance(raw_reply, dict) and "reply" in raw_reply:
                res_dict = {
                    "reply": raw_reply.get("reply"),
                    "tool_calls": raw_reply.get("tool_calls", []) if isinstance(raw_reply.get("tool_calls"), list) else []
                }
            else:
                res_dict = {
                    "reply": raw_reply,
                    "tool_calls": sub_output.get("tool_calls", []) if isinstance(sub_output.get("tool_calls"), list) else []
                }
            if d_out is not None:
                res_dict["declarative_output"] = d_out
            return res_dict

        # 3. Fallback: strip engine internal bookkeeping keys
        filtered = {k: v for k, v in sub_output.items() if k not in ("steps", "graph", "run", "context")}
        if d_out is not None:
            filtered["declarative_output"] = d_out
        if "formatted_prompt" in filtered and isinstance(filtered["formatted_prompt"], dict) and "prompt" in filtered["formatted_prompt"]:
            filtered.setdefault("prompt", filtered["formatted_prompt"]["prompt"])
        if "final_output" in filtered and isinstance(filtered["final_output"], dict) and "reply" in filtered["final_output"]:
            filtered.setdefault("reply", filtered["final_output"]["reply"])
        if "cognition_context" in filtered and isinstance(filtered["cognition_context"], dict):
            cog = filtered["cognition_context"]
            if "profile_id" in cog:
                filtered.setdefault("profile_id", cog["profile_id"])
            if "identity" in cog:
                filtered.setdefault("identity", cog["identity"])
            else:
                filtered.setdefault("identity", cog)

        return filtered

    async def _node_service_dispatch(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        """Resolves `<substrate>.<action>` and dispatches over UDS. No domain-specific rewriting."""
        ctx = run_state["context"]
        action = str(self._interpolate_string(step.get("action", ""), ctx) or "").strip()
        explicit_target = step.get("target_substrate")
        if explicit_target and "{{" in str(explicit_target):
            explicit_target = str(self._interpolate_string(str(explicit_target), ctx) or "").strip()
        if explicit_target:
            target_substrate, action_name = explicit_target, action.split(".")[-1]
        elif "." in action:
            target_substrate, action_name = action.split(".", 1)
        else:
            raw_sub = step.get("substrate") or "hypervisor"
            if "{{" in str(raw_sub):
                raw_sub = str(self._interpolate_string(str(raw_sub), ctx) or "").strip()
            target_substrate, action_name = raw_sub, action
        if not action_name:
            raise InvalidParamsError(f"Step '{nid}' resolved an empty action from '{step.get('action')}'")

        resolved_params = self._interpolate_value(step.get("params", {}), ctx)
        if resolved_params is None or resolved_params == "":
            resolved_params = {}
        elif isinstance(resolved_params, str) and resolved_params.strip().startswith("{"):
            try:
                resolved_params = json.loads(resolved_params)
            except ValueError:
                resolved_params = {"input": resolved_params}
        if not isinstance(resolved_params, dict):
            resolved_params = {"input": resolved_params}

        # Sanitize database query/execute parameters
        if (target_substrate == "database" or action_name in ("query", "execute", "execute_returning")) and isinstance(resolved_params, dict):
            query_str = str(resolved_params.get("query", ""))
            is_msg_insert = "insert into messages" in query_str.lower()
            if "params" in resolved_params and isinstance(resolved_params["params"], list):
                sanitized_params = []
                for p in resolved_params["params"]:
                    val = p
                    if is_msg_insert:
                        if isinstance(val, (dict, list)):
                            val = json.dumps(val)
                        if isinstance(val, str) and "tool_call" in val:
                            val = sanitize_tool_syntax(val) or "System operational."
                    sanitized_params.append(val)
                resolved_params["params"] = sanitized_params

        is_tool = bool(nid == "execute_tool" or step.get("is_tool_call"))
        is_workflow_dispatch = target_substrate == "workflow" and action_name in ("trigger_run", "run", "execute")
        if is_workflow_dispatch:
            # Force caller provenance overwrite (not setdefault) and bind _parent_run_id (Fixes H2 & R2)
            resolved_params["caller"] = f"workflow:{run_id}"
            resolved_params["_parent_run_id"] = run_id

        eff_principal = run_state.get("principal_info") or run_state.get("principal") or {}
        full_action = f"{target_substrate}.{action_name}"
        if target_substrate == "database":
            self._enforce_database_domain_ownership(
                action_name,
                run_state.get("workflow_domain"),
                step_params=resolved_params,
            )
        elif target_substrate == "hypervisor":
            resolved_params.pop("_trusted_locked_spec", None)
            self._enforce_hypervisor_monitor_ownership(
                action_name,
                run_state.get("workflow_domain"),
                step_params=resolved_params,
            )
            if action_name == "spawn_container":
                wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
                resolved_params["_trusted_locked_spec"] = bool(
                    run_state.get("workflow_is_locked") is True
                    and str(run_state.get("workflow_tier") or "").strip().lower() == "primitive"
                    and not self._is_user_namespace(wf_cp_cur)
                )

        # Check if a non-execute_tool service_dispatch step matches require_approval_for
        needs_hitl_check = is_tool
        if not needs_hitl_check and not is_workflow_dispatch:
            req_appr: list[str] = []
            for p_obj in (eff_principal, run_state.get("principal")):
                if isinstance(p_obj, dict) and isinstance(p_obj.get("require_approval_for"), list):
                    for item in p_obj["require_approval_for"]:
                        if isinstance(item, str) and item not in req_appr:
                            req_appr.append(item)
            matched_appr = any(
                g in (
                    "*", "all",
                    f"{target_substrate}.*", f"{target_substrate}:*",
                    full_action, f"{target_substrate}:{action_name}", f"substrate.{full_action}",
                )
                or fnmatch.fnmatchcase(full_action, g)
                for g in req_appr
            )
            if matched_appr:
                if target_substrate == "hypervisor":
                    needs_hitl_check = True
                else:
                    wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
                    wf_tier_cur = self._resolve_workflow_tier({"tier": run_state.get("workflow_tier")}, wf_cp_cur)
                    ungated_ok = self._check_caps_for_action(
                        eff_principal.get("capabilities"),
                        target_substrate,
                        action_name,
                        workflow_domain=run_state.get("workflow_domain"),
                        is_direct_tool_call=False,
                        step_params=resolved_params,
                        require_approval_for=None,
                        workflow_class_path=wf_cp_cur,
                        workflow_tier=wf_tier_cur,
                        workflow_is_locked=bool(run_state.get("workflow_is_locked") is True),
                    )
                    if not ungated_ok:
                        needs_hitl_check = True

        if needs_hitl_check:
            disp_res = await self._execute_substrate_tool(
                full_action,
                resolved_params,
                principal_info=eff_principal,
                run_id=run_id,
                step_id=nid,
            )
            if isinstance(disp_res, dict) and disp_res.get("approval_required"):
                run_state["status"] = "waiting_approval"
                run_state["awaiting_step"] = nid
                run_state["suspended_step_id"] = nid
                run_state["approval_id"] = disp_res.get("approval_id")
                run_state["principal_info"] = eff_principal
                raise ApprovalRequiredException(
                    disp_res.get("message") or f"Action '{full_action}' requires operator approval"
                )
        elif is_workflow_dispatch:
            req_tag_opt = step.get("require_tag")
            disable_intra = bool(step.get("disable_intra_domain_delegation"))
            disp_res = await self.trigger_run(
                tag_or_id=(
                    resolved_params.get("class_path")
                    or resolved_params.get("tag_or_id")
                    or resolved_params.get("workflow")
                    or resolved_params.get("workflow_tag")
                    or resolved_params.get("workflow_id")
                    or ""
                ),
                context=resolved_params.get("context", {}),
                caller=f"workflow:{run_id}",
                _parent_run_id=run_id,
                sync=resolved_params.get("sync"),
                background=resolved_params.get("background"),
                detached=resolved_params.get("detached"),
                _require_tag=str(req_tag_opt).strip() if req_tag_opt else None,
                _disable_intra_domain_delegation=disable_intra,
                _caller_pack_ctx=run_state.get("sealed_pack_ctx"),
            )
            if isinstance(disp_res, dict) and disp_res.get("status") in ("waiting_approval", "awaiting_approval"):
                run_state["status"] = "waiting_approval"
                run_state["awaiting_step"] = nid
                run_state["suspended_step_id"] = nid
                run_state["waiting_on_child_run_id"] = disp_res.get("run_id")
                if disp_res.get("approval_id"):
                    run_state["approval_id"] = disp_res["approval_id"]
                raise ApprovalRequiredException(
                    f"Child workflow '{disp_res.get('run_id')}' suspended in {disp_res['status']}"
                )
        elif (
            (target_substrate == "workflow" and action_name == "http_request")
            or (target_substrate == "http" and action_name in ("request", "http_request"))
        ):
            disp_res = await self.http_request(**resolved_params)
        elif target_substrate == "workflow" and action_name == "web_fetch":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_prim = (
                (not is_tool)
                and str(run_state.get("workflow_tier") or "").strip().lower() == "primitive"
                and str(run_state.get("workflow_domain") or "").strip().lower() in ("web", "legislation")
                and not self._is_user_namespace(wf_cp_cur)
            )
            disp_res = await self.web_fetch(**resolved_params, _t1_authorized=is_t1_prim)
        elif target_substrate == "workflow" and action_name == "inspect_tool_catalog":
            safe_params = {k: v for k, v in resolved_params.items() if k != "_run_principal"}
            disp_res = await self.inspect_tool_catalog(
                **safe_params,
                _run_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "validate_workflow":
            safe_params = {
                k: v for k, v in resolved_params.items()
                if k in ("draft", "target_domain", "check_prepare", "check_refs", "run_smoke", "requested_default_role")
            }
            disp_res = await self.validate_workflow(**safe_params)
        elif target_substrate == "workflow" and action_name == "resume_run":
            safe_params = {k: v for k, v in resolved_params.items() if k != "_approver_principal"}
            disp_res = await self.resume_run(
                **safe_params,
                _approver_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "crypto_inventory":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_crypto = (not is_tool) and (wf_cp_cur == "system.crypto.inventory")
            disp_res = await self.crypto_inventory(
                _t1_authorized=is_t1_crypto,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "import_package_bundle":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_imp = (not is_tool) and (wf_cp_cur == "system.package.import_bundle")
            raw_ctx_in = run_state.get("context", {}).get("run", {}).get("context", {})
            exact_bundle = raw_ctx_in.get("bundle") if isinstance(raw_ctx_in, dict) and "bundle" in raw_ctx_in else resolved_params.get("bundle")
            disp_res = await self.import_package_bundle(
                bundle=exact_bundle,
                import_mode=str(resolved_params.get("import_mode") or ""),
                dry_run=resolved_params.get("dry_run"),
                _t1_authorized=is_t1_imp,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "uninstall_package_pack":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_uninst = (not is_tool) and (wf_cp_cur == "system.package.uninstall_pack")
            disp_res = await self.uninstall_package_pack(
                pack_id=str(resolved_params.get("pack_id") or ""),
                _t1_authorized=is_t1_uninst,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "uninstall_package_domain":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_dom = (not is_tool) and (wf_cp_cur == "system.package.uninstall_domain")
            disp_res = await self.uninstall_package_domain(
                domain=resolved_params.get("domain"),
                confirm_domain=resolved_params.get("confirm_domain"),
                purge_data_records=resolved_params.get("purge_data_records"),
                _t1_authorized=is_t1_dom,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "list_pack_publishers":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_pub = (not is_tool) and (wf_cp_cur == "system.package.list_installed")
            disp_res = await self.list_pack_publishers(
                _t1_authorized=is_t1_pub,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "license_status":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_lic = (not is_tool) and (wf_cp_cur == "system.license.status")
            disp_res = await self.license_status(
                pack_id=str(resolved_params.get("pack_id") or ""),
                _t1_authorized=is_t1_lic,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "license_activate":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_lic = (not is_tool) and (wf_cp_cur == "system.license.activate")
            disp_res = await self.license_activate(
                pack_id=str(resolved_params.get("pack_id") or ""),
                mode=str(resolved_params.get("mode") or ""),
                lease_token=str(resolved_params.get("lease_token") or ""),
                license_key=str(resolved_params.get("license_key") or ""),
                actor_principal_id=str(resolved_params.get("actor_principal_id") or ""),
                _t1_authorized=is_t1_lic,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "license_refresh":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_lic = (not is_tool) and (wf_cp_cur == "system.license.refresh")
            disp_res = await self.license_refresh(
                pack_id=str(resolved_params.get("pack_id") or ""),
                actor_principal_id=str(resolved_params.get("actor_principal_id") or ""),
                _t1_authorized=is_t1_lic,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "sign_license_lease":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            wf_locked = run_state.get("workflow_is_locked") is True
            wf_tier = str(run_state.get("workflow_tier") or "").strip().lower()
            is_t1_sign = (not is_tool) and wf_locked and wf_tier == "primitive" and wf_cp_cur == "distributor.license.refresh_lease"
            raw_seats = resolved_params.get("seats")
            seats_val = int(raw_seats) if raw_seats not in (None, "") else None
            raw_feats = resolved_params.get("features")
            feats_val = list(raw_feats) if isinstance(raw_feats, list) else None
            disp_res = await self.sign_license_lease(
                license_id=str(resolved_params.get("license_id") or ""),
                pack_id=str(resolved_params.get("pack_id") or ""),
                publisher_id=str(resolved_params.get("publisher_id") or ""),
                key_id=str(resolved_params.get("key_id") or ""),
                instance_id=str(resolved_params.get("instance_id") or ""),
                customer=str(resolved_params.get("customer") or ""),
                tier=str(resolved_params.get("tier") or ""),
                expires_at=str(resolved_params.get("expires_at") or ""),
                lease_valid_until=str(resolved_params.get("lease_valid_until") or ""),
                grace_days=resolved_params.get("grace_days"),
                seats=seats_val,
                features=feats_val,
                _t1_authorized=is_t1_sign,
            )
        elif target_substrate == "workflow" and action_name == "fetch_pack_registry":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_reg = (not is_tool) and (wf_cp_cur in ("system.package.registry_index", "system.package.registry_fetch"))
            disp_res = await self.fetch_pack_registry(
                mode=str(resolved_params.get("mode") or ""),
                registry_url=str(resolved_params.get("registry_url") or ""),
                pack_id=str(resolved_params.get("pack_id") or ""),
                _t1_authorized=is_t1_reg,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "mint_break_glass_session":
            raise CapabilityDeniedException(
                "[1003] Break-glass session minting is host-CLI-only and forbidden inside workflows."
            )
        elif target_substrate == "workflow" and action_name == "revoke_principal_sessions":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_oidc = (not is_tool) and (wf_cp_cur in ("identity.oidc.unlink_user", "identity.oidc.revoke_sessions"))
            disp_res = await self.revoke_principal_sessions(
                principal_id=str(resolved_params.get("principal_id") or resolved_params.get("target_principal_id") or ""),
                _t1_authorized=is_t1_oidc,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "oidc_create_invite":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_inv = (not is_tool) and (wf_cp_cur == "identity.invite.create")
            disp_res = await self.oidc_create_invite(
                role_id=resolved_params.get("role_id"),
                expires_in_hours=resolved_params.get("expires_in_hours"),
                allowed_email=resolved_params.get("allowed_email"),
                room_ids=resolved_params.get("room_ids"),
                note=resolved_params.get("note"),
                _t1_authorized=is_t1_inv,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "oidc_list_invites":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_inv = (not is_tool) and (wf_cp_cur == "identity.invite.list")
            disp_res = await self.oidc_list_invites(
                limit=resolved_params.get("limit"),
                _t1_authorized=is_t1_inv,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "workflow" and action_name == "oidc_revoke_invite":
            wf_cp_cur = str(run_state.get("class_path") or run_state.get("workflow_class_path") or "").strip()
            is_t1_inv = (not is_tool) and (wf_cp_cur == "identity.invite.revoke")
            disp_res = await self.oidc_revoke_invite(
                invite_id=resolved_params.get("invite_id"),
                _t1_authorized=is_t1_inv,
                _caller_principal=run_state.get("principal"),
            )
        elif target_substrate == "database" and action_name in ("apply_verified_pack", "uninstall_verified_pack"):
            raise CapabilityDeniedException(
                f"[1003] Direct workflow dispatch to internal pack database action '{action_name}' is forbidden."
            )
        elif target_substrate == "inference" and action_name == "generate":
            disp_res = await self._dispatch_inference_generate(
                prompt=str(resolved_params.get("prompt") or ""),
                model_profile=str(resolved_params.get("model_profile") or resolved_params.get("profile") or "default"),
                sampling_params=resolved_params.get("sampling_params"),
                timeout=float(step.get("timeout") or 180.0),
                principal=run_state.get("principal"),
                room_id=str(resolved_params.get("room_id") or (run_state.get("context") or {}).get("room_id") or "").strip() or None,
                workflow_class_path=str(run_state.get("class_path") or "").strip() or None,
            )
        else:
            target_sock = self._resolve_substrate_socket(target_substrate)
            if not os.path.exists(target_sock):
                raise DriverError(f"Substrate socket for '{target_substrate}' not found at {target_sock}")
            client = UdsClient(target_sock, timeout=float(step.get("timeout") or 60.0))
            try:
                disp_res = await client.call(action_name, resolved_params)
            finally:
                await client.close()

        if target_substrate == "workflow" and action_name in ("trigger_run", "run", "execute"):
            step_output = self._project_subworkflow_output(disp_res)
        else:
            step_output = disp_res.get("data", disp_res) if isinstance(disp_res, dict) else disp_res

        step_record = StepOutput(step_output)
        raw_p = step.get("params")
        out_key = step.get("output_key") or (raw_p.get("output_key") if isinstance(raw_p, dict) else None)
        if out_key:
            step_record[out_key] = step_output
            ctx["run"]["context"][out_key] = step_output
            ctx[out_key] = step_output
        ctx["steps"][nid] = step_record
        run_state["step_log"].append({
            "step_id": nid,
            "type": "service_dispatch",
            "status": "completed",
            "action": f"{target_substrate}.{action_name}",
            "output": step_output,
            "timestamp": time.time(),
        })

    async def _node_workflow_call(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        """Executes a child workflow with strict encapsulation and clean output projection."""
        ctx = run_state["context"]
        raw_p = step.get("params") if isinstance(step.get("params"), dict) else {}
        raw_target = (
            step.get("class_path")
            or step.get("tag_or_id")
            or step.get("workflow")
            or step.get("workflow_tag")
            or step.get("workflow_id")
            or raw_p.get("class_path")
            or raw_p.get("tag_or_id")
            or raw_p.get("workflow")
            or raw_p.get("workflow_tag")
            or raw_p.get("workflow_id")
            or ""
        )
        tag_or_id = str(self._interpolate_string(str(raw_target), ctx) or "").strip()
        if not tag_or_id:
            raise InvalidParamsError(f"Step '{nid}' missing target workflow ('class_path' or 'tag_or_id') for workflow_call")

        explicit_context = step.get("context") is not None
        raw_context = (
            step.get("context")
            if explicit_context
            else (step.get("inputs") if step.get("inputs") is not None else step.get("params", {}))
        )
        resolved_context = self._interpolate_value(raw_context, ctx)
        if isinstance(resolved_context, str) and resolved_context.strip().startswith("{"):
            try:
                resolved_context = json.loads(resolved_context)
            except Exception:
                pass
        if not isinstance(resolved_context, dict):
            resolved_context = {"input": resolved_context}
        else:
            resolved_context = dict(resolved_context)
            if isinstance(resolved_context.get("context"), dict) and all(
                k in ("context", "class_path", "tag_or_id", "workflow", "workflow_tag", "workflow_id", "detached", "background", "sync", "output_key")
                for k in resolved_context
            ):
                resolved_context = dict(resolved_context["context"])
            elif not explicit_context:
                for meta_k in ("class_path", "tag_or_id", "workflow", "workflow_tag", "workflow_id", "detached", "background", "sync", "output_key"):
                    resolved_context.pop(meta_k, None)

        parent_room_id = ctx.get("room_id")
        if isinstance(parent_room_id, str) and parent_room_id.strip():
            child_room_id = resolved_context.get("room_id")
            if child_room_id is None or (isinstance(child_room_id, str) and not child_room_id.strip()):
                resolved_context["room_id"] = parent_room_id.strip()

        is_detached = (
            step.get("detached") is True
            or step.get("background") is True
            or (isinstance(step.get("params"), dict) and (step["params"].get("detached") is True or step["params"].get("background") is True))
            or (isinstance(step.get("inputs"), dict) and (step["inputs"].get("detached") is True or step["inputs"].get("background") is True))
        )

        disp_res = await self.trigger_run(
            tag_or_id=tag_or_id,
            context=resolved_context,
            caller=f"workflow:{run_id}",
            _parent_run_id=run_id,
            sync=not is_detached,
            background=is_detached,
            _caller_pack_ctx=run_state.get("sealed_pack_ctx"),
        )
        if isinstance(disp_res, dict) and disp_res.get("status") in ("waiting_approval", "awaiting_approval"):
            run_state["status"] = "waiting_approval"
            run_state["awaiting_step"] = nid
            run_state["suspended_step_id"] = nid
            run_state["waiting_on_child_run_id"] = disp_res.get("run_id")
            if disp_res.get("approval_id"):
                run_state["approval_id"] = disp_res["approval_id"]
            raise ApprovalRequiredException(
                f"Child workflow '{disp_res.get('run_id')}' suspended in {disp_res['status']}"
            )

        step_output = self._project_subworkflow_output(disp_res)

        step_record = StepOutput(step_output)
        out_key = step.get("output_key") or (raw_p.get("output_key") if isinstance(raw_p, dict) else None)
        if out_key:
            step_record[out_key] = step_output
            ctx["run"]["context"][out_key] = step_output
            ctx[out_key] = step_output
        ctx["steps"][nid] = step_record
        run_state["step_log"].append({
            "step_id": nid,
            "type": "workflow_call",
            "status": "completed",
            "target": tag_or_id,
            "output": step_output,
            "timestamp": time.time(),
        })

    async def _node_transform(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
        template = step.get("template") or step.get("string_template") or params.get("template") or params.get("string_template")
        mapping = step.get("mapping") or step.get("data") or params.get("mapping") or params.get("data")
        operations = step.get("operations") or step.get("ops") or params.get("operations")
        pipeline = step.get("pipeline") or params.get("pipeline")
        out_key = step.get("output_key") or params.get("output_key") or "transformed"

        if template is not None:
            res_val: Any = self._interpolate_string(template, ctx)
        elif mapping is not None:
            res_val = self._interpolate_value(mapping, ctx)
        elif pipeline is not None:
            res_val = self._execute_transform_operations(pipeline, ctx)
        elif isinstance(operations, list):
            res_val = self._execute_transform_operations(operations, ctx)
        else:
            res_val = self._interpolate_value(params, ctx)

        step_record = StepOutput(res_val)
        if out_key:
            step_record[out_key] = res_val
        ctx["steps"][nid] = step_record
        ctx["run"]["context"][out_key] = res_val
        ctx[out_key] = res_val
        run_state["step_log"].append({
            "step_id": nid,
            "type": "transform",
            "status": "completed",
            "output": res_val,
            "timestamp": time.time(),
        })

    async def _node_switch(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> list[str]:
        """Selects branch target(s). flow=break (default) activates the first match; otherwise all matches."""
        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
        eval_mode = step.get("mode") or params.get("mode") or "distinct"
        flow_mode = step.get("flow") or params.get("flow") or "break"
        cases = step.get("cases") or params.get("cases") or []
        default_branch = step.get("default") or params.get("default")

        matched: list[str] = []
        if eval_mode == "classic":
            test_expr = step.get("expression") or step.get("input") or params.get("expression") or params.get("input") or ""
            test_val = self._evaluate_condition(test_expr, ctx) if test_expr else None
            for c in cases:
                target_dest = c.get("target") or c.get("then")
                match_val = c.get("match") or c.get("val") or c.get("value")
                op = (c.get("operator") or c.get("op") or "eq").lower()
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
                    matched.append(target_dest)
                    if flow_mode == "break":
                        break
        else:
            for c in cases:
                target_dest = c.get("target") or c.get("then")
                c_expr = c.get("expression") or c.get("cond") or ""
                if target_dest and self._evaluate_condition(c_expr, ctx):
                    matched.append(target_dest)
                    if flow_mode == "break":
                        break

        selected = matched[:1] if flow_mode == "break" else matched
        if not selected and default_branch:
            selected = [default_branch]
        selected_branch = selected[0] if selected else None

        ctx["steps"][nid] = StepOutput({
            "selected_branch": selected_branch,
            "selected_branches": selected,
            "matched_branches": matched,
            "mode": eval_mode,
        })
        run_state["step_log"].append({
            "step_id": nid,
            "type": "switch",
            "status": "completed",
            "selected_branch": selected_branch,
            "matched_branches": matched,
            "timestamp": time.time(),
        })
        return selected

    async def _node_condition(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> list[str]:
        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
        expr = step.get("expression") or params.get("expression") or ""
        cond_res = self._evaluate_condition(expr, ctx)
        if cond_res:
            branch = step.get("on_true") or step.get("then") or params.get("on_true") or params.get("then")
        else:
            branch = step.get("on_false") or step.get("else") or params.get("on_false") or params.get("else")
        ctx["steps"][nid] = StepOutput({"result": cond_res, "selected_branch": branch})
        run_state["step_log"].append({
            "step_id": nid,
            "type": "condition",
            "status": "completed",
            "result": cond_res,
            "selected_branch": branch,
            "timestamp": time.time(),
        })
        return [branch] if branch else []

    async def _node_bus_publish(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
        channel = str(self._interpolate_string(step.get("channel") or params.get("channel", ""), ctx) or "")
        if not channel:
            raise InvalidParamsError(f"bus_publish step '{nid}' resolved an empty channel")
        resolved_message = self._interpolate_value(step.get("message") or step.get("payload") or params.get("message") or params.get("payload", {}), ctx)
        payload_str = resolved_message if isinstance(resolved_message, str) else json.dumps(resolved_message, default=str)

        if self.bus and hasattr(self.bus, "publish"):
            pub_fn = getattr(self.bus, "publish")
            if asyncio.iscoroutinefunction(pub_fn):
                await pub_fn(channel, payload_str)
            else:
                pub_fn(channel, payload_str)
            logger.info("Step %s published to %s", nid, channel)
            step_output = {"published": True, "channel": channel}
        else:
            logger.warning("Step %s skipped bus publish: bus unavailable", nid)
            step_output = {"published": False, "channel": channel, "error": "bus_unavailable"}

        ctx["steps"][nid] = StepOutput(step_output)
        run_state["step_log"].append({
            "step_id": nid,
            "type": "bus_publish",
            "status": "completed",
            "output": step_output,
            "timestamp": time.time(),
        })

    async def _node_cognitive_turn(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        await self._step_cognitive_turn(step, run_state, run_id=run_id, step_id=nid)

    async def _node_approval_gate(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        ctx = run_state.get("context", {}) if isinstance(run_state.get("context"), dict) else {}
        raw_params = step.get("params") if isinstance(step.get("params"), dict) else {}
        resolved_params = self._interpolate_value(raw_params, ctx) if raw_params else {}
        if not isinstance(resolved_params, dict):
            resolved_params = {"preview": resolved_params}
        action_raw = step.get("action") or resolved_params.get("action") or "workflow.advance"
        action_name = str(self._interpolate_value(action_raw, ctx) or "workflow.advance")
        reason_raw = step.get("reason") or resolved_params.get("reason") or step.get("preview") or ""
        reason_text = str(self._interpolate_value(reason_raw, ctx) or "").strip()
        if reason_text and "reason" not in resolved_params:
            resolved_params = {**resolved_params, "reason": reason_text}
        target_role = str(self._interpolate_value(step.get("target_role") or "admin", ctx) or "admin").strip() or "admin"

        principal = run_state.get("principal") if isinstance(run_state.get("principal"), dict) else {}
        requester_pid = str(principal.get("principal_id") or run_state.get("caller") or "system").strip()
        persona_pid = str(principal.get("persona_principal_id") or requester_pid).strip()
        canonical_json = json.dumps(resolved_params, sort_keys=True, separators=(",", ":"), default=str)
        param_hash = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
        approval_id = f"appr_{uuid.uuid4().hex[:12]}"
        now_ts = time.time()

        db_sock = self._resolve_substrate_socket("database")
        if os.path.exists(db_sock):
            db_client = UdsClient(db_sock, timeout=5.0)
            try:
                await db_client.call("execute", {
                    "query": """
                        INSERT INTO workflow_approvals (
                            approval_id, run_id, step_id, requester_principal,
                            target_role, action, invocation_params, param_hash,
                            status, created_at
                        ) VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, 'pending', $9)
                        ON CONFLICT (approval_id) DO NOTHING;
                    """,
                    "params": [
                        approval_id, run_id, nid, requester_pid,
                        target_role, action_name, canonical_json, param_hash, now_ts,
                    ],
                })
            except Exception as exc:
                logger.warning("Failed persisting approval_gate ticket '%s': %s", approval_id, exc)
            finally:
                await db_client.close()

        r_ctx = (ctx.get("run") or {}).get("context") if isinstance(ctx.get("run"), dict) else {}
        target_room_id = ctx.get("room_id") or (r_ctx.get("room_id") if isinstance(r_ctx, dict) else None)
        approval_payload = {
            "approval_id": approval_id,
            "run_id": run_id,
            "step_id": nid,
            "room_id": target_room_id,
            "action": action_name,
            "preview": reason_text or self._build_approval_preview(action_name, resolved_params),
            "requester_principal": requester_pid,
            "persona_principal_id": persona_pid,
            "target_role": target_role,
            "param_hash": param_hash,
            "status": "pending",
            "created_at": now_ts,
        }
        try:
            await self._broadcast_ui_event("workflow:approval:pending", approval_payload)
        except Exception as b_exc:
            logger.warning("Failed broadcasting workflow:approval:pending for '%s': %s", approval_id, b_exc)

        run_state["status"] = "awaiting_approval"
        run_state["awaiting_step"] = nid
        run_state["suspended_step_id"] = nid
        run_state["approval_id"] = approval_id
        run_state["step_log"].append({
            "step_id": nid,
            "type": "approval_gate",
            "status": "awaiting_approval",
            "action": action_name,
            "approval_id": approval_id,
            "timestamp": now_ts,
        })

    async def _node_ephemeral_state(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        if self.state is None:
            try:
                from substrate.ekv.drivers.redis_state_driver import RedisStateDriver
                self.state = RedisStateDriver(url=self._state_url)
                if hasattr(self.state, "connect") and asyncio.iscoroutinefunction(self.state.connect):
                    await self.state.connect()
            except Exception as init_err:
                logger.error("Failed to lazily initialize RedisStateDriver: %s", init_err)
                raise DriverError(f"Ephemeral state driver unavailable: {init_err}") from init_err

        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
        op = (step.get("op") or params.get("op") or "hset").lower()
        raw_key = step.get("key") or params.get("key") or ""
        raw_field = step.get("field") or params.get("field") or ""
        raw_val = step.get("value") if "value" in step else params.get("value")
        raw_batch = step.get("batch_items") or params.get("batch_items")
        raw_ttl = step.get("ttl") or params.get("ttl") or params.get("ex")
        out_key = step.get("output_key") or params.get("output_key") or "state_result"

        key = str(self._interpolate_string(raw_key, ctx)) if raw_key else ""
        field = str(self._interpolate_string(raw_field, ctx)) if raw_field else ""
        batch_items = self._interpolate_value(raw_batch, ctx) if raw_batch else None
        val = self._interpolate_value(raw_val, ctx) if raw_val is not None else None

        # Enforce EKV domain write-ownership before executing state operations
        self._enforce_ekv_domain_ownership(op, key, run_state.get("workflow_domain"), batch_items=batch_items)

        res_val: Any = None
        if batch_items and isinstance(batch_items, list):
            count = 0
            field_tmpl = step.get("batch_field") or params.get("batch_field")
            val_tmpl = step.get("batch_value") or params.get("batch_value")
            for item in batch_items:
                item_ctx = copy.deepcopy(ctx)
                item_ctx["item"] = item
                i_field = str(self._interpolate_string(field_tmpl, item_ctx)) if field_tmpl else (item.get("field") or item.get("key") or "")
                i_val = self._interpolate_value(val_tmpl, item_ctx) if val_tmpl else (item.get("value") or item.get("val") or "")
                i_val = json.dumps(i_val) if isinstance(i_val, (dict, list)) else str(i_val)
                if op == "hset" and key and i_field:
                    await self.state.hset(key, i_field, i_val)
                    count += 1
                elif op == "set" and i_field:
                    self._enforce_ekv_domain_ownership(op, i_field, run_state.get("workflow_domain"))
                    await self.state.set(i_field, i_val)
                    count += 1
            res_val = {"count": count, "status": "ok"}
        else:
            val_str = json.dumps(val) if isinstance(val, (dict, list)) else (str(val) if val is not None else "")
            if op == "hset":
                res_val = await self.state.hset(key, field, val_str)
            elif op == "hget":
                raw_out = await self.state.hget(key, field)
                try:
                    res_val = json.loads(raw_out) if raw_out is not None else None
                except (ValueError, TypeError):
                    res_val = raw_out
            elif op == "hgetall":
                res_val = await self.state.hgetall(key)
            elif op in ("hdel", "hdel_field"):
                res_val = await self.state.hdel(key, field)
            elif op == "set":
                ttl_val = int(raw_ttl) if raw_ttl else None
                res_val = await self.state.set(key, val_str, ex=ttl_val)
            elif op == "get":
                raw_out = await self.state.get(key)
                try:
                    res_val = json.loads(raw_out) if raw_out is not None else None
                except (ValueError, TypeError):
                    res_val = raw_out
            elif op == "getdel":
                raw_out = await self.state.getdel(key)
                try:
                    res_val = json.loads(raw_out) if raw_out is not None else None
                except (ValueError, TypeError):
                    res_val = raw_out
            elif op in ("del", "del_key", "delete"):
                res_val = await self.state.del_key(key)
            elif op == "expire":
                ttl_val = int(raw_ttl) if raw_ttl else 3600
                res_val = await self.state.expire(key, ttl_val)
            elif op in ("incr", "increment"):
                raw_amt = step.get("amount") if "amount" in step else (params.get("amount") if "amount" in params else (raw_val if raw_val is not None else 1))
                amt_val = self._interpolate_value(raw_amt, ctx)
                try:
                    amt = int(amt_val)
                except (ValueError, TypeError):
                    amt = 1
                res_val = await self.state.incr(key, amt)
            elif op == "keys":
                raw_pat = step.get("pattern") or params.get("pattern") or raw_key
                pat = str(self._interpolate_string(raw_pat, ctx)) if raw_pat else "*"
                res_val = await self.state.keys(pat)
            elif op == "keys_ttl":
                raw_pat = step.get("pattern") or params.get("pattern") or raw_key
                pat = str(self._interpolate_string(raw_pat, ctx)) if raw_pat else "*"
                matched_keys = await self.state.keys(pat)
                ttl_map: dict[str, dict[str, Any]] = {}
                for mk in sorted(matched_keys or ()):
                    t_sec = await self.state.ttl(mk)
                    if t_sec is not None and int(t_sec) > 0:
                        raw_v = await self.state.get(mk)
                        ttl_map[mk] = {"ttl": int(t_sec), "value": raw_v or ""}
                res_val = ttl_map
            elif op == "sadd":
                res_val = await self.state.sadd(key, val_str) if val_str else 0
            elif op == "srem":
                res_val = await self.state.srem(key, val_str) if val_str else 0
            elif op == "smembers":
                members = await self.state.smembers(key)
                res_val = sorted(str(m) for m in (members or ()))
            elif op == "sismember":
                res_val = bool(await self.state.sismember(key, val_str)) if val_str else False
            else:
                raise InvalidParamsError(f"Unsupported ephemeral_state op '{op}'")

        step_record = StepOutput(res_val)
        if out_key:
            step_record[out_key] = res_val
            ctx["run"]["context"][out_key] = res_val
            ctx[out_key] = res_val
        ctx["steps"][nid] = step_record
        run_state["step_log"].append({
            "step_id": nid,
            "type": "ephemeral_state",
            "status": "completed",
            "op": op,
            "key": key,
            "output": res_val,
            "timestamp": time.time(),
        })

    async def _node_break(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        run_state["step_log"].append({"step_id": nid, "type": "break", "status": "completed", "timestamp": time.time()})
        raise LoopBreak()

    async def _node_continue(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        run_state["step_log"].append({"step_id": nid, "type": "continue", "status": "completed", "timestamp": time.time()})
        raise LoopContinue()

    def _validate_fs_path(
        self,
        target_path: str,
        mode: str = "read",
        *,
        allow_caddy_write: bool = False,
    ) -> str:
        """
        Validates target path against isolation policies:
        - Reads/exists/list: allowed anywhere within /data or /tmp.
        - Writes/deletes/mkdir/append: strictly restricted to self.writable_paths
          (or /data/caddy solely when allow_caddy_write=True for locked http.caddy.launch).
        """
        if not target_path or not isinstance(target_path, str):
            raise InvalidParamsError("Target file path must be a non-empty string.")

        real_target = os.path.realpath(target_path)

        if mode in ("read", "list", "exists", "search"):
            for allowed_root in ("/data", "/tmp"):
                try:
                    if os.path.commonpath([allowed_root, real_target]) == allowed_root:
                        return real_target
                except ValueError:
                    continue
            raise PermissionError(f"Access denied: '{target_path}' is outside readable roots (/data, /tmp)")

        if mode in ("write", "delete", "mkdir", "append"):
            allowed_writes = list(self.writable_paths)
            if allow_caddy_write:
                caddy_root = os.path.realpath("/data/caddy")
                if caddy_root not in allowed_writes:
                    allowed_writes.append(caddy_root)
            for wp in allowed_writes:
                try:
                    if os.path.commonpath([wp, real_target]) == wp:
                        return real_target
                except ValueError:
                    continue
            raise PermissionError(
                f"PermissionError: Path '{target_path}' is outside declared writable_paths: {self.writable_paths}"
            )

        raise ValueError(f"Unknown file operation mode: {mode}")

    async def _node_file_op(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        """Executes sandboxed file operations (read, write, list, exists, search, mkdir, delete)."""
        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}

        op = str(step.get("op") or params.get("op") or "read").lower()
        raw_path = step.get("path") or params.get("path") or ""
        target_path = str(self._interpolate_string(raw_path, ctx) or "")
        encoding = step.get("encoding") or params.get("encoding") or "utf-8"
        out_key = step.get("output_key") or params.get("output_key") or "fs_result"

        principal = run_state.get("principal") if isinstance(run_state.get("principal"), dict) else {}
        caller_role = str(principal.get("role_id") or principal.get("role") or "").strip().lower()
        caller_pid = str(principal.get("principal_id") or "").strip()
        wf_domain = str(run_state.get("workflow_domain") or "").strip().lower()
        wf_cp = str(run_state.get("class_path") or "").strip()
        allow_caddy_write = bool(
            (run_state.get("workflow_is_locked") is True or run_state.get("is_locked") is True)
            and wf_domain in ("http", "system")
            and wf_cp == "http.caddy.launch"
            and (caller_role == "admin" or caller_pid == "system")
        )
        valid_path = self._validate_fs_path(target_path, mode=op, allow_caddy_write=allow_caddy_write)
        res_val: Any = None

        if op == "read":
            max_bytes = int(step.get("max_bytes") or params.get("max_bytes") or 1048576)
            raw_tail = step.get("tail_lines") if "tail_lines" in step else params.get("tail_lines")
            if not os.path.exists(valid_path):
                raise FileNotFoundError(f"File not found: {valid_path}")
            if raw_tail is not None and str(raw_tail).strip() != "":
                from collections import deque
                tail_n = max(1, min(int(self._interpolate_value(raw_tail, ctx) or 10), 2000))
                with open(valid_path, "r", encoding=encoding, errors="replace") as f:
                    res_val = "\n".join(ln.rstrip("\r\n") for ln in deque(f, maxlen=tail_n))
            else:
                with open(valid_path, "r", encoding=encoding, errors="replace") as f:
                    res_val = f.read(max_bytes)

        elif op == "search":
            def _sget(key: str, default: Any = None) -> Any:
                raw_v = step.get(key) if key in step else params.get(key, default)
                return self._interpolate_value(raw_v, ctx) if raw_v is not None else default

            res_val = sandboxed_search_files(
                valid_path,
                query=str(_sget("query", "") or ""),
                mode=str(_sget("mode", "text") or "text"),
                globs=_sget("globs"),
                element_tags=_sget("element_tags"),
                lookup_globs=_sget("lookup_globs"),
                lookup_column=str(_sget("lookup_column", "English") or "English"),
                limit=int(_sget("limit", 10) or 10),
                category=_sget("category"),
                default_categories=_sget("default_categories"),
            )

        elif op in ("write", "append"):
            raw_content = step.get("content") if "content" in step else params.get("content", "")
            content = self._interpolate_value(raw_content, ctx)
            if not isinstance(content, str):
                content = json.dumps(content, indent=2)

            os.makedirs(os.path.dirname(valid_path), exist_ok=True)
            mode = "a" if op == "append" else "w"
            with open(valid_path, mode, encoding=encoding) as f:
                f.write(content)
            res_val = {"written_bytes": len(content), "path": valid_path, "status": "ok"}

        elif op == "list":
            if not os.path.exists(valid_path):
                raise FileNotFoundError(f"Directory not found: {valid_path}")
            entries = []
            for item in sorted(os.listdir(valid_path)):
                item_full = os.path.join(valid_path, item)
                entries.append({
                    "name": item,
                    "is_dir": os.path.isdir(item_full),
                    "size": os.path.getsize(item_full) if os.path.isfile(item_full) else 0,
                    "mtime": os.path.getmtime(item_full),
                })
            res_val = entries

        elif op == "exists":
            res_val = {"exists": os.path.exists(valid_path), "is_file": os.path.isfile(valid_path), "is_dir": os.path.isdir(valid_path)}

        elif op == "mkdir":
            os.makedirs(valid_path, exist_ok=True)
            res_val = {"created": valid_path, "status": "ok"}

        elif op == "delete":
            if os.path.exists(valid_path):
                if os.path.isdir(valid_path):
                    import shutil
                    shutil.rmtree(valid_path)
                else:
                    os.unlink(valid_path)
                res_val = {"deleted": valid_path, "status": "ok"}
            else:
                res_val = {"deleted": None, "status": "not_found"}

        else:
            raise InvalidParamsError(f"Unsupported file operation '{op}'")

        step_record = StepOutput(res_val)
        if out_key:
            step_record[out_key] = res_val
            ctx["run"]["context"][out_key] = res_val
            ctx[out_key] = res_val
        ctx["steps"][nid] = step_record
        run_state["step_log"].append({
            "step_id": nid,
            "type": "fs",
            "status": "completed",
            "op": op,
            "path": valid_path,
            "output": res_val,
            "timestamp": time.time(),
        })

    async def _node_fail(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        raw_msg = step.get("error") or step.get("error_message") or step.get("message") or f"Step '{nid}' failed."
        msg = str(self._interpolate_string(raw_msg, run_state["context"]) or raw_msg)
        raw_code = step.get("error_code")
        err_code = (
            self._interpolate_string(raw_code, run_state["context"])
            if isinstance(raw_code, str)
            else raw_code
        )
        code_str = str(err_code).strip() if err_code is not None else ""
        if code_str == "1003":
            exc = CapabilityDeniedException(msg)
            exc.code = 1003
            raise exc
        if code_str == "1004":
            exc = InvalidParamsError(msg)
            exc.code = 1004
            raise exc
        exc = TaskExecutionError(msg)
        if code_str:
            try:
                exc.code = int(code_str)
            except (TypeError, ValueError):
                pass
        raise exc

    _TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")
    _MAX_RETAINED_TERMINAL_RUNS = 16
    _TERMINAL_RUN_TTL_SEC = 120.0

    def _prune_terminal_runs(self, *, keep_run_id: Optional[str] = None) -> int:
        """Evicts expired or excess terminal runs from _active_runs while preserving running/HITL runs."""
        now = time.time()
        terminal_entries: list[tuple[float, str]] = []
        removed = 0
        for rid, st in list(self._active_runs.items()):
            if not isinstance(st, dict):
                self._active_runs.pop(rid, None)
                removed += 1
                continue
            status = str(st.get("status") or "").strip().lower()
            if status not in self._TERMINAL_RUN_STATUSES:
                continue
            st.pop("_graph", None)
            finished_at = st.get("_finished_at")
            if not isinstance(finished_at, (int, float)):
                finished_at = now
                st["_finished_at"] = finished_at
            if rid != keep_run_id and (now - finished_at) >= self._TERMINAL_RUN_TTL_SEC:
                self._active_runs.pop(rid, None)
                removed += 1
                continue
            terminal_entries.append((float(finished_at), rid))

        if len(terminal_entries) > self._MAX_RETAINED_TERMINAL_RUNS:
            terminal_entries.sort(key=lambda item: item[0])
            excess = len(terminal_entries) - self._MAX_RETAINED_TERMINAL_RUNS
            for _, rid in terminal_entries:
                if excess <= 0:
                    break
                if rid == keep_run_id:
                    continue
                if self._active_runs.pop(rid, None) is not None:
                    removed += 1
                    excess -= 1

        if len(self._executed_approval_ids) > 2048:
            self._executed_approval_ids.clear()
        if removed > 0:
            self._release_evicted_memory()
        return removed

    @staticmethod
    def _release_evicted_memory() -> None:
        """Collects cyclic references and trims glibc arenas back to the OS after run eviction."""
        import gc
        gc.collect()
        try:
            import ctypes
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass

    def _finalize_active_run(self, run_id: str, *, immediate: bool = False) -> None:
        """Marks a finished run for immediate eviction (cron/detached/child) or bounded terminal pruning."""
        evicted_self = False
        st = self._active_runs.get(run_id)
        if isinstance(st, dict):
            status = str(st.get("status") or "").strip().lower()
            if status in self._TERMINAL_RUN_STATUSES:
                st.pop("_graph", None)
                st["_finished_at"] = time.time()
                if immediate or st.get("source_surface") == "cron" or st.get("caller") == "cron":
                    evicted_self = self._active_runs.pop(run_id, None) is not None
                    removed = self._prune_terminal_runs()
                    if evicted_self and removed == 0:
                        self._release_evicted_memory()
                    return
        self._prune_terminal_runs(keep_run_id=None if immediate else run_id)

    def _child_run_state(self, parent: dict[str, Any], run_id: str, steps: list[dict[str, Any]], context: dict[str, Any], graph: wg.WorkflowGraph) -> dict[str, Any]:
        child = {
            "run_id": run_id,
            "workflow_id": parent.get("workflow_id"),
            "tag": parent.get("tag"),
            "class_path": parent.get("class_path"),
            "workflow_tier": parent.get("workflow_tier"),
            "workflow_is_locked": bool(parent.get("workflow_is_locked")),
            "caller": parent.get("caller"),
            "source_surface": parent.get("source_surface"),
            "principal": parent.get("principal"),
            "principal_info": parent.get("principal_info"),
            "workflow_domain": parent.get("workflow_domain"),
            "status": "running",
            "current_step_index": 0,
            "steps": steps,
            "context": context,
            "step_log": [],
            "error": None,
            "_graph": graph,
        }
        self._active_runs[run_id] = child
        return child

    async def _node_loop(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> None:
        """
        Legacy collection loop container (deprecated; prefer native back-edge cycles).
        Its body is scheduled by the same graph engine, one sub-graph run per item.
        """
        ctx = run_state["context"]
        params = step.get("params", {}) if isinstance(step.get("params"), dict) else {}
        raw_items = step.get("items") or params.get("items")
        raw_range = step.get("range") or params.get("range")
        raw_count = step.get("count") or params.get("count")
        item_var = step.get("item_var", "item")
        index_var = step.get("index_var", "idx")
        sub_steps = self._validate_dag_schema({"steps": step.get("steps", [])}, f"{nid}.steps")
        try:
            body_graph = wg.compile_graph(sub_steps, step.get("max_iterations"))
        except wg.GraphCompileError as exc:
            raise InvalidParamsError(f"Malformed loop body in '{nid}': {exc}") from exc

        items: list[Any] = []
        if raw_items is not None:
            val = self._interpolate_value(raw_items, ctx)
            if isinstance(val, dict) and isinstance(val.get("output"), list):
                items = val["output"]
            elif isinstance(val, str) and val.strip().startswith("["):
                try:
                    items = json.loads(val)
                except Exception:
                    items = []
            elif isinstance(val, list):
                items = val
            elif isinstance(val, (dict, set, tuple)):
                items = list(val)
        elif raw_range is not None:
            r = self._interpolate_value(raw_range, ctx)
            if isinstance(r, dict):
                items = list(range(int(r.get("start", 0)), int(r.get("stop", 0)), int(r.get("step", 1))))
        elif raw_count is not None:
            items = list(range(int(self._interpolate_value(raw_count, ctx))))

        results: list[Any] = []
        broke_early = False
        for loop_idx, it_val in enumerate(items):
            if isinstance(it_val, str) and it_val.strip().startswith("{"):
                try:
                    it_val = json.loads(it_val)
                except Exception:
                    pass
            if isinstance(it_val, dict):
                for _k, _v in list(it_val.items()):
                    if isinstance(_v, str) and _v.strip().startswith(("{", "[")):
                        try:
                            it_val[_k] = json.loads(_v)
                        except Exception:
                            pass
            pre_steps = ctx.get("steps") if isinstance(ctx.get("steps"), dict) else {}
            iter_ctx = {k: v for k, v in ctx.items() if k != "steps"}
            if isinstance(ctx.get("run"), dict):
                iter_ctx["run"] = dict(ctx["run"])
            iter_ctx["steps"] = dict(pre_steps)
            iter_ctx[item_var] = it_val
            iter_ctx[index_var] = loop_idx
            child = self._child_run_state(run_state, f"{run_id}_loop_{nid}_{loop_idx}", sub_steps, iter_ctx, body_graph)
            try:
                await self._run_graph(child["run_id"], child, loop_body=True, persist=False)
            except LoopBreak:
                broke_early = True
            except LoopContinue:
                pass
            finally:
                if child.get("status") not in ("awaiting_approval", "waiting_approval"):
                    self._active_runs.pop(child["run_id"], None)
            body_steps = {
                k: v
                for k, v in iter_ctx.get("steps", {}).items()
                if k not in pre_steps or v is not pre_steps.get(k)
            }
            results.append(body_steps)
            for k, v in iter_ctx.items():
                if k not in (item_var, index_var, "steps", "graph"):
                    ctx[k] = v
            if broke_early:
                break

        ctx["steps"][nid] = StepOutput({"iterations": len(results), "broke_early": broke_early, "output": results})
        run_state["step_log"].append({
            "step_id": nid,
            "type": "loop",
            "status": "completed",
            "iterations": len(results),
            "timestamp": time.time(),
        })

    async def _node_scope(self, run_id: str, run_state: dict[str, Any], step: dict[str, Any], nid: str) -> list[str]:
        """Resilient retry boundary. Body is a sub-graph; on exhaustion activates `on_failure`."""
        ctx = run_state["context"]
        policy = step.get("policy", {}) or {}
        retry_cfg = policy.get("retry", {}) or {}
        max_attempts = int(retry_cfg.get("max_attempts", 1))
        backoff_mode = retry_cfg.get("backoff", "constant")
        factor = float(retry_cfg.get("factor", 1.0))
        delay = float(retry_cfg.get("delay", 0.5))
        on_failure = step.get("on_failure") or policy.get("on_failure")
        sub_steps = self._validate_dag_schema({"steps": step.get("steps", [])}, f"{nid}.steps")
        try:
            body_graph = wg.compile_graph(sub_steps, step.get("max_iterations"))
        except wg.GraphCompileError as exc:
            raise InvalidParamsError(f"Malformed scope body in '{nid}': {exc}") from exc

        snapshot = copy.deepcopy(ctx)
        last_error: Optional[Exception] = None
        attempt = 0
        while attempt < max_attempts:
            attempt += 1
            child_ctx = copy.deepcopy(snapshot)
            child = self._child_run_state(run_state, f"{run_id}_scope_{nid}_att_{attempt}", sub_steps, child_ctx, body_graph)
            try:
                await self._run_graph(child["run_id"], child, persist=False)
            except Exception as exc:
                last_error = exc
                logger.warning("Scope '%s' attempt %d failed: %s", nid, attempt, exc)
                if attempt < max_attempts:
                    await asyncio.sleep(delay * (factor ** (attempt - 1)) if backoff_mode == "exponential" else delay)
                continue
            finally:
                if child.get("status") not in ("awaiting_approval", "waiting_approval"):
                    self._active_runs.pop(child["run_id"], None)
            for k, v in child_ctx.get("steps", {}).items():
                ctx["steps"][k] = v
            ctx["steps"][nid] = StepOutput({"status": "completed", "attempts": attempt})
            run_state["step_log"].append({
                "step_id": nid, "type": "scope", "status": "completed", "attempts": attempt, "timestamp": time.time(),
            })
            return []

        if on_failure:
            logger.info("Scope '%s' exhausted retries, activating fallback '%s'", nid, on_failure)
            ctx["steps"][nid] = StepOutput({"status": "failed", "attempts": attempt, "error": str(last_error)})
            run_state["step_log"].append({
                "step_id": nid, "type": "scope", "status": "failed_over", "attempts": attempt,
                "error": str(last_error), "selected_branch": on_failure, "timestamp": time.time(),
            })
            return [on_failure]
        raise TaskExecutionError(f"Scope '{nid}' failed after {max_attempts} attempts: {last_error}")


    def _get_active_substrates_dict(self) -> dict[str, str]:
        """Returns mapping of active substrate name to its summary description."""
        return {
            "hypervisor": "Manages containers, host telemetry, and node lifecycle",
            "workflow": "Orchestrates and executes DAG/DCG workflows, active runs, and catalogs",
            "database": "Datastore access, relational queries, and schema state",
            "inference": "Model generation, profiles, and parameter controls",
        }

    @staticmethod
    def _extract_schema_properties(schema: Any) -> list[str]:
        """Extracts declared property names from JSON schema, flat dict, or list representation."""
        if not schema:
            return []
        if isinstance(schema, dict):
            if isinstance(schema.get("properties"), dict):
                return list(schema["properties"].keys())
            if "type" in schema and schema["type"] != "object":
                return []
            return [
                k for k in schema.keys()
                if k not in ("type", "required", "title", "description", "$schema", "additionalProperties", "definitions", "$defs")
            ]
        elif isinstance(schema, list):
            props = []
            for item in schema:
                if isinstance(item, dict) and "name" in item:
                    props.append(str(item["name"]))
                elif isinstance(item, str):
                    props.append(item)
            return props
        return []

    def _normalize_slash_args(self, context: dict[str, Any], input_schema: Any) -> None:
        """
        Tokenizes context['command_args'] and maps positional/named tokens into context
        based on the target workflow's declared input_schema.
        """
        raw_args = context.get("command_args")
        if not isinstance(raw_args, str) or not raw_args.strip():
            return
        raw_args = raw_args.strip()
        try:
            tokens = shlex.split(raw_args)
        except ValueError:
            tokens = raw_args.split()
        if not tokens:
            return

        if "args" not in context:
            context["args"] = tokens
        for i, tok in enumerate(tokens[:10]):
            if f"arg{i}" not in context:
                context[f"arg{i}"] = tok
        for tok in tokens:
            if "=" in tok:
                k, v = tok.split("=", 1)
                if k.isidentifier() and k not in context:
                    context[k] = v

        declared_keys = self._extract_schema_properties(input_schema)
        if len(declared_keys) == 1:
            prop = declared_keys[0]
            if prop not in context:
                context[prop] = tokens[0] if len(tokens) == 1 else raw_args
        elif len(declared_keys) > 1:
            for i, prop in enumerate(declared_keys):
                if i < len(tokens) and prop not in context:
                    context[prop] = tokens[i]

    def _extract_declarative_output(
        self,
        target_return_state: dict[str, Any],
        dag_definition: Optional[dict[str, Any]],
    ) -> Any:
        """
        Extracts declarative output payload when the workflow has opted in via a non-empty output_schema.
        Enforces Guard 1: if output_schema is empty/absent, returns None.
        """
        if not dag_definition:
            return None
        output_schema = dag_definition.get("output_schema")
        declared_keys = self._extract_schema_properties(output_schema)
        if not declared_keys:
            return None

        ctx = target_return_state.get("context", {})

        # 1. Check top-level context result / results dictionaries
        res_val = ctx.get("result") or ctx.get("results")
        if isinstance(res_val, dict):
            for k in declared_keys:
                if k in res_val and res_val[k] is not None:
                    return res_val[k]

        # 2. Check direct context variables
        for k in declared_keys:
            if k in ctx and ctx[k] is not None:
                return ctx[k]

        # 3. Check workflow step outputs in reverse (Guard 1)
        steps_dict = ctx.get("steps", {})
        if isinstance(steps_dict, dict):
            for sid, step_rec in reversed(list(steps_dict.items())):
                s_out = step_rec.get("output") if isinstance(step_rec, dict) else step_rec
                if isinstance(s_out, dict):
                    for k in declared_keys:
                        if k in s_out and s_out[k] is not None:
                            return s_out[k]
                    nested_res = s_out.get("result") or s_out.get("results")
                    if isinstance(nested_res, dict):
                        for k in declared_keys:
                            if k in nested_res and nested_res[k] is not None:
                                return nested_res[k]
                    elif nested_res is not None and ("result" in declared_keys or "results" in declared_keys):
                        return nested_res
                elif s_out is not None and (len(declared_keys) == 1 or "result" in declared_keys or "results" in declared_keys):
                    return s_out

        # 4. If declared_keys includes "result" or "results" and context has that key directly
        if "result" in declared_keys and "result" in ctx and ctx["result"] is not None:
            return ctx["result"]
        if "results" in declared_keys and "results" in ctx and ctx["results"] is not None:
            return ctx["results"]

        return None

    # ── Public Workflow Contract Interface ─────────────────────────

    async def trigger_run(
        self,
        tag_or_id: Optional[str] = None,
        context: Optional[dict[str, Any]] = None,
        caller: str = "uds",
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Initializes and executes a workflow DAG run.
        Resolves DAG strictly from canonical registries (PostgreSQL, /data/workflows, repo).
        Enforces surface restrictions, target-scoped trigger CBAC, and immutable run_state["principal"].
        Returns {"run_id": run_id, "status": status, "output": context}.
        """
        target = (
            tag_or_id
            or kwargs.get("class_path")
            or kwargs.get("workflow_name")
            or kwargs.get("tag")
            or kwargs.get("workflow_id")
        )
        if not target or not isinstance(target, str):
            raise InvalidParamsError("Missing target workflow identifier (tag_or_id, class_path, workflow_name, tag, or workflow_id)")
        target = target.strip()

        run_id = f"run_{uuid.uuid4().hex[:16]}"
        raw_context = dict(context) if isinstance(context, dict) else {}
        if target in ("http.caddy.launch", "wf_http_caddy_launch") and not str(raw_context.get("acme_email") or "").strip():
            env_acme = os.environ.get("FLOCK_CADDY_ACME_EMAIL", "").strip()
            if env_acme:
                raw_context["acme_email"] = env_acme

        # Resolve transport surface from caller provenance
        caller_str = str(caller or "uds").strip()
        if caller_str.startswith("bus:") or caller_str.startswith("stream:"):
            incoming_surface = "bus"
        elif caller_str == "boot" or caller_str.startswith("boot:"):
            incoming_surface = "boot"
        elif caller_str in ("workflow_cron_scheduler", "cron") or caller_str.startswith("cron:"):
            incoming_surface = "cron"
        elif caller_str.startswith("http:") or caller_str == "http":
            incoming_surface = "http"
        elif caller_str in ("edge", "edge_event") or caller_str.startswith("edge:"):
            incoming_surface = "edge"
        elif (
            caller_str in ("uds", "ipc", "system", "workflow")
            or caller_str.startswith("uds:")
            or caller_str.startswith("workflow:")
            or caller_str.startswith("ipc:")
        ):
            incoming_surface = "uds"
        else:
            raise CapabilityDeniedException(
                f"Workflow execution rejected: uncredentialed caller '{caller_str}' is not an authorized transport surface."
            )

        # Determine if this is a child workflow hop
        parent_run_id = str(kwargs.get("_parent_run_id") or "").strip()
        if not parent_run_id and caller_str.startswith("workflow:"):
            parent_run_id = caller_str.split("workflow:", 1)[1].strip()
        is_child_hop = bool(parent_run_id)

        parent_state: Optional[dict[str, Any]] = None
        inherited_principal_info: Optional[dict[str, Any]] = None
        if is_child_hop:
            parent_state = self._active_runs.get(parent_run_id) or self._active_runs.get(str(parent_run_id).split("_loop_")[0])
            if not parent_state and ("_loop_" in parent_run_id or "_scope_" in parent_run_id):
                root_run_id = parent_run_id.split("_loop_")[0].split("_scope_")[0]
                parent_state = self._active_runs.get(root_run_id)
            if not parent_state:
                try:
                    parent_state = await self.get_run_status(parent_run_id)
                except Exception:
                    parent_state = None
            if (
                not isinstance(parent_state, dict)
                or not isinstance(parent_state.get("principal"), dict)
                or not parent_state["principal"].get("principal_id")
            ):
                raise CapabilityDeniedException(
                    f"Child workflow '{target}' rejected: parent run '{parent_run_id}' has no verified principal"
                )
            origin_surf = str(
                parent_state["principal"].get("origin_surface")
                or parent_state.get("source_surface")
                or "uds"
            )
            delegated_author = str(raw_context.get("author_principal_id") or "").strip()
            if (
                origin_surf in ("uds", "bus", "cron")
                and parent_state.get("workflow_domain") in ("gameserver", "system", "identity")
                and delegated_author
                and "{{" not in delegated_author
                and delegated_author != parent_state["principal"].get("principal_id")
            ):
                principal = await self._load_principal_from_db(
                    delegated_author,
                    origin_surface=origin_surf,
                    hop_surface="uds",
                    parent_run_id=parent_run_id,
                )
            else:
                principal = copy.deepcopy(parent_state["principal"])
                principal.setdefault("display_name", principal.get("principal_id"))
                principal.setdefault("npub", str((principal.get("metadata") or {}).get("npub") or ""))
                principal["origin_surface"] = origin_surf
                principal["hop_surface"] = "uds"
                principal["parent_run_id"] = parent_run_id
                if isinstance(parent_state.get("principal_info"), dict) and parent_state["principal_info"]:
                    inherited_principal_info = copy.deepcopy(parent_state["principal_info"])
        else:
            passed_principal = kwargs.get("_principal") or kwargs.get("principal")
            if (
                isinstance(passed_principal, dict)
                and passed_principal.get("principal_id")
                and isinstance(passed_principal.get("capabilities"), list)
                and len(passed_principal["capabilities"]) > 0
            ):
                principal = copy.deepcopy(passed_principal)
                principal.setdefault("display_name", principal.get("principal_id"))
                principal.setdefault("role_id", principal.get("role") or "unknown")
                principal.setdefault("require_approval_for", [])
                principal.setdefault("npub", str((principal.get("metadata") or {}).get("npub") or ""))
                principal["origin_surface"] = incoming_surface
                principal["hop_surface"] = incoming_surface
                principal["parent_run_id"] = None
            else:
                explicit_pid = str(kwargs.get("principal_id") or "").strip()
                if not explicit_pid:
                    if incoming_surface in ("cron", "boot", "workflow") or caller_str in ("system", "uds:idle_sweeper", "workflow_cron_scheduler"):
                        explicit_pid = "system"
                    elif incoming_surface in ("uds", "bus"):
                        msg_dict = raw_context.get("message") if isinstance(raw_context.get("message"), dict) else {}
                        data_dict = raw_context.get("data") if isinstance(raw_context.get("data"), dict) else {}
                        explicit_pid = str(
                            raw_context.get("principal_id")
                            or raw_context.get("author_principal_id")
                            or msg_dict.get("author_principal_id")
                            or data_dict.get("author_principal_id")
                            or raw_context.get("sender")
                            or data_dict.get("sender")
                            or ""
                        ).strip()
                        if not explicit_pid:
                            explicit_pid = "system"
                    elif incoming_surface in ("edge", "http"):
                        explicit_pid = str(
                            raw_context.get("principal_id")
                            or raw_context.get("_edge_principal_id")
                            or ""
                        ).strip()
                if not explicit_pid:
                    raise CapabilityDeniedException(
                        f"Workflow '{target}' rejected on surface '{incoming_surface}': missing verified principal_id"
                    )
                principal = await self._load_principal_from_db(
                    explicit_pid,
                    origin_surface=incoming_surface,
                    hop_surface=incoming_surface,
                    parent_run_id=None,
                )

        # Sanitize context and bind identity fields (Fixes C1 & H3)
        sanitize_surface = "uds" if is_child_hop else str(principal.get("origin_surface") or incoming_surface)
        initial_context = self._sanitize_ingress_context(raw_context, sanitize_surface, principal)
        initial_context["substrates"] = self._get_active_substrates_dict()

        # If a persona_id is targeted in this run's context, intersect caller principal with persona (Fixes R5)
        raw_persona_id = str(
            initial_context.get("persona_id")
            or (initial_context.get("identity", {}).get("principal_id") if isinstance(initial_context.get("identity"), dict) else "")
            or ""
        ).strip()
        if raw_persona_id and "{{" not in raw_persona_id:
            try:
                persona_db = await self._load_principal_from_db(
                    raw_persona_id,
                    origin_surface=str(principal.get("origin_surface") or incoming_surface),
                    hop_surface=str(principal.get("hop_surface") or incoming_surface),
                    parent_run_id=principal.get("parent_run_id"),
                )
                inherited_principal_info = self._intersect_principals(principal, persona_db)
            except Exception as p_exc:
                logger.warning("Failed loading persona principal '%s' in trigger_run: %s", raw_persona_id, p_exc)

        if isinstance(inherited_principal_info, dict) and isinstance(inherited_principal_info.get("require_approval_for"), list):
            cur_appr = principal.get("require_approval_for") if isinstance(principal.get("require_approval_for"), list) else []
            principal["require_approval_for"] = list(dict.fromkeys(list(cur_appr) + list(inherited_principal_info["require_approval_for"])))

        # 1. Resolve DAG definition strictly from canonical registries (Fixes C1)
        dag_definition = await self._resolve_dag(
            target, principal_id=str(principal.get("principal_id") or "").strip()
        )

        # Enforce M2 callee closure / extension_hooks when invoked from a sealed pack caller
        caller_pack_ctx = kwargs.get("_caller_pack_ctx")
        if caller_pack_ctx is None and is_child_hop and isinstance(parent_state, dict):
            caller_pack_ctx = parent_state.get("sealed_pack_ctx")
        if isinstance(caller_pack_ctx, dict):
            callee_cp = str(dag_definition.get("class_path") or "").strip()
            callee_seal = dag_definition.get("_sealed_pack_ctx")
            allowed_hooks = [str(h).strip() for h in (caller_pack_ctx.get("extension_hooks") or []) if str(h).strip()]
            if not matches_extension_hook(callee_cp, allowed_hooks):
                same_pack = (
                    isinstance(callee_seal, dict)
                    and callee_seal.get("pack_id") == caller_pack_ctx.get("pack_id")
                    and callee_seal.get("pack_seq") == caller_pack_ctx.get("pack_seq")
                )
                callee_dom = callee_cp.split(".", 1)[0] if "." in callee_cp else callee_cp
                is_locked_core = bool(
                    callee_dom in CORE_DENIED_DOMAINS
                    and callee_cp != "identity.user"
                    and not callee_cp.startswith("identity.user.")
                    and dag_definition.get("is_locked") is True
                )
                if not (same_pack or is_locked_core):
                    reason = (
                        f"Callee '{callee_cp}' is not sealed under pack "
                        f"'{caller_pack_ctx.get('pack_id')}' seq {caller_pack_ctx.get('pack_seq')} "
                        "and not allowlisted in extension_hooks."
                    )
                    await self._emit_pack_tamper(
                        str(caller_pack_ctx.get("pack_id") or "unknown"),
                        callee_cp or target,
                        reason,
                        actor_pid=str(principal.get("principal_id") or "").strip(),
                    )
                    raise SealedPackIntegrityError(f"[1005] Sealed pack callee violation: {reason}")

        # Normalize slash command inputs against target workflow input_schema
        self._normalize_slash_args(initial_context, dag_definition.get("input_schema"))

        # 2. Enforce surface boundary (including origin_surface preservation across child hops - Fixes R4)
        allowed_surfaces = self._normalize_surfaces(dag_definition.get("allowed_surfaces"))
        if incoming_surface not in allowed_surfaces and not (incoming_surface == "boot" and "cron" in allowed_surfaces):
            raise CapabilityDeniedException(
                f"Workflow '{target}' rejects surface '{incoming_surface}'. Declared allowed_surfaces: {allowed_surfaces}"
            )
        req_tag_kw = str(kwargs.get("_require_tag") or "").strip() or None
        disable_intra_kw = bool(kwargs.get("_disable_intra_domain_delegation"))
        origin_surf_chk = str(principal.get("origin_surface") or "").strip().lower()
        if is_child_hop and origin_surf_chk in ("edge", "http") and origin_surf_chk not in allowed_surfaces:
            # Child workflow invoked from an edge/http-originated run must still pass target-scoped trigger CBAC
            self._authorize_workflow_trigger(
                principal,
                dag_definition,
                target_hint=target,
                parent_state=parent_state,
                _require_tag=req_tag_kw,
                _disable_intra_domain_delegation=disable_intra_kw,
            )

        # 3. Enforce target-scoped workflow trigger CBAC (Fixes R1)
        self._authorize_workflow_trigger(
            principal,
            dag_definition,
            target_hint=target,
            parent_state=parent_state if is_child_hop else None,
            _require_tag=req_tag_kw,
            _disable_intra_domain_delegation=disable_intra_kw,
        )

        # 4. Validate DAG schema
        validated_steps = self._validate_dag_schema(dag_definition, target)
        wf_domain = str(dag_definition.get("domain") or "").strip()
        if not wf_domain and "." in target:
            wf_domain = target.split(".", 1)[0].strip()
        wf_class_path = str(dag_definition.get("class_path") or "").strip() or target
        wf_tier = self._resolve_workflow_tier(dag_definition, wf_class_path)

        is_from_scheduled_task = bool(
            (is_child_hop and isinstance(parent_state, dict) and parent_state.get("from_scheduled_task"))
            or (not is_child_hop and kwargs.get("_from_scheduled_task") is True)
        )

        # 5. Setup initial run state with immutable top-level principal (Fixes R2)
        run_state: dict[str, Any] = {
            "run_id": run_id,
            "workflow_id": dag_definition.get("workflow_id", target),
            "tag": dag_definition.get("tag", target),
            "class_path": wf_class_path,
            "workflow_tier": wf_tier,
            "workflow_is_locked": bool(dag_definition.get("is_locked")),
            "workflow_domain": wf_domain,
            "caller": caller_str,
            "source_surface": incoming_surface,
            "parent_run_id": parent_run_id or None,
            "from_scheduled_task": is_from_scheduled_task,
            "sealed_pack_ctx": dag_definition.get("_sealed_pack_ctx"),
            "principal": principal,
            "principal_info": inherited_principal_info,
            "status": "running",
            "current_step_index": 0,
            "steps": validated_steps,
            "step_log": [],
            "context": {
                "run": {
                    "context": initial_context,
                    "run_id": run_id,
                    "principal": copy.deepcopy(principal),
                    "surface": incoming_surface,
                    "_from_scheduled_task": is_from_scheduled_task,
                    "caller_workflow_domain": str(parent_state.get("workflow_domain") or "").strip() if isinstance(parent_state, dict) else "",
                    "caller_workflow_class_path": str(parent_state.get("class_path") or "").strip() if isinstance(parent_state, dict) else "",
                    "caller_workflow_tier": str(parent_state.get("workflow_tier") or "").strip() if isinstance(parent_state, dict) else "",
                },
                "steps": {},
            },
            "error": None,
            "max_iterations": dag_definition.get("max_iterations"),
        }

        # Compile the directed cyclic graph up-front so malformed topologies fail fast.
        run_state["graph"] = wg.init_state(self._compile_run_graph(run_state))

        # Expose top-level context variables for direct lookup
        for k, v in initial_context.items():
            if k not in run_state["context"]:
                run_state["context"][k] = v

        self._active_runs[run_id] = run_state
        await self._persist_run_transition(run_id, run_state)

        # Determine detached / background execution
        target_tag = dag_definition.get("tag", target)
        surfaces = self._normalize_surfaces(dag_definition.get("allowed_surfaces"))

        is_explicit_sync = kwargs.get("sync") is True or kwargs.get("wait") is True or kwargs.get("background") is False
        is_detached = not is_explicit_sync and (
            kwargs.get("background") is True
            or kwargs.get("detached") is True
            or target_tag == "autonomous_task"
            or dag_definition.get("workflow_id") == "wf_autonomous_task"
            or dag_definition.get("background") is True
            or "cron" in surfaces
        )

        if is_detached:
            async def _run_detached_with_cleanup() -> None:
                try:
                    await self._execute_steps(run_id)
                except Exception:
                    st = self._active_runs.get(run_id)
                    if isinstance(st, dict) and st.get("status") == "running":
                        st["status"] = "failed"
                    raise
                finally:
                    self._finalize_active_run(run_id, immediate=True)

            task = asyncio.create_task(_run_detached_with_cleanup())
            def _on_done(t: asyncio.Task) -> None:
                if not t.cancelled() and t.exception():
                    logger.error("Detached workflow run %s failed: %s", run_id, t.exception())
            task.add_done_callback(_on_done)
            return {
                "run_id": run_id,
                "status": "running",
                "output": run_state["context"],
                "declarative_output": None,
            }

        # 6. Synchronous execution
        pre_auth_mode: Optional[str] = None
        pre_ident_state: Optional[tuple[str, bool]] = None
        cls_target_cp = str(initial_context.get("class_path") or initial_context.get("target") or "").strip()
        cls_old_cp = str(initial_context.get("original_class_path") or initial_context.get("old_class_path") or "").strip()
        pre_class_user_pid = ""
        if wf_class_path in ("system.class.save", "system.settings.set") and cls_target_cp == "identity.auth_mode":
            try:
                am_row = await self._query_database(
                    "SELECT lower(btrim(COALESCE((public.fn_resolve_setting('identity.auth_mode'))->>'value', ''))) AS auth_mode;",
                    [],
                )
                pre_auth_mode = str((am_row or {}).get("auth_mode") or "").strip()
            except Exception:
                pre_auth_mode = None
        elif wf_class_path in ("system.class.save", "system.class.delete") and (
            cls_target_cp.startswith("identity.user.")
            or cls_old_cp.startswith("identity.user.")
            or (wf_class_path == "system.class.delete" and bool(cls_target_cp))
        ):
            try:
                cls_row_pre = await self._query_database(
                    "SELECT class_path, node_id, kind "
                    "FROM public.catalog_nodes "
                    "WHERE class_path = $1::text OR ($2::text != '' AND class_path = $2::text) OR ($3::text = 'system.class.delete' AND node_id = $1::text) "
                    "LIMIT 1;",
                    [cls_target_cp, cls_old_cp, wf_class_path],
                )
                if isinstance(cls_row_pre, dict) and cls_row_pre:
                    if str(cls_row_pre.get("kind") or "") == "user" or str(cls_row_pre.get("class_path") or "").startswith("identity.user."):
                        pre_class_user_pid = str(cls_row_pre.get("node_id") or "").strip()
            except Exception:
                pre_class_user_pid = ""
        elif wf_class_path == "identity.primitive.save_identity":
            tpid_pre = str(initial_context.get("target_principal_id") or "").strip()
            if tpid_pre:
                try:
                    id_row_pre = await self._query_database(
                        "SELECT lower(btrim(COALESCE(data->>'role', ''))) AS role, COALESCE(enabled, true) AS enabled "
                        "FROM public.catalog_nodes WHERE kind IN ('user', 'persona') AND node_id = $1::text LIMIT 1;",
                        [tpid_pre],
                    )
                    if isinstance(id_row_pre, dict) and id_row_pre:
                        pre_ident_state = (str(id_row_pre.get("role") or ""), bool(id_row_pre.get("enabled")))
                except Exception:
                    pre_ident_state = None

        await self._execute_steps(run_id)

        current_state = self._active_runs.get(run_id, run_state)
        await self._persist_run_transition(run_id, current_state)

        if current_state.get("status") == "completed" and (
            wf_class_path in (
                "system.class.save",
                "system.class.delete",
                "system.package.import_bundle",
            )
            or (
                wf_class_path == "system.settings.set"
                and str(initial_context.get("class_path") or "").strip()
                in (
                    "identity.auth_mode",
                    "identity.active_auth_provider",
                    "identity.session_ttl_sec",
                    "identity.session_idle_ttl_sec",
                )
            )
        ):
            try:
                await self._sync_http_endpoints()
            except Exception as ep_sync_exc:
                logger.debug("Post-mutation endpoint sync warning: %s", ep_sync_exc)
            if wf_class_path in ("system.class.save", "system.settings.set") and cls_target_cp == "identity.auth_mode":
                try:
                    am_post_row = await self._query_database(
                        "SELECT lower(btrim(COALESCE((public.fn_resolve_setting('identity.auth_mode'))->>'value', ''))) AS auth_mode;",
                        [],
                    )
                    post_auth_mode = str((am_post_row or {}).get("auth_mode") or "").strip()
                    if pre_auth_mode != post_auth_mode and (
                        pre_auth_mode in ("oidc", "hybrid") or post_auth_mode == "oidc"
                    ):
                        await self.oidc_auth.revoke_all_sessions(
                            revoke_schnorr=(post_auth_mode == "oidc")
                        )
                except Exception as rev_exc:
                    logger.warning("Post auth_mode change session revocation warning: %s", rev_exc)
            if wf_class_path in ("system.class.save", "system.class.delete"):
                rev_pids: set[str] = set()
                if pre_class_user_pid:
                    rev_pids.add(pre_class_user_pid)
                if wf_class_path == "system.class.save" and cls_target_cp.startswith("identity.user."):
                    post_pid = ""
                    try:
                        cls_row_post = await self._query_database(
                            "SELECT node_id FROM public.catalog_nodes WHERE class_path = $1::text AND kind = 'user' LIMIT 1;",
                            [cls_target_cp],
                        )
                        if isinstance(cls_row_post, dict) and cls_row_post.get("node_id"):
                            post_pid = str(cls_row_post["node_id"]).strip()
                    except Exception:
                        post_pid = ""
                    rev_pids.add(post_pid or cls_target_cp[len("identity.user."):])
                elif wf_class_path == "system.class.delete" and not pre_class_user_pid and cls_target_cp.startswith("identity.user."):
                    rev_pids.add(cls_target_cp[len("identity.user."):])
                for rpid in sorted(rev_pids):
                    if rpid:
                        try:
                            await self.oidc_auth.revoke_principal_sessions(rpid)
                        except Exception as rev_exc:
                            logger.debug("Post %s user revocation warning for %s: %s", wf_class_path, rpid, rev_exc)
        elif current_state.get("status") == "completed" and wf_class_path == "identity.primitive.save_identity":
            tpid_post = str(initial_context.get("target_principal_id") or "").strip()
            if tpid_post:
                try:
                    id_row_post = await self._query_database(
                        "SELECT lower(btrim(COALESCE(data->>'role', ''))) AS role, COALESCE(enabled, true) AS enabled "
                        "FROM public.catalog_nodes WHERE kind IN ('user', 'persona') AND node_id = $1::text LIMIT 1;",
                        [tpid_post],
                    )
                    if isinstance(id_row_post, dict) and id_row_post:
                        post_ident_state = (str(id_row_post.get("role") or ""), bool(id_row_post.get("enabled")))
                        if pre_ident_state is None or post_ident_state != pre_ident_state or post_ident_state[1] is False:
                            await self.oidc_auth.revoke_principal_sessions(tpid_post)
                except Exception as rev_exc:
                    logger.debug("Post save_identity session revocation check warning: %s", rev_exc)
        elif current_state.get("status") == "completed" and wf_class_path == "identity.primitive.delete_identity":
            tpid_del = str(initial_context.get("target_principal_id") or "").strip()
            if tpid_del:
                try:
                    await self.oidc_auth.revoke_principal_sessions(tpid_del)
                except Exception as rev_exc:
                    logger.debug("Post delete_identity session revocation warning: %s", rev_exc)
        elif (
            current_state.get("status") == "completed"
            and wf_class_path == "system.hypervisor.control"
            and str(initial_context.get("operation") or "").strip().lower() in ("start", "restart", "spawn")
        ):
            asyncio.create_task(self._schedule_manifest_resync(2.5))

        output_payload = current_state["context"]
        out_mapping = dag_definition.get("output_mapping")
        out_key = dag_definition.get("output_key")
        if out_mapping and isinstance(out_mapping, dict):
            output_payload = self._interpolate_value(out_mapping, current_state["context"])
        elif out_key and out_key in current_state["context"] and isinstance(current_state["context"][out_key], dict):
            output_payload = current_state["context"][out_key]

        declarative_output = self._extract_declarative_output(current_state, dag_definition)
        if isinstance(current_state.get("context"), dict):
            current_state["context"]["declarative_output"] = declarative_output

        if (
            current_state.get("status") == "completed"
            and wf_class_path == "system.mode.set"
            and isinstance(declarative_output, dict)
        ):
            prev_m = str(declarative_output.get("previous_mode") or "").strip()
            new_m_cp = str(declarative_output.get("active_mode_class_path") or "").strip()
            prev_m_cp = f"system.mode.{prev_m}" if prev_m and "." not in prev_m else prev_m
            if new_m_cp and prev_m_cp and prev_m_cp != new_m_cp:
                self._schedule_mode_reconcile(prev_m_cp, new_m_cp, trigger="manual_set")

        ret_res: dict[str, Any] = {
            "run_id": run_id,
            "status": current_state["status"],
            "output": output_payload,
            "declarative_output": declarative_output,
        }
        if current_state.get("approval_id"):
            ret_res["approval_id"] = current_state["approval_id"]
        if current_state.get("waiting_on_child_run_id"):
            ret_res["waiting_on_child_run_id"] = current_state["waiting_on_child_run_id"]
        self._finalize_active_run(run_id, immediate=False)
        return ret_res

    @staticmethod
    def _restore_step_outputs(run_state: dict[str, Any]) -> None:
        """Restores serialized step outputs in run_state['context']['steps'] to StepOutput instances."""
        ctx = run_state.get("context")
        if not isinstance(ctx, dict):
            return
        steps_dict = ctx.get("steps")
        if not isinstance(steps_dict, dict):
            return
        for s_k, s_v in list(steps_dict.items()):
            if isinstance(s_v, StepOutput):
                continue
            if isinstance(s_v, dict) and "output" in s_v and "data" in s_v and s_v["output"] == s_v["data"]:
                restored = StepOutput(s_v["output"])
                for extra_k, extra_v in s_v.items():
                    if extra_k not in ("output", "data"):
                        restored[extra_k] = extra_v
                steps_dict[s_k] = restored
            else:
                steps_dict[s_k] = StepOutput(s_v)

    async def resume_run(
        self,
        run_id: str,
        payload: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Resumes an awaiting_approval or waiting_approval DAG and executes remaining steps.
        Enforces verified admin approver, exact tool param_hash binding, zero wildcard bypass,
        and non-polluting `approval_resolution` metadata isolation.
        """
        requested_run_id = str(run_id or "").strip()
        resolved_payload = payload or kwargs.get("approval_payload") or {}
        if not isinstance(resolved_payload, dict):
            resolved_payload = {}

        approver_principal = kwargs.get("_approver_principal")
        raw_approver_id = str(resolved_payload.get("approver_id") or kwargs.get("approver_id") or "").strip()
        if isinstance(approver_principal, dict) and approver_principal.get("principal_id"):
            eff_approver = approver_principal
        elif raw_approver_id:
            eff_approver = await self._load_principal_from_db(
                raw_approver_id,
                origin_surface="uds",
                hop_surface="uds",
                parent_run_id=None,
            )
        else:
            raise CapabilityDeniedException(
                "[1003] resume_run requires a verified admin approver."
            )

        eff_appr_role = str(eff_approver.get("role_id") or eff_approver.get("role") or "").strip().lower()
        verified_approver_id = str(eff_approver.get("principal_id") or "").strip()
        if eff_appr_role != "admin" and verified_approver_id not in ("system", "principal_system"):
            raise CapabilityDeniedException(
                f"[1003] Principal '{verified_approver_id or 'unknown'}' (role '{eff_appr_role or 'unknown'}') lacks admin privilege to resume workflow runs."
            )

        sync_requested = (kwargs.get("sync") is True) or (resolved_payload.get("sync") is True)
        approval_id = str(resolved_payload.get("approval_id") or kwargs.get("approval_id") or "").strip()
        explicit_decision = str(resolved_payload.get("decision") or kwargs.get("decision") or "").strip().lower()
        decision = explicit_decision or "approved"
        if requested_run_id.startswith("appr_") and not approval_id:
            approval_id = requested_run_id
        is_approval_resolution = (
            bool(approval_id)
            or requested_run_id.startswith("appr_")
            or explicit_decision in ("approved", "rejected")
        )

        ticket_row: Optional[dict[str, Any]] = None
        if os.path.exists(self.db_socket_path):
            db_client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                if approval_id:
                    q_res = await db_client.call("query", {
                        "query": "SELECT * FROM workflow_approvals WHERE approval_id = $1 LIMIT 1;",
                        "params": [approval_id],
                    })
                    rows = q_res.get("data", []) if isinstance(q_res, dict) else []
                    if rows:
                        ticket_row = rows[0]
                if not ticket_row and requested_run_id and not requested_run_id.startswith("appr_"):
                    q_res = await db_client.call("query", {
                        "query": "SELECT * FROM workflow_approvals WHERE run_id = $1 ORDER BY created_at DESC LIMIT 1;",
                        "params": [requested_run_id],
                    })
                    rows = q_res.get("data", []) if isinstance(q_res, dict) else []
                    if rows:
                        ticket_row = rows[0]
            except Exception as db_exc:
                logger.warning("Failed querying workflow_approvals in resume_run: %s", db_exc)
            finally:
                await db_client.close()

        if ticket_row and ticket_row.get("run_id") and (not requested_run_id or requested_run_id.startswith("appr_")):
            requested_run_id = str(ticket_row["run_id"])

        async def _load_run(target_rid: str) -> Optional[dict[str, Any]]:
            if not target_rid or target_rid.startswith("appr_"):
                return None
            st = self._active_runs.get(target_rid)
            if not st:
                try:
                    persisted = await self.get_run_status(target_rid)
                    if persisted:
                        st = persisted
                        self._active_runs[target_rid] = st
                except Exception:
                    return None
            return st

        run_state = await _load_run(requested_run_id)
        if not run_state or run_state.get("status") not in ("awaiting_approval", "waiting_approval"):
            if is_approval_resolution:
                cur_status = (
                    str(run_state.get("status"))
                    if isinstance(run_state, dict) and run_state.get("status")
                    else "expired"
                )
                reconciled_ticket_status = "expired"
                resolved_appr_id = str((ticket_row or {}).get("approval_id") or approval_id or "").strip()
                if os.path.exists(self.db_socket_path):
                    db_client = UdsClient(self.db_socket_path, timeout=5.0)
                    try:
                        now_ts = time.time()
                        if resolved_appr_id:
                            await db_client.call("execute", {
                                "query": """
                                    UPDATE workflow_approvals
                                    SET status = $1,
                                        resolved_at = COALESCE(resolved_at, $2),
                                        resolved_by_principal = COALESCE($3, resolved_by_principal)
                                    WHERE approval_id = $4
                                      AND status IN ('pending', 'waiting', 'waiting_approval');
                                """,
                                "params": [reconciled_ticket_status, now_ts, verified_approver_id, resolved_appr_id],
                            })
                        if requested_run_id and not requested_run_id.startswith("appr_"):
                            await db_client.call("execute", {
                                "query": """
                                    UPDATE workflow_approvals
                                    SET status = $1,
                                        resolved_at = COALESCE(resolved_at, $2),
                                        resolved_by_principal = COALESCE($3, resolved_by_principal)
                                    WHERE run_id = $4
                                      AND status IN ('pending', 'waiting', 'waiting_approval');
                                """,
                                "params": [reconciled_ticket_status, now_ts, verified_approver_id, requested_run_id],
                            })
                    except Exception as rec_exc:
                        logger.warning("Failed reconciling stale approval row in resume_run: %s", rec_exc)
                    finally:
                        await db_client.close()
                approval_room_id = None
                if isinstance(run_state, dict):
                    rctx = run_state.get("context", {})
                    if isinstance(rctx, dict):
                        rc_inner = rctx.get("run", {})
                        approval_room_id = (
                            (rc_inner.get("context", {}) if isinstance(rc_inner, dict) else {}).get("room_id")
                            or rctx.get("room_id")
                        )
                try:
                    await self._broadcast_ui_event("workflow:approval:resolved", {
                        "approval_id": resolved_appr_id,
                        "run_id": requested_run_id,
                        "decision": decision,
                        "status": reconciled_ticket_status,
                        "room_id": approval_room_id,
                        "already_resolved": True,
                        "event_alias": "APPROVAL_RESOLVED",
                    })
                except Exception as bcast_exc:
                    logger.warning("Failed broadcasting reconciled workflow:approval:resolved: %s", bcast_exc)
                return {
                    "run_id": requested_run_id,
                    "approval_id": resolved_appr_id,
                    "status": cur_status,
                    "already_resolved": True,
                }

            if not run_state:
                raise DriverError(f"Workflow run '{requested_run_id}' not found")
            raise DriverError(
                f"Run '{requested_run_id}' is in status '{run_state.get('status')}', expected 'awaiting_approval'"
            )

        # If called on an outer/middle parent run suspended on a child run, walk down to the leaf run first
        leaf_run_id = requested_run_id
        leaf_state = run_state
        visited_children: set[str] = {leaf_run_id}
        while isinstance(leaf_state, dict) and leaf_state.get("waiting_on_child_run_id"):
            c_rid = str(leaf_state.get("waiting_on_child_run_id") or "").strip()
            if not c_rid or c_rid in visited_children:
                break
            visited_children.add(c_rid)
            c_state = await _load_run(c_rid)
            if not isinstance(c_state, dict) or c_state.get("status") not in ("awaiting_approval", "waiting_approval"):
                break
            leaf_run_id = c_rid
            leaf_state = c_state

        # Fetch leaf ticket row BEFORE updating DB so exact param_hash verification runs prior to state mutation
        if not ticket_row and os.path.exists(self.db_socket_path):
            db_client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                leaf_appr_id = leaf_state.get("approval_id") or approval_id
                if leaf_appr_id:
                    q_res = await db_client.call("query", {
                        "query": "SELECT * FROM workflow_approvals WHERE approval_id = $1 LIMIT 1;",
                        "params": [leaf_appr_id],
                    })
                    rows = q_res.get("data", []) if isinstance(q_res, dict) else []
                    if rows:
                        ticket_row = rows[0]
                if not ticket_row:
                    q_res = await db_client.call("query", {
                        "query": "SELECT * FROM workflow_approvals WHERE run_id = $1 ORDER BY created_at DESC LIMIT 1;",
                        "params": [leaf_run_id],
                    })
                    rows = q_res.get("data", []) if isinstance(q_res, dict) else []
                    if rows:
                        ticket_row = rows[0]
            except Exception:
                pass
            finally:
                await db_client.close()

        # Enforce persisted principal verification on leaf_state - NEVER fall back to {"capabilities": ["*"]} (Fixes H1)
        persisted_principal = leaf_state.get("principal")
        if (
            not isinstance(persisted_principal, dict)
            or not persisted_principal.get("principal_id")
            or not isinstance(persisted_principal.get("capabilities"), list)
            or len(persisted_principal["capabilities"]) == 0
        ):
            raise CapabilityDeniedException(
                f"Cannot resume run '{leaf_run_id}': missing or invalid persisted principal"
            )

        self._restore_step_outputs(leaf_state)
        await self._reverify_resumed_run_seal(leaf_state)

        ticket_param_hash = str((ticket_row or {}).get("param_hash") or "").strip()
        ticket_approval_id = str((ticket_row or {}).get("approval_id") or approval_id or leaf_state.get("approval_id") or "").strip()

        # Verify exact param_hash for suspended tool executions before approving or mutating run state
        susp_tool_peek = (leaf_state.get("context") or {}).get("suspended_tool")
        if decision == "approved" and isinstance(susp_tool_peek, dict):
            susp_name = str(susp_tool_peek.get("name") or "")
            susp_args = susp_tool_peek.get("args") if isinstance(susp_tool_peek.get("args"), dict) else {}
            expected_param_hash = hashlib.sha256(
                f"{leaf_run_id}:{susp_name}:{json.dumps(susp_args, sort_keys=True, separators=(',', ':'))}".encode("utf-8")
            ).hexdigest()
            supplied_hash = str(resolved_payload.get("param_hash") or kwargs.get("param_hash") or ticket_param_hash or "").strip()
            if ticket_param_hash and not hmac.compare_digest(ticket_param_hash, expected_param_hash):
                raise CapabilityDeniedException(
                    f"[1003] Approval ticket param_hash mismatch for suspended tool '{susp_name}'."
                )
            if supplied_hash and not hmac.compare_digest(supplied_hash, expected_param_hash):
                raise CapabilityDeniedException(
                    f"[1003] Supplied param_hash mismatch for suspended tool '{susp_name}'."
                )
            if os.path.exists(self.db_socket_path) and not ticket_param_hash:
                raise CapabilityDeniedException(
                    f"[1003] Missing approval ticket param_hash for suspended tool '{susp_name}'."
                )
            ticket_param_hash = expected_param_hash

        # Persist workflow_approvals decision AFTER verifying admin & param_hash
        if ticket_row and decision in ("approved", "rejected") and ticket_row.get("status") in ("pending", "waiting", "waiting_approval") and os.path.exists(self.db_socket_path):
            db_client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                next_status = "approved" if decision == "approved" else "rejected"
                await db_client.call("execute", {
                    "query": "UPDATE workflow_approvals SET status = $1, resolved_at = $2, resolved_by_principal = COALESCE($3, resolved_by_principal) WHERE approval_id = $4;",
                    "params": [next_status, time.time(), verified_approver_id, ticket_row.get("approval_id")],
                })
                ticket_row["status"] = next_status
            except Exception as db_exc:
                logger.warning("Failed updating workflow_approvals in resume_run: %s", db_exc)
            finally:
                await db_client.close()

        # Isolate whitelisted resolution metadata strictly under run.context.approval_resolution
        notes_val = str(resolved_payload.get("resolution_notes") or kwargs.get("resolution_notes") or "").strip()
        approval_resolution = {
            "decision": decision,
            "approval_id": ticket_approval_id,
            "approver_id": verified_approver_id,
            "resolution_notes": notes_val,
        }
        leaf_state["context"]["approval_resolution"] = dict(approval_resolution)
        leaf_state["context"].setdefault("run", {}).setdefault("context", {})["approval_resolution"] = dict(approval_resolution)

        if decision == "approved":
            appr_list = leaf_state.setdefault("approved_actions", [])
            granted_token = ticket_param_hash or ticket_approval_id
            if granted_token and granted_token not in appr_list:
                appr_list.append(granted_token)
            leaf_state["context"]["approved_actions"] = list(appr_list)
            leaf_state["context"].setdefault("run", {}).setdefault("context", {})["approved_actions"] = list(appr_list)

        awaiting_step = (
            leaf_state.get("awaiting_step")
            or leaf_state.get("suspended_step_id")
            or leaf_state.get("current_step_id")
        )
        step_def = next(
            (s for s in (leaf_state.get("steps") or []) if (s.get("id") or s.get("step_id")) == awaiting_step),
            None,
        )
        step_type = step_def.get("type") if isinstance(step_def, dict) else None

        if is_approval_resolution:
            leaf_state["status"] = "running"
            await self._persist_run_transition(leaf_run_id, leaf_state)
            try:
                approval_room_id = (
                    leaf_state.get("context", {}).get("run", {}).get("context", {}).get("room_id")
                    or leaf_state.get("context", {}).get("room_id")
                )
                await self._broadcast_ui_event("workflow:approval:resolved", {
                    "approval_id": ticket_approval_id,
                    "run_id": requested_run_id,
                    "decision": decision,
                    "status": "approved" if decision == "approved" else "rejected",
                    "room_id": approval_room_id,
                    "event_alias": "APPROVAL_RESOLVED",
                })
            except Exception as bcast_exc:
                logger.warning("Failed broadcasting workflow:approval:resolved: %s", bcast_exc)

        async def _execute_resume_continuation() -> dict[str, Any]:
            suspended_tool = leaf_state["context"].pop("suspended_tool", None)
            rejected_action_label = str(
                (ticket_row or {}).get("action")
                or (suspended_tool or {}).get("name")
                or awaiting_step
                or leaf_state.get("class_path")
                or "requested action"
            ).strip()
            rejected_room_id = self._extract_state_room_id(leaf_state) or str(
                (ticket_row or {}).get("room_id") or ""
            ).strip()
            if decision == "rejected":
                on_reject = (
                    (step_def.get("on_reject") or (step_def.get("params") or {}).get("on_reject"))
                    if isinstance(step_def, dict) and step_type == "approval_gate"
                    else None
                )
                if awaiting_step:
                    leaf_state["context"]["steps"][awaiting_step] = StepOutput({
                        "status": "rejected",
                        "approval_resolution": approval_resolution,
                        "error": f"Approval ticket '{ticket_approval_id or requested_run_id}' rejected.",
                    })
                leaf_state["step_log"].append({
                    "step_id": awaiting_step or "approval_gate",
                    "type": step_type or "approval_gate",
                    "status": "rejected",
                    "approval_resolution": approval_resolution,
                    "timestamp": time.time(),
                })
                leaf_state.pop("suspended_step_id", None)
                leaf_state.pop("approval_id", None)
                if on_reject:
                    leaf_state["status"] = "running"
                    await self._advance_resumed_node(leaf_state, selected=[str(on_reject).strip()])
                else:
                    leaf_state["status"] = "failed"
                    leaf_state["error"] = f"Approval ticket '{ticket_approval_id or requested_run_id}' was rejected."
                    leaf_state.pop("awaiting_step", None)
                    await self._persist_run_transition(leaf_run_id, leaf_state)
            elif suspended_tool:
                step_id = awaiting_step
                t_name = suspended_tool["name"]
                t_args = suspended_tool["args"]
                logger.info("Resuming suspended tool execution '%s' for run '%s'", t_name, leaf_run_id)

                resumed_principal_info = leaf_state.get("principal_info")
                if (
                    not isinstance(resumed_principal_info, dict)
                    or not resumed_principal_info.get("principal_id")
                    or not isinstance(resumed_principal_info.get("capabilities"), list)
                    or len(resumed_principal_info["capabilities"]) == 0
                ):
                    resumed_principal_info = persisted_principal

                tool_res = await self._execute_substrate_tool(
                    t_name,
                    t_args,
                    principal_info=resumed_principal_info,
                    run_id=leaf_run_id,
                    step_id=step_id,
                )

                text_out = f"synthesized_response_for: {t_name}"
                try:
                    tool_call_json = json.dumps({"tool_call": {"name": t_name, "arguments": t_args}})
                    obs_json = json.dumps(tool_res, indent=2)
                    prompt = suspended_tool.get("prompt", "")

                    if "<|im_start|>" in prompt:
                        cleaned_prompt = prompt.rstrip()
                        if not cleaned_prompt.endswith("<|im_start|>assistant"):
                            cleaned_prompt += "\n<|im_start|>assistant"
                        followup_prompt = (
                            f"{cleaned_prompt}\n"
                            f"```json\n{tool_call_json}\n```<|im_end|>\n"
                            f"<|im_start|>user\n"
                            f"[TOOL OBSERVATION from {t_name}]\n{obs_json}\n\n"
                            f"Synthesize your final response using this observation.<|im_end|>\n"
                            f"<|im_start|>assistant\n"
                        )
                    else:
                        followup_prompt = (
                            f"{prompt}\n\n"
                            f"[OBSERVATION from {t_name}]\n{obs_json}\n\n"
                            f"Synthesize your final response using this observation:"
                        )
                    inf_res = await self._dispatch_inference_generate(
                        followup_prompt,
                        str(suspended_tool.get("model_profile") or "default"),
                        suspended_tool.get("sampling_params"),
                        timeout=60.0,
                        allow_offline_fallback=True,
                        principal=leaf_state.get("principal"),
                        room_id=str((leaf_state.get("context") or {}).get("room_id") or "").strip() or None,
                        workflow_class_path=str(leaf_state.get("class_path") or "").strip() or None,
                    )
                    if isinstance(inf_res, dict):
                        data = inf_res.get("data", {})
                        text_out = data.get("text") if isinstance(data, dict) else str(data or "")
                except Exception as exc:
                    logger.warning("Synthesis error during resume: %s", exc)

                text_out = sanitize_tool_syntax(text_out)
                out_key = suspended_tool.get("output_key", "reply")
                leaf_state["context"]["run"]["context"][out_key] = text_out
                leaf_state["context"][out_key] = text_out
                step_output = {"output": text_out, "text": text_out, "tool_result": tool_res}
                leaf_state["context"]["steps"][step_id] = StepOutput({
                    "status": "completed",
                    "output": step_output,
                    "timestamp": time.time(),
                })
                leaf_state["step_log"].append({
                    "step_id": step_id,
                    "type": "cognitive_turn",
                    "status": "completed",
                    "output": step_output,
                    "timestamp": time.time(),
                })
                leaf_state["status"] = "running"
                await self._advance_resumed_node(leaf_state)
            elif step_type in ("service_dispatch", "ephemeral_state", "state_op", "bus_publish", "file_op", "fs"):
                graph = self._compile_run_graph(leaf_state)
                gstate = leaf_state.get("graph")
                if not isinstance(gstate, dict) or set((gstate.get("nodes") or {}).keys()) != set(graph.order):
                    gstate = wg.init_state(graph)
                    leaf_state["graph"] = gstate
                if awaiting_step and awaiting_step in gstate["nodes"]:
                    gstate["nodes"][awaiting_step] = wg.READY
                    if awaiting_step in gstate.get("iterations", {}):
                        gstate["iterations"][awaiting_step] = max(0, int(gstate["iterations"][awaiting_step]) - 1)
                leaf_state.pop("awaiting_step", None)
                leaf_state.pop("suspended_step_id", None)
                leaf_state["status"] = "running"
            else:
                if awaiting_step:
                    leaf_state["context"]["steps"][awaiting_step] = StepOutput({
                        "status": "approved",
                        "approval_resolution": approval_resolution,
                    })
                leaf_state["step_log"].append({
                    "step_id": awaiting_step or "approval_gate",
                    "type": "approval_gate",
                    "status": "approved",
                    "approval_resolution": approval_resolution,
                    "timestamp": time.time(),
                })
                on_approve = (
                    (step_def.get("on_approve") or (step_def.get("params") or {}).get("on_approve"))
                    if isinstance(step_def, dict) and step_type == "approval_gate"
                    else None
                )
                sel_approve = [str(on_approve).strip()] if on_approve else None
                leaf_state["status"] = "running"
                leaf_state.pop("suspended_step_id", None)
                leaf_state.pop("approval_id", None)
                await self._advance_resumed_node(leaf_state, selected=sel_approve)

            if leaf_state.get("status") == "running":
                await self._persist_run_transition(leaf_run_id, leaf_state)
                await self._execute_steps(leaf_run_id)

            # Cascade completion or rejection upward to any parent runs suspended in waiting_approval
            cur_id = leaf_run_id
            cur_state = self._active_runs.get(cur_id, leaf_state)
            cascaded_runs: list[str] = [cur_id]
            room_turn_completed = False

            while isinstance(cur_state, dict) and cur_state.get("status") in ("completed", "failed"):
                if cur_state.get("status") == "completed" and (
                    cur_state.get("class_path") == "room.orchestration.turn"
                    or cur_state.get("workflow_id") == "wf_room_turn"
                    or cur_state.get("tag") == "room_turn"
                ):
                    room_turn_completed = True

                parent_id = str(
                    cur_state.get("parent_run_id")
                    or (cur_state.get("principal") or {}).get("parent_run_id")
                    or ""
                ).strip()
                if not parent_id or parent_id in cascaded_runs:
                    break

                parent_state = await _load_run(parent_id)
                if not isinstance(parent_state, dict) or parent_state.get("status") not in ("awaiting_approval", "waiting_approval"):
                    break

                parent_principal = parent_state.get("principal")
                if (
                    not isinstance(parent_principal, dict)
                    or not parent_principal.get("principal_id")
                    or not isinstance(parent_principal.get("capabilities"), list)
                    or len(parent_principal["capabilities"]) == 0
                ):
                    raise CapabilityDeniedException(
                        f"Cannot resume parent run '{parent_id}': missing or invalid persisted principal"
                    )

                p_caller_pid = str(parent_principal.get("principal_id") or "").strip()
                self._restore_step_outputs(parent_state)
                await self._reverify_resumed_run_seal(parent_state)

                if cur_state.get("status") == "failed":
                    if not rejected_room_id:
                        rejected_room_id = self._extract_state_room_id(parent_state)
                    parent_state.pop("waiting_on_child_run_id", None)
                    parent_state.pop("suspended_step_id", None)
                    parent_state.pop("awaiting_step", None)
                    parent_state["status"] = "failed"
                    parent_state["error"] = cur_state.get("error") or "Child approval was rejected."
                    await self._persist_run_transition(parent_id, parent_state)
                    cur_id = parent_id
                    cur_state = parent_state
                    cascaded_runs.append(parent_id)
                    continue

                # Project child output into parent's suspended step
                child_target = str(cur_state.get("class_path") or cur_state.get("tag") or cur_state.get("workflow_id") or "")
                child_output_payload = cur_state["context"]
                try:
                    child_dag = await self._resolve_dag(child_target, principal_id=p_caller_pid)
                    c_out_map = child_dag.get("output_mapping")
                    c_out_key = child_dag.get("output_key")
                    if c_out_map and isinstance(c_out_map, dict):
                        child_output_payload = self._interpolate_value(c_out_map, cur_state["context"])
                    elif c_out_key and c_out_key in cur_state["context"] and isinstance(cur_state["context"][c_out_key], dict):
                        child_output_payload = cur_state["context"][c_out_key]
                except Exception:
                    pass

                child_projected = self._project_subworkflow_output({
                    "run_id": cur_id,
                    "status": "completed",
                    "output": child_output_payload,
                })

                susp_step_id = (
                    parent_state.get("suspended_step_id")
                    or parent_state.get("awaiting_step")
                    or parent_state.get("current_step_id")
                )
                susp_step_def = next(
                    (s for s in (parent_state.get("steps") or []) if (s.get("id") or s.get("step_id")) == susp_step_id),
                    None,
                )
                if susp_step_id:
                    step_record = StepOutput(child_projected)
                    raw_p = susp_step_def.get("params") if isinstance(susp_step_def, dict) else None
                    out_key = (
                        susp_step_def.get("output_key")
                        or (raw_p.get("output_key") if isinstance(raw_p, dict) else None)
                    ) if isinstance(susp_step_def, dict) else None
                    if out_key:
                        step_record[out_key] = child_projected
                        parent_state["context"].setdefault("run", {}).setdefault("context", {})[out_key] = child_projected
                        parent_state["context"][out_key] = child_projected
                    parent_state["context"]["steps"][susp_step_id] = step_record
                    parent_state["step_log"].append({
                        "step_id": susp_step_id,
                        "type": susp_step_def.get("type", "workflow_call") if isinstance(susp_step_def, dict) else "workflow_call",
                        "status": "completed",
                        "output": child_projected,
                        "timestamp": time.time(),
                    })

                if decision == "approved" and leaf_state.get("approved_actions"):
                    p_appr = parent_state.setdefault("approved_actions", [])
                    for item in leaf_state["approved_actions"]:
                        if item not in p_appr:
                            p_appr.append(item)

                parent_state.pop("waiting_on_child_run_id", None)
                parent_state.pop("suspended_step_id", None)
                parent_state["awaiting_step"] = susp_step_id
                parent_state["status"] = "running"

                await self._advance_resumed_node(parent_state)
                await self._persist_run_transition(parent_id, parent_state)
                await self._execute_steps(parent_id)

                cur_id = parent_id
                cur_state = self._active_runs.get(parent_id, parent_state)
                cascaded_runs.append(parent_id)
                if cur_state.get("status") == "completed" and (
                    cur_state.get("class_path") == "room.orchestration.turn"
                    or cur_state.get("workflow_id") == "wf_room_turn"
                    or cur_state.get("tag") == "room_turn"
                ):
                    room_turn_completed = True

            if decision == "rejected" and leaf_state.get("status") == "failed" and rejected_room_id:
                await self._post_approval_rejection_notice(
                    room_id=rejected_room_id,
                    action_label=rejected_action_label,
                    approval_id=ticket_approval_id or requested_run_id,
                    resolution_notes=notes_val,
                    approver_id=verified_approver_id,
                )

            target_return_state = self._active_runs.get(requested_run_id, cur_state)
            resumed_dag_def: Optional[dict[str, Any]] = None
            wf_lookup = (
                target_return_state.get("class_path")
                or target_return_state.get("workflow_id")
                or target_return_state.get("tag")
            )
            if wf_lookup:
                try:
                    resumed_dag_def = await self._load_workflow_definition(
                        str(wf_lookup), principal_id=leaf_caller_pid
                    )
                except Exception:
                    resumed_dag_def = None
            declarative_output = self._extract_declarative_output(target_return_state, resumed_dag_def)
            if isinstance(target_return_state.get("context"), dict):
                target_return_state["context"]["declarative_output"] = declarative_output

            if not is_approval_resolution:
                try:
                    approval_room_id = (
                        leaf_state.get("context", {}).get("run", {}).get("context", {}).get("room_id")
                        or leaf_state.get("context", {}).get("room_id")
                    )
                    await self._broadcast_ui_event("workflow:approval:resolved", {
                        "approval_id": ticket_approval_id,
                        "run_id": requested_run_id,
                        "decision": decision,
                        "status": "approved" if decision == "approved" else "rejected",
                        "room_id": approval_room_id,
                    })
                except Exception as bcast_exc:
                    logger.warning("Failed broadcasting workflow:approval:resolved: %s", bcast_exc)

            for _c_rid in cascaded_runs:
                if _c_rid != requested_run_id:
                    self._finalize_active_run(_c_rid, immediate=False)
            self._finalize_active_run(requested_run_id, immediate=False)
            return {
                "run_id": requested_run_id,
                "leaf_run_id": leaf_run_id,
                "root_run_id": cur_id,
                "cascaded_runs": cascaded_runs,
                "room_turn_completed": room_turn_completed,
                "status": target_return_state["status"],
                "output": target_return_state["context"],
                "declarative_output": declarative_output,
            }

        if is_approval_resolution and not sync_requested:
            task = asyncio.create_task(_execute_resume_continuation())
            def _on_resume_done(t: asyncio.Task) -> None:
                if not t.cancelled() and t.exception():
                    logger.error("Async resume_run continuation failed for %s: %s", requested_run_id, t.exception())
            task.add_done_callback(_on_resume_done)
            return {
                "status": "ok",
                "run_id": requested_run_id,
                "leaf_run_id": leaf_run_id,
                "approval_id": ticket_approval_id or approval_id,
                "approval_status": "approved" if decision == "approved" else "rejected",
            }

        return await _execute_resume_continuation()

    async def cancel_run(self, run_id: str) -> bool:
        """Marks run cancelled."""
        run_state = self._active_runs.get(run_id)
        if not run_state:
            try:
                persisted = await self.get_run_status(run_id)
                if persisted:
                    run_state = persisted
                    self._active_runs[run_id] = run_state
            except Exception:
                return False

        if not run_state or run_state.get("status") in ("completed", "failed", "cancelled"):
            return False

        run_state["status"] = "cancelled"
        run_state["step_log"].append({
            "step_id": "cancellation",
            "type": "system",
            "status": "cancelled",
            "timestamp": time.time(),
        })
        await self._persist_run_transition(run_id, run_state)
        self._finalize_active_run(run_id, immediate=False)
        return True

    async def get_run_status(self, run_id: str) -> dict[str, Any]:
        """Returns active run status and step log."""
        run_state = self._active_runs.get(run_id)
        if run_state:
            return {
                "run_id": run_id,
                "status": run_state.get("status"),
                "step_log": run_state.get("step_log", []),
                "current_step_index": run_state.get("current_step_index", 0),
                "context": run_state.get("context", {}),
                "output": run_state.get("context", {}),
                "error": run_state.get("error"),
                "workflow_id": run_state.get("workflow_id"),
                "tag": run_state.get("tag"),
                "class_path": run_state.get("class_path"),
                "workflow_tier": run_state.get("workflow_tier"),
                "workflow_is_locked": bool(run_state.get("workflow_is_locked")),
                "workflow_domain": run_state.get("workflow_domain"),
                "parent_run_id": run_state.get("parent_run_id") or (run_state.get("principal") or {}).get("parent_run_id"),
                "principal": run_state.get("principal"),
                "principal_info": run_state.get("principal_info"),
                "current_step_id": run_state.get("current_step_id"),
                "awaiting_step": run_state.get("awaiting_step"),
                "suspended_step_id": run_state.get("suspended_step_id") or run_state.get("awaiting_step"),
                "waiting_on_child_run_id": run_state.get("waiting_on_child_run_id"),
                "approval_id": run_state.get("approval_id"),
                "approved_actions": run_state.get("approved_actions", []),
                "sealed_pack_ctx": run_state.get("sealed_pack_ctx"),
                "graph": run_state.get("graph"),
            }

        # Query workflow_runs table
        if os.path.exists(self.db_socket_path):
            client = UdsClient(self.db_socket_path, timeout=5.0)
            try:
                query = "SELECT * FROM workflow_runs WHERE run_id = $1 LIMIT 1;"
                res = await client.call("query", {"query": query, "params": [run_id]})
                rows = res.get("rows", res.get("data", []))
                if rows:
                    row = rows[0]
                    ctx_blob = row.get("context_json") or {}
                    if isinstance(ctx_blob, str):
                        try:
                            ctx_blob = json.loads(ctx_blob)
                        except Exception:
                            ctx_blob = {}
                    awaiting_st = (
                        ctx_blob.get("awaiting_step")
                        or ctx_blob.get("suspended_step_id")
                        or (row.get("current_step_id") if row.get("status") in ("awaiting_approval", "waiting_approval") else None)
                    )
                    loaded_ctx = dict(ctx_blob.get("context") or {}) if isinstance(ctx_blob.get("context"), dict) else {}
                    if "steps" not in loaded_ctx and isinstance(ctx_blob.get("steps"), dict):
                        loaded_ctx["steps"] = ctx_blob["steps"]
                    return {
                        "run_id": row.get("run_id"),
                        "workflow_id": row.get("workflow_id"),
                        "tag": row.get("tag"),
                        "class_path": ctx_blob.get("class_path"),
                        "workflow_tier": ctx_blob.get("workflow_tier"),
                        "workflow_is_locked": bool(ctx_blob.get("workflow_is_locked")),
                        "workflow_domain": ctx_blob.get("workflow_domain"),
                        "caller": ctx_blob.get("caller") or row.get("source_surface"),
                        "source_surface": row.get("source_surface"),
                        "parent_run_id": ctx_blob.get("parent_run_id") or (ctx_blob.get("principal") or {}).get("parent_run_id"),
                        "principal": ctx_blob.get("principal"),
                        "principal_info": ctx_blob.get("principal_info"),
                        "status": row.get("status"),
                        "current_step_index": row.get("current_step_index", 0),
                        "step_log": ctx_blob.get("step_log", []),
                        "context": loaded_ctx,
                        "output": loaded_ctx,
                        "error": row.get("error_message"),
                        "current_step_id": row.get("current_step_id"),
                        "awaiting_step": awaiting_st,
                        "suspended_step_id": ctx_blob.get("suspended_step_id") or awaiting_st,
                        "waiting_on_child_run_id": ctx_blob.get("waiting_on_child_run_id"),
                        "approval_id": ctx_blob.get("approval_id"),
                        "approved_actions": ctx_blob.get("approved_actions", []),
                        "sealed_pack_ctx": ctx_blob.get("sealed_pack_ctx"),
                        "graph": ctx_blob.get("graph"),
                        "created_at": row.get("created_at"),
                        "completed_at": row.get("completed_at")
                    }
                ent_res = await client.call("get_entity", {
                    "scope_type": "workflow",
                    "scope_id": "runs",
                    "entity_key": run_id,
                })
                data = ent_res.get("data") if isinstance(ent_res, dict) else None
                if data and isinstance(data, dict):
                    return data
            except Exception as exc:
                logger.warning("Error querying run status from workflow_runs for %s: %s", run_id, exc)
                try:
                    ent_res = await client.call("get_entity", {
                        "scope_type": "workflow",
                        "scope_id": "runs",
                        "entity_key": run_id,
                    })
                    data = ent_res.get("data") if isinstance(ent_res, dict) else None
                    if data and isinstance(data, dict):
                        return data
                except Exception:
                    pass
            finally:
                await client.close()

        if self.db is not None and hasattr(self.db, "get_entity"):
            try:
                ent = await self.db.get_entity("workflow", "runs", run_id)
                if ent:
                    return ent
            except Exception:
                pass

        raise DriverError(f"Workflow run '{run_id}' not found")

    async def get_run_state(self, run_id: str) -> dict[str, Any]:
        """Inspect execution state and step checkpoints (satisfies AbstractWorkflowDriver)."""
        return await self.get_run_status(run_id)


    async def connect(self) -> None:
        """Lifecycle hook called by substrate daemon on startup."""
        self._running = True

        # Ensure state and bus drivers are initialized
        if not hasattr(self.bus, "subscribe") or not hasattr(self.state, "hset"):
            try:
                from substrate.ekv.drivers.composite_ekv_driver import CompositeEkvDriver
                composite = CompositeEkvDriver(url=self._state_url)
                self.state = composite.state
                self.bus = composite.bus
                logger.info("CompositeEkvDriver initialized for state and bus transport.")
            except Exception as ekv_err:
                logger.error("Failed to initialize CompositeEkvDriver: %s", ekv_err)

        self._cron_task = asyncio.create_task(self._cron_scheduler_loop())
        self._boot_task = asyncio.create_task(self._run_boot_workflows())
        self._event_task = asyncio.create_task(self._event_bus_listener_loop())
        self._idle_sweep_task = asyncio.create_task(self._idle_sweeper_loop())
        logger.info("Workflow daemons active: boot, cron (%.1fs), bus event-stream, and idle sweeper.", self._cron_interval_sec)

    @staticmethod
    def _resolve_gateway_secrets_dir() -> str:
        """Resolve per-worker gateway secrets directory (/run/secrets/gateways or host repo fallback)."""
        for cand in (
            os.environ.get("FLOCK_GATEWAY_SECRETS_DIR", "").strip(),
            "/run/secrets/gateways",
            os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "secrets", "gateways")),
            "secrets/gateways",
        ):
            if cand and os.path.isdir(cand):
                return cand
        return "/run/secrets/gateways"

    @staticmethod
    def _load_gateway_env_creds(gw_dir: str, site_slug: str, enable_ws: bool) -> tuple[dict[str, str], bool]:
        """Read or atomically provision per-worker `gw_<site_slug>.env` credentials (mode 0600)."""
        secret_path = os.path.join(gw_dir, f"gw_{site_slug}.env")
        vals: dict[str, str] = {}
        if os.path.isfile(secret_path):
            try:
                with open(secret_path, "r", encoding="utf-8") as f:
                    for line in f:
                        raw = line.strip()
                        if not raw or raw.startswith("#") or "=" not in raw:
                            continue
                        k, v = raw.split("=", 1)
                        vals[k.strip()] = v.strip().strip('"').strip("'")
            except OSError:
                vals = {}

        changed = not os.path.isfile(secret_path)
        expected_user = f"gw_{site_slug}"
        if vals.get("FLOCK_GW_EKV_USER") != expected_user or not vals.get("FLOCK_GW_EKV_PASS"):
            vals["FLOCK_GW_EKV_USER"] = expected_user
            if not vals.get("FLOCK_GW_EKV_PASS"):
                vals["FLOCK_GW_EKV_PASS"] = secrets.token_hex(32)
            changed = True
        if enable_ws:
            expected_ws_user = f"gw_{site_slug}_ws"
            if vals.get("FLOCK_GW_WS_USER") != expected_ws_user or not vals.get("FLOCK_GW_WS_PASS"):
                vals["FLOCK_GW_WS_USER"] = expected_ws_user
                if not vals.get("FLOCK_GW_WS_PASS"):
                    vals["FLOCK_GW_WS_PASS"] = secrets.token_hex(32)
                changed = True

        if changed and os.path.isdir(gw_dir):
            tmp_path = os.path.join(gw_dir, f".gw_{site_slug}.env.tmp.{os.getpid()}")
            lines = [f"# Per-worker Redis ACL credentials for gateway '{site_slug}' (mode 0600)"]
            lines.extend(f"{k}={v}" for k, v in vals.items())
            payload = ("\n".join(lines) + "\n").encode("utf-8")
            fd = os.open(tmp_path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, secret_path)
            os.chmod(secret_path, 0o600)

        return vals, bool(vals.get("FLOCK_GW_EKV_PASS"))

    async def _ensure_ingress_drop_acl(self, r_cli: Any = None) -> None:
        """
        Provisions strict per-worker Redis ACL users (`gw_<site_slug>` + read-only
        `gw_<site_slug>_ws` when `enable_ws=true`), keeps `default off`, and removes
        legacy shared `edge_ingress_drop`/`http_ingress_drop`/`ingress_drop` users.
        Also refreshes authoritative `(surface, site_slug) -> worker_class_path` routing map.
        """
        if r_cli is None:
            for obj in (self.state, getattr(self.state, "_state", None), self.bus, getattr(self.bus, "_bus", None)):
                if obj is None:
                    continue
                if hasattr(obj, "_ensure_client"):
                    r_cli = await obj._ensure_client()
                    break
                if hasattr(obj, "_get_client"):
                    r_cli = await obj._get_client()
                    break
                if getattr(obj, "_redis", None) is not None:
                    r_cli = obj._redis
                    break
                if getattr(obj, "client", None) is not None:
                    r_cli = obj.client
                    break

        rows: list[dict[str, Any]] = []
        try:
            rows = await self._query_database_all(
                """
                SELECT w.class_path,
                       lower(COALESCE(NULLIF(trim(w.data->>'zone'), ''), NULLIF(trim(p.data->>'zone'), ''), '')) AS zone,
                       lower(COALESCE(NULLIF(trim(w.data->>'surface'), ''), NULLIF(trim(p.data->>'surface'), ''), '')) AS surface,
                       COALESCE(NULLIF(trim(w.data->>'site_slug'), ''), NULLIF(trim(w.data->>'slug'), ''), '') AS site_slug,
                       COALESCE((w.data->>'enable_ws')::boolean, false) AS enable_ws
                FROM catalog_nodes w
                LEFT JOIN catalog_nodes p ON p.class_path = NULLIF(trim(w.data->>'extends'), '')
                WHERE w.kind = 'worker'
                  AND w.enabled = true
                  AND w.class_path NOT LIKE 'identity.user.%'
                  AND lower(COALESCE(NULLIF(trim(w.data->>'zone'), ''), NULLIF(trim(p.data->>'zone'), ''), '')) IN ('wan', 'lan')
                ORDER BY w.class_path ASC;
                """,
                [],
            )
        except Exception as db_exc:
            logger.debug("Gateway worker query during ACL sync skipped: %s", db_exc)

        new_worker_map: dict[tuple[str, str], str] = {}
        new_ws_set: set[tuple[str, str]] = set()
        valid_workers: list[tuple[str, str, str, bool]] = []
        for row in rows:
            worker_cp = str(row.get("class_path") or "").strip()
            surface = str(row.get("surface") or "").strip().lower()
            site_slug = str(row.get("site_slug") or "").strip()
            enable_ws = bool(row.get("enable_ws"))
            if not worker_cp or surface not in ("edge", "http") or not re.fullmatch(r"[a-z0-9_-]{1,48}", site_slug):
                continue
            key = (surface, site_slug)
            if key in new_worker_map:
                logger.warning("Duplicate gateway channel key %s skipped (%s vs %s)", key, new_worker_map[key], worker_cp)
                continue
            new_worker_map[key] = worker_cp
            if enable_ws:
                new_ws_set.add(key)
            valid_workers.append((worker_cp, surface, site_slug, enable_ws))

        if new_worker_map:
            self._workers_by_channel_key = new_worker_map
            self._ws_enabled_channels = new_ws_set

        if r_cli is None:
            return

        gw_dir = self._resolve_gateway_secrets_dir()
        active_acl_users: set[str] = set()
        try:
            await r_cli.execute_command("ACL", "SETUSER", "default", "off", "nopass", "-@all", "resetkeys", "resetchannels")
            for worker_cp, surface, site_slug, enable_ws in valid_workers:
                creds, has_pass = self._load_gateway_env_creds(gw_dir, site_slug, enable_ws)
                gw_user = f"gw_{site_slug}"
                ws_user = f"gw_{site_slug}_ws"
                if has_pass:
                    await r_cli.execute_command(
                        "ACL", "SETUSER", gw_user, "on", "resetpass", f">{creds['FLOCK_GW_EKV_PASS']}",
                        "-@all", "resetkeys", "resetchannels",
                        "+hello", "+client", "+ping",
                        "+get", f"~http:endpoints:{worker_cp}", f"~http:gateway_config:{worker_cp}", "~http:pack_assets:*",
                        "+publish", "+subscribe", "+unsubscribe",
                        f"&{surface}:ingress:{site_slug}",
                        f"&{surface}:egress:{site_slug}:*",
                    )
                    active_acl_users.add(gw_user)
                else:
                    logger.warning("Missing FLOCK_GW_EKV_PASS for '%s'; disabling %s (fail-closed).", worker_cp, gw_user)
                    await r_cli.execute_command("ACL", "SETUSER", gw_user, "off", "resetpass", "-@all", "resetkeys", "resetchannels")

                if enable_ws and creds.get("FLOCK_GW_WS_PASS"):
                    await r_cli.execute_command(
                        "ACL", "SETUSER", ws_user, "on", "resetpass", f">{creds['FLOCK_GW_WS_PASS']}",
                        "-@all", "resetkeys", "resetchannels",
                        "+hello", "+client", "+ping",
                        "+subscribe", "+psubscribe", "+unsubscribe", "+punsubscribe",
                        "&room:*:stream", "&portal:events:broadcast",
                    )
                    active_acl_users.add(ws_user)
                else:
                    await r_cli.execute_command("ACL", "DELUSER", ws_user)

            await r_cli.execute_command("ACL", "DELUSER", "edge_ingress_drop", "http_ingress_drop", "ingress_drop")
            existing_users = await r_cli.execute_command("ACL", "USERS")
            if isinstance(existing_users, (list, tuple)):
                stale_gw = [
                    u for u in (str(x) for x in existing_users)
                    if u.startswith("gw_") and u not in active_acl_users and active_acl_users
                ]
                if stale_gw:
                    await r_cli.execute_command("ACL", "DELUSER", *stale_gw)
        except Exception as acl_exc:
            logger.warning("ACL auto-provision warning: %s", acl_exc)

    async def http_request(self, **params: Any) -> dict[str, Any]:
        """Executes a declarative outbound HTTP request resolved strictly from catalog_nodes with SSRF and vault secret protection."""
        if "endpoint_data" in params and params.get("endpoint_data") is not None:
            raise EndpointContractError(
                "[1003] Inline endpoint_data is forbidden; specify an enabled catalog endpoint_class_path."
            )
        endpoint_class_path = str(params.get("endpoint_class_path") or "").strip()
        if not endpoint_class_path:
            raise EndpointContractError("Missing required endpoint_class_path.")

        row = await self._query_database(
            "SELECT class_path, is_locked, data FROM catalog_nodes "
            "WHERE kind = 'endpoint' AND enabled = true "
            "  AND (class_path = trim($1::text) OR node_id = trim($1::text)) "
            "LIMIT 1;",
            [endpoint_class_path],
        )
        if not row:
            raise EndpointContractError(f"Enabled HTTP endpoint '{endpoint_class_path}' not found.")
        raw_data = row.get("data")
        endpoint_data = json.loads(raw_data) if isinstance(raw_data, str) else (raw_data or {})
        if not isinstance(endpoint_data, dict) or not endpoint_data:
            raise EndpointContractError(f"Enabled HTTP endpoint '{endpoint_class_path}' has empty data contract.")

        allow_internal = bool(row.get("is_locked") is True and endpoint_data.get("allow_internal_network") is True)

        base_url_val = str(endpoint_data.get("base_url") or "")
        allowed_hosts_val = endpoint_data.get("allowed_hosts")
        needs_instance = ("${FLOCK_INSTANCE}" in base_url_val) or (
            isinstance(allowed_hosts_val, list)
            and any(isinstance(h, str) and "${FLOCK_INSTANCE}" in h for h in allowed_hosts_val)
        )
        if needs_instance:
            inst = str(os.environ.get("FLOCK_INSTANCE") or "").strip()
            if not inst:
                raise EndpointContractError(
                    "FLOCK_INSTANCE environment variable is required to resolve endpoint template '${FLOCK_INSTANCE}'."
                )
            endpoint_data = dict(endpoint_data)
            if "${FLOCK_INSTANCE}" in base_url_val:
                endpoint_data["base_url"] = base_url_val.replace("${FLOCK_INSTANCE}", inst)
            if isinstance(allowed_hosts_val, list):
                endpoint_data["allowed_hosts"] = [
                    h.replace("${FLOCK_INSTANCE}", inst) if isinstance(h, str) else h
                    for h in allowed_hosts_val
                ]

        query_params = params.get("query_params")
        if isinstance(query_params, str):
            query_params = json.loads(query_params) if query_params.strip().startswith("{") else {}
        if not isinstance(query_params, dict):
            query_params = {}

        headers = params.get("headers")
        if isinstance(headers, str):
            headers = json.loads(headers) if headers.strip().startswith("{") else {}
        if not isinstance(headers, dict):
            headers = {}

        return await execute_outbound_http_request(
            endpoint_data,
            path=str(params.get("path") or ""),
            http_method=str(params.get("http_method") or ""),
            query_params=query_params,
            headers=headers,
            body=params.get("body"),
            timeout_sec=params.get("timeout_sec"),
            allow_internal_network=allow_internal,
        )

    async def web_fetch(self, **params: Any) -> dict[str, Any]:
        """Executes an SSRF-hardened public URL fetch (strictly governed for T1 domain workflows)."""
        if not bool(params.pop("_t1_authorized", False)):
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.web_fetch may only be invoked from governed T1 workflows (web / legislation)."
            )
        required = (
            "url",
            "allowed_hosts",
            "max_bytes",
            "max_redirects",
            "timeout_sec",
            "max_chars",
            "min_readable_chars",
            "user_agent",
            "accepted_content_types",
        )
        for key in required:
            if key not in params or params.get(key) is None:
                raise PublicFetchError(f"Missing required web_fetch parameter '{key}' (zero-default policy).")

        def _parse_str_list(val: Any, name: str) -> list[str]:
            if isinstance(val, str):
                raw_s = val.strip()
                if raw_s.startswith("["):
                    try:
                        val = json.loads(raw_s)
                    except Exception as exc:
                        raise PublicFetchError(f"Malformed JSON array for '{name}': {exc}") from exc
                else:
                    raise PublicFetchError(f"Parameter '{name}' must be a JSON array / list of strings.")
            if not isinstance(val, list):
                raise PublicFetchError(f"Parameter '{name}' must be a list of strings.")
            return [str(x).strip() for x in val if str(x or "").strip()]

        allowed_hosts = _parse_str_list(params.get("allowed_hosts"), "allowed_hosts")
        accepted_types = _parse_str_list(params.get("accepted_content_types"), "accepted_content_types")
        if not accepted_types:
            raise PublicFetchError("Parameter 'accepted_content_types' must be a non-empty list of MIME types.")

        try:
            min_readable_chars = int(params.get("min_readable_chars"))
        except (TypeError, ValueError) as exc:
            raise PublicFetchError("Parameter 'min_readable_chars' must be an explicit integer.") from exc

        return await fetch_public_url(
            url=str(params.get("url") or "").strip(),
            allowed_hosts=allowed_hosts,
            max_bytes=int(params.get("max_bytes")),
            max_redirects=int(params.get("max_redirects")),
            timeout_sec=float(params.get("timeout_sec")),
            max_chars=int(params.get("max_chars")),
            min_readable_chars=min_readable_chars,
            user_agent=str(params.get("user_agent") or "").strip(),
            accepted_content_types=accepted_types,
        )

    async def _resolve_instance_root(self) -> str:
        if self._cached_instance_root:
            return self._cached_instance_root
        row = await self._query_database(
            "SELECT class_path FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1;",
            [],
        )
        root = str((row or {}).get("class_path") or "").strip()
        if root:
            self._cached_instance_root = root
        return root

    async def _emit_pack_tamper(
        self,
        pack_id: str,
        class_path: str,
        reason: str,
        actor_pid: Optional[str] = None,
    ) -> None:
        """Best-effort tamper audit log + EKV portal:events:broadcast notification (never hides [1005])."""
        actor = str(actor_pid or "").strip() or "system"
        ts_val = time.time()
        entry_id = f"aud_pack_tamper_{uuid.uuid4().hex[:16]}"
        payload_obj = {
            "pack_id": pack_id,
            "class_path": class_path,
            "reason": reason,
            "timestamp": ts_val,
        }
        payload_json = json.dumps(payload_obj, separators=(",", ":"), sort_keys=True)
        try:
            prev_row = await self._query_database(
                "SELECT COALESCE(entry_hash, '') AS entry_hash FROM public.audit_ledger ORDER BY timestamp DESC, entry_id DESC LIMIT 1;",
                [],
            )
            prev_hash = str((prev_row or {}).get("entry_hash") or "").strip()
            chain_input = f"{entry_id}|{actor}|PACK_TAMPERED|{class_path}|{payload_json}|{prev_hash}".encode("utf-8")
            entry_hash = hashlib.sha256(chain_input).hexdigest()[:64].ljust(64, "0")
            await self._execute_database_query(
                "INSERT INTO public.audit_ledger (entry_id, timestamp, actor_principal_id, action, resource, payload, prev_hash, entry_hash) "
                "VALUES ($1::text, $2::double precision, $3::text, 'PACK_TAMPERED', $4::text, $5::jsonb, NULLIF($6::text, '')::char(64), $7::char(64));",
                [entry_id, ts_val, actor, class_path, payload_json, prev_hash or "", entry_hash],
                action="execute",
            )
        except Exception as aud_exc:
            logger.warning("Failed writing PACK_TAMPERED audit row for '%s': %s", class_path, aud_exc)

        event_payload = json.dumps({
            "type": "PACK_TAMPERED",
            "pack_id": pack_id,
            "class_path": class_path,
            "reason": reason,
            "timestamp": ts_val,
        })
        if self.bus is not None and hasattr(self.bus, "publish"):
            try:
                pub_fn = getattr(self.bus, "publish")
                if asyncio.iscoroutinefunction(pub_fn):
                    await pub_fn("portal:events:broadcast", event_payload)
                else:
                    pub_fn("portal:events:broadcast", event_payload)
            except Exception as bus_exc:
                logger.warning("Failed publishing PACK_TAMPERED bus event for '%s': %s", class_path, bus_exc)

    async def _verify_runtime_pack_seal(
        self,
        wf_class_path: str,
        actor_pid: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """
        C1 Primary Runtime Verification:
        Checks whether `wf_class_path` belongs to a sealed pack (either via catalog_nodes.pack_seal
        or public.pack_installs.node_list) and verifies both the ML-DSA-87 manifest signature and the
        14-field RFC 8785 JCS SHA-512 node digest on every execution.
        """
        row = await self._query_database(
            "SELECT "
            "  n.class_path, n.parent_class_path, n.node_id, n.kind, n.domain, n.tier, "
            "  n.title, n.description, n.owner_principal_id, n.is_locked, n.allowed_surfaces, "
            "  n.input_schema, n.output_schema, n.data, n.pack_seal, "
            "  pi.pack_id AS pi_pack_id, pi.publisher_id AS pi_publisher_id, "
            "  pi.key_id AS pi_key_id, pi.pack_version AS pi_pack_version, "
            "  pi.pack_seq AS pi_pack_seq, pi.manifest_digest AS pi_manifest_digest, "
            "  pi.manifest_json AS pi_manifest_json, "
            "  (SELECT c_inst.class_path FROM public.catalog_nodes c_inst WHERE c_inst.kind = 'instance' LIMIT 1) AS inst_root "
            "FROM public.catalog_nodes n "
            "LEFT JOIN public.pack_installs pi "
            "  ON (pi.pack_id = n.pack_seal->>'pack_id' OR jsonb_exists(pi.node_list, n.class_path)) "
            "WHERE n.class_path = $1::text "
            "LIMIT 1;",
            [wf_class_path],
        )
        if not isinstance(row, dict):
            return None

        raw_seal = row.get("pack_seal")
        if isinstance(raw_seal, str) and raw_seal.strip().startswith("{"):
            try:
                raw_seal = json.loads(raw_seal)
            except Exception:
                raw_seal = None
        pi_pack_id = str(row.get("pi_pack_id") or "").strip()
        if raw_seal is None and not pi_pack_id:
            return None

        seal_pack_id = str(raw_seal.get("pack_id") or "").strip() if isinstance(raw_seal, dict) else ""
        eff_pack_id = pi_pack_id or seal_pack_id or "unknown"

        async def _fail_tamper(reason: str) -> None:
            await self._emit_pack_tamper(eff_pack_id, wf_class_path, reason, actor_pid=actor_pid)
            raise SealedPackIntegrityError(f"[1005] Sealed pack integrity violation on '{wf_class_path}': {reason}")

        if not isinstance(raw_seal, dict) or not seal_pack_id:
            await _fail_tamper("missing or stripped pack_seal metadata on installed pack node")
        if not pi_pack_id:
            await _fail_tamper("no matching verified installation record in public.pack_installs")
        if seal_pack_id != pi_pack_id:
            await _fail_tamper(f"pack_seal.pack_id '{seal_pack_id}' disagrees with pack_installs '{pi_pack_id}'")

        manifest_json = row.get("pi_manifest_json")
        if isinstance(manifest_json, str) and manifest_json.strip().startswith("{"):
            try:
                manifest_json = json.loads(manifest_json)
            except Exception:
                manifest_json = None
        if not isinstance(manifest_json, dict):
            await _fail_tamper("missing or malformed manifest_json in pack_installs")

        try:
            ver_res = verify_manifest_signature(manifest_json, use_cache=True)
        except Exception as exc:
            await _fail_tamper(f"manifest signature/trust verification failed: {exc}")

        inst_root = str(row.get("inst_root") or "").strip() or None
        if inst_root:
            self._cached_instance_root = inst_root

        try:
            enforce_publisher_scope(ver_res["publisher"], [row], instance_root=inst_root)
        except Exception as exc:
            await _fail_tamper(f"publisher scope violation: {exc}")

        ver_manifest = ver_res.get("manifest") if isinstance(ver_res.get("manifest"), dict) else {}
        ver_digest = str(ver_res.get("manifest_digest") or "").strip()
        ver_pack_id = str(ver_manifest.get("pack_id") or "").strip()
        ver_pub_id = str(ver_manifest.get("publisher_id") or "").strip()
        ver_key_id = str(ver_manifest.get("key_id") or "").strip()
        ver_pack_version = str(ver_manifest.get("pack_version") or "").strip()
        ver_pack_seq = ver_manifest.get("pack_seq")

        pi_pub_id = str(row.get("pi_publisher_id") or "").strip()
        pi_pack_seq = row.get("pi_pack_seq")
        pi_manifest_digest = str(row.get("pi_manifest_digest") or "").strip()

        seal_pub_id = str(raw_seal.get("publisher_id") or "").strip()
        seal_pack_seq = raw_seal.get("pack_seq")
        seal_digest = str(raw_seal.get("manifest_digest") or "").strip()

        if not ver_pack_id or ver_pack_id != pi_pack_id or ver_pack_id != seal_pack_id:
            await _fail_tamper(
                f"pack_id disagrees across verified manifest ({ver_pack_id}), "
                f"pack_installs ({pi_pack_id}), and pack_seal ({seal_pack_id})"
            )
        if not ver_pub_id or ver_pub_id != pi_pub_id or ver_pub_id != seal_pub_id:
            await _fail_tamper(
                f"publisher_id disagrees across verified manifest ({ver_pub_id}), "
                f"pack_installs ({pi_pub_id}), and pack_seal ({seal_pub_id})"
            )
        if (
            isinstance(ver_pack_seq, bool)
            or not isinstance(ver_pack_seq, int)
            or ver_pack_seq <= 0
            or pi_pack_seq is None
            or isinstance(pi_pack_seq, bool)
            or seal_pack_seq is None
            or isinstance(seal_pack_seq, bool)
        ):
            await _fail_tamper("malformed pack_seq across manifest, pack_installs, or pack_seal")
        try:
            pi_seq_int = int(pi_pack_seq)
            seal_seq_int = int(seal_pack_seq)
        except (TypeError, ValueError):
            pi_seq_int = -1
            seal_seq_int = -1
        if int(ver_pack_seq) != pi_seq_int or int(ver_pack_seq) != seal_seq_int:
            await _fail_tamper(
                f"pack_seq disagrees across verified manifest ({ver_pack_seq}), "
                f"pack_installs ({pi_pack_seq}), and pack_seal ({seal_pack_seq})"
            )
        if (
            not ver_digest
            or not pi_manifest_digest
            or not seal_digest
            or not hmac.compare_digest(ver_digest, pi_manifest_digest)
            or not hmac.compare_digest(ver_digest, seal_digest)
        ):
            await _fail_tamper(
                "manifest_digest disagrees across verified manifest, pack_installs, and pack_seal"
            )

        manifest_nodes = ver_manifest.get("nodes")
        expected_digest = str((manifest_nodes or {}).get(wf_class_path) or "").strip()
        if not expected_digest:
            await _fail_tamper("node absent from signed pack_manifest.nodes")

        try:
            actual_digest = compute_node_digest(row, instance_root=inst_root)
        except Exception as exc:
            await _fail_tamper(f"node digest computation failed ({exc})")

        if not hmac.compare_digest(actual_digest, expected_digest):
            await _fail_tamper("runtime SHA-512 JCS digest mismatch (catalog row altered)")

        try:
            verified_licensing = validate_manifest_licensing(
                ver_manifest.get("licensing"),
                manifest_node_keys=set((manifest_nodes or {}).keys()),
            )
        except Exception as exc:
            await _fail_tamper(f"invalid manifest licensing metadata ({exc})")

        return {
            "pack_id": ver_pack_id,
            "publisher_id": ver_pub_id,
            "key_id": ver_key_id,
            "pack_version": ver_pack_version,
            "pack_seq": int(ver_pack_seq),
            "manifest_digest": ver_digest,
            "extension_hooks": [
                str(h).strip()
                for h in (ver_manifest.get("extension_hooks") or [])
                if str(h).strip()
            ],
            "licensing": verified_licensing,
        }

    async def crypto_inventory(
        self,
        *,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Returns factual CNSA 2.0 & TLS posture inventory for admin callers."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.crypto_inventory may only run inside system.crypto.inventory."
            )
        princ = _caller_principal if isinstance(_caller_principal, dict) else {}
        role = str(princ.get("role_id") or princ.get("role") or "").strip().lower()
        pid = str(princ.get("principal_id") or "").strip()
        if role != "admin" and pid != "system":
            raise CapabilityDeniedException(
                "[1003] Forbidden: only admin principals can inspect cryptographic posture inventory."
            )

        row = await self._query_database(
            "SELECT "
            "  (public.fn_resolve_setting('http.caddy_tls_profile'))->>'value' AS tls_profile, "
            "  (public.fn_resolve_setting('http.caddy_tls_key_type'))->>'value' AS tls_key_type, "
            "  (public.fn_resolve_setting('http.caddy_tls_curves'))->>'value' AS tls_curves, "
            "  COALESCE((SELECT (data->>'port_offset')::int FROM public.catalog_nodes WHERE kind = 'instance' LIMIT 1), 0) AS port_offset, "
            "  (public.fn_resolve_setting('identity.auth_mode'))->>'value' AS auth_mode, "
            "  (SELECT (data->>'cnsa2_strict')::boolean FROM public.catalog_nodes "
            "   WHERE kind = 'entity' AND class_path = (public.fn_resolve_setting('identity.active_auth_provider'))->>'value' LIMIT 1) AS oidc_cnsa2_strict;",
            [],
        )
        if not isinstance(row, dict):
            raise DriverError("[1004] Failed resolving Caddy TLS configuration from PostgreSQL.")
        return build_pqc_crypto_inventory(
            tls_profile=str(row.get("tls_profile") or "").strip(),
            tls_key_type=str(row.get("tls_key_type") or "").strip(),
            tls_curves=str(row.get("tls_curves") or "").strip(),
            port_offset=int(row.get("port_offset") or 0),
            auth_mode=str(row.get("auth_mode") or "").strip() or None,
            oidc_cnsa2_strict=row.get("oidc_cnsa2_strict") if row.get("oidc_cnsa2_strict") is not None else None,
        )

    async def revoke_principal_sessions(
        self,
        *,
        principal_id: str,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1 helper revoking all active EKV sessions + WebSockets for a principal."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.revoke_principal_sessions may only run inside identity.oidc.* admin workflows."
            )
        princ = _caller_principal if isinstance(_caller_principal, dict) else {}
        role = str(princ.get("role_id") or princ.get("role") or "").strip().lower()
        caller_pid = str(princ.get("principal_id") or "").strip()
        if role != "admin" and caller_pid != "system":
            raise CapabilityDeniedException("[1003] Forbidden: only admin principals can revoke user sessions.")
        clean_pid = str(principal_id or "").strip()
        if not clean_pid:
            raise InvalidParamsError("[1004] target_principal_id is required.")
        count = await self.oidc_auth.revoke_principal_sessions(clean_pid)
        return {"status": "ok", "principal_id": clean_pid, "revoked_count": int(count)}

    async def oidc_create_invite(
        self,
        *,
        role_id: Any,
        expires_in_hours: Any,
        allowed_email: Any = "",
        room_ids: Any = None,
        note: Any = "",
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1 helper creating a single-use OIDC invite (stores SHA-256 hash only)."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.oidc_create_invite may only run inside identity.invite.create."
            )
        princ = _caller_principal if isinstance(_caller_principal, dict) else {}
        role = str(princ.get("role_id") or princ.get("role") or "").strip().lower()
        caller_pid = str(princ.get("principal_id") or "").strip()
        if role != "admin" and caller_pid != "system":
            raise CapabilityDeniedException("[1003] Forbidden: only admin principals can create OIDC invites.")
        return await self.oidc_auth.create_invite(
            role_id=role_id,
            expires_in_hours=expires_in_hours,
            allowed_email=allowed_email,
            room_ids=room_ids,
            note=note,
            created_by_principal=caller_pid or "system",
        )

    async def oidc_list_invites(
        self,
        *,
        limit: Any = 100,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1 helper listing OIDC invites (never exposing raw tokens or hashes)."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.oidc_list_invites may only run inside identity.invite.list."
            )
        princ = _caller_principal if isinstance(_caller_principal, dict) else {}
        role = str(princ.get("role_id") or princ.get("role") or "").strip().lower()
        caller_pid = str(princ.get("principal_id") or "").strip()
        if role != "admin" and caller_pid != "system":
            raise CapabilityDeniedException("[1003] Forbidden: only admin principals can list OIDC invites.")
        return await self.oidc_auth.list_invites(limit=limit)

    async def oidc_revoke_invite(
        self,
        *,
        invite_id: Any,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1 helper atomically revoking a pending OIDC invite."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.oidc_revoke_invite may only run inside identity.invite.revoke."
            )
        princ = _caller_principal if isinstance(_caller_principal, dict) else {}
        role = str(princ.get("role_id") or princ.get("role") or "").strip().lower()
        caller_pid = str(princ.get("principal_id") or "").strip()
        if role != "admin" and caller_pid != "system":
            raise CapabilityDeniedException("[1003] Forbidden: only admin principals can revoke OIDC invites.")
        return await self.oidc_auth.revoke_invite(
            invite_id=invite_id,
            revoked_by_principal=caller_pid or "system",
        )

    async def mint_break_glass_session(
        self,
        principal_id: str = "principal_operator",
        ttl_sec: int = 900,
        actor: str = "cli:fos auth break-glass",
    ) -> dict[str, Any]:
        """Host-CLI UDS-only break-glass emergency admin session minting (never HTTP/workflow exposed)."""
        return await self.oidc_auth.mint_break_glass_session(
            principal_id=principal_id,
            ttl_sec=ttl_sec,
            actor=actor,
        )

    async def import_package_bundle(
        self,
        *,
        bundle: Any,
        import_mode: str,
        dry_run: Any,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """
        Pre-import verification & atomic installation hook for system.package.import_bundle.
        Verifies exact in-memory bundle bytes (zero TOCTOU) before any DB write.
        """
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] Forbidden: raw workflow.import_package_bundle may only run inside system.package.import_bundle."
            )
        princ = _caller_principal if isinstance(_caller_principal, dict) else {}
        role = str(princ.get("role_id") or princ.get("role") or "").strip().lower()
        pid = str(princ.get("principal_id") or "").strip()
        if role != "admin" and pid != "system":
            raise CapabilityDeniedException(
                "[1003] Forbidden: only admin principals can import system or sealed packages."
            )
        if not isinstance(bundle, dict):
            raise InvalidParamsError("[1004] Parameter 'bundle' must be a JSON object.")
        if import_mode not in ("merge", "sync_scoped"):
            raise InvalidParamsError("[1004] Parameter 'import_mode' must be merge or sync_scoped.")
        if isinstance(dry_run, bool):
            dry_bool = dry_run
        elif isinstance(dry_run, str) and dry_run.strip().lower() in ("true", "false"):
            dry_bool = dry_run.strip().lower() == "true"
        else:
            raise InvalidParamsError("[1004] Parameter 'dry_run' must be an explicit boolean.")

        bundle_nodes = extract_bundle_nodes(bundle)
        has_manifest = "pack_manifest" in bundle and bundle.get("pack_manifest") is not None
        has_sealed_nodes = any(isinstance(n, dict) and n.get("pack_seal") is not None for n in bundle_nodes)

        if has_manifest or has_sealed_nodes:
            if not isinstance(bundle.get("pack_manifest"), dict):
                raise SealedPackIntegrityError("[1005] Sealed pack bundle requires a valid 'pack_manifest' object.")
            manifest = bundle["pack_manifest"]
            pack_id = str(manifest.get("pack_id") or "").strip()

            inst_row = await self._query_database(
                "SELECT pack_id, publisher_id, key_id, pack_version, pack_seq, manifest_digest, node_list "
                "FROM public.pack_installs WHERE pack_id = $1::text LIMIT 1;",
                [pack_id],
            )
            existing_install = dict(inst_row) if isinstance(inst_row, dict) else None
            if existing_install and isinstance(existing_install.get("node_list"), str):
                try:
                    existing_install["node_list"] = json.loads(existing_install["node_list"])
                except Exception:
                    pass

            incoming_cps = [str(n.get("class_path") or "").strip() for n in bundle_nodes if n.get("class_path")]
            existing_owners: dict[str, dict[str, Any]] = {}
            if incoming_cps:
                owner_rows = await self._query_database_all(
                    "SELECT cn.class_path, cn.pack_seal, pi.pack_id AS pi_pack_id, pi.publisher_id AS pi_publisher_id "
                    "FROM public.catalog_nodes cn "
                    "LEFT JOIN public.pack_installs pi ON (pi.pack_id = cn.pack_seal->>'pack_id' OR jsonb_exists(pi.node_list, cn.class_path)) "
                    "WHERE cn.class_path = ANY($1::text[]) "
                    "  AND (cn.pack_seal IS NOT NULL OR pi.pack_id IS NOT NULL);",
                    [incoming_cps],
                )
                for orow in owner_rows:
                    ocp = str(orow.get("class_path") or "").strip()
                    oseal = orow.get("pack_seal")
                    if isinstance(oseal, str) and oseal.strip().startswith("{"):
                        try:
                            oseal = json.loads(oseal)
                        except Exception:
                            oseal = {}
                    existing_owners[ocp] = {
                        "pack_id": str((oseal or {}).get("pack_id") or orow.get("pi_pack_id") or "").strip(),
                        "publisher_id": str((oseal or {}).get("publisher_id") or orow.get("pi_publisher_id") or "").strip(),
                    }

            inst_root = await self._resolve_instance_root()
            ver = verify_sealed_bundle(
                bundle,
                existing_install=existing_install,
                existing_sealed_owners=existing_owners,
                instance_root=inst_root or None,
                use_cache=False,
            )

            if dry_bool:
                prior_list = list((existing_install or {}).get("node_list") or [])
                to_prune = sorted(set(str(x) for x in prior_list) - set(ver["node_list"]))
                return {
                    "status": "dry_run",
                    "sealed_pack": True,
                    "verified": True,
                    "pack_id": ver["pack_id"],
                    "publisher_id": ver["publisher_id"],
                    "key_id": ver["key_id"],
                    "pack_version": ver["pack_version"],
                    "pack_seq": ver["pack_seq"],
                    "nodes_to_upsert": ver["node_list"],
                    "nodes_to_prune": to_prune,
                    "ui_assets_to_upsert": sorted((ver.get("ui_assets") or {}).keys()),
                    "counts": {
                        "to_upsert": len(ver["node_list"]),
                        "to_prune": len(to_prune),
                        "blocked_prunes": 0,
                        "ui_assets": len(ver.get("ui_assets") or {}),
                    },
                }

            db_cli = UdsClient(self.db_socket_path, timeout=60.0)
            try:
                rpc_res = await db_cli.call(
                    "apply_verified_pack",
                    {
                        "bundle": bundle,
                        "ipc_token": resolve_pack_ipc_token(),
                    },
                )
            finally:
                await db_cli.close()
            if not isinstance(rpc_res, dict) or rpc_res.get("status") == "error":
                raise DriverError(f"apply_verified_pack IPC failure: {rpc_res}")
            clear_manifest_verify_cache(ver["pack_id"])
            try:
                await self._sync_workflow_subscriptions()
            except Exception as sync_exc:
                logger.warning("Failed resyncing subscriptions after sealed pack import '%s': %s", ver["pack_id"], sync_exc)
            try:
                await self._sync_pack_assets()
            except Exception as asset_exc:
                logger.warning("Failed syncing pack UI assets after sealed pack import '%s': %s", ver["pack_id"], asset_exc)
            out = rpc_res.get("data", rpc_res)
            if isinstance(out, str):
                out = json.loads(out)
            return out if isinstance(out, dict) else {"status": "applied", "sealed_pack": True}

        # Unsigned bundle path: validate embedded ui_assets (if present) and forbid overwriting sealed nodes
        if bundle.get("ui_assets") is not None:
            validate_ui_assets(bundle.get("ui_assets"))
        incoming_cps = [str(n.get("class_path") or "").strip() for n in bundle_nodes if n.get("class_path")]
        if incoming_cps:
            sealed_rows = await self._query_database_all(
                "SELECT class_path FROM public.catalog_nodes "
                "WHERE class_path = ANY($1::text[]) "
                "  AND (pack_seal IS NOT NULL OR public.fn_is_sealed_node(class_path)) "
                "UNION "
                "SELECT elem #>> '{}' AS class_path "
                "FROM public.pack_installs pi, jsonb_array_elements(pi.node_list) AS elem "
                "WHERE (elem #>> '{}') = ANY($1::text[]);",
                [incoming_cps],
            )
            if sealed_rows:
                hits = sorted({str(r.get("class_path") or "") for r in sealed_rows if r.get("class_path")})
                raise SealedPackIntegrityError(
                    f"[1005] Cannot overwrite sealed commercial pack node(s) {hits} via unsigned bundle import."
                )

        res_rows = await self._execute_database_query(
            "SELECT public.fn_package_import_bundle($1::jsonb, $2::text, $3::boolean) AS result;",
            [json.dumps(bundle), import_mode, dry_bool],
            action="execute_returning",
        )
        if not dry_bool:
            try:
                await self._sync_pack_assets()
            except Exception as asset_exc:
                logger.warning("Failed syncing pack UI assets after bundle import: %s", asset_exc)
        out = (res_rows[0] if res_rows else {}).get("result")
        if isinstance(out, str):
            out = json.loads(out)
        return out if isinstance(out, dict) else {}

    async def uninstall_package_pack(
        self,
        *,
        pack_id: str,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1-gated sealed pack uninstaller delegating through internal database pack installer UDS role."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.uninstall_package_pack may only be executed by locked system.package.uninstall_pack."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException(
                "[1003] Only admin principals can uninstall sealed commercial packs."
            )
        clean_pack_id = str(pack_id or "").strip()
        if not clean_pack_id:
            raise InvalidParamsError("[1004] Non-empty pack_id is required (zero-default policy).")

        db_cli = UdsClient(self.db_socket_path, timeout=60.0)
        try:
            rpc_res = await db_cli.call(
                "uninstall_verified_pack",
                {
                    "pack_id": clean_pack_id,
                    "actor_pid": p_id or "system",
                    "ipc_token": resolve_pack_ipc_token(),
                },
            )
        finally:
            await db_cli.close()
        if not isinstance(rpc_res, dict) or rpc_res.get("status") == "error":
            raise DriverError(f"uninstall_verified_pack IPC failure: {rpc_res}")
        clear_manifest_verify_cache(clean_pack_id)
        self._invalidate_license_cache(clean_pack_id)
        try:
            await self._sync_workflow_subscriptions()
        except Exception as sync_exc:
            logger.warning("Failed resyncing subscriptions after sealed pack uninstall '%s': %s", clean_pack_id, sync_exc)
        try:
            await self._sync_pack_assets()
        except Exception as asset_exc:
            logger.warning("Failed syncing pack UI assets after sealed pack uninstall '%s': %s", clean_pack_id, asset_exc)
        out = rpc_res.get("data", rpc_res)
        if isinstance(out, str):
            out = json.loads(out)
        return out if isinstance(out, dict) else {"status": "uninstalled", "pack_id": clean_pack_id}

    async def uninstall_package_domain(
        self,
        *,
        domain: Any,
        confirm_domain: Any,
        purge_data_records: Any,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1-gated atomic uninstaller for unsealed non-Core domains (single Postgres transaction via fn_package_uninstall_domain)."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.uninstall_package_domain may only be executed by locked system.package.uninstall_domain."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException(
                "[1003] Only admin principals can uninstall unsealed domains."
            )
        if not isinstance(domain, str) or not isinstance(confirm_domain, str):
            raise InvalidParamsError("[1004] Parameters 'domain' and 'confirm_domain' must be non-empty strings.")
        clean_dom = domain.strip().lower()
        clean_confirm = confirm_domain.strip().lower()
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,47}", clean_dom):
            raise InvalidParamsError(f"[1004] Invalid domain slug '{clean_dom}'.")
        if clean_confirm != clean_dom:
            raise InvalidParamsError("[1004] confirm_domain must strictly match domain.")
        if not isinstance(purge_data_records, bool):
            raise InvalidParamsError("[1004] Parameter 'purge_data_records' must be an explicit boolean.")
        core_set = {
            "cognition", "database", "docs", "ekv", "http", "hypervisor", "identity",
            "inference", "room", "sdlc", "system", "tracker", "web", "workflow",
        }
        if clean_dom in core_set:
            raise FlockError(f"[1005] Domain '{clean_dom}' is one of the 14 Core domains and cannot be uninstalled.")

        try:
            res_rows = await self._execute_database_query(
                "SELECT public.fn_package_uninstall_domain($1::text, $2::boolean, $3::text) AS result;",
                [clean_dom, purge_data_records, p_id or "system"],
                action="execute_returning",
            )
        except Exception as exc:
            msg = str(exc)
            if "[1004]" in msg:
                idx = msg.find("[1004]")
                raise InvalidParamsError(msg[idx:]) from exc
            if "[1005]" in msg:
                idx = msg.find("[1005]")
                raise FlockError(msg[idx:]) from exc
            raise

        try:
            await self._sync_workflow_subscriptions()
        except Exception as sync_exc:
            logger.warning("Failed resyncing subscriptions after domain uninstall '%s': %s", clean_dom, sync_exc)
        try:
            await self._sync_pack_assets()
        except Exception as asset_exc:
            logger.warning("Failed syncing pack UI assets after domain uninstall '%s': %s", clean_dom, asset_exc)

        raw_out = (res_rows[0] if res_rows else {}).get("result")
        if isinstance(raw_out, str):
            raw_out = json.loads(raw_out)
        if isinstance(raw_out, dict):
            return raw_out
        return {"status": "uninstalled", "domain": clean_dom}

    async def list_pack_publishers(
        self,
        *,
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1-gated read-only inspection of /run/secrets/pack_publishers.json."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.list_pack_publishers may only be executed by locked system.package.list_installed."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException(
                "[1003] Only admin principals can inspect trusted pack publishers."
            )
        info = inspect_publisher_trust_store()
        info["core_version"] = FLOCK_CORE_VERSION
        return info

    def _invalidate_license_cache(self, pack_id: Optional[str] = None) -> None:
        if pack_id is None:
            self._license_cache.clear()
        else:
            self._license_cache.pop(str(pack_id).strip(), None)

    @staticmethod
    def _load_license_master_key() -> bytes:
        candidates: list[Path] = []
        env_p = os.environ.get("FLOCK_OIDC_SIGNING_KEY_FILE", "").strip()
        if env_p:
            candidates.append(Path(env_p))
        candidates.extend([
            Path("/run/secrets/oidc_signing_key.der"),
            Path("/flockvos/secrets/oidc_signing_key.der"),
            Path(__file__).resolve().parent.parent.parent.parent / "secrets" / "oidc_signing_key.der",
        ])
        for cand in candidates:
            if cand.is_file():
                raw = cand.read_bytes()
                if raw:
                    return raw
        raise InvalidParamsError(
            "[1004] Node encryption key (/run/secrets/oidc_signing_key.der) not available."
        )

    async def _query_database_rows(self, sql: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        if self.db is not None and hasattr(self.db, "query"):
            res = await self.db.query(sql, params or [])
            return [r for r in (res or []) if isinstance(r, dict)]
        cli = UdsClient(self.db_socket_path, timeout=30.0)
        try:
            rpc = await cli.call("query", {"query": sql, "params": params or []})
        finally:
            await cli.close()
        if not isinstance(rpc, dict) or rpc.get("status") == "error":
            raise DriverError(f"Database query failed: {rpc}")
        data = rpc.get("data")
        if not isinstance(data, list):
            return []
        return [r for r in data if isinstance(r, dict)]

    async def _execute_database_rows(self, sql: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        if self.db is not None and hasattr(self.db, "execute_returning"):
            res = await self.db.execute_returning(sql, params or [])
            return [r for r in (res or []) if isinstance(r, dict)]
        if self.db is not None and hasattr(self.db, "query"):
            res = await self.db.query(sql, params or [])
            return [r for r in (res or []) if isinstance(r, dict)]
        cli = UdsClient(self.db_socket_path, timeout=30.0)
        try:
            rpc = await cli.call("execute_returning", {"query": sql, "params": params or []})
        finally:
            await cli.close()
        if not isinstance(rpc, dict) or rpc.get("status") == "error":
            raise DriverError(f"Database execute_returning failed: {rpc}")
        data = rpc.get("data")
        if not isinstance(data, list):
            return []
        return [r for r in data if isinstance(r, dict)]

    async def _emit_license_audit(
        self,
        action: str,
        pack_id: str,
        payload: dict[str, Any],
        actor_pid: str,
    ) -> None:
        try:
            payload_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
            eff_actor = str(actor_pid or "system").strip() or "system"
            await self._execute_database_rows(
                "WITH prev AS ("
                "  SELECT COALESCE(entry_hash, '') AS prev_hash "
                "  FROM public.audit_ledger ORDER BY timestamp DESC, entry_id DESC LIMIT 1"
                "), meta AS ("
                "  SELECT "
                "    'aud_lic_' || substr(md5($1::text || ':' || $2::text || ':' || clock_timestamp()::text), 1, 16) AS entry_id, "
                "    EXTRACT(EPOCH FROM clock_timestamp())::double precision AS ts, "
                "    COALESCE((SELECT prev_hash FROM prev), '') AS prev_hash"
                ") "
                "INSERT INTO public.audit_ledger (entry_id, timestamp, actor_principal_id, action, resource, payload, prev_hash, entry_hash) "
                "SELECT "
                "  m.entry_id, m.ts, $3::text, $1::text, $2::text, $4::jsonb, "
                "  CASE WHEN btrim(m.prev_hash) <> '' THEN rpad(substr(btrim(m.prev_hash), 1, 64), 64, '0') ELSE NULL END, "
                "  rpad(substr(encode(sha256(convert_to(m.entry_id || '|' || $3::text || '|' || $1::text || '|' || $2::text || '|' || ($4::jsonb)::text || '|' || btrim(m.prev_hash), 'UTF8')), 'hex'), 1, 64), 64, '0') "
                "FROM meta m "
                "RETURNING entry_id;",
                [action, pack_id, eff_actor, payload_json],
            )
        except Exception as exc:
            logger.warning("Failed emitting license audit '%s' for '%s': %s", action, pack_id, exc)

    @staticmethod
    async def _read_bounded_http_body(
        content: Any,
        *,
        max_bytes: int = 65536,
        chunk_size: int = 8192,
    ) -> bytes:
        """Read an aiohttp-like async stream to EOF using bounded chunks (never trusting a single read)."""
        buf = bytearray()
        while True:
            remaining_plus_one = (max_bytes - len(buf)) + 1
            to_read = min(chunk_size, remaining_plus_one) if remaining_plus_one > 0 else 1
            chunk = await content.read(to_read)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise DriverError(f"[1004] License server response exceeded {max_bytes} byte cap.")
        return bytes(buf)

    async def _post_license_server(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        import urllib.parse
        import aiohttp

        clean_url = str(url or "").strip()
        if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in clean_url):
            raise SecurityCapabilityError("[2000] License server URL contains whitespace or control chars.")
        parsed = urllib.parse.urlparse(clean_url)
        if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise SecurityCapabilityError("[2000] License server URL must use strict https:// without userinfo.")
        if parsed.query or parsed.fragment:
            raise SecurityCapabilityError("[2000] License server URL must not contain query parameters or fragments.")
        hostname = parsed.hostname.strip().lower()
        port = parsed.port if parsed.port is not None else 443
        if port != 443:
            raise SecurityCapabilityError("[2000] License server URL must use HTTPS port 443.")

        def _raise_if_license_error(obj: dict[str, Any]) -> dict[str, Any]:
            if obj.get("status") == "error":
                err_msg = str(obj.get("error") or "License server rejected request.")
                if "[1003]" in err_msg:
                    raise CapabilityDeniedException(err_msg)
                if "[1004]" in err_msg:
                    raise InvalidParamsError(err_msg)
                raise DriverError(f"License server error: {err_msg}")
            return obj

        def _safe_body_snippet(raw_bytes: bytes) -> str:
            text = raw_bytes[:240].decode("utf-8", errors="replace").strip()
            secret_key = str(payload.get("license_key") or "").strip()
            if secret_key:
                text = text.replace(secret_key, "[REDACTED]")
            text = re.sub(r"flk_live_[A-Za-z0-9_-]{8,}", "[REDACTED]", text)
            return text

        _validate_public_host_literal_and_shape(hostname)
        if self._license_http_fetcher is not None:
            res = await self._license_http_fetcher(clean_url, payload, timeout_sec)
            if not isinstance(res, dict):
                raise InvalidParamsError("[1004] License server returned a non-object JSON response.")
            return _raise_if_license_error(res)

        loop = asyncio.get_running_loop()
        entries = await loop.run_in_executor(
            None,
            lambda: _resolve_pinned_entries(hostname, port, allow_internal_network=False),
        )
        resolver = PinnedPublicResolver()
        resolver.pin(hostname, port, entries)
        connector = aiohttp.TCPConnector(resolver=resolver, limit=2)
        try:
            async with aiohttp.ClientSession(
                connector=connector,
                trust_env=False,
                headers={
                    "User-Agent": f"FlockV-LicenseClient/{FLOCK_CORE_VERSION}",
                    "Accept": "application/json",
                },
            ) as session:
                async with session.post(
                    clean_url,
                    json=payload,
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=timeout_sec),
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        raise SecurityCapabilityError(
                            f"[2000] License server redirect HTTP {resp.status} rejected."
                        )
                    raw = await self._read_bounded_http_body(resp.content, max_bytes=65536, chunk_size=8192)
                    if resp.status < 200 or resp.status >= 300:
                        raise DriverError(f"License server returned HTTP {resp.status}: {_safe_body_snippet(raw)}")
                    try:
                        parsed_body = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise DriverError(
                            f"[1004] License server returned invalid JSON (HTTP {resp.status}, {len(raw)} bytes): "
                            f"{exc}. Snippet: {_safe_body_snippet(raw)}"
                        ) from exc
                    if not isinstance(parsed_body, dict):
                        raise InvalidParamsError("[1004] License server returned a non-object JSON response.")
                    return _raise_if_license_error(parsed_body)
        finally:
            await connector.close()

    async def _enforce_pack_license(self, seal_ctx: dict[str, Any], wf_class_path: str) -> None:
        lic_cfg = seal_ctx.get("licensing")
        if not isinstance(lic_cfg, dict) or lic_cfg.get("requires_license") is not True:
            return
        pack_id = str(seal_ctx.get("pack_id") or "").strip()
        pub_id = str(seal_ctx.get("publisher_id") or "").strip()
        if not pack_id:
            return

        now_mono = time.monotonic()
        cached = self._license_cache.get(pack_id)
        entry: Optional[dict[str, Any]] = None
        if cached is not None and (now_mono - cached[0]) < 30.0:
            entry = cached[1]
        else:
            rows = await self._query_database_rows(
                "SELECT lease_token FROM public.pack_licenses WHERE pack_id = $1::text LIMIT 1;",
                [pack_id],
            )
            rep_rows = await self._query_database_rows(
                "SELECT DISTINCT cn.data->>'data_workflow' AS dw "
                "FROM public.catalog_nodes cn "
                "WHERE cn.kind = 'report' "
                "  AND COALESCE(cn.data->>'data_workflow', '') <> '' "
                "  AND (cn.pack_seal->>'pack_id' = $1::text OR cn.domain = $2::text);",
                [pack_id, pack_id.split(".", 1)[0]],
            )
            report_wfs = {str(r.get("dw") or "").strip() for r in rep_rows if str(r.get("dw") or "").strip()}
            if not rows or not str(rows[0].get("lease_token") or "").strip():
                entry = {
                    "state": "missing",
                    "operational_allowed": False,
                    "reason": "No license lease installed.",
                    "report_wfs": report_wfs,
                }
            else:
                try:
                    inst_id = resolve_instance_id()
                    ver = verify_license_lease(
                        str(rows[0]["lease_token"]),
                        expected_pack_id=pack_id,
                        expected_publisher_id=pub_id,
                        expected_instance_id=inst_id,
                    )
                    ent = ver["entitlement"]
                    entry = {
                        "state": str(ent["state"]),
                        "operational_allowed": bool(ent["operational_allowed"]),
                        "reason": f"effective_end={ent['effective_end']}, grace_ends_at={ent['grace_ends_at']}",
                        "report_wfs": report_wfs,
                    }
                except Exception as exc:
                    entry = {
                        "state": "invalid",
                        "operational_allowed": False,
                        "reason": str(exc),
                        "report_wfs": report_wfs,
                    }
            self._license_cache[pack_id] = (now_mono, entry)

        if entry.get("operational_allowed"):
            return

        ro_wfs = set(lic_cfg.get("read_only_workflows") or [])
        if wf_class_path in ro_wfs or wf_class_path in (entry.get("report_wfs") or set()):
            return

        raise CapabilityDeniedException(
            f"[1003] Commercial pack '{pack_id}' license is {entry.get('state')} "
            f"({entry.get('reason')}). Activate or renew a valid FLK1 license lease in Pack Manager."
        )

    @staticmethod
    def _evaluate_pack_license_record(
        pi_row: dict[str, Any],
        lic_row: Optional[dict[str, Any]],
        *,
        inst_id: str,
    ) -> dict[str, Any]:
        manifest_raw = pi_row.get("manifest_json")
        if isinstance(manifest_raw, str) and manifest_raw.strip().startswith("{"):
            try:
                manifest_raw = json.loads(manifest_raw)
            except Exception:
                manifest_raw = {}
        lic_meta = (manifest_raw.get("licensing") if isinstance(manifest_raw, dict) else None) or {}
        requires_license = bool(lic_meta.get("requires_license") is True)
        server_url = str(lic_meta.get("license_server_url") or "").strip()
        ro_wfs = list(lic_meta.get("read_only_workflows") or []) if isinstance(lic_meta.get("read_only_workflows"), list) else []
        pack_id = str(pi_row.get("pack_id") or "").strip()
        pub_id = str(pi_row.get("publisher_id") or "").strip()

        base = {
            "pack_id": pack_id,
            "publisher_id": pub_id,
            "pack_version": str(pi_row.get("pack_version") or "").strip(),
            "requires_license": requires_license,
            "license_server_url": server_url,
            "read_only_workflows": ro_wfs,
            "has_online_key": False,
            "activation_mode": "",
            "license_id": "",
            "customer": "",
            "tier": "",
            "issued_at": "",
            "expires_at": "",
            "lease_valid_until": "",
            "effective_end": "",
            "grace_ends_at": "",
            "grace_days": 0,
            "grace_days_left": 0,
            "days_until_renewal": 0,
            "seats": None,
            "features": [],
            "last_refresh_at": "",
            "last_refresh_error": "",
            "operational_allowed": (not requires_license),
            "state": "unlicensed" if not requires_license else "missing",
            "status_reason": "" if not requires_license else "No license lease installed.",
        }
        if not lic_row:
            return base

        base["has_online_key"] = bool(lic_row.get("has_online_key"))
        base["activation_mode"] = str(lic_row.get("activation_mode") or "")
        base["license_id"] = str(lic_row.get("license_id") or "")
        base["customer"] = str(lic_row.get("customer") or "")
        base["tier"] = str(lic_row.get("tier") or "")
        base["last_refresh_at"] = str(lic_row.get("last_refresh_at") or "")
        base["last_refresh_error"] = str(lic_row.get("last_refresh_error") or "")
        lease_token = str(lic_row.get("lease_token") or "").strip()
        if not lease_token:
            return base
        if not inst_id:
            base["state"] = "invalid"
            base["operational_allowed"] = (not requires_license)
            base["status_reason"] = "Node instance_id secret missing."
            return base
        try:
            ver = verify_license_lease(
                lease_token,
                expected_pack_id=pack_id,
                expected_publisher_id=pub_id,
                expected_instance_id=inst_id,
            )
            p = ver["payload"]
            ent = ver["entitlement"]
            base.update({
                "license_id": str(p.get("license_id") or ""),
                "customer": str(p.get("customer") or ""),
                "tier": str(p.get("tier") or ""),
                "issued_at": str(p.get("issued_at") or ""),
                "expires_at": str(ent["expires_at"]),
                "lease_valid_until": str(ent["lease_valid_until"]),
                "effective_end": str(ent["effective_end"]),
                "grace_ends_at": str(ent["grace_ends_at"]),
                "grace_days": int(ent["grace_days"]),
                "grace_days_left": int(ent["grace_days_left"]),
                "days_until_renewal": int(ent["days_until_renewal"]),
                "seats": p.get("seats"),
                "features": list(p.get("features") or []),
                "state": str(ent["state"]),
                "operational_allowed": bool(ent["operational_allowed"]) or (not requires_license),
                "status_reason": "",
            })
        except Exception as exc:
            base["state"] = "invalid"
            base["operational_allowed"] = (not requires_license)
            base["status_reason"] = str(exc)
        return base

    async def license_status(
        self,
        *,
        pack_id: str = "",
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.license_status may only be executed by locked system.license.status."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException("[1003] Only admin principals can inspect pack licenses.")

        clean_pid = str(pack_id or "").strip()
        inst_id = ""
        inst_err = ""
        try:
            inst_id = resolve_instance_id()
        except Exception as exc:
            inst_err = str(exc)

        if clean_pid:
            pi_rows = await self._query_database_rows(
                "SELECT pack_id, publisher_id, pack_version, manifest_json "
                "FROM public.pack_installs WHERE pack_id = $1::text ORDER BY pack_id ASC;",
                [clean_pid],
            )
            lic_rows = await self._query_database_rows(
                "SELECT pack_id, license_id, customer, tier, lease_token, activation_mode, "
                "       (COALESCE(license_key_enc, '') <> '') AS has_online_key, "
                "       COALESCE(last_refresh_at::text, '') AS last_refresh_at, last_refresh_error "
                "FROM public.pack_licenses WHERE pack_id = $1::text;",
                [clean_pid],
            )
        else:
            pi_rows = await self._query_database_rows(
                "SELECT pack_id, publisher_id, pack_version, manifest_json "
                "FROM public.pack_installs ORDER BY pack_id ASC;",
                [],
            )
            lic_rows = await self._query_database_rows(
                "SELECT pack_id, license_id, customer, tier, lease_token, activation_mode, "
                "       (COALESCE(license_key_enc, '') <> '') AS has_online_key, "
                "       COALESCE(last_refresh_at::text, '') AS last_refresh_at, last_refresh_error "
                "FROM public.pack_licenses ORDER BY pack_id ASC;",
                [],
            )

        lic_by_pack = {str(r.get("pack_id") or "").strip(): r for r in lic_rows}
        items = [
            self._evaluate_pack_license_record(
                pi_r,
                lic_by_pack.get(str(pi_r.get("pack_id") or "").strip()),
                inst_id=inst_id,
            )
            for pi_r in pi_rows
        ]
        licensed_items = [x for x in items if x["requires_license"]]
        counts = {
            "total_installed": len(items),
            "total_licensed": len(licensed_items),
            "active_count": sum(1 for x in licensed_items if x["state"] == "active"),
            "grace_amber_count": sum(1 for x in licensed_items if x["state"] == "grace_amber"),
            "grace_red_count": sum(1 for x in licensed_items if x["state"] == "grace_red"),
            "expired_count": sum(1 for x in licensed_items if x["state"] == "expired"),
            "missing_count": sum(1 for x in licensed_items if x["state"] == "missing"),
            "invalid_count": sum(1 for x in licensed_items if x["state"] == "invalid"),
        }
        needs_attn = (
            counts["grace_amber_count"]
            + counts["grace_red_count"]
            + counts["expired_count"]
            + counts["missing_count"]
            + counts["invalid_count"]
        )
        counts["needs_attention_count"] = needs_attn
        if counts["expired_count"] > 0:
            worst = "expired"
        elif counts["invalid_count"] > 0:
            worst = "invalid"
        elif counts["missing_count"] > 0:
            worst = "missing"
        elif counts["grace_red_count"] > 0:
            worst = "grace_red"
        elif counts["grace_amber_count"] > 0:
            worst = "grace_amber"
        elif counts["active_count"] > 0:
            worst = "active"
        else:
            worst = "none"
        counts["worst_state"] = worst

        return {
            "instance_id": inst_id,
            "instance_id_error": inst_err,
            "summary": counts,
            "licenses": items,
        }

    @staticmethod
    def _extract_lease_token_from_response(resp: dict[str, Any]) -> str:
        if not isinstance(resp, dict):
            return ""
        if str(resp.get("status") or "").strip().lower() == "error":
            raise DriverError(str(resp.get("error") or "License server rejected request."))
        tok = str(resp.get("lease_token") or "").strip()
        if tok:
            return tok
        res_obj = resp.get("result")
        if isinstance(res_obj, dict):
            return str(res_obj.get("lease_token") or "").strip()
        return ""

    async def sign_license_lease(
        self,
        *,
        license_id: str,
        pack_id: str,
        publisher_id: str,
        key_id: str,
        instance_id: str,
        customer: str,
        tier: str,
        expires_at: str,
        lease_valid_until: str,
        grace_days: Any,
        seats: Optional[int] = None,
        features: Optional[list[str]] = None,
        _t1_authorized: bool = False,
    ) -> dict[str, Any]:
        """T1-gated ML-DSA-87 FLK1 lease signer strictly restricted to the locked commercial lease-refresh workflow."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.sign_license_lease may only be executed by locked distributor.license.refresh_lease."
            )
        if grace_days is None or str(grace_days).strip() == "":
            raise InvalidParamsError("[1004] grace_days is required to sign a license lease.")
        try:
            grace_int = int(grace_days)
        except (TypeError, ValueError) as exc:
            raise InvalidParamsError(f"[1004] Invalid grace_days '{grace_days}'.") from exc

        priv_der = resolve_license_lease_private_key(
            pack_id=pack_id,
            publisher_id=publisher_id,
            key_id=key_id,
        )
        return mint_license_lease(
            license_id=license_id,
            pack_id=pack_id,
            publisher_id=publisher_id,
            key_id=key_id,
            instance_id=instance_id,
            customer=customer,
            tier=tier,
            expires_at=expires_at,
            lease_valid_until=lease_valid_until,
            grace_days=grace_int,
            seats=seats,
            features=features,
            private_key_pkcs8_der=priv_der,
        )

    async def license_activate(
        self,
        *,
        pack_id: str,
        mode: str,
        lease_token: str = "",
        license_key: str = "",
        actor_principal_id: str = "",
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.license_activate may only be executed by locked system.license.activate."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException("[1003] Only admin principals can activate pack licenses.")

        clean_pid = str(pack_id or "").strip()
        clean_mode = str(mode or "").strip().lower()
        clean_lease = str(lease_token or "").strip()
        clean_key = str(license_key or "").strip()
        actor = str(actor_principal_id or p_id or "system").strip() or "system"
        if not clean_pid:
            raise InvalidParamsError("[1004] pack_id is required (zero-default policy).")
        if clean_mode not in ("online", "offline"):
            raise InvalidParamsError("[1004] mode must be explicitly 'online' or 'offline' (zero-default policy).")

        pi_rows = await self._query_database_rows(
            "SELECT pack_id, publisher_id, pack_version, manifest_json "
            "FROM public.pack_installs WHERE pack_id = $1::text LIMIT 1;",
            [clean_pid],
        )
        if not pi_rows:
            raise InvalidParamsError(f"[1004] Sealed pack '{clean_pid}' is not installed.")
        pi_row = pi_rows[0]
        pub_id = str(pi_row.get("publisher_id") or "").strip()
        manifest_raw = pi_row.get("manifest_json")
        if isinstance(manifest_raw, str) and manifest_raw.strip().startswith("{"):
            manifest_raw = json.loads(manifest_raw)
        lic_meta = (manifest_raw.get("licensing") if isinstance(manifest_raw, dict) else None) or {}
        if lic_meta.get("requires_license") is not True:
            raise InvalidParamsError(f"[1004] Pack '{clean_pid}' does not declare licensing.requires_license=true.")

        inst_id = resolve_instance_id()
        key_enc: Optional[str] = None
        last_refresh_at_sql = "NULL"

        if clean_mode == "offline":
            if not clean_lease:
                raise InvalidParamsError("[1004] lease_token is required when mode='offline'.")
            if clean_key:
                raise InvalidParamsError("[1004] Do not pass license_key when mode='offline'.")
            eff_lease = clean_lease
        else:
            if not clean_key:
                raise InvalidParamsError("[1004] license_key is required when mode='online'.")
            if clean_lease:
                raise InvalidParamsError("[1004] Do not pass lease_token when mode='online'.")
            server_url = str(lic_meta.get("license_server_url") or "").strip()
            if not server_url:
                raise InvalidParamsError(
                    f"[1004] Pack '{clean_pid}' manifest does not configure licensing.license_server_url for online activation."
                )
            resp = await self._post_license_server(
                server_url,
                {
                    "pack_id": clean_pid,
                    "pack_version": str(pi_row.get("pack_version") or "").strip(),
                    "publisher_id": pub_id,
                    "instance_id": inst_id,
                    "license_key": clean_key,
                },
            )
            eff_lease = self._extract_lease_token_from_response(resp)
            if not eff_lease:
                raise InvalidParamsError("[1004] License server response missing 'lease_token'.")
            key_enc = encrypt_license_key(
                clean_key,
                pack_id=clean_pid,
                master_key_bytes=self._load_license_master_key(),
            )
            last_refresh_at_sql = "now()"

        ver = verify_license_lease(
            eff_lease,
            expected_pack_id=clean_pid,
            expected_publisher_id=pub_id,
            expected_instance_id=inst_id,
        )
        p = ver["payload"]
        ent = ver["entitlement"]
        if ent["state"] == "expired":
            raise CapabilityDeniedException(
                f"[1003] Cannot activate expired license lease '{p['license_id']}' (expired past grace at {ent['grace_ends_at']})."
            )

        await self._execute_database_rows(
            f"INSERT INTO public.pack_licenses ("
            f"  pack_id, publisher_id, key_id, license_id, instance_id, customer, tier, "
            f"  lease_token, license_key_enc, issued_at, expires_at, lease_valid_until, "
            f"  grace_days, seats, features, activation_mode, last_refresh_at, "
            f"  last_refresh_error, updated_at, updated_by"
            f") VALUES ("
            f"  $1::text, $2::text, $3::text, $4::text, $5::text, $6::text, $7::text, "
            f"  $8::text, $9::text, ($10::text)::timestamptz, ($11::text)::timestamptz, ($12::text)::timestamptz, "
            f"  $13::integer, $14::integer, $15::jsonb, $16::text, {last_refresh_at_sql}, "
            f"  '', now(), $17::text"
            f") ON CONFLICT (pack_id) DO UPDATE SET "
            f"  publisher_id = EXCLUDED.publisher_id, "
            f"  key_id = EXCLUDED.key_id, "
            f"  license_id = EXCLUDED.license_id, "
            f"  instance_id = EXCLUDED.instance_id, "
            f"  customer = EXCLUDED.customer, "
            f"  tier = EXCLUDED.tier, "
            f"  lease_token = EXCLUDED.lease_token, "
            f"  license_key_enc = EXCLUDED.license_key_enc, "
            f"  issued_at = EXCLUDED.issued_at, "
            f"  expires_at = EXCLUDED.expires_at, "
            f"  lease_valid_until = EXCLUDED.lease_valid_until, "
            f"  grace_days = EXCLUDED.grace_days, "
            f"  seats = EXCLUDED.seats, "
            f"  features = EXCLUDED.features, "
            f"  activation_mode = EXCLUDED.activation_mode, "
            f"  last_refresh_at = EXCLUDED.last_refresh_at, "
            f"  last_refresh_error = '', "
            f"  updated_at = now(), "
            f"  updated_by = EXCLUDED.updated_by "
            f"RETURNING pack_id;",
            [
                clean_pid,
                str(p["publisher_id"]),
                str(p["key_id"]),
                str(p["license_id"]),
                str(p["instance_id"]),
                str(p["customer"]),
                str(p["tier"]),
                eff_lease,
                key_enc,
                str(p["issued_at"]),
                str(p["expires_at"]),
                str(p["lease_valid_until"]),
                int(p["grace_days"]),
                int(p["seats"]) if p.get("seats") is not None else None,
                json.dumps(list(p.get("features") or [])),
                clean_mode,
                actor,
            ],
        )
        self._invalidate_license_cache(clean_pid)
        await self._emit_license_audit(
            "PACK_LICENSE_ACTIVATED",
            clean_pid,
            {
                "pack_id": clean_pid,
                "publisher_id": str(p["publisher_id"]),
                "key_id": str(p["key_id"]),
                "license_id": str(p["license_id"]),
                "mode": clean_mode,
                "customer": str(p["customer"]),
                "tier": str(p["tier"]),
                "expires_at": str(p["expires_at"]),
                "lease_valid_until": str(p["lease_valid_until"]),
                "grace_days": int(p["grace_days"]),
                "state": str(ent["state"]),
            },
            actor,
        )
        return {
            "status": "activated",
            "pack_id": clean_pid,
            "mode": clean_mode,
            "license_id": str(p["license_id"]),
            "customer": str(p["customer"]),
            "tier": str(p["tier"]),
            "state": str(ent["state"]),
            "entitlement": ent,
        }

    async def license_refresh(
        self,
        *,
        pack_id: str = "",
        actor_principal_id: str = "",
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.license_refresh may only be executed by locked system.license.refresh."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException("[1003] Only admin principals can refresh pack licenses.")

        clean_pid = str(pack_id or "").strip()
        actor = str(actor_principal_id or p_id or "system").strip() or "system"
        if clean_pid:
            rows = await self._query_database_rows(
                "SELECT pl.pack_id, pl.publisher_id, pl.license_key_enc, pi.pack_version, pi.manifest_json "
                "FROM public.pack_licenses pl "
                "JOIN public.pack_installs pi ON pi.pack_id = pl.pack_id "
                "WHERE pl.pack_id = $1::text "
                "  AND pl.activation_mode = 'online' "
                "  AND COALESCE(pl.license_key_enc, '') <> '' "
                "ORDER BY pl.pack_id ASC;",
                [clean_pid],
            )
        else:
            rows = await self._query_database_rows(
                "SELECT pl.pack_id, pl.publisher_id, pl.license_key_enc, pi.pack_version, pi.manifest_json "
                "FROM public.pack_licenses pl "
                "JOIN public.pack_installs pi ON pi.pack_id = pl.pack_id "
                "WHERE pl.activation_mode = 'online' "
                "  AND COALESCE(pl.license_key_enc, '') <> '' "
                "ORDER BY pl.pack_id ASC;",
                [],
            )

        if not rows:
            return {
                "status": "noop",
                "checked": 0,
                "refreshed": 0,
                "failed": 0,
                "network_calls": 0,
                "results": [],
            }

        inst_id = resolve_instance_id()
        master_key = self._load_license_master_key()
        results: list[dict[str, Any]] = []
        refreshed = 0
        failed = 0
        network_calls = 0

        for row in rows:
            r_pid = str(row.get("pack_id") or "").strip()
            r_pub = str(row.get("publisher_id") or "").strip()
            manifest_raw = row.get("manifest_json")
            if isinstance(manifest_raw, str) and manifest_raw.strip().startswith("{"):
                manifest_raw = json.loads(manifest_raw)
            lic_meta = (manifest_raw.get("licensing") if isinstance(manifest_raw, dict) else None) or {}
            server_url = str(lic_meta.get("license_server_url") or "").strip()
            if not server_url:
                failed += 1
                err_txt = "Manifest missing licensing.license_server_url."
                await self._execute_database_rows(
                    "UPDATE public.pack_licenses SET last_refresh_error = $2::text, updated_at = now() "
                    "WHERE pack_id = $1::text RETURNING pack_id;",
                    [r_pid, err_txt],
                )
                results.append({"pack_id": r_pid, "status": "failed", "error": err_txt})
                continue

            try:
                plain_key = decrypt_license_key(
                    str(row.get("license_key_enc") or ""),
                    pack_id=r_pid,
                    master_key_bytes=master_key,
                )
                network_calls += 1
                resp = await self._post_license_server(
                    server_url,
                    {
                        "pack_id": r_pid,
                        "pack_version": str(row.get("pack_version") or "").strip(),
                        "publisher_id": r_pub,
                        "instance_id": inst_id,
                        "license_key": plain_key,
                    },
                )
                new_lease = self._extract_lease_token_from_response(resp)
                if not new_lease:
                    raise InvalidParamsError("[1004] License server response missing 'lease_token'.")
                ver = verify_license_lease(
                    new_lease,
                    expected_pack_id=r_pid,
                    expected_publisher_id=r_pub,
                    expected_instance_id=inst_id,
                )
                p = ver["payload"]
                ent = ver["entitlement"]
                if ent["state"] == "expired":
                    raise CapabilityDeniedException(
                        f"[1003] Refreshed lease '{p['license_id']}' is already expired."
                    )
                await self._execute_database_rows(
                    "UPDATE public.pack_licenses SET "
                    "  key_id = $2::text, license_id = $3::text, customer = $4::text, tier = $5::text, "
                    "  lease_token = $6::text, issued_at = ($7::text)::timestamptz, expires_at = ($8::text)::timestamptz, "
                    "  lease_valid_until = ($9::text)::timestamptz, grace_days = $10::integer, "
                    "  seats = $11::integer, features = $12::jsonb, last_refresh_at = now(), "
                    "  last_refresh_error = '', updated_at = now(), updated_by = $13::text "
                    "WHERE pack_id = $1::text RETURNING pack_id;",
                    [
                        r_pid,
                        str(p["key_id"]),
                        str(p["license_id"]),
                        str(p["customer"]),
                        str(p["tier"]),
                        new_lease,
                        str(p["issued_at"]),
                        str(p["expires_at"]),
                        str(p["lease_valid_until"]),
                        int(p["grace_days"]),
                        int(p["seats"]) if p.get("seats") is not None else None,
                        json.dumps(list(p.get("features") or [])),
                        actor,
                    ],
                )
                self._invalidate_license_cache(r_pid)
                await self._emit_license_audit(
                    "PACK_LICENSE_REFRESHED",
                    r_pid,
                    {
                        "pack_id": r_pid,
                        "license_id": str(p["license_id"]),
                        "expires_at": str(p["expires_at"]),
                        "lease_valid_until": str(p["lease_valid_until"]),
                        "state": str(ent["state"]),
                    },
                    actor,
                )
                refreshed += 1
                results.append({"pack_id": r_pid, "status": "refreshed", "state": str(ent["state"]), "lease_valid_until": str(ent["lease_valid_until"])})
            except Exception as exc:
                failed += 1
                err_txt = str(exc)[:300]
                await self._execute_database_rows(
                    "UPDATE public.pack_licenses SET last_refresh_error = $2::text, updated_at = now() "
                    "WHERE pack_id = $1::text RETURNING pack_id;",
                    [r_pid, err_txt],
                )
                results.append({"pack_id": r_pid, "status": "failed", "error": err_txt, "preserved_existing_lease": True})

        return {
            "status": "ok" if failed == 0 else "partial_failure",
            "checked": len(rows),
            "refreshed": refreshed,
            "failed": failed,
            "network_calls": network_calls,
            "results": results,
        }

    @staticmethod
    def _validate_registry_index_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
        pack_id_re = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
        sha256_re = re.compile(r"^[0-9a-fA-F]{64}$")
        if not isinstance(payload, dict) or not isinstance(payload.get("packs"), list):
            raise InvalidParamsError("[1004] Pack registry index must be a JSON object with a 'packs' list.")
        raw_packs = payload["packs"]
        if len(raw_packs) > 200:
            raise InvalidParamsError("[1004] Pack registry index exceeds maximum 200 entries.")

        seen_ids: set[str] = set()
        normalized: list[dict[str, Any]] = []
        for idx, raw in enumerate(raw_packs):
            if not isinstance(raw, dict):
                raise InvalidParamsError(f"[1004] Registry entry packs[{idx}] must be an object.")
            pack_id = str(raw.get("pack_id") or "").strip()
            if not pack_id_re.fullmatch(pack_id):
                raise InvalidParamsError(f"[1004] Invalid pack_id '{pack_id}' at packs[{idx}].")
            if pack_id in seen_ids:
                raise InvalidParamsError(f"[1004] Duplicate pack_id '{pack_id}' in registry index.")
            seen_ids.add(pack_id)

            title = str(raw.get("title") or "").strip()
            version = str(raw.get("version") or "").strip()
            if not title or not version:
                raise InvalidParamsError(f"[1004] Registry entry '{pack_id}' missing title or version.")

            pack_seq = raw.get("pack_seq")
            if isinstance(pack_seq, bool) or not isinstance(pack_seq, int) or pack_seq < 1:
                raise InvalidParamsError(f"[1004] Registry entry '{pack_id}' requires positive integer pack_seq.")

            tier = str(raw.get("tier") or "").strip().lower()
            if tier not in ("community", "commercial"):
                raise InvalidParamsError(f"[1004] Registry entry '{pack_id}' has invalid tier '{tier}'.")

            sealed = raw.get("sealed")
            if not isinstance(sealed, bool):
                raise InvalidParamsError(f"[1004] Registry entry '{pack_id}' requires boolean 'sealed'.")
            if tier == "commercial" and not sealed:
                raise InvalidParamsError(f"[1004] Commercial pack '{pack_id}' must declare sealed=true.")

            publisher_id = str(raw.get("publisher_id") or "").strip()
            if sealed and not publisher_id:
                raise InvalidParamsError(f"[1004] Sealed pack '{pack_id}' requires non-empty publisher_id.")

            description = str(raw.get("description") or "").strip()
            bundle_url = str(raw.get("bundle_url") or "").strip()
            if not bundle_url.lower().startswith("https://"):
                raise SecurityCapabilityError(
                    f"[2000] Registry entry '{pack_id}' bundle_url must use https://."
                )

            sha256_hex = str(raw.get("sha256") or "").strip()
            if not sha256_re.fullmatch(sha256_hex):
                raise InvalidParamsError(
                    f"[1004] Registry entry '{pack_id}' requires a 64-character hex sha256 digest."
                )

            requires_core_min = str(raw.get("requires_core_min") or "").strip()
            docs_url = str(raw.get("docs_url") or "").strip()
            if docs_url and not docs_url.lower().startswith("https://"):
                raise SecurityCapabilityError(
                    f"[2000] Registry entry '{pack_id}' docs_url must use https:// when present."
                )

            normalized.append({
                "pack_id": pack_id,
                "title": title,
                "version": version,
                "pack_seq": pack_seq,
                "tier": tier,
                "sealed": sealed,
                "publisher_id": publisher_id,
                "description": description,
                "bundle_url": bundle_url,
                "sha256": sha256_hex.lower(),
                "requires_core_min": requires_core_min,
                "docs_url": docs_url,
            })
        return normalized

    async def fetch_pack_registry(
        self,
        *,
        mode: str,
        registry_url: str,
        pack_id: str = "",
        _t1_authorized: bool = False,
        _caller_principal: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """T1-gated SSRF-hardened HTTPS pack registry reader (read-only; never applies bundles)."""
        if not _t1_authorized:
            raise CapabilityDeniedException(
                "[1003] workflow.fetch_pack_registry may only be executed by locked system.package.registry_{index,fetch}."
            )
        p_dict = _caller_principal if isinstance(_caller_principal, dict) else {}
        p_role = str(p_dict.get("role_id") or p_dict.get("role") or "").strip().lower()
        p_id = str(p_dict.get("principal_id") or "").strip()
        if p_role != "admin" and p_id != "system":
            raise CapabilityDeniedException(
                "[1003] Only admin principals can query the pack registry."
            )

        clean_mode = str(mode or "").strip().lower()
        if clean_mode not in ("index", "bundle"):
            raise InvalidParamsError("[1004] Parameter 'mode' must be 'index' or 'bundle'.")
        clean_url = str(registry_url or "").strip()
        if not clean_url:
            raise InvalidParamsError("[1004] system.pack_registry_url is not configured.")
        if not clean_url.lower().startswith("https://"):
            raise SecurityCapabilityError("[2000] Pack registry URL must use https://.")

        user_agent = f"FlockV-PackRegistry/{FLOCK_CORE_VERSION}"
        idx_res = await fetch_public_json_https(
            url=clean_url,
            max_bytes=262_144,
            max_redirects=3,
            timeout_sec=20.0,
            user_agent=user_agent,
            expected_sha256=None,
            accept_text_plain_json=True,
        )
        packs = self._validate_registry_index_payload(idx_res["payload"])

        if clean_mode == "index":
            return {
                "configured": True,
                "registry_url": clean_url,
                "final_url": idx_res["final_url"],
                "index_sha256": idx_res["sha256"],
                "core_version": FLOCK_CORE_VERSION,
                "packs": packs,
            }

        clean_pack_id = str(pack_id or "").strip()
        if not clean_pack_id:
            raise InvalidParamsError("[1004] Non-empty pack_id is required.")
        entry = next((p for p in packs if p["pack_id"] == clean_pack_id), None)
        if entry is None:
            raise InvalidParamsError(f"[1004] Pack '{clean_pack_id}' was not found in the configured registry index.")

        b_res = await fetch_public_json_https(
            url=entry["bundle_url"],
            max_bytes=10_485_760,
            max_redirects=3,
            timeout_sec=20.0,
            user_agent=user_agent,
            expected_sha256=entry["sha256"],
            accept_text_plain_json=True,
        )
        bundle = b_res["payload"]
        if str(bundle.get("bundle_version") or "") != "2.0" or not isinstance(bundle.get("nodes"), list):
            raise InvalidParamsError(
                f"[1004] Downloaded bundle for '{clean_pack_id}' is not a valid FlockV v2 bundle."
            )
        if entry["sealed"]:
            manifest = bundle.get("pack_manifest")
            if not isinstance(manifest, dict) or str(manifest.get("pack_id") or "").strip() != entry["pack_id"]:
                raise SealedPackIntegrityError(
                    f"[1005] Downloaded sealed pack '{clean_pack_id}' is missing a matching pack_manifest."
                )

        return {
            "pack": entry,
            "sha256": b_res["sha256"],
            "bytes_downloaded": b_res["bytes_downloaded"],
            "verified": True,
            "bundle": bundle,
        }

    async def _schedule_manifest_resync(self, delay_sec: float = 2.5) -> None:
        """Triggers `system.substrate.sync_manifests` after container startup/restart settles."""
        try:
            await asyncio.sleep(max(0.1, float(delay_sec)))
            if not self._running:
                return
            await self.trigger_run(
                tag_or_id="system.substrate.sync_manifests",
                context={"trigger": "post_container_control", "timestamp": time.time()},
                caller="system",
                principal_id="system",
                sync=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as sync_exc:
            logger.debug("Scheduled manifest resync skipped/failed: %s", sync_exc)

    async def _sync_http_endpoints(self) -> dict[str, list[dict[str, Any]]]:
        """Queries enabled inbound `kind = 'endpoint'` nodes and syncs `http:endpoints:<worker>` + `http:gateway_config:<worker>` in EKV."""
        workers = await self._query_database_all(
            """
            SELECT DISTINCT w.class_path,
                   COALESCE((w.data->>'enable_oidc_auth')::boolean, false) AS enable_oidc_auth
            FROM catalog_nodes w
            LEFT JOIN catalog_nodes p ON p.class_path = NULLIF(trim(w.data->>'extends'), '')
            WHERE w.kind = 'worker'
              AND w.enabled = true
              AND (
                  p.data->>'zone' IS NOT NULL
                  OR w.data->>'zone' IS NOT NULL
                  OR EXISTS (
                      SELECT 1 FROM catalog_nodes e
                      WHERE e.kind = 'endpoint'
                        AND e.enabled = true
                        AND COALESCE(NULLIF(e.data->>'worker_class_path', ''), e.parent_class_path) = w.class_path
                  )
              );
            """,
            [],
        )
        grouped: dict[str, list[dict[str, Any]]] = {}
        worker_oidc_flags: dict[str, bool] = {}
        for w in workers:
            cp = str(w.get("class_path") or "").strip()
            if cp:
                grouped[cp] = []
                worker_oidc_flags[cp] = bool(w.get("enable_oidc_auth"))

        rows = await self._query_database_all(
            """
            SELECT class_path, parent_class_path, node_id, domain, title,
                   owner_principal_id, allowed_surfaces, is_locked, data
            FROM catalog_nodes
            WHERE kind = 'endpoint'
              AND enabled = true
              AND COALESCE(data->>'direction', '') = 'inbound'
            ORDER BY class_path ASC;
            """,
            [],
        )
        flat: list[dict[str, Any]] = []
        for row in rows:
            raw_d = row.get("data")
            if isinstance(raw_d, str):
                try:
                    ep_data = json.loads(raw_d)
                except Exception:
                    continue
            elif isinstance(raw_d, dict):
                ep_data = dict(raw_d)
            else:
                continue
            worker_cp = str(ep_data.get("worker_class_path") or row.get("parent_class_path") or "").strip()
            if not worker_cp:
                continue
            entry = {
                "class_path": str(row.get("class_path") or "").strip(),
                "parent_class_path": str(row.get("parent_class_path") or "").strip(),
                "worker_class_path": worker_cp,
                "node_id": str(row.get("node_id") or "").strip(),
                "title": str(row.get("title") or "").strip(),
                "owner_principal_id": str(row.get("owner_principal_id") or "").strip(),
                "allowed_surfaces": row.get("allowed_surfaces") or [],
                "is_locked": bool(row.get("is_locked")),
                "data": ep_data,
            }
            grouped.setdefault(worker_cp, []).append(entry)
            flat.append(entry)

        self._http_endpoints_by_worker = grouped
        self._http_endpoints_flat = flat
        self._last_endpoint_sync_ts = time.monotonic()
        self._workers_by_channel_key.clear()
        self._ws_enabled_channels.clear()
        self._oidc_enabled_channels.clear()
        if self.state is not None and hasattr(self.state, "set"):
            for worker_cp, ep_list in grouped.items():
                try:
                    await self.state.set(f"http:endpoints:{worker_cp}", json.dumps(ep_list))
                except Exception as ekv_exc:
                    logger.debug("Failed syncing http:endpoints:%s: %s", worker_cp, ekv_exc)
                try:
                    gw_cfg = await self.oidc_auth.compute_gateway_auth_config(
                        worker_cp,
                        enable_oidc_auth=bool(worker_oidc_flags.get(worker_cp, False)),
                    )
                    await self.state.set(f"http:gateway_config:{worker_cp}", json.dumps(gw_cfg))
                except Exception as gw_exc:
                    logger.debug("Failed syncing http:gateway_config:%s: %s", worker_cp, gw_exc)
        return grouped

    async def _sync_pack_assets(self) -> int:
        """
        Reconcile persisted `public.pack_ui_assets` rows into air-gapped EKV keys
        `http:pack_assets:<pack_id>:<filename>`. Sealed assets are cryptographically
        verified against their cached ML-DSA-87 manifest before publishing; tampered
        or stale keys are purged immediately.
        """
        if self.state is None or not hasattr(self.state, "set"):
            return 0
        try:
            rows = await self._query_database_all(
                "SELECT a.pack_id, a.filename, a.content, a.content_type, a.sha512, a.sha256, "
                "       a.is_sealed, a.pack_version, pi.manifest_json "
                "FROM public.pack_ui_assets a "
                "LEFT JOIN public.pack_installs pi ON pi.pack_id = a.pack_id "
                "ORDER BY a.pack_id ASC, a.filename ASC;",
                [],
            )
        except Exception as exc:
            logger.warning("Failed querying public.pack_ui_assets for EKV sync: %s", exc)
            return 0

        desired: dict[str, str] = {}
        for row in rows:
            pack_id = str(row.get("pack_id") or "").strip()
            filename = str(row.get("filename") or "").strip()
            content = row.get("content")
            if (
                not _PACK_ID_RE.fullmatch(pack_id)
                or not _UI_ASSET_FILENAME_RE.fullmatch(filename)
                or ".." in filename
                or not isinstance(content, str)
            ):
                logger.warning("Skipping invalid pack_ui_assets row (%r, %r)", pack_id, filename)
                continue
            is_sealed = bool(row.get("is_sealed"))
            content_type = str(row.get("content_type") or "").strip()
            sha256_db = str(row.get("sha256") or "").strip()
            sha256_actual = hashlib.sha256(content.encode("utf-8")).hexdigest()
            if sha256_db and not hmac.compare_digest(sha256_actual, sha256_db):
                logger.critical(
                    "Pack UI asset SHA-256 mismatch on '%s/%s'; refusing EKV publish.",
                    pack_id,
                    filename,
                )
                continue
            if is_sealed:
                raw_man = row.get("manifest_json")
                if isinstance(raw_man, str):
                    try:
                        raw_man = json.loads(raw_man)
                    except Exception:
                        raw_man = None
                if not isinstance(raw_man, dict):
                    logger.critical(
                        "Sealed pack UI asset '%s/%s' missing pack_installs manifest; refusing EKV publish.",
                        pack_id,
                        filename,
                    )
                    continue
                try:
                    ver_res = verify_manifest_signature(raw_man, use_cache=True)
                    asset_digests = ver_res["manifest"].get("asset_digests")
                    expected_ad = str((asset_digests or {}).get(filename) or "").strip() if isinstance(asset_digests, dict) else ""
                    actual_ad = compute_ui_asset_digest(filename, content)
                    if not expected_ad or not hmac.compare_digest(actual_ad, expected_ad):
                        raise SealedPackIntegrityError(
                            f"asset_digests mismatch on '{pack_id}/{filename}'"
                        )
                except Exception as seal_exc:
                    logger.critical(
                        "Sealed pack UI asset '%s/%s' failed integrity check (%s); purging from EKV.",
                        pack_id,
                        filename,
                        seal_exc,
                    )
                    continue
            key = f"http:pack_assets:{pack_id}:{filename}"
            payload = {
                "content": content,
                "content_type": content_type,
                "sha256": sha256_actual,
                "sealed": is_sealed,
                "pack_version": str(row.get("pack_version") or "").strip(),
            }
            desired[key] = json.dumps(payload, ensure_ascii=False)

        for k, v in desired.items():
            try:
                await self.state.set(k, v)
            except Exception as set_exc:
                logger.warning("Failed setting EKV pack asset key '%s': %s", k, set_exc)

        if hasattr(self.state, "keys") and hasattr(self.state, "del_key"):
            try:
                existing_keys = await self.state.keys("http:pack_assets:*")
                for ek in existing_keys or []:
                    ek_str = ek.decode("utf-8", errors="ignore") if isinstance(ek, bytes) else str(ek)
                    if ek_str and ek_str not in desired:
                        await self.state.del_key(ek_str)
            except Exception as del_exc:
                logger.warning("Failed pruning stale EKV pack asset keys: %s", del_exc)
        return len(desired)

    async def _sync_workflow_subscriptions(self) -> None:
        """
        Queries PostgreSQL for all workflows declaring the bus surface,
        caches them in memory, and updates Redis pattern subscriptions.
        """
        await self._ensure_ingress_drop_acl()
        try:
            await self._sync_http_endpoints()
        except Exception as ep_exc:
            logger.debug("Endpoint sync in _sync_workflow_subscriptions warning: %s", ep_exc)

        db_sock = self._resolve_substrate_socket("database")
        if not os.path.exists(db_sock):
            return

        client = UdsClient(db_sock, timeout=5.0)
        try:
            res = await client.call("query", {
                "query": """
                    SELECT class_path, domain, data->>'tag' AS tag, node_id AS workflow_id, data->>'event_channel' AS event_channel
                    FROM catalog_nodes
                    WHERE kind = 'workflow'
                      AND ('bus' = ANY(allowed_surfaces) OR 'event' = ANY(allowed_surfaces))
                      AND (enabled IS NOT FALSE)
                      AND data->>'event_channel' IS NOT NULL
                      AND trim(data->>'event_channel') != '';
                """,
                "params": []
            })
            rows = res.get("data", []) if isinstance(res, dict) else []
        except Exception as exc:
            logger.warning("Failed querying workflow event channels: %s", exc)
            return
        finally:
            await client.close()

        new_triggers = []
        new_patterns = set()

        for r in rows:
            pat = r.get("event_channel", "").strip()
            if not pat:
                continue
            dom = r.get("domain") or "system"
            tag = r.get("tag") or ""
            handle = str(r.get("class_path") or "").strip() or (f"{dom}.{tag}" if dom != "system" else tag)

            new_triggers.append({
                "target": handle,
                "pattern": pat,
                "workflow_id": r.get("workflow_id"),
            })
            new_patterns.add(pat)

        self._bus_triggers = new_triggers
        new_patterns.add("edge:ingress:*")
        new_patterns.add("http:ingress:*")

        # Subscribe to any newly added patterns
        patterns_to_add = new_patterns - self._subscribed_patterns
        if self.bus and hasattr(self.bus, "subscribe"):
            for pat in patterns_to_add:
                try:
                    sub_id = await self.bus.subscribe(pat, self._on_bus_message)
                    self._subscribed_patterns.add(pat)
                    if isinstance(sub_id, str):
                        self._pattern_sub_ids[pat] = sub_id
                    logger.info("Subscribed to workflow stream pattern: %s", pat)
                except Exception as err:
                    logger.error("Failed subscribing to pattern %s: %s", pat, err)

        # Unsubscribe delta tracking: remove stale subscriptions
        patterns_to_remove = self._subscribed_patterns - new_patterns
        if self.bus and hasattr(self.bus, "unsubscribe"):
            for pat in patterns_to_remove:
                try:
                    sub_id = self._pattern_sub_ids.pop(pat, None)
                    if sub_id:
                        await self.bus.unsubscribe(sub_id)
                    else:
                        await self.bus.unsubscribe(pat)
                    self._subscribed_patterns.discard(pat)
                    logger.info("Unsubscribed from workflow stream pattern: %s", pat)
                except Exception as err:
                    logger.error("Failed unsubscribing from pattern %s: %s", pat, err)

    async def _on_bus_message(self, channel: str, message: str) -> None:
        try:
            payload = json.loads(message) if isinstance(message, str) and message.startswith(("{", "[")) else {"raw": message}
        except Exception:
            payload = {"raw": message}

        if not isinstance(payload, dict):
            payload = {"data": payload}

        payload["_channel"] = channel
        payload["_timestamp"] = time.time()
        asyncio.create_task(self._dispatch_event_to_workflows(channel, payload))

    async def _event_bus_listener_loop(self) -> None:
        """Dynamic event listener loop with immediate ACL provisioning, initial sync, and periodic refresh."""
        try:
            await self._ensure_ingress_drop_acl()
        except Exception as acl_exc:
            logger.debug("Initial EKV ACL provisioning deferred: %s", acl_exc)
        await asyncio.sleep(2.0)
        # Initial boot hydration
        await self._sync_workflow_subscriptions()

        # Periodic refresh every 30 seconds to catch newly added or modified workflows
        while self._running:
            try:
                refresh_interval = float(os.environ.get("FLOCK_BUS_SYNC_INTERVAL", "5.0"))
                await asyncio.sleep(refresh_interval)
                await self._sync_workflow_subscriptions()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Error refreshing event subscriptions: %s", exc)

    async def _dispatch_event_to_workflows(self, channel: str, payload: dict[str, Any]) -> None:
        """
        Matches concrete channel against declared workflow event patterns
        and dispatches matching workflows with a verified sender principal (Fixes R2 & M4).
        """
        if channel.startswith(("edge:ingress:", "http:ingress:")):
            await self._handle_edge_ingress(channel, payload)
            return

        # Echo & loop protection: ignore internal bot/system/persona broadcast messages (Fixes M4)
        ev_type = str(payload.get("type") or "").upper()
        if ev_type in ("TURN_COMPLETE", "TOOL_PROGRESS", "SYSTEM", "ASSISTANT_REPLY"):
            return
        sender = str(
            payload.get("sender")
            or (payload.get("data", {}).get("sender", "") if isinstance(payload.get("data"), dict) else "")
            or payload.get("role", "")
        ).strip()
        if sender.lower() in ("flock", "assistant", "system", "bot"):
            return

        matched_targets = []
        for trigger in self._bus_triggers:
            pattern = trigger["pattern"]
            if fnmatch.fnmatchcase(channel, pattern):
                matched_targets.append(trigger["target"])

        if not matched_targets:
            return

        data_dict = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        msg_dict = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        author_pid = str(
            payload.get("author_principal_id")
            or data_dict.get("author_principal_id")
            or msg_dict.get("author_principal_id")
            or payload.get("principal_id")
            or data_dict.get("principal_id")
            or payload.get("user_id")
            or data_dict.get("user_id")
            or payload.get("platform_id")
            or data_dict.get("platform_id")
            or payload.get("steam_id")
            or payload.get("npub")
            or sender
            or "system"
        ).strip()
        if channel.startswith("gameserver:") and self.state and hasattr(self.state, "hget"):
            try:
                mapped = await self.state.hget("auth:platform_to_user", author_pid)
                if mapped:
                    author_pid = str(mapped).strip()
                elif not author_pid.startswith("ident_") and author_pid != "system":
                    author_pid = "system"
            except Exception:
                author_pid = "system"
        if not author_pid:
            logger.warning("Rejected unauthenticated bus event on %s: missing author_principal_id/sender", channel)
            return

        try:
            bus_principal = await self._load_principal_from_db(
                author_pid,
                origin_surface="bus",
                hop_surface="bus",
                parent_run_id=None,
            )
        except Exception as auth_exc:
            logger.warning("Rejected bus event on %s from unknown/unauthorized sender '%s': %s", channel, author_pid, auth_exc)
            return

        # Prevent persona/agent feedback loop on room:*:events (Fixes M4)
        is_room_events = fnmatch.fnmatchcase(channel, "room:*:events")
        is_room_stream = fnmatch.fnmatchcase(channel, "room:*:stream")
        if is_room_events and str(bus_principal.get("type") or "").lower() in ("persona", "agent", "assistant", "bot"):
            return

        for target in matched_targets:
            if self._is_user_namespace(target):
                logger.warning("Refusing bus trigger for personal workflow '%s' on channel '%s'", target, channel)
                continue
            use_system_bridge = False
            if is_room_stream:
                try:
                    dag_meta = await self._resolve_dag(target, principal_id="system")
                    owner_id = str(dag_meta.get("owner_principal_id") or "").strip() if isinstance(dag_meta, dict) else ""
                    use_system_bridge = bool(
                        isinstance(dag_meta, dict)
                        and owner_id in SYSTEM_WORKFLOW_OWNERS
                        and not bool(dag_meta.get("ai_invokable"))
                        and "bus" in self._normalize_surfaces(dag_meta.get("allowed_surfaces"))
                    )
                except Exception:
                    use_system_bridge = False
            if use_system_bridge:
                logger.info(
                    "Bus event on %s triggering system stream bridge workflow %s (principal=system, speaker=%s)",
                    channel,
                    target,
                    bus_principal["principal_id"],
                )
            else:
                logger.info("Bus event on %s triggering workflow %s (principal=%s)", channel, target, bus_principal["principal_id"])
            try:
                if use_system_bridge:
                    await self.trigger_run(
                        tag_or_id=target,
                        context=copy.deepcopy(payload),
                        caller=f"bus:{channel}",
                        background=True,
                        principal_id="system",
                    )
                else:
                    await self.trigger_run(
                        tag_or_id=target,
                        context=copy.deepcopy(payload),
                        caller=f"bus:{channel}",
                        background=True,
                        principal_id=bus_principal["principal_id"],
                    )
            except Exception as run_exc:
                logger.error("Bus trigger of %s on %s failed: %s", target, channel, run_exc)

    @staticmethod
    def _canonicalize_pubkey(raw: str) -> Optional[tuple[str, str]]:
        """Normalizes npub1 or 64-char hex public key into canonical (hex64_lower, npub1_lower)."""
        clean = str(raw or "").strip()
        if not clean:
            return None
        low = clean.lower()
        if low.startswith("npub1"):
            hrp, pub_bytes = bech32_decode(low)
            if hrp != "npub" or not pub_bytes or len(pub_bytes) != 32:
                return None
            hex64 = pub_bytes.hex().lower()
            data5 = convertbits(pub_bytes, 8, 5)
            if not data5:
                return None
            return hex64, bech32_encode("npub", data5).lower()
        if len(low) == 64 and all(c in "0123456789abcdef" for c in low):
            pub_bytes = bytes.fromhex(low)
            data5 = convertbits(pub_bytes, 8, 5)
            if not data5:
                return None
            return low, bech32_encode("npub", data5).lower()
        return None

    @classmethod
    def _verify_edge_schnorr_auth_with_sig(
        cls,
        npub_or_key: str,
        target: str,
        payload: dict[str, Any],
        req_context: dict[str, Any],
    ) -> tuple[bool, str]:
        """
        Verifies cryptographic ownership of npub_or_key via BIP-340 Schnorr signature (NIP-98 / Mode 2)
        and returns `(verified_ok, canonical_sig_hex)`.
        Enforces kind==27235, mandatory `target` + `payload` SHA-256 tags, exact JSON body match,
        and 60-second freshness window with zero digestless fallback.
        """
        canon = cls._canonicalize_pubkey(npub_or_key)
        if not canon:
            return False, ""
        pubkey_hex, _ = canon

        now = time.time()
        stripped_req_context = (
            {
                k: v
                for k, v in req_context.items()
                if k not in ("sig", "timestamp", "nostr_event", "npub", "principal_id")
            }
            if isinstance(req_context, dict)
            else {}
        )

        # Mode 1: NIP-98 / Nostr signed event
        nostr_event = payload.get("nostr_event") or (req_context.get("nostr_event") if isinstance(req_context, dict) else None)
        if isinstance(nostr_event, dict):
            try:
                ev_pub = str(nostr_event.get("pubkey") or "").strip().lower()
                if ev_pub != pubkey_hex:
                    return False, ""
                raw_created = nostr_event.get("created_at")
                if isinstance(raw_created, bool) or raw_created is None:
                    return False, ""
                created_at = int(raw_created)
                if abs(now - created_at) > 60.0:
                    return False, ""
                raw_kind = nostr_event.get("kind")
                if isinstance(raw_kind, bool) or raw_kind is None or int(raw_kind) != 27235:
                    return False, ""
                tags = nostr_event.get("tags")
                if not isinstance(tags, list):
                    return False, ""
                raw_content = nostr_event.get("content")
                if not isinstance(raw_content, str):
                    return False, ""
                content = raw_content
                sig_hex = str(nostr_event.get("sig") or "").strip().lower()
                if len(sig_hex) != 128:
                    return False, ""

                saw_target = False
                payload_tag_hex = ""
                for t in tags:
                    if isinstance(t, list) and len(t) >= 2:
                        t_key = str(t[0])
                        t_val = str(t[1])
                        if t_key in ("target", "workflow"):
                            if t_val != target:
                                return False, ""
                            if t_key == "target":
                                saw_target = True
                        elif t_key == "payload":
                            payload_tag_hex = t_val.strip().lower()

                if not saw_target or len(payload_tag_hex) != 64:
                    return False, ""

                expected_payload_hash = hashlib.sha256(content.encode("utf-8")).hexdigest().lower()
                if not hmac.compare_digest(payload_tag_hex, expected_payload_hash):
                    return False, ""

                try:
                    signed_ctx = json.loads(content)
                except Exception:
                    return False, ""
                if not isinstance(signed_ctx, dict) or signed_ctx != stripped_req_context:
                    return False, ""

                serialized = json.dumps(
                    [0, ev_pub, created_at, 27235, tags, content],
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
                event_id_bytes = hashlib.sha256(serialized).digest()
                if Schnorr.verify(pubkey_hex, event_id_bytes, sig_hex):
                    return True, sig_hex
                return False, ""
            except Exception:
                return False, ""

        # Mode 2: Direct Schnorr signature over target, timestamp, and payload SHA-256 (digest mandatory)
        sig_hex = str(payload.get("sig") or (req_context.get("sig") if isinstance(req_context, dict) else "") or "").strip().lower()
        raw_ts = payload.get("timestamp") if payload.get("timestamp") is not None else (req_context.get("timestamp") if isinstance(req_context, dict) else None)
        if len(sig_hex) != 128 or raw_ts is None:
            return False, ""
        try:
            ts_float = float(raw_ts)
        except (ValueError, TypeError):
            return False, ""
        if abs(now - ts_float) > 60.0:
            return False, ""

        payload_sha256 = hashlib.sha256(
            json.dumps(stripped_req_context, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        for candidate_msg in (
            f"{target}:{raw_ts}:{payload_sha256}",
            f"{target}:{int(ts_float)}:{payload_sha256}",
        ):
            if Schnorr.verify(pubkey_hex, candidate_msg, sig_hex):
                return True, sig_hex
        return False, ""

    @classmethod
    def _verify_edge_schnorr_auth(
        cls,
        npub_or_key: str,
        target: str,
        payload: dict[str, Any],
        req_context: dict[str, Any],
    ) -> bool:
        """Boolean wrapper around `_verify_edge_schnorr_auth_with_sig`."""
        ok, _ = cls._verify_edge_schnorr_auth_with_sig(npub_or_key, target, payload, req_context)
        return ok

    async def _publish_edge_egress(
        self,
        request_id: str,
        msg: dict[str, Any],
        origin_surface: str = "edge",
        site_slug: str = "",
    ) -> None:
        """Publishes a response envelope back to the gateway over <origin_surface>:egress:<site_slug>:<request_id>."""
        if not request_id or not self.bus or not hasattr(self.bus, "publish"):
            return
        surf = "edge" if origin_surface == "edge" else "http"
        slug = str(site_slug or "").strip()
        if not slug:
            logger.error("Refusing edge egress publish without site_slug (request_id=%s)", request_id)
            return
        egress_channel = f"{surf}:egress:{slug}:{request_id}"
        try:
            await self.bus.publish(egress_channel, json.dumps(msg))
        except Exception as pub_exc:
            logger.error("Failed publishing edge egress on %s: %s", egress_channel, pub_exc)

    async def _resolve_ingress_worker(self, origin_surface: str, site_slug: str) -> tuple[str, bool, bool]:
        """Authoritatively resolve `(worker_class_path, enable_ws, enable_oidc_auth)` strictly from the subscribed channel key."""
        key = (origin_surface, site_slug)
        cached = self._workers_by_channel_key.get(key)
        if cached:
            return cached, key in self._ws_enabled_channels, key in self._oidc_enabled_channels
        try:
            row = await self._query_database(
                """
                SELECT w.class_path AS worker_cp,
                       COALESCE((w.data->>'enable_ws')::boolean, false) AS enable_ws,
                       COALESCE((w.data->>'enable_oidc_auth')::boolean, false) AS enable_oidc_auth
                FROM catalog_nodes w
                LEFT JOIN catalog_nodes p ON p.class_path = NULLIF(trim(w.data->>'extends'), '')
                WHERE w.kind = 'worker'
                  AND w.enabled = true
                  AND w.class_path NOT LIKE 'identity.user.%'
                  AND lower(COALESCE(NULLIF(trim(w.data->>'zone'), ''), NULLIF(trim(p.data->>'zone'), ''), '')) IN ('wan', 'lan')
                  AND lower(COALESCE(NULLIF(trim(w.data->>'surface'), ''), NULLIF(trim(p.data->>'surface'), ''), '')) = $1::text
                  AND COALESCE(NULLIF(trim(w.data->>'site_slug'), ''), NULLIF(trim(w.data->>'slug'), ''), '') = $2::text
                LIMIT 1;
                """,
                [origin_surface, site_slug],
            )
        except Exception:
            row = None
        if isinstance(row, dict) and row.get("worker_cp"):
            worker_cp = str(row["worker_cp"]).strip()
            enable_ws = bool(row.get("enable_ws"))
            enable_oidc_auth = bool(row.get("enable_oidc_auth"))
            self._workers_by_channel_key[key] = worker_cp
            if enable_ws:
                self._ws_enabled_channels.add(key)
            if enable_oidc_auth:
                self._oidc_enabled_channels.add(key)
            return worker_cp, enable_ws, enable_oidc_auth
        return "", False, False

    @staticmethod
    def _has_schnorr_creds(payload: dict[str, Any], ctx: dict[str, Any] | None = None) -> bool:
        """
        Returns True only when explicit Schnorr auth artifacts are supplied
        (headers/top-level envelope fields, `nostr_event`, or legacy `sig`+`timestamp` pair),
        allowing OIDC/break-glass admins to pass business fields named `npub` or `signature`.
        """
        c = ctx if isinstance(ctx, dict) else {}
        body_ts = c.get("timestamp") if c.get("timestamp") not in (None, "") else c.get("created_at")
        has_legacy_body_pair = bool(
            str(c.get("sig") or "").strip()
            and str(body_ts if body_ts is not None else "").strip()
        )
        return bool(
            str(payload.get("npub") or "").strip()
            or str(payload.get("sig") or "").strip()
            or str(payload.get("timestamp") if payload.get("timestamp") is not None else "").strip()
            or bool(payload.get("nostr_event"))
            or bool(c.get("nostr_event"))
            or has_legacy_body_pair
        )

    async def _authenticate_ingress_caller(
        self,
        payload: dict[str, Any],
        signed_ctx_for_auth: dict[str, Any],
        target_candidates: list[str],
        origin_surface: str,
        client_ip: str,
        request_id: str,
        reply_fn: Any,
        *,
        allow_session_auth: bool = True,
    ) -> Optional[dict[str, Any]]:
        """Authenticate either an ML-DSA-87 `__Host-flock_session` OR BIP-340 Schnorr (rejecting dual creds)."""
        session_cookie = str(payload.get("session_cookie") or "").strip()
        csrf_token = str(payload.get("csrf_token") or "").strip()
        has_schnorr = self._has_schnorr_creds(payload, signed_ctx_for_auth)
        if session_cookie and not allow_session_auth:
            await reply_fn({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": "[1003] Session authentication is disabled for this gateway worker.",
            })
            return None
        if session_cookie and has_schnorr:
            await reply_fn({
                "status": "error",
                "http_status": 400,
                "request_id": request_id,
                "error": "Ambiguous authentication: cannot supply both session cookie and Schnorr credentials.",
            })
            return None
        if session_cookie:
            try:
                return await self.oidc_auth.verify_session(
                    session_cookie,
                    expected_csrf=csrf_token,
                    require_csrf=True,
                    touch_idle=True,
                    origin_surface=origin_surface,
                    client_ip=client_ip,
                )
            except OidcAuthError as sess_exc:
                await reply_fn({
                    "status": "error",
                    "http_status": sess_exc.http_status,
                    "request_id": request_id,
                    "error": str(sess_exc),
                })
                return None
        return await self._authenticate_edge_schnorr(
            payload,
            signed_ctx_for_auth,
            target_candidates,
            origin_surface,
            client_ip,
            request_id,
            reply_fn,
        )

    async def _load_public_guest_principal(self, run_as_pid: str, origin_surface: str) -> dict[str, Any]:
        """Resolves an unprivileged public endpoint principal, falling back to `identity.role.guest` for `ident_guest`."""
        pid = str(run_as_pid or "ident_guest").strip() or "ident_guest"
        if pid in ("system", "principal_system", "principal_operator"):
            raise CapabilityDeniedException("Public endpoints cannot execute as system/operator principal.")
        try:
            loaded = await self._load_principal_from_db(
                pid,
                origin_surface=origin_surface,
                hop_surface=origin_surface,
                parent_run_id=None,
            )
            if str(loaded.get("role_id") or "").strip().lower() == "admin":
                raise CapabilityDeniedException("Public endpoints cannot execute as an admin principal.")
            return loaded
        except CapabilityDeniedException:
            if pid != "ident_guest":
                raise
        role_row = await self._query_database(
            "SELECT data->'capabilities' AS capabilities, data->'require_approval_for' AS require_approval_for "
            "FROM catalog_nodes WHERE kind = 'role' AND node_id = 'guest' LIMIT 1;",
            [],
        )
        if not role_row:
            raise CapabilityDeniedException("Guest role missing in catalog_nodes (fail-closed).")
        raw_caps = role_row.get("capabilities")
        caps = json.loads(raw_caps) if isinstance(raw_caps, str) else (raw_caps if isinstance(raw_caps, list) else [])
        raw_appr = role_row.get("require_approval_for")
        req_appr = json.loads(raw_appr) if isinstance(raw_appr, str) else (raw_appr if isinstance(raw_appr, list) else [])
        if not caps:
            raise CapabilityDeniedException("Guest role has no capabilities (fail-closed).")
        return {
            "principal_id": "ident_guest",
            "display_name": "Public Guest",
            "type": "guest",
            "role": "guest",
            "role_id": "guest",
            "capabilities": caps,
            "require_approval_for": req_appr,
            "metadata": {},
            "npub": "",
            "origin_surface": origin_surface,
            "hop_surface": origin_surface,
            "parent_run_id": None,
        }

    async def _worker_allows_class_path(self, worker_cp: str, target_cp: str) -> bool:
        """Verifies target_cp against worker.data.allowed_class_paths in catalog_nodes (fail-closed)."""
        if not worker_cp:
            return True
        norm_cp = str(target_cp or "").strip().strip(".")
        if not norm_cp:
            return False
        w_row = await self._query_database(
            "SELECT data FROM catalog_nodes WHERE kind = 'worker' AND enabled = true AND class_path = $1::text LIMIT 1;",
            [worker_cp],
        )
        w_raw = (w_row or {}).get("data") if isinstance(w_row, dict) else None
        w_data = (
            json.loads(w_raw)
            if isinstance(w_raw, str)
            else (dict(w_raw) if isinstance(w_raw, dict) else {})
        )
        raw_allowed = w_data.get("allowed_class_paths")
        if isinstance(raw_allowed, str):
            try:
                parsed_allowed = json.loads(raw_allowed)
                raw_allowed = parsed_allowed if isinstance(parsed_allowed, list) else [p.strip() for p in raw_allowed.split(",") if p.strip()]
            except Exception:
                raw_allowed = [p.strip() for p in raw_allowed.split(",") if p.strip()]
        allowed_patterns = (
            [str(p).strip() for p in (raw_allowed or []) if str(p or "").strip()]
            if isinstance(raw_allowed, list)
            else []
        )
        for pat in allowed_patterns:
            if pat == "*" or fnmatch.fnmatchcase(norm_cp, pat):
                return True
            if norm_cp == pat.rstrip(".*") or norm_cp.startswith(pat.rstrip("*") if pat.endswith(".*") else pat + "."):
                return True
        return False

    async def _authenticate_edge_schnorr(
        self,
        payload: dict[str, Any],
        req_context: dict[str, Any],
        target_candidates: list[str],
        origin_surface: str,
        client_ip: str,
        request_id: str,
        reply_fn: Any,
    ) -> Optional[dict[str, Any]]:
        """
        Verifies NIP-98 / BIP-340 Schnorr signature, canonicalized IP/pubkey bans,
        atomic EKV replay nonce, and bounded per-IP edge guest registration.
        Enforces `identity.auth_mode != 'oidc'` inside workflow substrate.
        """
        try:
            am_row = await self._query_database(
                "SELECT lower(btrim(COALESCE((public.fn_resolve_setting('identity.auth_mode'))->>'value', ''))) AS auth_mode;",
                [],
            )
        except Exception as mode_exc:
            logger.error("Auth mode check in _authenticate_edge_schnorr failed (failing closed): %s", mode_exc)
            await reply_fn({
                "status": "error",
                "http_status": 503,
                "request_id": request_id,
                "error": "[1003] Authentication policy unavailable (fail-closed).",
            })
            return None
        resolved_auth_mode = (
            str(am_row.get("auth_mode") or "").strip().lower()
            if isinstance(am_row, dict)
            else ""
        )
        if resolved_auth_mode not in ("schnorr", "hybrid"):
            err_status = 403 if resolved_auth_mode == "oidc" else 503
            err_msg = (
                "[1003] Legacy BIP-340 Schnorr authentication is disabled (identity.auth_mode = 'oidc')."
                if resolved_auth_mode == "oidc"
                else "[1003] Authentication policy missing or invalid (fail-closed)."
            )
            await reply_fn({
                "status": "error",
                "http_status": err_status,
                "request_id": request_id,
                "error": err_msg,
            })
            return None

        raw_key = str(payload.get("npub") or (req_context.get("npub") if isinstance(req_context, dict) else "") or "").strip()
        if not raw_key:
            await reply_fn({
                "status": "error",
                "http_status": 401,
                "request_id": request_id,
                "error": "Authentication required: missing npub credential.",
            })
            return None

        canon = self._canonicalize_pubkey(raw_key)
        if not canon:
            await reply_fn({
                "status": "error",
                "http_status": 401,
                "request_id": request_id,
                "error": "Authentication failed: malformed npub or public key.",
            })
            return None
        pubkey_hex, canon_npub = canon

        if not self.state or not hasattr(self.state, "hget") or not hasattr(self.state, "set"):
            await reply_fn({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": "Security state unavailable: authentication rejected (fail-closed).",
            })
            return None

        try:
            is_banned_ip = await self.state.hget("security:banned_ips", client_ip) if client_ip else None
            is_banned_key = False
            for key_form in dict.fromkeys([canon_npub, pubkey_hex, raw_key]):
                if await self.state.hget("security:banned_npubs", key_form):
                    is_banned_key = True
                    break
            if is_banned_ip or is_banned_key:
                await reply_fn({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": "Access permanently revoked.",
                })
                return None
        except Exception as ban_exc:
            logger.error("EKV ban check failed (failing closed): %s", ban_exc)
            await reply_fn({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": "Security ban verification failed (fail-closed).",
            })
            return None

        verified_sig_hex = ""
        for cand in dict.fromkeys([c for c in target_candidates if c]):
            ok, matched_sig = self._verify_edge_schnorr_auth_with_sig(canon_npub, cand, payload, req_context)
            if ok and matched_sig:
                verified_sig_hex = matched_sig
                break

        if not verified_sig_hex:
            await reply_fn({
                "status": "error",
                "http_status": 401,
                "request_id": request_id,
                "error": "Authentication failed: missing or invalid Schnorr signature.",
            })
            return None

        # Atomic EKV replay protection (fail closed on replay OR EKV failure)
        try:
            nonce_key = f"auth:nonce:{hashlib.sha256(verified_sig_hex.encode('utf-8')).hexdigest()}"
            fresh = await self.state.set(nonce_key, "1", ex=130, nx=True)
            if not fresh:
                await reply_fn({
                    "status": "error",
                    "http_status": 401,
                    "request_id": request_id,
                    "error": "Authentication failed: replayed Schnorr signature rejected.",
                })
                return None
        except Exception as nonce_exc:
            logger.error("EKV replay nonce check failed (failing closed): %s", nonce_exc)
            await reply_fn({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": "Security replay verification failed (fail-closed).",
            })
            return None

        principal_id = ""
        cached_pid = None
        req_name = str(
            (req_context.get("display_name") if isinstance(req_context, dict) else "")
            or payload.get("display_name")
            or ""
        ).strip()
        try:
            for key_form in dict.fromkeys([canon_npub, pubkey_hex]):
                cached_pid = await self.state.hget("auth:platform_to_user", key_form)
                if cached_pid:
                    principal_id = str(cached_pid).strip()
                    break

            if not principal_id:
                open_reg = await self.state.get("identity:config:edge_open_registration") if hasattr(self.state, "get") else None
                if str(open_reg or "").strip().lower() in ("false", "0"):
                    await reply_fn({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": "Unauthorized npub: open edge registration is disabled.",
                    })
                    return None
                if client_ip and hasattr(self.state, "incr"):
                    reg_key = f"auth:reg_limit:{client_ip}"
                    reg_count = await self.state.incr(reg_key)
                    if reg_count == 1 and hasattr(self.state, "expire"):
                        await self.state.expire(reg_key, 3600)
                    if reg_count > 5:
                        await reply_fn({
                            "status": "error",
                            "http_status": 429,
                            "request_id": request_id,
                            "error": "Rate limit exceeded: too many new guest registrations from this IP.",
                        })
                        return None
                # Preserve existing Postgres identities (including legacy 8-hex ident_edge_* accounts) before minting 128-bit IDs
                existing_row = await self._query_database(
                    "SELECT node_id FROM catalog_nodes "
                    "WHERE kind IN ('user', 'persona') "
                    "  AND (data->>'npub' = $1::text OR COALESCE(data->'npubs', '[]'::jsonb) @> to_jsonb($1::text)) "
                    "ORDER BY CASE WHEN data->>'role' = 'admin' THEN 0 WHEN COALESCE(data->>'role', '') != 'guest' THEN 1 ELSE 2 END, "
                    "         created_at ASC NULLS LAST "
                    "LIMIT 1;",
                    [canon_npub],
                )
                if existing_row and existing_row.get("node_id"):
                    principal_id = str(existing_row["node_id"]).strip()
                    if hasattr(self.state, "hset"):
                        await self.state.hset("auth:platform_to_user", canon_npub, principal_id)
                else:
                    short_hash = hashlib.sha256(canon_npub.encode("utf-8")).hexdigest()[:32]
                    new_pid = f"ident_edge_{short_hash}"
                    guest_name = req_name or f"Visitor-{short_hash[:4]}"
                    await self.trigger_run(
                        tag_or_id="identity.primitive.register_edge_guest",
                        caller="system",
                        principal_id="system",
                        sync=True,
                        context={
                            "principal_id": new_pid,
                            "display_name": guest_name,
                            "npub": canon_npub,
                        },
                    )
                    re_cached = await self.state.hget("auth:platform_to_user", canon_npub)
                    if re_cached:
                        principal_id = str(re_cached).strip()
        except Exception as ekv_exc:
            logger.error("EKV auth:platform_to_user resolution/onboarding failed: %s", ekv_exc)
            await reply_fn({
                "status": "error",
                "http_status": 500,
                "request_id": request_id,
                "error": "Internal authentication state failure.",
            })
            return None

        if not principal_id:
            await reply_fn({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": "Unauthorized npub: key is not registered to an active identity.",
            })
            return None

        principal = await self._load_principal_from_db(
            principal_id,
            origin_surface=origin_surface,
            hop_surface=origin_surface,
            parent_run_id=None,
        )
        principal["npub"] = canon_npub
        if (
            cached_pid
            and principal.get("role_id") == "guest"
            and req_name
            and req_name != principal.get("display_name")
        ):
            await self.trigger_run(
                tag_or_id="identity.primitive.register_edge_guest",
                caller="system",
                principal_id="system",
                sync=True,
                context={
                    "principal_id": principal_id,
                    "display_name": req_name,
                    "npub": canon_npub,
                },
            )
            principal["display_name"] = req_name
        return principal

    async def _handle_edge_ingress(self, channel: str, payload: dict[str, Any]) -> None:
        """
        Air-gapped DMZ Edge / LAN HTTP RPC & Configured Inbound Endpoint handler.
        Handles `ws_auth`/`ws_resync` handshakes, derives authoritative worker_class_path
        strictly from the subscribed Redis ingress channel `<surface>:ingress:<site_slug>`,
        enforces fail-closed EKV ban/replay checks, zero-leak HMAC inbound header_secret
        proofs, and pre/post-resolution worker policy + CBAC.
        """
        ch_parts = str(channel or "").split(":", 2)
        if (
            len(ch_parts) != 3
            or ch_parts[0] not in ("edge", "http")
            or ch_parts[1] != "ingress"
            or not ch_parts[2].strip()
        ):
            logger.error("Rejected malformed gateway ingress channel: %r", channel)
            return
        origin_surface = ch_parts[0]
        site_slug = ch_parts[2].strip()
        payload.pop("principal_id", None)
        request_id = str(payload.get("request_id") or "").strip()
        domain = str(payload.get("domain") or "").strip()
        category = str(payload.get("category") or "").strip()
        tag = str(payload.get("tag") or "").strip()
        legacy_target = f"{domain}.{category}.{tag}" if category else (f"{domain}.{tag}" if (domain and tag) else "")
        tag_or_id = str(payload.get("class_path") or payload.get("target") or legacy_target or "").strip(".")
        target = tag_or_id
        req_context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
        raw_caller_context = dict(req_context)

        async def _reply(msg: dict[str, Any]) -> None:
            if getattr(self._publish_edge_egress, "__func__", None) is DagEngineDriver._publish_edge_egress:
                await self._publish_edge_egress(request_id, msg, origin_surface=origin_surface, site_slug=site_slug)
            else:
                await self._publish_edge_egress(request_id, msg, origin_surface=origin_surface)

        if not self.state or not hasattr(self.state, "hget"):
            await _reply({
                "status": "error",
                "request_id": request_id,
                "error": "Security state unavailable: request rejected (fail-closed).",
            })
            return

        resolved_w = await self._resolve_ingress_worker(origin_surface, site_slug)
        if isinstance(resolved_w, (tuple, list)) and len(resolved_w) >= 3:
            worker_cp, ws_enabled, oidc_route_enabled = resolved_w[0], bool(resolved_w[1]), bool(resolved_w[2])
        else:
            worker_cp, ws_enabled = resolved_w[0], bool(resolved_w[1])
            oidc_route_enabled = False
        if not worker_cp:
            await _reply({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": f"Unknown or disabled gateway ingress channel '{origin_surface}:ingress:{site_slug}'.",
            })
            return

        client_ip = str(payload.get("client_ip") or "").strip()
        try:
            if client_ip and await self.state.hget("security:banned_ips", client_ip):
                await _reply({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": "Access permanently revoked.",
                })
                return
        except Exception as ban_exc:
            logger.error("EKV IP ban check failed (failing closed): %s", ban_exc)
            await _reply({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": "Security ban verification failed (fail-closed).",
            })
            return

        msg_type = str(payload.get("type") or "").strip().lower()
        if msg_type in ("oidc_login", "oidc_callback", "oidc_session", "oidc_logout"):
            if not oidc_route_enabled:
                await _reply({
                    "status": "error",
                    "http_status": 404,
                    "request_id": request_id,
                    "error": f"OIDC auth routes are disabled for gateway worker '{worker_cp}'.",
                })
                return
            try:
                if msg_type == "oidc_login":
                    oidc_res = await self.oidc_auth.handle_oidc_login(payload)
                elif msg_type == "oidc_callback":
                    oidc_res = await self.oidc_auth.handle_oidc_callback(payload)
                elif msg_type == "oidc_session":
                    oidc_res = await self.oidc_auth.handle_oidc_session(payload)
                else:
                    oidc_res = await self.oidc_auth.handle_oidc_logout(payload)
            except OidcAuthError as oidc_exc:
                oidc_res = {"status": "error", "http_status": oidc_exc.http_status, "error": str(oidc_exc)}
                rec_code = str(getattr(oidc_exc, "redirect_error_code", "") or "").strip()
                if rec_code:
                    oidc_res["redirect_error_code"] = rec_code
            except Exception as oidc_exc:
                oidc_res = {"status": "error", "http_status": 500, "error": f"OIDC gateway handler failed: {oidc_exc}"}
            out_msg = dict(oidc_res) if isinstance(oidc_res, dict) else {"status": "error", "http_status": 500, "error": "Invalid OIDC response."}
            out_msg["request_id"] = request_id
            await _reply(out_msg)
            return

        if msg_type in ("ws_auth", "ws_resync"):
            if not ws_enabled:
                await _reply({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": f"WebSocket upgrades are not enabled for gateway worker '{worker_cp}'.",
                })
                return
            ws_target = "ws.connect" if msg_type == "ws_auth" else "ws.resync"
            ws_auth_mode = str(payload.get("auth_mode") or "").strip().lower()
            session_cookie = str(payload.get("session_cookie") or "").strip()
            csrf_token = str(payload.get("csrf_token") or "").strip()
            if (ws_auth_mode == "session" or session_cookie) and not oidc_route_enabled:
                await _reply({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": f"[1003] Session authentication is disabled for gateway worker '{worker_cp}'.",
                })
                return
            if session_cookie and self._has_schnorr_creds(payload, raw_caller_context):
                await _reply({
                    "status": "error",
                    "http_status": 400,
                    "request_id": request_id,
                    "error": "Ambiguous authentication: cannot supply both session cookie and Schnorr credentials.",
                })
                return
            try:
                if ws_auth_mode == "session" or session_cookie:
                    if not session_cookie:
                        await _reply({
                            "status": "error",
                            "http_status": 401,
                            "request_id": request_id,
                            "error": "WebSocket session authentication requires an active session cookie.",
                        })
                        return
                    principal = await self.oidc_auth.verify_session(
                        session_cookie,
                        expected_csrf=csrf_token,
                        require_csrf=True,
                        touch_idle=True,
                        origin_surface=origin_surface,
                        client_ip=client_ip,
                    )
                else:
                    principal = await self._authenticate_edge_schnorr(
                        payload,
                        raw_caller_context,
                        [ws_target],
                        origin_surface,
                        client_ip,
                        request_id,
                        _reply,
                    )
            except OidcAuthError as sess_exc:
                await _reply({
                    "status": "error",
                    "http_status": sess_exc.http_status,
                    "request_id": request_id,
                    "error": str(sess_exc),
                })
                return
            except Exception as ws_auth_exc:
                await _reply({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": str(ws_auth_exc),
                })
                return
            if principal is None:
                return

            pid = str(principal.get("principal_id") or "").strip()
            role_id = str(principal.get("role_id") or principal.get("role") or "guest").strip().lower()
            try:
                room_rows = await self._query_database_all(
                    """
                    SELECT r.node_id AS room_id
                    FROM catalog_nodes r
                    WHERE r.kind = 'room'
                      AND (r.enabled IS NOT FALSE)
                      AND NOT (COALESCE(r.data->'metadata'->'banned', '[]'::jsonb) @> to_jsonb($1::text))
                      AND NOT EXISTS (
                          SELECT 1
                          FROM catalog_nodes rm
                          WHERE rm.node_id = ('room_mod:' || r.node_id)
                            AND COALESCE(rm.data->'banned', '[]'::jsonb) @> to_jsonb($1::text)
                      )
                      AND (
                          (
                              ($2::text = 'guest' OR $1::text = 'guest')
                              AND r.data->>'type' = 'public'
                          )
                          OR (
                              $2::text != 'guest'
                              AND $1::text != 'guest'
                              AND (
                                  (r.data->>'type' = 'sanctuary' AND r.owner_principal_id = $1::text)
                                  OR (
                                      EXISTS (
                                          SELECT 1
                                          FROM public.room_memberships rm_join
                                          WHERE rm_join.principal_id = $1::text
                                            AND rm_join.room_id = r.node_id
                                      )
                                      AND (
                                          r.data->>'type' = 'public'
                                          OR $2::text = 'admin'
                                          OR r.owner_principal_id = $1::text
                                          OR COALESCE(r.data->'invited', '[]'::jsonb) @> to_jsonb($1::text)
                                          OR COALESCE(r.data->'metadata'->'invited', '[]'::jsonb) @> to_jsonb($1::text)
                                          OR jsonb_exists(COALESCE(r.data->'metadata'->'room_roles', '{}'::jsonb), $1::text)
                                      )
                                  )
                              )
                          )
                      )
                    ORDER BY r.node_id ASC;
                    """,
                    [pid, role_id],
                )
                allowed_room_ids = [
                    str(r.get("room_id") or "").strip()
                    for r in room_rows
                    if isinstance(r, dict) and r.get("room_id")
                ]
            except Exception as room_exc:
                logger.error("Failed resolving allowed_room_ids for WS auth '%s': %s", pid, room_exc)
                await _reply({
                    "status": "error",
                    "http_status": 500,
                    "request_id": request_id,
                    "error": "Failed resolving authorized rooms for WebSocket session.",
                })
                return

            ws_ok_reply: dict[str, Any] = {
                "status": "ok",
                "http_status": 200,
                "request_id": request_id,
                "principal_id": pid,
                "role_id": role_id,
                "allowed_room_ids": allowed_room_ids,
            }
            ws_sid_hash = str(((principal.get("session") or {}) if isinstance(principal, dict) else {}).get("sid_hash") or "").strip()
            if ws_sid_hash:
                ws_ok_reply["sid_hash"] = ws_sid_hash
            await _reply(ws_ok_reply)
            return

        endpoint_cp = str(payload.get("endpoint_class_path") or "").strip()
        is_endpoint_probe = bool(payload.get("endpoint_dispatch"))
        principal: Optional[dict[str, Any]] = None
        ep_class_path = ""
        ep_route_path = ""
        public_ep_scoped_target: Optional[str] = None
        signed_ctx_for_auth = (
            payload.get("body")
            if (is_endpoint_probe and isinstance(payload.get("body"), dict))
            else raw_caller_context
        )

        if endpoint_cp or is_endpoint_probe:
            http_method = str(payload.get("http_method") or "").strip().upper()
            route_path = str(payload.get("route_path") or "").strip()
            ep_row: Optional[dict[str, Any]] = None
            matched_path_params: dict[str, str] = {}

            if endpoint_cp:
                ep_row = await self._query_database(
                    "SELECT class_path, parent_class_path, node_id, domain, owner_principal_id, allowed_surfaces, is_locked, data "
                    "FROM catalog_nodes WHERE kind = 'endpoint' AND enabled = true AND class_path = $1::text LIMIT 1;",
                    [endpoint_cp],
                )
            else:
                if (time.monotonic() - self._last_endpoint_sync_ts) >= 5.0 or not self._http_endpoints_flat:
                    grouped = await self._sync_http_endpoints()
                else:
                    grouped = self._http_endpoints_by_worker
                candidates = grouped.get(worker_cp, []) if worker_cp else self._http_endpoints_flat
                ep_row, matched_path_params = match_inbound_endpoint(http_method, route_path, candidates)

            if not ep_row:
                await _reply({
                    "status": "error",
                    "http_status": 404,
                    "request_id": request_id,
                    "error": f"Endpoint not found for {http_method or '?'} {route_path or endpoint_cp or '?'}.",
                })
                return

            raw_ep_data = ep_row.get("data")
            ep_data = json.loads(raw_ep_data) if isinstance(raw_ep_data, str) else (dict(raw_ep_data) if isinstance(raw_ep_data, dict) else {})
            ep_worker = str(ep_data.get("worker_class_path") or ep_row.get("parent_class_path") or "").strip()
            if worker_cp and ep_worker and ep_worker != worker_cp:
                await _reply({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": f"Endpoint '{ep_row.get('class_path')}' is bound to worker '{ep_worker}', not '{worker_cp}'.",
                })
                return

            try:
                ep_data = validate_inbound_endpoint_contract(ep_data)
            except EndpointContractError as contract_exc:
                await _reply({
                    "status": "error",
                    "http_status": 400,
                    "request_id": request_id,
                    "error": str(contract_exc),
                })
                return

            ep_class_path = str(ep_row.get("class_path") or "")
            ep_route_path = ep_data["route_path"]
            ep_target = ep_data["target_workflow"]
            if ep_target != "*":
                target = ep_target
            else:
                if not target or target == "*":
                    raw_p_cp = (
                        matched_path_params.get("class_path")
                        or (payload.get("path_params", {}) if isinstance(payload.get("path_params"), dict) else {}).get("class_path")
                        or ""
                    )
                    target = ".".join(
                        seg for seg in str(raw_p_cp).replace(".", "/").split("/") if seg
                    )
                if "class_path" in matched_path_params:
                    matched_path_params = {k: v for k, v in matched_path_params.items() if k != "class_path"}
                if not target or target == "*":
                    await _reply({
                        "status": "error",
                        "http_status": 400,
                        "request_id": request_id,
                        "error": "[1004] Wildcard endpoint did not resolve a target workflow.",
                    })
                    return
                if worker_cp and not await self._worker_allows_class_path(worker_cp, target):
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": f"Forbidden: class_path '{target}' is not permitted by worker '{worker_cp}' policy.",
                        "class_path": target,
                    })
                    return
            if not target:
                await _reply({
                    "status": "error",
                    "http_status": 400,
                    "request_id": request_id,
                    "error": "[1004] Endpoint did not resolve a target workflow.",
                })
                return

            if is_endpoint_probe and ep_row:
                q_params = payload.get("query_params") if isinstance(payload.get("query_params"), dict) else {}
                b_params = payload.get("body") if isinstance(payload.get("body"), dict) else {}
                h_params = payload.get("http_headers") if isinstance(payload.get("http_headers"), dict) else {}
                req_context = build_endpoint_context(
                    q_params,
                    matched_path_params,
                    b_params,
                    h_params,
                    ep_data.get("request_mapping"),
                    ep_data.get("static_context"),
                )
            elif isinstance(ep_data.get("static_context"), dict) and ep_data["static_context"]:
                req_context = {**req_context, **ep_data["static_context"]}

            auth_mode = ep_data["auth_mode"]
            if auth_mode == "header_secret":
                payload.pop("session_cookie", None)
                payload.pop("csrf_token", None)
                if payload.get("endpoint_secret"):
                    await _reply({
                        "status": "error",
                        "http_status": 401,
                        "request_id": request_id,
                        "error": "Authentication failed: raw endpoint_secret transport over EKV is forbidden.",
                    })
                    return
                provided_proof = str(payload.get("endpoint_auth_proof") or "").strip().lower()
                raw_auth_ts = payload.get("endpoint_auth_ts")
                try:
                    auth_ts = int(raw_auth_ts)
                except (TypeError, ValueError):
                    auth_ts = 0
                if not provided_proof or len(provided_proof) != 64 or abs(int(time.time()) - auth_ts) > 60:
                    await _reply({
                        "status": "error",
                        "http_status": 401,
                        "request_id": request_id,
                        "error": "Authentication failed: missing, malformed, or expired endpoint auth proof.",
                    })
                    return
                try:
                    expected_secret = resolve_inbound_secret_value(ep_data["secret_env_key"])
                except Exception as sec_exc:
                    logger.error("Inbound endpoint secret lookup failed for %s: %s", ep_class_path, sec_exc)
                    await _reply({
                        "status": "error",
                        "http_status": 500,
                        "request_id": request_id,
                        "error": "Endpoint credential verification unavailable.",
                    })
                    return
                proof_msg = f"{request_id}:{worker_cp}:{ep_class_path}:{auth_ts}".encode("utf-8")
                expected_proof = hmac.new(
                    expected_secret.encode("utf-8"), proof_msg, hashlib.sha256
                ).hexdigest()
                if not hmac.compare_digest(provided_proof, expected_proof):
                    await _reply({
                        "status": "error",
                        "http_status": 401,
                        "request_id": request_id,
                        "error": "Authentication failed: invalid endpoint auth proof.",
                    })
                    return
                try:
                    nonce_key = f"auth:inbound_nonce:{hashlib.sha256(provided_proof.encode('utf-8')).hexdigest()}"
                    fresh = await self.state.set(nonce_key, "1", ex=130, nx=True)
                    if not fresh:
                        await _reply({
                            "status": "error",
                            "http_status": 401,
                            "request_id": request_id,
                            "error": "Authentication failed: replayed endpoint auth proof rejected.",
                        })
                        return
                except Exception as nonce_exc:
                    logger.error("Inbound header_secret nonce check failed (failing closed): %s", nonce_exc)
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": "Security replay verification failed (fail-closed).",
                    })
                    return
                configured_run_as = str(ep_data.get("run_as_principal") or "").strip()
                if configured_run_as and ep_row.get("is_locked") is not True:
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": "[1003] Endpoint run_as_principal requires is_locked = true.",
                    })
                    return
                run_as_pid = configured_run_as or str(ep_row.get("owner_principal_id") or "").strip()
                if not run_as_pid:
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": "[1003] Endpoint lacks an authenticated owner_principal_id.",
                    })
                    return
                try:
                    principal = await self._load_principal_from_db(
                        run_as_pid,
                        origin_surface=origin_surface,
                        hop_surface=origin_surface,
                        parent_run_id=None,
                    )
                except Exception as p_exc:
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": str(p_exc),
                    })
                    return
            elif auth_mode == "public":
                payload.pop("session_cookie", None)
                payload.pop("csrf_token", None)
                configured_run_as = str(ep_data.get("run_as_principal") or "").strip()
                if configured_run_as and ep_row.get("is_locked") is not True:
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": "[1003] Endpoint run_as_principal requires is_locked = true.",
                    })
                    return
                run_as_pid = configured_run_as or "ident_guest"
                try:
                    principal = await self._load_public_guest_principal(run_as_pid, origin_surface)
                except Exception as g_exc:
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": str(g_exc),
                    })
                    return
                ep_dom = str(ep_row.get("domain") or "").strip() if ep_row else ""
                tgt_dom = target.split(".", 1)[0] if "." in target else ""
                if (
                    ep_row is not None
                    and ep_row.get("is_locked") is True
                    and ep_target != "*"
                    and bool(ep_dom)
                    and ep_dom == tgt_dom
                ):
                    public_ep_scoped_target = target
            else:
                try:
                    principal = await self._authenticate_ingress_caller(
                        payload,
                        signed_ctx_for_auth,
                        [target, ep_class_path, ep_route_path],
                        origin_surface,
                        client_ip,
                        request_id,
                        _reply,
                        allow_session_auth=oidc_route_enabled,
                    )
                except Exception as auth_exc:
                    await _reply({
                        "status": "error",
                        "http_status": 403,
                        "request_id": request_id,
                        "error": str(auth_exc),
                    })
                    return
                if principal is None:
                    return
        else:
            if not target:
                await _reply({"status": "error", "request_id": request_id, "error": "Missing target workflow"})
                return
            try:
                principal = await self._authenticate_ingress_caller(
                    payload,
                    signed_ctx_for_auth,
                    [target],
                    origin_surface,
                    client_ip,
                    request_id,
                    _reply,
                    allow_session_auth=oidc_route_enabled,
                )
            except Exception as auth_exc:
                await _reply({
                    "status": "error",
                    "request_id": request_id,
                    "error": str(auth_exc),
                })
                return
            if principal is None:
                return

        principal["client_ip"] = str(client_ip or "").strip()

        try:
            dag_def = await self._resolve_dag(
                target, principal_id=str(principal.get("principal_id") or "").strip()
            )
            resolved_cp = str(dag_def.get("class_path") or target).strip()
            if worker_cp and not await self._worker_allows_class_path(worker_cp, resolved_cp):
                await _reply({
                    "status": "error",
                    "http_status": 403,
                    "request_id": request_id,
                    "error": f"Forbidden: class_path '{resolved_cp}' is not permitted by worker '{worker_cp}' policy.",
                    "class_path": resolved_cp,
                })
                return
            auth_principal = principal
            if (
                public_ep_scoped_target
                and public_ep_scoped_target == resolved_cp
                and dag_def.get("is_locked") is True
                and str(dag_def.get("default_role") or "").strip().lower() == "guest"
            ):
                base_caps = list(principal.get("capabilities") or [])
                scoped_cap = f"workflow.{resolved_cp}"
                if scoped_cap not in base_caps:
                    auth_principal = dict(principal)
                    auth_principal["capabilities"] = base_caps + [scoped_cap]
            self._authorize_workflow_trigger(auth_principal, dag_def, target_hint=resolved_cp)
            principal = auth_principal
        except Exception as auth_exc:
            await _reply({
                "status": "error",
                "http_status": 403,
                "request_id": request_id,
                "error": str(auth_exc),
            })
            return

        # 2. Execute workflow with caller derived strictly from channel surface and verified principal
        try:
            caller_role_edge = str(principal.get("role_id") or principal.get("role") or "").strip().lower()
            caller_pid_edge = str(principal.get("principal_id") or "").strip()
            is_admin_async = (
                req_context.get("async_dispatch") is True
                and (caller_role_edge == "admin" or caller_pid_edge in ("system", "principal_system"))
            )
            if is_admin_async:
                run_res = await self.trigger_run(
                    tag_or_id=target,
                    context=req_context,
                    caller=origin_surface,
                    _principal=principal,
                    sync=False,
                    background=True,
                )
                await _reply({
                    "status": "ok",
                    "http_status": 200,
                    "request_id": request_id,
                    "run_id": run_res.get("run_id"),
                    "result": {
                        "status": "dispatched",
                        "run_id": run_res.get("run_id"),
                        "async": True,
                    },
                })
                return

            run_res = await self.trigger_run(
                tag_or_id=target,
                context=req_context,
                caller=origin_surface,
                _principal=principal,
                sync=True,
            )
            if run_res.get("status") == "failed":
                err_str = str(run_res.get("error") or "Workflow execution failed")
                http_err_status = (
                    429 if "[1010]" in err_str
                    else (403 if "[1003]" in err_str else (400 if "[1004]" in err_str else 500))
                )
                await _reply({
                    "status": "error",
                    "http_status": http_err_status,
                    "request_id": request_id,
                    "run_id": run_res.get("run_id"),
                    "error": err_str,
                })
                return
            projected = self._project_subworkflow_output(run_res)
            result_val = (
                projected["result"]
                if isinstance(projected, dict) and "result" in projected and projected["result"] is not None
                else projected
            )
            reply_payload: dict[str, Any] = {
                "status": "ok",
                "http_status": 200,
                "request_id": request_id,
                "run_id": run_res.get("run_id"),
                "result": result_val,
            }
            if run_res.get("declarative_output") is not None:
                reply_payload["declarative_output"] = run_res.get("declarative_output")
            await _reply(reply_payload)
        except Exception as exc:
            err_str = str(exc)
            http_err_status = (
                429 if (isinstance(exc, QuotaExceededError) or "[1010]" in err_str)
                else (403 if (isinstance(exc, CapabilityDeniedException) or "[1003]" in err_str)
                      else (400 if (isinstance(exc, InvalidParamsError) or "[1004]" in err_str) else 500))
            )
            await _reply({
                "status": "error",
                "http_status": http_err_status,
                "request_id": request_id,
                "error": err_str,
            })

    def _schedule_mode_reconcile(self, prev_mode_cp: str, new_mode_cp: str, *, trigger: str = "cron") -> None:
        task = asyncio.create_task(
            self._reconcile_mode_transition(prev_mode_cp, new_mode_cp, trigger=trigger)
        )
        self._bg_mode_tasks.add(task)
        task.add_done_callback(self._bg_mode_tasks.discard)

    async def _reconcile_mode_transition(
        self,
        prev_mode_cp: str,
        new_mode_cp: str,
        *,
        trigger: str = "cron",
    ) -> dict[str, Any]:
        """Diff effective engine desired states between modes and invoke inference container lifecycle only for diffs."""
        async with self._mode_reconcile_lock:
            from sdk.ipc.client import UdsClient

            prev_rows: list[dict[str, Any]] = []
            next_rows: list[dict[str, Any]] = []
            if self.db_socket_path and os.path.exists(self.db_socket_path):
                db_client = UdsClient(self.db_socket_path, timeout=10.0)
                try:
                    q_sql = "SELECT engine_id, class_path, effective_desired_state FROM public.fn_resolve_effective_engine_states($1::text);"
                    r_prev = await db_client.call("query", {"query": q_sql, "params": [prev_mode_cp]})
                    r_next = await db_client.call("query", {"query": q_sql, "params": [new_mode_cp]})
                    prev_rows = (r_prev.get("data") if isinstance(r_prev, dict) else []) or []
                    next_rows = (r_next.get("data") if isinstance(r_next, dict) else []) or []
                finally:
                    await db_client.close()

            prev_map = {
                str(r.get("engine_id") or ""): str(r.get("effective_desired_state") or "").lower()
                for r in prev_rows if isinstance(r, dict) and r.get("engine_id")
            }
            changes: list[dict[str, Any]] = []
            for nr in next_rows:
                if not isinstance(nr, dict) or not nr.get("engine_id"):
                    continue
                eid = str(nr["engine_id"])
                nxt_state = str(nr.get("effective_desired_state") or "").lower()
                prv_state = prev_map.get(eid)
                if prv_state and nxt_state and prv_state != nxt_state:
                    changes.append({
                        "engine_id": eid,
                        "class_path": str(nr.get("class_path") or ""),
                        "from_state": prv_state,
                        "desired_state": nxt_state,
                    })

            self._last_reconciled_mode_cp = new_mode_cp
            reconcile_result: dict[str, Any] = {"status": "noop", "changes": []}
            if changes and self.inference_socket_path and os.path.exists(self.inference_socket_path):
                inf_client = UdsClient(self.inference_socket_path, timeout=360.0)
                try:
                    rpc_out = await inf_client.call("reconcile_engine_states", {"changes": changes})
                    if isinstance(rpc_out, dict) and isinstance(rpc_out.get("data"), dict):
                        reconcile_result = dict(rpc_out["data"])
                    elif isinstance(rpc_out, dict):
                        reconcile_result = dict(rpc_out)
                except Exception as inf_exc:
                    logger.warning("Mode transition engine reconciliation failed (%s -> %s): %s", prev_mode_cp, new_mode_cp, inf_exc)
                    reconcile_result = {"status": "error", "error": str(inf_exc)}
                finally:
                    await inf_client.close()

            if self.bus is not None and hasattr(self.bus, "publish"):
                try:
                    await self.bus.publish(
                        "portal:events:broadcast",
                        json.dumps({
                            "type": "SYSTEM_MODE_RECONCILED",
                            "previous_mode_class_path": prev_mode_cp,
                            "active_mode_class_path": new_mode_cp,
                            "trigger": trigger,
                            "changes": changes,
                            "reconcile_result": reconcile_result,
                        }),
                    )
                except Exception as bus_exc:
                    logger.debug("Failed publishing SYSTEM_MODE_RECONCILED: %s", bus_exc)

            return reconcile_result

    async def _run_cron_tick(self, now: Optional[datetime] = None) -> list[str]:
        """Evaluates every enabled 'cron' workflow against its mode-resolved 5-field cron_expression (zero-default)."""
        self._prune_terminal_runs()
        if now is None:
            now_dt = datetime.now(timezone.utc)
        elif now.tzinfo is not None:
            now_dt = now.astimezone(timezone.utc)
        else:
            now_dt = now.replace(tzinfo=timezone.utc)

        minute_key = (now_dt.year, now_dt.month, now_dt.day, now_dt.hour, now_dt.minute)
        triggered: list[str] = []

        from sdk.ipc.client import UdsClient
        mode_info: Optional[dict[str, Any]] = None
        db_client = UdsClient(self.db_socket_path, timeout=10.0)
        try:
            try:
                m_res = await db_client.call("query_one", {"query": "SELECT public.fn_resolve_active_mode() AS mode_info;", "params": []})
                raw_mi = (m_res.get("data") or {}).get("mode_info") if isinstance(m_res, dict) else None
                if isinstance(raw_mi, str):
                    raw_mi = json.loads(raw_mi)
                if isinstance(raw_mi, dict):
                    mode_info = raw_mi
            except Exception as mi_exc:
                logger.debug("fn_resolve_active_mode unavailable in cron tick: %s", mi_exc)

            res = await db_client.call("query", {
                "query": (
                    "SELECT node_id, class_path, owner_principal_id, tag, "
                    "cron_expression, active_mode, schedule_source "
                    "FROM public.fn_resolve_cron_workflows();"
                ),
                "params": [],
            })
            rows = res.get("data", []) if isinstance(res, dict) else []
        finally:
            await db_client.close()

        if isinstance(mode_info, dict) and mode_info.get("active_mode_class_path"):
            cur_mode_cp = str(mode_info["active_mode_class_path"])
            if self._last_reconciled_mode_cp is None:
                # Guardrail 2: silently seed initial mode without restarting already-running containers
                self._last_reconciled_mode_cp = cur_mode_cp
            elif cur_mode_cp != self._last_reconciled_mode_cp:
                prev_mode_cp = self._last_reconciled_mode_cp
                prev_slug = prev_mode_cp.split(".")[-1] if "." in prev_mode_cp else prev_mode_cp
                if self.bus is not None and hasattr(self.bus, "publish"):
                    try:
                        await self.bus.publish(
                            "portal:events:broadcast",
                            json.dumps({
                                "type": "SYSTEM_MODE_CHANGED",
                                "previous_mode": prev_slug,
                                "active_mode": mode_info.get("active_mode"),
                                "source": mode_info.get("source"),
                                "set_by": "system:cron_scheduler",
                            }),
                        )
                    except Exception:
                        pass
                self._schedule_mode_reconcile(prev_mode_cp, cur_mode_cp, trigger="cron_schedule")

        for row in rows:
            if not isinstance(row, dict):
                continue
            cron_tag = str(row.get("class_path") or row.get("tag") or "").strip()
            wf_key = str(row.get("node_id") or cron_tag or "").strip()
            if not cron_tag or not wf_key:
                continue

            cron_expr = str(row.get("cron_expression") or "").strip()
            if cron_expr.lower() == "paused":
                self._cron_warned_invalid.pop(wf_key, None)
                continue
            if not cron_expr:
                if self._cron_warned_invalid.get(wf_key) != "":
                    logger.warning(
                        "Skipping cron workflow '%s': empty cron_expression (zero-default policy)",
                        cron_tag,
                    )
                    self._cron_warned_invalid[wf_key] = ""
                continue

            try:
                matched = cron_matches(cron_expr, now_dt)
            except CronExpressionError as exc:
                if self._cron_warned_invalid.get(wf_key) != cron_expr:
                    logger.warning(
                        "Skipping cron workflow '%s': invalid cron_expression '%s' (%s)",
                        cron_tag,
                        cron_expr,
                        exc,
                    )
                    self._cron_warned_invalid[wf_key] = cron_expr
                continue

            self._cron_warned_invalid.pop(wf_key, None)
            if not matched:
                continue
            if self._cron_last_fired.get(wf_key) == minute_key:
                continue

            bg_pid = self._resolve_background_principal(cron_tag, str(row.get("owner_principal_id") or ""))
            if not bg_pid:
                logger.warning("Skipping cron workflow '%s': invalid personal namespace owner", cron_tag)
                continue
            active_mode = str(row.get("active_mode") or "default").strip() or "default"
            schedule_source = str(row.get("schedule_source") or "baseline").strip() or "baseline"
            self._cron_last_fired[wf_key] = minute_key
            logger.info(
                "Cron scheduler triggering '%s' (mode='%s', schedule='%s', source='%s', principal='%s')",
                cron_tag, active_mode, cron_expr, schedule_source, bg_pid,
            )
            try:
                await self.trigger_run(
                    tag_or_id=cron_tag,
                    context={
                        "trigger": "cron",
                        "cron_expression": cron_expr,
                        "active_mode": active_mode,
                        "schedule_source": schedule_source,
                        "scheduled_minute": now_dt.strftime("%Y-%m-%dT%H:%MZ"),
                        "timestamp": time.time(),
                    },
                    caller="workflow_cron_scheduler",
                    principal_id=bg_pid,
                    background=True,
                )
                triggered.append(cron_tag)
            except Exception as run_exc:
                logger.error("Cron trigger failed for workflow '%s': %s", cron_tag, run_exc)

        try:
            sched_triggered = await self._run_scheduled_tasks_tick()
            if sched_triggered:
                triggered.extend(sched_triggered)
        except Exception as sched_exc:
            logger.warning("Scheduled tasks tick error: %s", sched_exc)

        return triggered

    async def _run_scheduled_tasks_tick(self) -> list[str]:
        """Atomically claims due room scheduled tasks (mode-agnostic) and dispatches each in the background."""
        claim_sql = (
            "WITH due AS ("
            "    SELECT st.task_id"
            "    FROM public.scheduled_tasks st"
            "    WHERE st.status = 'active'"
            "      AND st.next_run_at IS NOT NULL"
            "      AND st.next_run_at <= clock_timestamp()"
            "    ORDER BY st.next_run_at ASC"
            "    LIMIT 25"
            "    FOR UPDATE SKIP LOCKED"
            ")"
            " UPDATE public.scheduled_tasks st"
            " SET next_run_at = NULL,"
            "     updated_at = clock_timestamp()"
            " FROM due"
            " WHERE st.task_id = due.task_id"
            " RETURNING st.task_id, st.artifact_id, st.room_id, st.owner_principal_id,"
            "           st.title, st.schedule_kind, st.run_at, st.cron_expression,"
            "           st.timezone, st.workflow_class_path, st.context_json,"
            "           st.status, st.run_count, st.max_runs;"
        )
        rows = await self._execute_database_query(claim_sql, [], action="execute_returning")
        if not rows:
            return []

        claimed_ids: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            task_id = str(row.get("task_id") or "").strip()
            if not task_id:
                continue
            claimed_ids.append(task_id)
            t = asyncio.create_task(self._execute_due_scheduled_task(row))
            self._bg_sched_tasks.add(t)
            t.add_done_callback(self._bg_sched_tasks.discard)
        return claimed_ids

    async def _publish_scheduled_artifact_event(self, room_id: str, artifact_id: str, task_id: str, status: str) -> None:
        if not room_id:
            return
        payload = {
            "type": "ARTIFACTS_UPDATED",
            "room_id": room_id,
            "artifact_id": artifact_id,
            "task_id": task_id,
            "status": status,
        }
        payload_str = json.dumps(payload, default=str)
        try:
            if self.bus is not None and hasattr(self.bus, "publish"):
                pub_fn = self.bus.publish
                if asyncio.iscoroutinefunction(pub_fn):
                    await pub_fn(f"room:{room_id}:stream", payload_str)
                else:
                    pub_fn(f"room:{room_id}:stream", payload_str)
            else:
                bus_sock = self._resolve_substrate_socket("bus")
                if os.path.exists(bus_sock):
                    client = UdsClient(bus_sock)
                    try:
                        await client.call("publish", {"channel": f"room:{room_id}:stream", "message": payload_str})
                    finally:
                        await client.close()
        except Exception as pub_exc:
            logger.warning("Scheduled artifact bus publish failed for '%s': %s", task_id, pub_exc)

    @staticmethod
    def _extract_state_room_id(state: Any) -> str:
        if not isinstance(state, dict):
            return ""
        ctx = state.get("context") if isinstance(state.get("context"), dict) else {}
        run_ctx = (ctx.get("run") or {}).get("context") if isinstance(ctx.get("run"), dict) else {}
        if not isinstance(run_ctx, dict):
            run_ctx = {}
        return str(ctx.get("room_id") or run_ctx.get("room_id") or "").strip()

    async def _post_approval_rejection_notice(
        self,
        *,
        room_id: str,
        action_label: str,
        approval_id: str,
        resolution_notes: str = "",
        approver_id: str = "",
    ) -> None:
        clean_room = str(room_id or "").strip()
        if not clean_room:
            return
        clean_action = str(action_label or "requested action").strip() or "requested action"
        clean_ticket = str(approval_id or "unknown").strip() or "unknown"
        clean_notes = str(resolution_notes or "").strip()
        notice = f"Action rejected by administrator ({clean_action}, ticket {clean_ticket})."
        if clean_notes:
            notice += f" Reason: {clean_notes}"
        meta = {
            "source": "approval_rejection",
            "approval_id": clean_ticket,
            "action": clean_action,
            "decision": "rejected",
            "approver_id": str(approver_id or "").strip() or None,
            "resolution_notes": clean_notes or None,
        }
        try:
            rows = await self._execute_database_query(
                "INSERT INTO public.messages (room_id, author_principal_id, role, content, metadata)"
                " VALUES ($1::text, 'system', 'system', $2::text, $3::jsonb)"
                " RETURNING message_id, created_at;",
                [clean_room, notice, json.dumps(meta)],
                action="execute_returning",
            )
            row = rows[0] if rows and isinstance(rows[0], dict) else {}
            msg_row = {
                "message_id": str(row.get("message_id") or ""),
                "room_id": clean_room,
                "author_principal_id": "system",
                "role": "system",
                "sender": "FlockV System",
                "content": notice,
                "metadata": meta,
                "created_at": row.get("created_at") or time.time(),
            }
            payload_str = json.dumps(
                {
                    "type": "ROOM_MESSAGE",
                    "room_id": clean_room,
                    **msg_row,
                    "message": msg_row,
                },
                default=str,
            )
            if self.bus is not None and hasattr(self.bus, "publish"):
                pub_fn = self.bus.publish
                if asyncio.iscoroutinefunction(pub_fn):
                    await pub_fn(f"room:{clean_room}:stream", payload_str)
                else:
                    pub_fn(f"room:{clean_room}:stream", payload_str)
            else:
                bus_sock = self._resolve_substrate_socket("bus")
                if os.path.exists(bus_sock):
                    client = UdsClient(bus_sock)
                    try:
                        await client.call("publish", {"channel": f"room:{clean_room}:stream", "message": payload_str})
                    finally:
                        await client.close()
        except Exception as notice_exc:
            logger.warning(
                "Failed posting approval rejection notice for '%s' in '%s': %s",
                clean_ticket,
                clean_room,
                notice_exc,
            )

    async def _post_scheduled_notice(
        self,
        room_id: str,
        task_id: str,
        title: str,
        final_status: str,
        err_msg: str = "",
        approval_id: str = "",
    ) -> None:
        if not room_id:
            return
        if final_status == "waiting_approval":
            notice = f"Scheduled task '{title}' is waiting for approval (approval_id={approval_id})."
        else:
            notice = f"Scheduled task '{title}' failed: {err_msg or 'Execution error'}."
        meta = {
            "scheduled_task_id": task_id,
            "scheduled_task_title": title,
            "status": final_status,
            "error": err_msg or None,
            "approval_id": approval_id or None,
        }
        try:
            rows = await self._execute_database_query(
                "INSERT INTO public.messages (room_id, author_principal_id, role, content, metadata)"
                " VALUES ($1::text, 'system', 'assistant', $2::text, $3::jsonb)"
                " RETURNING message_id, created_at;",
                [room_id, notice, json.dumps(meta)],
                action="execute_returning",
            )
            row = rows[0] if rows and isinstance(rows[0], dict) else {}
            payload = {
                "type": "ROOM_MESSAGE",
                "room_id": room_id,
                "data": {
                    "role": "assistant",
                    "sender": "Scheduler",
                    "content": notice,
                    "metadata": meta,
                    "created_at": row.get("created_at"),
                    "message_id": row.get("message_id") or "",
                    "author_principal_id": "system",
                },
            }
            payload_str = json.dumps(payload, default=str)
            if self.bus is not None and hasattr(self.bus, "publish"):
                pub_fn = self.bus.publish
                if asyncio.iscoroutinefunction(pub_fn):
                    await pub_fn(f"room:{room_id}:stream", payload_str)
                else:
                    pub_fn(f"room:{room_id}:stream", payload_str)
            else:
                bus_sock = self._resolve_substrate_socket("bus")
                if os.path.exists(bus_sock):
                    client = UdsClient(bus_sock)
                    try:
                        await client.call("publish", {"channel": f"room:{room_id}:stream", "message": payload_str})
                    finally:
                        await client.close()
        except Exception as notice_exc:
            logger.warning("Failed posting scheduled task notice for '%s' in '%s': %s", task_id, room_id, notice_exc)

    async def _execute_due_scheduled_task(self, task: dict[str, Any]) -> None:
        """Executes a single claimed scheduled task under owner_principal_id on surface http:scheduled_task."""
        task_id = str(task.get("task_id") or "").strip()
        artifact_id = str(task.get("artifact_id") or "").strip()
        room_id = str(task.get("room_id") or "").strip()
        owner_pid = str(task.get("owner_principal_id") or "").strip()
        title = str(task.get("title") or task_id).strip()
        sched_kind = str(task.get("schedule_kind") or "").strip()
        cron_expr = str(task.get("cron_expression") or "").strip()
        tz_name = str(task.get("timezone") or "UTC").strip()
        wf_cp = str(task.get("workflow_class_path") or "").strip()
        raw_ctx = task.get("context_json")
        if isinstance(raw_ctx, str):
            try:
                raw_ctx = json.loads(raw_ctx)
            except Exception:
                raw_ctx = {}
        ctx_dict = copy.deepcopy(raw_ctx) if isinstance(raw_ctx, dict) else {}

        run_id = ""
        final_status = "failed"
        err_msg = ""
        approval_id = ""
        forced_status = ""
        next_run_iso: Optional[str] = None

        try:
            # Fail closed if owner is disabled or no longer authorized in room.
            access_rows = await self._execute_database_query(
                "SELECT a.room_exists, a.can_create, a.is_banned"
                " FROM public.catalog_nodes i"
                " CROSS JOIN LATERAL public.fn_scheduled_task_room_access($1::text, i.node_id, COALESCE(i.data->>'role', '')) a"
                " WHERE i.kind IN ('user', 'persona')"
                "   AND i.enabled IS NOT FALSE"
                "   AND i.node_id = $2::text"
                " LIMIT 1;",
                [room_id, owner_pid],
                action="query",
            )
            acc = access_rows[0] if access_rows and isinstance(access_rows[0], dict) else None
            if not acc or not acc.get("room_exists") or acc.get("is_banned") or not acc.get("can_create"):
                final_status = "failed"
                forced_status = "paused"
                err_msg = "Owner no longer authorized in room"
            else:
                if wf_cp in ("room.reminder.post", "room.agent.prompt"):
                    ctx_dict["room_id"] = room_id
                else:
                    ctx_dict.setdefault("room_id", room_id)
                now_utc = datetime.now(timezone.utc)
                ctx_dict["scheduled_task_id"] = task_id
                ctx_dict["scheduled_task_title"] = title
                ctx_dict["scheduled_run_at"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
                ctx_dict["timezone"] = tz_name
                ctx_dict["trigger"] = "scheduled_task"

                res = await self.trigger_run(
                    tag_or_id=wf_cp,
                    context=ctx_dict,
                    caller="http:scheduled_task",
                    principal_id=owner_pid,
                    sync=True,
                    _from_scheduled_task=True,
                )
                if isinstance(res, dict):
                    run_id = str(res.get("run_id") or "")
                    final_status = str(res.get("status") or "completed")
                    approval_id = str(res.get("approval_id") or "")
                    if final_status == "failed":
                        err_val = res.get("error")
                        if not err_val and isinstance(res.get("output"), dict):
                            err_val = res["output"].get("error")
                        err_msg = str(err_val or "Workflow execution failed")
                else:
                    final_status = "completed"
        except asyncio.CancelledError:
            raise
        except Exception as run_exc:
            final_status = "failed"
            err_msg = str(run_exc)
            logger.warning("Scheduled task '%s' (%s) failed: %s", task_id, wf_cp, run_exc)

        if forced_status:
            pass
        elif sched_kind == "once":
            forced_status = "failed" if final_status == "failed" else "completed"
        elif sched_kind == "cron":
            try:
                nxt = next_cron_occurrence(cron_expr, tz_name, after=datetime.now(timezone.utc))
                if nxt is None:
                    forced_status = "failed"
                    if not err_msg:
                        err_msg = "No future cron occurrence found"
                else:
                    next_run_iso = nxt.astimezone(timezone.utc).isoformat()
            except CronExpressionError as cron_exc:
                forced_status = "failed"
                if not err_msg:
                    err_msg = str(cron_exc)

        finalize_sql = (
            "UPDATE public.scheduled_tasks"
            " SET run_count = run_count + 1,"
            "     last_run_at = clock_timestamp(),"
            "     last_run_id = NULLIF($2::text, ''),"
            "     last_status = $3::text,"
            "     last_error = NULLIF($4::text, ''),"
            "     status = CASE"
            "         WHEN status = 'paused' THEN 'paused'"
            "         WHEN $5::text IN ('completed', 'failed', 'paused') THEN $5::text"
            "         WHEN max_runs IS NOT NULL AND (run_count + 1) >= max_runs THEN 'completed'"
            "         WHEN schedule_kind = 'once' THEN 'completed'"
            "         ELSE status"
            "     END,"
            "     next_run_at = CASE"
            "         WHEN status = 'paused' THEN NULL"
            "         WHEN $5::text IN ('completed', 'failed', 'paused') THEN NULL"
            "         WHEN max_runs IS NOT NULL AND (run_count + 1) >= max_runs THEN NULL"
            "         WHEN schedule_kind = 'once' THEN NULL"
            "         ELSE NULLIF($6::text, '')::timestamptz"
            "     END,"
            "     updated_at = clock_timestamp()"
            " WHERE task_id = $1::text"
            " RETURNING task_id, artifact_id, room_id, status, public.fn_sync_scheduled_task_artifact(task_id) AS sync_res;"
        )
        try:
            fin_rows = await self._execute_database_query(
                finalize_sql,
                [task_id, run_id, final_status, err_msg, forced_status, next_run_iso or ""],
                action="execute_returning",
            )
            if fin_rows and isinstance(fin_rows[0], dict):
                final_row = fin_rows[0]
                await self._publish_scheduled_artifact_event(
                    room_id=str(final_row.get("room_id") or room_id),
                    artifact_id=str(final_row.get("artifact_id") or artifact_id),
                    task_id=task_id,
                    status=str(final_row.get("status") or final_status),
                )
        except Exception as fin_exc:
            logger.error("Failed finalizing scheduled task '%s': %s", task_id, fin_exc)

        # Q1 Option A: quiet success for non-chat workflows; brief notice on failure or HITL approval suspension.
        if final_status in ("failed", "waiting_approval") and err_msg != "Owner no longer authorized in room":
            await self._post_scheduled_notice(room_id, task_id, title, final_status, err_msg=err_msg, approval_id=approval_id)

    async def _cron_scheduler_loop(self) -> None:
        """Wall-clock-aligned loop enforcing 5-field cron_expression schedules for 'cron' workflows."""
        await asyncio.sleep(5.0)
        while self._running:
            try:
                await self._run_cron_tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Workflow cron scheduler loop error: %s", exc)

            try:
                now_after = datetime.now(timezone.utc)
                to_next_min = max(1.0, (60.0 - now_after.second - (now_after.microsecond / 1_000_000.0)) + 0.25)
                interval = float(getattr(self, "_cron_interval_sec", 60.0) or 60.0)
                sleep_sec = min(to_next_min, interval) if interval < 60.0 else to_next_min
                await asyncio.sleep(sleep_sec)
            except asyncio.CancelledError:
                break

    async def _idle_sweeper_loop(self) -> None:
        """Periodic idle sweeper for room episodic context capture.

        Scans room:*:turn_count every 5.0 seconds.
        If turn_count > 0 and (current_epoch - last_active_ts) >= idle_threshold (default 120s):
          - resets turn_count to 0
          - triggers room.context.sift with {"room_id": room_id, "window_size": 10}
        """
        await asyncio.sleep(5.0)
        while self._running:
            try:
                if self.state is not None and hasattr(self.state, "keys"):
                    keys = await self.state.keys("room:*:turn_count")
                    if keys:
                        now = time.time()
                        idle_threshold = float(os.environ.get("FLOCK_SIFT_IDLE_SECONDS", "120.0"))
                        for key in keys:
                            try:
                                parts = key.split(":")
                                if len(parts) < 3:
                                    continue
                                room_id = ":".join(parts[1:-1])

                                raw_count = await self.state.get(key)
                                turn_count = int(raw_count) if raw_count else 0
                                if turn_count <= 0:
                                    continue

                                raw_ts = await self.state.get(f"room:{room_id}:last_active_ts")
                                last_active_ts = float(raw_ts) if raw_ts else 0.0

                                if (now - last_active_ts) >= idle_threshold:
                                    logger.info(
                                        "Idle sweeper triggered room.context.sift for room '%s' (idle %.1fs, turn_count %d)",
                                        room_id, now - last_active_ts, turn_count,
                                    )
                                    await self.state.set(key, "0")
                                    await self.trigger_run(
                                        tag_or_id="room.context.sift",
                                        context={"room_id": room_id, "window_size": 10},
                                        caller="uds:idle_sweeper",
                                        principal_id="system",
                                        background=True,
                                    )
                            except Exception as item_err:
                                logger.warning("Error processing key %s in idle sweeper: %s", key, item_err)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Workflow idle sweeper loop error: %s", exc)

            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                break

    async def _run_boot_workflows(self) -> None:
        """Executes enabled workflows exposing the 'boot' surface once core sockets and EKV caches are online."""
        try:
            db_sock = self._resolve_substrate_socket("database")
            hyp_sock = self._resolve_substrate_socket("hypervisor")
            id_sock = self._resolve_substrate_socket("identity")
            if self.db is None:
                deadline = time.monotonic() + 20.0
                while self._running and time.monotonic() < deadline:
                    if os.path.exists(db_sock) and os.path.exists(hyp_sock):
                        break
                    await asyncio.sleep(0.5)

                if not self._running or not os.path.exists(db_sock):
                    logger.debug("Skipping boot workflows: database socket unavailable at %s", db_sock)
                    return

                # Bounded wait for identity.sock so identity hydrators do not race Tier 2 startup
                id_deadline = time.monotonic() + 10.0
                while self._running and not os.path.exists(id_sock) and time.monotonic() < id_deadline:
                    await asyncio.sleep(0.25)

            raw_offset = os.environ.get("FLOCK_PORT_OFFSET")
            port_offset_val: Optional[int] = None
            if raw_offset is None or not str(raw_offset).strip().isdigit():
                logger.error(
                    "FLOCK_PORT_OFFSET environment variable is missing or non-numeric (%r); "
                    "cannot sync instance port_offset (fail-closed).",
                    raw_offset,
                )
            else:
                port_offset_val = int(str(raw_offset).strip())

            boot_query = (
                "SELECT class_path, owner_principal_id, data->>'tag' AS tag, "
                "CASE WHEN pg_input_is_valid(COALESCE(data->>'boot_priority', ''), 'integer') "
                "THEN (data->>'boot_priority')::int ELSE NULL END AS boot_priority "
                "FROM catalog_nodes "
                "WHERE kind = 'workflow' AND enabled IS TRUE "
                "AND 'boot' = ANY(allowed_surfaces) "
                "ORDER BY "
                "CASE WHEN pg_input_is_valid(COALESCE(data->>'boot_priority', ''), 'integer') "
                "THEN (data->>'boot_priority')::int ELSE NULL END ASC NULLS LAST, "
                "class_path ASC;"
            )
            port_sync_sql = (
                "UPDATE public.catalog_nodes "
                "SET data = jsonb_set(COALESCE(data, '{}'::jsonb), '{port_offset}', to_jsonb($1::int), true) "
                "WHERE kind = 'instance';"
            )

            offset_synced = port_offset_val is None
            rows: list[dict[str, Any]] = []
            if self.db is not None and hasattr(self.db, "query"):
                if not offset_synced and port_offset_val is not None and hasattr(self.db, "execute"):
                    try:
                        await self.db.execute(port_sync_sql, [port_offset_val])
                        offset_synced = True
                    except Exception as exc:
                        logger.debug("Direct db port_offset sync warning: %s", exc)
                res_rows = await self.db.query(boot_query, [])
                if isinstance(res_rows, list):
                    rows = [r for r in res_rows if isinstance(r, dict)]
            else:
                for attempt in range(5):
                    if not self._running:
                        return
                    client = UdsClient(db_sock, timeout=5.0)
                    try:
                        if not offset_synced and port_offset_val is not None:
                            sync_res = await client.call(
                                "execute",
                                {"query": port_sync_sql, "params": [port_offset_val]},
                            )
                            if isinstance(sync_res, dict) and sync_res.get("status") != "error":
                                offset_synced = True
                                logger.info(
                                    "Synced instance port_offset=%d from FLOCK_PORT_OFFSET onto kind='instance'.",
                                    port_offset_val,
                                )
                        res = await client.call(
                            "query",
                            {"query": boot_query, "params": []},
                        )
                        if isinstance(res, dict) and res.get("status") != "error":
                            data = res.get("data", [])
                            if isinstance(data, list):
                                rows = data
                            break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.debug("Boot workflow query attempt %d failed: %s", attempt + 1, exc)
                    finally:
                        await client.close()
                    await asyncio.sleep(1.0)

            # Warm EKV gateway ACLs and inbound http:endpoints:* before any boot workflow launches gateways
            try:
                await self._ensure_ingress_drop_acl()
            except Exception as acl_exc:
                logger.warning("Pre-boot EKV ACL provisioning warning: %s", acl_exc)
            try:
                await self._sync_http_endpoints()
            except Exception as ep_exc:
                logger.warning("Pre-boot _sync_http_endpoints warning: %s", ep_exc)
            try:
                await self._sync_pack_assets()
            except Exception as pa_exc:
                logger.warning("Pre-boot _sync_pack_assets warning: %s", pa_exc)

            for row in rows:
                if not self._running:
                    return
                if not isinstance(row, dict):
                    continue
                wf_target = row.get("class_path") or row.get("tag")
                if not wf_target:
                    continue
                bg_pid = self._resolve_background_principal(str(wf_target), str(row.get("owner_principal_id") or ""))
                if not bg_pid:
                    logger.warning("Skipping boot workflow '%s': invalid personal namespace owner", wf_target)
                    continue
                prio = row.get("boot_priority")
                is_prioritized = prio is not None
                boot_ctx: dict[str, Any] = {"trigger": "boot", "timestamp": time.time()}
                if str(wf_target) == "http.caddy.launch":
                    env_acme = os.environ.get("FLOCK_CADDY_ACME_EMAIL", "").strip()
                    if env_acme:
                        boot_ctx["acme_email"] = env_acme
                try:
                    if is_prioritized:
                        res = await asyncio.wait_for(
                            self.trigger_run(
                                tag_or_id=str(wf_target),
                                context=boot_ctx,
                                caller="boot",
                                principal_id=bg_pid,
                                sync=True,
                            ),
                            timeout=20.0,
                        )
                    else:
                        res = await self.trigger_run(
                            tag_or_id=str(wf_target),
                            context=boot_ctx,
                            caller="boot",
                            principal_id=bg_pid,
                            background=True,
                        )
                    logger.info(
                        "Triggered boot workflow '%s' (priority=%s) -> %s",
                        wf_target,
                        prio,
                        res.get("run_id") if isinstance(res, dict) else res,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Failed triggering boot workflow '%s': %s", wf_target, exc)

            if self._running:
                self._post_boot_resync_task = asyncio.create_task(self._schedule_manifest_resync(delay_sec=6.0))
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.error("Boot workflow runner aborted unexpectedly: %s", exc, exc_info=True)

    async def close(self) -> None:
        """Releases local resources and terminates all background tasks."""
        self._running = False
        for task in (
            getattr(self, "_boot_task", None),
            getattr(self, "_post_boot_resync_task", None),
            getattr(self, "_cron_task", None),
            getattr(self, "_event_task", None),
            getattr(self, "_idle_sweep_task", None),
            *list(getattr(self, "_bg_mode_tasks", ()) or ()),
            *list(getattr(self, "_bg_sched_tasks", ()) or ()),
        ):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self.db is not None and hasattr(self.db, "close"):
            if asyncio.iscoroutinefunction(self.db.close):
                await self.db.close()
            else:
                self.db.close()
        if self.bus is not None and hasattr(self.bus, "close"):
            if asyncio.iscoroutinefunction(self.bus.close):
                await self.bus.close()
            else:
                self.bus.close()
        if self.state is not None and hasattr(self.state, "close"):
            if asyncio.iscoroutinefunction(self.state.close):
                await self.state.close()
            else:
                self.state.close()
