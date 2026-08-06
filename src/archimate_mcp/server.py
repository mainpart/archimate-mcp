"""ArchiMate MCP server — two tools over an Archi model.

`elements` addresses the model graph, `views` addresses the diagrams. Both take
an `action` and dispatch on it. Nothing here interprets ArchiMate semantics: what
a Serving relationship means, what counts as an integration, where a domain
begins are questions for whoever is asking, not for the server.

Configuration:
  ARCHIMATE_MODEL_PATH  — directory holding the model
  MCP_TRANSPORT         — "stdio" (default), "sse", or "streamable-http"
  MCP_HOST / MCP_PORT   — for non-stdio transports
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from pydantic import Field

from archimate_mcp import graph, serialize
from archimate_mcp.parser import (
    ACCESS_CODES,
    ELEMENT_LAYER,
    VALID_RELATIONSHIP_TYPES,
    ArchiMateModel,
    Element,
    ModelChanged,
    OperationError,
    Relationship,
    View,
)
from archimate_mcp.serialize import (
    Fields,
    NodeRecord,
    RefError,
    RefIndex,
    build_out,
    envelope,
    error,
    paginate,
    project_element,
    rel_short,
    summarize,
    truncation_hint,
)

log = logging.getLogger("archimate_mcp")
log.setLevel(os.environ.get("ARCHIMATE_LOG_LEVEL", "WARNING").upper())
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"))
    log.addHandler(_handler)


# ---------------------------------------------------------------------------
# Model loading
# ---------------------------------------------------------------------------


def detect_and_load(directory: str) -> ArchiMateModel:
    path = Path(directory)
    if not path.exists():
        raise FileNotFoundError(f"Directory does not exist: {directory}")

    grafico_root = path / "model"
    if (grafico_root / "folder.xml").exists():
        from archimate_mcp.parser_grafico import GraficoModel
        log.info("Detected GRAFICO format at %s", grafico_root)
        return GraficoModel(str(grafico_root))

    archimate_files = [f for f in path.glob("*.archimate") if not f.name.endswith(".bak")]
    if archimate_files:
        from archimate_mcp.parser_single import SingleFileModel
        log.info("Detected single-file format: %s", archimate_files[0])
        return SingleFileModel(str(archimate_files[0]))

    raise ValueError(f"No ArchiMate model found in {directory}")


model_path = os.environ.get("ARCHIMATE_MODEL_PATH", "")
model: ArchiMateModel | None = None

if model_path:
    try:
        model = detect_and_load(model_path)
        log.info("Model loaded: %d elements, %d relationships, %d views",
                 len(model.elements), len(model.relationships), len(model.views))
    except Exception as e:  # noqa: BLE001 — startup failure is reported per call
        log.error("Failed to load model: %s", e)
else:
    log.warning("ARCHIMATE_MODEL_PATH not set")


_ELEMENT_TYPES_DOC = ", ".join(sorted(ELEMENT_LAYER))
_REL_TYPES_DOC = ", ".join(sorted(rel_short(t) for t in VALID_RELATIONSHIP_TYPES))

mcp = FastMCP(
    "archimate",
    instructions=(
        "ArchiMate model tools. Two tools, each dispatching on `action`: "
        "`elements` for the model graph (search, get, path, and writes), "
        "`views` for diagrams (list, get, create, edit, delete). "
        "Elements are addressed by `ref` — a plain name where that is unique, "
        "`name#Type` or `name#Type#id8` where it is not. Whatever a response "
        "puts in a ref is accepted back as one. Responses are paginated by size: "
        "when `has_more` is true, repeat the call with the returned `offset`."
    ),
)


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class Ready:
    """A loaded, up-to-date model plus its ref index."""

    def __init__(self, model: ArchiMateModel) -> None:
        self.model = model
        self.reloaded = model.ensure_fresh()
        if getattr(model, "_ref_index", None) is None:
            model._ref_index = RefIndex(model.elements.values())
        self.refs: RefIndex = model._ref_index

    def resolve(self, ref: str) -> Element:
        return self.refs.resolve(ref, self.model.elements)


def _ready() -> Ready:
    if model is None:
        raise RuntimeError(
            "Model not loaded. Set ARCHIMATE_MODEL_PATH to the directory holding the model.")
    return Ready(model)


def _stamp(ctx: Ready, payload: dict) -> dict:
    payload["model_version"] = ctx.model.model_version
    if ctx.reloaded:
        # A page fetched before this reload was computed against different data.
        payload["model_changed"] = True
        payload.setdefault("hint", "The model changed on disk and was re-read; "
                                   "offsets from an earlier page may have shifted.")
    # Damage found while parsing is reported once, on the first answer after a
    # load, rather than repeated on every call or swallowed entirely.
    warnings = ctx.model.take_warnings()
    if warnings:
        payload["model_warnings"] = warnings
    return payload


# ---------------------------------------------------------------------------
# Shared response building
# ---------------------------------------------------------------------------


def _check_fields(fields: Fields, allow_visual: bool) -> dict | None:
    if fields.unknown:
        return {"code": "bad_request", "message": "Unrecognised field names",
                "hint": fields.unknown_hint()}
    if not allow_visual and (fields.names & serialize.VISUAL_FIELDS):
        bad = ", ".join(sorted(fields.names & serialize.VISUAL_FIELDS))
        return {"code": "bad_request",
                "message": f"Layout fields only exist inside a view: {bad}",
                "hint": "Use views(action='get') for position, size, colours and labels"}
    return None


def _element_records(ctx: Ready, elements: dict[str, Element],
                     edges: dict[str, Relationship], fields: Fields,
                     always_record: bool = False,
                     visual_of: dict[str, dict] | None = None,
                     bendpoints_of: dict[str, dict] | None = None) -> list[NodeRecord]:
    """Turn a set of elements and edges into node records in the unified shape."""
    model, refs = ctx.model, ctx.refs

    out_edges: dict[str, list[tuple[Relationship, Element]]] = {}
    for rel in edges.values():
        target = model.elements.get(rel.target_id)
        if target is None:
            continue
        out_edges.setdefault(rel.source_id, []).append((rel, target))

    wants_views = "views" in fields
    wants_folder = "folder" in fields

    records: list[NodeRecord] = []
    for element_id, element in elements.items():
        ref = refs.ref(element)
        body = project_element(
            element, fields, ref,
            folder=element.folder_path if wants_folder else None,
            views=[v.name for v in model.views_of_element(element_id)] if wants_views else None,
        )
        if visual_of and element_id in visual_of:
            body.update(visual_of[element_id])

        mine = out_edges.get(element_id, [])
        if mine:
            body["out"] = build_out(mine, refs, fields, bendpoints_of)

        has_extras = len(body) > 1
        if not always_record and not mine and not has_extras:
            continue  # a pure target lives as a name inside someone's `out`
        records.append(NodeRecord(element.type, ref, element_id, body, len(mine)))
    return records


def _page(ctx: Ready, action: str, records: list[NodeRecord], offset: int,
          edge_counts: dict[str, int] | None,
          filters_used: bool, key: str = "nodes",
          node_counts: dict[str, int] | None = None, **extra: Any) -> dict:
    if node_counts is None:
        node_counts = {}
        for record in records:
            node_counts[record.type] = node_counts.get(record.type, 0) + 1
    summary = summarize(node_counts, edge_counts)
    nodes, taken, has_more, truncated = paginate(records, offset, serialize.TOKEN_BUDGET)
    payload = envelope(action, count=taken, total=len(records), offset=offset,
                       has_more=has_more, **extra)
    payload[key] = nodes
    payload["summary"] = summary
    if truncated:
        payload["truncated"] = True
        payload["hint"] = truncation_hint(offset, taken, filters_used)
    return _stamp(ctx, payload)


# ---------------------------------------------------------------------------
# elements
# ---------------------------------------------------------------------------

ElementAction = Literal["search", "get", "path", "create", "update", "delete",
                        "connect", "disconnect"]


_ELEMENTS_DOC = """Read and edit the ArchiMate model graph.

