#!/usr/bin/env python3
"""Track 3 (#95 Agentic Artifact Skills & Multi-Step Research Compilation) integration tests."""

from __future__ import annotations

import ast
import asyncio
import json
import re
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from sdk.exceptions import CapabilityDeniedException, FlockError, InvalidParamsError
from sdk.ipc.client import UdsClient
from substrate.workflow.drivers.dag_engine_driver import (
    DagEngineDriver,
    _strip_sql_literals_and_comments,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _unwrap_wf(res: dict) -> dict:
    data = res.get("data") if isinstance(res, dict) else {}
    if isinstance(data, dict) and data.get("declarative_output") is not None:
        return data["declarative_output"]
    out = data.get("output") if isinstance(data, dict) else {}
    if isinstance(out, dict):
        if out.get("declarative_output") is not None:
            return out["declarative_output"]
        if "result" in out and out["result"] is not None:
            return out["result"]
    return out if isinstance(out, dict) else {}


async def _load_role_caps(db: UdsClient) -> dict[str, list[str]]:
    roles: dict[str, list[str]] = {}
    for rn in ("guest", "member", "admin", "agent"):
        row = await db.call(
            "query_one",
            {
                "query": "SELECT data FROM public.catalog_nodes WHERE class_path = $1::text;",
                "params": [f"identity.role.{rn}"],
            },
        )
        d = row["data"]["data"]
        if isinstance(d, str):
            d = json.loads(d)
        roles[rn] = list(d.get("capabilities") or [])
    return roles


async def _insert_temp_room(
    db: UdsClient,
    room_id: str,
    title: str,
    room_type: str,
    owner_principal_id: str,
    metadata: dict | None = None,
    invited: list[str] | None = None,
) -> None:
    cp = f"room.{room_type}.{room_id}"
    parent_cp = f"room.{room_type}"
    ts = float(time.time())
    data_obj = {
        "name": title,
        "type": room_type,
        "invited": invited or [],
        "metadata": metadata or {},
        "default_persona_id": "ident_robin",
    }
    await db.call(
        "execute",
        {
            "query": """
            INSERT INTO public.catalog_nodes (
                class_path, parent_class_path, node_id, kind, domain, tier,
                title, description, owner_principal_id, version_num, enabled,
                is_locked, allowed_surfaces, input_schema, output_schema, data,
                created_at, updated_at
            ) VALUES (
                $1::text, $2::text, $3::text, 'room', 'room', 'user',
                $4::text, 'Temp Track 3 test room', $5::text, 1, true,
                false, ARRAY[]::text[], '{}'::jsonb, '{}'::jsonb, $6::jsonb,
                $7::double precision, $7::double precision
            )
            ON CONFLICT (class_path) DO UPDATE SET
                title = EXCLUDED.title,
                owner_principal_id = EXCLUDED.owner_principal_id,
                data = EXCLUDED.data,
                updated_at = EXCLUDED.updated_at;
            """,
            "params": [cp, parent_cp, room_id, title, owner_principal_id, json.dumps(data_obj), ts],
        },
    )


async def _cleanup_rooms(db: UdsClient, room_ids: list[str]) -> None:
    if not room_ids:
        return
    room_cps = []
    for rid in room_ids:
        room_cps.extend([f"room.public.{rid}", f"room.private.{rid}", f"room.sanctuary.{rid}"])
    await db.call(
        "execute",
        {"query": "DELETE FROM public.artifacts WHERE owner_type = 'room' AND owner_id = ANY($1::text[]);", "params": [room_ids]},
    )
    await db.call(
        "execute",
        {"query": "DELETE FROM public.catalog_edges WHERE source_class_path = ANY($1::text[]);", "params": [room_cps]},
    )
    await db.call(
        "execute",
        {
            "query": "DELETE FROM public.catalog_nodes WHERE kind = 'entity' AND data->>'entity_type' = 'room_skill' AND data->>'room_id' = ANY($1::text[]);",
            "params": [room_ids],
        },
    )
    await db.call(
        "execute",
        {"query": "DELETE FROM public.messages WHERE room_id = ANY($1::text[]);", "params": [room_ids]},
    )
    await db.call(
        "execute",
        {"query": "DELETE FROM public.catalog_nodes WHERE node_id = ANY($1::text[]);", "params": [room_ids]},
    )


def test_t3_1_create_auto_skills_and_contract():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        owner_id = f"ident_t3_own_{tag}"
        invited_id = f"ident_t3_inv_{tag}"
        owner_p = {"principal_id": owner_id, "role_id": "member", "display_name": "Owner", "capabilities": roles["member"]}
        invited_p = {"principal_id": invited_id, "role_id": "member", "display_name": "Invited", "capabilities": roles["member"]}
        admin_p = {"principal_id": "principal_operator", "role_id": "admin", "display_name": "Admin", "capabilities": roles["admin"]}

        room_sanctuary = f"room_t3_sanc_{tag}"
        room_pub = f"room_t3_pub_{tag}"
        room_priv = f"room_t3_priv_{tag}"
        await _insert_temp_room(db, room_sanctuary, f"T3 Sanctuary {tag}", "sanctuary", owner_id)
        await _insert_temp_room(db, room_pub, f"T3 Public {tag}", "public", owner_id)
        await _insert_temp_room(db, room_priv, f"T3 Private {tag}", "private", owner_id, invited=[owner_id, invited_id])

        try:
            # 1. Create system.table WITHOUT passing 'content' (Guard #1), checking exact column order & auto skill attach
            ordered_headers = ["LongColumnName", "A", "Source URL"]
            res_tbl = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_pub,
                            "name": "research_matrix.table",
                            "class_path": "system.table",
                            "description": "Ordered comparison spreadsheet",
                            "headers": ordered_headers,
                            "rows": [
                                {"Source URL": "https://example.org/a", "A": "high", "LongColumnName": "Alpha"},
                                ["Beta", "med", "https://example.org/b"],
                            ],
                        },
                    },
                )
            )
            assert res_tbl["ok"] is True
            art_tbl_id = res_tbl["artifact_id"]
            assert res_tbl["class_path"] == "system.table"
            assert res_tbl["mime_type"] == "application/json"
            assert res_tbl["row_count"] == 2
            assert "skill_artifact_spreadsheet" in res_tbl["attached_skills"]

            # Verify room_skill chip and attaches_skill edge created
            chip_tbl = await db.call(
                "query_one",
                {"query": "SELECT node_id, enabled FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [f"room_skill:{room_pub}:skill_artifact_spreadsheet"]},
            )
            assert chip_tbl["data"] and chip_tbl["data"]["enabled"] is True
            edge_tbl = await db.call(
                "query_one",
                {
                    "query": "SELECT rel_type, target_class_path FROM public.catalog_edges WHERE source_class_path = $1::text AND target_class_path = 'cognition.skill.skill_artifact_spreadsheet';",
                    "params": [f"room.public.{room_pub}"],
                },
            )
            assert edge_tbl["data"] is not None

            # Verify stored JSON key order in database (must match ordered_headers verbatim)
            stored_tbl = await db.call(
                "query_one",
                {"query": "SELECT metadata->>'content' AS raw_txt FROM public.artifacts WHERE artifact_id = $1::text;", "params": [art_tbl_id]},
            )
            raw_txt = stored_tbl["data"]["raw_txt"]
            if not isinstance(raw_txt, str):
                raw_txt = json.dumps(raw_txt)
            parsed_raw = json.loads(raw_txt)
            assert list(parsed_raw[0].keys()) == ordered_headers, f"Column order scrambled: {list(parsed_raw[0].keys())}"
            assert parsed_raw[1] == {"LongColumnName": "Beta", "A": "med", "Source URL": "https://example.org/b"}

            # 2. Empty table (rows: []) preserves headers
            res_empty_tbl = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_pub,
                            "name": "empty_headers.table",
                            "class_path": "system.table",
                            "description": "Empty header-only spreadsheet",
                            "headers": ordered_headers,
                            "rows": [],
                        },
                    },
                )
            )
            assert res_empty_tbl["ok"] is True and res_empty_tbl["row_count"] == 0
            read_empty = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.read",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {"room_id": room_pub, "artifact_id": res_empty_tbl["artifact_id"], "offset": 0, "limit": 10},
                    },
                )
            )
            assert read_empty["headers"] == ordered_headers and read_empty["rows"] == [] and read_empty["total_rows"] == 0

            # 3. Create system.document WITHOUT passing headers/rows + intersected member+agent persona call (Guard #2)
            res_doc_sanc = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_sanctuary,
                            "persona_id": "ident_robin",
                            "name": "research_report.md",
                            "class_path": "system.document",
                            "description": "Multi-step compiled report",
                            "content": "# Executive Summary\n\nInitial findings [1](https://example.org).\n",
                        },
                    },
                )
            )
            assert res_doc_sanc["ok"] is True
            assert res_doc_sanc["class_path"] == "system.document"
            assert res_doc_sanc["mime_type"] == "text/markdown"
            assert "skill_artifact_document" in res_doc_sanc["attached_skills"]

            # Intersected member+agent persona call in invited Private room succeeds too
            res_doc_priv = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": invited_p,
                        "context": {
                            "room_id": room_priv,
                            "persona_id": "ident_robin",
                            "name": "priv_notes.md",
                            "class_path": "system.document",
                            "description": "Private invited doc",
                            "content": "# Private Report\n\nAuthorized invited participant note.",
                        },
                    },
                )
            )
            assert res_doc_priv["ok"] is True

            # 4. Deleting only document in sanctuary cleanly removes attached skill chip + edge
            await wf.call(
                "trigger_run",
                {"workflow_id": "room.artifact.delete", "caller": "edge:test", "principal": owner_p, "context": {"artifact_id": res_doc_sanc["artifact_id"]}},
            )
            chip_doc_after = await db.call(
                "query_one",
                {"query": "SELECT node_id FROM public.catalog_nodes WHERE node_id = $1::text;", "params": [f"room_skill:{room_sanctuary}:skill_artifact_document"]},
            )
            assert chip_doc_after["data"] is None

            # 5. Invalid contracts reject with [1004]
            bad_cases = [
                # system.table missing headers
                {"room_id": room_pub, "name": "bad1.table", "class_path": "system.table", "description": "bad", "rows": []},
                # system.table missing rows
                {"room_id": room_pub, "name": "bad2.table", "class_path": "system.table", "description": "bad", "headers": ["A"]},
                # duplicate headers
                {"room_id": room_pub, "name": "bad3.table", "class_path": "system.table", "description": "bad", "headers": ["A", "A"], "rows": []},
                # row keys disjoint from headers
                {"room_id": room_pub, "name": "bad4.table", "class_path": "system.table", "description": "bad", "headers": ["A"], "rows": [{"WrongKey": "1"}]},
                # system.document missing content
                {"room_id": room_pub, "name": "bad5.md", "class_path": "system.document", "description": "bad"},
                # unsupported class_path
                {"room_id": room_pub, "name": "bad6.txt", "class_path": "system.image", "description": "bad", "content": "abc"},
                # empty description
                {"room_id": room_pub, "name": "bad7.md", "class_path": "system.document", "description": "", "content": "hello"},
            ]
            for bad_ctx in bad_cases:
                with pytest.raises((InvalidParamsError, FlockError)) as exc_bad:
                    await wf.call(
                        "trigger_run",
                        {"workflow_id": "room.artifact.create", "caller": "edge:test", "principal": admin_p, "context": bad_ctx},
                    )
                assert "1004" in str(exc_bad.value), f"Expected [1004] for {bad_ctx}, got {exc_bad.value}"
        finally:
            await _cleanup_rooms(db, [room_sanctuary, room_pub, room_priv])
            await wf.close()
            await db.close()

    asyncio.run(_run())


