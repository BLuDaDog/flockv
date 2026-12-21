#!/usr/bin/env python3
"""Read-only audit of all SQL queries in catalog_nodes, 5 substrate drivers, and on-disk JSONs using asyncpg conn.prepare(sql)."""

import ast
import glob
import http.client
import inspect
import json
import os
import re
import socket
import struct
import sys


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path="/var/run/docker.sock"):
        super().__init__("localhost")
        self.sock_path = sock_path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self.sock_path)


def docker_exec_python(container: str, py_code: str) -> str:
    conn = UnixHTTPConnection()
    payload = json.dumps({
        "AttachStdout": True,
        "AttachStderr": True,
        "Cmd": ["python3", "-c", py_code],
    }).encode("utf-8")
    conn.request(
        "POST",
        f"/containers/{container}/exec",
        body=payload,
        headers={"Content-Type": "application/json"},
    )
    resp = conn.getresponse()
    exec_id = json.loads(resp.read().decode("utf-8"))["Id"]

    conn2 = UnixHTTPConnection()
    conn2.request(
        "POST",
        f"/exec/{exec_id}/start",
        body=json.dumps({"Detach": False, "Tty": False}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    resp2 = conn2.getresponse()
    raw = resp2.read()
    pos = 0
    out = []
    while pos + 8 <= len(raw):
        stype = raw[pos]
        size = struct.unpack(">I", raw[pos + 4 : pos + 8])[0]
        pos += 8
        out.append(raw[pos : pos + size].decode("utf-8", errors="replace"))
        pos += size
    return "".join(out)


def convert_qmarks(sql: str) -> str:
    if "?" not in sql:
        return sql
    idx = 0
    out = []
    in_sq = False
    for ch in sql:
        if ch == "'":
            in_sq = not in_sq
            out.append(ch)
        elif ch == "?" and not in_sq:
            idx += 1
            out.append(f"${idx}")
        else:
            out.append(ch)
    return "".join(out)


def extract_sql_from_python_file(filepath: str):
    with open(filepath, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src, filename=filepath)
    sql_keywords = re.compile(
        r"^\s*(SELECT\s+.+\s+FROM\s+|INSERT\s+INTO\s+\w+\s*(\(|VALUES\b|SELECT\b)|UPDATE\s+\w+\s+SET\s+|DELETE\s+FROM\s+\w+|WITH\s+)",
        re.IGNORECASE | re.DOTALL,
    )
    results = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip()
            if sql_keywords.match(val) and (
                "catalog_nodes" in val
                or "catalog_edges" in val
                or "catalog_revisions" in val
                or "messages" in val
                or "workflow_runs" in val
                or "workflow_approvals" in val
                or "audit_ledger" in val
                or "artifacts" in val
                or "data_records" in val
                or "data_edges" in val
                or "pubkey_authorizations" in val
                or "information_schema" in val
                or "pg_Attribute" in val
                or "pg_index" in val
            ):
                # Skip DDL / dynamic f-string fragments that aren't standalone queries
                results.append((f"line {node.lineno}", val))
    return results


def collect_external_queries() -> list[dict[str, str]]:
    """Collect driver and on-disk JSON workflow queries relative to repo root."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    driver_files = [
        os.path.join(repo_root, "substrate/workflow/drivers/dag_engine_driver.py"),
        os.path.join(repo_root, "substrate/database/drivers/postgres_driver.py"),
        os.path.join(repo_root, "substrate/inference/drivers/vllm_driver.py"),
        os.path.join(repo_root, "substrate/identity/drivers/secp256k1_driver.py"),
    ]
    collected = []
    for df in driver_files:
        short = os.path.relpath(df, repo_root)
        for loc, q in extract_sql_from_python_file(df):
            collected.append({"source": f"{short}:{loc}", "sql": convert_qmarks(q)})

    for jf in sorted(glob.glob(os.path.join(repo_root, "substrate/workflow/workflows/*.json"))):
        short = os.path.relpath(jf, repo_root)
        with open(jf) as f:
            data = json.load(f)
        for s in data.get("steps", []):
            p = s.get("params") or {}
            if (s.get("substrate") == "database" or s.get("service") == "database") and p.get("query"):
                collected.append({
                    "source": f"{short}:step:{s.get('id')}",
                    "sql": convert_qmarks(p["query"]),
                })
    return collected

def _split_top_level_csv(expr: str) -> list[str]:
    parts = []
    cur = []
    depth = 0
    in_sq = False
    i = 0
    while i < len(expr):
        ch = expr[i]
        if ch == "'" and (i + 1 >= len(expr) or expr[i + 1] != "'"):
            in_sq = not in_sq
            cur.append(ch)
        elif ch == "'" and i + 1 < len(expr) and expr[i + 1] == "'":
            cur.append("''")
            i += 1
        elif not in_sq:
            if ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        else:
            cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _extract_balanced_parens(text: str, open_idx: int) -> tuple[str, int]:
    depth = 0
    in_sq = False
    i = open_idx
    while i < len(text):
        ch = text[i]
        if ch == "'":
            if i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            in_sq = not in_sq
        elif not in_sq:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[open_idx + 1:i], i + 1
        i += 1
    return "", open_idx


def find_cross_domain_catalog_writes(sql: str, wf_domain: str) -> list[str]:
    if not wf_domain or wf_domain == "system":
        return []
    violations = []
    for m in re.finditer(r"INSERT\s+INTO\s+catalog_nodes\s*\(", sql, re.IGNORECASE):
        cols_raw, after_cols = _extract_balanced_parens(sql, m.end() - 1)
        cols = [c.strip().lower().strip('"') for c in cols_raw.split(",") if c.strip()]
        if "domain" not in cols:
            continue
        dom_idx = cols.index("domain")
        rest = sql[after_cols:].lstrip()
        if rest.upper().startswith("VALUES"):
            open_v = rest.find("(")
            if open_v != -1:
                vals_raw, _ = _extract_balanced_parens(rest, open_v)
                vals = _split_top_level_csv(vals_raw)
                if dom_idx < len(vals):
                    lit_m = re.match(r"^'([a-z0-9_]+)'$", vals[dom_idx], re.IGNORECASE)
                    if lit_m and lit_m.group(1).lower() != wf_domain.lower():
                        violations.append(f"INSERT VALUES domain literal '{lit_m.group(1)}' != '{wf_domain}'")
        elif rest.upper().startswith("SELECT"):
            sel_body = rest[6:]
            depth = 0
            in_sq = False
            from_pos = -1
            for i, ch in enumerate(sel_body):
                if ch == "'":
                    in_sq = not in_sq
                elif not in_sq:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth = max(0, depth - 1)
                    elif depth == 0 and re.match(r"\sFROM\b", sel_body[i:], re.IGNORECASE):
                        from_pos = i
                        break
            if from_pos != -1:
                sel_cols = _split_top_level_csv(sel_body[:from_pos])
                if dom_idx < len(sel_cols):
                    expr = re.sub(r"\s+AS\s+\w+\s*$", "", sel_cols[dom_idx], flags=re.IGNORECASE).strip()
                    lit_m = re.match(r"^'([a-z0-9_]+)'$", expr, re.IGNORECASE)
                    if lit_m and lit_m.group(1).lower() != wf_domain.lower():
                        violations.append(f"INSERT SELECT domain literal '{lit_m.group(1)}' != '{wf_domain}'")
    for m in re.finditer(r"UPDATE\s+catalog_nodes(?:\s+\w+)?\s+SET\s+(.*?)(?:\bWHERE\b|\bRETURNING\b|;|$)", sql, re.IGNORECASE | re.DOTALL):
        set_body = m.group(1)
        for dm in re.finditer(r"(?:^|,)\s*domain\s*=\s*'([a-z0-9_]+)'", set_body, re.IGNORECASE):
            if dm.group(1).lower() != wf_domain.lower():
                violations.append(f"UPDATE SET domain literal '{dm.group(1)}' != '{wf_domain}'")
    return violations


def build_inner_code(ext_queries: list[dict[str, str]]) -> str:
    helpers_src = "\n\n".join([
        inspect.getsource(_split_top_level_csv),
        inspect.getsource(_extract_balanced_parens),
        inspect.getsource(find_cross_domain_catalog_writes),
    ])
    return f"""
import asyncio, json, re, asyncpg

EXT_QUERIES = {json.dumps(ext_queries)}

{helpers_src}

def convert_qmarks(sql: str) -> str:
    if "?" not in sql:
        return sql
    idx = 0
    out = []
    in_sq = False
    for ch in sql:
        if ch == "'":
            in_sq = not in_sq
            out.append(ch)
        elif ch == "?" and not in_sq:
            idx += 1
            out.append(f"${{idx}}")
        else:
            out.append(ch)
    return "".join(out)

def collect_wf_sql(obj, prefix="root", parent_action="", parent_substrate=""):
    import re
    sql_re = re.compile(r"^\\s*(SELECT\\s|INSERT\\s+INTO\\s|UPDATE\\s+\\w|DELETE\\s+FROM\\s|WITH\\s+)", re.IGNORECASE | re.DOTALL)
    found = []
    if isinstance(obj, dict):
        step_id = obj.get("id")
        cur_prefix = f"{{prefix}}.{{step_id}}" if step_id else prefix
        cur_action = str(obj.get("action") or parent_action or "").strip().lower()
        cur_sub = str(obj.get("substrate") or obj.get("service") or parent_substrate or "").strip().lower()
        for k, v in obj.items():
            if isinstance(v, str) and sql_re.match(v) and any(tbl in v.lower() for tbl in ("catalog_", "data_records", "data_edges", "messages", "workflow_", "audit_ledger", "artifacts", "pubkey_", "information_schema", "pg_", "fn_package_import_bundle")):
                found.append((f"{{cur_prefix}}.{{k}}", v, obj.get("params", []), cur_action, cur_sub))
            else:
                found.extend(collect_wf_sql(v, prefix=f"{{cur_prefix}}.{{k}}", parent_action=cur_action, parent_substrate=cur_sub))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            found.extend(collect_wf_sql(item, prefix=f"{{prefix}}[{{idx}}]", parent_action=parent_action, parent_substrate=parent_substrate))
    return found

_SQL_STRIP_RE = re.compile(r"'(?:''|[^'])*'|--[^\\n]*|/\\*.*?\\*/", re.DOTALL)
_SQL_MUTATE_RE = re.compile(r"\\b(?:insert\\s+into|update\\s+(?:only\\s+)?[a-zA-Z_][a-zA-Z0-9_.\\x22]*(?:\\s+(?:as\\s+)?[a-zA-Z_][a-zA-Z0-9_]*)?\\s+set\\b|delete\\s+from|drop\\s+|alter\\s+|truncate\\s+|create\\s+|(?:public\\.)?fn_package_import_bundle\\s*\\()", re.IGNORECASE)

async def main():
    import os
    from substrate.database.drivers.postgres_driver import PostgresDriver

    dsn = os.environ.get("FLOCK_DATABASE_URL") or PostgresDriver._resolve_dsn_from_env_files()
    if not dsn:
        raise RuntimeError("FLOCK_DATABASE_URL or secrets/postgres.env is required for audit_sql_prepare.py")
    conn = await asyncpg.connect(dsn)
    rows = await conn.fetch("SELECT class_path, node_id, domain, data FROM catalog_nodes WHERE kind = 'workflow' ORDER BY class_path;")
    print(f"=== AUDITING {{len(rows)}} WORKFLOWS IN catalog_nodes VIA asyncpg conn.prepare(sql) ===")
    wf_total = 0
    wf_failed = 0
    for r in rows:
        cp = r["class_path"]
        wf_dom = str(r["domain"] or "").strip().lower()
        data = json.loads(r["data"]) if isinstance(r["data"], str) else r["data"]
        steps = data.get("steps", [])
        for sid, q, params, act, sub in collect_wf_sql(steps):
            wf_total += 1
            pg_q = convert_qmarks(q)
            try:
                await conn.prepare(pg_q)
            except Exception as e:
                wf_failed += 1
                print(f"\\n[WF FAIL] {{cp}} :: {{sid}}")
                print(f"  Error: {{type(e).__name__}}: {{e}}")
                print(f"  Params: {{json.dumps(params)}}")
                print(f"  SQL:\\n{{pg_q.strip()}}")
            if act in ("query", "database.query", "query_one", "database.query_one") and sub in ("", "database"):
                stripped_sql = _SQL_STRIP_RE.sub(" ", pg_q)
                if _SQL_MUTATE_RE.search(stripped_sql):
                    wf_failed += 1
                    print(f"\\n[WF WRITE_IN_QUERY] {{cp}} :: {{sid}} (action={{act}}) must use execute_returning or execute")
            for viol in find_cross_domain_catalog_writes(pg_q, wf_dom):
                wf_failed += 1
                print(f"\\n[WF DOMAIN VIOLATION] {{cp}} (domain={{wf_dom}}) :: {{sid}} -> {{viol}}")
    print(f"\\nWorkflow SQL steps audited: {{wf_total}}, Failed: {{wf_failed}}")

    print(f"\\n=== AUDITING {{len(EXT_QUERIES)}} DRIVER & ON-DISK JSON QUERIES VIA asyncpg conn.prepare(sql) ===")
    ext_failed = 0
    for item in EXT_QUERIES:
        src = item["source"]
        pg_q = item["sql"]
        try:
            await conn.prepare(pg_q)
        except Exception as e:
            ext_failed += 1
            print(f"\\n[DRIVER/JSON FAIL] {{src}}")
            print(f"  Error: {{type(e).__name__}}: {{e}}")
            print(f"  SQL:\\n{{pg_q.strip()}}")
    print(f"\\nDriver/JSON queries audited: {{len(EXT_QUERIES)}}, Failed: {{ext_failed}}")
    await conn.close()

asyncio.run(main())
"""


if __name__ == "__main__":
    ext_queries = collect_external_queries()
    inner_src = build_inner_code(ext_queries)
    if os.path.exists("/var/run/docker.sock"):
        db_ctr = f"{os.environ.get('FLOCK_INSTANCE') or 'flockvsbx'}_database"
        out = docker_exec_python(db_ctr, inner_src)
        print(out)
        if "[WF FAIL]" in out or "[WF DOMAIN VIOLATION]" in out or "[WF WRITE_IN_QUERY]" in out or "[DRIVER/JSON FAIL]" in out or "Traceback" in out:
            sys.exit(1)
    else:
        exec(compile(inner_src, "<audit_sql_prepare_inner>", "exec"), {"__name__": "__main__"})