Actions and the parameters each one uses:

  search — find elements. query, in, type, folder, props, fields, offset
  get    — an element and its neighbourhood. ref, depth, direction, rel_types,
           fields, offset
  path   — how two elements are connected. from, to, max_depth, direction, rel_types
  create — new elements.       ops=[{{name, type, doc?, props?}}]
  update — change elements.    ops=[{{ref, name?, doc?, props?}}]
  delete — remove elements.    ops=[{{ref}}]  (refuses while anything still points at it)
  connect    — new relationships. ops=[{{from, to, type, name?, accessType?}}]
  disconnect — remove one edge.   ops=[{{relation_id}}]

Addressing. `ref` is a plain name when that name is unique in the model,
`name#Type` when it is not, and `name#Type#12ab34cd` when the type does not
separate them either. A full `id-…` is always accepted. When a ref is
ambiguous the error lists the next-tier refs to choose from.

Traversal. `depth` counts hops (default 1, `depth=0` is the element alone).
`direction` is out, in, or both (default both). `rel_types` filters by
relationship, with or without the suffix: "Serving" and "ServingRelationship"
both work. Valid: {rel_types}

Search. `query` is a case-insensitive substring. `in` picks where to look —
any of name, doc, props (default name). `props` filters by property, e.g.
{{"team": "platform"}}; an empty value matches any element carrying that key.
`folder` is a substring of the model folder path.

Response shape. Nodes are grouped by type. Each relationship is written once,
on its source, under `out` as {{relType: {{targetType: [ref, …]}}}}; elements
that are only ever targets appear as names there and get no record of their
own. `summary` always shows the totals. Pages are cut by response size — when
`has_more` is true, call again with the `offset` from the response.

