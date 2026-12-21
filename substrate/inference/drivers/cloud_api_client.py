# SPDX-License-Identifier: Apache-2.0
"""
Multi-Provider Cloud Cognitive Profile Client.

Executes outbound HTTP inference calls for remote `kind = 'cognitive_profile'`
nodes (`openai_api`, `anthropic_api`, `gemini_api`) strictly inside the
workflow substrate's governed egress boundary using `http_client.py`.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
from typing import Any, Optional

from sdk.exceptions import DriverError, InvalidParamsError
from sdk.utils import normalize_json_schema_property_order
from substrate.workflow.drivers.http_client import (
    _matches_allowed_hosts,
    execute_outbound_http_request,
)

LOCAL_BACKENDS = frozenset({"vllm", "llama_cpp", "cpu_onnx"})
CLOUD_BACKENDS = frozenset({"openai_api", "anthropic_api", "gemini_api"})
ALL_BACKENDS = LOCAL_BACKENDS | CLOUD_BACKENDS

_SECRET_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{1,63}$")
_RAW_SECRET_PREFIX_RE = re.compile(r"^(?:sk-|AIza|gsk_|xai-|hf_|Bearer\s)", re.IGNORECASE)
_GEMINI_STRIP_SCHEMA_KEYS = frozenset({"additionalProperties", "$schema", "strict", "title"})


def is_cloud_backend(backend: Any) -> bool:
    """Return True when a cognitive profile backend routes to an external HTTP API."""
    return str(backend or "").strip().lower() in CLOUD_BACKENDS


def _parse_allowed_hosts(raw_hosts: Any) -> list[str]:
    if isinstance(raw_hosts, str):
        stripped = raw_hosts.strip()
        if stripped.startswith("["):
            try:
                raw_hosts = json.loads(stripped)
            except ValueError as exc:
                raise InvalidParamsError(f"[1004] Invalid allowed_hosts JSON array: {exc}") from exc
        else:
            raw_hosts = [part.strip() for part in stripped.split(",") if part.strip()]
    if not isinstance(raw_hosts, list):
        return []
    return [str(h).strip() for h in raw_hosts if str(h or "").strip()]


def _sanitize_gemini_schema(node: Any) -> Any:
    """Strip OpenAI/JSON-Schema fields rejected by Gemini REST generationConfig.responseSchema."""
    if isinstance(node, list):
        return [_sanitize_gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return copy.deepcopy(node)
    out: dict[str, Any] = {}
    for k, v in node.items():
        if k in _GEMINI_STRIP_SCHEMA_KEYS:
            continue
        out[k] = _sanitize_gemini_schema(v)
    return out


def validate_secret_env_key_ref(secret_env_key: Any) -> str:
    """Validate that a secret reference is a safe env key name, never a pasted literal key."""
    ref = str(secret_env_key or "").strip()
    if not ref:
        raise InvalidParamsError("[1004] Cloud cognitive profile requires explicit secret_env_key.")
    if _RAW_SECRET_PREFIX_RE.match(ref):
        raise InvalidParamsError(
            "[1004] secret_env_key must be an environment variable name in secrets/outbound.env, never a raw API key."
        )
    if not _SECRET_ENV_KEY_RE.fullmatch(ref):
        raise InvalidParamsError(
            "[1004] secret_env_key must match ^[A-Za-z_][A-Za-z0-9_]{1,63}$."
        )
    return ref


def validate_cloud_profile_contract(
    profile: dict[str, Any],
    *,
    _allow_internal_network: bool = False,
) -> dict[str, Any]:
    """Validate a cloud cognitive profile's endpoint and model parameters with zero defaults."""
    if not isinstance(profile, dict):
        raise InvalidParamsError("[1004] Cognitive profile record must be an object.")

    backend = str(profile.get("backend") or "").strip().lower()
    if backend not in CLOUD_BACKENDS:
        raise InvalidParamsError(
            f"[1004] Unsupported cloud inference backend {backend!r}; expected one of {sorted(CLOUD_BACKENDS)}."
        )

    model_name = str(profile.get("model_name") or "").strip()
    if not model_name:
        raise InvalidParamsError("[1004] Cloud cognitive profile requires non-empty model_name.")

    raw_timeout = profile.get("timeout_sec")
    if raw_timeout is None or isinstance(raw_timeout, bool) or str(raw_timeout).strip() == "":
        raise InvalidParamsError("[1004] Cloud cognitive profile requires explicit timeout_sec (5..300).")
    try:
        timeout_sec = float(raw_timeout)
    except (TypeError, ValueError) as exc:
        raise InvalidParamsError(f"[1004] Invalid timeout_sec {raw_timeout!r}.") from exc
    if timeout_sec < 5.0 or timeout_sec > 300.0:
        raise InvalidParamsError("[1004] timeout_sec must be between 5 and 300 seconds.")

    endpoint_cp = str(profile.get("endpoint_class_path") or "").strip()
    api_base_url = str(profile.get("api_base_url") or "").strip()
    allowed_hosts = _parse_allowed_hosts(profile.get("allowed_hosts"))
    raw_secret_key = str(profile.get("secret_env_key") or "").strip()

    if endpoint_cp:
        secret_env_key = validate_secret_env_key_ref(raw_secret_key) if raw_secret_key else ""
    else:
        if not api_base_url:
            raise InvalidParamsError(
                "[1004] Cloud cognitive profile requires endpoint_class_path or api_base_url."
            )
        if any(ch in api_base_url for ch in ("\r", "\n", "\x00", "\t", " ")):
            raise InvalidParamsError("[1004] api_base_url contains forbidden whitespace or control characters.")
        parsed = urllib.parse.urlsplit(api_base_url)
        scheme = parsed.scheme.lower()
        allowed_schemes = ("https", "http") if _allow_internal_network else ("https",)
        if scheme not in allowed_schemes or not parsed.hostname:
            raise InvalidParamsError(
                f"[1004] api_base_url must use https:// with a valid host, got {api_base_url!r}."
            )
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise InvalidParamsError("[1004] api_base_url must not contain userinfo ('@').")
        if not allowed_hosts:
            raise InvalidParamsError("[1004] Cloud cognitive profile requires non-empty allowed_hosts list.")
        host_port = parsed.port or (443 if scheme == "https" else 80)
        if not _matches_allowed_hosts(parsed.hostname.lower(), host_port, allowed_hosts):
            raise InvalidParamsError(
                f"[1004] Host '{parsed.hostname}' does not match allowed_hosts; use exact host or '*.domain'."
            )
        secret_env_key = validate_secret_env_key_ref(raw_secret_key)

    return {
        "backend": backend,
        "model_name": model_name,
        "timeout_sec": timeout_sec,
        "endpoint_class_path": endpoint_cp,
        "api_base_url": api_base_url,
        "allowed_hosts": allowed_hosts,
        "secret_env_key": secret_env_key,
    }


