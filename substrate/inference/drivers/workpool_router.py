# SPDX-License-Identifier: Apache-2.0
"""
Named Cognitive Workpool Router (`kind = 'workpool'`).

Resolves named workpools or direct `kind = 'cognitive_profile'` references, enforces
preflight context-window checks (`max_model_len`), tracks EKV cooldowns on
transport/availability errors (`429`/`5xx`/timeout/connection), tracks live EKV per-engine
in-flight calls (`cognition:engine:inflight:<engine_id>`), supports `priority_fallback`,
atomic EKV `round_robin`, and `least_busy` strategies, and executes strictly within
`flockvsbx_workflow` so `flockvsbx_inference` stays air-gapped.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
from typing import Any, Awaitable, Callable, Optional

from sdk.exceptions import DriverConnectionError, DriverError, InvalidParamsError, QuotaExceededError
from sdk.ipc.client import UdsClient
from substrate.inference.drivers.cloud_api_client import ALL_BACKENDS, generate_cloud, is_cloud_backend
from substrate.workflow.drivers.http_client import EndpointContractError

logger = logging.getLogger("flock.inference.workpool_router")

COOLDOWN_KEY_PREFIX = "cognition:workpool:cooldown:"
INFLIGHT_KEY_PREFIX = "cognition:engine:inflight:"
RR_KEY_TEMPLATE = "cognition:workpool:{pool_id}:rr"
VALID_STRATEGIES = ("priority_fallback", "round_robin", "least_busy")

_LOCAL_RR_COUNTERS: dict[str, int] = {}
_LOCAL_ENGINE_INFLIGHT: dict[str, int] = {}
_TRANSIENT_HTTP_RE = re.compile(r"\bhttp(?:\s+status)?\s*(?:429|5\d{2})\b", re.IGNORECASE)
_CONTEXT_OVERFLOW_MARKERS = (
    "maximum context length",
    "context_length_exceeded",
    "too many tokens",
    "context window",
    "exceeds the available context size",
    "n_ctx",
)
_COOLDOWN_TEXT_MARKERS = (
    "timeout",
    "timed out",
    "connection",
    "unavailable",
    "socket",
    "refused",
    "reset by peer",
    "rate limit",
    "overloaded",
    "temporarily",
    "broken pipe",
    "eof",
)


def _coerce_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _decode_json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return dict(val) if isinstance(val, dict) else {}


def estimate_prompt_tokens(prompt: str) -> int:
    """Fast deterministic token estimator (~4 chars/token, minimum 1)."""
    return max(1, (len(str(prompt or "")) + 3) // 4)


def check_context_fits(
    prompt: str,
    max_model_len: Optional[int],
    requested_max_tokens: Optional[int],
) -> tuple[bool, int, int]:
    """
    Verify prompt fits within `max_model_len` with a modest output reserve.

    Returns `(fits, estimated_prompt_tokens, effective_max_model_len)`.
    """
    est = estimate_prompt_tokens(prompt)
    mml = _coerce_int(max_model_len)
    if mml is None or mml <= 0:
        return True, est, 0
    req_out = _coerce_int(requested_max_tokens)
    base_out = 256 if req_out is None else max(0, req_out)
    reserve = min(base_out, max(64, mml // 4))
    fits = est < mml and (est + reserve) <= mml
    return fits, est, mml


def is_cooldown_worthy_error(exc: Exception) -> bool:
    """Return True for transport/availability/429/5xx/timeout errors; False for validation/400/context overflow."""
    if isinstance(exc, InvalidParamsError):
        return False
    msg = str(exc or "").lower()
    if any(tok in msg for tok in _CONTEXT_OVERFLOW_MARKERS):
        return False
    if re.search(r"\bhttp(?:\s+status)?\s*400\b", msg):
        return False
    if isinstance(exc, (DriverConnectionError, TimeoutError, asyncio.TimeoutError, ConnectionError, OSError, EndpointContractError)):
        return True
    if _TRANSIENT_HTTP_RE.search(msg):
        return True
    if any(tok in msg for tok in _COOLDOWN_TEXT_MARKERS):
        return True
    return False


async def _resolve_outbound_endpoint(
    db_client: Any,
    prof_key: str,
    prof_data: dict[str, Any],
) -> Optional[dict[str, Any]]:
    ep_cp = str(prof_data.get("endpoint_class_path") or "").strip()
    if not ep_cp:
        return None
    ep_res = await db_client.call(
        "query_one",
        {
            "query": (
                "SELECT data FROM public.catalog_nodes "
                "WHERE class_path = $1::text AND kind = 'endpoint' "
                "AND enabled = true AND data->>'direction' = 'outbound' "
                "LIMIT 1;"
            ),
            "params": [ep_cp],
        },
    )
    ep_row = ep_res.get("data") if isinstance(ep_res, dict) else None
    raw_ep = ep_row.get("data") if isinstance(ep_row, dict) else None
    ep_data = _decode_json_dict(raw_ep)
    if not ep_data:
        raise InvalidParamsError(
            f"[1004] Cloud cognitive profile '{prof_key}' references unknown or disabled outbound endpoint '{ep_cp}'."
        )
    return ep_data


async def _resolve_member_entry(
    db_client: Any,
    prof_id: str,
    name: str,
    prof_data: dict[str, Any],
    *,
    engine_id: str = "",
) -> dict[str, Any]:
    backend = str(prof_data.get("backend") or "").strip().lower()
    if not backend or backend not in ALL_BACKENDS:
        raise DriverError(
            f"[5003] Cognitive profile '{prof_id}' is missing valid 'backend' specification (got {prof_data.get('backend')!r})."
        )
    ep_data: Optional[dict[str, Any]] = None
    if is_cloud_backend(backend):
        ep_data = await _resolve_outbound_endpoint(db_client, prof_id, prof_data)
    resolved_eng = str(engine_id or prof_data.get("engine_id") or prof_id).strip() or prof_id
    return {
        "profile_id": prof_id,
        "engine_id": resolved_eng,
        "name": name or prof_id,
        "data": prof_data,
        "endpoint_data": ep_data,
        "max_model_len": _coerce_int(prof_data.get("max_model_len")),
    }


async def _acquire_engine_inflight(state: Any, engine_id: str, ttl_sec: int = 240) -> int:
    eng = str(engine_id or "").strip()
    if not eng:
        return 0
    key = f"{INFLIGHT_KEY_PREFIX}{eng}"
    eff_ttl = max(60, int(ttl_sec))
    if state is not None and hasattr(state, "incr"):
        try:
            cur = int(await state.incr(key, 1))
            if hasattr(state, "expire"):
                await state.expire(key, eff_ttl)
            return max(1, cur)
        except Exception as exc:
            logger.debug("EKV inflight acquire unavailable for '%s', using process counter: %s", eng, exc)
    nxt = max(0, int(_LOCAL_ENGINE_INFLIGHT.get(eng, 0))) + 1
    _LOCAL_ENGINE_INFLIGHT[eng] = nxt
    return nxt


async def _release_engine_inflight(state: Any, engine_id: str) -> int:
    eng = str(engine_id or "").strip()
    if not eng:
        return 0
    key = f"{INFLIGHT_KEY_PREFIX}{eng}"
    if state is not None:
        try:
            if hasattr(state, "decr_floor"):
                return int(await state.decr_floor(key, 0))
            if hasattr(state, "incr"):
                cur = int(await state.incr(key, -1))
                if cur <= 0 and hasattr(state, "del_key"):
                    await state.del_key(key)
                    return 0
                return max(0, cur)
        except Exception as exc:
            logger.debug("EKV inflight release unavailable for '%s', using process counter: %s", eng, exc)
    rem = max(0, int(_LOCAL_ENGINE_INFLIGHT.get(eng, 0)) - 1)
    if rem == 0:
        _LOCAL_ENGINE_INFLIGHT.pop(eng, None)
    else:
        _LOCAL_ENGINE_INFLIGHT[eng] = rem
    return rem


async def _read_engine_inflight(state: Any, engine_id: str) -> int:
    eng = str(engine_id or "").strip()
    if not eng:
        return 0
    key = f"{INFLIGHT_KEY_PREFIX}{eng}"
    if state is not None and hasattr(state, "get"):
        try:
            raw = await state.get(key)
            if raw is None or str(raw).strip() == "":
                return 0
            return max(0, int(raw))
        except Exception:
            pass
    return max(0, int(_LOCAL_ENGINE_INFLIGHT.get(eng, 0)))


async def resolve_workpool_or_profile(db_client: Any, model_profile: str) -> Optional[dict[str, Any]]:
    """
    Resolve `model_profile` against enabled `kind = 'workpool'` first (applying active mode deltas
    via `public.fn_resolve_effective_workpool`), then direct enabled `cognitive_profile`.
    """
    prof_key = str(model_profile or "").strip()
    if not prof_key:
        return None

    res = await db_client.call(
        "query_one",
        {
            "query": (
                "SELECT wp.class_path, wp.node_id, 'workpool'::text AS kind, wp.title, "
                "jsonb_build_object("
                "'pool_id', wp.pool_id, "
                "'strategy', wp.strategy, "
                "'base_strategy', wp.base_strategy, "
                "'members', wp.members, "
                "'cooldown_sec', wp.cooldown_sec, "
                "'effective_source', wp.effective_source"
                ") AS data, ''::text AS engine_id, 1 AS rnk, 0 AS exact_ord "
                "FROM public.fn_resolve_effective_workpool($1::text) wp "
                "WHERE wp.enabled = true "
                "UNION ALL "
                "SELECT class_path, node_id, 'cognitive_profile'::text AS kind, title, effective_data AS data, "
                "COALESCE(engine_id, '') AS engine_id, 2 AS rnk, "
                "CASE WHEN (profile_id = $1::text OR class_path = $1::text) THEN 0 ELSE 1 END AS exact_ord "
                "FROM public.v_cognitive_profiles_resolved "
                "WHERE enabled = true "
                "AND (profile_id = $1::text OR class_path = $1::text "
                "OR class_path = 'cognition.profile.' || $1::text "
                "OR class_path = 'inference.profile.' || $1::text) "
                "ORDER BY rnk ASC, exact_ord ASC "
                "LIMIT 1;"
            ),
            "params": [prof_key],
        },
    )
    row = res.get("data") if isinstance(res, dict) else None
    if not isinstance(row, dict):
        return None

    row_data = _decode_json_dict(row.get("data"))
    row_kind = str(row.get("kind") or "").strip().lower()
    is_workpool = row_kind == "workpool" or (
        not row_kind and (isinstance(row_data.get("members"), list) or "pool_id" in row_data)
    )

    if not is_workpool:
        prof_id = str(row.get("profile_id") or row.get("node_id") or prof_key).strip()
        member = await _resolve_member_entry(
            db_client,
            prof_id,
            str(row.get("name") or row.get("title") or prof_id),
            row_data,
            engine_id=str(row.get("engine_id") or row_data.get("engine_id") or prof_id).strip(),
        )
        return {"kind": "cognitive_profile", "member": member}

    pool_id = str(
        row_data.get("pool_id") or re.sub(r"^workpool_", "", str(row.get("node_id") or "")) or prof_key
    ).strip()
    strategy = str(row_data.get("strategy") or "priority_fallback").strip().lower()
    if strategy not in VALID_STRATEGIES:
        strategy = "priority_fallback"
    cooldown_val = _coerce_int(row_data.get("cooldown_sec"))
    cooldown_sec = max(0, min(600, cooldown_val if cooldown_val is not None else 60))

    raw_members = [str(m or "").strip() for m in (row_data.get("members") or []) if str(m or "").strip()]
    if not raw_members:
        raise DriverError(f"[5003] Workpool '{pool_id}' has no enabled cognitive_profile members.")

    expanded_refs = list(dict.fromkeys(
        raw_members + [f"cognition.profile.{m}" for m in raw_members if "." not in m]
    ))
    mem_res = await db_client.call(
        "query",
        {
            "query": (
                "SELECT class_path, node_id, title, COALESCE(engine_id, '') AS engine_id, effective_data AS data "
                "FROM public.v_cognitive_profiles_resolved "
                "WHERE enabled = true "
                "AND (profile_id = ANY($1::text[]) OR class_path = ANY($1::text[]));"
            ),
            "params": [expanded_refs],
        },
    )
    mem_rows = mem_res.get("data") if isinstance(mem_res, dict) else []
    by_ref: dict[str, dict[str, Any]] = {}
    for mr in mem_rows or []:
        if not isinstance(mr, dict):
            continue
        for key_col in (mr.get("node_id"), mr.get("class_path")):
            if key_col:
                by_ref[str(key_col)] = mr

    resolved_members: list[dict[str, Any]] = []
    for m_ref in raw_members:
        mr = by_ref.get(m_ref) or by_ref.get(f"cognition.profile.{m_ref}")
        if not mr:
            continue
        m_id = str(mr.get("node_id") or m_ref).strip()
        m_data = _decode_json_dict(mr.get("data"))
        resolved_members.append(
            await _resolve_member_entry(
                db_client,
                m_id,
                str(mr.get("title") or m_id),
                m_data,
                engine_id=str(mr.get("engine_id") or m_data.get("engine_id") or m_id).strip(),
            )
        )

    if not resolved_members:
        raise DriverError(f"[5003] Workpool '{pool_id}' has no enabled cognitive_profile members.")

    return {
        "kind": "workpool",
        "pool_id": pool_id,
        "class_path": str(row.get("class_path") or f"cognition.workpool.{pool_id}"),
        "strategy": strategy,
        "cooldown_sec": cooldown_sec,
        "effective_source": str(row_data.get("effective_source") or "base"),
        "members": resolved_members,
    }


async def order_members_for_dispatch(
    pool_id: str,
    strategy: str,
    members: list[dict[str, Any]],
    state: Any = None,
    inflight_map: Optional[dict[str, int]] = None,
) -> list[dict[str, Any]]:
    """Order workpool members according to `priority_fallback`, `round_robin`, or `least_busy`."""
    strat = str(strategy or "priority_fallback").strip().lower()
    if not members or len(members) == 1:
        return list(members)

    if strat == "least_busy":
        counts: dict[str, int] = dict(inflight_map) if isinstance(inflight_map, dict) else {}
        for m in members:
            eng = str(m.get("engine_id") or (m.get("data") or {}).get("engine_id") or m.get("profile_id") or "").strip()
            if eng and eng not in counts:
                counts[eng] = await _read_engine_inflight(state, eng)
        indexed = list(enumerate(members))
        indexed.sort(
            key=lambda pair: (
                counts.get(
                    str(pair[1].get("engine_id") or (pair[1].get("data") or {}).get("engine_id") or pair[1].get("profile_id") or "").strip(),
                    0,
                ),
                pair[0],
            )
        )
        return [pair[1] for pair in indexed]

    if strat != "round_robin":
        return list(members)

    rr_key = RR_KEY_TEMPLATE.format(pool_id=pool_id)
    counter: Optional[int] = None
    if state is not None and hasattr(state, "incr"):
        try:
            counter = int(await state.incr(rr_key))
        except Exception as exc:
            logger.debug("EKV RR incr unavailable for '%s', using local counter: %s", pool_id, exc)
            counter = None

    if counter is None:
        counter = _LOCAL_RR_COUNTERS.get(pool_id, 0) + 1
        _LOCAL_RR_COUNTERS[pool_id] = counter

    start = (counter - 1) % len(members)
    return list(members[start:]) + list(members[:start])


async def _invoke_member(
    *,
    member: dict[str, Any],
    prompt: str,
    sampling_params: Optional[dict[str, Any]],
    inf_sock: Optional[str],
    timeout: float,
    cloud_caller: Callable[..., Awaitable[dict[str, Any]]],
    local_caller: Optional[Callable[..., Awaitable[dict[str, Any]]]],
) -> dict[str, Any]:
    prof_id = str(member.get("profile_id") or "default")
    prof_data = member.get("data") if isinstance(member.get("data"), dict) else {}
    ep_data = member.get("endpoint_data") if isinstance(member.get("endpoint_data"), dict) else None

    if is_cloud_backend(prof_data.get("backend")):
        cloud_out = await cloud_caller(
            prof_data,
            prompt,
            sampling_params=sampling_params if isinstance(sampling_params, dict) else None,
            endpoint_data=ep_data,
        )
        return dict(cloud_out) if isinstance(cloud_out, dict) else {"text": str(cloud_out or "")}

    if local_caller is not None:
        raw_res = await local_caller(prof_id, prompt, sampling_params, timeout=timeout)
    else:
        if not inf_sock or not os.path.exists(inf_sock):
            raise DriverConnectionError(f"Substrate socket for 'inference' not found at {inf_sock}")
        client = UdsClient(inf_sock, timeout=timeout)
        try:
            raw_res = await client.call(
                "generate",
                {
                    "prompt": prompt,
                    "model_profile": prof_id,
                    "sampling_params": sampling_params,
                },
            )
        finally:
            await client.close()

    if isinstance(raw_res, dict) and raw_res.get("status") == "error":
        raise DriverError(str(raw_res.get("error") or f"Local inference failed for '{prof_id}'"))
    if isinstance(raw_res, dict) and isinstance(raw_res.get("data"), dict):
        return dict(raw_res["data"])
    return dict(raw_res) if isinstance(raw_res, dict) else {"text": str(raw_res or "")}


async def _get_cooldown(state: Any, profile_id: str) -> bool:
    if state is None or not hasattr(state, "get"):
        return False
    try:
        val = await state.get(f"{COOLDOWN_KEY_PREFIX}{profile_id}")
        return bool(val)
    except Exception:
        return False


async def _set_cooldown(state: Any, profile_id: str, reason: str, cooldown_sec: int) -> bool:
    if state is None or cooldown_sec <= 0 or not hasattr(state, "set"):
        return False
    try:
        await state.set(f"{COOLDOWN_KEY_PREFIX}{profile_id}", str(reason or "error")[:200], ex=int(cooldown_sec))
        return True
    except Exception:
        return False


async def dispatch_via_workpool_or_profile(
    *,
    prompt: str,
    model_profile: str,
    sampling_params: Optional[dict[str, Any]] = None,
    db_sock: Optional[str] = None,
    inf_sock: Optional[str] = None,
    state: Any = None,
    timeout: float = 180.0,
    allow_offline_fallback: bool = False,
    quota_preflight: Optional[Callable[..., Awaitable[Any]]] = None,
    _cloud_caller: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None,
    _local_caller: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None,
    _resolved_override: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """
    Dispatch inference through a named workpool (with failover, preflight `max_model_len`,
    and EKV cooldowns) or a direct cognitive profile.
    """
    prof_name = str(model_profile or "default").strip() or "default"
    cloud_fn = _cloud_caller or generate_cloud

    resolved = _resolved_override
    if resolved is None and db_sock and os.path.exists(db_sock):
        db_client = UdsClient(db_sock, timeout=10.0)
        try:
            resolved = await resolve_workpool_or_profile(db_client, prof_name)
        finally:
            await db_client.close()

    inflight_ttl = max(int(math.ceil(float(timeout or 180.0))) + 60, 120)

    # Workpool dispatch path
    if isinstance(resolved, dict) and resolved.get("kind") == "workpool":
        pool_id = str(resolved.get("pool_id") or prof_name)
        strategy = str(resolved.get("strategy") or "priority_fallback")
        cooldown_sec = int(resolved.get("cooldown_sec") if resolved.get("cooldown_sec") is not None else 60)
        members = list(resolved.get("members") or [])

        inflight_snapshot: dict[str, int] = {}
        for m in members:
            eng = str(m.get("engine_id") or (m.get("data") or {}).get("engine_id") or m.get("profile_id") or "").strip()
            if eng and eng not in inflight_snapshot:
                inflight_snapshot[eng] = await _read_engine_inflight(state, eng)

        ordered = await order_members_for_dispatch(
            pool_id,
            strategy,
            members,
            state=state,
            inflight_map=inflight_snapshot,
        )

        ready: list[dict[str, Any]] = []
        cooling: list[dict[str, Any]] = []
        for m in ordered:
            m_id = str(m.get("profile_id") or "")
            if cooldown_sec > 0 and await _get_cooldown(state, m_id):
                cooling.append(m)
            else:
                ready.append(m)

        attempts: list[dict[str, Any]] = []
        if ready:
            for cm in cooling:
                attempts.append({"profile_id": str(cm.get("profile_id") or ""), "status": "skipped_cooldown"})

        candidates = ready + cooling
        req_max_tokens = sampling_params.get("max_tokens") if isinstance(sampling_params, dict) else None
        errors: list[str] = []
        all_offline = True
        last_quota_error: Optional[QuotaExceededError] = None
        any_non_quota_failure = False

        for member in candidates:
            m_id = str(member.get("profile_id") or "")
            m_data = member.get("data") if isinstance(member.get("data"), dict) else {}
            eng_id = str(member.get("engine_id") or m_data.get("engine_id") or m_id).strip()
            backend = str(m_data.get("backend") or "").strip().lower()
            if not backend or backend not in ALL_BACKENDS:
                raise DriverError(
                    f"[5003] Cognitive profile '{m_id}' is missing valid 'backend' specification (got {m_data.get('backend')!r})."
                )
            fits, est_toks, mml = check_context_fits(prompt, member.get("max_model_len"), req_max_tokens)
            if not fits:
                all_offline = False
                any_non_quota_failure = True
                attempts.append({
                    "profile_id": m_id,
                    "engine_id": eng_id,
                    "status": "context_overflow",
                    "estimated_tokens": est_toks,
                    "max_model_len": mml,
                    "cooldown_applied": False,
                })
                errors.append(f"{m_id}: context_overflow (~{est_toks} > max_model_len {mml})")
                continue

            if quota_preflight is not None:
                try:
                    await quota_preflight(
                        is_cloud=is_cloud_backend(backend),
                        backend=backend,
                        engine_id=eng_id,
                        profile_id=m_id,
                        workpool_id=pool_id,
                    )
                except QuotaExceededError as q_exc:
                    all_offline = False
                    last_quota_error = q_exc
                    attempts.append({
                        "profile_id": m_id,
                        "engine_id": eng_id,
                        "status": "quota_exceeded",
                        "backend": backend,
                        "is_cloud": is_cloud_backend(backend),
                        "cooldown_applied": False,
                        "error": str(q_exc)[:240],
                    })
                    errors.append(f"{m_id}: {q_exc}")
                    continue

            pre_inflight = inflight_snapshot.get(eng_id, 0)
            await _acquire_engine_inflight(state, eng_id, inflight_ttl)
            try:
                out_data = await _invoke_member(
                    member=member,
                    prompt=prompt,
                    sampling_params=sampling_params,
                    inf_sock=inf_sock,
                    timeout=timeout,
                    cloud_caller=cloud_fn,
                    local_caller=_local_caller,
                )
                attempts.append({
                    "profile_id": m_id,
                    "engine_id": eng_id,
                    "engine_inflight": pre_inflight,
                    "status": "ok",
                    "backend": backend,
                    "model": str(out_data.get("model") or m_data.get("model_name") or ""),
                })
                enriched = dict(out_data)
                enriched.setdefault("model", str(m_data.get("model_name") or m_id))
                enriched.setdefault("usage", {})
                enriched.setdefault("finish_reason", "stop")
                enriched["workpool_id"] = pool_id
                enriched["strategy"] = strategy
                enriched["profile_used"] = m_id
                enriched["engine_used"] = eng_id
                enriched["backend"] = backend
                enriched["is_cloud"] = is_cloud_backend(backend)
                enriched["attempts"] = attempts
                return {"status": "ok", "data": enriched}
            except Exception as exc:
                any_non_quota_failure = True
                if not isinstance(exc, DriverConnectionError) or "not found at" not in str(exc):
                    all_offline = False
                cooldown_applied = False
                if is_cooldown_worthy_error(exc) and cooldown_sec > 0:
                    cooldown_applied = await _set_cooldown(state, m_id, str(exc), cooldown_sec)
                attempts.append({
                    "profile_id": m_id,
                    "engine_id": eng_id,
                    "engine_inflight": pre_inflight,
                    "status": "failed",
                    "backend": backend,
                    "cooldown_applied": cooldown_applied,
                    "error": str(exc)[:240],
                })
                errors.append(f"{m_id}: {exc}")
            finally:
                await _release_engine_inflight(state, eng_id)

        if last_quota_error is not None and not any_non_quota_failure:
            raise last_quota_error
        if allow_offline_fallback and all_offline and _local_caller is None and (not inf_sock or not os.path.exists(inf_sock)):
            return None
        summary = "; ".join(errors[:4])
        raise DriverError(f"[5003] Workpool '{pool_id}' ({strategy}) exhausted all {len(members)} member(s): {summary}")

    # Direct cognitive_profile or legacy profile name path (Guardrail 4: also tracks engine inflight!)
    member = (
        resolved.get("member")
        if isinstance(resolved, dict) and isinstance(resolved.get("member"), dict)
        else {"profile_id": prof_name, "engine_id": prof_name, "name": prof_name, "data": {}, "endpoint_data": None}
    )
    m_id = str(member.get("profile_id") or prof_name)
    m_data = member.get("data") if isinstance(member.get("data"), dict) else {}
    eng_id = str(member.get("engine_id") or m_data.get("engine_id") or m_id).strip()
    m_backend = str(m_data.get("backend") or "").strip().lower()
    if isinstance(resolved, dict) and (not m_backend or m_backend not in ALL_BACKENDS):
        raise DriverError(
            f"[5003] Cognitive profile '{m_id}' is missing valid 'backend' specification (got {m_data.get('backend')!r})."
        )
    if quota_preflight is not None:
        await quota_preflight(
            is_cloud=is_cloud_backend(m_backend),
            backend=m_backend,
            engine_id=eng_id,
            profile_id=m_id,
            workpool_id=None,
        )
    if not is_cloud_backend(m_backend) and _local_caller is None:
        if not inf_sock or not os.path.exists(inf_sock):
            if allow_offline_fallback:
                return None
            raise DriverError(f"Substrate socket for 'inference' not found at {inf_sock}")

    await _acquire_engine_inflight(state, eng_id, inflight_ttl)
    try:
        out_data = await _invoke_member(
            member=member,
            prompt=prompt,
            sampling_params=sampling_params,
            inf_sock=inf_sock,
            timeout=timeout,
            cloud_caller=cloud_fn,
            local_caller=_local_caller,
        )
    finally:
        await _release_engine_inflight(state, eng_id)

    enriched = dict(out_data)
    enriched.setdefault("model", str(m_data.get("model_name") or m_id))
    enriched.setdefault("usage", {})
    enriched.setdefault("finish_reason", "stop")
    enriched["workpool_id"] = None
    enriched["strategy"] = "direct"
    enriched["profile_used"] = m_id
    enriched["engine_used"] = eng_id
    enriched["backend"] = m_backend
    enriched["is_cloud"] = is_cloud_backend(m_backend)
    enriched["attempts"] = [
        {
            "profile_id": m_id,
            "engine_id": eng_id,
            "status": "ok",
            "backend": m_backend,
            "model": str(enriched.get("model") or ""),
        }
    ]
    return {"status": "ok", "data": enriched}