Fields (nothing beyond `name` is returned unless asked for):
  id      full id-…, stable across renames
  type    element type (also the grouping key)
  doc     documentation — present on about a third of elements
  props   all properties, or props.<key> for one (e.g. props.team)
  folder  path in the model's folder tree
  views   names of the diagrams the element is drawn on (walks every view)
Relationship fields carry a `rel.` prefix so that asking for the element's
`doc` never drags the edge's along: rel.id, rel.name (often the protocol),
rel.props, rel.accessType, rel.doc. Ask for any of them and every target in
the response takes the object form `{{"to": ref, …}}` — a list mixing bare
names with objects would make you branch on each item.

Writes. `ops` is a batch applied as one unit: if any operation fails nothing
is written, and every operation is reported individually. `dry_run=true`
validates and reports without touching the file. Element types: {element_types}
""".format(rel_types=_REL_TYPES_DOC, element_types=_ELEMENT_TYPES_DOC)


@mcp.tool(description=_ELEMENTS_DOC)
async def elements(
    action: ElementAction,
    ref: str | None = None,
    query: str | None = None,
    search_in: Annotated[list[str] | None, Field(alias="in")] = None,
    type: str | None = None,
    folder: str | None = None,
    props: dict[str, str] | None = None,
    depth: int = 1,
    direction: Literal["out", "in", "both"] = "both",
    rel_types: list[str] | None = None,
    fields: list[str] | None = None,
    offset: int = 0,
    path_from: Annotated[str | None, Field(alias="from")] = None,
    to: str | None = None,
    max_depth: int = 4,
    ops: list[dict] | None = None,
    dry_run: bool = False,
) -> str:
    """Read and edit the ArchiMate model graph. See the tool description."""
    try:
        ctx = _ready()
    except RuntimeError as e:
        return _json(error(action, "not_configured", str(e)))

    try:
        if action == "search":
            return _json(_elements_search(ctx, query, search_in, type, folder, props,
                                          fields, offset))
        if action == "get":
            return _json(_elements_get(ctx, ref, depth, direction, rel_types,
                                       fields, offset))
        if action == "path":
            return _json(_elements_path(ctx, path_from, to, max_depth, direction, rel_types))
        return _json(_elements_write(ctx, action, ops or [], dry_run))
    except RefError as e:
        return _json({"action": action, **e.payload()})
    except ModelChanged as e:
        return _json(error(action, "model_changed", str(e), written=False))
    except OperationError as e:
        return _json(error(action, e.code, e.message, e.hint))


def _elements_search(ctx: Ready, query: str | None, where: list[str] | None,
                     type_: str | None, folder: str | None, props: dict[str, str] | None,
                     fields_arg: list[str] | None, offset: int) -> dict:
    fields = Fields(fields_arg)
    problem = _check_fields(fields, allow_visual=False)
    if problem:
        return error("search", problem["code"], problem["message"], problem["hint"])

    where = [w.lower() for w in (where or ["name"])]
    unknown = [w for w in where if w not in ("name", "doc", "props")]
    if unknown:
        return error("search", "bad_request", f"Unknown search scope: {', '.join(unknown)}",
                     "Valid values for `in`: name, doc, props")
    if type_ and type_ not in ELEMENT_LAYER:
        return error("search", "bad_request", f"Unknown element type: {type_}",
                     f"Valid: {_ELEMENT_TYPES_DOC}")

    needle = (query or "").lower()
    candidates = (ctx.model.elements_by_type.get(type_, []) if type_
                  else ctx.model.elements.values())

    matched: list[Element] = []
    for element in candidates:
        if folder and folder.lower() not in element.folder_path.lower():
            continue
        if props and not _props_match(element, props):
            continue
        if needle and not _text_match(element, needle, where):
            continue
        matched.append(element)

    # Filtering by a property and then hiding it would be unhelpful; echo the keys
    # that were filtered on even when `fields` did not ask for them.
    if props:
        for key in props:
            if key not in fields.prop_keys and "props" not in fields:
                fields.prop_keys.append(key)

    records = [
        NodeRecord(el.type, ctx.refs.ref(el), el.id,
                   project_element(el, fields, ctx.refs.ref(el),
                                   folder=el.folder_path if "folder" in fields else None,
                                   views=[v.name for v in ctx.model.views_of_element(el.id)]
                                   if "views" in fields else None),
                   0)
        for el in matched
    ]

    page = _page(ctx, "search", records, offset, None,
                 filters_used=bool(type_ or folder or props), key="items")
    if "summary" in page and "nodes" in page["summary"]:
        page["summary"] = {"types": page["summary"]["nodes"]}
    if not matched and query:
        page["hint"] = ("Nothing matched. Widen with in=['name','doc','props'], "
                        "drop the type filter, or try a shorter query.")
    return page


def _props_match(element: Element, wanted: dict[str, str]) -> bool:
    for key, value in wanted.items():
        actual = element.properties.get(key)
        if actual is None:
            return False
        if value and value.lower() not in actual.lower():
            return False
    return True


def _text_match(element: Element, needle: str, where: list[str]) -> bool:
    if "name" in where and needle in element.name.lower():
        return True
    if "doc" in where and element.documentation and needle in element.documentation.lower():
        return True
    if "props" in where and any(
            needle in key.lower() or needle in (value or "").lower()
            for key, value in element.properties.items()):
        return True
    return False


def _elements_get(ctx: Ready, ref: str | None, depth: int, direction: str,
                  rel_types: list[str] | None, fields_arg: list[str] | None,
                  offset: int) -> dict:
    if not ref:
        return error("get", "bad_request", "get needs a ref",
                     "Pass ref='<name>' — find one with action='search'")
    fields = Fields(fields_arg)
    problem = _check_fields(fields, allow_visual=False)
    if problem:
        return error("get", problem["code"], problem["message"], problem["hint"])

    focus = ctx.resolve(ref)
    hood = graph.traverse(ctx.model, focus, depth=depth, direction=direction,
                          rel_types=rel_types)
    records = _element_records(ctx, hood.elements, hood.edges, fields,
                               always_record=(depth <= 0))
    return _page(ctx, "get", records, offset, hood.edge_counts(),
                 filters_used=bool(rel_types), node_counts=_count_types(hood.elements.values()),
                 focus=ctx.refs.ref(focus))


def _count_types(elements) -> dict[str, int]:
    counts: dict[str, int] = {}
    for element in elements:
        counts[element.type] = counts.get(element.type, 0) + 1
    return counts


def _elements_path(ctx: Ready, source_ref: str | None, target_ref: str | None,
                   max_depth: int, direction: str, rel_types: list[str] | None) -> dict:
    if not source_ref or not target_ref:
        return error("path", "bad_request", "path needs both `from` and `to`")

    source = ctx.resolve(source_ref)
    target = ctx.resolve(target_ref)
    routes = graph.find_paths(ctx.model, source, target, max_depth=max_depth,
                              direction=direction, rel_types=rel_types)
    if not routes:
        return _stamp(ctx, envelope("path", count=0, total=0, paths=[],
                                    hint=(f"No route within {max_depth} hops. Raise max_depth, "
                                          f"widen direction, or drop rel_types.")))

    # A path is a sequence, so it is written as ordered triples rather than
    # adjacency — grouping by source would lose the order that is the answer.
    payload = [{"hops": len(route),
                "edges": [[ctx.refs.ref_by_id(rel.source_id), rel_short(rel.type),
                           ctx.refs.ref_by_id(rel.target_id)] for rel in route]}
               for route in routes]
    return _stamp(ctx, envelope("path", count=len(payload), total=len(payload),
                                paths=payload,
                                summary={"shortest": min(p["hops"] for p in payload)}))


# --- writes ---


def _elements_write(ctx: Ready, action: str, ops: list[dict], dry_run: bool) -> dict:
    if not ops:
        return error(action, "bad_request", f"{action} needs ops=[…]",
                     _WRITE_SHAPES.get(action))

    model = ctx.model
    handlers = {"create": _op_create, "update": _op_update, "delete": _op_delete,
                "connect": _op_connect, "disconnect": _op_disconnect}
    handler = handlers[action]

    results: list[dict] = []
    ok_count = 0
    # Refs are resolved against the state before the batch, so an element created
    # at step 3 cannot capture a ref written at step 7.
    for index, op in enumerate(ops):
        try:
            results.append({"op": index, "ok": True, **handler(ctx, op)})
            ok_count += 1
        except RefError as e:
            results.append({"op": index, "ok": False, "error": e.code,
                            "message": e.message, **({"hint": e.hint} if e.hint else {})})
        except OperationError as e:
            results.append({"op": index, "ok": False, "error": e.code,
                            "message": e.message, **({"hint": e.hint} if e.hint else {})})
        except Exception as e:  # noqa: BLE001
            results.append({"op": index, "ok": False, "error": "operation_failed",
                            "message": str(e)})

    failures = len(ops) - ok_count
    if failures or dry_run:
        # Re-reading from disk is how the batch is rolled back: the file is the
        # only state that survives, so nothing half-applied can leak out.
        model.reload()
        payload = envelope(action, count=ok_count, total=len(ops))
        payload["ok"] = failures == 0
        payload["items"] = results
        payload["written"] = False
        payload["hint"] = (f"Nothing written — {failures} of {len(ops)} operations failed. "
                           f"Fix and retry." if failures
                           else f"dry_run: {ok_count} operation(s) would apply. "
                                f"Re-run with dry_run=false to write.")
        return _stamp(ctx, payload)

    model.flush()
    payload = envelope(action, count=ok_count, total=len(ops))
    payload["items"] = results
    payload["written"] = True
    return _stamp(ctx, payload)


_WRITE_SHAPES = {
    "create": "ops=[{'name': 'ms-new', 'type': 'ApplicationComponent', 'props': {'team': 'dc'}}]",
    "update": "ops=[{'ref': 'ms-new', 'props': {'status': 'production'}}]",
    "delete": "ops=[{'ref': 'ms-new'}]",
    "connect": "ops=[{'from': 'ms-a', 'to': 'ms-b', 'type': 'Serving'}]",
    "disconnect": "ops=[{'relation_id': 'id-…'}]",
}


def _op_create(ctx: Ready, op: dict) -> dict:
    name, type_ = op.get("name"), op.get("type")
    if not name or not type_:
        raise OperationError("bad_request", "create needs name and type", _WRITE_SHAPES["create"])
    element = ctx.model.add_model_element(name, type_, op.get("doc"), op.get("props"))
    return {"created": element.name, "id": element.id, "type": element.type}


def _op_update(ctx: Ready, op: dict) -> dict:
    element = ctx.resolve(op.get("ref", ""))
    if not any(k in op for k in ("name", "doc", "props")):
        raise OperationError("bad_request", "update needs at least one of name, doc, props",
                             _WRITE_SHAPES["update"])
    ctx.model.update_model_element(element, op.get("name"), op.get("doc"), op.get("props"))
    return {"updated": element.name, "id": element.id}


def _op_delete(ctx: Ready, op: dict) -> dict:
    element = ctx.resolve(op.get("ref", ""))
    attached = (len(ctx.model.rels_by_source.get(element.id, []))
                + len(ctx.model.rels_by_target.get(element.id, [])))
    drawn = len(ctx.model.views_of_element(element.id))
    if attached or drawn:
        # Deleting anyway would leave dangling references in a repository the
        # whole team shares; say what is in the way instead of cascading silently.
        raise OperationError(
            "conflict",
            f"'{element.name}' still has {attached} relationship(s) and appears on {drawn} view(s)",
            "Remove them first: disconnect the relationships, "
            "then views(action='edit', ops=[{'op':'remove','target':'element',…}])")
    ctx.model.delete_model_element(element)
    return {"deleted": element.name, "id": element.id}


def _op_connect(ctx: Ready, op: dict) -> dict:
    source = ctx.resolve(op.get("from", ""))
    target = ctx.resolve(op.get("to", ""))
    rel_type = op.get("type", "")
    if not rel_type:
        raise OperationError("bad_request", "connect needs a type", _WRITE_SHAPES["connect"])
    full_type = rel_type if rel_type.endswith("Relationship") else f"{rel_type}Relationship"
    if full_type not in VALID_RELATIONSHIP_TYPES:
        raise OperationError("bad_request", f"Invalid relationship type: {rel_type}",
                             f"Valid: {_REL_TYPES_DOC}")
    access = op.get("accessType")
    if access and access not in ACCESS_CODES:
        raise OperationError("bad_request", f"Unknown accessType: {access}",
                             f"Valid: {', '.join(ACCESS_CODES)}")

    rel = ctx.model.add_model_relationship(full_type, source.id, target.id,
                                           op.get("name"), access)
    return {"id": rel.id,
            "edge": [ctx.refs.ref(source), rel_short(rel.type), ctx.refs.ref(target)]}


def _op_disconnect(ctx: Ready, op: dict) -> dict:
    rel_id = op.get("relation_id") or op.get("id") or ""
    rel = ctx.model.relationships.get(rel_id)
    if rel is None:
        raise OperationError("not_found", f"No relationship {rel_id}",
                             "Get the id with elements(action='get', fields=['id'])")
    source = ctx.model.elements.get(rel.source_id)
    target = ctx.model.elements.get(rel.target_id)
    ctx.model.delete_model_relationship(rel)
    return {"disconnected": rel.id,
            "edge": [ctx.refs.ref(source) if source else rel.source_id,
                     rel_short(rel.type),
                     ctx.refs.ref(target) if target else rel.target_id]}


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------

ViewAction = Literal["list", "get", "create", "edit", "delete"]


_VIEWS_DOC = """Read and edit the diagrams in the ArchiMate model.

  list   — the diagrams, with their sizes. folder, offset
  get    — one diagram's contents and layout. ref, fields, offset
  create — a new empty diagram. name, folder
  edit   — change a diagram. ref, ops
  delete — remove a diagram. ref

