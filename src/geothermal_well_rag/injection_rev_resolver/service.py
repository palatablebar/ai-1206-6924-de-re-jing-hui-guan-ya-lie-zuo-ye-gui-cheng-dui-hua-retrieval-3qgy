"""Tarjan SCC condensation to DAG and revoked fracturing parameter blocking."""

from __future__ import annotations

import hashlib
import heapq
import json
from typing import Sequence

from geothermal_well_rag.injection_rev_resolver.contracts import (
    BLOCKED_STATUSES,
    BlockedClauseAudit,
    RevisionCycleError,
    RevisionNode,
    RevisionResolutionResult,
    SccCluster,
)


def compute_tarjan_scc(adjacency: dict[str, list[str]]) -> list[list[str]]:
    """Run iterative Tarjan strongly connected components algorithm."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    tarjan_stack: list[str] = []
    sccs: list[list[str]] = []

    for start in sorted(adjacency):
        if start in indices:
            continue
        call_stack: list[tuple[str, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        tarjan_stack.append(start)
        on_stack.add(start)

        while call_stack:
            node, nb_idx = call_stack[-1]
            neighbors = adjacency.get(node, [])
            if nb_idx < len(neighbors):
                nxt = neighbors[nb_idx]
                call_stack[-1] = (node, nb_idx + 1)
                if nxt not in indices:
                    indices[nxt] = lowlink[nxt] = index_counter
                    index_counter += 1
                    tarjan_stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, 0))
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])
                if lowlink[node] == indices[node]:
                    comp: list[str] = []
                    while True:
                        member = tarjan_stack.pop()
                        on_stack.remove(member)
                        comp.append(member)
                        if member == node:
                            break
                    sccs.append(sorted(comp))
    return sccs


def _extract_cycle_path(members: Sequence[str], adjacency: dict[str, list[str]]) -> tuple[str, ...]:
    """Extract a deterministic closed walk inside an SCC for cycle reporting."""
    member_set = set(members)
    start = min(members)
    if start in adjacency.get(start, ()):
        return (start, start)
    parent: dict[str, str] = {}
    queue = [start]
    visited = {start}
    while queue:
        cur = queue.pop(0)
        for nxt in adjacency.get(cur, ()):
            if nxt not in member_set:
                continue
            if nxt == start:
                path = [start]
                walk = cur
                while walk != start:
                    path.append(walk)
                    walk = parent[walk]
                path.append(start)
                return tuple(reversed(path))
            if nxt not in visited:
                visited.add(nxt)
                parent[nxt] = cur
                queue.append(nxt)
    return tuple(sorted(members)) + (start,)


class InjectionRevResolverService:
    """Resolves SOP revision graphs into an acyclic DAG and blocks revoked/superseded clauses."""

    def __init__(self, initial_config_hash: str = "init") -> None:
        self.active_config_hash = initial_config_hash
        self._cache: dict[str, RevisionResolutionResult] = {}
        self.invalidation_count = 0

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Invalidate cached revision DAG resolutions when edition config_hash updates."""
        cleared = len(self._cache)
        self._cache.clear()
        self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, object]:
        return {
            "active_config_hash": self.active_config_hash,
            "cached_entries": len(self._cache),
            "invalidation_count": self.invalidation_count,
        }

    def _cache_key(self, nodes: Sequence[RevisionNode], strict_acyclic: bool) -> str:
        payload = {
            "config_hash": self.active_config_hash,
            "strict_acyclic": strict_acyclic,
            "nodes": [
                (n.clause_id, n.status, list(n.supersedes_ids), n.published_utc)
                for n in sorted(nodes, key=lambda x: x.clause_id)
            ],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def resolve_lineage(
        self,
        nodes: Sequence[RevisionNode],
        strict_acyclic: bool = False,
        config_hash: str | None = None,
    ) -> RevisionResolutionResult:
        """Condense cyclic revision chains via Tarjan SCC and block revoked/superseded clauses."""
        if config_hash is not None and config_hash != self.active_config_hash:
            self.invalidate_cache(config_hash)

        key = self._cache_key(nodes, strict_acyclic)
        cached = self._cache.get(key)
        if cached is not None:
            return RevisionResolutionResult(
                config_hash=cached.config_hash,
                active_clause_ids=cached.active_clause_ids,
                blocked_clauses=cached.blocked_clauses,
                topo_order=cached.topo_order,
                scc_clusters=cached.scc_clusters,
                cycle_paths=cached.cycle_paths,
                cache_hit=True,
            )

        node_map = {n.clause_id: n for n in nodes}
        # Edge u -> v means u supersedes v (newer -> older), so topological order puts newest/superseding first.
        adjacency: dict[str, list[str]] = {cid: [] for cid in sorted(node_map)}
        superseded_by: dict[str, set[str]] = {cid: set() for cid in node_map}

        for cid in sorted(node_map):
            node = node_map[cid]
            for old_id in sorted(set(node.supersedes_ids)):
                if old_id in node_map:
                    adjacency[cid].append(old_id)
                    if old_id != cid and node.status == "ACTIVE":
                        superseded_by[old_id].add(cid)

        sccs = compute_tarjan_scc(adjacency)
        clusters: list[SccCluster] = []
        cycle_paths: list[tuple[str, ...]] = []
        node_to_cluster: dict[str, str] = {}

        for idx, comp in enumerate(sccs):
            has_self_loop = len(comp) == 1 and comp[0] in adjacency.get(comp[0], ())
            is_cycle = len(comp) > 1 or has_self_loop
            if is_cycle:
                cpath = _extract_cycle_path(comp, adjacency)
                cycle_paths.append(cpath)
                if strict_acyclic:
                    raise RevisionCycleError(cpath)

            # Pick canonical representative: prefer ACTIVE, latest published_utc, lexicographically smallest ID
            rep = min(
                comp,
                key=lambda c: (
                    0 if node_map[c].status == "ACTIVE" else 1,
                    node_map[c].published_utc,
                    c,
                ),
            )
            cluster_id = f"SCC-{idx:03d}:{rep}"
            clusters.append(
                SccCluster(
                    cluster_id=cluster_id,
                    members=tuple(comp),
                    representative_id=rep,
                    is_cycle=is_cycle,
                )
            )
            for member in comp:
                node_to_cluster[member] = cluster_id

        # Condensed DAG topological sort (Kahn's algorithm with min-heap for deterministic order)
        dag_edges: dict[str, set[str]] = {c.cluster_id: set() for c in clusters}
        in_degree: dict[str, int] = {c.cluster_id: 0 for c in clusters}
        for u, nbrs in adjacency.items():
            cu = node_to_cluster[u]
            for v in nbrs:
                cv = node_to_cluster[v]
                if cu != cv and cv not in dag_edges[cu]:
                    dag_edges[cu].add(cv)
                    in_degree[cv] += 1

        heap = [cid for cid, deg in in_degree.items() if deg == 0]
        heapq.heapify(heap)
        cluster_rep = {c.cluster_id: c.representative_id for c in clusters}
        topo_reps: list[str] = []
        while heap:
            cur_c = heapq.heappop(heap)
            topo_reps.append(cluster_rep[cur_c])
            for nxt_c in sorted(dag_edges[cur_c]):
                in_degree[nxt_c] -= 1
                if in_degree[nxt_c] == 0:
                    heapq.heappush(heap, nxt_c)

        cycle_members = {m for c in clusters if c.is_cycle for m in c.members}
        cluster_rep_set = {c.representative_id for c in clusters}

        active_ids: list[str] = []
        blocked: list[BlockedClauseAudit] = []

        for cid in sorted(node_map):
            node = node_map[cid]
            if node.status in BLOCKED_STATUSES:
                blocked.append(
                    BlockedClauseAudit(
                        clause_id=cid,
                        status=node.status,
                        reason_code=f"BLOCKED_{node.status}",
                        superseded_by=tuple(sorted(superseded_by.get(cid, ()))),
                    )
                )
                continue

            if superseded_by.get(cid) and cid not in cycle_members:
                blocked.append(
                    BlockedClauseAudit(
                        clause_id=cid,
                        status="SUPERSEDED",
                        reason_code="BLOCKED_SUPERSEDED_BY_NEWER",
                        superseded_by=tuple(sorted(superseded_by[cid])),
                    )
                )
                continue

            if cid in cycle_members and cid not in cluster_rep_set:
                blocked.append(
                    BlockedClauseAudit(
                        clause_id=cid,
                        status=node.status,
                        reason_code="BLOCKED_CYCLE_COLLAPSED",
                        superseded_by=(),
                    )
                )
                continue

            active_ids.append(cid)

        result = RevisionResolutionResult(
            config_hash=self.active_config_hash,
            active_clause_ids=tuple(active_ids),
            blocked_clauses=tuple(blocked),
            topo_order=tuple(topo_reps),
            scc_clusters=tuple(clusters),
            cycle_paths=tuple(cycle_paths),
            cache_hit=False,
        )
        self._cache[key] = result
        return result
