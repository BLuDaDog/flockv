# SPDX-License-Identifier: Apache-2.0
"""Sovereign EKV authentication credential loader for RedisStateDriver & RedisBusDriver."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent


def load_env_file(path: str) -> dict[str, str]:
    """Parse KEY=VALUE pairs from an env file without logging or mutating os.environ."""
    parsed: dict[str, str] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.strip()
            if not raw or raw.startswith("#") or "=" not in raw:
                continue
            k, v = raw.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k:
                parsed[k] = v
    return parsed


def resolve_sovereign_ekv_credentials() -> tuple[str, str] | None:
    """
    Resolve `(username, password)` for the sovereign EKV ACL user.

    If `FLOCK_EKV_SOVEREIGN_FILE` is explicitly set and missing/incomplete, raises
    `ValueError` (fail-closed `[1003]`). Otherwise returns None when no secret file
    is provisioned on disk (e.g., isolated localhost unit tests).
    """
    explicit = os.environ.get("FLOCK_EKV_SOVEREIGN_FILE", "").strip()
    if explicit:
        if not os.path.isfile(explicit):
            raise ValueError(
                f"[1003] FLOCK_EKV_SOVEREIGN_FILE does not exist: {explicit}"
            )
        candidates = [explicit]
        require_non_empty = True
    else:
        candidates = [
            "/run/secrets/ekv_sovereign.env",
            str(_REPO_ROOT / "secrets" / "ekv_sovereign.env"),
            "secrets/ekv_sovereign.env",
        ]
        require_non_empty = False

    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        vals = load_env_file(path)
        user = vals.get("FLOCK_EKV_SOVEREIGN_USER", "").strip()
        pw = vals.get("FLOCK_EKV_SOVEREIGN_PASS", "").strip()
        if not user or not pw:
            raise ValueError(
                f"[1003] Sovereign EKV secret file {path} missing FLOCK_EKV_SOVEREIGN_USER or FLOCK_EKV_SOVEREIGN_PASS."
            )
        return user, pw

    if require_non_empty:
        raise ValueError("[1003] Unable to read sovereign EKV credentials.")
    return None


def resolve_ekv_connection_kwargs(url: str) -> tuple[str, dict[str, Any]]:
    """
    Return `(url, auth_kwargs)` for `redis.asyncio.from_url`.

    Preserves URLs that already embed explicit credentials.
    """
    parsed = urlparse(url)
    if parsed.password is not None:
        return url, {}
    creds = resolve_sovereign_ekv_credentials()
    if creds is None:
        return url, {}
    user, pw = creds
    return url, {"username": user, "password": pw}
