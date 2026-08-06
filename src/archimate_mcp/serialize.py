"""Response shaping: element addressing, field projection, the unified graph form.

Everything a tool returns is built here. The rules that matter:

* one shape for every read — nodes grouped by type, each edge written once at its
  source, pure targets living as names inside ``out`` without records of their own;
* nulls and empty collections are never printed;
* a page is cut by response size, not by a node count, so a caller never has to
  guess a limit that fits.
"""

from __future__ import annotations

import difflib
import json
import re
from collections import defaultdict
from typing import Any, Iterable, Sequence

from archimate_mcp.parser import ELEMENT_LAYER, Element, Relationship

# Claude Code truncates tool results at 25k tokens; leave room for the envelope.
TOKEN_BUDGET = 20_000

ID_PREFIX = "id-"
REF_SEP = "#"
SHORT_ID_LEN = 8


def rel_short(rel_type: str) -> str:
    """'ServingRelationship' -> 'Serving'."""
    return rel_type[: -len("Relationship")] if rel_type.endswith("Relationship") else rel_type


def estimate_tokens(text: str) -> int:
    """Deliberately pessimistic token estimate — over-counting only truncates early.

    ASCII runs about 4 characters per token, Cyrillic closer to 2. Both are
    rounded against us so a page that the estimator accepts always fits.
    """
    ascii_chars = sum(1 for ch in text if ch < "\x80")
    return int(ascii_chars / 3 + (len(text) - ascii_chars) / 1.2) + 1


