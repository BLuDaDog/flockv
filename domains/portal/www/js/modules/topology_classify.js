// SPDX-License-Identifier: Apache-2.0
// Pure (DOM-free) instance-aware container classification for Topology Rings & Hypervisor Monitor.
// The active instance prefix is ALWAYS derived from catalog_nodes (kind = 'instance'); it is never guessed.

export const CORE_SUBSTRATE_SLUGS = Object.freeze([
  "workflow", "ekv", "postgres", "database", "hypervisor", "inference", "identity"
]);

const GATEWAY_CORE_SLUGS = new Set();

export function resolveInstancePrefix(instance) {
  if (typeof instance !== "string" || !instance.trim()) {
    throw new Error("FlockV instance root missing from catalog_nodes (kind = 'instance'); refusing to guess a container prefix.");
  }
  return `${instance.trim()}_`;
}

export function containerName(c) {
  return String((c && (c.name || (Array.isArray(c.Names) ? c.Names[0] : ""))) || "").replace(/^\//, "");
}

export function isContainerRunning(c) {
  const st = String((c && (c.state || c.State || c.status || c.Status)) || "").toLowerCase();
  return st.includes("running") || st.startsWith("up");
}

// Classifies an instance-relative slug (container name with ^{instPrefix} already stripped).
export function classifyContainerSlug(slug) {
  const s = String(slug || "");
  if (CORE_SUBSTRATE_SLUGS.includes(s)) return "core";
  if (/^(engine|embed)\d*$/.test(s)) return "inference";
  if (s === "caddy" || /^edge_/.test(s)) return "edge";
  if (/^(lan|wan)_/.test(s) || /household|gateway/.test(s)) return "gateway";
  if (/^game_/.test(s) || /7dtd/.test(s)) return "game";
  return "pod";
}

// Splits a container list into owned buckets. Containers outside the instance prefix are reported as `foreign`
// (defense-in-depth: the hypervisor already filters by instance) and are never rendered.
export function classifyTopologyContainers(containers, instPrefix) {
  if (typeof instPrefix !== "string" || !instPrefix.endsWith("_")) {
    throw new Error("classifyTopologyContainers requires a resolved instance prefix (e.g. 'flockvsbx_').");
  }
  const out = { core: [], inference: [], gateway: [], game: [], pods: [], foreign: [], edge: [] };
  for (const c of Array.isArray(containers) ? containers : []) {
    const name = containerName(c);
    if (!name) continue;
    const online = isContainerRunning(c);
    if (!name.startsWith(instPrefix)) {
      out.foreign.push({ name, online, raw: c });
      continue;
    }
    const slug = name.slice(instPrefix.length);
    const bucket = classifyContainerSlug(slug);
    const entry = { name, slug, online, raw: c };
    if (bucket === "core") out.core.push(entry);
    else if (bucket === "inference") out.inference.push(entry);
    else if (bucket === "edge") out.edge.push(entry);
    else if (bucket === "gateway") out.gateway.push(entry);
    else if (bucket === "game") out.game.push(entry);
    else out.pods.push(entry);
  }
  out.inference.sort((a, b) => a.name.localeCompare(b.name));
  return out;
}

export function hypervisorCategoryFor(name, instPrefix) {
  if (!String(name).startsWith(instPrefix)) return "Foreign (other instance)";
  const slug = String(name).slice(instPrefix.length);
  const bucket = classifyContainerSlug(slug);
  if (bucket === "core") return GATEWAY_CORE_SLUGS.has(slug) ? "Gateway / Protocol" : "Core Substrate";
  if (bucket === "inference") return "Cognitive Engine (inference worker)";
  if (bucket === "edge" || bucket === "gateway") return "Gateway / Protocol";
  if (bucket === "game") return "Game Server";
  return "App / Worker";
}

export function isCloudCognitiveProfile(p) {
  const b = String((p && p.backend) || "").trim().toLowerCase();
  return b === "openai_api" || b === "anthropic_api" || b === "gemini_api";
}

// Determines whether a Topology Tier 3 satellite is active by default (hiding stopped
// containers, disabled engines, and non-boot-preset legacy local engines behind "Show Inactive").
export function isTopologyWorkerActive(sat) {
  if (!sat || typeof sat !== "object") return false;
  if (sat.tierId === "tier_edge" || sat.slug === "postgres") return true;
  if (sat.isVirtual) {
    const eng = sat.engine || null;
    if (eng) {
      return eng.enabled !== false && (
        isCloudCognitiveProfile(eng) ||
        eng.is_boot_preset === true ||
        eng.is_default === true
      );
    }
    const prof = sat.profile || null;
    if (prof) {
      return prof.enabled !== false && (
        isCloudCognitiveProfile(prof) ||
        prof.is_default === true
      );
    }
    return true;
  }
  if (sat.isSatellite) {
    return sat.online === true;
  }
  return true;
}

// When this instance does not manage local engine/embed containers (FLOCK_INFERENCE_MANAGE_CONTAINERS=false),
// synthesize one virtual satellite per cognitive_profile so routing/legend stay meaningful without
// borrowing another instance's container names. Also used to render cloud API profiles alongside local GPUs.
export function buildVirtualEngineSatellites(engines) {
  return (Array.isArray(engines) ? engines : [])
    .filter(e => e && e.engine_id)
    .map(e => ({
      id: `vengine:${e.engine_id}`,
      engine: e,
      isCloudEngine: isCloudCognitiveProfile(e),
      isEmbeddingWorker: e.task === "embedding" || e.task === "embed" || e.backend === "cpu_onnx",
      isDefaultProfile: Boolean(e.is_default)
    }));
}

export function buildVirtualProfileSatellites(profiles) {
  return (Array.isArray(profiles) ? profiles : [])
    .filter(p => p && p.profile_id)
    .map(p => ({
      id: `vprofile:${p.profile_id}`,
      profile: p,
      isCloudProfile: isCloudCognitiveProfile(p),
      isEmbeddingWorker: p.task === "embedding" || p.task === "embed",
      isDefaultProfile: Boolean(p.is_default)
    }));
}

// Formats gateway satellite ports & TLS badge (e.g. ":18085 / :18485 🔒") using
// published Docker port mappings when present, falling back to catalog worker ports.
export function formatGatewayPortsLabel(containerPorts, workerSpec) {
  const pub = new Map();
  for (const p of Array.isArray(containerPorts) ? containerPorts : []) {
    if (p && p.PrivatePort && p.PublicPort) {
      pub.set(Number(p.PrivatePort), Number(p.PublicPort));
    }
  }
  const port = Number(workerSpec && workerSpec.port) || 0;
  const tlsPort = Number(workerSpec && workerSpec.tls_port) || 0;
  const tlsOn = Boolean(workerSpec && workerSpec.tls_enabled);
  const hp = port > 0 ? (pub.get(port) || port) : 0;
  if (!hp) return "";
  if (!tlsOn) return `:${hp}`;
  if (tlsPort > 0 && tlsPort !== port) {
    const htp = pub.get(tlsPort) || tlsPort;
    return `:${hp} / :${htp} 🔒`;
  }
  return `:${hp} 🔒`;
}

// Computes an evenly spaced coordinate in a radial arc or multi-row fan around a parent node.
export function computeRadialWorkerCoord({
  parentX,
  parentY,
  idx = 0,
  total = 1,
  baseAngleRad = Math.PI / 2,
  arcSpreadRad = Math.PI * 0.45,
  radius = 135,
  rowRadiusStep = 86,
  perRow = 3
}) {
  const safePerRow = Math.max(1, Number(perRow) || 3);
  const row = Math.floor(idx / safePerRow);
  const rowStart = row * safePerRow;
  const rowCount = Math.max(1, Math.min(safePerRow, total - rowStart));
  const posInRow = idx - rowStart;
  const angle = rowCount === 1
    ? baseAngleRad
    : (baseAngleRad - arcSpreadRad / 2 + (posInRow / (rowCount - 1)) * arcSpreadRad);
  const r = radius + row * rowRadiusStep;
  return {
    x: Math.round(parentX + r * Math.cos(angle)),
    y: Math.round(parentY + r * Math.sin(angle))
  };
}

// Iterative minimum-distance relaxation pass for satellite workers against fixed core/extended
// anchors and peer satellites, keeping all satellites clamped within the SVG canvas bounds.
export function resolveSatelliteCollisions(anchorNodes, satelliteNodes, opts = {}) {
  const minDist = Number(opts.minDist) || 78;
  // Pad iterative separation slightly so post-loop Math.round() never dips below minDist.
  const solveDist = minDist + 2;
  const iterations = Number(opts.iterations) || 36;
  const bounds = Object.assign({ minX: 52, maxX: 828, minY: 46, maxY: 452 }, opts.bounds || {});
  const anchors = (Array.isArray(anchorNodes) ? anchorNodes : []).filter(n => n && Number.isFinite(n.x) && Number.isFinite(n.y));
  const sats = (Array.isArray(satelliteNodes) ? satelliteNodes : []).filter(n => n && Number.isFinite(n.x) && Number.isFinite(n.y));

  const clampSat = (n) => {
    n.x = Math.max(bounds.minX, Math.min(bounds.maxX, n.x));
    n.y = Math.max(bounds.minY, Math.min(bounds.maxY, n.y));
  };
  sats.forEach(clampSat);

  for (let iter = 0; iter < iterations; iter++) {
    for (let i = 0; i < sats.length; i++) {
      const a = sats[i];
      for (const anc of anchors) {
        let dx = a.x - anc.x;
        let dy = a.y - anc.y;
        let d = Math.hypot(dx, dy);
        if (d < solveDist) {
          if (d < 1e-3) { dx = 0; dy = 1; d = 1; }
          const push = (solveDist - d) + 0.5;
          a.x += (dx / d) * push;
          a.y += (dy / d) * push;
          clampSat(a);
        }
      }
      for (let j = i + 1; j < sats.length; j++) {
        const b = sats[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let d = Math.hypot(dx, dy);
        if (d < solveDist) {
          if (d < 1e-3) { dx = 1; dy = 0; d = 1; }
          const push = 0.5 * ((solveDist - d) + 0.5);
          const ux = dx / d;
          const uy = dy / d;
          a.x -= ux * push;
          a.y -= uy * push;
          b.x += ux * push;
          b.y += uy * push;
          clampSat(a);
          clampSat(b);
        }
      }
    }
  }

  for (const s of sats) {
    s.x = Math.round(s.x);
    s.y = Math.round(s.y);
  }
  return sats;
}

// Pure, deterministic 3-tier swimlane layout engine for Flock-V topology.
// Automatically sizes columns, balanced multi-row wrapping, and SVG viewBox bounds
// so node circles, badges, labels, subLabels, and lane headers never overlap.
export function computeSwimlaneTopologyLayout(tiers, opts = {}) {
  const minWidth = Number(opts.minWidth) || 920;
  const padX = Number(opts.padX) || 24;
  const padY = Number(opts.padY) || 14;
  const sideClearance = Number(opts.sideClearance) || 72;
  const laneInsetX = Number(opts.laneInsetX) || 14;
  const laneGap = Number(opts.laneGap) || 18;
  const laneHeaderH = Number(opts.laneHeaderH) || 26;
  const laneTopPad = Number(opts.laneTopPad) || 52;
  const laneBottomPad = Number(opts.laneBottomPad) || 60;
  const minColSpacing = Number(opts.minColSpacing) || 148;
  const maxColSpacing = Number(opts.maxColSpacing) || 186;
  const rowStep = Number(opts.rowStep) || 112;
  const maxPerRow = Math.max(2, Number(opts.maxPerRow) || 6);

  const nonEmptyTiers = (Array.isArray(tiers) ? tiers : [])
    .filter(t => t && Array.isArray(t.nodes) && t.nodes.length > 0);

  if (nonEmptyTiers.length === 0) {
    return { width: minWidth, height: 420, lanes: [], nodes: [] };
  }

  const chunkedTiers = nonEmptyTiers.map((tier) => {
    const items = tier.nodes;
    const rowCount = Math.max(1, Math.ceil(items.length / maxPerRow));
    const base = Math.floor(items.length / rowCount);
    const extra = items.length % rowCount;
    const rows = [];
    let cursor = 0;
    for (let r = 0; r < rowCount; r++) {
      const len = base + (r < extra ? 1 : 0);
      rows.push(items.slice(cursor, cursor + len));
      cursor += len;
    }
    return { tier, rows };
  });

  const maxCols = Math.max(1, ...chunkedTiers.map(ct => Math.max(...ct.rows.map(r => r.length))));
  const sideMargin = padX + sideClearance;
  const requiredWidth = maxCols <= 1
    ? minWidth
    : (2 * sideMargin + (maxCols - 1) * minColSpacing);
  const width = Math.max(minWidth, Math.round(requiredWidth));
  const usableSpan = Math.max(0, width - 2 * sideMargin);

  const lanes = [];
  const placedNodes = [];
  let curY = padY;

  chunkedTiers.forEach((ct, tierIndex) => {
    const { tier, rows } = ct;
    const laneY = curY;
    const laneHeight = laneHeaderH + laneTopPad + Math.max(0, rows.length - 1) * rowStep + laneBottomPad;

    lanes.push({
      id: tier.id,
      title: tier.title,
      subtitle: tier.subtitle || "",
      accent: tier.accent || "#38bdf8",
      tierIndex,
      tierNumber: Number(tier.tierNumber) || (tierIndex + 1),
      x: laneInsetX,
      y: laneY,
      width: width - 2 * laneInsetX,
      height: laneHeight,
      headerX: laneInsetX + 14,
      headerY: laneY + 18,
      headerBottomY: laneY + laneHeaderH,
      nodeCount: tier.nodes.length
    });

    rows.forEach((rowNodes, rowIndex) => {
      const y = Math.round(laneY + laneHeaderH + laneTopPad + rowIndex * rowStep);
      const count = rowNodes.length;
      const tierNumber = Number(tier.tierNumber) || (tierIndex + 1);
      if (count === 1) {
        placedNodes.push({
          ...rowNodes[0],
          x: Math.round(width / 2),
          y,
          tierId: tier.id,
          tierIndex,
          tierNumber,
          rowIndex
        });
        return;
      }
      const step = Math.max(minColSpacing, Math.min(maxColSpacing, usableSpan / (count - 1)));
      const rowSpan = (count - 1) * step;
      const startX = (width - rowSpan) / 2;
      rowNodes.forEach((node, colIndex) => {
        placedNodes.push({
          ...node,
          x: Math.round(startX + colIndex * step),
          y,
          tierId: tier.id,
          tierIndex,
          tierNumber,
          rowIndex
        });
      });
    });

    curY += laneHeight + laneGap;
  });

  const height = Math.max(260, curY - laneGap + padY);
  return { width, height, lanes, nodes: placedNodes };
}
