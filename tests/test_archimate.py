"""The checks the rewrite was specified against.

Each test names the property it protects rather than the function it calls, so a
failure says what broke for a caller, not which line moved.

Everything runs against `tests/models`, built by `tests/fixtures/build_models.py`.
The format-level checks — round-trip, flush, parse — also run against a model of
your own via ARCHIMATE_TEST_SINGLE / ARCHIMATE_TEST_GRAFICO; the rest name
elements only the fixture has and skip when it is substituted.
"""

from __future__ import annotations

import json

import pytest
from lxml import etree

from archimate_mcp import serialize
from archimate_mcp.xmlio import (
    StructuralMismatch,
    archi_bytes,
    render,
    render_grafico,
    verify_structure,
)
from tests.conftest import (
    REAL_GRAFICO,
    REAL_SINGLE,
    needs_both_fixtures,
    needs_fixture,
    needs_grafico,
    needs_single,
)

MAIN = "landscape_orders"
NODES_ON_MAIN = 15
EDGES_ON_MAIN = 13


# ---------------------------------------------------------------------------
# 1. Round-trip writes leave the file byte-identical
# ---------------------------------------------------------------------------


@needs_single
def test_single_file_round_trip_is_byte_identical():
    path = REAL_SINGLE / "model.archimate"
    original = path.read_bytes()
    root = etree.parse(str(path)).getroot()
    assert render(root) == original


@needs_grafico
def test_grafico_round_trip_is_byte_identical():
    files = sorted((REAL_GRAFICO / "model").rglob("*.xml"))
    assert files, "no GRAFICO files found"
    for file_path in files:
        root = etree.parse(str(file_path)).getroot()
        assert render_grafico(root) == file_path.read_bytes(), f"differs: {file_path}"


@needs_single
def test_flush_without_changes_writes_the_same_bytes(fresh_single):
    from archimate_mcp.parser_single import SingleFileModel

    path = fresh_single / "model.archimate"
    before = path.read_bytes()
    SingleFileModel(str(path)).flush()
    assert path.read_bytes() == before


@needs_fixture
def test_the_fixture_carries_the_escaping_cases():
    """Round-trip means nothing if the file has no awkward content in it."""
    raw = (REAL_SINGLE / "model.archimate").read_bytes()
    assert b"&#xD;" in raw, "no CRLF in any documentation"
    assert b"&quot;" in raw, "no quote inside a text node"
    assert b"a `>` in" in raw, "no literal > inside a text node"


# ---------------------------------------------------------------------------
# 2. The structural guard refuses rather than corrupts
# ---------------------------------------------------------------------------


def test_guard_refuses_when_escaping_would_alter_a_comment():
    # `>` and a quote in one comment is the case the escaping rules cannot handle:
    # the text-node rule reads past `-->` and escapes the quote inside the comment.
    source = (b'<?xml version="1.0" encoding="UTF-8"?>\n<a>\n'
              b'  <!-- if a > b then say "stop" -->\n  <b/>\n</a>\n')
    root = etree.fromstring(source)
    raw = etree.tostring(root.getroottree(), xml_declaration=True,
                         encoding="UTF-8", pretty_print=True)
    rendered = archi_bytes(raw)

    assert b'&quot;stop&quot;' in rendered, "precondition: the escaping does alter the comment"
    with pytest.raises(StructuralMismatch):
        verify_structure(rendered, root)


def test_guard_accepts_ordinary_content():
    source = (b'<?xml version="1.0" encoding="UTF-8"?>\n<a>\n'
              b'  <!-- plain comment -->\n  <b name="x">text &gt; more</b>\n</a>\n')
    root = etree.fromstring(source)
    verify_structure(render(root), root)


# ---------------------------------------------------------------------------
# 3. Geometry survives a read/write round-trip
# ---------------------------------------------------------------------------


@needs_fixture
def test_writing_back_read_coordinates_changes_nothing(call):
    view = call("views", action="get", ref=MAIN, fields=["style"])
    assert view["ok"], view

    ops = []
    for nodes in view["nodes"].values():
        for node in nodes:
            ops.append({"op": "set", "target": "element", "ref": node["name"],
                        "x": node["x"], "y": node["y"], "w": node["w"], "h": node["h"]})
    assert ops

    before = call.model_path.read_bytes()
    result = call("views", action="edit", ref=MAIN, ops=ops)
    assert result["ok"], result
    assert result["written"] is True
    assert call.model_path.read_bytes() == before, "rewriting the same geometry changed the file"


