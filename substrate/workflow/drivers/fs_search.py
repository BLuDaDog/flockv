# SPDX-License-Identifier: Apache-2.0
"""Sandboxed, domain-agnostic file search helpers for DagEngineDriver file_op (op='search')."""

from __future__ import annotations

import csv
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

from sdk.exceptions import InvalidParamsError

# In-process lookup cache keyed by (realpath, mtime_ns) -> {key: display_value}
_CSV_LOOKUP_CACHE: dict[tuple[str, int], dict[str, str]] = {}


def _is_within_root(candidate: Path, real_root: str) -> Optional[str]:
    """Resolves symlinks and ensures candidate remains strictly inside real_root."""
    try:
        resolved = os.path.realpath(str(candidate))
    except OSError:
        return None
    if resolved == real_root or resolved.startswith(real_root + os.sep):
        return resolved
    return None


def _resolve_glob_files(real_root: str, patterns: list[str]) -> list[str]:
    """Expands relative glob patterns strictly within real_root without duplicates."""
    root_path = Path(real_root)
    seen: set[str] = set()
    files: list[str] = []
    for raw_pat in patterns:
        pat = str(raw_pat or "").strip().lstrip("/")
        if not pat or ".." in Path(pat).parts:
            continue
        for match in sorted(root_path.glob(pat)):
            if not match.is_file():
                continue
            resolved = _is_within_root(match, real_root)
            if resolved and resolved not in seen:
                seen.add(resolved)
                files.append(resolved)
    return files


def _load_csv_lookup_map(real_root: str, lookup_globs: list[str], lookup_column: str) -> dict[str, str]:
    """Loads optional CSV translation/lookup files inside real_root, cached by (realpath, mtime_ns)."""
    if not lookup_globs:
        return {}
    merged: dict[str, str] = {}
    col_target = str(lookup_column or "English").strip().lower()
    for csv_path in _resolve_glob_files(real_root, lookup_globs):
        try:
            mtime_ns = os.stat(csv_path).st_mtime_ns
        except OSError:
            continue
        cache_key = (csv_path, mtime_ns)
        cached = _CSV_LOOKUP_CACHE.get(cache_key)
        if cached is None:
            parsed: dict[str, str] = {}
            try:
                with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
                    reader = csv.reader(f)
                    header = next(reader, None)
                    if header:
                        val_idx = 5 if len(header) > 5 else (len(header) - 1)
                        for idx, col in enumerate(header):
                            if col.strip().lower() == col_target:
                                val_idx = idx
                                break
                        for row in reader:
                            if len(row) > val_idx and row[0] and row[val_idx]:
                                parsed[row[0].strip()] = row[val_idx].strip()
            except Exception:
                parsed = {}
            if len(_CSV_LOOKUP_CACHE) > 32:
                _CSV_LOOKUP_CACHE.clear()
            _CSV_LOOKUP_CACHE[cache_key] = parsed
            cached = parsed
        merged.update(cached)
    return merged


def _search_text_files(
    real_root: str,
    files: list[str],
    q_tokens: list[str],
    limit: int,
) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for fpath in files:
        if len(matches) >= limit:
            break
        try:
            if os.path.getsize(fpath) > 5 * 1024 * 1024:
                continue
            rel = os.path.relpath(fpath, real_root)
            with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f, start=1):
                    low = line.lower()
                    if all(tok in low for tok in q_tokens):
                        matches.append({
                            "source": rel,
                            "line_number": lineno,
                            "line": line.strip()[:300],
                        })
                        if len(matches) >= limit:
                            break
        except Exception:
            continue
    return matches


