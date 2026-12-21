# SPDX-License-Identifier: Apache-2.0
"""
Per-User & Per-Role Token Quota Engine (#98).

Provides deterministic UTC window accounting (`daily_utc` / `monthly_utc`),
fail-closed pre-flight quota checks via `public.fn_resolve_principal_token_quota`,
fast EKV counter caching with cold-start hydration from `public.token_usage_ledger`,
and always-on best-effort passive metering across all inference paths.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

from sdk.exceptions import InvalidParamsError, QuotaExceededError
from substrate.inference.drivers.workpool_router import estimate_prompt_tokens

logger = logging.getLogger("flock.workflow.token_quota")

VALID_QUOTA_WINDOWS = ("daily_utc", "monthly_utc")
EKV_QUOTA_PREFIX = "cognition:quota:"


def _coerce_nonneg_int(val: Any) -> int:
    if val is None or isinstance(val, bool):
        return 0
    try:
        num = int(val)
        return num if num > 0 else 0
    except (TypeError, ValueError):
        return 0


def _coerce_optional_limit(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = int(val)
        return num if num >= 0 else None
    except (TypeError, ValueError):
        return None


def _decode_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def compute_utc_window(
    window_name: str,
    now_utc: Optional[datetime] = None,
) -> tuple[datetime, datetime, str, int]:
    """
    Compute `(bucket_start, reset_at, bucket_key, ttl_sec)` strictly in UTC
    matching PostgreSQL `date_trunc('day'|'month', ... AT TIME ZONE 'UTC')`.
    """
    win = str(window_name or "").strip().lower()
    if win not in VALID_QUOTA_WINDOWS:
        raise InvalidParamsError(
            f"[1004] Invalid token_quota_window {window_name!r}; expected one of {VALID_QUOTA_WINDOWS}."
        )
    if now_utc is None:
        dt = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        dt = now_utc.replace(tzinfo=timezone.utc)
    else:
        dt = now_utc.astimezone(timezone.utc)

    if win == "daily_utc":
        bucket_start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        reset_at = bucket_start + timedelta(days=1)
        bucket_key = bucket_start.strftime("%Y%m%d")
    else:
        bucket_start = dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if bucket_start.month == 12:
            reset_at = bucket_start.replace(year=bucket_start.year + 1, month=1)
        else:
            reset_at = bucket_start.replace(month=bucket_start.month + 1)
        bucket_key = bucket_start.strftime("%Y%m")

    ttl_sec = max(60, int((reset_at - dt).total_seconds()) + 300)
    return bucket_start, reset_at, bucket_key, ttl_sec


def ekv_quota_key(window_name: str, bucket_key: str, principal_id: str, is_cloud: bool) -> str:
    """Build deterministic EKV key for a principal's local or cloud token counter."""
    win = str(window_name or "").strip().lower()
    pid = str(principal_id or "").strip() or "guest"
    scope = "cloud" if is_cloud else "local"
    return f"{EKV_QUOTA_PREFIX}{win}:{bucket_key}:{pid}:{scope}"


def extract_principal_id_and_role(principal: Optional[dict[str, Any]]) -> tuple[str, str]:
    """Extract normalized `(principal_id, role_id)` from caller principal state."""
    if not isinstance(principal, dict):
        return "system", "system"
    pid = str(principal.get("principal_id") or "").strip()
    if not pid:
        pid = "system"
    role = str(principal.get("role_id") or principal.get("role") or "").strip().lower()
    if not role:
        if pid in ("system", "principal_system"):
            role = "system"
        elif pid == "principal_operator":
            role = "admin"
        else:
            role = "guest"
    return pid, role


async def _query_first_row(
    db_query_fn: Callable[[str, list[Any]], Awaitable[Any]],
    sql: str,
    params: list[Any],
) -> dict[str, Any]:
    raw = await db_query_fn(sql, params)
    if isinstance(raw, list):
        first = raw[0] if raw else {}
        return dict(first) if isinstance(first, dict) else {}
    return dict(raw) if isinstance(raw, dict) else {}