def test_t3_2_bounded_read_idor_and_acl():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        owner_id = f"ident_t3_ro_{tag}"
        outsider_id = f"ident_t3_out_{tag}"
        banned_id = f"ident_t3_ban_{tag}"
        muted_id = f"ident_t3_mut_{tag}"
        guest_id = f"ident_t3_gst_{tag}"

        owner_p = {"principal_id": owner_id, "role_id": "member", "display_name": "Owner", "capabilities": roles["member"]}
        outsider_p = {"principal_id": outsider_id, "role_id": "member", "display_name": "Outsider", "capabilities": roles["member"]}
        banned_p = {"principal_id": banned_id, "role_id": "member", "display_name": "Banned", "capabilities": roles["member"]}
        muted_p = {"principal_id": muted_id, "role_id": "member", "display_name": "Muted", "capabilities": roles["member"]}
        guest_p = {"principal_id": guest_id, "role_id": "guest", "display_name": "Guest", "capabilities": roles["guest"]}
        admin_p = {"principal_id": "principal_operator", "role_id": "admin", "display_name": "Admin", "capabilities": roles["admin"]}

        room_a = f"room_t3_ra_{tag}"
        room_b_priv = f"room_t3_rb_{tag}"
        await _insert_temp_room(db, room_a, f"T3 Room A {tag}", "public", owner_id, metadata={"banned": [banned_id], "muted": [muted_id]})
        await _insert_temp_room(db, room_b_priv, f"T3 Priv B {tag}", "private", owner_id, invited=[owner_id])

        try:
            # Verify room.artifact.get and room.artifact.delete are NOT ai_invokable
            inv_chk = await db.call(
                "query",
                {
                    "query": "SELECT class_path, COALESCE((data->>'ai_invokable')::boolean, false) AS ai FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);",
                    "params": [["room.artifact.get", "room.artifact.delete", "room.artifact.read", "room.artifact.create", "room.artifact.table_update", "room.artifact.doc_update"]],
                },
            )
            ai_map = {r["class_path"]: r["ai"] for r in inv_chk["data"]}
            assert ai_map["room.artifact.get"] is False
            assert ai_map["room.artifact.delete"] is False
            for cp in ("room.artifact.read", "room.artifact.create", "room.artifact.table_update", "room.artifact.doc_update"):
                assert ai_map[cp] is True

            # Seed 105-row spreadsheet & 6000-char doc
            big_rows = [{"Idx": str(i), "Val": f"row_{i}"} for i in range(105)]
            tbl_res = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_a,
                            "name": "big_105.table",
                            "class_path": "system.table",
                            "description": "105 rows pagination test",
                            "headers": ["Idx", "Val"],
                            "rows": big_rows,
                        },
                    },
                )
            )
            tbl_id = tbl_res["artifact_id"]

            big_doc = "# Main Report\n\n## Methodology\n\n" + ("A" * 5800) + "\n\n### Appendix\nTail"
            doc_res = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_b_priv,
                            "name": "big_6k.md",
                            "class_path": "system.document",
                            "description": "6k doc pagination test",
                            "content": big_doc,
                        },
                    },
                )
            )
            doc_id = doc_res["artifact_id"]

            # Bounded table slice (limit=150 clamps to 100)
            slice1 = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_a, "artifact_id": tbl_id, "offset": 0, "limit": 150}},
                )
            )
            assert slice1["total_rows"] == 105 and slice1["limit"] == 100 and len(slice1["rows"]) == 100 and slice1["has_more"] is True
            slice2 = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_a, "artifact_id": tbl_id, "offset": 100, "limit": 10}},
                )
            )
            assert len(slice2["rows"]) == 5 and slice2["rows"][0]["Idx"] == "100" and slice2["has_more"] is False

            # Bounded doc slice (limit=5000 clamps to 2500)
            dslice = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_b_priv, "artifact_id": doc_id, "offset": 0, "limit": 5000}},
                )
            )
            assert dslice["limit"] == 2500 and len(dslice["content_slice"]) == 2500 and dslice["has_more"] is True
            assert dslice["total_chars"] == len(big_doc)
            assert dslice["headings"] == ["# Main Report", "## Methodology", "### Appendix"]

            # Cross-room IDOR rejected even for admin/owner [1003]
            with pytest.raises((CapabilityDeniedException, FlockError)) as exc_idor:
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": admin_p, "context": {"room_id": room_a, "artifact_id": doc_id, "offset": 0, "limit": 100}},
                )
            assert "1003" in str(exc_idor.value)

            # Uninvited member rejected from reading or writing private room [1003]
            for wf_id, ctx in (
                ("room.artifact.read", {"room_id": room_b_priv, "artifact_id": doc_id, "offset": 0, "limit": 100}),
                ("room.artifact.doc_update", {"room_id": room_b_priv, "artifact_id": doc_id, "operation": "append_section", "content": "hack"}),
                ("room.artifact.create", {"room_id": room_b_priv, "name": "x.md", "class_path": "system.document", "description": "x", "content": "hi"}),
            ):
                with pytest.raises((CapabilityDeniedException, FlockError)) as exc_out:
                    await wf.call("trigger_run", {"workflow_id": wf_id, "caller": "edge:test", "principal": outsider_p, "context": ctx})
                assert "1003" in str(exc_out.value)

            # Banned member rejected on read & write; Muted member rejected on write
            with pytest.raises((CapabilityDeniedException, FlockError)) as exc_ban_r:
                await wf.call("trigger_run", {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": banned_p, "context": {"room_id": room_a, "artifact_id": tbl_id, "offset": 0, "limit": 10}})
            assert "1003" in str(exc_ban_r.value)
            for p_bad in (banned_p, muted_p, guest_p):
                with pytest.raises((CapabilityDeniedException, FlockError)) as exc_w:
                    await wf.call(
                        "trigger_run",
                        {"workflow_id": "room.artifact.table_update", "caller": "edge:test", "principal": p_bad, "context": {"room_id": room_a, "artifact_id": tbl_id, "operation": "append_rows", "payload": {"rows": [{"Idx": "999", "Val": "x"}]}}},
                    )
                assert any(code in str(exc_w.value) for code in ("1003", "2000"))

            # Invalid read offset/limit rejected cleanly with [1004] (no 500 cast errors)
            for bad_read in (
                {"room_id": room_a, "artifact_id": tbl_id, "offset": -1, "limit": 10},
                {"room_id": room_a, "artifact_id": tbl_id, "offset": "abc", "limit": 10},
                {"room_id": room_a, "artifact_id": tbl_id, "offset": 0, "limit": 0},
                {"room_id": room_a, "artifact_id": tbl_id, "offset": 0, "limit": "1.5"},
            ):
                with pytest.raises((InvalidParamsError, FlockError)) as exc_r:
                    await wf.call("trigger_run", {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": bad_read})
                assert "1004" in str(exc_r.value), f"Expected [1004] for {bad_read}, got {exc_r.value}"
        finally:
            await _cleanup_rooms(db, [room_a, room_b_priv])
            await wf.close()
            await db.close()

    asyncio.run(_run())


def test_t3_3_incremental_updates_and_csv_upgrade():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        owner_id = f"ident_t3_up_{tag}"
        owner_p = {"principal_id": owner_id, "role_id": "member", "display_name": "Owner", "capabilities": roles["member"]}
        room_id = f"room_t3_upd_{tag}"
        room_other = f"room_t3_other_{tag}"
        await _insert_temp_room(db, room_id, f"T3 Update Room {tag}", "public", owner_id)
        await _insert_temp_room(db, room_other, f"T3 Other Room {tag}", "public", owner_id)

        try:
            # Seed human-uploaded RFC-4180 CSV & TSV tables via room.artifact.save
            csv_body = 'LongColName,A,"Notes, Multi"\r\n"Smith, Jane","He said ""ok""","line1\nline2"\r\nBob,Plain,single\r\n'
            csv_save = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.save",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "owner_type": "room",
                            "owner_id": room_id,
                            "room_id": room_id,
                            "class_path": "system.table",
                            "name": "human_upload.csv",
                            "artifact_kind": "table",
                            "mime_type": "text/csv",
                            "content": csv_body,
                            "description": "Human RFC-4180 CSV upload",
                        },
                    },
                )
            )
            csv_id = csv_save["artifact"]["artifact_id"]

            tsv_save = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.save",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "owner_type": "room",
                            "owner_id": room_id,
                            "room_id": room_id,
                            "class_path": "system.table",
                            "name": "human_upload.tsv",
                            "artifact_kind": "table",
                            "mime_type": "text/tab-separated-values",
                            "content": "ColA\tColB\nalpha\tbeta\n",
                            "description": "Human TSV upload",
                        },
                    },
                )
            )
            tsv_id = tsv_save["artifact"]["artifact_id"]

            # Bounded read on CSV & TSV
            r_csv = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": csv_id, "offset": 0, "limit": 20}}))
            assert r_csv["format"] == "csv" and r_csv["headers"] == ["LongColName", "A", "Notes, Multi"]
            assert r_csv["rows"][0] == {"LongColName": "Smith, Jane", "A": 'He said "ok"', "Notes, Multi": "line1\nline2"}

            r_tsv = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": tsv_id, "offset": 0, "limit": 20}}))
            assert r_tsv["format"] == "tsv" and r_tsv["rows"] == [{"ColA": "alpha", "ColB": "beta"}]

            # Upgrade CSV -> JSON via append_rows, update_row, and multi-cell patch_cells
            u1 = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.table_update",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_id,
                            "artifact_id": csv_id,
                            "operation": "append_rows",
                            "payload": {"rows": [{"LongColName": "Cara", "A": "new", "Notes, Multi": "appended"}]},
                        },
                    },
                )
            )
            assert u1["previous_format"] == "csv" and u1["format"] == "json" and u1["row_count"] == 3

            _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.table_update",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_id,
                            "artifact_id": csv_id,
                            "operation": "update_row",
                            "payload": {"row_index": 1, "row": {"LongColName": "Bob Updated", "A": "edited", "Notes, Multi": "row1"}},
                        },
                    },
                )
            )
            u3 = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.table_update",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_id,
                            "artifact_id": csv_id,
                            "operation": "patch_cells",
                            "payload": {
                                "patches": [
                                    {"row_index": 2, "column": "A", "value": "patched-by-name"},
                                    {"row_index": 2, "column": 2, "value": "patched-by-index"},
                                ]
                            },
                        },
                    },
                )
            )
            assert u3["row_count"] == 3

            # Verify stored JSON parses identically in Postgres AND Portal JS parseTableData
            art_row = await db.call(
                "query_one",
                {"query": "SELECT mime_type, metadata->>'content' AS raw_txt FROM public.artifacts WHERE artifact_id = $1::text;", "params": [csv_id]},
            )
            assert art_row["data"]["mime_type"] == "application/json"
            raw_txt = art_row["data"]["raw_txt"]
            if not isinstance(raw_txt, str):
                raw_txt = json.dumps(raw_txt)

            node_check = f"""
            import assert from 'node:assert';
            import {{ parseTableData }} from './domains/portal/www/js/modules/group_a_rooms_files.js';
            const parsed = parseTableData({json.dumps(raw_txt)}, 'application/json', 'human_upload.csv');
            assert.deepStrictEqual(parsed.headers, ['LongColName', 'A', 'Notes, Multi']);
            assert.strictEqual(parsed.format, 'json');
            assert.strictEqual(parsed.rows.length, 3);
            assert.deepStrictEqual(parsed.rows[0], ['Smith, Jane', 'He said "ok"', 'line1\\nline2']);
            assert.deepStrictEqual(parsed.rows[1], ['Bob Updated', 'edited', 'row1']);
            assert.deepStrictEqual(parsed.rows[2], ['Cara', 'patched-by-name', 'patched-by-index']);
            console.log('PORTAL_PARSE_OK');
            """
            proc = subprocess.run(["node", "--input-type=module", "-e", node_check], cwd=str(REPO_ROOT), capture_output=True, text=True, check=True)
            assert "PORTAL_PARSE_OK" in proc.stdout

            # Bad table_update inputs -> [1004], cross-room IDOR -> [1003]
            with pytest.raises((InvalidParamsError, FlockError)) as exc_oob:
                await wf.call("trigger_run", {"workflow_id": "room.artifact.table_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": csv_id, "operation": "patch_cells", "payload": {"patches": [{"row_index": 99, "column": "A", "value": "x"}]}}})
            assert "1004" in str(exc_oob.value)
            with pytest.raises((CapabilityDeniedException, FlockError)) as exc_tidor:
                await wf.call("trigger_run", {"workflow_id": "room.artifact.table_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_other, "artifact_id": csv_id, "operation": "append_rows", "payload": {"rows": [{"A": "x"}]}}})
            assert "1003" in str(exc_tidor.value)

            # Document incremental updates
            d_create = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.create", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "name": "brief.md", "class_path": "system.document", "description": "Doc update test", "content": "# Research Brief\n\nIntro paragraph."}},
                )
            )
            doc_id = d_create["artifact_id"]

            d_app1 = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.doc_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": doc_id, "operation": "append_section", "heading": "Sources", "content": "- https://example.org/1"}},
                )
            )
            assert d_app1["char_count"] > len("# Research Brief\n\nIntro paragraph.")

            _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.doc_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": doc_id, "operation": "append_section", "content": "Closing note without heading."}},
                )
            )
            r_doc = _unwrap_wf(await wf.call("trigger_run", {"workflow_id": "room.artifact.read", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": doc_id, "offset": 0, "limit": 2500}}))
            assert r_doc["headings"] == ["# Research Brief", "## Sources"]
            assert "Closing note without heading." in r_doc["content_slice"]

            d_rep = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "room.artifact.doc_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": doc_id, "operation": "replace_content", "content": "# Final Replaced\n\nClean slate."}},
                )
            )
            assert d_rep["char_count"] == len("# Final Replaced\n\nClean slate.")

            # Mismatched artifact kind (doc_update on table) fails [1004]; cross-room IDOR fails [1003]
            with pytest.raises((InvalidParamsError, FlockError)) as exc_kind:
                await wf.call("trigger_run", {"workflow_id": "room.artifact.doc_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_id, "artifact_id": csv_id, "operation": "append_section", "content": "wrong kind"}})
            assert "1004" in str(exc_kind.value)
            with pytest.raises((CapabilityDeniedException, FlockError)) as exc_didor:
                await wf.call("trigger_run", {"workflow_id": "room.artifact.doc_update", "caller": "edge:test", "principal": owner_p, "context": {"room_id": room_other, "artifact_id": doc_id, "operation": "replace_content", "content": "idor"}})
            assert "1003" in str(exc_didor.value)
        finally:
            await _cleanup_rooms(db, [room_id, room_other])
            await wf.close()
            await db.close()

    asyncio.run(_run())


def test_t3_4_peripheral_vision_tool_loop_and_discovery():
    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)

        tag = uuid.uuid4().hex[:8]
        owner_id = f"ident_t3_pv_{tag}"
        owner_p = {"principal_id": owner_id, "role_id": "member", "display_name": "Owner", "capabilities": roles["member"]}
        room_pv = f"room_t3_pv_{tag}"
        await _insert_temp_room(db, room_pv, f"T3 Peripheral Vision {tag}", "sanctuary", owner_id)

        try:
            await wf.call(
                "trigger_run",
                {
                    "workflow_id": "room.artifact.create",
                    "caller": "edge:test",
                    "principal": owner_p,
                    "context": {
                        "room_id": room_pv,
                        "name": "metrics.table",
                        "class_path": "system.table",
                        "description": "Quarterly metrics tracker",
                        "headers": ["Quarter", "Value"],
                        "rows": [{"Quarter": "Q1", "Value": "SECRET_ROW_CELL_SHOULD_NOT_LEAK"}],
                    },
                },
            )
            await wf.call(
                "trigger_run",
                {
                    "workflow_id": "room.artifact.create",
                    "caller": "edge:test",
                    "principal": owner_p,
                    "context": {
                        "room_id": room_pv,
                        "name": "findings.md",
                        "class_path": "system.document",
                        "description": "Findings memo",
                        "content": "# Secret Doc Body\n\nSECRET_DOC_BODY_SHOULD_NOT_LEAK",
                    },
                },
            )

            dry = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "cognition.core.turn",
                        "caller": "uds:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_pv,
                            "room_type": "sanctuary",
                            "persona_id": "ident_robin",
                            "author_principal_id": owner_id,
                            "content": "Summarize our artifacts",
                            "dry_run": True,
                        },
                    },
                )
            )
            prompt = dry.get("formatted_prompt", "")
            assert "<room_artifacts>" in prompt
            assert "metrics.table" in prompt and "findings.md" in prompt
            ra_inner = prompt.rsplit("<room_artifacts>", 1)[1].split("</room_artifacts>", 1)[0].strip()
            ra_obj = ast.literal_eval(ra_inner) if ra_inner.startswith("{") else json.loads(ra_inner)
            by_name = {e["name"]: e for e in ra_obj["active_artifacts_high_saliency"] if isinstance(e, dict) and "name" in e}
            assert by_name["metrics.table"]["class_path"] == "system.table"
            assert by_name["metrics.table"]["rows"] == 1
            assert by_name["metrics.table"]["headers"] == ["Quarter", "Value"]
            assert by_name["metrics.table"]["size_bytes"] > 0
            assert by_name["findings.md"]["class_path"] == "system.document"
            assert by_name["findings.md"]["chars"] == len("# Secret Doc Body\n\nSECRET_DOC_BODY_SHOULD_NOT_LEAK")
            assert "SECRET_ROW_CELL_SHOULD_NOT_LEAK" not in prompt
            assert "SECRET_DOC_BODY_SHOULD_NOT_LEAK" not in prompt
            assert "skill_artifact_spreadsheet" in prompt or "Room Spreadsheets" in prompt
            assert "skill_artifact_document" in prompt or "Room Documents" in prompt

            # Tool loop bounds & zero '| default(' audit
            tl_row = await db.call("query_one", {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'cognition.core.tool_loop';", "params": []})
            tl_data = tl_row["data"]["data"]
            if isinstance(tl_data, str):
                tl_data = json.loads(tl_data)
            steps = {s["id"]: s for s in tl_data.get("steps", [])}
            assert steps["generate_turn"]["max_iterations"] == 8
            assert "< 8" in steps["loop_guard"]["expression"]
            assert "iter_num >= 7" in steps["append_observation"]["template"]
            assert "resolve_budget" in steps
            assert "obs_char_budget" in steps["append_observation"]["template"]
            assert "introspect_char_budget" in steps["append_observation"]["template"]
            assert "prompt_char_budget" in steps["append_observation"]["template"]

            for cp in ("room.artifact.read", "room.artifact.create", "room.artifact.table_update", "room.artifact.doc_update", "room.artifact.save", "cognition.core.turn", "cognition.core.tool_loop"):
                r_wf = await db.call("query_one", {"query": "SELECT data::text AS txt FROM public.catalog_nodes WHERE class_path = $1::text;", "params": [cp]})
                assert "| default(" not in r_wf["data"]["txt"], f"Disallowed '| default(' found in {cp}"

            # Discovery via system.domain.introspect on room domain
            intr = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {"workflow_id": "system.domain.introspect", "caller": "edge:test", "principal": owner_p, "context": {"domain": "room"}},
                )
            )
            discovered = {w["class_path"] for w in intr.get("workflows", [])}
            for cp in ("room.artifact.read", "room.artifact.create", "room.artifact.table_update", "room.artifact.doc_update"):
                assert cp in discovered, f"{cp} missing from room domain introspect"
            assert "room.artifact.get" not in discovered
            assert "room.artifact.delete" not in discovered
            assert "spreadsheet" in (intr.get("domain", {}).get("description", "")).lower()

            wg = await db.call("query_one", {"query": "SELECT data->>'instructions' AS instr FROM public.catalog_nodes WHERE class_path = 'cognition.skill.skill_flockv_wingman_guide';", "params": []})
            assert "room.artifact.create" in wg["data"]["instr"] and "web.search" in wg["data"]["instr"]
        finally:
            await _cleanup_rooms(db, [room_pv])
            await wf.close()
            await db.close()

    asyncio.run(_run())