def _search_xml_elements(
    real_root: str,
    files: list[str],
    q_tokens: list[str],
    element_tags: set[str],
    lookup_map: dict[str, str],
    limit: int,
) -> list[dict[str, Any]]:
    matches: list[dict[str, Any]] = []
    for xml_path in files:
        if len(matches) >= limit:
            break
        rel = os.path.relpath(xml_path, real_root)
        try:
            for _ev, elem in ET.iterparse(xml_path, events=("end",)):
                if elem.tag in element_tags:
                    name_attr = elem.attrib.get("name", "")
                    display_name = lookup_map.get(name_attr, "")
                    haystack = f"{name_attr} {display_name}".lower()
                    if all(tok in haystack for tok in q_tokens):
                        entry: dict[str, Any] = {
                            "type": elem.tag,
                            "name": name_attr,
                            "display_name": display_name or name_attr,
                            "source": rel,
                        }
                        desc = lookup_map.get(f"{name_attr}Desc", "")
                        if desc:
                            entry["description"] = desc[:200]

                        if elem.tag == "recipe":
                            entry["craft_area"] = elem.attrib.get("craft_area", "backpack")
                            entry["craft_count"] = elem.attrib.get("count", "1")
                            ingredients = []
                            for ing in elem.findall("ingredient"):
                                ing_name = ing.attrib.get("name", "")
                                ingredients.append({
                                    "item": ing_name,
                                    "display_name": lookup_map.get(ing_name, ing_name),
                                    "count": ing.attrib.get("count", "1"),
                                })
                            entry["ingredients"] = ingredients

                        props = {
                            p.attrib.get("name"): p.attrib.get("value")
                            for p in elem.findall("property")
                            if "name" in p.attrib and "value" in p.attrib
                        }
                        if props:
                            entry["properties"] = dict(list(props.items())[:12])

                        matches.append(entry)
                        if len(matches) >= limit:
                            elem.clear()
                            break
                    elem.clear()
        except Exception:
            continue
    return matches


def search_files(
    root_dir: str,
    query: str,
    mode: str = "text",
    globs: Optional[list[str]] = None,
    element_tags: Optional[list[str]] = None,
    lookup_globs: Optional[list[str]] = None,
    lookup_column: str = "English",
    limit: int = 10,
    category: Optional[str] = None,
    default_categories: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Executes bounded, symlink-safe text or streaming XML search strictly under `root_dir`."""
    real_root = os.path.realpath(str(root_dir or ""))
    if not real_root or not os.path.isdir(real_root):
        raise FileNotFoundError(f"Search root directory not found: {root_dir}")

    mode_clean = str(mode or "text").strip().lower()
    if mode_clean not in ("text", "xml_elements"):
        raise InvalidParamsError(f"[1004] Unsupported file_op search mode '{mode_clean}' (expected 'text' or 'xml_elements')")

    try:
        capped_limit = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        capped_limit = 10

    q_tokens = [tok for tok in str(query or "").lower().strip().split() if tok]
    if not q_tokens:
        return {"status": "ok", "query": str(query or ""), "mode": mode_clean, "count": 0, "results": []}

    def _coerce_list(val: Any) -> list[Any]:
        if isinstance(val, str) and val.strip().startswith("["):
            try:
                import json as _json
                parsed = _json.loads(val)
                if isinstance(parsed, list):
                    return parsed
            except Exception:
                pass
        return list(val) if isinstance(val, (list, tuple, set)) else ([] if val is None else [val])

    globs = _coerce_list(globs)
    element_tags = _coerce_list(element_tags)
    lookup_globs = _coerce_list(lookup_globs)
    default_categories = _coerce_list(default_categories)

    raw_globs = [str(g) for g in globs if str(g).strip()]
    cat_clean = str(category or "").strip()
    if cat_clean:
        cat_clean = cat_clean.removesuffix(".xml")
        stems = [cat_clean]
    else:
        stems = [str(s).strip().removesuffix(".xml") for s in (default_categories or []) if str(s).strip()]

    expanded_globs: list[str] = []
    if not raw_globs:
        expanded_globs = [f"**/{s}.xml" for s in stems] if (mode_clean == "xml_elements" and stems) else ["**/*"]
    else:
        for g in raw_globs:
            if "{xml}" in g or "{stem}" in g:
                for stem in stems:
                    expanded_globs.append(g.replace("{xml}", f"{stem}.xml").replace("{stem}", stem))
            else:
                expanded_globs.append(g)

    files = _resolve_glob_files(real_root, expanded_globs)
    if mode_clean == "text":
        matches = _search_text_files(real_root, files, q_tokens, capped_limit)
    else:
        tags = {str(t).strip() for t in (element_tags or []) if str(t).strip()}
        if not tags:
            raise InvalidParamsError("[1004] xml_elements search requires non-empty 'element_tags'")
        l_globs = [str(g) for g in (lookup_globs or []) if str(g).strip()]
        lookup_map = _load_csv_lookup_map(real_root, l_globs, lookup_column)
        matches = _search_xml_elements(real_root, files, q_tokens, tags, lookup_map, capped_limit)

    return {
        "status": "ok",
        "query": str(query or ""),
        "mode": mode_clean,
        "count": len(matches),
        "results": matches,
    }