async def load_quota_runtime_config(
    db_query_fn: Callable[[str, list[Any]], Awaitable[Any]],
) -> dict[str, Any]:
    """Load and fail-closed validate `cognition.token_quota_enabled` and `cognition.token_quota_window`."""
    row = await _query_first_row(
        db_query_fn,
        "SELECT "
        "public.fn_resolve_setting('cognition.token_quota_enabled') AS enabled_row, "
        "public.fn_resolve_setting('cognition.token_quota_window') AS window_row;",
        [],
    )
    enabled_obj = _decode_json_obj(row.get("enabled_row"))
    window_obj = _decode_json_obj(row.get("window_row"))
    enabled_val = enabled_obj.get("value") if "value" in enabled_obj else None
    window_val = window_obj.get("value") if "value" in window_obj else None

    if not isinstance(enabled_val, bool):
        raise InvalidParamsError(
            "[1004] Setting 'cognition.token_quota_enabled' is missing or not a boolean (zero-default policy)."
        )
    if not isinstance(window_val, str) or window_val.strip().lower() not in VALID_QUOTA_WINDOWS:
        raise InvalidParamsError(
            f"[1004] Setting 'cognition.token_quota_window' is missing or invalid: {window_val!r} (zero-default policy)."
        )
    return {
        "enabled": enabled_val,
        "window": window_val.strip().lower(),
    }