A view is addressed by `ref`: its name where unique, otherwise its `id-…`.

get returns the same node shape as `elements`, plus whatever layout you ask
for. Relationships drawn on the diagram appear once under their source's
`out`. `groups` lists the visual groups with their members, `notes` the sticky
notes and what they point at, `references` links to other diagrams.

Layout is opt-in — it is about a third of a diagram's bytes, and most questions
asked of a view are about what it holds rather than where the boxes sit. Ask
for it by name: x, y, w, h (absolute — nesting is resolved for you), parent
(the element it is drawn inside), fill, line, font, label, or `style` for all
of them at once. `rel.bendpoints` gives the elbow points on connections.
The element fields id, type, doc, props, folder work here too.

edit takes ops applied strictly in order; the first failure stops the batch
and nothing is written:

  {{"op":"add","target":"element","ref":"order-service","x":400,"y":120}}
  {{"op":"add","target":"connection","from":"service-a","to":"service-b","type":"Serving"}}
  {{"op":"add","target":"note","content":"…","linked_to":["service-a"]}}
  {{"op":"add","target":"group","name":"LIS","x":100,"y":100,"w":600,"h":400}}
  {{"op":"set","target":"element","ref":"carrier-adapter","x":560,"y":550,"w":160,"h":280}}
  {{"op":"set","target":"element","ref":"carrier-adapter","fill":"#e8f4ff"}}
  {{"op":"set","target":"connection","id":"id-…","bendpoints":[{{"x":1020,"y":870}}]}}
  {{"op":"remove","target":"element","ref":"…"}}