@needs_fixture
def test_untouched_bendpoints_keep_their_bytes(call):
    before = call.model_path.read_bytes()
    result = call("views", action="edit", ref=MAIN,
                  ops=[{"op": "set", "target": "element", "ref": "payment-service",
                        "fill": "#e8f4ff"}])
    assert result["ok"], result
    after = call.model_path.read_bytes()
    assert after != before
    assert after.count(b"<bendpoint ") == before.count(b"<bendpoint ")


@needs_fixture
def test_bendpoints_report_both_derivations_when_they_disagree(model):
    """A bendpoint is two offsets, and they need not resolve to one point."""
    from archimate_mcp import geometry

    total = diverging = 0
    for view in model.views.values():
        layout = model.walk_view(view.id)
        for conn_id in layout.connections:
            source_centre, target_centre = layout.connection_centres(conn_id)
            for point in geometry.read_bendpoints(layout.connections[conn_id],
                                                  source_centre, target_centre):
                total += 1
                if "endX" in point:
                    diverging += 1
    assert total > 1, "expected bendpoints in the model"
    assert diverging > 0, "expected some bendpoints whose two derivations disagree"
    assert total - diverging > 0, "expected some that agree, reported as one point"


# ---------------------------------------------------------------------------
# 4. Edges are written once, at their source
# ---------------------------------------------------------------------------


@needs_fixture
def test_view_edges_are_not_duplicated(call):
    listing = call("views", action="list", folder="landscapes")
    entry = next(i for i in listing["items"] if i["name"] == MAIN)

    nodes, edges = _drain_view(call, MAIN)
    assert len(nodes) == entry["nodes"] == NODES_ON_MAIN
    assert len(edges) == entry["edges"] == EDGES_ON_MAIN, \
        "each edge must appear once, under its source"


def _drain_view(call, view: str, **kwargs) -> tuple[dict, set]:
    """Page through a view, collecting nodes and edges across every page."""
    nodes: dict[str, dict] = {}
    edges: set[tuple] = set()
    offset = 0
    for _ in range(100):
        page = call("views", action="get", ref=view, offset=offset, **kwargs)
        assert page["ok"], page
        for group in page.get("nodes", {}).values():
            for node in group:
                assert node["name"] not in nodes, f"node repeated across pages: {node['name']}"
                nodes[node["name"]] = node
                for rel_type, by_target_type in node.get("out", {}).items():
                    for targets in by_target_type.values():
                        for target in targets:
                            name = target if isinstance(target, str) else target["to"]
                            edges.add((node["name"], rel_type, name))
        offset = page["offset"] + page["count"]
        if not page["has_more"]:
            return nodes, edges
    raise AssertionError("pagination did not terminate")


# ---------------------------------------------------------------------------
# 5. Repeated triples stay individually addressable
# ---------------------------------------------------------------------------


@needs_fixture
def test_repeated_triples_are_addressable_by_relation_id(call):
    model = call.model
    counts: dict[tuple, list[str]] = {}
    for rel in model.relationships.values():
        counts.setdefault((rel.source_id, rel.type, rel.target_id), []).append(rel.id)
    repeated = {k: v for k, v in counts.items() if len(v) > 1}
    assert repeated, "expected the model to contain repeated triples"

    (source_id, rel_type, target_id), rel_ids = max(repeated.items(), key=lambda kv: len(kv[1]))
    before = len(rel_ids)

    result = call("elements", action="disconnect", ops=[{"relation_id": rel_ids[0]}])
    assert result["ok"], result
    assert result["written"] is True

    survivors = [r for r in call.model.relationships.values()
                 if (r.source_id, r.type, r.target_id) == (source_id, rel_type, target_id)]
    assert len(survivors) == before - 1, "disconnect removed more than the one edge named"


@needs_fixture
def test_repeated_triples_are_shown_as_objects_with_ids(call):
    result = call("elements", action="get", ref="storefront",
                  rel_types=["Serving"], direction="out", fields=["rel.id"])
    assert result["ok"], result
    targets = [t for group in result["nodes"].values() for node in group
               for by_type in node.get("out", {}).values()
               for items in by_type.values() for t in items]
    assert targets, result
    assert all(isinstance(t, dict) and "id" in t for t in targets)


