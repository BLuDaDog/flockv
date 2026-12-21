# SPDX-License-Identifier: Apache-2.0
"""Deterministic dependency hashing utilities for FlockV OS."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Optional


def hash_requirements(requirements_path: str | Path) -> Optional[str]:
    """Normalizes, sorts, and hashes a requirements.txt file into a 12-char SHA-256 digest."""
    p = Path(requirements_path)
    if not p.is_file():
        return None

    lines: list[str] = []
    for raw_line in p.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            lines.append(line)

    if not lines:
        return None

    lines.sort()
    content = "\n".join(lines).encode("utf-8")
    return hashlib.sha256(content).hexdigest()[:12]


def strip_think_blocks(text: str) -> str:
    """Removes inline <think>...</think> (including unclosed trailing <think>...) and orphan leading </think> tags."""
    if not text:
        return ""
    lowered = text.lower()
    if "<think>" not in lowered and "</think>" not in lowered:
        return text
    import re
    cleaned = re.sub(r"(?is)<think>[\s\S]*?(?:</think>|\Z)", "", text)
    cleaned = re.sub(r"(?is)^\s*</think>\s*", "", cleaned)
    return cleaned.strip()


def sanitize_tool_syntax(text: str) -> str:
    """Removes internal tool call JSON payloads (fenced or raw unfenced, including nested) and <think> blocks from text."""
    if not text:
        return ""
    import re
    cleaned = strip_think_blocks(text)
    if not cleaned:
        return ""

    # 1. Remove each fenced block containing "tool_call" or "tool": without crossing non-tool fences
    def _strip_tool_fence(match: re.Match[str]) -> str:
        body = match.group(0)
        if '"tool_call"' in body or '"tool":' in body:
            return ""
        return body

    cleaned = re.sub(r"```(?:[A-Za-z0-9_-]+)?[ \t]*\r?\n?[\s\S]*?```", _strip_tool_fence, cleaned)

    # 1b. Strip trailing unclosed fenced block containing "tool_call" or "tool": (without crossing earlier fences)
    cleaned = re.sub(r"```(?:[A-Za-z0-9_-]+)?[ \t]*\r?\n?(?:(?!```)[\s\S])*\"tool(?:_call\"|\":)[\s\S]*\Z", "", cleaned)

    # 2. Remove unfenced JSON blocks containing "tool_call" or "tool": using balanced brace scanner
    while True:
        match_idx = -1
        matched_kw = None
        for kw in ("\"tool_call\"", "\"tool\":"):
            idx = cleaned.find(kw)
            if idx != -1:
                if match_idx == -1 or idx < match_idx:
                    match_idx = idx
                    matched_kw = kw
        if match_idx == -1 or not matched_kw:
            break

        start_idx = cleaned.rfind("{", 0, match_idx)
        if start_idx == -1:
            cleaned = cleaned[:match_idx] + cleaned[match_idx + len(matched_kw):]
            continue

        depth = 0
        in_str = False
        esc = False
        end_idx = -1
        for i in range(start_idx, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == "\"":
                    in_str = False
            else:
                if ch == "\"":
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end_idx = i + 1
                        break
        if end_idx != -1:
            cleaned = (cleaned[:start_idx] + cleaned[end_idx:]).strip()
        else:
            cleaned = cleaned[:start_idx].strip()

    cleaned = re.sub(r"```(?:json)?\s*```", "", cleaned).strip()
    return cleaned



def serialize_jsonb(obj: object) -> str:
    """Serializes a Python object to valid JSON string suitable for PostgreSQL JSONB, never returning empty string."""
    import json
    if obj is None or obj == "":
        return "{}"
    if isinstance(obj, str):
        try:
            parsed = json.loads(obj)
            return json.dumps(parsed)
        except Exception:
            return json.dumps({"value": obj})
    return json.dumps(obj)


def normalize_json_schema_property_order(obj: Any) -> Any:
    """Recursively reorder JSON Schema `properties` dicts to follow `required` key order.

    PostgreSQL `jsonb` re-sorts object keys by length then lexicographically, which can cause
    constrained-grammar backends (such as llama.cpp) to request summary/rationale/score fields
    before context fields are generated. Returns a new copy without mutating `obj`.
    """
    if isinstance(obj, list):
        return [normalize_json_schema_property_order(item) for item in obj]
    if not isinstance(obj, dict):
        return obj

    out: dict[str, Any] = {k: normalize_json_schema_property_order(v) for k, v in obj.items()}
    props = out.get("properties")
    req = out.get("required")
    if isinstance(props, dict) and isinstance(req, list):
        ordered: dict[str, Any] = {}
        for rk in req:
            if isinstance(rk, str) and rk in props and rk not in ordered:
                ordered[rk] = props[rk]
        for pk, pv in props.items():
            if pk not in ordered:
                ordered[pk] = pv
        out["properties"] = ordered
    return out