def _extract_messages(prompt: str, sampling_params: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    """Split optional system instruction and normalized chat messages cleanly."""
    system_parts: list[str] = []
    explicit_sys = sampling_params.get("system")
    if isinstance(explicit_sys, str) and explicit_sys.strip():
        system_parts.append(explicit_sys.strip())

    raw_msgs = sampling_params.get("messages")
    chat_msgs: list[dict[str, str]] = []
    if isinstance(raw_msgs, list) and len(raw_msgs) > 0:
        for msg in raw_msgs:
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "user").strip().lower()
            content = str(msg.get("content") if msg.get("content") is not None else "")
            if role == "system":
                if content.strip():
                    system_parts.append(content.strip())
            elif role in ("user", "assistant"):
                chat_msgs.append({"role": role, "content": content})
    if not chat_msgs:
        chat_msgs = [{"role": "user", "content": str(prompt or "")}]
    return "\n\n".join(system_parts), chat_msgs


def _resolve_sampling_value(
    params: dict[str, Any],
    profile: dict[str, Any],
    key: str,
    caster: type[int] | type[float],
) -> Optional[int | float]:
    val = params.get(key) if key in params and params.get(key) is not None else profile.get(key)
    if val is None or isinstance(val, bool) or str(val).strip() == "":
        return None
    return caster(val)