# ---------------------------------------------------------------------------
# 6-7. Refs are closed, and ambiguity escalates
# ---------------------------------------------------------------------------


@needs_fixture
def test_every_ref_the_server_hands_out_resolves_back(model):
    from archimate_mcp.serialize import RefIndex

    refs = RefIndex(model.elements.values())
    tiers = {1: 0, 2: 0, 3: 0}
    for element in model.elements.values():
        ref = refs.ref(element)
        assert refs.resolve(ref, model.elements) is element, f"ref did not round-trip: {ref}"
        tiers[ref.count("#") + 1] += 1

    assert sum(tiers.values()) == len(model.elements) == 31
    # Unique name / name+type / name+type+id8. The two unnamed elements skip
    # straight to the third tier, alongside the four namesake interfaces.
    assert tiers == {1: 22, 2: 3, 3: 6}


@needs_single
def test_full_ids_are_accepted_as_refs(model):
    from archimate_mcp.serialize import RefIndex

    refs = RefIndex(model.elements.values())
    element = next(iter(model.elements.values()))
    assert refs.resolve(element.id, model.elements) is element


@needs_fixture
def test_ambiguous_name_points_at_the_next_tier(call):
    by_name = call("elements", action="get", ref="Ordering")
    assert by_name["ok"] is False
    assert by_name["error"] == "ambiguous_name"
    assert "matches 3 elements" in by_name["message"]
    assert "Add type:" in by_name["hint"]
    assert "Ordering#BusinessService" in by_name["hint"]

    by_type = call("elements", action="get", ref="REST#ApplicationInterface")
    assert by_type["error"] == "ambiguous_name"
    assert "matches 4 elements" in by_type["message"]
    assert "Add id:" in by_type["hint"]
    assert "REST#ApplicationInterface#" in by_type["hint"]


@needs_fixture
def test_unknown_name_suggests_a_near_miss(call):
    result = call("elements", action="get", ref="order-servicex")
    assert result["error"] == "not_found"
    assert "order-service" in result["hint"]


# ---------------------------------------------------------------------------
# 8. Batch semantics
# ---------------------------------------------------------------------------


@needs_fixture
def test_geometry_in_a_batch_is_read_after_earlier_moves(call):
    """Move a box, then bend one of its connections — the bend uses the new position."""
    view = call("views", action="get", ref=MAIN, fields=["style", "rel.id"])
    node = next(n for group in view["nodes"].values() for n in group if n.get("out"))
    rel_id = next(t["id"] for by_type in node["out"].values()
                  for items in by_type.values() for t in items)

    new_x, new_y = node["x"] + 400, node["y"] + 400
    result = call("views", action="edit", ref=MAIN, ops=[
        {"op": "set", "target": "element", "ref": node["name"], "x": new_x, "y": new_y},
        {"op": "set", "target": "connection", "id": rel_id,
         "bendpoints": [{"x": new_x + 20, "y": new_y + 20}]},
    ])
    assert result["ok"], result
    assert result["items"][0]["moved"] is True
    assert result["items"][1]["normalized"] is True

    after = call("views", action="get", ref=MAIN,
                 fields=["style", "rel.bendpoints", "rel.id"])
    moved = next(n for group in after["nodes"].values()
                 for n in group if n["name"] == node["name"])
    assert (moved["x"], moved["y"]) == (new_x, new_y)

    bend = next(t for by_type in moved.get("out", {}).values() for items in by_type.values()
                for t in items if t.get("id") == rel_id)
    assert bend["bendpoints"] == [{"x": new_x + 20, "y": new_y + 20}], \
        "the bendpoint must land where it was asked for, relative to the new position"


@needs_fixture
def test_a_namesake_created_mid_batch_does_not_capture_a_later_ref(call):
    """Refs are resolved against the state before the batch."""
    original = call("elements", action="get", ref="order-service", depth=0, fields=["id"])
    original_id = original["nodes"]["ApplicationComponent"][0]["id"]

    result = call("elements", action="create",
                  ops=[{"name": "order-service", "type": "ApplicationService"}])
    assert result["ok"], result

    # The name is now shared, so the bare name must report the ambiguity rather
    # than silently picking one of the two.
    after = call("elements", action="get", ref="order-service#ApplicationComponent",
                 depth=0, fields=["id"])
    assert after["ok"], after
    assert after["nodes"]["ApplicationComponent"][0]["id"] == original_id

    bare = call("elements", action="get", ref="order-service", depth=0)
    assert bare["error"] == "ambiguous_name"


