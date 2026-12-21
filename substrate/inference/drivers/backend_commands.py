# SPDX-License-Identifier: Apache-2.0
"""
Strict fail-closed command builders and parameter validators for local inference backends
(`vllm` and `llama_cpp`). Shared by VllmDriver and DynamicEngineArbiter.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from sdk.exceptions import DriverError

ALLOWED_LLAMA_KV_TYPES = frozenset({
    "f32", "f16", "bf16", "q8_0", "q4_0", "q4_1", "iq4_nl", "q5_0", "q5_1",
})
ALLOWED_FLASH_ATTN = frozenset({"on", "off", "auto"})
ALLOWED_LOAD_MODES = frozenset({"auto", "mmap", "mlock", "mmap+mlock"})
ALLOWED_LAZY_MODES = frozenset({"on", "off", "auto"})
ALLOWED_SPEC_TYPES = frozenset({
    "none", "draft-mtp", "draft-simple", "draft-eagle3", "ngram-simple", "ngram-cache",
})
ALLOWED_REASONING_FORMATS = frozenset({"auto", "deepseek", "none"})
ALLOWED_REASONING_MODES = frozenset({"on", "off", "auto"})
ALLOWED_REASONING_EFFORTS = frozenset({"off", "low", "medium", "high", "xhigh", "default"})

FORBIDDEN_EXTRA_FLAGS = frozenset({
    "-m", "--model",
    "-hf", "-hfr", "--hf-repo",
    "-hff", "--hf-file",
    "-mu", "--model-url",
    "--host", "--port",
    "--api-key", "--api-key-file",
    "--slot-save-path",
    "--ssl-key-file", "--ssl-cert-file",
    "--path", "--public-path",
})

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_:-]+$")
_GGUF_RELPATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]*\.gguf$")
_MODEL_ALIAS_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_OVERRIDE_TENSOR_RE = re.compile(r"^[A-Za-z0-9_.*^$\[\]()|+-]+=[A-Za-z0-9_]+$")
_SHELL_META_CHARS = frozenset(";&|$`()<>\"'\\")
_TRUTHY_FLAGS = frozenset({"t", "true", "1", "yes", "on"})
_FALSY_FLAGS = frozenset({"f", "false", "0", "no", "off"})


def _parse_int(val: Any, field: str, profile_name: str, lo: int, hi: int) -> int:
    if val is None or isinstance(val, bool) or (isinstance(val, str) and not val.strip()):
        raise DriverError(f"Profile '{profile_name}' requires explicit integer '{field}'")
    try:
        parsed = int(val)
    except (TypeError, ValueError) as exc:
        raise DriverError(f"Profile '{profile_name}' has invalid integer '{field}': {val!r}") from exc
    if parsed < lo or parsed > hi:
        raise DriverError(f"Profile '{profile_name}' field '{field}'={parsed} out of range [{lo}, {hi}]")
    return parsed


def _parse_strict_bool(val: Any, field: str, profile_name: str) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        norm = val.strip().lower()
        if norm in _TRUTHY_FLAGS:
            return True
        if norm in _FALSY_FLAGS:
            return False
    raise DriverError(f"Profile '{profile_name}' requires explicit boolean '{field}', got {val!r}")


def _decode_json_obj(val: Any, field: str, profile_name: str) -> dict[str, Any]:
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped:
            return {}
        try:
            val = json.loads(stripped)
        except ValueError as exc:
            raise DriverError(f"Profile '{profile_name}' has invalid JSON in '{field}': {exc}") from exc
    if not isinstance(val, dict):
        raise DriverError(f"Profile '{profile_name}' requires object '{field}'")
    return dict(val)


def normalize_gpu_device_id(device_id: Any, profile_name: str) -> str:
    """Validate and normalize an explicit GPU device identifier (e.g. 'gpu0' -> '0')."""
    if device_id is None or isinstance(device_id, bool):
        raise DriverError(f"Profile '{profile_name}' is missing explicit 'device_id'")
    raw = str(device_id).strip()
    if not raw:
        raise DriverError(f"Profile '{profile_name}' is missing explicit 'device_id'")
    norm = re.sub(r"^gpu", "", raw, flags=re.IGNORECASE).strip()
    if not norm or norm.lower() in ("cloud", "cpu", "none", "null") or not _DEVICE_ID_RE.fullmatch(norm):
        raise DriverError(f"Profile '{profile_name}' has invalid GPU device_id {device_id!r}")
    return norm


def validate_gguf_model_relpath(model_name: Any, profile_name: str) -> str:
    """Validate a pre-staged relative GGUF path under FLOCK_HF_CACHE_DIR/gguf."""
    if not isinstance(model_name, str) or not model_name.strip():
        raise DriverError(f"Profile '{profile_name}' requires a non-empty relative .gguf 'model_name'")
    rel = model_name.strip()
    if rel.startswith(("/", "\\")) or "\\" in rel or "//" in rel:
        raise DriverError(
            f"Profile '{profile_name}' GGUF model_name {model_name!r} must be a relative path inside gguf/"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch in _SHELL_META_CHARS for ch in rel):
        raise DriverError(
            f"Profile '{profile_name}' GGUF model_name {model_name!r} contains forbidden characters"
        )
    if ".." in rel.split("/") or not _GGUF_RELPATH_RE.fullmatch(rel):
        raise DriverError(
            f"Profile '{profile_name}' GGUF model_name {model_name!r} must be a safe relative *.gguf path"
        )
    return rel


def validate_extra_args(extra_args: Any, profile_name: str) -> list[str]:
    """Validate optional extra CLI tokens safely without shell interpolation or forbidden overrides."""
    if extra_args is None or extra_args == "":
        return []
    if isinstance(extra_args, str):
        try:
            extra_args = json.loads(extra_args)
        except ValueError as exc:
            raise DriverError(f"Profile '{profile_name}' extra_args string must be valid JSON array: {exc}") from exc
    if not isinstance(extra_args, list):
        raise DriverError(f"Profile '{profile_name}' extra_args must be a JSON array of strings")
    if len(extra_args) > 32:
        raise DriverError(f"Profile '{profile_name}' extra_args exceeds max length (32 tokens)")

    out: list[str] = []
    for raw_tok in extra_args:
        if not isinstance(raw_tok, str) or not raw_tok:
            raise DriverError(f"Profile '{profile_name}' extra_args items must be non-empty strings")
        if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch in _SHELL_META_CHARS for ch in raw_tok):
            raise DriverError(
                f"Profile '{profile_name}' extra_args token {raw_tok!r} contains forbidden whitespace or shell characters"
            )
        if ".." in raw_tok:
            raise DriverError(f"Profile '{profile_name}' extra_args token {raw_tok!r} must not contain '..'")
        stem = raw_tok.split("=", 1)[0].strip().lower()
        if stem in FORBIDDEN_EXTRA_FLAGS:
            raise DriverError(
                f"Profile '{profile_name}' extra_args cannot override reserved flag {stem!r}"
            )
        out.append(raw_tok)
    return out


def parse_llama_kv_cache_dtype(kv_dtype: Any, profile_name: str) -> Optional[tuple[str, str]]:
    """Parse kv_cache_dtype ('q8_0' or 'q8_0:q4_0') into (ctk, ctv) for llama-server."""
    if kv_dtype is None:
        return None
    raw = str(kv_dtype).strip().lower()
    if raw in ("", "none", "null"):
        return None
    parts = raw.split(":")
    if len(parts) == 1:
        t = parts[0]
        if t not in ALLOWED_LLAMA_KV_TYPES:
            raise DriverError(
                f"Profile '{profile_name}' has invalid llama_cpp kv_cache_dtype {kv_dtype!r}; allowed: {sorted(ALLOWED_LLAMA_KV_TYPES)}"
            )
        return (t, t)
    if len(parts) == 2:
        k_t, v_t = parts
        if k_t not in ALLOWED_LLAMA_KV_TYPES or v_t not in ALLOWED_LLAMA_KV_TYPES:
            raise DriverError(
                f"Profile '{profile_name}' has invalid llama_cpp kv_cache_dtype pair {kv_dtype!r}; allowed: {sorted(ALLOWED_LLAMA_KV_TYPES)}"
            )
        return (k_t, v_t)
    raise DriverError(f"Profile '{profile_name}' has malformed kv_cache_dtype {kv_dtype!r}")


def build_vllm_command(prof_cfg: dict[str, Any], profile_name: str) -> list[str]:
    """Construct validated vLLM server CLI command from database profile configuration."""
    model_name = str(prof_cfg.get("model_name") or prof_cfg.get("model") or "").strip()
    if not model_name:
        raise DriverError(f"Profile '{profile_name}' database record is missing 'model_name'")
    port = _parse_int(prof_cfg.get("port"), "port", profile_name, 1024, 65535)

    command: list[str] = [
        "--model", model_name,
        "--port", str(port),
    ]
    util = prof_cfg.get("gpu_memory_utilization")
    if util is not None and str(util).strip() != "":
        command.extend(["--gpu-memory-utilization", str(util)])
    maxlen = prof_cfg.get("max_model_len")
    if maxlen is not None and str(maxlen).strip() != "":
        command.extend(["--max-model-len", str(maxlen)])
    quant = prof_cfg.get("quantization")
    if quant is not None and str(quant).strip().lower() not in ("none", "null", ""):
        command.extend(["--quantization", str(quant)])

    prefix_caching = prof_cfg.get("enable_prefix_caching")
    if prefix_caching is True or str(prefix_caching).strip().lower() in _TRUTHY_FLAGS:
        command.append("--enable-prefix-caching")

    enforce_eager = prof_cfg.get("enforce_eager")
    if enforce_eager is True or str(enforce_eager).strip().lower() in _TRUTHY_FLAGS:
        command.append("--enforce-eager")

    kv_dtype = prof_cfg.get("kv_cache_dtype")
    if kv_dtype and str(kv_dtype).strip().lower() not in ("none", "null", ""):
        command.extend(["--kv-cache-dtype", str(kv_dtype)])

    extra = validate_extra_args(prof_cfg.get("extra_args"), profile_name)
    if extra:
        command.extend(extra)
    return command


def build_llama_cpp_command(prof_cfg: dict[str, Any], profile_name: str) -> list[str]:
    """Construct fail-closed llama-server CLI command from database profile configuration."""
    rel_model = validate_gguf_model_relpath(
        prof_cfg.get("model_name") or prof_cfg.get("model"),
        profile_name,
    )
    port = _parse_int(prof_cfg.get("port"), "port", profile_name, 1024, 65535)
    max_model_len = _parse_int(prof_cfg.get("max_model_len"), "max_model_len", profile_name, 256, 2000000)

    raw_ea = prof_cfg.get("engine_args")
    if raw_ea is None or raw_ea == "":
        raise DriverError(f"Profile '{profile_name}' (llama_cpp) requires explicit 'engine_args' object")
    ea = _decode_json_obj(raw_ea, "engine_args", profile_name)
    if not ea:
        raise DriverError(f"Profile '{profile_name}' (llama_cpp) requires non-empty 'engine_args' object")

    for forbidden_key in ("model_source", "hf_cache_mount_mode"):
        if forbidden_key in ea:
            raise DriverError(
                f"Profile '{profile_name}' engine_args.{forbidden_key} is unsupported (pre-staged :ro GGUF only)"
            )

    n_gpu_layers = _parse_int(ea.get("n_gpu_layers"), "engine_args.n_gpu_layers", profile_name, 0, 999)
    flash_attn = str(ea.get("flash_attn") or "").strip().lower()
    if flash_attn not in ALLOWED_FLASH_ATTN:
        raise DriverError(
            f"Profile '{profile_name}' requires engine_args.flash_attn in {sorted(ALLOWED_FLASH_ATTN)}, got {ea.get('flash_attn')!r}"
        )
    jinja = _parse_strict_bool(ea.get("jinja"), "engine_args.jinja", profile_name)

    cmd: list[str] = [
        "-m", f"/models/{rel_model}",
        "--host", "0.0.0.0",
        "--port", str(port),
        "--ctx-size", str(max_model_len),
        "-ngl", str(n_gpu_layers),
        "-fa", flash_attn,
        "--jinja" if jinja else "--no-jinja",
    ]

    model_alias = str(ea.get("model_alias") or "").strip()
    if model_alias:
        if not _MODEL_ALIAS_RE.fullmatch(model_alias):
            raise DriverError(f"Profile '{profile_name}' has invalid engine_args.model_alias {model_alias!r}")
        cmd.extend(["-a", model_alias])

    load_mode = str(ea.get("load_mode") or "").strip().lower()
    if load_mode:
        if load_mode not in ALLOWED_LOAD_MODES:
            raise DriverError(
                f"Profile '{profile_name}' invalid engine_args.load_mode {load_mode!r}; allowed: {sorted(ALLOWED_LOAD_MODES)}"
            )
        cmd.extend(["--load-mode", load_mode])

    lazy_mode = str(ea.get("lazy_mode") or "").strip().lower()
    if lazy_mode:
        if lazy_mode not in ALLOWED_LAZY_MODES:
            raise DriverError(
                f"Profile '{profile_name}' invalid engine_args.lazy_mode {lazy_mode!r}; allowed: {sorted(ALLOWED_LAZY_MODES)}"
            )
        cmd.extend(["--lazy-mode", lazy_mode])

    raw_ot = ea.get("override_tensors")
    if raw_ot is not None:
        if not isinstance(raw_ot, list):
            raise DriverError(f"Profile '{profile_name}' engine_args.override_tensors must be a list of patterns")
        for ot in raw_ot:
            ot_str = str(ot or "").strip()
            if not ot_str or not _OVERRIDE_TENSOR_RE.fullmatch(ot_str):
                raise DriverError(
                    f"Profile '{profile_name}' has invalid engine_args.override_tensors entry {ot!r}"
                )
            cmd.extend(["-ot", ot_str])

    kv_pair = parse_llama_kv_cache_dtype(prof_cfg.get("kv_cache_dtype"), profile_name)
    if kv_pair is not None:
        cmd.extend(["-ctk", kv_pair[0], "-ctv", kv_pair[1]])

    spec_type = str(ea.get("spec_type") or "").strip().lower()
    if spec_type:
        if spec_type not in ALLOWED_SPEC_TYPES:
            raise DriverError(
                f"Profile '{profile_name}' invalid engine_args.spec_type {spec_type!r}; allowed: {sorted(ALLOWED_SPEC_TYPES)}"
            )
        cmd.extend(["--spec-type", spec_type])

    raw_draft_max = ea.get("spec_draft_n_max")
    if raw_draft_max is not None and raw_draft_max != "":
        if not spec_type or spec_type == "none":
            raise DriverError(
                f"Profile '{profile_name}' engine_args.spec_draft_n_max requires an active engine_args.spec_type"
            )
        draft_max = _parse_int(raw_draft_max, "engine_args.spec_draft_n_max", profile_name, 1, 64)
        cmd.extend(["--spec-draft-n-max", str(draft_max)])

    raw_parallel = ea.get("parallel")
    if raw_parallel is not None and raw_parallel != "":
        parallel = _parse_int(raw_parallel, "engine_args.parallel", profile_name, 1, 64)
        cmd.extend(["-np", str(parallel)])

    reasoning_format = str(ea.get("reasoning_format") or "").strip().lower()
    if reasoning_format:
        if reasoning_format not in ALLOWED_REASONING_FORMATS:
            raise DriverError(
                f"Profile '{profile_name}' invalid engine_args.reasoning_format {reasoning_format!r}"
            )
        cmd.extend(["--reasoning-format", reasoning_format])

    reasoning_mode = str(ea.get("reasoning") or "").strip().lower()
    if reasoning_mode:
        if reasoning_mode not in ALLOWED_REASONING_MODES:
            raise DriverError(
                f"Profile '{profile_name}' invalid engine_args.reasoning {reasoning_mode!r}"
            )
        cmd.extend(["--reasoning", reasoning_mode])

    extra = validate_extra_args(prof_cfg.get("extra_args"), profile_name)
    if extra:
        cmd.extend(extra)
    return cmd
