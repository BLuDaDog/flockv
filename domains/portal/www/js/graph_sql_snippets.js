// SPDX-License-Identifier: Apache-2.0
// Pure (DOM-free) SQL & workflow-step snippet generators for the catalog_nodes virtual-schema graph.
// Every positional parameter is explicitly cast ($n::text / ::numeric / ::boolean / ::jsonb / ::text[] / ::int)
// so generated statements always pass asyncpg conn.prepare() type inference.

const SIMPLE_IDENT = /^[a-z_][a-z0-9_]*$/;
const BASE_COLUMNS = new Set([
  "class_path", "parent_class_path", "node_id", "kind", "domain", "tier", "title", "description",
  "owner_principal_id", "version_num", "enabled", "is_locked", "allowed_surfaces", "input_schema",
  "output_schema", "data", "created_at", "updated_at"
]);
const SQL_RESERVED = new Set([
  "all", "analyse", "analyze", "and", "any", "array", "as", "asc", "asymmetric", "both", "case", "cast", "check",
  "collate", "column", "constraint", "create", "current_date", "current_role", "current_time", "current_timestamp",
  "current_user", "default", "deferrable", "desc", "distinct", "do", "else", "end", "except", "false", "fetch", "for",
  "foreign", "from", "grant", "group", "having", "in", "initially", "intersect", "into", "lateral", "leading", "limit",
  "localtime", "localtimestamp", "not", "null", "offset", "on", "only", "or", "order", "placing", "primary",
  "references", "returning", "select", "session_user", "some", "symmetric", "table", "then", "to", "trailing", "true",
  "union", "unique", "user", "using", "variadic", "when", "where", "window", "with"
]);
const MAX_PAIRS_PER_BUILD = 40; // jsonb_build_object is limited to 100 arguments; chunk well below that

export function sqlLiteral(value) {
  return `'${String(value).replace(/'/g, "''")}'`;
}

export function sqlAlias(key) {
  const k = String(key);
  if (BASE_COLUMNS.has(k)) return sqlAlias(`data_${k}`);
  if (SIMPLE_IDENT.test(k) && !SQL_RESERVED.has(k)) return k;
  return `"${k.replace(/"/g, '""')}"`;
}

export function jsonTypeOf(value) {
  if (value === null || value === undefined) return "null";
  if (Array.isArray(value)) return "array";
  const t = typeof value;
  if (t === "number" || t === "boolean" || t === "string") return t;
  return "object";
}

function normTypes(types) {
  const list = Array.isArray(types) ? types.filter(Boolean) : [types].filter(Boolean);
  return Array.from(new Set(list));
}

// Single-typed scalars get a typed projection; arrays/objects/mixed/null stay jsonb.
export function projectionExpr(key, types, tableAlias = "") {
  const t = normTypes(types);
  const col = `${tableAlias ? `${tableAlias}.` : ""}data`;
  const lit = sqlLiteral(key);
  if (t.length === 1 && t[0] === "string") return `${col}->>${lit}`;
  if (t.length === 1 && t[0] === "number") return `(${col}->>${lit})::numeric`;
  if (t.length === 1 && t[0] === "boolean") return `(${col}->>${lit})::boolean`;
  return `${col}->${lit}`;
}

export function projectionFor(key, types, tableAlias = "") {
  return `${projectionExpr(key, types, tableAlias)} AS ${sqlAlias(key)}`;
}

export function paramCastFor(types) {
  const t = normTypes(types);
  if (t.length === 1 && t[0] === "string") return "text";
  if (t.length === 1 && t[0] === "number") return "numeric";
  if (t.length === 1 && t[0] === "boolean") return "boolean";
  return "jsonb";
}

// Schema shape: { kind, sub_domain, node_count, fields: [{ key, types, present_in }] }
export function schemaFromNode(node) {
  const data = node && node.data && typeof node.data === "object" && !Array.isArray(node.data) ? node.data : {};
  return {
    kind: node.kind,
    sub_domain: node.kind === "entity" ? node.domain : null,
    node_count: 1,
    fields: Object.keys(data).sort().map(k => ({ key: k, types: [jsonTypeOf(data[k])], present_in: 1 }))
  };
}

function kindFilter(schema) {
  let where = `kind = ${sqlLiteral(schema.kind)}`;
  if (schema.kind === "entity" && schema.sub_domain) where += ` AND domain = ${sqlLiteral(schema.sub_domain)}`;
  return where;
}

export function buildSelectSql(schema, { byNode = true } = {}) {
  const cols = ["class_path", "node_id", "title", ...(schema.fields || []).map(f => projectionFor(f.key, f.types))];
  const lines = [
    `SELECT ${cols.join(",\n       ")}`,
    "FROM catalog_nodes",
    `WHERE ${kindFilter(schema)}${byNode ? "\n  AND node_id = $1::text" : ""}`,
    byNode ? "LIMIT 1;" : "ORDER BY class_path ASC;"
  ];
  return lines.join("\n");
}

