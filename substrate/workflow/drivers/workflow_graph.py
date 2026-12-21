"""
Deterministic Directed Cyclic Graph (DCG) compiler and scheduling state for workflow runs.

This module is pure: it performs no I/O and holds no driver references. The workflow
driver compiles a step list into a ``WorkflowGraph`` once per run and then drives the
JSON-serializable scheduling state (``init_state``) through ``advance`` and ``reenter``.

Edge semantics
--------------
Every edge ``src -> dst`` is one of three kinds:

* ``dep``          ``dst`` declares ``src`` in ``depends_on``. Live when ``src`` succeeds.
* ``branch``       ``dst`` is an explicit branch target of ``src`` (switch case/default,
                   condition on_true/on_false, scope on_failure). Live only when ``src``
                   succeeds *and* selects ``dst``.
* ``fallthrough``  Legacy implicit successor of a branching node (step without a
                   ``depends_on`` key directly after a switch/condition/scope). Live when
                   ``src`` succeeds and selects no explicit target, or selects ``dst``.

A node becomes ready once every incoming (non-loop) edge has resolved and at least one
is live. If every incoming edge resolved dead, the node is skipped and the skip cascades
downstream (dead-path elimination). This gives deterministic OR-join convergence for
mutually exclusive branches without any index arithmetic.

Cycles
------
Cycles are only legal when closed by a branch edge pointing to an ancestor (a loop
anchor). Those edges are removed from readiness accounting and recorded as
``loop_edges``. When a branch selects a loop edge, the anchor's downstream region is
reset and the anchor is re-activated, subject to ``max_iterations``.

Legacy compatibility
--------------------
A step with *no* ``depends_on`` key implicitly depends on the preceding step in the
array. A step with ``depends_on: []`` is an explicit root. This normalization happens
once at compile time; the scheduler itself never consults array positions except as a
deterministic tie-breaker for launch order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

TERMINAL_TARGETS = frozenset({"end", "complete", "terminal"})
BRANCHING_TYPES = frozenset({"switch", "condition", "scope", "approval_gate"})
DEFAULT_MAX_ITERATIONS = 20

EDGE_DEP = "dep"
EDGE_BRANCH = "branch"
EDGE_FALLTHROUGH = "fallthrough"

PENDING = "pending"
READY = "ready"
RUNNING = "running"
COMPLETED = "completed"
BYPASSED = "bypassed"      # step-level `condition` evaluated false; successors still run
SKIPPED = "skipped"        # dead path; successors evaluated for skip cascade
AWAITING = "awaiting"      # suspended on human approval
SUCCESS_STATES = frozenset({COMPLETED, BYPASSED})
RESOLVED_STATES = frozenset({COMPLETED, BYPASSED, SKIPPED})


class GraphCompileError(ValueError):
    """Raised when a step list cannot be compiled into a schedulable graph."""


class GraphIterationLimitError(RuntimeError):
    """Raised when a node is re-entered beyond its max_iterations budget."""


def step_id_of(step: dict[str, Any], idx: int) -> str:
    return str(step.get("id") or step.get("step_id") or f"step_{idx}")


def is_terminal(target: Any) -> bool:
    return isinstance(target, str) and target.strip().lower() in TERMINAL_TARGETS


def branch_targets(step: dict[str, Any]) -> list[str]:
    """Ordered, de-duplicated list of explicit branch targets declared by a step."""
    params = step.get("params") if isinstance(step.get("params"), dict) else {}
    out: list[str] = []

    def _add(v: Any) -> None:
        if isinstance(v, str) and v and v not in out:
            out.append(v)

    stype = step.get("type")
    if stype == "switch":
        for case in step.get("cases") or params.get("cases") or []:
            if isinstance(case, dict):
                _add(case.get("target") or case.get("then"))
        _add(step.get("default") or params.get("default"))
    elif stype == "condition":
        for k in ("on_true", "then", "on_false", "else"):
            _add(step.get(k) or params.get(k))
    elif stype == "approval_gate":
        for k in ("on_approve", "on_reject"):
            _add(step.get(k) or params.get(k))
    elif stype == "scope":
        _add(step.get("on_failure") or (step.get("policy") or {}).get("on_failure"))
    return out


def declared_deps(step: dict[str, Any]) -> Optional[list[str]]:
    """Returns explicit dependencies, or None when the step omits the key entirely."""
    if "depends_on" not in step:
        return None
    raw = step.get("depends_on")
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw] if raw else []
    if isinstance(raw, (list, tuple)):
        return [str(d) for d in raw if d]
    raise GraphCompileError(f"Step '{step_id_of(step, -1)}' has malformed depends_on: {raw!r}")


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: str


@dataclass
class WorkflowGraph:
    order: list[str]
    nodes: dict[str, dict[str, Any]]
    incoming: dict[str, list[Edge]]
    outgoing: dict[str, list[Edge]]
    loop_edges: dict[str, list[str]]
    roots: list[str]
    max_iterations: dict[str, int]
    regions: dict[str, list[str]] = field(default_factory=dict)

    def index(self, node_id: str) -> int:
        return self._index[node_id]

    def __post_init__(self) -> None:
        self._index = {nid: i for i, nid in enumerate(self.order)}

    def sort(self, ids: Iterable[str]) -> list[str]:
        return sorted(set(ids), key=self._index.__getitem__)

    def is_loop_edge(self, src: str, dst: str) -> bool:
        return dst in self.loop_edges.get(src, ())

    def describe(self) -> dict[str, Any]:
        """JSON-friendly topology summary (used for run telemetry and debugging)."""
        return {
            "roots": list(self.roots),
            "edges": [
                {"src": e.src, "dst": e.dst, "kind": e.kind}
                for nid in self.order for e in self.outgoing[nid]
            ],
            "loop_edges": [
                {"src": s, "dst": d} for s in self.order for d in self.loop_edges.get(s, [])
            ],
        }


def _reachable(adj: dict[str, set[str]], start: str, goal: str) -> bool:
    stack, seen = [start], set()
    while stack:
        cur = stack.pop()
        if cur == goal:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(adj.get(cur, ()))
    return False


def _find_cycle(order: list[str], adj: dict[str, set[str]]) -> Optional[list[str]]:
    """Returns one cycle (as a node list) if the adjacency contains any, else None."""
    color = {n: 0 for n in order}
    parent: dict[str, Optional[str]] = {}
    index = {n: i for i, n in enumerate(order)}
    for root in order:
        if color[root]:
            continue
        stack = [(root, iter(sorted(adj.get(root, ()), key=index.__getitem__)))]
        color[root], parent[root] = 1, None
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = 2
                stack.pop()
                continue
            if color[nxt] == 1:
                path, cur = [], node
                while cur is not None and cur != nxt:
                    path.append(cur)
                    cur = parent.get(cur)
                return [nxt] + list(reversed(path)) + [nxt]
            if color[nxt] == 0:
                color[nxt], parent[nxt] = 1, node
                stack.append((nxt, iter(sorted(adj.get(nxt, ()), key=index.__getitem__))))
    return None


def compile_graph(
    steps: list[dict[str, Any]],
    default_max_iterations: Optional[int] = None,
) -> WorkflowGraph:
    """Compiles a validated step list into a schedulable directed (possibly cyclic) graph."""
    budget = int(default_max_iterations or DEFAULT_MAX_ITERATIONS)
    order = [step_id_of(s, i) for i, s in enumerate(steps)]
    nodes = dict(zip(order, steps))
    index = {nid: i for i, nid in enumerate(order)}

    targets: dict[str, list[str]] = {}
    for nid in order:
        t = [x for x in branch_targets(nodes[nid]) if not is_terminal(x)]
        missing = [x for x in t if x not in nodes]
        if missing:
            raise GraphCompileError(f"Step '{nid}' branches to unknown step(s): {missing}")
        targets[nid] = t

    edges: dict[tuple[str, str], str] = {}
    for i, nid in enumerate(order):
        deps = declared_deps(nodes[nid])
        implicit = deps is None
        if implicit:
            deps = [order[i - 1]] if i > 0 else []
        for src in deps:
            if src not in nodes:
                raise GraphCompileError(f"Step '{nid}' depends on unknown step '{src}'")
            if src == nid:
                raise GraphCompileError(f"Step '{nid}' cannot depend on itself")
            src_branching = nodes[src].get("type") in BRANCHING_TYPES
            if src_branching and nid in targets[src]:
                kind = EDGE_BRANCH
            elif src_branching and implicit:
                kind = EDGE_FALLTHROUGH
            else:
                kind = EDGE_DEP
            edges[(src, nid)] = kind
    for src in order:
        for dst in targets[src]:
            edges.setdefault((src, dst), EDGE_BRANCH)

    # Loop detection: backward-pointing branch edges are loop candidates. The remaining
    # graph must be acyclic; a candidate becomes a loop edge only if its target is a true
    # ancestor of its source (otherwise it is an ordinary forward jump).
    candidates = sorted(
        (k for k, kind in edges.items() if kind == EDGE_BRANCH and index[k[1]] <= index[k[0]]),
        key=lambda k: (index[k[0]], index[k[1]]),
    )
    forward = {k: v for k, v in edges.items() if k not in set(candidates)}
    adj: dict[str, set[str]] = {n: set() for n in order}
    for (s, d) in forward:
        adj[s].add(d)
    cycle = _find_cycle(order, adj)
    if cycle:
        raise GraphCompileError(
            "Dependency cycle is not closed by a switch/condition back-edge: " + " -> ".join(cycle)
        )

    loop_edges: dict[str, list[str]] = {}
    for (s, d) in candidates:
        if _reachable(adj, d, s):
            loop_edges.setdefault(s, []).append(d)
        else:
            adj[s].add(d)
            forward[(s, d)] = EDGE_BRANCH

    incoming: dict[str, list[Edge]] = {n: [] for n in order}
    outgoing: dict[str, list[Edge]] = {n: [] for n in order}
    for (s, d), kind in sorted(forward.items(), key=lambda kv: (index[kv[0][1]], index[kv[0][0]])):
        e = Edge(s, d, kind)
        incoming[d].append(e)
        outgoing[s].append(e)
    for n in order:
        outgoing[n].sort(key=lambda e: index[e.dst])

    roots = [n for n in order if not incoming[n]]
    if not roots:
        raise GraphCompileError("Workflow graph has no entry anchor (every step has dependencies)")

    regions: dict[str, list[str]] = {}
    for anchors in loop_edges.values():
        for anchor in anchors:
            if anchor in regions:
                continue
            seen, stack = set(), [anchor]
            while stack:
                cur = stack.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                stack.extend(adj[cur])
            regions[anchor] = sorted(seen, key=index.__getitem__)

    max_iters = {}
    for nid in order:
        raw = nodes[nid].get("max_iterations")
        try:
            max_iters[nid] = max(1, int(raw)) if raw is not None else budget
        except (TypeError, ValueError):
            raise GraphCompileError(f"Step '{nid}' has invalid max_iterations: {raw!r}")

    return WorkflowGraph(
        order=order,
        nodes=nodes,
        incoming=incoming,
        outgoing=outgoing,
        loop_edges=loop_edges,
        roots=roots,
        max_iterations=max_iters,
        regions=regions,
    )


# ── Scheduling state (JSON-serializable, persisted with the run) ─────────────

def init_state(graph: WorkflowGraph) -> dict[str, Any]:
    state = {
        "nodes": {nid: PENDING for nid in graph.order},
        "selected": {},
        "iterations": {},
        "terminated": False,
    }
    for root in graph.roots:
        state["nodes"][root] = READY
    return state


def _edge_live(state: dict[str, Any], edge: Edge) -> Optional[bool]:
    src_state = state["nodes"][edge.src]
    if src_state == SKIPPED:
        return False
    if src_state not in SUCCESS_STATES:
        return None
    if edge.kind == EDGE_DEP:
        return True
    selected = state["selected"].get(edge.src) or []
    if edge.kind == EDGE_BRANCH:
        return edge.dst in selected
    return not selected or edge.dst in selected  # fallthrough


def evaluate(graph: WorkflowGraph, state: dict[str, Any], node_id: str) -> Optional[str]:
    """Returns 'ready', 'skip', or None (still waiting on unresolved predecessors)."""
    verdicts = [_edge_live(state, e) for e in graph.incoming[node_id]]
    if not verdicts or any(v is None for v in verdicts):
        return None
    return "ready" if any(verdicts) else "skip"

def advance(graph: WorkflowGraph, state: dict[str, Any], source: str) -> tuple[list[str], list[str]]:
    """
    Propagates the resolution of ``source`` to its successors.
    Returns (newly_ready, newly_skipped) in deterministic graph order.
    """
    ready: list[str] = []
    skipped: list[str] = []
    frontier = [source]
    while frontier:
        cur = frontier.pop(0)
        for edge in graph.outgoing[cur]:
            dst = edge.dst
            if state["nodes"][dst] != PENDING:
                continue
            verdict = evaluate(graph, state, dst)
            if verdict == "ready":
                state["nodes"][dst] = READY
                ready.append(dst)
            elif verdict == "skip":
                state["nodes"][dst] = SKIPPED
                skipped.append(dst)
                frontier.append(dst)
    return graph.sort(ready), graph.sort(skipped)


def reenter(graph: WorkflowGraph, state: dict[str, Any], anchor: str) -> list[str]:
    """
    Activates a loop anchor through a back-edge. Resets the anchor's downstream region
    (except nodes still in flight) so the cycle body can execute again.
    Returns the list of node ids that were reset.
    """
    used = state["iterations"].get(anchor, 0)
    limit = graph.max_iterations.get(anchor, DEFAULT_MAX_ITERATIONS)
    if used >= limit:
        raise GraphIterationLimitError(
            f"Loop anchor '{anchor}' exceeded max_iterations ({limit})"
        )
    reset: list[str] = []
    for nid in graph.regions.get(anchor, [anchor]):
        if state["nodes"][nid] == RUNNING:
            continue
        state["nodes"][nid] = PENDING
        state["selected"].pop(nid, None)
        reset.append(nid)
    state["nodes"][anchor] = READY
    return reset


def ready_nodes(graph: WorkflowGraph, state: dict[str, Any]) -> list[str]:
    return [nid for nid in graph.order if state["nodes"][nid] == READY]


def terminate(graph: WorkflowGraph, state: dict[str, Any]) -> list[str]:
    """Marks the run terminated and skips every node that has not started."""
    state["terminated"] = True
    dropped = []
    for nid in graph.order:
        if state["nodes"][nid] in (PENDING, READY):
            state["nodes"][nid] = SKIPPED
            dropped.append(nid)
    return dropped