def test_t3_5_hitl_preview_and_portal_ui():
    p_tbl = DagEngineDriver._build_approval_preview(
        "room.artifact.create",
        {"room_id": "room_1", "class_path": "system.table", "name": "vendors.table", "description": "d", "headers": ["Name"], "rows": [{"Name": "A"}, {"Name": "B"}]},
    )
    assert "system.table" in p_tbl and "vendors.table" in p_tbl and "2 rows" in p_tbl

    p_doc = DagEngineDriver._build_approval_preview(
        "room.artifact.doc_update",
        {"room_id": "room_1", "artifact_id": "art_9", "operation": "append_section", "heading": "Citations", "content": "x" * 120},
    )
    assert "append_section" in p_doc and "art_9" in p_doc and "Citations" in p_doc and "120 chars" in p_doc

    p_sec = DagEngineDriver._build_approval_preview(
        "database.execute",
        {"room_id": "room_1", "password": "super_secret_pw", "api_key": "sk-1234", "nsec": "nsec1abc", "content": "big body"},
    )
    assert "super_secret_pw" not in p_sec and "sk-1234" not in p_sec and "nsec1abc" not in p_sec and "big body" not in p_sec
    assert "room_id=room_1" in p_sec

    node_ui_test = r"""
    import assert from 'node:assert';
    import fs from 'node:fs';
    import { renderApprovalCard } from './domains/portal/www/js/modules/core_rooms_admin.js';

    const meta = {
      approval_id: 'appr_1234',
      run_id: 'run_5678',
      action: 'room.artifact.create',
      preview: 'Create system.table "evil<script>alert(1)</script>" (3 rows)'
    };
    const adminHtml = renderApprovalCard({}, meta, { role: 'admin' });
    assert.ok(adminHtml.includes('hitl-preview'), 'Missing hitl-preview element');
    assert.ok(!adminHtml.includes('<script>'), 'XSS unescaped in preview!');
    assert.ok(adminHtml.includes('&lt;script&gt;'), 'Expected escaped script tag');
    assert.ok(adminHtml.includes('Authorize Execution'), 'Missing Authorize button for admin');
    assert.ok(!/\bon(?:click|change|load|error)=/i.test(adminHtml), 'Inline handler disallowed under strict CSP');

    const memberHtml = renderApprovalCard({}, meta, { role: 'member' });
    assert.ok(memberHtml.includes('awaiting Admin approval'), 'Missing non-admin waiting state');
    assert.ok(memberHtml.includes('hitl-preview'), 'Missing hitl-preview for member');
    assert.ok(!memberHtml.includes('<script>'), 'XSS unescaped in member preview');

    const src = fs.readFileSync('./domains/portal/www/js/modules/core_rooms_admin.js', 'utf8');
    const chatSubCount = (src.match(/WORKFLOW_APPROVAL_REQUIRED/g) || []).length;
    assert.ok(chatSubCount >= 5, 'Expected WORKFLOW_APPROVAL_REQUIRED handlers & subscriptions in Chat + Wingman');
    console.log('PORTAL_HITL_UI_OK');
    """
    proc = subprocess.run(["node", "--input-type=module", "-e", node_ui_test], cwd=str(REPO_ROOT), capture_output=True, text=True, check=True)
    assert "PORTAL_HITL_UI_OK" in proc.stdout


