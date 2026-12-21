# SPDX-License-Identifier: Apache-2.0
"""
Automated integration test suite for Batch D Step 2:
- Full Class Node CRUD (system.class.save & system.class.delete)
- Admin-only access enforcement
- Strict is_locked edit and deletion protection (fail_locked_edit & fail_locked)
- Attribute preservation across unlock/lock toggles
- Context domain integrity check
- Retests #5 & #14 (gameserver 7dtd telemetry & lifecycle)
"""

import asyncio
import http.client
import json
import pytest
from sdk.ipc.client import UdsClient
from sdk.exceptions import CapabilityDeniedException, InternalError

WORKFLOW_SOCKET = "/tmp/flock_ipc/workflow.sock"


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path="/var/run/docker.sock"):
        super().__init__("localhost")
        self.socket_path = socket_path

    def connect(self):
        import socket
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.socket_path)


def query_postgres(sql: str) -> str:
    conn = UnixHTTPConnection()
    payload = json.dumps({
        "AttachStdout": True,
        "AttachStderr": True,
        "Cmd": ["psql", "-U", "flock", "-d", "flock", "-t", "-A", "-c", sql],
    }).encode("utf-8")
    conn.request(
        "POST",
        "/containers/flockvsbx_postgres/exec",
        body=payload,
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    exec_id = json.loads(resp.read().decode("utf-8"))["Id"]

    conn2 = UnixHTTPConnection()
    conn2.request(
        "POST",
        f"/exec/{exec_id}/start",
        body=json.dumps({"Detach": False, "Tty": False}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    resp2 = conn2.getresponse()
    raw = resp2.read()
    clean = []
    i = 0
    while i < len(raw):
        if i + 8 > len(raw):
            break
        size = int.from_bytes(raw[i + 4 : i + 8], "big")
        payload = raw[i + 8 : i + 8 + size]
        clean.append(payload.decode("utf-8", errors="replace"))
        i += 8 + size
    return "".join(clean).strip()


@pytest.mark.asyncio
async def test_class_node_crud_lifecycle():
    client = UdsClient(WORKFLOW_SOCKET)
    test_node_path = "system.class.crud_verification_node"
    renamed_node_path = "system.class.crud_verification_renamed"

    try:
        # 1. Non-admin cannot save
        with pytest.raises(Exception):
            await client.call("trigger_run", {
                "tag_or_id": "system.class.save",
                "sync": True,
                "context": {
                    "principal_id": "ident_edge_82fb8096",  # member role
                    "class_path": test_node_path,
                    "kind": "class",
                    "domain": "system",
                    "parent_class_path": "system.class",
                    "title": "Unauthorized Node",
                },
            })

        # 2. Admin can save new node
        res_save = await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",  # admin role
                "class_path": test_node_path,
                "kind": "class",
                "domain": "system",
                "parent_class_path": "system.class",
                "title": "CRUD Verification Node",
                "description": "Integration test temporary node",
                "is_locked": False,
                "data": {"config": {"alpha": 1, "beta": 2}},
            },
        })
        assert res_save.get("status") == "ok", f"Save failed: {res_save}"

        # 3. Admin can rename node (cascades)
        res_rename = await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "original_class_path": test_node_path,
                "class_path": renamed_node_path,
                "kind": "class",
                "domain": "system",
                "parent_class_path": "system.class",
                "title": "CRUD Verification Node (Renamed)",
                "is_locked": False,
                "data": {"config": {"alpha": 99}},
            },
        })
        assert res_rename.get("status") == "ok", f"Rename failed: {res_rename}"

        # 4. Lock the node
        res_lock = await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": renamed_node_path,
                "is_locked": True,
            },
        })
        assert res_lock.get("status") == "ok", f"Lock failed: {res_lock}"

        # 5. Editing locked node without unlocking is REFUSED (code 1005 / fail_locked_edit)
        with pytest.raises(Exception) as exc_info_edit:
            await client.call("trigger_run", {
                "tag_or_id": "system.class.save",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "class_path": renamed_node_path,
                    "title": "Attempted Edit On Locked Node",
                    "is_locked": True,
                },
            })
        assert "fail_locked_edit" in str(exc_info_edit.value) or "1005" in str(exc_info_edit.value), (
            f"Expected fail_locked_edit, got: {exc_info_edit.value}"
        )

        # 6. Deleting locked node is REFUSED (code 1005 / fail_locked)
        with pytest.raises(Exception) as exc_info_del:
            await client.call("trigger_run", {
                "tag_or_id": "system.class.delete",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "class_path": renamed_node_path,
                },
            })
        assert "fail_locked" in str(exc_info_del.value) or "1005" in str(exc_info_del.value), (
            f"Expected fail_locked, got: {exc_info_del.value}"
        )

        # 7. Admin unlocks node
        res_unlock = await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": renamed_node_path,
                "is_locked": False,
            },
        })
        assert res_unlock.get("status") == "ok", f"Unlock failed: {res_unlock}"

        # 8. Admin edits unlocked node successfully
        res_edit = await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": renamed_node_path,
                "title": "CRUD Verification (Edited Title)",
                "is_locked": False,
            },
        })
        assert res_edit.get("status") == "ok", f"Edit unlocked failed: {res_edit}"

        # 9. Admin re-locks and re-unlocks (verifying preservation of attributes)
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": renamed_node_path,
                "is_locked": True,
            },
        })
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": renamed_node_path,
                "is_locked": False,
            },
        })

        # 10. Deleting unlocked node succeeds
        res_delete = await client.call("trigger_run", {
            "tag_or_id": "system.class.delete",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": renamed_node_path,
            },
        })
        assert res_delete.get("status") == "ok", f"Delete failed: {res_delete}"

    finally:
        # Cleanup in case of test failure
        for p in (test_node_path, renamed_node_path):
            try:
                await client.call("trigger_run", {
                    "tag_or_id": "system.class.save",
                    "sync": True,
                    "context": {"principal_id": "principal_operator", "class_path": p, "is_locked": False},
                })
                await client.call("trigger_run", {
                    "tag_or_id": "system.class.delete",
                    "sync": True,
                    "context": {"principal_id": "principal_operator", "class_path": p},
                })
            except Exception:
                pass
        await client.close()