async def resolve_principal_quota(
    db_query_fn: Callable[[str, list[Any]], Awaitable[Any]],
    principal: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Resolve effective principal quota via `public.fn_resolve_principal_token_quota`."""
    pid, caller_role = extract_principal_id_and_role(principal)
    row = await _query_first_row(
        db_query_fn,
        "SELECT public.fn_resolve_principal_token_quota($1::text) AS quota;",
        [pid],
    )
    q = _decode_json_obj(row.get("quota"))
    if not q:
        q = _decode_json_obj(row)
    role_id = str(q.get("role_id") or caller_role or "guest").strip().lower()
    exempt = bool(q.get("exempt")) or caller_role in ("admin", "system") or pid in (
        "system",
        "principal_system",
        "principal_operator",
    )
    return {
        "principal_id": str(q.get("principal_id") or pid),
        "role_id": role_id,
        "exempt": exempt,
        "token_quota_local": None if exempt else _coerce_optional_limit(q.get("token_quota_local")),
        "token_quota_cloud": None if exempt else _coerce_optional_limit(q.get("token_quota_cloud")),
        "local_source": "exempt" if exempt else str(q.get("local_source") or "unlimited"),
        "cloud_source": "exempt" if exempt else str(q.get("cloud_source") or "unlimited"),
    }


async def get_used_tokens(
    db_query_fn: Callable[[str, list[Any]], Awaitable[Any]],
    ekv_client: Any,
    window_name: str,
    bucket_start: datetime,
    reset_at: datetime,
    bucket_key: str,
    ttl_sec: int,
    principal_id: str,
    is_cloud: bool,
) -> int:
    """
    Return principal's tokens used in the active UTC window.
    Reads fast EKV cache when warm, hydrating from `public.token_usage_ledger` on miss.
    """
    key = ekv_quota_key(window_name, bucket_key, principal_id, is_cloud)
    if ekv_client is not None and hasattr(ekv_client, "get"):
        try:
            cached = await ekv_client.get(key)
            if cached is not None and str(cached).strip() != "":
                return max(0, int(str(cached).strip()))
        except Exception as exc:
            logger.debug("Token quota EKV read skipped for %s: %s", key, exc)

    row = await _query_first_row(
        db_query_fn,
        "SELECT COALESCE(SUM(total_tokens), 0)::bigint AS used "
        "FROM public.token_usage_ledger "
        "WHERE principal_id = $1::text "
        "  AND is_cloud = $2::boolean "
        "  AND created_at >= ($3::text)::timestamptz "
        "  AND created_at < ($4::text)::timestamptz;",
        [principal_id, bool(is_cloud), bucket_start.isoformat(), reset_at.isoformat()],
    )
    used = _coerce_nonneg_int(row.get("used"))

    if ekv_client is not None and hasattr(ekv_client, "set"):
        try:
            await ekv_client.set(key, str(used), ex=ttl_sec)
        except Exception as exc:
            logger.debug("Token quota EKV hydration skipped for %s: %s", key, exc)
    return used


async def check_quota_preflight(
    db_query_fn: Callable[[str, list[Any]], Awaitable[Any]],
    ekv_client: Any,
    principal: Optional[dict[str, Any]],
    is_cloud: bool,
    *,
    backend: str = "",
    engine_id: str = "",
    config: Optional[dict[str, Any]] = None,
    resolved: Optional[dict[str, Any]] = None,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Pre-flight check before inference dispatch.
    Raises `QuotaExceededError` (`[1010]`) when enabled, non-exempt, and limit == 0 or used >= limit.
    """
    cfg = config if isinstance(config, dict) else await load_quota_runtime_config(db_query_fn)
    if not bool(cfg.get("enabled")):
        return {"allowed": True, "reason": "disabled", "config": cfg}

    res_q = resolved if isinstance(resolved, dict) else await resolve_principal_quota(db_query_fn, principal)
    if bool(res_q.get("exempt")):
        return {"allowed": True, "reason": "exempt", "config": cfg, "resolved": res_q}

    limit = res_q.get("token_quota_cloud") if is_cloud else res_q.get("token_quota_local")
    if limit is None:
        return {"allowed": True, "reason": "unlimited", "config": cfg, "resolved": res_q}

    limit_int = int(limit)
    win = str(cfg["window"])
    bucket_start, reset_at, bucket_key, ttl_sec = compute_utc_window(win, now_utc=now_utc)
    reset_iso = reset_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    scope_label = "Cloud" if is_cloud else "Local"
    pid = str(res_q.get("principal_id") or "guest")

    if limit_int <= 0:
        raise QuotaExceededError(
            f"[1010] {scope_label} token quota is blocked for principal '{pid}' "
            f"(limit: 0 tokens per {win}; resets {reset_iso}).",
            principal_id=pid,
            is_cloud=bool(is_cloud),
            backend=backend,
            engine_id=engine_id,
            used=0,
            limit=0,
            window=win,
            reset_at=reset_iso,
        )

    used = await get_used_tokens(
        db_query_fn,
        ekv_client,
        win,
        bucket_start,
        reset_at,
        bucket_key,
        ttl_sec,
        pid,
        bool(is_cloud),
    )
    if used >= limit_int:
        raise QuotaExceededError(
            f"[1010] {scope_label} token quota exceeded for principal '{pid}': "
            f"{used:,} / {limit_int:,} tokens used in {win} window (resets {reset_iso}).",
            principal_id=pid,
            is_cloud=bool(is_cloud),
            backend=backend,
            engine_id=engine_id,
            used=used,
            limit=limit_int,
            window=win,
            reset_at=reset_iso,
        )

    return {
        "allowed": True,
        "reason": "under_limit",
        "used": used,
        "limit": limit_int,
        "window": win,
        "reset_at": reset_iso,
        "config": cfg,
        "resolved": res_q,
    }


async def record_token_usage(
    db_exec_fn: Callable[[str, list[Any]], Awaitable[Any]],
    db_query_fn: Callable[[str, list[Any]], Awaitable[Any]],
    ekv_client: Any,
    principal: Optional[dict[str, Any]],
    *,
    is_cloud: bool,
    backend: str,
    engine_id: str,
    profile_id: str,
    workpool_id: Optional[str] = None,
    workflow_class_path: Optional[str] = None,
    room_id: Optional[str] = None,
    usage: Optional[dict[str, Any]] = None,
    prompt_text: str = "",
    completion_text: str = "",
    config: Optional[dict[str, Any]] = None,
    now_utc: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Passive metering & quota debit executed unconditionally after every inference call
    (including when `cognition.token_quota_enabled = false` and for exempt roles).
    """
    pid, role_id = extract_principal_id_and_role(principal)
    raw_u = usage if isinstance(usage, dict) else {}
    p_tok = _coerce_nonneg_int(raw_u.get("prompt_tokens"))
    c_tok = _coerce_nonneg_int(raw_u.get("completion_tokens"))
    t_tok = _coerce_nonneg_int(raw_u.get("total_tokens"))
    if t_tok <= 0:
        if p_tok <= 0 and str(prompt_text or ""):
            p_tok = estimate_prompt_tokens(prompt_text)
        if c_tok <= 0 and str(completion_text or ""):
            c_tok = estimate_prompt_tokens(completion_text)
        t_tok = p_tok + c_tok
    elif p_tok + c_tok > t_tok:
        t_tok = p_tok + c_tok

    win = ""
    if isinstance(config, dict) and str(config.get("window") or "").strip().lower() in VALID_QUOTA_WINDOWS:
        win = str(config["window"]).strip().lower()
    else:
        try:
            loaded = await load_quota_runtime_config(db_query_fn)
            win = str(loaded["window"])
        except Exception:
            win = "daily_utc"

    ts_now = (
        datetime.now(timezone.utc)
        if now_utc is None
        else (now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc))
    )
    bucket_start, _reset_at, bucket_key, ttl_sec = compute_utc_window(win, now_utc=ts_now)
    usage_id = f"tok_{uuid.uuid4().hex[:16]}"

    ledger_recorded = False
    try:
        await db_exec_fn(
            "INSERT INTO public.token_usage_ledger ("
            "usage_id, principal_id, role_id, bucket_start, is_cloud, backend, engine_id, "
            "profile_id, workpool_id, workflow_class_path, room_id, "
            "prompt_tokens, completion_tokens, total_tokens, created_at"
            ") VALUES ("
            "$1::text, $2::text, $3::text, ($4::text)::timestamptz, $5::boolean, $6::text, $7::text, "
            "$8::text, NULLIF($9::text, ''), NULLIF($10::text, ''), NULLIF($11::text, ''), "
            "$12::integer, $13::integer, $14::integer, ($15::text)::timestamptz"
            ");",
            [
                usage_id,
                pid,
                role_id,
                bucket_start.isoformat(),
                bool(is_cloud),
                str(backend or "unknown").strip() or "unknown",
                str(engine_id or "unknown").strip() or "unknown",
                str(profile_id or "default").strip() or "default",
                str(workpool_id or "").strip(),
                str(workflow_class_path or "").strip(),
                str(room_id or "").strip(),
                p_tok,
                c_tok,
                t_tok,
                ts_now.isoformat(),
            ],
        )
        ledger_recorded = True
    except Exception as exc:
        logger.warning("Best-effort token_usage_ledger insert failed for principal '%s': %s", pid, exc)

    if t_tok > 0 and ekv_client is not None and hasattr(ekv_client, "exists") and hasattr(ekv_client, "incr"):
        key = ekv_quota_key(win, bucket_key, pid, bool(is_cloud))
        try:
            # Only increment warm EKV keys; cold keys hydrate the exact SQL SUM (including this row) on next preflight.
            if await ekv_client.exists(key):
                await ekv_client.incr(key, amount=t_tok)
                if hasattr(ekv_client, "expire"):
                    await ekv_client.expire(key, ttl_sec)
        except Exception as exc:
            logger.debug("Best-effort token quota EKV increment skipped for %s: %s", key, exc)

    return {
        "usage_id": usage_id,
        "principal_id": pid,
        "role_id": role_id,
        "is_cloud": bool(is_cloud),
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "total_tokens": t_tok,
        "ledger_recorded": ledger_recorded,
    }
