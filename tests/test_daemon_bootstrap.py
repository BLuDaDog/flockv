import asyncio
import json
import os
import pytest
from sdk.ipc.client import UdsClient
from substrate.daemon import SubstrateHost

@pytest.mark.asyncio
async def test_daemon_boots_database_dynamically(tmp_path):
    test_ipc_dir = str(tmp_path / "ipc")
    os.makedirs(test_ipc_dir, exist_ok=True)
    
    host = SubstrateHost("database", ipc_dir=test_ipc_dir)
    
    # Run host in background task
    task = asyncio.create_task(host.run())
    
    # Wait for UDS socket to become ready
    sock_path = os.path.join(test_ipc_dir, "database.sock")
    for _ in range(50):
        if os.path.exists(sock_path):
            break
        await asyncio.sleep(0.05)
    
    assert os.path.exists(sock_path), "database.sock was not created"
    
    # Test health check RPC
    client = UdsClient(sock_path, timeout=2.0)
    res = await client.call("health")
    assert res.get("status") == "healthy"
    assert res.get("substrate") == "database"

    # Test introspect RPC exposing parsed manifest
    intro = await client.call("introspect")
    assert intro.get("status") == "healthy"
    assert intro.get("substrate") == "database"
    assert intro.get("manifest") is not None
    assert intro["manifest"]["slug"] == "database"
    assert intro["manifest"]["name"] == "Database Substrate"
    assert isinstance(intro["manifest"]["tier"], int)
    assert "runtime" in intro["manifest"]

    # Test get_manifest RPC exposing parsed manifest
    manifest_res = await client.call("get_manifest")
    assert manifest_res.get("status") == "ok"
    assert manifest_res.get("manifest") is not None
    assert manifest_res["manifest"]["slug"] == "database"
    assert isinstance(manifest_res["manifest"]["tier"], int)

    # Also verify in-memory host.manifest is populated
    assert host.manifest is not None
    assert host.manifest["slug"] == "database"
    
    # Test an entity write/read roundtrip through the daemon dispatcher
    try:
        put_res = await client.call("put_entity", {
            "scope_type": "test_scope",
            "scope_id": "item_1",
            "entity_key": "meta",
            "entity_value": {"alpha": 42}
        })
        assert put_res.get("status") == "ok"

        get_res = await client.call("get_entity", {
            "scope_type": "test_scope",
            "scope_id": "item_1",
            "entity_key": "meta"
        })
        assert get_res.get("status") == "ok"
        assert get_res.get("data", {}).get("alpha") == 42
    finally:
        for clean_q in (
            "DELETE FROM catalog_nodes WHERE class_path = 'system.test_scope.meta';",
            "DELETE FROM catalog_nodes WHERE class_path = 'system.test_scope';",
            "DELETE FROM catalog_edges WHERE source_class_path LIKE 'system.test_scope%' OR target_class_path LIKE 'system.test_scope%';",
            "DELETE FROM catalog_revisions WHERE class_path LIKE 'system.test_scope%';",
        ):
            try:
                await client.call("execute", {"query": clean_q, "params": []})
            except Exception:
                pass
        await client.close()

    # Trigger graceful stop
    host._stop_event.set()
    await task
    assert not os.path.exists(sock_path)


@pytest.mark.asyncio
async def test_daemon_manifest_ports_and_mounts(tmp_path, monkeypatch):
    """Verify daemon reads tier 1 substrate manifest with mounts (hypervisor) and serves manifest via UDS IPC."""
    test_ipc_dir = str(tmp_path / "ipc_hypervisor")
    os.makedirs(test_ipc_dir, exist_ok=True)
    monkeypatch.setenv("FLOCK_STATE_URL", "redis://localhost:16379/0")

    host = SubstrateHost("hypervisor", ipc_dir=test_ipc_dir)
    assert host.manifest is not None
    assert host.manifest["slug"] == "hypervisor"
    assert host.manifest["tier"] == 1
    assert len(host.manifest["runtime"]["mounts"]) >= 1

    task = asyncio.create_task(host.run())
    sock_path = os.path.join(test_ipc_dir, "hypervisor.sock")
    for _ in range(50):
        if os.path.exists(sock_path):
            break
        await asyncio.sleep(0.05)
    assert os.path.exists(sock_path)

    client = UdsClient(sock_path, timeout=2.0)
    try:
        intro = await client.call("introspect")
        assert intro.get("manifest") is not None
        assert intro["manifest"]["slug"] == "hypervisor"
        assert intro["manifest"]["tier"] == 1

        manifest_rpc = await client.call("get_manifest")
        assert manifest_rpc.get("status") == "ok"
        assert manifest_rpc["manifest"]["slug"] == "hypervisor"
    finally:
        await client.close()
        host._stop_event.set()
        await task
        assert not os.path.exists(sock_path)
