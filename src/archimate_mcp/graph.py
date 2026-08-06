"""Graph traversal over the model: bounded neighbourhoods and paths between elements.

Both work off the indexes the parser already builds (``rels_by_source`` /
``rels_by_target``), so nothing here touches XML.
"""

from __future__ import annotations

from collections import deque
from typing import Iterable, Sequence

from archimate_mcp.parser import Element, Relationship

DIRECTIONS = ("out", "in", "both")


def normalize_rel_types(rel_types: Sequence[str] | None) -> set[str] | None:
    """Accept both ``Serving`` and ``ServingRelationship``; None means no filter."""
    if not rel_types:
        return None
    out: set[str] = set()
    for raw in rel_types:
        name = raw.strip()
        if not name:
            continue
        out.add(name if name.endswith("Relationship") else f"{name}Relationship")
    return out or None


class Neighbourhood:
    """The result of a traversal: which elements were reached, and over which edges."""

    def __init__(self) -> None:
        self.elements: dict[str, Element] = {}
        self.edges: dict[str, Relationship] = {}
        self.depth_of: dict[str, int] = {}

    def edge_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for rel in self.edges.values():
            short = rel.type[: -len("Relationship")] if rel.type.endswith("Relationship") else rel.type
            counts[short] = counts.get(short, 0) + 1
        return counts


def _step(model, element_id: str, direction: str,
          allowed: set[str] | None) -> Iterable[tuple[Relationship, str]]:
    """Edges leaving an element in the requested direction, with the element on the far side."""
    if direction in ("out", "both"):
        for rel in model.rels_by_source.get(element_id, []):
            if allowed is None or rel.type in allowed:
                yield rel, rel.target_id
    if direction in ("in", "both"):
        for rel in model.rels_by_target.get(element_id, []):
            if allowed is None or rel.type in allowed:
                yield rel, rel.source_id


def traverse(model, start: Element, depth: int = 1, direction: str = "both",
             rel_types: Sequence[str] | None = None) -> Neighbourhood:
    """Breadth-first walk out to ``depth`` hops.

    Every edge crossed is recorded once, under its own id — the same relationship
    reached from both ends does not become two edges.
    """
    allowed = normalize_rel_types(rel_types)
    result = Neighbourhood()
    result.elements[start.id] = start
    result.depth_of[start.id] = 0

    if depth <= 0:
        return result

    frontier: deque[tuple[str, int]] = deque([(start.id, 0)])
    while frontier:
        current_id, current_depth = frontier.popleft()
        if current_depth >= depth:
            continue
        for rel, other_id in _step(model, current_id, direction, allowed):
            other = model.elements.get(other_id)
            if other is None:
                continue  # dangling reference — the edge has no far side to show
            result.edges[rel.id] = rel
            if other_id not in result.elements:
                result.elements[other_id] = other
                result.depth_of[other_id] = current_depth + 1
                frontier.append((other_id, current_depth + 1))
    return result


def find_paths(model, source: Element, target: Element, max_depth: int = 4,
               direction: str = "both", rel_types: Sequence[str] | None = None,
               max_paths: int = 20) -> list[list[Relationship]]:
    """All shortest routes from source to target, capped at ``max_paths``.

    Shortest only: once a hop count produces results, longer detours are dropped.
    """
    allowed = normalize_rel_types(rel_types)
    if source.id == target.id:
        return []

    # Level-synchronous BFS keeping every predecessor edge, so ties are all kept.
    predecessors: dict[str, list[tuple[str, Relationship]]] = {}
    visited = {source.id}
    frontier = [source.id]
    found_depth: int | None = None

    for hop in range(1, max_depth + 1):
        next_frontier: list[str] = []
        seen_this_level: dict[str, list[tuple[str, Relationship]]] = {}
        for current_id in frontier:
            for rel, other_id in _step(model, current_id, direction, allowed):
                if other_id in visited or other_id not in model.elements:
                    continue
                seen_this_level.setdefault(other_id, []).append((current_id, rel))
        for node_id, preds in seen_this_level.items():
            predecessors[node_id] = preds
            next_frontier.append(node_id)
        visited |= set(seen_this_level)
        if target.id in seen_this_level:
            found_depth = hop
            break
        frontier = next_frontier
        if not frontier:
            break

    if found_depth is None:
        return []

    paths: list[list[Relationship]] = []

    def walk_back(node_id: str, suffix: list[Relationship]) -> None:
        if len(paths) >= max_paths:
            return
        if node_id == source.id:
            paths.append(list(reversed(suffix)))
            return
        for prev_id, rel in predecessors.get(node_id, []):
            walk_back(prev_id, suffix + [rel])

    walk_back(target.id, [])
    return paths[:max_paths]
