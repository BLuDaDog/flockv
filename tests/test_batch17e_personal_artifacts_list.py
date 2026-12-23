# SPDX-License-Identifier: Apache-2.0
"""Batch 17E (v0.15.9) — Regression tests for room.artifact.list personal artifacts."""

from __future__ import annotations

import json
import os
import socket
from typing import Any

from substrate.workflow.drivers import workflow_graph

FLOCK_IPC_DIR = os.environ.get("FLOCK_IPC_DIR", "/tmp/flockvsbx_ipc")
WORKFLOW_SOCK = os.path.join(FLOCK_IPC_DIR, "workflow.sock")
DATABASE_SOCK = os.path.join(FLOCK_IPC_DIR, "database.sock")

QUERY_STEPS = (
    "query_personal_artifacts",
    "query_personal_quota",
    "query_room_artifacts",
    "query_owned_macros",
    "query_class_catalog",
    "query_artifact_types",
    "query_entities",
)


def _uds_call(sock_path: str, action: str, params: dict[str, Any]) -> dict[str, Any]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(30.0)
    s.connect(sock_path)
    try:
        s.sendall(json.dumps({"action": action, "params": params}).encode("utf-8") + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    finally:
        s.close()
    raw = buf.decode("utf-8", errors="replace").splitlines()[0]
    parsed = json.loads(raw)
    if parsed.get("error"):
        raise RuntimeError(f"UDS error: {parsed['error']}")
    return parsed.get("result", parsed)


def _db_query(sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    res = _uds_call(DATABASE_SOCK, "query", {"query": sql, "params": params or []})
    return res.get("data") or res.get("rows") or []


def _trigger_live(
    tag_or_id: str,
    context: dict[str, Any],
    principal_id: str,
    caller: str = "edge",
) -> dict[str, Any]:
    res = _uds_call(
        WORKFLOW_SOCK,
        "trigger_run",
        {
            "tag_or_id": tag_or_id,
            "context": context,
            "caller": caller,
            "principal_id": principal_id,
            "sync": True,
        },
    )
    data = res.get("data", res)
    if isinstance(data, dict) and data.get("status") == "failed":
        raise RuntimeError(f"Workflow {tag_or_id} failed: {data.get('error')}")
    return data


def test_room_artifact_list_graph_wiring() -> None:
    rows = _db_query(
        "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text LIMIT 1;",
        ["room.artifact.list"],
    )
    assert len(rows) == 1, "room.artifact.list workflow missing from catalog_nodes"
    wf_data = rows[0]["data"]
    if isinstance(wf_data, str):
        wf_data = json.loads(wf_data)
    steps = wf_data["steps"]
    assert all("depends_on" in s for s in steps), "Every room.artifact.list step must declare explicit depends_on"

    graph = workflow_graph.compile_graph(steps)
    for sid in ("query_personal_artifacts", "query_personal_quota", *QUERY_STEPS):
        srcs = [e.src for e in graph.incoming[sid]]
        assert srcs == ["read_room_manifest"], f"{sid} must depend solely on read_room_manifest, got {srcs}"
        assert "deny_room_list" not in srcs

    # Authorized path: guard_room_list_access selects read_room_manifest
    st_ok = workflow_graph.init_state(graph)
    st_ok["nodes"]["check_room_list_access"] = workflow_graph.COMPLETED
    workflow_graph.advance(graph, st_ok, "check_room_list_access")
    st_ok["nodes"]["guard_room_list_access"] = workflow_graph.COMPLETED
    st_ok["selected"]["guard_room_list_access"] = ["read_room_manifest"]
    workflow_graph.advance(graph, st_ok, "guard_room_list_access")
    assert st_ok["nodes"]["deny_room_list"] == workflow_graph.SKIPPED
    assert st_ok["nodes"]["read_room_manifest"] == workflow_graph.READY
    st_ok["nodes"]["read_room_manifest"] = workflow_graph.COMPLETED
    workflow_graph.advance(graph, st_ok, "read_room_manifest")
    for sid in QUERY_STEPS:
        assert st_ok["nodes"][sid] == workflow_graph.READY, f"{sid} must be READY on authorized path"

    # Denied path: guard_room_list_access selects deny_room_list
    st_deny = workflow_graph.init_state(graph)
    st_deny["nodes"]["check_room_list_access"] = workflow_graph.COMPLETED
    workflow_graph.advance(graph, st_deny, "check_room_list_access")
    st_deny["nodes"]["guard_room_list_access"] = workflow_graph.COMPLETED
    st_deny["selected"]["guard_room_list_access"] = ["deny_room_list"]
    workflow_graph.advance(graph, st_deny, "guard_room_list_access")
    assert st_deny["nodes"]["deny_room_list"] == workflow_graph.READY
    assert st_deny["nodes"]["read_room_manifest"] == workflow_graph.SKIPPED
    for sid in QUERY_STEPS:
        assert st_deny["nodes"][sid] == workflow_graph.SKIPPED, f"{sid} must be SKIPPED on denied path"
    assert st_deny["nodes"]["format_artifacts"] == workflow_graph.SKIPPED


def test_personal_artifact_save_and_list_roundtrip_live() -> None:
    principal_id = "principal_operator"
    probe_name = "probe_v0159_personal.flock.json"
    probe_content = '{"probe":"v0.15.9","ok":true}'
    artifact_id = ""
    try:
        save_res = _trigger_live(
            "room.artifact.save",
            {
                "artifact_id": "",
                "owner_type": "principal",
                "owner_id": principal_id,
                "class_path": "system.package.domain",
                "name": probe_name,
                "artifact_kind": "document",
                "mime_type": "application/json",
                "storage_uri": "inline://probe",
                "content": probe_content,
                "tags": "probe,v0159",
                "description": "Batch 17E personal artifact list regression probe",
            },
            principal_id=principal_id,
            caller="edge",
        )
        saved_art = save_res["output"]["result"]["artifact"]
        artifact_id = saved_art["artifact_id"]
        saved_size = int(saved_art["size_bytes"])
        assert artifact_id, f"Expected artifact_id from save response: {save_res}"
        assert saved_size > 0, f"Expected positive size_bytes from save response: {saved_art}"

        for ctx in ({"room_id": ""}, {}):
            list_res = _trigger_live(
                "room.artifact.list",
                ctx,
                principal_id=principal_id,
                caller="edge",
            )
            result = list_res["output"]["result"]
            assert result["principal_id"] == principal_id
            personal = result["personal_artifacts"]
            assert isinstance(personal, list), f"personal_artifacts must be a list, got {type(personal)}"
            matches = [a for a in personal if a.get("artifact_id") == artifact_id]
            assert len(matches) == 1, f"Saved probe {artifact_id} missing from personal_artifacts for ctx={ctx}"
            hit = matches[0]
            assert hit["name"] == probe_name
            assert hit["owner_type"] == "principal"
            assert hit["owner_id"] == principal_id
            assert int(hit["size_bytes"]) == saved_size

            quota = result["personal_quota"]
            assert isinstance(quota, dict), f"personal_quota must be a dict, got {type(quota)}"
            assert int(quota["used_bytes"]) >= saved_size
            assert int(quota["quota_bytes"]) > 0
    finally:
        if artifact_id:
            _trigger_live(
                "room.artifact.delete",
                {"artifact_id": artifact_id},
                principal_id=principal_id,
                caller="edge",
            )
            after = _trigger_live(
                "room.artifact.list",
                {"room_id": ""},
                principal_id=principal_id,
                caller="edge",
            )["output"]["result"]["personal_artifacts"]
            assert all(a.get("artifact_id") != artifact_id for a in (after or [])), (
                f"Probe artifact {artifact_id} was not deleted cleanly"
            )
