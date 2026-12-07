"""Tarjan SCC cycle folding and length-normalized beam search preventing weak-bond downgrade."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from anchor_resin_query.mortar_alias_tree.contracts import (
    AliasEdge,
    AliasNodeSpec,
    BeamCandidate,
    CycleWitness,
    FoldedGraphSummary,
    RewriteTreeResult,
)


def _length_penalty(length: int, alpha: float) -> float:
    return ((5.0 + max(1, length)) / 6.0) ** alpha


def _extract_char_ngrams(tokens: tuple[str, ...], n: int) -> set[tuple[str, ...]]:
    if n <= 0 or len(tokens) < n:
        return set()
    return {tokens[i : i + n] for i in range(len(tokens) - n + 1)}


class MortarAliasTreeService:
    """Condenses synonym cycles with Tarjan SCC and expands safe rewrite trees via beam search."""

    def __init__(
        self,
        nodes: dict[str, AliasNodeSpec] | None = None,
        edges: list[AliasEdge] | None = None,
        config_hash: str = "seed-default",
        min_structural_bond_mpa: float = 18.0,
    ) -> None:
        self.config_hash = config_hash
        self.min_structural_bond_mpa = float(min_structural_bond_mpa)
        self.nodes: dict[str, AliasNodeSpec] = dict(nodes or {})
        self.edges: list[AliasEdge] = list(edges or [])
        self._cache: dict[tuple[str, str, int, int, float, int], RewriteTreeResult] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._invalidation_count = 0
        self._folded_adj: dict[str, list[tuple[str, float]]] = {}
        self._rep_map: dict[str, str] = {}
        self._cycles: tuple[CycleWitness, ...] = ()
        self._rebuild_folded_dag()

    @classmethod
    def from_lexicon_payload(
        cls,
        payload: dict[str, Any],
        config_hash: str,
        min_structural_bond_mpa: float = 18.0,
    ) -> "MortarAliasTreeService":
        """Build service instance directly from a lexicon edition payload dictionary."""
        raw_nodes = payload.get("alias_nodes") or {}
        nodes: dict[str, AliasNodeSpec] = {}
        for term, spec in raw_nodes.items():
            nodes[term] = AliasNodeSpec(
                term=term,
                canonical=str(spec.get("canonical", term)),
                chemistry=str(spec.get("chemistry", "VINYL_ESTER")),
                bond_mpa=float(spec.get("bond_mpa", 20.0)),
            )
        edges: list[AliasEdge] = []
        for edge in payload.get("alias_edges") or []:
            src = str(edge["src"])
            dst = str(edge["dst"])
            if src not in nodes:
                nodes[src] = AliasNodeSpec(src, src, "VINYL_ESTER", 20.0)
            if dst not in nodes:
                nodes[dst] = AliasNodeSpec(dst, dst, "VINYL_ESTER", 20.0)
            edges.append(AliasEdge(src=src, dst=dst, log_prob=float(edge.get("log_prob", -0.5))))
        return cls(
            nodes=nodes,
            edges=edges,
            config_hash=config_hash,
            min_structural_bond_mpa=min_structural_bond_mpa,
        )

    def reload_lexicon(self, payload: dict[str, Any], new_config_hash: str) -> None:
        """Reload alias graph from updated lexicon and invalidate prior cached rewrites."""
        updated = self.from_lexicon_payload(
            payload=payload,
            config_hash=new_config_hash,
            min_structural_bond_mpa=self.min_structural_bond_mpa,
        )
        self.nodes = updated.nodes
        self.edges = updated.edges
        self._folded_adj = updated._folded_adj
        self._rep_map = updated._rep_map
        self._cycles = updated._cycles
        self.invalidate_cache(new_config_hash)

    def invalidate_cache(self, new_config_hash: str | None = None) -> int:
        """Clear all cached rewrite trees when lexicon configuration changes."""
        cleared = len(self._cache)
        self._cache.clear()
        if new_config_hash is not None:
            self.config_hash = new_config_hash
        self._invalidation_count += 1
        return cleared

    def cache_stats(self) -> dict[str, Any]:
        """Return cache utilization and invalidation telemetry."""
        return {
            "config_hash": self.config_hash,
            "entries": len(self._cache),
            "hits": self._cache_hits,
            "misses": self._cache_misses,
            "invalidations": self._invalidation_count,
        }

    def _tarjan_scc_iterative(self, adj: dict[str, list[str]]) -> list[list[str]]:
        """Iterative Tarjan SCC algorithm avoiding Python recursion limits on deep alias graphs."""
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        on_stack: set[str] = set()
        stack: list[str] = []
        sccs: list[list[str]] = []

        for start in sorted(self.nodes.keys()):
            if start in indices:
                continue
            call_stack: list[tuple[str, int]] = [(start, 0)]
            indices[start] = lowlink[start] = index_counter
            index_counter += 1
            stack.append(start)
            on_stack.add(start)

            while call_stack:
                v, next_idx = call_stack[-1]
                neighbors = adj.get(v, [])
                if next_idx < len(neighbors):
                    call_stack[-1] = (v, next_idx + 1)
                    w = neighbors[next_idx]
                    if w not in indices:
                        indices[w] = lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        call_stack.append((w, 0))
                    elif w in on_stack:
                        lowlink[v] = min(lowlink[v], indices[w])
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        lowlink[parent] = min(lowlink[parent], lowlink[v])
                    if lowlink[v] == indices[v]:
                        comp: list[str] = []
                        while True:
                            w = stack.pop()
                            on_stack.remove(w)
                            comp.append(w)
                            if w == v:
                                break
                        sccs.append(sorted(comp))
        return sccs

    def _rebuild_folded_dag(self) -> None:
        raw_adj: dict[str, list[str]] = {term: [] for term in self.nodes}
        self_loops: set[str] = set()
        for edge in self.edges:
            if edge.src == edge.dst:
                self_loops.add(edge.src)
            else:
                raw_adj.setdefault(edge.src, []).append(edge.dst)

        for k in raw_adj:
            raw_adj[k] = sorted(set(raw_adj[k]))

        sccs = self._tarjan_scc_iterative(raw_adj)
        rep_map: dict[str, str] = {}
        cycles: list[CycleWitness] = []

        for comp in sccs:
            # Deterministic canonical representative: highest bond_mpa, then canonical match, then term.
            rep = max(
                comp,
                key=lambda t: (
                    self.nodes[t].bond_mpa if t in self.nodes else 0.0,
                    1 if t in self.nodes and self.nodes[t].canonical == t else 0,
                    t,
                ),
            )
            for member in comp:
                rep_map[member] = rep
            if len(comp) > 1:
                witness = tuple(comp + [comp[0]])
                cycles.append(
                    CycleWitness(
                        representative=rep,
                        members=tuple(comp),
                        is_self_loop=False,
                        witness_path=witness,
                    )
                )
            elif comp[0] in self_loops:
                cycles.append(
                    CycleWitness(
                        representative=rep,
                        members=(comp[0],),
                        is_self_loop=True,
                        witness_path=(comp[0], comp[0]),
                    )
                )

        # Build condensed acyclic adjacency keeping the highest log_prob edge between distinct reps.
        best_edge: dict[tuple[str, str], float] = {}
        for edge in self.edges:
            r_src = rep_map.get(edge.src, edge.src)
            r_dst = rep_map.get(edge.dst, edge.dst)
            if r_src == r_dst:
                continue
            key = (r_src, r_dst)
            if key not in best_edge or edge.log_prob > best_edge[key]:
                best_edge[key] = edge.log_prob

        folded_adj: dict[str, list[tuple[str, float]]] = {}
        for (r_src, r_dst), lp in sorted(best_edge.items()):
            folded_adj.setdefault(r_src, []).append((r_dst, lp))

        self._rep_map = rep_map
        self._cycles = tuple(sorted(cycles, key=lambda c: c.representative))
        self._folded_adj = folded_adj

    def summarize_graph(self) -> FoldedGraphSummary:
        """Return condensation summary and all cycle witnesses."""
        folded_nodes = set(self._rep_map.values())
        folded_edge_count = sum(len(v) for v in self._folded_adj.values())
        return FoldedGraphSummary(
            node_count=len(self.nodes),
            edge_count=folded_edge_count,
            folded_node_count=len(folded_nodes),
            cycles_folded=self._cycles,
            representative_map=dict(self._rep_map),
        )

    def _is_weak_bond_downgrade(self, src_term: str, dst_term: str) -> tuple[bool, str]:
        src_spec = self.nodes.get(src_term)
        dst_spec = self.nodes.get(dst_term)
        if src_spec is None or dst_spec is None:
            return False, ""
        if src_spec.bond_mpa >= self.min_structural_bond_mpa:
            if dst_spec.chemistry == "UNSATURATED_POLYESTER":
                return True, "BLOCKED_POLYESTER_DOWNGRADE"
            if dst_spec.bond_mpa < self.min_structural_bond_mpa:
                return True, "BLOCKED_LOW_BOND_DOWNGRADE"
        return False, ""

    def expand_rewrites(
        self,
        source_term: str,
        *,
        beam_width: int = 4,
        max_depth: int = 4,
        length_alpha: float = 0.7,
        no_repeat_ngram_size: int = 1,
    ) -> RewriteTreeResult:
        """Run length-normalized, n-gram-repeat-free beam search over the folded alias DAG."""
        cache_key = (
            self.config_hash,
            source_term,
            beam_width,
            max_depth,
            round(length_alpha, 4),
            no_repeat_ngram_size,
        )
        if cache_key in self._cache:
            self._cache_hits += 1
            return replace(self._cache[cache_key], cache_hit=True)

        self._cache_misses += 1
        start_rep = self._rep_map.get(source_term, source_term)
        if start_rep not in self.nodes:
            res = RewriteTreeResult(
                source_term=source_term,
                config_hash=self.config_hash,
                cache_hit=False,
                candidates=(),
                cycles_folded=self._cycles,
            )
            self._cache[cache_key] = res
            return res

        # Beam state: (path_tuple, raw_log_prob)
        beam: list[tuple[tuple[str, ...], float]] = [((start_rep,), 0.0)]
        completed: list[tuple[tuple[str, ...], float]] = []
        blocked_downgrades: list[dict[str, Any]] = []
        blocked_repeats = 0

        for _step in range(max_depth):
            next_beam: list[tuple[tuple[str, ...], float]] = []
            for path, score in beam:
                cur = path[-1]
                neighbors = self._folded_adj.get(cur, [])
                if not neighbors:
                    completed.append((path, score))
                    continue

                expanded_any = False
                seen_ngrams = _extract_char_ngrams(path, no_repeat_ngram_size)
                for nxt, edge_lp in neighbors:
                    downgrade, reason = self._is_weak_bond_downgrade(path[0], nxt)
                    if downgrade:
                        blocked_downgrades.append(
                            {
                                "from": cur,
                                "to": nxt,
                                "reason": reason,
                                "target_chemistry": self.nodes[nxt].chemistry,
                                "target_bond_mpa": self.nodes[nxt].bond_mpa,
                            }
                        )
                        continue

                    candidate_path = path + (nxt,)
                    if no_repeat_ngram_size > 0:
                        tail_ngram = candidate_path[-no_repeat_ngram_size:]
                        if tail_ngram in seen_ngrams or nxt in path:
                            blocked_repeats += 1
                            continue

                    expanded_any = True
                    next_beam.append((candidate_path, score + edge_lp))

                if not expanded_any:
                    completed.append((path, score))

            if not next_beam:
                break
            next_beam.sort(
                key=lambda item: item[1] / _length_penalty(len(item[0]), length_alpha),
                reverse=True,
            )
            beam = next_beam[:beam_width]

        completed.extend(beam)
        # Deduplicate by final target node keeping best normalized score
        best_by_target: dict[str, BeamCandidate] = {}
        for path, raw_lp in completed:
            target = path[-1]
            spec = self.nodes[target]
            norm_score = raw_lp / _length_penalty(len(path), length_alpha)
            cand = BeamCandidate(
                path=path,
                target_term=target,
                canonical=spec.canonical,
                chemistry=spec.chemistry,
                bond_mpa=spec.bond_mpa,
                raw_log_prob=raw_lp,
                normalized_score=norm_score,
            )
            prev = best_by_target.get(target)
            if prev is None or cand.normalized_score > prev.normalized_score:
                best_by_target[target] = cand

        ordered = tuple(
            sorted(
                best_by_target.values(),
                key=lambda c: (c.normalized_score, c.bond_mpa, len(c.path)),
                reverse=True,
            )
        )
        result = RewriteTreeResult(
            source_term=source_term,
            config_hash=self.config_hash,
            cache_hit=False,
            candidates=ordered,
            blocked_downgrades=tuple(blocked_downgrades),
            blocked_repeats=blocked_repeats,
            cycles_folded=self._cycles,
        )
        self._cache[cache_key] = result
        return result