def json_size(obj: Any) -> int:
    return estimate_tokens(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


# ---------------------------------------------------------------------------
# Addressing
# ---------------------------------------------------------------------------


class RefError(Exception):
    """A ref did not resolve. Carries the payload the tool should return."""

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def payload(self) -> dict:
        out = {"ok": False, "error": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        return out


class RefIndex:
    """Human-readable addresses for elements, and the way back.

    Three tiers, computed once per model version. An element is addressed by its
    bare name when that name is unique, by ``name#Type`` when it is not, and by
    ``name#Type#12ab34cd`` when the type does not separate them either. Whatever
    the server hands out in a ``ref``, it accepts back.
    """

    def __init__(self, elements: Iterable[Element]) -> None:
        by_name: dict[str, list[Element]] = defaultdict(list)
        for el in elements:
            by_name[el.name].append(el)

        self._ref_of: dict[str, str] = {}
        self._by_ref: dict[str, Element] = {}
        # Partial keys let an under-specified ref report its own next tier.
        self._by_name: dict[str, list[Element]] = {}
        self._by_name_type: dict[tuple[str, str], list[Element]] = defaultdict(list)

        for name, group in by_name.items():
            self._by_name[name] = group
            if len(group) == 1 and name:
                self._register(group[0], name)
                continue
            by_type: dict[str, list[Element]] = defaultdict(list)
            for el in group:
                by_type[el.type].append(el)
            for type_, same_type in by_type.items():
                self._by_name_type[(name, type_)] = same_type
                if len(same_type) == 1 and name:
                    self._register(same_type[0], f"{name}{REF_SEP}{type_}")
                    continue
                for el in same_type:
                    self._register(el, f"{name}{REF_SEP}{type_}{REF_SEP}{short_id(el.id)}")

    def _register(self, el: Element, ref: str) -> None:
        self._ref_of[el.id] = ref
        self._by_ref[ref] = el

    def ref(self, el: Element) -> str:
        return self._ref_of.get(el.id, el.id)

    def ref_by_id(self, element_id: str, fallback: str = "") -> str:
        return self._ref_of.get(element_id, fallback or element_id)

    def resolve(self, ref: str, elements: dict[str, Element]) -> Element:
        """Turn a ref into an element, or raise with a hint pointing one tier down."""
        if not ref:
            raise RefError("bad_request", "Empty ref", "Pass an element name, name#Type, or id-…")

        if ref.startswith(ID_PREFIX):
            el = elements.get(ref)
            if el is None:
                raise RefError("not_found", f"No element with id {ref}")
            return el

        exact = self._by_ref.get(ref)
        if exact is not None:
            return exact

        parts = ref.split(REF_SEP)
        candidates = self._by_name.get(parts[0], [])
        if not candidates:
            raise RefError("not_found", f"No element named '{parts[0]}'",
                           self._did_you_mean(parts[0]))

        if len(parts) == 1:
            raise self._ambiguous(ref, candidates)

        type_ = parts[1]
        candidates = self._by_name_type.get((parts[0], type_), [])
        if not candidates:
            known = sorted({el.type for el in self._by_name.get(parts[0], [])})
            raise RefError("not_found", f"No '{parts[0]}' of type {type_}",
                           f"Existing types: {', '.join(known)}")
        raise self._ambiguous(ref, candidates)

    def _ambiguous(self, ref: str, candidates: Sequence[Element]) -> RefError:
        """Point at the next tier rather than leaving the caller to guess."""
        options = [self.ref(el) for el in candidates]
        shown = ", ".join(options[:10]) + (", …" if len(options) > 10 else "")
        step = "type" if len(ref.split(REF_SEP)) == 1 else "id"
        return RefError("ambiguous_name",
                        f"'{ref}' matches {len(candidates)} elements",
                        f"Add {step}: {shown}")

    def _did_you_mean(self, name: str) -> str:
        """Suggest names close to what was asked for, not merely overlapping it.

        A plain substring search answers 'order-service-api' with 'api', which helps
        nobody. Edit distance is tried first, then the most distinctive word in
        the query, ranked by how close each candidate is.
        """
        pool = [n for n in self._by_name if n]
        near = difflib.get_close_matches(name, pool, n=5, cutoff=0.7)

        if not near:
            words = sorted(re.split(r"[^\w]+", name.lower()), key=len, reverse=True)
            for word in words:
                if len(word) < 4:
                    break
                hits = [n for n in pool if word in n.lower()]
                if hits:
                    near = sorted(hits, key=lambda n: -difflib.SequenceMatcher(
                        None, name.lower(), n.lower()).ratio())[:5]
                    break

        if not near:
            return "Nothing similar. Look for it with action='search', which also reads documentation."
        return f"Did you mean {', '.join(repr(n) for n in near)}?"


def short_id(element_id: str) -> str:
    body = element_id[len(ID_PREFIX):] if element_id.startswith(ID_PREFIX) else element_id
    return body[:SHORT_ID_LEN]


# ---------------------------------------------------------------------------
# Field projection
# ---------------------------------------------------------------------------

ELEMENT_FIELDS = {"id", "type", "doc", "props", "folder", "views"}
VISUAL_FIELDS = {"x", "y", "w", "h", "fill", "line", "font", "label", "parent"}
STYLE_ALIAS = {"x", "y", "w", "h", "fill", "line", "font", "label", "parent"}

# Relationships carry their own id, name, doc and props, and asking for the
# element's must not drag the edge's along. The `rel.` prefix keeps the two
# namespaces apart: `doc` is the element's, `rel.doc` is the relationship's.
EDGE_FIELDS = {"rel.id", "rel.name", "rel.props", "rel.accessType",
               "rel.bendpoints", "rel.doc"}
EDGE_PREFIX = "rel."

KNOWN_FIELDS = ELEMENT_FIELDS | EDGE_FIELDS | VISUAL_FIELDS | {"style"}


class Fields:
    """Parsed ``fields=[…]``. Unknown names are reported, not silently dropped."""

    def __init__(self, requested: Sequence[str] | None = None) -> None:
        self.requested = list(requested or [])
        self.names: set[str] = set()
        self.prop_keys: list[str] = []
        self.unknown: list[str] = []

        for raw in self.requested:
            field = raw.strip()
            if field == "name":
                continue  # always printed; asking for it explicitly is not an error
            if field.startswith("props."):
                key = field[len("props."):]
                if key:
                    self.prop_keys.append(key)
                continue
            if field == "style":
                self.names |= STYLE_ALIAS
                continue
            if field in KNOWN_FIELDS:
                self.names.add(field)
            elif field:
                self.unknown.append(field)

    def __contains__(self, name: str) -> bool:
        return name in self.names

    @property
    def wants_element_extras(self) -> bool:
        """True when a node record is worth emitting for its own sake."""
        return bool((self.names & (ELEMENT_FIELDS | VISUAL_FIELDS)) or self.prop_keys)

    @property
    def wants_edge_extras(self) -> bool:
        return bool(self.names & EDGE_FIELDS)

    def unknown_hint(self) -> str:
        return (f"Unknown fields: {', '.join(self.unknown)}. "
                f"Valid: {', '.join(sorted(KNOWN_FIELDS))}, props.<key>")


def project_element(el: Element, fields: Fields, ref: str,
                    folder: str | None = None,
                    views: Sequence[str] | None = None) -> dict:
    """Element record. Empty values are omitted, never printed as null."""
    out: dict[str, Any] = {"name": ref}
    if "id" in fields:
        out["id"] = el.id
    if "type" in fields:
        out["type"] = el.type
    if "doc" in fields and el.documentation:
        out["doc"] = el.documentation
    if "props" in fields:
        # Keys with an empty value carry nothing — the model holds 1114 of them
        # under `specification` alone — so they never reach the response.
        picked = {k: v for k, v in el.properties.items() if v}
        if picked:
            out["props"] = picked
    elif fields.prop_keys:
        picked = {k: el.properties[k] for k in fields.prop_keys if el.properties.get(k)}
        if picked:
            out["props"] = picked
    if "folder" in fields and folder:
        out["folder"] = folder
    if "views" in fields and views:
        out["views"] = list(views)
    return out


def project_edge_target(ref: str, rel: Relationship, fields: Fields,
                        visual: dict | None = None) -> Any:
    """A target is a bare ref until something more has to be said about the edge.

    Once anything about edges is asked for, every target in the response takes
    the object form — a list mixing bare strings with objects would make the
    consumer branch on each item.
    """
    if not fields.wants_edge_extras and not visual:
        return ref
    out: dict[str, Any] = {"to": ref}
    if "rel.id" in fields:
        out["id"] = rel.id
    if "rel.name" in fields and rel.name:
        out["name"] = rel.name
    if "rel.props" in fields:
        picked = {k: v for k, v in rel.properties.items() if v}
        if picked:
            out["props"] = picked
    if "rel.accessType" in fields and rel.access_type:
        out["accessType"] = rel.access_type
    if "rel.doc" in fields and rel.documentation:
        out["doc"] = rel.documentation
    if visual:
        out.update(visual)
    return out


# ---------------------------------------------------------------------------
# The unified shape
# ---------------------------------------------------------------------------


class NodeRecord:
    """One node on its way into the response, with everything needed to sort and cut it."""

    __slots__ = ("type", "name", "id", "body", "edge_count")

    def __init__(self, type_: str, name: str, id_: str, body: dict, edge_count: int) -> None:
        self.type = type_
        self.name = name
        self.id = id_
        self.body = body
        self.edge_count = edge_count

    def sort_key(self) -> tuple[str, str, str]:
        return (self.type, self.name, self.id)


def build_out(edges: Sequence[tuple[Relationship, Element]], refs: RefIndex,
              fields: Fields, visuals: dict[str, dict] | None = None) -> dict:
    """``{relType: {targetType: [ref | {to,…}]}}`` — an edge appears once, at its source."""
    grouped: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for rel, target in edges:
        visual = (visuals or {}).get(rel.id)
        entry = project_edge_target(refs.ref(target), rel, fields, visual)
        grouped[rel_short(rel.type)][target.type].append(entry)
    return {rt: {tt: sort_targets(items) for tt, items in sorted(by_type.items())}
            for rt, by_type in sorted(grouped.items())}


def sort_targets(items: list) -> list:
    return sorted(items, key=lambda i: i if isinstance(i, str) else i.get("to", ""))


def paginate(records: list[NodeRecord], offset: int, budget: int
             ) -> tuple[dict, int, bool, bool]:
    """Fill a page until it stops fitting.

    The page size is not a caller's problem: nodes are added, with their edges,
    until the response reaches the budget. Returns the grouped nodes, how many
    records went in, whether more remain, and whether a single record had to be
    cut short on its own.
    """
    records.sort(key=NodeRecord.sort_key)
    window = records[offset:]

    nodes: dict[str, list[dict]] = defaultdict(list)
    used = 0
    taken = 0
    truncated = False

    for rec in window:
        cost = json_size(rec.body) + len(rec.type) + 4
        if used + cost > budget and taken > 0:
            break
        if used + cost > budget and taken == 0:
            # A single node bigger than the whole budget still has to come back,
            # otherwise the caller gets an empty page and no way forward.
            truncated = True
        nodes[rec.type].append(rec.body)
        used += cost
        taken += 1
        if truncated:
            break

    ordered = {t: nodes[t] for t in sorted(nodes)}
    has_more = offset + taken < len(records)
    return ordered, taken, has_more, truncated


def summarize(node_counts: dict[str, int],
              edge_counts: dict[str, int] | None = None) -> dict:
    """~200 bytes that show the shape of the answer before anyone pages through it.

    Node counts cover every element named in the answer, including the pure
    targets that live inside someone's `out` without a record of their own — so
    the summary describes the answer, not the page size.
    """
    summary: dict[str, Any] = {}
    if node_counts:
        summary["nodes"] = dict(sorted(node_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    if edge_counts:
        summary["edges"] = dict(sorted(edge_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    return summary


# ---------------------------------------------------------------------------
# Envelope
# ---------------------------------------------------------------------------


def envelope(action: str, **payload: Any) -> dict:
    out: dict[str, Any] = {"action": action, "ok": True}
    out.update({k: v for k, v in payload.items() if v is not None})
    return out


def error(action: str, code: str, message: str, hint: str | None = None, **extra: Any) -> dict:
    out: dict[str, Any] = {"action": action, "ok": False, "error": code, "message": message}
    if hint:
        out["hint"] = hint
    out.update(extra)
    return out


def truncation_hint(offset: int, taken: int, filters_used: bool) -> str:
    knobs = "drop fields" if filters_used else "narrow with rel_types=[…], drop fields"
    return (f"Response capped at {TOKEN_BUDGET // 1000}k tokens. "
            f"{knobs.capitalize()}, or continue with offset={offset + taken}")


def valid_element_types() -> list[str]:
    return sorted(ELEMENT_LAYER)