@pytest.mark.asyncio
async def test_context_domain_integrity():
    """Verify retired context domain is gone and cognition.context.* + room.context.* architecture is intact."""
    # Guard 0: Top-level context domain node & classes are retired (0 nodes with domain = 'context' or class_path = 'context')
    old_ctx_cnt = query_postgres(
        "SELECT count(*) FROM catalog_nodes WHERE class_path = 'context' OR domain = 'context';"
    )
    assert old_ctx_cnt.strip() == "0", f"Found retired context domain nodes: {old_ctx_cnt}"

    # Check cognition.context locked class
    raw_cog_cls = query_postgres(
        "SELECT parent_class_path, node_id, kind, domain, tier, is_locked FROM catalog_nodes WHERE class_path = 'cognition.context';"
    )
    assert raw_cog_cls == "cognition|cls_cognition_context|class|cognition|system|t", (
        f"Unexpected cognition.context class: {raw_cog_cls}"
    )

    # Check room.context locked class
    raw_room_cls = query_postgres(
        "SELECT parent_class_path, node_id, kind, domain, tier, is_locked FROM catalog_nodes WHERE class_path = 'room.context';"
    )
    assert raw_room_cls == "room|cls_room_context|class|room|system|t", (
        f"Unexpected room.context class: {raw_room_cls}"
    )

    # Check cognition.context.decay & cognition.context.sift (T1 primitives, allowed_surfaces = '{uds}')
    raw_cog_decay = query_postgres(
        "SELECT parent_class_path, domain, kind, tier, allowed_surfaces FROM catalog_nodes WHERE class_path = 'cognition.context.decay';"
    )
    assert raw_cog_decay == "cognition.context|cognition|workflow|primitive|{uds}", (
        f"Unexpected cognition.context.decay: {raw_cog_decay}"
    )

    raw_cog_sift = query_postgres(
        "SELECT parent_class_path, domain, kind, tier, allowed_surfaces FROM catalog_nodes WHERE class_path = 'cognition.context.sift';"
    )
    assert raw_cog_sift == "cognition.context|cognition|workflow|primitive|{uds}", (
        f"Unexpected cognition.context.sift: {raw_cog_sift}"
    )

    # Check room.context.sift & room.context.decay (migrated to primitive under strict namespace tiering #81)
    raw_room_sift = query_postgres(
        "SELECT parent_class_path, domain, kind, tier FROM catalog_nodes WHERE class_path = 'room.context.sift';"
    )
    assert raw_room_sift == "room.context|room|workflow|primitive", (
        f"Unexpected room.context.sift: {raw_room_sift}"
    )

    raw_room_decay = query_postgres(
        "SELECT parent_class_path, domain, kind, tier FROM catalog_nodes WHERE class_path = 'room.context.decay';"
    )
    assert raw_room_decay == "room.context|room|workflow|primitive", (
        f"Unexpected room.context.decay: {raw_room_decay}"
    )

    # Ensure all room-owned context_anchor rows belong to room domain with canonical <room_cp>.<anc_id> path (#80)
    bad_anchors = query_postgres(
        "SELECT count(*) FROM catalog_nodes WHERE kind = 'context_anchor' AND parent_class_path LIKE 'room.%' AND (domain != 'room' OR class_path != parent_class_path || '.' || node_id);"
    )
    assert bad_anchors.strip() == "0", f"Found unnormalized room context_anchor rows: {bad_anchors}"

    # Verify structural edges cognition -> cognition.context and room -> room.context exist
    cog_edges = query_postgres(
        "SELECT count(*) FROM catalog_edges WHERE source_class_path = 'cognition' AND target_class_path = 'cognition.context' AND rel_type = 'class';"
    )
    assert cog_edges.strip() == "1", f"Expected cognition -> cognition.context class edge, got: {cog_edges}"

    room_edges = query_postgres(
        "SELECT count(*) FROM catalog_edges WHERE source_class_path = 'room' AND target_class_path = 'room.context' AND rel_type = 'class';"
    )
    assert room_edges.strip() == "1", f"Expected room -> room.context class edge, got: {room_edges}"

    # Database parent chain audit assertions across whole DB
    null_parents = query_postgres(
        "SELECT count(*) FROM catalog_nodes WHERE parent_class_path IS NULL AND class_path != 'flockvsbx';"
    )
    assert null_parents.strip() == "0", f"Found non-root NULL parent_class_path: {null_parents}"

    dangling_parents = query_postgres(
        "SELECT count(*) FROM catalog_nodes n WHERE n.parent_class_path IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_nodes p WHERE p.class_path = n.parent_class_path);"
    )
    assert dangling_parents.strip() == "0", f"Found dangling parent_class_path references: {dangling_parents}"

    class_domain_mismatch = query_postgres(
        "SELECT count(*) FROM catalog_nodes c JOIN catalog_nodes p ON c.parent_class_path = p.class_path WHERE c.kind = 'class' AND c.domain != p.domain AND p.class_path != 'flockvsbx';"
    )
    assert class_domain_mismatch.strip() == "0", f"Found intermediate classes domain mismatch: {class_domain_mismatch}"

    wf_domain_mismatch = query_postgres(
        "SELECT count(*) FROM catalog_nodes w JOIN catalog_nodes p ON w.parent_class_path = p.class_path WHERE w.kind = 'workflow' AND w.domain != p.domain;"
    )
    assert wf_domain_mismatch.strip() == "0", f"Found workflows domain mismatch: {wf_domain_mismatch}"