Coordinates are absolute and optional — a new element defaults to 120×55 at
(10,10). Adding an element also draws any relationships whose other end is
already on the diagram; those are counted separately as `auto_connections`.
Bendpoints are stored as offsets from both endpoint centres, so writing one
absolute point normalizes both — the response says so with `normalized`.
Moving an element does not recompute the bendpoints of its connections; the
response names the ones whose arrows may now look wrong. `dry_run=true`
validates without writing. Relationship types: {rel_types}
""".format(rel_types=_REL_TYPES_DOC)


@mcp.tool(description=_VIEWS_DOC)
async def views(
    action: ViewAction,
    ref: str | None = None,
    name: str | None = None,
    folder: str | None = None,
    fields: list[str] | None = None,
    offset: int = 0,
    ops: list[dict] | None = None,
    dry_run: bool = False,
) -> str:
    """Read and edit the diagrams in the ArchiMate model. See the tool description."""
    try:
        ctx = _ready()
    except RuntimeError as e:
        return _json(error(action, "not_configured", str(e)))

    try:
        if action == "list":
            return _json(_views_list(ctx, folder, offset))
        if action == "get":
            return _json(_views_get(ctx, ref, fields, offset))
        if action == "create":
            return _json(_views_create(ctx, name, folder, ops or [], dry_run))
        if action == "edit":
            return _json(_views_edit(ctx, ref, ops or [], dry_run))
        return _json(_views_delete(ctx, ref, dry_run))
    except RefError as e:
        return _json({"action": action, **e.payload()})
    except ModelChanged as e:
        return _json(error(action, "model_changed", str(e), written=False))
    except OperationError as e:
        return _json(error(action, e.code, e.message, e.hint))


def _resolve_view(ctx: Ready, ref: str | None) -> View:
    if not ref:
        raise OperationError("bad_request", "This action needs a view ref",
                             "Find one with views(action='list')")
    view = ctx.model.views.get(ref)
    if view is not None:
        return view
    matches = [v for v in ctx.model.views.values() if v.name == ref]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        near = [v.name for v in ctx.model.views.values() if ref.lower() in v.name.lower()]
        raise OperationError("not_found", f"No view named '{ref}'",
                             f"Did you mean {', '.join(repr(n) for n in near[:5])}?" if near
                             else "List them with views(action='list')")
    raise OperationError("ambiguous_name", f"'{ref}' matches {len(matches)} views",
                         f"Add id: {', '.join(v.id for v in matches[:5])}")


def _views_list(ctx: Ready, folder: str | None, offset: int) -> dict:
    items = []
    for view in ctx.model.views.values():
        if folder and folder.lower() not in view.folder_path.lower():
            continue
        entry: dict[str, Any] = {"name": view.name, "folder": view.folder_path}
        if view.supported:
            nodes, edges = _view_size(ctx.model, view)
            entry["nodes"] = nodes
            entry["edges"] = edges
        else:
            # Sketch and Canvas boards carry no ArchiMate semantics and are not
            # read, but they are listed so they cannot disappear without a word.
            entry["kind"] = view.kind
            entry["unsupported"] = True
        items.append(entry)

    items.sort(key=lambda i: (i["folder"], i["name"]))
    window = items[offset:]
    return _stamp(ctx, envelope("list", count=len(window), total=len(items), offset=offset,
                                has_more=offset + len(window) < len(items), items=window))


def _view_size(model: ArchiMateModel, view: View) -> tuple[int, int]:
    """Distinct elements and relationships on a view.

    Counted the same way `get` returns them — an element drawn twice is one node,
    a relationship drawn twice is one edge — so the listing predicts the size of
    the answer rather than the size of the XML.
    """
    try:
        xml = model._get_view_xml(view.id)
    except Exception:
        return 0, 0
    node_ids: set[str] = set()
    edge_ids: set[str] = set()
    stack = [xml]
    while stack:
        current = stack.pop()
        for child in current:
            if model._is_conn_tag(child):
                rel_ref = model._get_rel_ref(child)
                if rel_ref:
                    edge_ids.add(rel_ref)
            elif model._is_child_tag(child):
                if model._is_diagram_object(child):
                    elem_ref = model._get_element_ref(child)
                    if elem_ref:
                        node_ids.add(elem_ref)
                stack.append(child)
    return len(node_ids), len(edge_ids)


def _views_get(ctx: Ready, ref: str | None, fields_arg: list[str] | None,
               offset: int) -> dict:
    view = _resolve_view(ctx, ref)
    if not view.supported:
        return error("get", "unsupported_view",
                     f"'{view.name}' is a {view.kind} board, not an ArchiMate diagram",
                     "Sketch and Canvas boards hold no ArchiMate elements; open it in Archi.")

    fields = Fields(fields_arg)
    problem = _check_fields(fields, allow_visual=True)
    if problem:
        return error("get", problem["code"], problem["message"], problem["hint"])

    layout = ctx.model.walk_view(view.id)

    elements_on_view: dict[str, Element] = {}
    visual_of: dict[str, dict] = {}
    # An element drawn twice on one diagram is reported at its first position;
    # iterating the element→diagram map keeps that choice deterministic.
    for element_id, diag_id in layout.diag_of_element.items():
        element = ctx.model.elements.get(element_id)
        if element is None:
            continue
        elements_on_view[element_id] = element
        bounds = layout.bounds_of_diag.get(diag_id, {})
        # Layout is opt-in like everything else: geometry is a third of a view's
        # bytes, and most questions asked of a diagram are about what it holds,
        # not where the boxes sit.
        visual: dict[str, Any] = {k: bounds[k] for k in ("x", "y", "w", "h")
                                  if k in bounds and k in fields}
        parent_element = layout.parent_element_of_diag.get(diag_id) if "parent" in fields else None
        if parent_element:
            parent = ctx.model.elements.get(parent_element)
            if parent is not None:
                visual["parent"] = ctx.refs.ref(parent)
        xml_el = layout.xml_of_diag[diag_id]
        for key in ("fill", "line", "font"):
            if key in fields:
                value = _geometry_style(xml_el).get(key)
                if value:
                    visual[key] = value
        if "label" in fields:
            label = ctx.model._get_label(xml_el)
            if label:
                visual["label"] = label
        visual_of[element_id] = visual

    edges: dict[str, Relationship] = {}
    bendpoints_of: dict[str, dict] = {}
    for conn_id, rel_id in layout.rel_of_conn.items():
        rel = ctx.model.relationships.get(rel_id)
        if rel is None:
            continue
        edges[rel.id] = rel
        if "rel.bendpoints" in fields:
            points = _read_conn_bendpoints(layout, conn_id)
            if points:
                bendpoints_of[rel.id] = {"bendpoints": points}

    records = _element_records(ctx, elements_on_view, edges, fields, always_record=True,
                               visual_of=visual_of, bendpoints_of=bendpoints_of)

    extras: dict[str, Any] = {"view": {"name": view.name, "folder": view.folder_path}}
    if layout.groups:
        extras["groups"] = [{"name": g["name"], **({"members": g["members"]} if g["members"] else {}),
                             **{k: g["bounds"][k] for k in ("x", "y", "w", "h")
                                if k in g["bounds"] and k in fields}}
                            for g in layout.groups]
    notes = _view_notes(ctx, layout)
    if notes:
        extras["notes"] = notes
    if layout.references:
        extras["references"] = [{"name": r["name"], "view_id": r["view_id"]}
                                for r in layout.references if r.get("name")]

    edge_counts: dict[str, int] = {}
    for rel in edges.values():
        short = rel_short(rel.type)
        edge_counts[short] = edge_counts.get(short, 0) + 1

    return _page(ctx, "get", records, offset, edge_counts,
                 filters_used=bool(fields_arg), **extras)


def _geometry_style(xml_el) -> dict[str, str]:
    from archimate_mcp import geometry
    return geometry.read_style(xml_el)


def _read_conn_bendpoints(layout, conn_id: str) -> list[dict]:
    from archimate_mcp import geometry
    conn = layout.connections.get(conn_id)
    if conn is None:
        return []
    source_centre, target_centre = layout.connection_centres(conn_id)
    return geometry.read_bendpoints(conn, source_centre, target_centre)


def _view_notes(ctx: Ready, layout) -> list[dict]:
    notes = []
    for note in layout.notes:
        entry: dict[str, Any] = {"id": note["id"], "content": note["content"]}
        links = []
        for note_id, conn in layout.note_links:
            if note_id != note["id"]:
                continue
            target_diag = conn.get("target", "")
            element_id = layout.element_of_diag.get(target_diag)
            if element_id and element_id in ctx.model.elements:
                links.append(ctx.refs.ref(ctx.model.elements[element_id]))
        if links:
            entry["links"] = links
        notes.append(entry)
    return notes


def _views_create(ctx: Ready, name: str | None, folder: str | None,
                  ops: list[dict], dry_run: bool) -> dict:
    if not name:
        return error("create", "bad_request", "create needs a name",
                     "views(action='create', name='landscape_x', folder='Views/landscapes')")
    view = ctx.model.create_view_in_model(name, folder)
    result = _apply_view_ops(ctx, view, ops) if ops else {"items": [], "failed_at": None,
                                                          "auto_connections": 0}
    return _finish_view_write(ctx, "create", view, result, dry_run,
                              created=True, total=len(ops))


def _views_edit(ctx: Ready, ref: str | None, ops: list[dict], dry_run: bool) -> dict:
    view = _resolve_view(ctx, ref)
    if not view.supported:
        return error("edit", "unsupported_view",
                     f"'{view.name}' is a {view.kind} board, not an ArchiMate diagram")
    if not ops:
        return error("edit", "bad_request", "edit needs ops=[…]",
                     "e.g. ops=[{'op':'add','target':'element','ref':'order-service'}]")
    result = _apply_view_ops(ctx, view, ops)
    return _finish_view_write(ctx, "edit", view, result, dry_run, total=len(ops))


def _views_delete(ctx: Ready, ref: str | None, dry_run: bool) -> dict:
    view = _resolve_view(ctx, ref)
    if dry_run:
        return _stamp(ctx, envelope("delete", count=1, total=1, written=False,
                                    view={"name": view.name, "folder": view.folder_path},
                                    hint="dry_run: the view would be deleted."))
    ctx.model.delete_view_from_model(view)
    ctx.model.flush()
    return _stamp(ctx, envelope("delete", count=1, total=1, written=True,
                                view={"name": view.name, "folder": view.folder_path}))


def _apply_view_ops(ctx: Ready, view: View, ops: list[dict]) -> dict:
    """Translate refs to ids before anything is applied, then run the batch."""
    prepared: list[dict] = []
    for index, op in enumerate(ops):
        resolved = dict(op)
        target = op.get("target", "")
        try:
            if target == "element" and op.get("ref"):
                resolved["element_id"] = ctx.resolve(op["ref"]).id
            if op.get("parent"):
                resolved["parent_id"] = ctx.resolve(op["parent"]).id
            if target == "connection" and op.get("op") == "add":
                resolved["source_id"] = ctx.resolve(op.get("from", "")).id
                resolved["target_id"] = ctx.resolve(op.get("to", "")).id
                resolved["rel_type"] = op.get("type", "")
            if target == "note":
                resolved["linked_to"] = [ctx.resolve(r).id for r in op.get("linked_to", [])]
        except RefError as e:
            # Refs are checked before anything is applied, so a bad ref means no
            # operation ran at all — a different situation from failing midway.
            return {"items": [{"op": index, "ok": False, "error": e.code,
                               "message": e.message,
                               **({"hint": e.hint} if e.hint else {})}],
                    "failed_at": index, "auto_connections": 0, "phase": "resolve"}
        prepared.append(resolved)
    return ctx.model.apply_view_operations(view.id, prepared)


def _finish_view_write(ctx: Ready, action: str, view: View, result: dict,
                       dry_run: bool, created: bool = False, total: int = 0) -> dict:
    items = result["items"]
    failed = result["failed_at"] is not None
    ok_count = sum(1 for i in items if i.get("ok"))

    if failed or dry_run:
        ctx.model.reload()
        payload = envelope(action, count=ok_count, total=total or len(items))
        payload["ok"] = not failed
        payload["view"] = {"name": view.name, "folder": view.folder_path}
        payload["items"] = items
        payload["written"] = False
        if not failed:
            payload["hint"] = (f"dry_run: {ok_count} operation(s) would apply. "
                               f"Re-run with dry_run=false.")
        elif result.get("phase") == "resolve":
            payload["hint"] = (f"Nothing ran — operation {result['failed_at']} names an element "
                               f"that could not be resolved. Refs are checked before the batch "
                               f"starts, so no operation was applied.")
        else:
            payload["hint"] = (f"Nothing written — operation {result['failed_at']} failed. "
                               f"Operations run in order, so later ones were not attempted.")
        return _stamp(ctx, payload)

    ctx.model.flush()
    payload = envelope(action, count=ok_count, total=total or len(items))
    payload["view"] = {"name": view.name, "folder": view.folder_path, "id": view.id}
    payload["items"] = items
    if result["auto_connections"]:
        payload["auto_connections"] = result["auto_connections"]
    if created:
        payload["created"] = True
    payload["written"] = True
    return _stamp(ctx, payload)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    kwargs: dict = {}
    if transport in ("sse", "streamable-http"):
        kwargs["host"] = os.environ.get("MCP_HOST", "0.0.0.0")
        kwargs["port"] = int(os.environ.get("MCP_PORT", "8000"))
    mcp.run(transport=transport, **kwargs)


if __name__ == "__main__":
    main()