export function buildUpsertSql(schema) {
  const fixed = [
    ["class_path", "$1::text"],
    ["parent_class_path", "$2::text"],
    ["node_id", "$3::text"],
    ["kind", sqlLiteral(schema.kind)],
    ["domain", "$4::text"],
    ["tier", "$5::text"],
    ["title", "$6::text"],
    ["description", "$7::text"],
    ["owner_principal_id", "$8::text"],
    ["version_num", "1"],
    ["enabled", "$9::boolean"],
    ["is_locked", "$10::boolean"],
    ["allowed_surfaces", "$11::text[]"],
    ["input_schema", "$12::jsonb"],
    ["output_schema", "$13::jsonb"]
  ];
  let n = 14;
  const pairs = (schema.fields || []).map(f => `${sqlLiteral(f.key)}, $${n++}::${paramCastFor(f.types)}`);
  const chunks = [];
  for (let i = 0; i < pairs.length; i += MAX_PAIRS_PER_BUILD) {
    chunks.push(`jsonb_build_object(\n        ${pairs.slice(i, i + MAX_PAIRS_PER_BUILD).join(",\n        ")}\n    )`);
  }
  const dataExpr = chunks.length ? chunks.join(" || ") : "jsonb_build_object()";
  const cols = [...fixed.map(c => c[0]), "data", "created_at", "updated_at"];
  const vals = [
    ...fixed.map(c => c[1]),
    dataExpr,
    "EXTRACT(EPOCH FROM clock_timestamp())",
    "EXTRACT(EPOCH FROM clock_timestamp())"
  ];
  return [
    `-- Upsert template for kind '${schema.kind}'${schema.sub_domain ? ` [${schema.sub_domain}]` : ""}: $1..$13 node columns, $14.. data fields`,
    "INSERT INTO catalog_nodes (",
    `    ${cols.join(", ")}`,
    ") VALUES (",
    `    ${vals.join(",\n    ")}`,
    ")",
    "ON CONFLICT (class_path) DO UPDATE SET",
    "    title = EXCLUDED.title,",
    "    description = EXCLUDED.description,",
    "    enabled = EXCLUDED.enabled,",
    "    allowed_surfaces = EXCLUDED.allowed_surfaces,",
    "    data = catalog_nodes.data || EXCLUDED.data,",
    "    updated_at = EXCLUDED.updated_at",
    "RETURNING class_path, node_id, version_num;"
  ].join("\n");
}

function slugify(s) {
  return String(s).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48);
}

// Declarative workflow_call step for Workflow Studio (explicit class_path / limit; no defaults assumed downstream).
export function buildGraphCallStep(target) {
  if (target && target.class_path) {
    return {
      id: `graph_get_${slugify(target.class_path)}`,
      type: "workflow_call",
      tag_or_id: "system.graph.get",
      context: { class_path: target.class_path },
      output_key: "graph_node"
    };
  }
  const ctx = { kind: target.kind, limit: Math.max(1, Number(target.node_count) || 1) };
  if (target.kind === "entity" && target.sub_domain) ctx.domain = target.sub_domain;
  return {
    id: `graph_query_${slugify(target.kind)}${target.sub_domain ? `_${slugify(target.sub_domain)}` : ""}`,
    type: "workflow_call",
    tag_or_id: "system.graph.query",
    context: ctx,
    output_key: "graph_nodes"
  };
}

export function buildEdgeSelectSql(relType) {
  return [
    "SELECT source_class_path, rel_type, target_class_path, metadata",
    "FROM catalog_edges",
    `WHERE rel_type = ${sqlLiteral(relType)}`,
    "ORDER BY source_class_path ASC, target_class_path ASC;"
  ].join("\n");
}

// columns: [{ column_name, udt_name, ordinal_position }]
export function buildRuntimeTableSelectSql(tableName, columns) {
  const names = (columns || [])
    .slice()
    .sort((a, b) => Number(a.ordinal_position) - Number(b.ordinal_position))
    .map(c => c.column_name);
  const quoted = names.map(c => (SIMPLE_IDENT.test(c) && !SQL_RESERVED.has(c) ? c : `"${String(c).replace(/"/g, '""')}"`));
  const order = names.includes("created_at") ? "ORDER BY created_at DESC\n" : "";
  const tbl = SIMPLE_IDENT.test(tableName) ? tableName : `"${String(tableName).replace(/"/g, '""')}"`;
  return `SELECT ${quoted.join(",\n       ")}\nFROM ${tbl}\n${order}LIMIT $1::int;`;
}

export function schemaKey(schema) {
  return `${schema.kind}|${schema.sub_domain || ""}`;
}

export function schemaLabel(schema) {
  return schema.kind === "entity" && schema.sub_domain ? `entity [${schema.sub_domain}]` : schema.kind;
}