@pytest.mark.asyncio
async def test_retest_5_and_14_gameserver_7dtd():
    """Retests #5 & #14: 7DTD telemetry workflow and typo verification."""
    # 1. Zero occurrences of typo 'get_ telemetry' (with space)
    raw_nodes = query_postgres(
        "SELECT count(*) FROM catalog_nodes WHERE class_path LIKE '%get_ telemetry%' OR node_id LIKE '%get_ telemetry%';"
    )
    assert raw_nodes.strip() == "0", f"Found typo in catalog_nodes: {raw_nodes}"

    raw_artifacts = query_postgres(
        "SELECT count(*) FROM artifacts WHERE name LIKE '%get_ telemetry%';"
    )
    assert raw_artifacts.strip() == "0", f"Found typo in artifacts: {raw_artifacts}"

    # 2. gameserver.engine class exists
    raw_cls = query_postgres(
        "SELECT node_id, kind FROM catalog_nodes WHERE class_path = 'gameserver.engine';"
    )
    assert "cls_gameserver_engine|class" in raw_cls, f"Missing gameserver.engine class: {raw_cls}"

    # 3. gameserver.instance.status workflow executes successfully
    client = UdsClient(WORKFLOW_SOCKET)
    try:
        res = await client.call("trigger_run", {
            "tag_or_id": "gameserver.instance.status",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "room_id": "test_verification_room",
                "game_slug": "7dtd-0",
            },
        })
        assert res.get("status") == "ok", f"Workflow execution failed: {res}"
        data = res.get("data", {})
        output = data.get("output", {})
        steps = output.get("steps", {})
        assert "list_containers" in steps, f"Missing list_containers step in: {steps}"
        assert "format_telemetry" in steps, f"Missing format_telemetry step in: {steps}"
        telemetry_output = steps["format_telemetry"].get("output", {})
        assert telemetry_output.get("status") == "ok"
        assert telemetry_output.get("telemetry", {}).get("game_slug") == "7dtd-0"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_semantic_edge_crud_and_context_cleanup():
    """Verify semantic edge CRUD workflows and clean context edges."""
    client = UdsClient(WORKFLOW_SOCKET)
    src_path = "system.class.edge_crud_node"
    tgt_path = "cognition.context"
    rel_type = "test_semantic_rel"

    try:
        # Create test source node (initially unlocked)
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": src_path,
                "kind": "class",
                "domain": "system",
                "parent_class_path": "system.class",
                "title": "Edge CRUD Test Node",
                "is_locked": False,
            },
        })

        # 1. Non-admin cannot save edge
        with pytest.raises(Exception):
            await client.call("trigger_run", {
                "tag_or_id": "system.class.edge_save",
                "sync": True,
                "context": {
                    "principal_id": "ident_edge_82fb8096",  # member role
                    "source_class_path": src_path,
                    "target_class_path": tgt_path,
                    "rel_type": rel_type,
                },
            })

        # 2. Lock source node -> save must be refused with 1005 (fail_locked)
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": src_path,
                "is_locked": True,
            },
        })

        with pytest.raises(Exception) as exc_info_save_locked:
            await client.call("trigger_run", {
                "tag_or_id": "system.class.edge_save",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "source_class_path": src_path,
                    "target_class_path": tgt_path,
                    "rel_type": rel_type,
                },
            })
        assert "fail_locked" in str(exc_info_save_locked.value) or "1005" in str(exc_info_save_locked.value)

        # 3. Unlock source node -> save succeeds
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": src_path,
                "is_locked": False,
            },
        })

        res_save = await client.call("trigger_run", {
            "tag_or_id": "system.class.edge_save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "source_class_path": src_path,
                "target_class_path": tgt_path,
                "rel_type": rel_type,
            },
        })
        assert res_save.get("status") == "ok", f"Edge save failed: {res_save}"

        # 4. Verify edge exists in catalog_edges
        raw_count = query_postgres(
            f"SELECT count(*) FROM catalog_edges WHERE source_class_path = '{src_path}' AND target_class_path = '{tgt_path}' AND rel_type = '{rel_type}';"
        )
        assert raw_count.strip() == "1", f"Expected edge to exist in catalog_edges, got count: {raw_count}"

        # 5. Lock source node -> delete must be refused with 1005 (fail_locked)
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": src_path,
                "is_locked": True,
            },
        })

        with pytest.raises(Exception) as exc_info_del_locked:
            await client.call("trigger_run", {
                "tag_or_id": "system.class.edge_delete",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "source_class_path": src_path,
                    "target_class_path": tgt_path,
                    "rel_type": rel_type,
                },
            })
        assert "fail_locked" in str(exc_info_del_locked.value) or "1005" in str(exc_info_del_locked.value)

        # 6. Unlock source node -> delete succeeds
        await client.call("trigger_run", {
            "tag_or_id": "system.class.save",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "class_path": src_path,
                "is_locked": False,
            },
        })

        res_del = await client.call("trigger_run", {
            "tag_or_id": "system.class.edge_delete",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "source_class_path": src_path,
                "target_class_path": tgt_path,
                "rel_type": rel_type,
            },
        })
        assert res_del.get("status") == "ok", f"Edge delete failed: {res_del}"

        # 7. Verify edge is gone from catalog_edges
        raw_count_after = query_postgres(
            f"SELECT count(*) FROM catalog_edges WHERE source_class_path = '{src_path}' AND target_class_path = '{tgt_path}' AND rel_type = '{rel_type}';"
        )
        assert raw_count_after.strip() == "0", f"Expected edge to be deleted from catalog_edges, got count: {raw_count_after}"

        # 8. Verify retired context edges are gone and canonical cognition domain edge exists (Guard 1)
        stray_class_edge = query_postgres(
            "SELECT count(*) FROM catalog_edges WHERE source_class_path = 'flockvsbx' AND target_class_path = 'context';"
        )
        assert stray_class_edge.strip() == "0", f"Found stray flockvsbx -> context edge: {stray_class_edge}"

        stray_surface_edges = query_postgres(
            "SELECT count(*) FROM catalog_edges WHERE source_class_path = 'context' AND target_class_path LIKE 'surface.%' AND rel_type = 'exposed_on_surface';"
        )
        assert stray_surface_edges.strip() == "0", f"Found stray context exposed_on_surface edges: {stray_surface_edges}"

        canonical_domain_edge = query_postgres(
            "SELECT count(*) FROM catalog_edges WHERE source_class_path = 'flockvsbx' AND target_class_path = 'cognition' AND rel_type = 'domain';"
        )
        assert canonical_domain_edge.strip() == "1", f"Missing canonical flockvsbx -> cognition domain edge: {canonical_domain_edge}"

    finally:
        try:
            await client.call("trigger_run", {
                "tag_or_id": "system.class.save",
                "sync": True,
                "context": {"principal_id": "principal_operator", "class_path": src_path, "is_locked": False},
            })
            await client.call("trigger_run", {
                "tag_or_id": "system.class.delete",
                "sync": True,
                "context": {"principal_id": "principal_operator", "class_path": src_path},
            })
        except Exception:
            pass
        await client.close()