# ---------------------------------------------------------------------------
# 9. Budget and pagination
# ---------------------------------------------------------------------------


@needs_fixture
@pytest.mark.parametrize("view_name", [MAIN, "design_payments", "capability_map"])
def test_views_fit_the_token_budget(call, view_name):
    offset = 0
    for _ in range(100):
        page = call("views", action="get", ref=view_name, offset=offset, fields=["style"])
        assert page["ok"], page
        size = serialize.estimate_tokens(json.dumps(page, ensure_ascii=False))
        assert size <= serialize.TOKEN_BUDGET * 1.1, f"page of {size} tokens"
        offset = page["offset"] + page["count"]
        if not page["has_more"]:
            return
    raise AssertionError("pagination did not terminate")


@needs_fixture
def test_pagination_covers_every_node_exactly_once(call, monkeypatch):
    """Force a small budget so the paging path itself is exercised."""
    monkeypatch.setattr(serialize, "TOKEN_BUDGET", 120)
    nodes, edges = _drain_view(call, MAIN)
    assert len(nodes) == NODES_ON_MAIN
    assert len(edges) == EDGES_ON_MAIN


@needs_fixture
def test_every_page_carries_the_whole_summary(call, monkeypatch):
    """The summary counts the whole view, not the page — it is the cheap look ahead."""
    monkeypatch.setattr(serialize, "TOKEN_BUDGET", 120)
    page = call("views", action="get", ref=MAIN)
    assert page["has_more"] is True, "precondition: the view must not fit one page"
    assert page["summary"]["nodes"]["ApplicationInterface"] == 4
    assert sum(page["summary"]["edges"].values()) == EDGES_ON_MAIN
    assert page["groups"]


# ---------------------------------------------------------------------------
# 10. Concurrent change
# ---------------------------------------------------------------------------


@needs_fixture
def test_reads_survive_a_change_on_disk_but_say_so(call):
    first = call("views", action="get", ref=MAIN)
    assert "model_changed" not in first

    path = call.model_path
    path.write_bytes(path.read_bytes().replace(b'name="landscape_billing"',
                                               b'name="landscape_billing2"', 1))

    second = call("views", action="get", ref=MAIN)
    assert second["ok"] is True
    assert second["model_changed"] is True
    assert second["model_version"] != first["model_version"]


@needs_single
def test_writes_refuse_when_the_file_moved_underneath(call):
    model = call.model
    model.add_model_element("probe-element", "ApplicationComponent")

    path = call.model_path
    path.write_bytes(path.read_bytes() + b"\n<!-- touched -->\n")

    from archimate_mcp.parser import ModelChanged
    with pytest.raises(ModelChanged):
        model.flush()


# ---------------------------------------------------------------------------
# 11. Fields
# ---------------------------------------------------------------------------


@needs_fixture
@pytest.mark.parametrize("fields", [
    None, ["id"], ["doc"], ["props"], ["props.team"], ["folder"], ["id", "type", "doc", "props"],
])
def test_no_nulls_or_empty_collections_are_ever_printed(call, fields):
    page = call("elements", action="get", ref="order-service", depth=2, fields=fields)
    assert page["ok"], page
    _assert_no_empties(page)


@needs_fixture
def test_an_empty_property_value_counts_as_empty(call):
    """`owner` is present on catalog-service with no value; it must not be printed."""
    page = call("elements", action="get", ref="catalog-service", depth=0, fields=["props"])
    props = page["nodes"]["ApplicationComponent"][0].get("props", {})
    assert "owner" not in props
    assert props["team"] == "platform"


@needs_fixture
def test_view_fields_never_print_empties(call):
    page = call("views", action="get", ref=MAIN,
                fields=["style", "rel.bendpoints", "doc", "props", "id"])
    assert page["ok"], page
    _assert_no_empties(page)


