# SPDX-License-Identifier: Apache-2.0
"""
Unit and integration test suite for Identity Substrate and Secp256k1Driver.

Verifies:
- AbstractIdentityDriver contract compliance
- Deterministic key derivation (nsec -> npub, hex pubkey)
- Canonical NIP-01 event signing and BIP-340 Schnorr verification
- Tampered event rejection (flipped bits in sig, id, content, or pubkey)
- Pure-Python authenticated NIP-44 encryption/decryption envelope
- Principal resolution against database.sock IPC get_entity
- Substrate daemon dynamic bootstrapping and IPC RPC dispatch (health, sign_event, verify_event)
"""

from __future__ import annotations

import asyncio
import os
import pytest

from sdk.crypto.bech32 import bech32_encode, convertbits
from sdk.exceptions import DriverError
from sdk.interfaces.identity import AbstractIdentityDriver
from sdk.ipc.client import UdsClient
from sdk.ipc.server import UdsServer
from substrate.daemon import SubstrateHost
from substrate.identity.drivers.secp256k1_driver import Secp256k1Driver, Secp256k1IdentityDriver


@pytest.mark.asyncio
async def test_key_derivation_from_nsec_and_hex(tmp_path):
    """Verify deterministic key derivation from raw hex and Bech32 nsec strings."""
    test_hex = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"
    driver_hex = Secp256k1Driver(private_key_hex=test_hex)

    assert isinstance(driver_hex, AbstractIdentityDriver)
    # Class alias check
    assert issubclass(Secp256k1IdentityDriver, AbstractIdentityDriver)

    pub_hex = driver_hex.get_public_key()
    assert len(pub_hex) == 64
    assert all(c in "0123456789abcdef" for c in pub_hex)

    npub = driver_hex.get_npub()
    assert npub.startswith("npub1")

    # Verify get_node_pubkey tuple
    node_npub, node_hex = await driver_hex.get_node_pubkey()
    assert node_npub == npub
    assert node_hex == pub_hex

    # Bech32 nsec derivation
    data5 = convertbits(bytes.fromhex(test_hex), 8, 5)
    assert data5 is not None
    nsec_str = bech32_encode("nsec", data5)
    assert nsec_str.startswith("nsec1")

    # Test loading from file
    nsec_file = tmp_path / "node_nsec"
    nsec_file.write_text(nsec_str, encoding="utf-8")

    driver_file = Secp256k1Driver(node_nsec_path=str(nsec_file))
    assert driver_file.get_public_key() == pub_hex
    assert driver_file.get_npub() == npub

    await driver_hex.close()
    await driver_file.close()


@pytest.mark.asyncio
async def test_signing_and_verifying_canonical_events():
    """Verify canonical NIP-01 event creation, sha256 id generation, and BIP-340 Schnorr signing."""
    test_hex = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"
    driver = Secp256k1Driver(private_key_hex=test_hex)

    event_template = {
        "kind": 1,
        "content": "Hello Sovereign Nostr Mesh from FlockV OS",
        "tags": [["t", "flockv"], ["client", "identity_substrate"]],
        "created_at": 1789600000,
    }

    signed_event = await driver.sign_event(event_template)

    assert "id" in signed_event
    assert "sig" in signed_event
    assert signed_event["pubkey"] == driver.get_public_key()
    assert len(signed_event["id"]) == 64
    assert len(signed_event["sig"]) == 128

    # Signature verification
    is_valid = await driver.verify_event(signed_event)
    assert is_valid is True

    # Generic payload signing verification
    msg = "flockv:canonical:action:dispatch"
    payload_sig = await driver.sign_payload(msg)
    assert len(payload_sig) == 128
    assert await driver.verify_signature(driver.get_public_key(), msg, payload_sig) is True

    await driver.close()