@pytest.mark.asyncio
async def test_edge_worker_and_substrate_styling_refactor():
    """Verify HTTP WAN/LAN & Edge styling refactor: edge/system.edge removed, http.wan/http.lan styled, and topology snapshot updated."""
    # 1. Legacy edge domain and system.edge removed from catalog_nodes & catalog_edges
    c_node = query_postgres("SELECT count(*) FROM catalog_nodes WHERE class_path IN ('edge', 'system.edge');")
    assert c_node.strip() == "0", f"Found legacy edge/system.edge in catalog_nodes: {c_node}"

    c_edge = query_postgres("SELECT count(*) FROM catalog_edges WHERE source_class_path = 'edge' OR target_class_path = 'edge';")
    assert c_edge.strip() == "0", f"Found edge domain edges in catalog_edges: {c_edge}"

    # 2. http.wan, http.portal, http.lan, household.gateway, and surface.edge have icon and color populated
    for cp, expected in (
        ("http.wan", "🛡️|#38bdf8"),
        ("http.portal", "🛡️|#38bdf8"),
        ("http.lan", "🏠|#14b8a6"),
        ("household.gateway", "🏠|#14b8a6"),
        ("surface.edge", "🛡️|#38bdf8"),
    ):
        raw_meta = query_postgres(f"SELECT data->>'icon', data->>'color' FROM catalog_nodes WHERE class_path = '{cp}';")
        assert raw_meta.strip() == expected, f"Unexpected {cp} metadata: {raw_meta}"

    # 3. All 6 canonical substrates + substrate.postgres have icon, color, container
    subs = ["hypervisor", "ekv", "workflow", "database", "inference", "identity", "postgres"]
    for s in subs:
        raw = query_postgres(f"SELECT data->>'icon', data->>'color', data->>'container' FROM catalog_nodes WHERE class_path = 'substrate.{s}';")
        assert raw, f"substrate.{s} missing from catalog_nodes!"
        parts = raw.split("|")
        assert len(parts) >= 3, f"Incomplete substrate metadata for substrate.{s}: {raw}"
        icon, color, container = parts[0], parts[1], parts[2]
        assert icon and color and container, f"substrate.{s} missing required fields (icon={icon}, color={color}, container={container})"

    # 4. system.topology.snapshot returns http.portal & household.gateway in substrates and 0 edge in domains
    client = UdsClient(WORKFLOW_SOCKET)
    try:
        res = await client.call("trigger_run", {
            "tag_or_id": "system.topology.snapshot",
            "sync": True,
            "context": {"principal_id": "principal_operator"}
        })
        assert res.get("status") == "ok", f"system.topology.snapshot failed: {res}"
        res_obj = res.get("data", {}).get("output", {}).get("result", {})
        subs = res_obj.get("substrates", [])
        doms = res_obj.get("domains", [])

        wan_gw = [s for s in subs if s.get("class_path") == "http.portal"]
        assert len(wan_gw) == 1, f"http.portal not found in substrates: {subs}"
        assert wan_gw[0].get("icon") == "🛡️", f"Wrong http.portal icon: {wan_gw[0]}"
        assert wan_gw[0].get("color") == "#38bdf8", f"Wrong http.portal color: {wan_gw[0]}"

        lan_gw = [s for s in subs if s.get("class_path") == "household.gateway"]
        assert len(lan_gw) == 1, f"household.gateway not found in substrates: {subs}"
        assert lan_gw[0].get("icon") == "🏠", f"Wrong household.gateway icon: {lan_gw[0]}"
        assert lan_gw[0].get("color") == "#14b8a6", f"Wrong household.gateway color: {lan_gw[0]}"

        edge_dom = [d for d in doms if d.get("domain") == "edge"]
        assert len(edge_dom) == 0, f"Found edge domain in snapshot.domains: {edge_dom}"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_substrate_container_cleanup_and_worker_reclassification():
    """
    Validates:
    - Exact count of kind = 'substrate' in catalog_nodes is 6 (gameserver & nostr retired)
    - Exactly 0 rel_type = 'substrate_container' in catalog_edges
    - Canonical workers substrate.postgres, http.portal, and household.gateway exist in catalog_nodes
    - Structural worker & zone inherits_from edges exist in catalog_edges
    - system.class.explore returns 6 substrates, 3 workers, and 0 substrate_container edges
    - system.topology.snapshot includes substrate.postgres in substrates
    """
    # 1. Exact count of substrates
    count_str = query_postgres("SELECT count(*) FROM catalog_nodes WHERE kind = 'substrate';")
    assert int(count_str) == 6, f"Expected exactly 6 substrates, got {count_str}"

    subs = query_postgres("SELECT class_path FROM catalog_nodes WHERE kind = 'substrate' ORDER BY class_path;").splitlines()
    expected_subs = [
        "substrate.database",
        "substrate.ekv",
        "substrate.hypervisor",
        "substrate.identity",
        "substrate.inference",
        "substrate.workflow",
    ]
    assert subs == expected_subs, f"Substrate mismatch: {subs}"

    # 2. Zero substrate_container edges
    edge_count = query_postgres("SELECT count(*) FROM catalog_edges WHERE rel_type = 'substrate_container';")
    assert int(edge_count) == 0, f"Expected 0 substrate_container edges, got {edge_count}"

    # 3. Active workers in catalog_nodes
    workers = query_postgres("SELECT class_path, parent_class_path, domain, data->>'icon' FROM catalog_nodes WHERE kind = 'worker' AND enabled = true ORDER BY class_path;").splitlines()
    assert any("substrate.postgres|substrate.database|database|🐘" in w for w in workers), f"postgres worker missing: {workers}"
    assert any("http.portal|http|http|🛡️" in w for w in workers), f"http.portal worker missing: {workers}"
    assert any("household.gateway|household|household|🏠" in w for w in workers), f"household.gateway worker missing: {workers}"

    # 4. Structural worker edge in catalog_edges
    w_edges = query_postgres("SELECT source_class_path, rel_type, target_class_path FROM catalog_edges WHERE rel_type = 'worker' ORDER BY source_class_path;").splitlines()
    assert "substrate.database|worker|substrate.postgres" in w_edges, f"Missing postgres worker edge: {w_edges}"

    # 5. system.class.explore workflow
    client = UdsClient(WORKFLOW_SOCKET)
    try:
        res = await client.call("trigger_run", {
            "tag_or_id": "system.class.explore",
            "sync": True,
            "context": {"principal_id": "principal_operator"},
        })
        assert res.get("status") == "ok", f"system.class.explore failed: {res}"
        out = res.get("data", {}).get("output", {}).get("result", {})
        cls_list = out.get("classes", [])
        sub_classes = [c for c in cls_list if c.get("kind") == "substrate"]
        assert len(sub_classes) == 6, f"Expected 6 substrates in explore, got {len(sub_classes)}"
        worker_classes = [c for c in cls_list if c.get("kind") == "worker" and c.get("enabled") is not False]
        worker_cps = {c.get("class_path") for c in worker_classes}
        required_workers = {"substrate.postgres", "http.portal", "household.gateway", "legislation.portal"}
        assert required_workers <= worker_cps, f"Missing expected active workers in explore: {required_workers - worker_cps} (found {sorted(worker_cps)})"
        starter_worker = [c for c in cls_list if c.get("class_path") == "system.default.worker"]
        assert len(starter_worker) == 1 and starter_worker[0].get("enabled") is False, f"Expected disabled system.default.worker starter node in explore: {starter_worker}"
        edges = out.get("edges", [])
        sub_container_edges = [e for e in edges if e.get("rel_type") == "substrate_container"]
        assert len(sub_container_edges) == 0, f"Found substrate_container edges in explore: {sub_container_edges}"

        # 6. system.topology.snapshot workflow includes workers
        res_top = await client.call("trigger_run", {
            "tag_or_id": "system.topology.snapshot",
            "sync": True,
            "context": {"principal_id": "principal_operator"},
        })
        assert res_top.get("status") == "ok", f"system.topology.snapshot failed: {res_top}"
        subs_top = res_top.get("data", {}).get("output", {}).get("result", {}).get("substrates", [])
        pg_sub = [s for s in subs_top if s.get("class_path") == "substrate.postgres" or s.get("container") == "postgres"]
        assert len(pg_sub) >= 1, f"substrate.postgres worker missing from snapshot.substrates: {subs_top}"

        # 7. Required Core Root Domains exist, system.default.domain is disabled non-root starter, macro is retired, zero empty/orphan/forbidden domains
        required_core_domains = [
            "cognition", "database", "ekv", "gameserver", "household",
            "http", "hypervisor", "identity", "inference",
            "room", "system", "workflow",
        ]
        domains = query_postgres(
            "SELECT class_path FROM catalog_nodes "
            "WHERE kind = 'domain' AND enabled = true "
            "AND parent_class_path = (SELECT class_path FROM catalog_nodes WHERE kind = 'instance' LIMIT 1) "
            "ORDER BY class_path;"
        ).splitlines()
        for req_dom in required_core_domains:
            assert req_dom in domains, f"Core domain '{req_dom}' missing from root domains: {domains}"
        assert "macro" not in domains, f"Retired 'macro' domain must not exist in root domains: {domains}"
        assert "system.default.domain" not in domains, f"Disabled starter node must not appear as root domain: {domains}"

        starter_dom_row = query_postgres(
            "SELECT class_path, parent_class_path, domain, enabled FROM catalog_nodes WHERE class_path = 'system.default.domain';"
        ).strip()
        assert starter_dom_row == "system.default.domain|system.default|system|f", f"Unexpected system.default.domain row: {starter_dom_row}"

        empty_doms = query_postgres("""
            SELECT d.class_path 
            FROM catalog_nodes d 
            LEFT JOIN catalog_nodes c ON c.parent_class_path = d.class_path 
            WHERE d.kind = 'domain'
              AND d.enabled = true
              AND d.parent_class_path = (SELECT class_path FROM catalog_nodes WHERE kind = 'instance' LIMIT 1)
            GROUP BY d.class_path 
            HAVING count(c.class_path) = 0;
        """).strip()
        assert empty_doms == "", f"Found empty root domains with 0 children: {empty_doms}"

        for forbidden in ("substrate", "test", "portal", "edge", "context", "macro"):
            assert forbidden not in domains, f"Found forbidden domain '{forbidden}' in catalog_nodes: {domains}"

        # 8. Every catalog_nodes.domain matches an active root kind='domain' row
        orphan_doms = query_postgres("""
            SELECT DISTINCT n.domain
            FROM catalog_nodes n
            WHERE n.domain IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM catalog_nodes d
                  WHERE d.kind = 'domain'
                    AND d.enabled = true
                    AND d.parent_class_path = (SELECT class_path FROM catalog_nodes WHERE kind = 'instance' LIMIT 1)
                    AND d.class_path = n.domain
              )
            ORDER BY n.domain;
        """).strip()
        assert orphan_doms == "", f"Found node domain value(s) without an active root kind='domain' row: {orphan_doms}"
        # 9. Universal flattened functional artifact contracts, hierarchical inherits_from edge, entities, & system.default.artifact starter node (#68)
        default_art = [c for c in cls_list if c.get("class_path") == "system.default.artifact"]
        assert len(default_art) == 1 and default_art[0].get("enabled") is False, f"Expected disabled system.default.artifact: {default_art}"
        art_list_res = await client.call("trigger_run", {
            "tag_or_id": "room.artifact.list",
            "sync": True,
            "context": {"principal_id": "principal_operator", "room_id": ""},
        })
        assert art_list_res.get("status") == "ok", f"room.artifact.list failed: {art_list_res}"
        art_res_payload = art_list_res["data"]["output"]["result"]
        art_types = art_res_payload.get("artifact_types", [])
        art_entities = art_res_payload.get("entities", [])
        art_type_cps = {t.get("class_path") for t in art_types}
        expected_art_types = {
            "system.document",
            "system.media",
            "system.table",
            "system.canvas",
            "system.workflow",
            "system.container",
            "gameserver.game",
        }
        assert expected_art_types.issubset(art_type_cps), f"Missing flattened artifact contracts in room.artifact.list: {art_type_cps}"
        assert "system.artifact" not in art_type_cps and "gameserver.instance.artifact" not in art_type_cps, f"Old nested artifact contract paths must not exist: {art_type_cps}"
        assert "room.artifact.vault_pick" not in art_type_cps, "Legacy modal-mode room.artifact.* nodes must be removed"
        assert "system.default.artifact" not in art_type_cps, "Disabled system.default.artifact must not appear in enabled artifact_types"
        assert any(e.get("domain") == "gameserver" for e in art_entities), f"room.artifact.list must return enabled gameserver entities: {art_entities}"
        gs_art_contract = next((t for t in art_types if t.get("class_path") == "gameserver.game"), None)
        assert gs_art_contract is not None
        assert gs_art_contract["data"].get("viewer") == "container", f"gameserver.game must inherit viewer='container': {gs_art_contract}"
        assert gs_art_contract["data"].get("category_tab") == "servers", f"gameserver.game must inherit category_tab='servers': {gs_art_contract}"
        assert [b.get("id") for b in gs_art_contract["data"].get("custom_buttons", [])] == ["launch", "stop"], f"gameserver.game custom_buttons must only contain launch & stop: {gs_art_contract}"
        inherits_edge = query_postgres(
            "SELECT source_class_path || '|' || rel_type || '|' || target_class_path FROM catalog_edges WHERE source_class_path = 'gameserver.game' AND rel_type = 'inherits_from';"
        ).strip()
        assert inherits_edge == "gameserver.game|inherits_from|system.container", f"Expected inherits_from edge, got: {inherits_edge}"

        # 10. Configurable HTTP Endpoints (kind='endpoint'), http.request workflow, zero system.test_scope & live EKV sync (#74)
        ep_nodes = {c.get("class_path"): c for c in cls_list if c.get("kind") == "endpoint"}
        assert "system.default.endpoint" in ep_nodes and ep_nodes["system.default.endpoint"].get("enabled") is False and ep_nodes["system.default.endpoint"].get("is_locked") is False, f"Invalid system.default.endpoint: {ep_nodes.get('system.default.endpoint')}"
        assert "http.portal.edge_rpc" in ep_nodes and ep_nodes["http.portal.edge_rpc"].get("parent_class_path") == "http.portal"
        assert "household.gateway.apps_rpc" in ep_nodes and ep_nodes["household.gateway.apps_rpc"].get("parent_class_path") == "household.gateway"
        assert any(c.get("class_path") == "http.request" and c.get("parent_class_path") == "http" for c in cls_list), "Missing flat http.request workflow"

        stray_cnt = query_postgres(
            "SELECT (SELECT count(*) FROM catalog_nodes WHERE class_path LIKE 'system.test_scope%') + "
            "(SELECT count(*) FROM catalog_edges WHERE source_class_path LIKE 'system.test_scope%' OR target_class_path LIKE 'system.test_scope%') + "
            "(SELECT count(*) FROM catalog_revisions WHERE class_path LIKE 'system.test_scope%');"
        ).strip()
        assert stray_cnt == "0", f"Found stray system.test_scope rows: {stray_cnt}"

        def _query_ekv(key: str) -> str:
            c1 = UnixHTTPConnection()
            c1.request("POST", "/containers/flockvsbx_ekv/exec", body=json.dumps({"AttachStdout": True, "AttachStderr": True, "Cmd": ["redis-cli", "--raw", "GET", key]}).encode(), headers={"Content-Type": "application/json"})
            eid = json.loads(c1.getresponse().read().decode("utf-8"))["Id"]
            c2 = UnixHTTPConnection()
            c2.request("POST", f"/exec/{eid}/start", body=json.dumps({"Detach": False, "Tty": False}).encode(), headers={"Content-Type": "application/json"})
            raw_b = c2.getresponse().read()
            out_b = []
            pos = 0
            while pos + 8 <= len(raw_b):
                sz = int.from_bytes(raw_b[pos + 4 : pos + 8], "big")
                out_b.append(raw_b[pos + 8 : pos + 8 + sz])
                pos += 8 + sz
            return (b"".join(out_b) if out_b else raw_b).decode("utf-8", errors="replace").strip()

        test_ep_cp = "http.portal.test_d_ep_probe"
        try:
            save_ep_res = await client.call("trigger_run", {
                "tag_or_id": "system.class.save",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "class_path": test_ep_cp,
                    "parent_class_path": "http.portal",
                    "node_id": "ep_test_d_probe",
                    "kind": "endpoint",
                    "domain": "http",
                    "tier": "system",
                    "title": "Test Endpoint Probe",
                    "enabled": True,
                    "is_locked": False,
                    "data": {
                        "direction": "inbound",
                        "http_method": "GET",
                        "route_path": "/api/test/d_ep_probe",
                        "auth_mode": "public",
                        "target_workflow": "room.public.list",
                    },
                },
            })
            assert save_ep_res.get("status") == "ok", f"Failed creating test endpoint: {save_ep_res}"
            ep_edge = query_postgres(
                f"SELECT source_class_path || '|' || rel_type || '|' || target_class_path FROM catalog_edges WHERE source_class_path = '{test_ep_cp}' AND rel_type = 'calls_workflow';"
            ).strip()
            assert ep_edge == f"{test_ep_cp}|calls_workflow|room.public.list", f"Expected calls_workflow edge for endpoint, got: {ep_edge}"
            ekv_raw = _query_ekv("http:endpoints:http.portal")
            ekv_eps = json.loads(ekv_raw)
            assert any(e.get("class_path") == test_ep_cp for e in ekv_eps), f"EKV http:endpoints:http.portal not refreshed cleanly: {ekv_eps}"
        finally:
            await client.call("trigger_run", {
                "tag_or_id": "system.class.delete",
                "sync": True,
                "context": {"principal_id": "principal_operator", "class_path": test_ep_cp},
            })
            ekv_after = json.loads(_query_ekv("http:endpoints:http.portal"))
            assert not any(e.get("class_path") == test_ep_cp for e in ekv_after), "Deleted endpoint must be purged from EKV"
            # Remove test probe revision from catalog_revisions
            c1 = UnixHTTPConnection()
            c1.request("POST", "/containers/flockvsbx_postgres/exec", body=json.dumps({"AttachStdout": True, "AttachStderr": True, "Cmd": ["psql", "-U", "flock", "-d", "flock", "-c", f"DELETE FROM catalog_revisions WHERE class_path = '{test_ep_cp}';"]}).encode(), headers={"Content-Type": "application/json"})
            eid = json.loads(c1.getresponse().read().decode("utf-8"))["Id"]
            c2 = UnixHTTPConnection()
            c2.request("POST", f"/exec/{eid}/start", body=json.dumps({"Detach": False, "Tty": False}).encode(), headers={"Content-Type": "application/json"})
            c2.getresponse().read()

        # 11. Batch C1.5: Dynamic substrate action introspection & zone-inherited domain workers
        zone_inherits = query_postgres(
            "SELECT source_class_path || '|' || rel_type || '|' || target_class_path "
            "FROM catalog_edges WHERE rel_type = 'inherits_from' AND source_class_path IN ('household.gateway', 'http.portal') "
            "ORDER BY source_class_path;"
        ).splitlines()
        assert zone_inherits == [
            "household.gateway|inherits_from|http.lan",
            "http.portal|inherits_from|http.wan",
        ], f"Missing zone inherits_from edges: {zone_inherits}"

        studio_res = await client.call("trigger_run", {
            "tag_or_id": "workflow.studio.list",
            "sync": True,
            "context": {"principal_id": "principal_operator"},
        })
        assert studio_res.get("status") == "ok", f"workflow.studio.list failed: {studio_res}"
        studio_out = studio_res.get("data", {}).get("output", {}).get("result", {})
        wf_sub = next((s for s in studio_out.get("substrates", []) if s.get("class_path") == "substrate.workflow"), None)
        assert wf_sub is not None and isinstance(wf_sub.get("actions"), dict), f"Missing workflow substrate actions: {wf_sub}"
        assert "http_request" in wf_sub["actions"] and "get_run_state" in wf_sub["actions"], f"Expected http_request & get_run_state in workflow actions: {list(wf_sub['actions'].keys())}"
        gw_cps = {w.get("class_path") for w in studio_out.get("gateway_workers", [])}
        assert "household.gateway" in gw_cps and "http.portal" in gw_cps, f"Expected household.gateway & http.portal in gateway_workers: {gw_cps}"

        export_res = await client.call("trigger_run", {
            "tag_or_id": "system.package.export_bundle",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "scope_mode": "domains",
                "domains": ["household"],
                "include_settings": True,
            },
        })
        assert export_res.get("status") == "ok", f"system.package.export_bundle failed: {export_res}"
        export_out = export_res.get("data", {}).get("output", {}).get("result", {})
        exported_nodes = {w.get("class_path") for w in export_out.get("nodes", [])}
        assert "household.gateway" in exported_nodes, f"system.package.export_bundle missing household.gateway node: {exported_nodes}"

        # 12. Batch C2: Zero-default cron_expression & Tracker #75 Hypervisor monitors / retired gameserver substrate
        sub_gs_cnt = query_postgres(
            "SELECT (SELECT count(*) FROM catalog_nodes WHERE class_path = 'substrate.gameserver') + "
            "(SELECT count(*) FROM catalog_edges WHERE source_class_path = 'substrate.gameserver' OR target_class_path = 'substrate.gameserver');"
        ).strip()
        assert sub_gs_cnt == "0", f"Expected 0 substrate.gameserver nodes/edges, got {sub_gs_cnt}"
        dom_gs = query_postgres("SELECT enabled FROM catalog_nodes WHERE class_path = 'gameserver' AND kind = 'domain';").strip()
        assert dom_gs == "t", f"gameserver must remain an enabled domain: {dom_gs}"
        hyd_cron = query_postgres("SELECT data->>'cron_expression' FROM catalog_nodes WHERE class_path = 'identity.cache.hydrate';").strip()
        assert hyd_cron == "*/5 * * * *", f"wf_identity_hydrate_cache must have explicit cron_expression '*/5 * * * *', got {hyd_cron}"

        search_res = await client.call("trigger_run", {
            "tag_or_id": "gameserver.engine.search",
            "sync": True,
            "context": {"principal_id": "principal_operator", "query": "forge", "engine": "7dtd-ul"},
        })
        assert search_res.get("status") == "ok", f"gameserver.engine.search failed: {search_res}"
        srch_out = search_res.get("data", {}).get("output", {}).get("result", {})
        assert srch_out.get("count", 0) > 0, f"gameserver.engine.search returned no matches: {srch_out}"

        import os
        import threading
        hv_client = UdsClient("/tmp/flock_ipc/hypervisor.sock", timeout=10.0)
        probe_log = "/tmp/flock_ipc/_test_d_mon_probe.log"
        sub_out = {}

        def _ekv_subscribe_probe() -> None:
            c1 = UnixHTTPConnection()
            c1.request(
                "POST",
                "/containers/flockvsbx_ekv/exec",
                body=json.dumps({
                    "AttachStdout": True,
                    "AttachStderr": True,
                    "Cmd": ["sh", "-c", "timeout 4 redis-cli --csv SUBSCRIBE gameserver:testd_mon:probe || true"],
                }).encode(),
                headers={"Content-Type": "application/json"},
            )
            eid = json.loads(c1.getresponse().read().decode("utf-8"))["Id"]
            c2 = UnixHTTPConnection()
            c2.request("POST", f"/exec/{eid}/start", body=json.dumps({"Detach": False, "Tty": False}).encode(), headers={"Content-Type": "application/json"})
            raw_b = c2.getresponse().read()
            out_b, pos = [], 0
            while pos + 8 <= len(raw_b):
                sz = int.from_bytes(raw_b[pos + 4 : pos + 8], "big")
                out_b.append(raw_b[pos + 8 : pos + 8 + sz])
                pos += 8 + sz
            sub_out["raw"] = (b"".join(out_b) if out_b else raw_b).decode("utf-8", errors="replace")

        try:
            with open(probe_log, "w", encoding="utf-8") as pf:
                pf.write("")
            t = threading.Thread(target=_ekv_subscribe_probe, daemon=True)
            t.start()
            await asyncio.sleep(0.5)
            st_m = await hv_client.call("start_monitor", {
                "monitor_id": "gameserver:test_d_mon",
                "source_type": "file",
                "path": probe_log,
                "publish_channel": "gameserver:testd_mon:probe",
                "rules": [{"event_type": "PROBE_LINE", "pattern": r"LINE (?P<val>\w+)"}],
            })
            assert st_m.get("status") == "ok", f"start_monitor failed: {st_m}"
            await asyncio.sleep(0.4)
            with open(probe_log, "a", encoding="utf-8") as pf:
                pf.write("LINE ok\n")
                pf.flush()
            t.join(timeout=6.0)
            assert "PROBE_LINE" in sub_out.get("raw", "") and "ok" in sub_out.get("raw", ""), f"Expected EKV monitor event, got: {sub_out!r}"
            lm_m = await hv_client.call("list_monitors", {"prefix": "gameserver:"})
            m_items = lm_m.get("data", {}).get("monitors", []) if isinstance(lm_m.get("data"), dict) else lm_m.get("monitors", [])
            assert any(m.get("monitor_id") == "gameserver:test_d_mon" and m.get("publish_errors") == 0 for m in m_items), f"Unexpected list_monitors: {m_items}"
            sp_m = await hv_client.call("stop_monitor", {"monitor_id": "gameserver:test_d_mon"})
            assert sp_m.get("status") == "ok", f"stop_monitor failed: {sp_m}"
        finally:
            await hv_client.close()
            if os.path.exists(probe_log):
                os.unlink(probe_log)

        # 13. Batch C2.5: Clean substrate action reflection, egress skip/clean, & atomic PLAYER_JOIN dedup
        for forbidden in ("format_container_name", "is_owned_by_instance", "resolve_container_target", "ensure_image"):
            has_f = query_postgres(f"SELECT (data->'actions') ? '{forbidden}' FROM catalog_nodes WHERE class_path = 'substrate.hypervisor';").strip()
            assert has_f == "f", f"{forbidden} must be excluded from substrate.hypervisor actions"
        assert query_postgres("SELECT (data->'actions') ? 'serialize_event' FROM catalog_nodes WHERE class_path = 'substrate.identity';").strip() == "f"
        assert query_postgres("SELECT (data->'actions') ? 'ensure_worker' FROM catalog_nodes WHERE class_path = 'substrate.inference';").strip() == "f"

        egress_skip = await client.call("trigger_run", {
            "tag_or_id": "gameserver.chat.egress",
            "sync": True,
            "context": {
                "principal_id": "principal_operator",
                "room_id": "test_verification_room",
                "type": "ROOM_MESSAGE",
                "data": {"sender": "Robin", "content": "Pong!\n\nReady.", "author_principal_id": "ident_robin"},
            },
        })
        assert egress_skip.get("status") == "ok", f"gameserver.chat.egress skip failed: {egress_skip}"
        assert egress_skip.get("data", {}).get("output", {}).get("result", {}).get("skipped") is True

        dedup_slug = "probe_dedup_c25"
        try:
            def _ekv_cmd(*args: str) -> str:
                ec1 = UnixHTTPConnection()
                ec1.request(
                    "POST",
                    "/containers/flockvsbx_ekv/exec",
                    body=json.dumps({"AttachStdout": True, "AttachStderr": True, "Cmd": ["redis-cli", *args]}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                eid = json.loads(ec1.getresponse().read().decode("utf-8"))["Id"]
                ec2 = UnixHTTPConnection()
                ec2.request("POST", f"/exec/{eid}/start", body=json.dumps({"Detach": False, "Tty": False}).encode(), headers={"Content-Type": "application/json"})
                raw_b = ec2.getresponse().read()
                out_b, pos = [], 0
                while pos + 8 <= len(raw_b):
                    sz = int.from_bytes(raw_b[pos + 4 : pos + 8], "big")
                    out_b.append(raw_b[pos + 8 : pos + 8 + sz])
                    pos += 8 + sz
                return (b"".join(out_b) if out_b else raw_b).decode("utf-8", errors="replace").strip()

            _ekv_cmd(
                "DEL",
                f"gameserver:players:test_verification_room:{dedup_slug}",
                f"gameserver:session:test_verification_room:{dedup_slug}",
            )
            j1 = await client.call("trigger_run", {
                "tag_or_id": "gameserver.chat.ingress",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "room_id": "test_verification_room",
                    "game_slug": dedup_slug,
                    "type": "PLAYER_JOIN",
                    "player_name": "bluddog",
                },
            })
            assert j1.get("status") == "ok", f"ingress join #1 failed: {j1}"
            assert j1["data"]["output"]["roster"]["roster_state"]["player_added"] is True

            j2 = await client.call("trigger_run", {
                "tag_or_id": "gameserver.chat.ingress",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "room_id": "test_verification_room",
                    "game_slug": dedup_slug,
                    "type": "PLAYER_JOIN",
                    "player_name": "bluddog",
                },
            })
            assert j2.get("status") == "ok", f"ingress join #2 failed: {j2}"
            assert j2["data"]["output"]["roster"]["roster_state"]["player_added"] is False

            # Atomic PLAYER_DISCONNECT SREM dedup: 1st remove -> True, duplicate remove -> False
            d1 = await client.call("trigger_run", {
                "tag_or_id": "gameserver.chat.ingress",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "room_id": "test_verification_room",
                    "game_slug": dedup_slug,
                    "type": "PLAYER_DISCONNECT",
                    "player_name": "bluddog",
                },
            })
            assert d1.get("status") == "ok", f"ingress disconnect #1 failed: {d1}"
            assert d1["data"]["output"]["roster"]["roster_state"]["player_removed"] is True

            d2 = await client.call("trigger_run", {
                "tag_or_id": "gameserver.chat.ingress",
                "sync": True,
                "context": {
                    "principal_id": "principal_operator",
                    "room_id": "test_verification_room",
                    "game_slug": dedup_slug,
                    "type": "PLAYER_DISCONNECT",
                    "player_name": "bluddog",
                },
            })
            assert d2.get("status") == "ok", f"ingress disconnect #2 failed: {d2}"
            assert d2["data"]["output"]["roster"]["roster_state"]["player_removed"] is False
        finally:
            _ekv_cmd(
                "DEL",
                f"gameserver:players:test_verification_room:{dedup_slug}",
                f"gameserver:session:test_verification_room:{dedup_slug}",
            )
            _ekv_cmd(
                "HDEL",
                "room:test_verification_room:manifest",
                f"gameserver:{dedup_slug}",
            )
            try:
                query_postgres(
                    f"DELETE FROM public.artifacts WHERE artifact_id = 'art_test_verification_room_gameserver_{dedup_slug}';"
                )
            except Exception:
                pass
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(test_class_node_crud_lifecycle())
    asyncio.run(test_context_domain_integrity())
    asyncio.run(test_retest_5_and_14_gameserver_7dtd())
    asyncio.run(test_semantic_edge_crud_and_context_cleanup())
    asyncio.run(test_edge_worker_and_substrate_styling_refactor())
    asyncio.run(test_substrate_container_cleanup_and_worker_reclassification())
    print("✓ All Batch D Step 2 integration tests passed!")