def _build_provider_endpoint(
    cfg: dict[str, Any],
    profile: dict[str, Any],
    endpoint_data: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Construct an outbound endpoint contract dict for execute_outbound_http_request."""
    backend = cfg["backend"]
    extra_headers = profile.get("extra_headers")
    hdrs: dict[str, str] = {"Content-Type": "application/json"}
    if isinstance(extra_headers, dict):
        for k, v in extra_headers.items():
            if k and v is not None:
                hdrs[str(k)] = str(v)

    if endpoint_data is not None:
        ep = copy.deepcopy(endpoint_data)
        ep.setdefault("direction", "outbound")
        ep["http_method"] = "POST"
        ep["timeout_sec"] = cfg["timeout_sec"]
        merged_hdrs = dict(ep.get("default_headers") or {})
        merged_hdrs.update(hdrs)
        ep["default_headers"] = merged_hdrs
        if cfg["secret_env_key"] and not ep.get("secret_env_key"):
            ep["secret_env_key"] = cfg["secret_env_key"]
        return ep

    if backend == "openai_api":
        auth_type, auth_header, auth_prefix = "bearer", "Authorization", "Bearer "
    elif backend == "anthropic_api":
        auth_type, auth_header, auth_prefix = "api_key", "x-api-key", ""
        hdrs.setdefault("anthropic-version", "2023-06-01")
    else:
        auth_type, auth_header, auth_prefix = "api_key", "x-goog-api-key", ""

    return {
        "direction": "outbound",
        "http_method": "POST",
        "base_url": cfg["api_base_url"],
        "allowed_hosts": cfg["allowed_hosts"],
        "auth_type": auth_type,
        "auth_header": auth_header,
        "auth_prefix": auth_prefix,
        "secret_env_key": cfg["secret_env_key"],
        "default_headers": hdrs,
        "timeout_sec": cfg["timeout_sec"],
    }


def _build_provider_payload(
    backend: str,
    model_name: str,
    prompt: str,
    profile: dict[str, Any],
    sampling_params: dict[str, Any],
    base_url: str,
) -> tuple[str, dict[str, Any], str]:
    """Build relative request path, JSON payload, and optional forced schema tool name."""
    sys_text, chat_msgs = _extract_messages(prompt, sampling_params)
    temp = _resolve_sampling_value(sampling_params, profile, "temperature", float)
    top_p = _resolve_sampling_value(sampling_params, profile, "top_p", float)
    max_tokens = _resolve_sampling_value(sampling_params, profile, "max_tokens", int)
    resp_fmt = (
        normalize_json_schema_property_order(sampling_params["response_format"])
        if isinstance(sampling_params.get("response_format"), dict)
        else None
    )
    prof_sampling = profile.get("sampling_params") if isinstance(profile.get("sampling_params"), dict) else {}
    eff_re_raw = (
        sampling_params.get("reasoning_effort")
        if "reasoning_effort" in sampling_params
        else prof_sampling.get("reasoning_effort")
    )
    eff_re = str(eff_re_raw).strip().lower() if eff_re_raw is not None else ""
    clean_base = base_url.rstrip("/")

    if backend == "openai_api":
        path = "" if clean_base.endswith("/chat/completions") else "/chat/completions"
        msgs = ([{"role": "system", "content": sys_text}] if sys_text else []) + chat_msgs
        body: dict[str, Any] = {"model": model_name, "messages": msgs, "stream": False}
        if temp is not None:
            body["temperature"] = temp
        if top_p is not None:
            body["top_p"] = top_p
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if eff_re in ("low", "medium", "high"):
            body["reasoning_effort"] = eff_re
        if resp_fmt is not None:
            body["response_format"] = resp_fmt
        return path, body, ""

    if backend == "anthropic_api":
        if max_tokens is None:
            raise InvalidParamsError("[1004] Anthropic cloud profile requires explicit max_tokens.")
        path = "" if clean_base.endswith("/messages") else "/messages"
        body = {"model": model_name, "messages": chat_msgs, "max_tokens": max_tokens}
        explicit_temp = "temperature" in sampling_params and sampling_params.get("temperature") is not None
        explicit_top_p = "top_p" in sampling_params and sampling_params.get("top_p") is not None
        if explicit_temp or (not explicit_top_p and temp is not None):
            body["temperature"] = temp
        elif top_p is not None:
            body["top_p"] = top_p

        forced_tool = ""
        if resp_fmt is not None:
            rf_type = str(resp_fmt.get("type") or "").strip().lower()
            if rf_type == "json_schema" and isinstance(resp_fmt.get("json_schema"), dict):
                js_spec = resp_fmt["json_schema"]
                tool_name = str(js_spec.get("name") or "structured_output").strip() or "structured_output"
                schema_obj = js_spec.get("schema") if isinstance(js_spec.get("schema"), dict) else js_spec
                body["tools"] = [{
                    "name": tool_name,
                    "description": "Emit the final structured JSON payload strictly conforming to schema.",
                    "input_schema": schema_obj,
                }]
                body["tool_choice"] = {"type": "tool", "name": tool_name}
                forced_tool = tool_name
            elif rf_type == "json_object":
                sys_note = "Respond strictly with a single valid JSON object and no markdown code fences."
                sys_text = f"{sys_text}\n\n{sys_note}".strip()
        if sys_text:
            body["system"] = sys_text
        return path, body, forced_tool

    # gemini_api
    clean_model = model_name[7:] if model_name.startswith("models/") else model_name
    encoded_model = urllib.parse.quote(clean_model, safe=".-_:")
    path = "" if clean_base.endswith(":generateContent") else f"/models/{encoded_model}:generateContent"
    contents = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
        for m in chat_msgs
    ]
    body = {"contents": contents}
    if sys_text:
        body["systemInstruction"] = {"parts": [{"text": sys_text}]}
    gen_cfg: dict[str, Any] = {}
    if temp is not None:
        gen_cfg["temperature"] = temp
    if top_p is not None:
        gen_cfg["topP"] = top_p
    if max_tokens is not None:
        gen_cfg["maxOutputTokens"] = max_tokens
    if resp_fmt is not None:
        rf_type = str(resp_fmt.get("type") or "").strip().lower()
        if rf_type == "json_schema" and isinstance(resp_fmt.get("json_schema"), dict):
            js_spec = resp_fmt["json_schema"]
            schema_obj = js_spec.get("schema") if isinstance(js_spec.get("schema"), dict) else js_spec
            gen_cfg["responseMimeType"] = "application/json"
            gen_cfg["responseSchema"] = _sanitize_gemini_schema(schema_obj)
        elif rf_type == "json_object":
            gen_cfg["responseMimeType"] = "application/json"
    if gen_cfg:
        body["generationConfig"] = gen_cfg
    return path, body, ""


def _parse_provider_response(
    backend: str,
    raw_res: Any,
    default_model: str,
    forced_tool: str = "",
) -> dict[str, Any]:
    """Normalize provider JSON responses into {text, model, usage, finish_reason}."""
    if not isinstance(raw_res, dict):
        raise DriverError(f"Malformed JSON response from cloud backend '{backend}'.")

    if backend == "openai_api":
        choices = raw_res.get("choices") or []
        first = choices[0] if choices and isinstance(choices[0], dict) else {}
        msg = first.get("message") if isinstance(first.get("message"), dict) else {}
        content = msg.get("content", "")
        if isinstance(content, list):
            content = "".join(
                str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"
            )
        raw_usage = raw_res.get("usage") if isinstance(raw_res.get("usage"), dict) else {}
        pt = int(raw_usage.get("prompt_tokens") or 0)
        ct = int(raw_usage.get("completion_tokens") or 0)
        tt = int(raw_usage.get("total_tokens") or (pt + ct))
        return {
            "text": str(content or ""),
            "model": str(raw_res.get("model") or default_model),
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt},
            "finish_reason": str(first.get("finish_reason") or "stop"),
        }

    if backend == "anthropic_api":
        blocks = raw_res.get("content") if isinstance(raw_res.get("content"), list) else []
        text_out = ""
        if forced_tool:
            for blk in blocks:
                if isinstance(blk, dict) and blk.get("type") == "tool_use" and blk.get("name") == forced_tool:
                    text_out = json.dumps(blk.get("input") if blk.get("input") is not None else {})
                    break
        if not text_out:
            text_out = "".join(
                str(blk.get("text") or "") for blk in blocks if isinstance(blk, dict) and blk.get("type") == "text"
            )
        raw_usage = raw_res.get("usage") if isinstance(raw_res.get("usage"), dict) else {}
        pt = int(raw_usage.get("input_tokens") or 0)
        ct = int(raw_usage.get("output_tokens") or 0)
        stop_map = {"end_turn": "stop", "tool_use": "stop", "max_tokens": "length", "stop_sequence": "stop"}
        raw_stop = str(raw_res.get("stop_reason") or "end_turn")
        return {
            "text": text_out,
            "model": str(raw_res.get("model") or default_model),
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
            "finish_reason": stop_map.get(raw_stop, raw_stop),
        }

    # gemini_api
    cands = raw_res.get("candidates") if isinstance(raw_res.get("candidates"), list) else []
    first = cands[0] if cands and isinstance(cands[0], dict) else {}
    content_obj = first.get("content") if isinstance(first.get("content"), dict) else {}
    parts = content_obj.get("parts") if isinstance(content_obj.get("parts"), list) else []
    text_out = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text") is not None)
    raw_usage = raw_res.get("usageMetadata") if isinstance(raw_res.get("usageMetadata"), dict) else {}
    pt = int(raw_usage.get("promptTokenCount") or 0)
    ct = int(raw_usage.get("candidatesTokenCount") or 0)
    tt = int(raw_usage.get("totalTokenCount") or (pt + ct))
    raw_fin = str(first.get("finishReason") or "STOP").upper()
    fin_map = {"STOP": "stop", "MAX_TOKENS": "length"}
    return {
        "text": text_out,
        "model": str(raw_res.get("modelVersion") or default_model),
        "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt},
        "finish_reason": fin_map.get(raw_fin, raw_fin.lower()),
    }


async def generate_cloud(
    profile: dict[str, Any],
    prompt: str,
    sampling_params: Optional[dict[str, Any]] = None,
    *,
    endpoint_data: Optional[dict[str, Any]] = None,
    _allow_internal_network: bool = False,
) -> dict[str, Any]:
    """Execute one cloud completion call and return normalized {text, model, usage, finish_reason}."""
    cfg = validate_cloud_profile_contract(profile, _allow_internal_network=_allow_internal_network)
    if cfg["endpoint_class_path"] and endpoint_data is None:
        raise InvalidParamsError(
            f"[1004] Referenced outbound endpoint '{cfg['endpoint_class_path']}' was not resolved."
        )
    ep_contract = _build_provider_endpoint(cfg, profile, endpoint_data)
    params = dict(sampling_params) if isinstance(sampling_params, dict) else {}
    rel_path, payload, forced_tool = _build_provider_payload(
        cfg["backend"],
        cfg["model_name"],
        prompt,
        profile,
        params,
        ep_contract["base_url"],
    )

    resp = await execute_outbound_http_request(
        ep_contract,
        path=rel_path,
        http_method="POST",
        body=payload,
        timeout_sec=min(120.0, cfg["timeout_sec"]),
        allow_internal_network=_allow_internal_network,
    )
    status = int(resp.get("status_code") or 0)
    if status < 200 or status >= 300:
        err_preview = str(resp.get("body") or "")[:500]
        raise DriverError(
            f"Cloud inference ({cfg['backend']}) returned HTTP {status}: {err_preview}"
        )
    return _parse_provider_response(cfg["backend"], resp.get("json"), cfg["model_name"], forced_tool=forced_tool)
