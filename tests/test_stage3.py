# SPDX-License-Identifier: Apache-2.0
"""Verification suite for Stage 3 (Durable Storage & Identity)."""

import pytest
from sdk.exceptions import DriverConnectionError
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.identity.drivers.secp256k1_driver import Secp256k1IdentityDriver


@pytest.mark.asyncio
async def test_secp256k1_identity_signing_and_verification():
    # Deterministic test key
    test_key = "eab32dd3451a44e5d6d84a7e94e772b15e4f451f2b6a9a7b5e4c3d2e1f0a9b8c"
    driver = Secp256k1IdentityDriver(test_key)

    npub, pubkey_hex = await driver.get_node_pubkey()
    assert npub.startswith("npub1")
    assert len(pubkey_hex) == 64

    # Sign and verify payload
    payload = "flockv:canonical:action:dispatch"
    signature = await driver.sign_payload(payload)
    assert len(signature) == 128  # 64-byte Schnorr signature in hex

    is_valid = await driver.verify_signature(pubkey_hex, payload, signature)
    assert is_valid is True

    # Tamper check
    is_tampered = await driver.verify_signature(pubkey_hex, "tampered:payload", signature)
    assert is_tampered is False


@pytest.mark.asyncio
async def test_postgres_driver_entities():
    try:
        driver = PostgresDriver(os.environ.get("FLOCK_DATABASE_URL"))
    except ValueError as exc:
        pytest.skip(f"Live PostgreSQL DSN/secret not configured: {exc}")
    try:
        await driver.connect()

        # Verify composite put_entity and get_entity
        entity_payload = {
            "allocated_ram_gb": 16,
            "max_players": 8,
            "world_seed": "Navezgane01"
        }
        ok = await driver.put_entity("workflow", "wf_7dtd", "profile_undead_legacy", entity_payload)
        assert ok is True

        retrieved = await driver.get_entity("workflow", "wf_7dtd", "profile_undead_legacy")
        assert retrieved == entity_payload

    except (DriverConnectionError, OSError) as exc:
        pytest.skip(f"Live PostgreSQL not reachable on 5432: {exc}")
    finally:
        await driver.close()