def test_t3_6_skill_contracts_and_duplicate_call_steering(monkeypatch):
    from substrate.workflow.drivers import workflow_graph as wg

    ekv_secret = REPO_ROOT / "secrets" / "ekv_sovereign.env"
    if ekv_secret.exists():
        monkeypatch.setenv("FLOCK_EKV_SOVEREIGN_FILE", str(ekv_secret))
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:16379/0")

    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock")
        roles = await _load_role_caps(db)
        start_ts = time.time()

        tag = uuid.uuid4().hex[:8]
        owner_id = f"ident_t3_dup_{tag}"
        owner_p = {"principal_id": owner_id, "role_id": "member", "display_name": "Owner", "capabilities": roles["member"]}
        room_id = f"room_t3_dup_{tag}"
        await _insert_temp_room(db, room_id, f"T3 Dup Room {tag}", "sanctuary", owner_id)

        try:
            # 1. Verify positive-conditional skill contracts & exact templates
            skill_rows = await db.call(
                "query",
                {
                    "query": "SELECT class_path, data->>'instructions' AS instr FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);",
                    "params": [[
                        "cognition.skill.skill_artifact_spreadsheet",
                        "cognition.skill.skill_artifact_document",
                        "cognition.skill.skill_flockv_wingman_guide",
                    ]],
                },
            )
            by_cp = {r["class_path"]: r["instr"] for r in skill_rows["data"]}
            assert len(by_cp) == 3

            for cp in ("cognition.skill.skill_artifact_spreadsheet", "cognition.skill.skill_artifact_document"):
                txt = by_cp[cp]
                low = txt.lower()
                for bad in ("never", "do not", "don't", "avoid"):
                    assert bad not in low, f"{cp} must use positive-conditional phrasing (found {bad!r})"
                assert '"limit": 5' in txt
                assert '"question"' in txt
                assert '"force_refresh": false' in txt
                assert '"ok": true' in txt
                assert "http_error" in txt and "404" in txt and "blocked" in txt
                assert "populated" in txt

            assert '"payload": {"rows":' in by_cp["cognition.skill.skill_artifact_spreadsheet"]
            assert '"operation": "append_section"' in by_cp["cognition.skill.skill_artifact_document"]

            wg_instr = by_cp["cognition.skill.skill_flockv_wingman_guide"]
            wg_art_block = wg_instr.split("- Room Artifacts & Research Compilation:", 1)[1]
            wg_art_low = wg_art_block.lower()
            for bad in ("never", "do not", "don't", "avoid"):
                assert bad not in wg_art_low, f"Wingman artifact section must use positive-conditional phrasing (found {bad!r})"
            for marker in ('"limit": 5', '"force_refresh": false', '"payload": {"rows":', '"ok": true', "http_error", "404", "blocked"):
                assert marker in wg_art_block, f"Wingman guide missing {marker!r}"

            # 2. Verify cognition.core.tool_loop compiles cleanly & has zero '| default(' filters
            tl_row = await db.call("query_one", {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'cognition.core.tool_loop';", "params": []})
            tl_data = tl_row["data"]["data"]
            if isinstance(tl_data, str):
                tl_data = json.loads(tl_data)
            assert "| default(" not in json.dumps(tl_data)
            steps_by_id = {s["id"]: s for s in tl_data["steps"]}
            assert "record_tool_history" in steps_by_id
            assert steps_by_id["loop_guard"]["depends_on"] == ["record_tool_history"]
            assert steps_by_id["finalize_reply"]["depends_on"] == ["route_tool_state", "loop_guard"]
            compiled = wg.compile_graph(tl_data["steps"], tl_data.get("max_iterations"))
            assert compiled.roots and "record_tool_history" in compiled.order

            # 3. Deterministic in-process duplicate tool-call steering test
            created_doc = _unwrap_wf(
                await wf.call(
                    "trigger_run",
                    {
                        "workflow_id": "room.artifact.create",
                        "caller": "edge:test",
                        "principal": owner_p,
                        "context": {
                            "room_id": room_id,
                            "name": "dup_probe.md",
                            "class_path": "system.document",
                            "description": "Doc for duplicate tool call probe",
                            "content": "# Probe\n\nInitial text.",
                        },
                    },
                )
            )
            doc_id = created_doc["artifact_id"]

            # Seed temp user node so DagEngineDriver._load_principal_from_db resolves owner_p cleanly if needed
            driver = DagEngineDriver(db_socket_path="/tmp/flock_ipc/database.sock", ipc_dir="/tmp/flock_ipc", state_url="redis://localhost:16379/0")
            orig_call = UdsClient.call
            captured_prompts: list[str] = []
            # Iteration 1 & 2 call room.artifact.read with exact same args (reordered JSON keys!)
            scripted = [
                f'```json\n{{"tool_call": {{"name": "room.artifact.read", "arguments": {{"room_id": "{room_id}", "artifact_id": "{doc_id}", "offset": 0, "limit": 50}}}}}}\n```',
                f'```json\n{{"tool_call": {{"name": "room.artifact.read", "arguments": {{"limit": 50, "offset": 0, "artifact_id": "{doc_id}", "room_id": "{room_id}"}}}}}}\n```',
                "Here is the verified summary from dup_probe.md.",
            ]

            async def _fake_call(self_client: UdsClient, action: str, params: dict | None = None):
                if str(self_client.socket_path).endswith("inference.sock") and action == "generate":
                    idx = len(captured_prompts)
                    captured_prompts.append(str((params or {}).get("prompt") or ""))
                    return {
                        "status": "ok",
                        "data": {"text": scripted[idx], "model": "mock", "usage": {"total_tokens": 20}},
                    }
                return await orig_call(self_client, action, params)

            monkeypatch.setattr(UdsClient, "call", _fake_call)
            try:
                res = await driver.trigger_run(
                    tag_or_id="cognition.core.tool_loop",
                    context={
                        "room_id": room_id,
                        "persona_id": "ident_robin",
                        "model_profile": "default",
                        "formatted_prompt": "<|im_start|>user\nInspect dup_probe.md<|im_end|>\n<|im_start|>assistant\n",
                    },
                    caller="uds:test",
                    _principal=owner_p,
                    sync=True,
                )
                assert res["status"] == "completed"
                assert len(captured_prompts) == 3

                expected_note = "[SYSTEM NOTE: You already received the result for this exact tool and arguments. Select a different URL or argument, or proceed directly to the next step such as room.artifact.create or your final reply.]"
                # First call is NOT a duplicate
                obs1 = captured_prompts[1].rsplit("[OBSERVATION: room.artifact.read]", 1)[1]
                assert expected_note not in obs1
                # Second call (with reordered keys) triggers duplicate-call steering note
                obs2 = captured_prompts[2].rsplit("[OBSERVATION: room.artifact.read]", 1)[1]
                assert expected_note in obs2
            finally:
                monkeypatch.setattr(UdsClient, "call", orig_call)
                await driver.close()
        finally:
            await db.call(
                "execute",
                {"query": "DELETE FROM public.workflow_runs WHERE workflow_id = 'wf_tool_loop' AND created_at >= $1::double precision;", "params": [start_ts - 2.0]},
            )
            await _cleanup_rooms(db, [room_id])
            await wf.close()
            await db.close()

    asyncio.run(_run())


def test_t3_7_locked_t1_db_cbac_web_fetch_and_searxng_engines(monkeypatch):
    """Verify Blocker 1 (locked-T1 DB CBAC & SQL literal stripping), Blocker 2 (SearXNG engines), and Polish 3 rules."""
    ekv_secret = REPO_ROOT / "secrets" / "ekv_sovereign.env"
    if ekv_secret.exists():
        monkeypatch.setenv("FLOCK_EKV_SOVEREIGN_FILE", str(ekv_secret))
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:16379/0")

    # 1. SQL literal & comment stripping unit checks
    literal_select = "SELECT CASE WHEN true THEN 'ext_key' ELSE 'insert' END AS write_mode -- delete /* update */"
    stripped = _strip_sql_literals_and_comments(literal_select)
    assert "insert" not in stripped.lower() and "delete" not in stripped.lower()
    assert DagEngineDriver._check_caps_for_action(
        ["state:read:*"],
        "database",
        "query",
        workflow_domain="system",
        is_direct_tool_call=False,
        step_params={"query": literal_select},
    ) is True

    for write_sql in (
        "INSERT INTO t VALUES (1)",
        "WITH a AS (SELECT 1) UPDATE t SET c = 1",
        "SELECT 'ok'; DELETE FROM t",
        "SELECT 'ok UNION INSERT INTO t",
    ):
        assert DagEngineDriver._check_caps_for_action(
            ["state:read:*"],
            "database",
            "query",
            workflow_domain="system",
            is_direct_tool_call=False,
            step_params={"query": write_sql},
        ) is False, f"Write SQL unexpectedly allowed for read-only caps: {write_sql}"

    # 2. Locked T1 vs Direct / Unlocked / T2 / identity.user.* / Empty-Cap CBAC matrix
    agent_caps = ["workflow.*", "state:read:*"]
    denied_cases = [
        dict(caps=agent_caps, is_direct_tool_call=True, workflow_is_locked=True, workflow_tier="primitive", workflow_class_path="system.data.upsert"),
        dict(caps=agent_caps, is_direct_tool_call=False, workflow_is_locked=False, workflow_tier="primitive", workflow_class_path="system.data.upsert"),
        dict(caps=agent_caps, is_direct_tool_call=False, workflow_is_locked=True, workflow_tier="composite", workflow_class_path="system.data.upsert"),
        dict(caps=agent_caps, is_direct_tool_call=False, workflow_is_locked=True, workflow_tier="primitive", workflow_class_path="identity.user.alice.flow"),
        dict(caps=agent_caps, is_direct_tool_call=False, workflow_is_locked=True, workflow_tier="primitive", workflow_class_path=""),
        dict(caps=[], is_direct_tool_call=False, workflow_is_locked=True, workflow_tier="primitive", workflow_class_path="system.data.upsert"),
    ]
    for kw in denied_cases:
        assert DagEngineDriver._check_caps_for_action(
            kw["caps"],
            "database",
            "execute_returning",
            workflow_domain="system",
            is_direct_tool_call=kw["is_direct_tool_call"],
            workflow_class_path=kw["workflow_class_path"],
            workflow_tier=kw["workflow_tier"],
            workflow_is_locked=kw["workflow_is_locked"],
        ) is False, f"Expected False for {kw}"

    assert DagEngineDriver._check_caps_for_action(
        agent_caps,
        "database",
        "execute_returning",
        workflow_domain="system",
        is_direct_tool_call=False,
        require_approval_for=None,
        workflow_class_path="system.data.upsert",
        workflow_tier="primitive",
        workflow_is_locked=True,
    ) is True

    async def _run() -> None:
        db = UdsClient("/tmp/flock_ipc/database.sock")
        wf = UdsClient("/tmp/flock_ipc/workflow.sock", timeout=120.0)
        driver = DagEngineDriver(
            db_socket_path="/tmp/flock_ipc/database.sock",
            ipc_dir="/tmp/flock_ipc",
            state_url="redis://localhost:16379/0",
        )
        pg17_url = "https://www.postgresql.org/docs/release/17.0/"
        existing_pg17_res = await db.call(
            "query",
            {"query": "SELECT record_id FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text;", "params": [pg17_url]},
        )
        existing_pg17 = existing_pg17_res.get("data") or []
        try:
            # 3. Ensure raw database.* and agent state.system.write grants were NOT widened
            roles = await _load_role_caps(db)
            forbidden_agent = {
                "database.query", "database.execute", "database.execute_returning",
                "substrate.database.query", "substrate.database.execute", "substrate.database.execute_returning",
                "state.system.write",
            }
            forbidden_member = {
                "database.query", "database.execute", "database.execute_returning",
                "substrate.database.query", "substrate.database.execute", "substrate.database.execute_returning",
            }
            assert set(roles["agent"]).isdisjoint(forbidden_agent)
            assert set(roles["member"]).isdisjoint(forbidden_member)

            # 4. Live web.fetch (force_refresh=True -> system.data.upsert) under admin ∩ robin & member ∩ robin
            for pid in ("principal_operator", "ident_edge_82fb8096"):
                caller = await driver._load_principal_from_db(pid, origin_surface="edge", hop_surface="edge")
                persona = await driver._load_principal_from_db("ident_robin", origin_surface="edge", hop_surface="edge")
                eff = driver._intersect_principals(caller, persona)
                rid = f"run_t37_fetch_{uuid.uuid4().hex[:8]}"
                driver._active_runs[rid] = {
                    "run_id": rid,
                    "workflow_id": "wf_tool_loop",
                    "class_path": "cognition.core.tool_loop",
                    "workflow_domain": "cognition",
                    "workflow_tier": "primitive",
                    "workflow_is_locked": True,
                    "principal": caller,
                    "principal_info": eff,
                    "context": {},
                }
                try:
                    res = await driver._execute_substrate_tool(
                        "web.fetch",
                        {
                            "url": pg17_url,
                            "question": "What are the major enhancements in PostgreSQL 17?",
                            "force_refresh": True,
                        },
                        principal_info=eff,
                        run_id=rid,
                        step_id="execute_tool",
                    )
                    assert res.get("status") == "ok", f"web.fetch failed for {pid}: {res}"
                    assert res.get("workflow") == "web.fetch"
                    assert not res.get("approval_required")
                    out_r = ((res.get("result") or {}).get("output") or {}).get("result") or {}
                    assert out_r.get("status") == "ok" and out_r.get("cached") is False
                finally:
                    driver._active_runs.pop(rid, None)

            # 5. Live web.search via workflow.sock & web.searxng_engines contract
            eng_row = await db.call(
                "query_one",
                {"query": "SELECT data FROM public.catalog_nodes WHERE class_path = 'web.searxng_engines' AND kind = 'setting';", "params": []},
            )
            assert eng_row["data"]["data"]["value"] == ["startpage", "duckduckgo", "wikipedia"]

            for query_text, expected_hosts in (
                ("PostgreSQL 17 release notes", ("postgresql.org",)),
                ("Flatcar Container Linux release notes", ("flatcar.org", "github.com")),
                ("latest Flatcar Container Linux release notes", ("flatcar.org", "github.com")),
            ):
                sr = _unwrap_wf(
                    await wf.call(
                        "trigger_run",
                        {
                            "tag_or_id": "web.search",
                            "context": {"query": query_text, "limit": 5},
                            "caller": "edge",
                            "principal_id": "ident_edge_82fb8096",
                            "sync": True,
                        },
                    )
                )
                assert sr["status"] == "ok" and sr["total_returned"] >= 3
                urls = [item["url"] for item in sr["results"]]
                for u in urls:
                    assert re.match(r"^https?://[a-zA-Z0-9.-]+\.[a-zA-Z0-9.-]+", u), f"Malformed URL: {u}"
                    assert "/go/v1/" not in u, f"Unexpected Brave redirect artifact: {u}"
                    for junk_host in ("cnn.com", "foxnews.com", "apnews.com"):
                        assert junk_host not in u, f"Unrelated Bing news redirect junk surfaced: {u}"
                assert any(any(h in u for h in expected_hosts) for u in urls), f"Missing docs URL for {query_text}: {urls}"

            # 6. Skill positive-conditional grounding markers
            sk_rows = await db.call(
                "query",
                {
                    "query": "SELECT class_path, data->>'instructions' AS instr FROM public.catalog_nodes WHERE class_path = ANY($1::text[]);",
                    "params": [["cognition.skill.skill_flockv_wingman_guide", "cognition.skill.skill_artifact_document"]],
                },
            )
            by_sk = {r["class_path"]: r["instr"] for r in sk_rows["data"]}
            for cp in ("cognition.skill.skill_flockv_wingman_guide", "cognition.skill.skill_artifact_document"):
                txt = by_sk[cp]
                assert "Verbatim URL Grounding Rule" in txt
                assert "Direct Document Artifact Creation Rule" in txt
                check_part = txt.split("- Room Artifacts & Research Compilation:", 1)[1] if cp.endswith("wingman_guide") else txt
                for bad in ("never", "do not", "don't", "avoid"):
                    assert bad not in check_part.lower(), f"{cp} artifact rules must be positive-conditional"
        finally:
            if not existing_pg17:
                await db.call(
                    "execute",
                    {"query": "DELETE FROM public.data_records WHERE class_path = 'web.page' AND data->>'url' = $1::text;", "params": [pg17_url]},
                )
            await driver.close()
            await wf.close()
            await db.close()

    asyncio.run(_run())


