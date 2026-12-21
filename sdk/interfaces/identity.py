# SPDX-License-Identifier: Apache-2.0
"""
Identity Driver Contract Interface for Flock OS.

Defines AbstractIdentityDriver, the pure Python ABC for cryptographic key
management, BIP-340 Schnorr signatures, and NIP-44 authenticated encryption.
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class AbstractIdentityDriver(ABC):
    """
    Abstract base class governing node cryptographic identity drivers.

    Protects sovereign private keys while exposing key derivation, payload
    signing, signature verification, and NIP-44 point-to-point encryption.
    """

    @abstractmethod
    async def get_node_pubkey(self) -> tuple[str, str]:
        """
        Retrieve the node's public key representations.

        Returns:
            Tuple of (npub, hex_pubkey) where npub is the Bech32-encoded public key
            and hex_pubkey is the 32-byte lowercase hexadecimal representation.
        """
        ...

    @abstractmethod
    async def sign_payload(self, message: str | bytes) -> str:
        """
        Produce a 64-byte BIP-340 Schnorr signature over a message or digest.

        Args:
            message: Raw string or byte sequence to sign.

        Returns:
            64-byte lowercase hexadecimal signature string.
        """
        ...

    @abstractmethod
    async def verify_signature(
        self,
        pubkey_hex: str,
        message: str | bytes,
        signature_hex: str,
    ) -> bool:
        """
        Validate a BIP-340 Schnorr signature against a public key.

        Args:
            pubkey_hex: 32-byte hexadecimal public key.
            message: Raw string or byte sequence that was signed.
            signature_hex: 64-byte hexadecimal signature string.

        Returns:
            True if the signature is cryptographically valid, False otherwise.
        """
        ...

    @abstractmethod
    async def nip44_encrypt(self, recipient_pubkey: str, plaintext: str) -> str:
        """
        Encrypt a plaintext string for a recipient using NIP-44 payload encryption.

        Args:
            recipient_pubkey: Recipient's 32-byte hex public key.
            plaintext: Unencrypted string payload.

        Returns:
            Base64-encoded NIP-44 ciphertext string.
        """
        ...

    @abstractmethod
    async def nip44_decrypt(self, sender_pubkey: str, ciphertext: str) -> str:
        """
        Decrypt a NIP-44 ciphertext payload sent by a known sender.

        Args:
            sender_pubkey: Sender's 32-byte hex public key.
            ciphertext: Base64-encoded NIP-44 ciphertext string.

        Returns:
            Decrypted plaintext string.
        """
        ...