def _assert_no_empties(node, path="") -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            assert value is not None, f"null at {path}.{key}"
            if isinstance(value, (dict, list)) and key not in ("nodes", "items"):
                assert value != {} and value != [], f"empty collection at {path}.{key}"
            _assert_no_empties(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, item in enumerate(node):
            _assert_no_empties(item, f"{path}[{index}]")


@needs_fixture
def test_unknown_field_names_are_reported(call):
    result = call("elements", action="search", query="order", fields=["documentation"])
    assert result["ok"] is False
    assert result["error"] == "bad_request"
    assert "documentation" in result["hint"]


@needs_fixture
def test_layout_fields_are_refused_outside_a_view(call):
    result = call("elements", action="get", ref="order-service", fields=["x", "y"])
    assert result["ok"] is False
    assert "views(action='get')" in result["hint"]


# ---------------------------------------------------------------------------
# 12. Search reaches documentation and properties
# ---------------------------------------------------------------------------


@needs_fixture
def test_documentation_search_finds_what_name_search_cannot(call):
    by_name = call("elements", action="search", query="kafka")
    by_doc = call("elements", action="search", **{"in": ["doc"]}, query="kafka")

    names = {n["name"] for group in by_name.get("items", {}).values() for n in group}
    docs = {n["name"] for group in by_doc["items"].values() for n in group}
    assert docs - names, "documentation search found nothing new"
    assert "order-service" in docs


@needs_fixture
def test_property_filter_selects_and_echoes_the_property(call):
    result = call("elements", action="search", type="ApplicationComponent",
                  props={"team": "platform"})
    assert result["ok"], result
    assert result["total"] > 0
    for node in result["items"]["ApplicationComponent"]:
        assert node["props"]["team"] == "platform"


@needs_fixture
def test_deprecated_elements_are_findable_by_status(call):
    result = call("elements", action="search", props={"status": "deprecated"})
    assert result["ok"], result
    assert result["total"] == 1
    assert result["items"]["ApplicationComponent"][0]["name"] == "legacy-billing"


# ---------------------------------------------------------------------------
# 13. Graph traversal
# ---------------------------------------------------------------------------


@needs_fixture
def test_depth_two_reaches_what_depth_one_does_not(call):
    focus = "order-service"
    near = call("elements", action="get", ref=focus, depth=1,
                rel_types=["Realization", "Serving"])
    far = call("elements", action="get", ref=focus, depth=2,
               rel_types=["Realization", "Serving"])

    near_names = _names(near)
    far_names = _names(far)
    assert far_names > near_names
    # Reached only through the interface order-service serves.
    assert "payment-service" not in near_names
    assert "payment-service" in far_names


def _names(page: dict) -> set[str]:
    found = set()
    for group in page.get("nodes", {}).values():
        for node in group:
            found.add(node["name"])
            for by_type in node.get("out", {}).values():
                for targets in by_type.values():
                    for target in targets:
                        found.add(target if isinstance(target, str) else target["to"])
    return found


@needs_fixture
def test_direction_in_answers_who_calls_a_handle(call):
    result = call("elements", action="get",
                  ref="payment-service /v1/payments | rest api",
                  direction="in", rel_types=["Serving"])
    assert result["ok"], result
    assert result["total"] > 0
    callers = _names(result)
    assert {"order-service", "legacy-billing"} <= callers
    for group in result["nodes"].values():
        for node in group:
            assert "Serving" in node["out"]


@needs_fixture
def test_depth_zero_returns_the_element_alone(call):
    result = call("elements", action="get", ref="order-service", depth=0)
    assert result["total"] == 1
    node = result["nodes"]["ApplicationComponent"][0]
    assert "out" not in node


@needs_fixture
def test_path_reports_the_shortest_route(call):
    result = call("elements", action="path", **{"from": "acme-suite"},
                  to="order-service /v1/orders | rest api", max_depth=4)
    assert result["ok"], result
    assert result["paths"]
    assert result["summary"]["shortest"] == min(p["hops"] for p in result["paths"])
    for path in result["paths"]:
        assert len(path["edges"]) == path["hops"]
        assert all(len(edge) == 3 for edge in path["edges"])


# ---------------------------------------------------------------------------
# 14. Write atomicity
# ---------------------------------------------------------------------------


@needs_fixture
def test_a_batch_with_one_bad_operation_writes_nothing(call):
    before = call.model_path.read_bytes()
    result = call("elements", action="connect", ops=[
        {"from": "order-service", "to": "shipping-service", "type": "Serving"},
        {"from": "order-servicex", "to": "order-service", "type": "Serving"},
    ])
    assert result["ok"] is False
    assert result["written"] is False
    assert result["count"] == 1 and result["total"] == 2
    assert result["items"][0]["ok"] is True
    assert result["items"][1]["error"] == "not_found"
    assert "Nothing written" in result["hint"]
    assert call.model_path.read_bytes() == before


@needs_fixture
def test_dry_run_reports_without_writing(call):
    before = call.model_path.read_bytes()
    result = call("elements", action="create", dry_run=True,
                  ops=[{"name": "dry-run-widget", "type": "ApplicationComponent"}])
    assert result["ok"] is True
    assert result["written"] is False
    assert "dry_run" in result["hint"]
    assert call.model_path.read_bytes() == before


@needs_fixture
def test_an_unresolvable_ref_stops_the_batch_before_it_starts(call):
    before = call.model_path.read_bytes()
    result = call("views", action="edit", ref=MAIN, ops=[
        {"op": "set", "target": "element", "ref": "payment-service", "fill": "#e8f4ff"},
        {"op": "set", "target": "element", "ref": "not-a-real-element"},
    ])
    assert result["ok"] is False
    assert result["written"] is False
    assert result["items"] == [result["items"][0]], "no operation should have been attempted"
    assert result["items"][0]["op"] == 1
    assert "Nothing ran" in result["hint"]
    assert call.model_path.read_bytes() == before


@needs_fixture
def test_a_view_batch_failing_midway_writes_nothing(call):
    """Both refs resolve, so the batch starts — and still nothing is written."""
    before = call.model_path.read_bytes()
    result = call("views", action="edit", ref=MAIN, ops=[
        {"op": "set", "target": "element", "ref": "payment-service", "fill": "#e8f4ff"},
        # `acme-suite` exists in the model but is not drawn on this view.
        {"op": "set", "target": "element", "ref": "acme-suite", "x": 10, "y": 10},
    ])
    assert result["ok"] is False
    assert result["written"] is False
    assert result["items"][0]["ok"] is True
    assert result["items"][1]["ok"] is False
    assert result["items"][1]["error"] == "not_found"
    assert "Nothing written" in result["hint"]
    assert call.model_path.read_bytes() == before


@needs_fixture
def test_delete_refuses_while_something_still_points_at_the_element(call):
    result = call("elements", action="delete", ops=[{"ref": "order-service"}])
    assert result["ok"] is False
    assert result["items"][0]["error"] == "conflict"
    assert "relationship" in result["items"][0]["message"]


@needs_fixture
def test_create_then_connect_then_read_back(call):
    created = call("elements", action="create", ops=[
        {"name": "test-widget", "type": "ApplicationComponent",
         "doc": "created by the test suite", "props": {"team": "platform"}},
    ])
    assert created["ok"] and created["written"]

    connected = call("elements", action="connect", ops=[
        {"from": "test-widget", "to": "order-service", "type": "Serving", "name": "HTTPS"},
    ])
    assert connected["ok"] and connected["written"]
    assert connected["items"][0]["edge"][1] == "Serving"

    read_back = call("elements", action="get", ref="test-widget", fields=["props", "doc"])
    node = next(n for n in read_back["nodes"]["ApplicationComponent"]
                if n["name"] == "test-widget")
    assert node["props"]["team"] == "platform"
    assert node["doc"] == "created by the test suite"
    assert "order-service" in json.dumps(node, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Views: groups, notes, unsupported boards
# ---------------------------------------------------------------------------


@needs_fixture
def test_groups_report_their_members(call):
    page = call("views", action="get", ref="capability_map")
    groups = page["groups"]
    assert groups
    with_members = [g for g in groups if g.get("members")]
    assert with_members, "group membership must not be lost"
    assert any(len(g["members"]) > 5 for g in with_members)


@needs_fixture
def test_groups_without_elements_report_no_members(call):
    page = call("views", action="get", ref=MAIN)
    assert page["groups"]
    assert all("members" not in g for g in page["groups"]), \
        "a legend group holds notes, not elements"


@needs_fixture
def test_adding_an_element_draws_its_existing_connections(call):
    created = call("views", action="create", name="test-scratch-view", folder="Views")
    assert created["ok"], created

    result = call("views", action="edit", ref="test-scratch-view", ops=[
        {"op": "add", "target": "element", "ref": "storefront", "x": 100, "y": 100},
        {"op": "add", "target": "element", "ref": "order-service", "x": 400, "y": 100},
    ])
    assert result["ok"], result
    assert result.get("auto_connections", 0) >= 1

    page = call("views", action="get", ref="test-scratch-view")
    assert page["total"] == 2
    assert any(node.get("out") for group in page["nodes"].values() for node in group)


@needs_fixture
def test_absolute_coordinates_survive_nesting(call):
    page = call("views", action="get", ref=MAIN, fields=["style"])
    nested = [n for group in page["nodes"].values() for n in group if n.get("parent")]
    assert nested, "expected nested elements on this view"

    by_name = {n["name"]: n for group in page["nodes"].values() for n in group}
    for child in nested:
        parent = by_name.get(child["parent"])
        if parent is None:
            continue
        assert parent["x"] <= child["x"], f"{child['name']} sits left of its parent"
        assert parent["y"] <= child["y"], f"{child['name']} sits above its parent"

    # storefront > platform-sdk > audit-sdk — the chain is resolved, not just one hop.
    assert by_name["platform-sdk"]["parent"] == "storefront"
    assert by_name["audit-sdk"]["parent"] == "platform-sdk"


@needs_fixture
def test_update_changes_only_what_was_named(call):
    before = call("elements", action="get", ref="order-service",
                  depth=0, fields=["props", "doc"])["nodes"]["ApplicationComponent"][0]

    result = call("elements", action="update", ops=[
        {"ref": "order-service", "props": {"status": "techdebt"}}])
    assert result["ok"] and result["written"]

    after = call("elements", action="get", ref="order-service",
                 depth=0, fields=["props", "doc"])["nodes"]["ApplicationComponent"][0]
    assert after["props"]["status"] == "techdebt"
    assert after["props"]["team"] == before["props"]["team"], "other properties must survive"
    assert after.get("doc") == before.get("doc")


@needs_fixture
def test_creating_and_deleting_a_view_leaves_the_file_as_it_was(call):
    before = call.model_path.read_bytes()
    created = call("views", action="create", name="scratch-to-delete", folder="Views")
    assert created["ok"] and created["written"]
    assert call.model_path.read_bytes() != before

    deleted = call("views", action="delete", ref="scratch-to-delete")
    assert deleted["ok"] and deleted["written"]
    assert call.model_path.read_bytes() == before

    gone = call("views", action="get", ref="scratch-to-delete")
    assert gone["ok"] is False


@needs_single
def test_a_sketch_or_canvas_board_is_reported_rather_than_missing(call):
    from archimate_mcp.parser import View

    board = View(id="id-sketch", name="a sketch board", folder_path="Views", kind="sketch")
    call.model.views[board.id] = board

    listing = call("views", action="list")
    entry = next(i for i in listing["items"] if i["name"] == "a sketch board")
    assert entry["unsupported"] is True
    assert entry["kind"] == "sketch"

    result = call("views", action="get", ref="a sketch board")
    assert result["error"] == "unsupported_view"
    assert "sketch" in result["message"]


# ---------------------------------------------------------------------------
# GRAFICO
# ---------------------------------------------------------------------------


@needs_grafico
def test_grafico_view_edits_round_trip(grafico_dir):
    from archimate_mcp.parser_grafico import GraficoModel

    model = GraficoModel(str(grafico_dir / "model"))
    view = next(v for v in model.views.values() if v.supported)
    layout = model.walk_view(view.id)
    element_id = next(iter(layout.element_of_diag.values()))

    result = model.apply_view_operations(view.id, [
        {"op": "set", "target": "element", "element_id": element_id, "x": 4242, "y": 2424}])
    assert result["failed_at"] is None, result
    model.flush()

    reloaded = GraficoModel(str(grafico_dir / "model"))
    bounds = reloaded.walk_view(view.id).bounds_of_diag
    moved = next(b for diag, b in bounds.items()
                 if reloaded.walk_view(view.id).element_of_diag.get(diag) == element_id)
    assert (moved["x"], moved["y"]) == (4242, 2424)


@needs_grafico
def test_grafico_writes_an_element_without_raising(grafico_dir):
    from archimate_mcp.parser_grafico import GraficoModel

    model = GraficoModel(str(grafico_dir / "model"))
    element = model.add_model_element("test-grafico-element", "ApplicationComponent",
                                      "made by the test suite", {"team": "platform"})
    model.flush()

    reloaded = GraficoModel(str(grafico_dir / "model"))
    assert element.id in reloaded.elements
    assert reloaded.elements[element.id].name == "test-grafico-element"
    assert reloaded.elements[element.id].properties["team"] == "platform"


@needs_grafico
def test_grafico_flush_without_changes_touches_nothing(grafico_dir):
    from archimate_mcp.parser_grafico import GraficoModel

    model = GraficoModel(str(grafico_dir / "model"))
    before = {p: p.read_bytes() for p in (grafico_dir / "model").rglob("*.xml")}
    model.flush()
    after = {p: p.read_bytes() for p in (grafico_dir / "model").rglob("*.xml")}
    assert before == after


@needs_both_fixtures
def test_both_formats_carry_the_same_shape(grafico_dir, single_dir):
    """Whatever the layout on disk, a caller sees one model."""
    from archimate_mcp.parser_grafico import GraficoModel
    from archimate_mcp.parser_single import SingleFileModel

    grafico = GraficoModel(str(grafico_dir / "model"))
    single = SingleFileModel(str(single_dir / "model.archimate"))
    shared = {"order-service", "payment-service", "storefront"}
    for source in (grafico, single):
        names = {e.name for e in source.elements.values()}
        assert shared <= names, f"{source.__class__.__name__} is missing {shared - names}"


# ---------------------------------------------------------------------------
# 12. Layout is opt-in, and element fields do not drag edge fields along
# ---------------------------------------------------------------------------


@needs_fixture
def test_a_view_returns_no_layout_until_it_is_asked_for(call):
    """Geometry is a third of a diagram's bytes and most questions do not need it."""
    plain = call("views", action="get", ref=MAIN)
    node = next(n for group in plain["nodes"].values() for n in group)
    assert not {"x", "y", "w", "h", "parent"} & set(node), node

    styled = call("views", action="get", ref=MAIN, fields=["style"])
    node = next(n for group in styled["nodes"].values() for n in group)
    assert {"x", "y", "w", "h"} <= set(node), node
    assert serialize.json_size(styled) > serialize.json_size(plain)


@needs_fixture
@pytest.mark.parametrize("fields", [["name"], ["doc"], ["props"], ["id"]])
def test_element_fields_leave_edge_targets_as_bare_names(call, fields):
    """`doc` is the element's; only `rel.doc` reaches the edge."""
    page = call("views", action="get", ref="design_payments", fields=fields)
    targets = _targets(page)
    assert targets, page
    assert all(isinstance(t, str) for t in targets), \
        f"fields={fields} should not have wrapped edge targets"


@needs_fixture
def test_asking_for_an_edge_field_wraps_every_target(call):
    """One shape per response — a list mixing names and objects would need branching."""
    page = call("views", action="get", ref=MAIN, fields=["rel.accessType"])
    targets = _targets(page)
    assert targets, page
    assert all(isinstance(t, dict) and "to" in t for t in targets)
    assert any("accessType" in t for t in targets), "Access edges carry the field"


@needs_fixture
def test_asking_for_the_name_alone_costs_nothing(call):
    """`name` is always printed, so requesting it must not change the answer."""
    plain = call("views", action="get", ref=MAIN)
    named = call("views", action="get", ref=MAIN, fields=["name"])
    assert named["ok"], named
    assert named["nodes"] == plain["nodes"]


def _targets(page: dict) -> list:
    return [t for group in page["nodes"].values() for node in group
            for by_type in node.get("out", {}).values()
            for items in by_type.values() for t in items]


# ---------------------------------------------------------------------------
# 13. Damage in the file is reported, not swallowed
# ---------------------------------------------------------------------------


@needs_fixture
def test_duplicate_ids_in_the_file_are_reported_once(call):
    """The fixture writes one relationship id twice; the loser vanishes silently."""
    first = call("views", action="list")
    warnings = first.get("model_warnings", [])
    assert warnings, "a repeated id displaces an earlier one and must be announced"
    assert all("appears more than once" in w for w in warnings)

    again = call("views", action="list")
    assert "model_warnings" not in again, "the warning is delivered once, not on every call"