@pytest.mark.asyncio
async def test_tampered_event_rejection():
    """Verify that any modification to event content, id, pubkey, or signature is rejected."""
    test_hex = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"
    driver = Secp256k1Driver(private_key_hex=test_hex)

    original_event = await driver.sign_event({
        "kind": 1,
        "content": "Original untampered message",
        "tags": [],
        "created_at": 1789600100,
    })
    assert await driver.verify_event(original_event) is True

    # 1. Tampered signature
    tampered_sig_event = dict(original_event)
    flipped_char = "0" if original_event["sig"][-1] != "0" else "1"
    tampered_sig_event["sig"] = original_event["sig"][:-1] + flipped_char
    assert await driver.verify_event(tampered_sig_event) is False

    # 2. Tampered content without recomputing id
    tampered_content_event = dict(original_event)
    tampered_content_event["content"] = "Malicious modified message"
    assert await driver.verify_event(tampered_content_event) is False

    # 3. Tampered event id
    tampered_id_event = dict(original_event)
    flipped_id_char = "0" if original_event["id"][-1] != "0" else "1"
    tampered_id_event["id"] = original_event["id"][:-1] + flipped_id_char
    assert await driver.verify_event(tampered_id_event) is False

    # 4. Tampered pubkey
    foreign_priv = "1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef"
    foreign_driver = Secp256k1Driver(private_key_hex=foreign_priv)
    tampered_pub_event = dict(original_event)
    tampered_pub_event["pubkey"] = foreign_driver.get_public_key()
    assert await driver.verify_event(tampered_pub_event) is False

    # 5. Missing required field
    incomplete_event = dict(original_event)
    del incomplete_event["sig"]
    assert await driver.verify_event(incomplete_event) is False

    await driver.close()
    await foreign_driver.close()


@pytest.mark.asyncio
async def test_nip44_encrypt_and_decrypt():
    """Verify pure-Python point-to-point authenticated encryption and decryption."""
    alice_priv = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"
    bob_priv = "1234567890abcdef1234567890abcdef1234567890abcdef1234567890abcdef"

    alice = Secp256k1Driver(private_key_hex=alice_priv)
    bob = Secp256k1Driver(private_key_hex=bob_priv)

    message = "Classified node configuration and cluster credentials."

    # 1. Alice encrypts for Bob using Bob's hex pubkey
    ciphertext = await alice.nip44_encrypt(bob.get_public_key(), message)
    assert isinstance(ciphertext, str)
    assert ciphertext != message

    # Bob decrypts from Alice
    decrypted = await bob.nip44_decrypt(alice.get_public_key(), ciphertext)
    assert decrypted == message

    # 2. Bob encrypts for Alice using Alice's Bech32 npub
    reply_msg = "Acknowledged. Cluster status is nominal."
    reply_cipher = await bob.nip44_encrypt(alice.get_npub(), reply_msg)

    # Alice decrypts reply
    alice_decrypted = await alice.nip44_decrypt(bob.get_npub(), reply_cipher)
    assert alice_decrypted == reply_msg

    # 3. Tampered ciphertext rejection (corrupted MAC)
    import base64
    raw_bytes = bytearray(base64.b64decode(ciphertext))
    raw_bytes[-1] ^= 0x01
    corrupted_cipher = base64.b64encode(raw_bytes).decode("utf-8")

    with pytest.raises(DriverError, match="MAC verification failed"):
        await bob.nip44_decrypt(alice.get_public_key(), corrupted_cipher)

    await alice.close()
    await bob.close()


@pytest.mark.asyncio
async def test_principal_resolution_against_mock_database_ipc(tmp_path):
    """Verify principal resolution querying database.sock via get_entity."""
    db_sock = str(tmp_path / "database.sock")

    entities_store = {
        ("identity", "principals", "npub1alice"): {
            "principal_id": "usr_alice_01",
            "role": "admin",
            "display_name": "Alice Administrator",
            "capabilities": ["*"],
        },
        ("identity", "principals", "charlie_developer"): {
            "principal_id": "usr_charlie_02",
            "role": "member",
            "display_name": "Charlie Dev",
            "capabilities": ["dispatch:inference:*", "dispatch:workflow:*"],
        },
    }

    async def db_dispatch(req: dict) -> dict:
        action = req.get("action")
        params = req.get("params", {})
        if action == "get_entity":
            key = (params.get("scope_type"), params.get("scope_id"), params.get("entity_key"))
            return {"status": "ok", "data": entities_store.get(key)}
        return {"status": "error", "error": f"Unknown action: {action}"}

    db_server = UdsServer(db_sock, db_dispatch)
    await db_server.serve()

    driver = Secp256k1Driver(
        db_socket_path=db_sock,
        private_key_hex="eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c",
    )
    try:
        # 1. Resolve registered npub principal
        res_alice = await driver.resolve_principal("npub1alice")
        assert res_alice["principal_id"] == "usr_alice_01"
        assert res_alice["role"] == "admin"
        assert res_alice["capabilities"] == ["*"]

        # 2. Resolve registered handle
        res_charlie = await driver.resolve_principal("charlie_developer")
        assert res_charlie["principal_id"] == "usr_charlie_02"
        assert res_charlie["role"] == "member"

        # 3. Resolve local node principal fallback
        res_self = await driver.resolve_principal("self")
        assert res_self["role"] == "admin"
        assert res_self["principal_id"] == driver.get_public_key()

        # 4. Unknown principal
        res_unknown = await driver.resolve_principal("unknown_entity_404")
        assert res_unknown == {}

    finally:
        await db_server.stop()
        await driver.close()


@pytest.mark.asyncio
async def test_daemon_bootstrap_and_ipc_dispatch(tmp_path, monkeypatch):
    """Verify identity substrate boots via SubstrateHost and dispatches IPC RPC commands."""
    ipc_dir = str(tmp_path / "ipc")
    os.makedirs(ipc_dir, exist_ok=True)
    id_sock = os.path.join(ipc_dir, "identity.sock")
    nsec_file = tmp_path / "node_nsec"
    nsec_file.write_text("eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c", encoding="utf-8")
    os.chmod(nsec_file, 0o600)
    monkeypatch.setenv("FLOCK_NODE_NSEC_PATH", str(nsec_file))

    host = SubstrateHost("identity", ipc_dir=ipc_dir)
    daemon_task = asyncio.create_task(host.run())

    # Wait for UDS socket to bind
    for _ in range(50):
        if os.path.exists(id_sock):
            break
        await asyncio.sleep(0.05)
    assert os.path.exists(id_sock)

    client = UdsClient(id_sock, timeout=5.0)
    try:
        # 1. Health check
        res_health = await client.call("health")
        assert res_health.get("status") == "healthy"
        assert res_health.get("substrate") == "identity"

        # 2. get_public_key & get_npub over IPC
        res_pub = await client.call("get_public_key")
        assert res_pub.get("status") == "ok"
        hex_pub = res_pub.get("data")
        assert len(hex_pub) == 64

        res_npub = await client.call("get_npub")
        assert res_npub.get("status") == "ok"
        npub_str = res_npub.get("data")
        assert npub_str.startswith("npub1")

        # 3. sign_event over IPC
        event_dict = {
            "kind": 1,
            "content": "Signed over UDS IPC socket",
            "tags": [],
            "created_at": 1789600500,
        }
        res_sign = await client.call("sign_event", {"event_dict": event_dict})
        assert res_sign.get("status") == "ok"
        signed = res_sign.get("data")
        assert "id" in signed
        assert "sig" in signed
        assert signed["pubkey"] == hex_pub

        # 4. verify_event over IPC
        res_ver = await client.call("verify_event", {"event_dict": signed})
        assert res_ver.get("status") == "ok"
        assert res_ver.get("data") is True

        # Tampered verify over IPC
        signed["content"] = "Tampered content over IPC"
        res_tampered = await client.call("verify_event", {"event_dict": signed})
        assert res_tampered.get("status") == "ok"
        assert res_tampered.get("data") is False

    finally:
        await client.close()
        host._stop_event.set()
        await daemon_task
