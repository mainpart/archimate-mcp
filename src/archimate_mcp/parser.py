"""ArchiMate model parser — dataclasses, mappings, indexes, and format-agnostic editing.

This layer knows about elements, relationships and views. It does not build
responses: shaping lives in `serialize`, traversal in `graph`, coordinates in
`geometry`. The two subclasses below it know about XML; nothing above it does.
"""

from __future__ import annotations

import hashlib
import uuid
from abc import ABC, abstractmethod
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

from archimate_mcp import geometry
from archimate_mcp.xmlio import remove_child

# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class Element:
    id: str
    name: str
    type: str
    layer: str
    documentation: str | None = None
    properties: dict[str, str] = field(default_factory=dict)
    folder_path: str = ""


@dataclass
class Relationship:
    id: str
    type: str
    name: str | None
    source_id: str
    target_id: str
    documentation: str | None = None
    properties: dict[str, str] = field(default_factory=dict)
    access_type: str | None = None


@dataclass
class View:
    id: str
    name: str
    folder_path: str
    kind: str = "archimate"

    @property
    def supported(self) -> bool:
        return self.kind == "archimate"


# ---------------------------------------------------------------------------
# Mappings
# ---------------------------------------------------------------------------

ELEMENT_LAYER: dict[str, str] = {
    # Strategy
    "Capability": "strategy",
    "Resource": "strategy",
    "CourseOfAction": "strategy",
    "ValueStream": "strategy",
    # Business
    "BusinessActor": "business",
    "BusinessRole": "business",
    "BusinessCollaboration": "business",
    "BusinessInterface": "business",
    "BusinessProcess": "business",
    "BusinessFunction": "business",
    "BusinessInteraction": "business",
    "BusinessEvent": "business",
    "BusinessService": "business",
    "BusinessObject": "business",
    "Contract": "business",
    "Representation": "business",
    "Product": "business",
    # Application
    "ApplicationComponent": "application",
    "ApplicationCollaboration": "application",
    "ApplicationInterface": "application",
    "ApplicationProcess": "application",
    "ApplicationFunction": "application",
    "ApplicationInteraction": "application",
    "ApplicationEvent": "application",
    "ApplicationService": "application",
    "DataObject": "application",
    # Technology
    "Node": "technology",
    "Device": "technology",
    "SystemSoftware": "technology",
    "TechnologyCollaboration": "technology",
    "TechnologyInterface": "technology",
    "Path": "technology",
    "CommunicationNetwork": "technology",
    "TechnologyProcess": "technology",
    "TechnologyFunction": "technology",
    "TechnologyInteraction": "technology",
    "TechnologyEvent": "technology",
    "TechnologyService": "technology",
    "Artifact": "technology",
    "Equipment": "technology",
    "Facility": "technology",
    "DistributionNetwork": "technology",
    "Material": "technology",
    # Motivation
    "Stakeholder": "motivation",
    "Driver": "motivation",
    "Assessment": "motivation",
    "Goal": "motivation",
    "Outcome": "motivation",
    "Principle": "motivation",
    "Requirement": "motivation",
    "Constraint": "motivation",
    "Meaning": "motivation",
    "Value": "motivation",
    # Implementation & Migration
    "WorkPackage": "implementation",
    "Deliverable": "implementation",
    "ImplementationEvent": "implementation",
    "Plateau": "implementation",
    "Gap": "implementation",
    # Other
    "Location": "other",
    "Grouping": "other",
    "Junction": "other",
}

# The eleven ArchiMate 3.2 relationships. `GroupingRelationship` used to sit here
# and does not exist in the specification — Grouping is an element.
VALID_RELATIONSHIP_TYPES: set[str] = {
    "AccessRelationship",
    "AggregationRelationship",
    "AssignmentRelationship",
    "AssociationRelationship",
    "CompositionRelationship",
    "FlowRelationship",
    "InfluenceRelationship",
    "RealizationRelationship",
    "ServingRelationship",
    "SpecializationRelationship",
    "TriggeringRelationship",
}

# Archi stores AccessRelationship direction as a small integer; absent means write.
ACCESS_TYPES: dict[str, str] = {"0": "write", "1": "read", "2": "access", "3": "readwrite"}
ACCESS_CODES: dict[str, str] = {v: k for k, v in ACCESS_TYPES.items()}

FOLDER_TYPE_TO_LAYER: dict[str, str] = {
    "strategy": "strategy",
    "business": "business",
    "application": "application",
    "technology": "technology",
    "motivation": "motivation",
    "implementation_migration": "implementation",
    "other": "other",
}

LAYER_TO_FOLDER_TYPE: dict[str, str] = {v: k for k, v in FOLDER_TYPE_TO_LAYER.items()}

XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"

# Archi can hold Sketch and Canvas boards too. They carry no ArchiMate semantics,
# so their contents are not read — but they are listed, so they cannot vanish
# silently if someone adds one.
VIEW_KINDS: dict[str, str] = {
    "ArchimateDiagramModel": "archimate",
    "SketchModel": "sketch",
    "CanvasModel": "canvas",
}


def generate_id() -> str:
    return f"id-{uuid.uuid4().hex[:32]}"


def strip_archimate_prefix(xsi_type: str) -> str:
    """'archimate:ApplicationComponent' -> 'ApplicationComponent'"""
    return xsi_type.split(":")[-1] if ":" in xsi_type else xsi_type


class ModelChanged(Exception):
    """The files moved under us between reading and writing."""


class OperationError(Exception):
    """One operation in a batch failed. Carries the code the caller sees."""

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------


class ArchiMateModel(ABC):
    def __init__(self) -> None:
        self._reset_indexes()

    def _reset_indexes(self) -> None:
        self.elements: dict[str, Element] = {}
        self.relationships: dict[str, Relationship] = {}
        self.views: dict[str, View] = {}
        self.elements_by_name: dict[str, list[Element]] = defaultdict(list)
        self.elements_by_type: dict[str, list[Element]] = defaultdict(list)
        self.rels_by_source: dict[str, list[Relationship]] = defaultdict(list)
        self.rels_by_target: dict[str, list[Relationship]] = defaultdict(list)
        self._element_to_views: dict[str, list[View]] | None = None
        self._ref_index: Any = None
        self._loaded_stamp: tuple = ()
        self.warnings: list[str] = []
        self._warnings_delivered = False

    # --- Index helpers ---

    def _note_duplicate(self, kind: str, id_: str) -> None:
        """An id occurring twice means the second entry displaces the first.

        Archi treats ids as unique, so a repeat is damage in the file itself —
        usually a bad merge. The server cannot repair it, but it must not hide
        it: whatever the duplicate described is gone from the loaded model.
        """
        self.warnings.append(
            f"{kind} id {id_} appears more than once in the model file; "
            f"only the last occurrence is loaded"
        )

    def _index_element(self, el: Element) -> None:
        if el.id in self.elements:
            self._note_duplicate("Element", el.id)
        self.elements[el.id] = el
        self.elements_by_name[el.name.lower()].append(el)
        self.elements_by_type[el.type].append(el)

    def _index_relationship(self, rel: Relationship) -> None:
        if rel.id in self.relationships:
            self._note_duplicate("Relationship", rel.id)
        self.relationships[rel.id] = rel
        self.rels_by_source[rel.source_id].append(rel)
        self.rels_by_target[rel.target_id].append(rel)

    def take_warnings(self) -> list[str]:
        """Load-time warnings, handed over once so they do not repeat on every call."""
        if self._warnings_delivered or not self.warnings:
            return []
        self._warnings_delivered = True
        return list(self.warnings)

    # --- Freshness ---

    @abstractmethod
    def _source_stamp(self) -> tuple:
        """Cheap fingerprint of the files on disk — changes whenever they do."""
        ...

    @property
    def model_version(self) -> str:
        return hashlib.sha1(repr(self._loaded_stamp).encode()).hexdigest()[:12]

    def ensure_fresh(self) -> bool:
        """Reload if the files changed. Returns True when a reload happened.

        There is no separate `reload` action: a `git pull` or a save in Archi is
        picked up on the next call rather than served stale.
        """
        if self._source_stamp() == self._loaded_stamp:
            return False
        self.reload()
        return True

    def reload(self) -> None:
        self._reset_indexes()
        self._clear_xml_caches()
        self._parse()
        self._loaded_stamp = self._source_stamp()

    def assert_unchanged(self) -> None:
        """Refuse to write over someone else's edit."""
        if self._source_stamp() != self._loaded_stamp:
            raise ModelChanged(
                "The model changed on disk since it was read. Nothing was written — retry."
            )

    @abstractmethod
    def _clear_xml_caches(self) -> None: ...

    def _mark_view_dirty(self, view_id: str) -> None:
        """Note that a view needs writing. Only the split format has to care."""

    # --- Abstract: parsing & persistence ---

    @abstractmethod
    def _parse(self) -> None: ...

    @abstractmethod
    def _get_view_xml(self, view_id: str) -> etree._Element: ...

    @abstractmethod
    def add_model_element(self, name: str, type_: str, documentation: str | None = None,
                          properties: dict[str, str] | None = None) -> Element: ...

    @abstractmethod
    def update_model_element(self, element: Element, name: str | None = None,
                             documentation: str | None = None,
                             properties: dict[str, str] | None = None) -> None: ...

    @abstractmethod
    def delete_model_element(self, element: Element) -> None: ...

    @abstractmethod
    def add_model_relationship(self, type_: str, source_id: str, target_id: str,
                               name: str | None = None,
                               access_type: str | None = None) -> Relationship: ...

    @abstractmethod
    def delete_model_relationship(self, rel: Relationship) -> None: ...

    @abstractmethod
    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View: ...

    @abstractmethod
    def delete_view_from_model(self, view: View) -> None: ...

    @abstractmethod
    def flush(self) -> None: ...

    # --- Format-specific helpers: read ---

    @abstractmethod
    def _get_children_tag(self) -> str: ...

    @abstractmethod
    def _get_source_conn_tag(self) -> str: ...

    def _is_child_tag(self, el: etree._Element) -> bool:
        if not isinstance(el.tag, str):
            return False
        return etree.QName(el.tag).localname in (self._get_children_tag(), "child", "children")

    def _is_conn_tag(self, el: etree._Element) -> bool:
        if not isinstance(el.tag, str):
            return False
        return etree.QName(el.tag).localname in (
            self._get_source_conn_tag(), "sourceConnection", "sourceConnections")

    @abstractmethod
    def _get_element_ref(self, el: etree._Element) -> str | None: ...

    @abstractmethod
    def _get_rel_ref(self, conn: etree._Element) -> str | None: ...

    @abstractmethod
    def _get_label(self, el: etree._Element) -> str | None: ...

    @abstractmethod
    def _set_label(self, el: etree._Element, label: str | None) -> None: ...

    @abstractmethod
    def _get_note_content(self, el: etree._Element) -> str: ...

    @abstractmethod
    def _is_diagram_object(self, el: etree._Element) -> bool: ...

    @abstractmethod
    def _is_note(self, el: etree._Element) -> bool: ...

    @abstractmethod
    def _is_group(self, el: etree._Element) -> bool: ...

    @abstractmethod
    def _is_diagram_ref(self, el: etree._Element) -> bool: ...

    @abstractmethod
    def _get_diagram_ref_target(self, el: etree._Element) -> str | None: ...

    # --- Format-specific helpers: write ---

    @abstractmethod
    def _create_child_element(self, parent: etree._Element, element_id: str,
                              x: int, y: int, w: int, h: int,
                              label: str | None = None) -> etree._Element: ...

    @abstractmethod
    def _create_child_connection(self, parent: etree._Element, rel: Relationship,
                                 source_diag_id: str, target_diag_id: str) -> etree._Element: ...

    @abstractmethod
    def _create_child_note(self, parent: etree._Element, content: str) -> etree._Element: ...

    @abstractmethod
    def _create_child_group(self, parent: etree._Element, name: str) -> etree._Element: ...

    @abstractmethod
    def _create_note_link(self, note_xml: etree._Element, note_id: str,
                          target_diag_id: str) -> None: ...

    # ------------------------------------------------------------------
    # View geometry walking
    # ------------------------------------------------------------------

    def walk_view(self, view_id: str) -> "ViewLayout":
        """Index a view's XML once: diagram objects, connections, absolute origins."""
        layout = ViewLayout(self)
        layout.build(self._get_view_xml(view_id))
        return layout

    # ------------------------------------------------------------------
    # View editing
    # ------------------------------------------------------------------

    def apply_view_operations(self, view_id: str, operations: list[dict]) -> dict:
        """Apply a batch of view operations in order.

        Geometry is read at the moment of each operation, so moving a box and then
        bending one of its connections in the same batch bends it around the new
        position. Element refs, by contrast, are resolved by the caller before the
        batch starts, so a namesake created midway cannot capture a later step.

        Raises OperationError on the first failure; the caller reloads to discard
        everything the batch had done so far.
        """
        view_xml = self._get_view_xml(view_id)
        layout = ViewLayout(self)
        layout.build(view_xml)
        self._mark_view_dirty(view_id)

        results: list[dict] = []
        existing_elem_ids = set(layout.diag_of_element)

        for index, op_data in enumerate(operations):
            op = op_data.get("op", "")
            target = op_data.get("target", "")
            try:
                if op == "add":
                    entry = self._dispatch_add(view_xml, layout, target, op_data)
                elif op == "remove":
                    entry = self._dispatch_remove(view_xml, layout, target, op_data)
                elif op == "set":
                    entry = self._dispatch_set(view_xml, layout, target, op_data)
                else:
                    raise OperationError("bad_request", f"Unknown op: {op!r}",
                                         "Valid ops: add, remove, set")
            except OperationError as e:
                results.append({"op": index, "ok": False, "error": e.code,
                                "message": e.message, **({"hint": e.hint} if e.hint else {})})
                return {"items": results, "failed_at": index, "auto_connections": 0}
            except Exception as e:  # noqa: BLE001 — surfaced to the caller as data
                results.append({"op": index, "ok": False, "error": "operation_failed",
                                "message": str(e)})
                return {"items": results, "failed_at": index, "auto_connections": 0}

            results.append({"op": index, "ok": True, **entry})

        auto_added = self._auto_connect(view_xml, layout, existing_elem_ids)
        self._element_to_views = None
        return {"items": results, "failed_at": None, "auto_connections": auto_added}

    def _dispatch_add(self, view_xml, layout: "ViewLayout", target: str, op: dict) -> dict:
        if target == "element":
            return self._op_add_element(view_xml, layout, op)
        if target == "connection":
            return self._op_add_connection(view_xml, layout, op)
        if target == "note":
            return self._op_add_note(view_xml, layout, op)
        if target == "group":
            return self._op_add_group(view_xml, layout, op)
        raise OperationError("bad_request", f"Cannot add target {target!r}",
                             "Valid targets: element, connection, note, group")

    def _dispatch_remove(self, view_xml, layout: "ViewLayout", target: str, op: dict) -> dict:
        if target == "element":
            return self._op_remove_element(view_xml, layout, op)
        if target == "connection":
            return self._op_remove_connection(view_xml, layout, op)
        if target in ("note", "group"):
            object_id = op.get("id") or op.get("noteId") or op.get("groupId") or ""
            if not object_id:
                raise OperationError("bad_request", f"Removing a {target} needs its id")
            if not self._remove_by_id(view_xml, object_id):
                raise OperationError("not_found", f"No {target} {object_id} on this view")
            return {"removed": target, "id": object_id}
        raise OperationError("bad_request", f"Cannot remove target {target!r}",
                             "Valid targets: element, connection, note, group")

    def _dispatch_set(self, view_xml, layout: "ViewLayout", target: str, op: dict) -> dict:
        if target == "element":
            return self._op_set_element(layout, op)
        if target == "connection":
            return self._op_set_connection(layout, op)
        raise OperationError("bad_request", f"Cannot set target {target!r}",
                             "Valid targets: element, connection")

    # --- add ---

    def _op_add_element(self, view_xml, layout: "ViewLayout", op: dict) -> dict:
        elem_id = op.get("element_id", "")
        if elem_id not in self.elements:
            raise OperationError("not_found", f"Element not in model: {elem_id}")
        if elem_id in layout.diag_of_element:
            raise OperationError("conflict", f"{self.elements[elem_id].name} is already on this view",
                                 "Use op='set' to move it")

        parent_xml = view_xml
        origin = (0, 0)
        parent_id = op.get("parent_id")
        if parent_id:
            parent_diag = layout.diag_of_element.get(parent_id)
            if not parent_diag:
                raise OperationError("not_found", "Parent element is not on this view")
            parent_xml = layout.xml_of_diag[parent_diag]
            origin = layout.origin_of_diag[parent_diag]

        x, y = int(op.get("x", 10)), int(op.get("y", 10))
        rel_x, rel_y = geometry.to_relative(x, y, origin)
        width, height = int(op.get("w", 120)), int(op.get("h", 55))

        child = self._create_child_element(parent_xml, elem_id, rel_x, rel_y,
                                           width, height, op.get("label"))
        diag_id = generate_id()
        child.set("id", diag_id)
        geometry.write_style(child, fill=op.get("fill"), line=op.get("line"), font=op.get("font"))
        layout.register(diag_id, elem_id, child, (x, y), (width, height))
        return {"added": "element", "id": diag_id}

    def _op_add_connection(self, view_xml, layout: "ViewLayout", op: dict) -> dict:
        source_id, target_id = op.get("source_id", ""), op.get("target_id", "")
        rel_type = op.get("rel_type", "")
        rel = self._find_or_create_relationship(source_id, target_id, rel_type,
                                                op.get("name"), op.get("access_type"))
        entry = self._draw_connection(view_xml, layout, rel)
        return {"added": "connection", **entry}

    def _draw_connection(self, view_xml, layout: "ViewLayout", rel: Relationship) -> dict:
        source_diag = layout.diag_of_element.get(rel.source_id)
        target_diag = layout.diag_of_element.get(rel.target_id)
        if not source_diag or not target_diag:
            missing = self.elements.get(rel.source_id if not source_diag else rel.target_id)
            raise OperationError("not_found",
                                 f"{missing.name if missing else 'Element'} is not on this view",
                                 "Add it with op='add' first")

        source_xml = layout.xml_of_diag[source_diag]
        conn = self._create_child_connection(source_xml, rel, source_diag, target_diag)
        conn_id = conn.get("id", "")

        target_xml = layout.xml_of_diag[target_diag]
        existing = target_xml.get("targetConnections", "")
        target_xml.set("targetConnections", f"{existing} {conn_id}".strip())

        layout.connections[conn_id] = conn
        layout.rel_of_conn[conn_id] = rel.id
        layout.conns_of_rel.setdefault(rel.id, []).append(conn_id)
        return {"id": rel.id, "connection_id": conn_id}

    def _find_or_create_relationship(self, source_id: str, target_id: str, rel_type: str,
                                     name: str | None, access_type: str | None) -> Relationship:
        if source_id not in self.elements:
            raise OperationError("not_found", f"Source element not in model: {source_id}")
        if target_id not in self.elements:
            raise OperationError("not_found", f"Target element not in model: {target_id}")
        full_type = rel_type if rel_type.endswith("Relationship") else f"{rel_type}Relationship"
        if full_type not in VALID_RELATIONSHIP_TYPES:
            raise OperationError("bad_request", f"Invalid relationship type: {rel_type}",
                                 f"Valid: {', '.join(sorted(VALID_RELATIONSHIP_TYPES))}")
        for rel in self.rels_by_source.get(source_id, []):
            if rel.target_id == target_id and rel.type == full_type:
                return rel
        return self.add_model_relationship(full_type, source_id, target_id, name, access_type)

    def _op_add_note(self, view_xml, layout: "ViewLayout", op: dict) -> dict:
        note = self._create_child_note(view_xml, op.get("content", ""))
        note_id = note.get("id", "")
        geometry.write_bounds(note, x=op.get("x"), y=op.get("y"),
                              w=op.get("w"), h=op.get("h"))
        for linked_id in op.get("linked_to", []):
            diag_id = layout.diag_of_element.get(linked_id)
            if diag_id:
                self._create_note_link(note, note_id, diag_id)
        return {"added": "note", "id": note_id}

    def _op_add_group(self, view_xml, layout: "ViewLayout", op: dict) -> dict:
        group = self._create_child_group(view_xml, op.get("name", ""))
        geometry.write_bounds(group, x=op.get("x"), y=op.get("y"),
                              w=op.get("w"), h=op.get("h"))
        return {"added": "group", "id": group.get("id", "")}

    # --- remove ---

    def _op_remove_element(self, view_xml, layout: "ViewLayout", op: dict) -> dict:
        elem_id = op.get("element_id", "")
        diag_id = layout.diag_of_element.get(elem_id)
        if not diag_id:
            raise OperationError("not_found", "Element is not on this view")
        xml_el = layout.xml_of_diag[diag_id]
        parent = xml_el.getparent()
        if parent is not None:
            remove_child(parent, xml_el)
        layout.forget(diag_id, elem_id)
        return {"removed": "element", "id": diag_id}

    def _op_remove_connection(self, view_xml, layout: "ViewLayout", op: dict) -> dict:
        rel_id = op.get("id", "")
        conn_ids = layout.conns_of_rel.get(rel_id) or ([rel_id] if rel_id in layout.connections else [])
        if not conn_ids:
            raise OperationError("not_found", f"No connection {rel_id} on this view")
        for conn_id in list(conn_ids):
            conn = layout.connections.get(conn_id)
            if conn is None:
                continue
            parent = conn.getparent()
            if parent is not None:
                remove_child(parent, conn)
            layout.forget_connection(conn_id)
        return {"removed": "connection", "id": rel_id}

    # --- set ---

    def _op_set_element(self, layout: "ViewLayout", op: dict) -> dict:
        elem_id = op.get("element_id", "")
        diag_id = layout.diag_of_element.get(elem_id)
        if not diag_id:
            raise OperationError("not_found", "Element is not on this view",
                                 "Add it with op='add' first")
        xml_el = layout.xml_of_diag[diag_id]
        entry: dict[str, Any] = {"set": "element", "id": diag_id}

        moved = False
        if any(k in op for k in ("x", "y", "w", "h")):
            origin = layout.parent_origin_of_diag.get(diag_id, (0, 0))
            x, y = op.get("x"), op.get("y")
            rel_x = None if x is None else int(x) - origin[0]
            rel_y = None if y is None else int(y) - origin[1]
            moved = geometry.write_bounds(xml_el, rel_x, rel_y,
                                          None if op.get("w") is None else int(op["w"]),
                                          None if op.get("h") is None else int(op["h"]))
            layout.reposition(diag_id, op)

        if geometry.write_style(xml_el, fill=op.get("fill"), line=op.get("line"),
                                font=op.get("font")):
            entry["restyled"] = True
        if "label" in op:
            self._set_label(xml_el, op.get("label"))
            entry["relabelled"] = True

        if moved:
            entry["moved"] = True
            # Bendpoints are stored against element centres and are not recomputed
            # here; say which arrows may now look wrong rather than fixing them
            # behind the caller's back.
            affected = layout.connections_touching(diag_id, with_bendpoints=True)
            if affected:
                entry["note"] = (f"{len(affected)} connection(s) keep their bendpoints "
                                 f"and may now look off")
        return entry

    def _op_set_connection(self, layout: "ViewLayout", op: dict) -> dict:
        conn_id = op.get("id", "")
        candidates = layout.conns_of_rel.get(conn_id) or (
            [conn_id] if conn_id in layout.connections else [])
        if not candidates:
            raise OperationError("not_found", f"No connection {conn_id} on this view",
                                 "Pass the relationship id or the connection id")
        entry: dict[str, Any] = {"set": "connection", "id": conn_id}
        for target_conn in candidates:
            conn = layout.connections[target_conn]
            if "bendpoints" in op:
                points = op.get("bendpoints") or []
                source_centre, target_centre = layout.connection_centres(target_conn)
                if source_centre is None or target_centre is None:
                    raise OperationError("bad_request",
                                         "Connection endpoints are not both on this view")
                geometry.write_bendpoints(conn, points, source_centre, target_centre)
                if points:
                    entry["normalized"] = True
            if geometry.write_style(conn, fill=op.get("fill"), line=op.get("line"),
                                    font=op.get("font")):
                entry["restyled"] = True
        return entry

    # --- auto-connect ---

    def _auto_connect(self, view_xml, layout: "ViewLayout", existing: set[str]) -> int:
        """Draw relationships whose ends both landed on the view.

        Adding a box and then hunting for every edge it should have is busywork;
        Archi does it on drop and so do we. Reported separately so the caller can
        tell what it asked for from what came along.
        """
        newly_added = set(layout.diag_of_element) - existing
        if not newly_added:
            return 0

        wanted: dict[str, Relationship] = {}
        for elem_id in newly_added:
            for rel in self.rels_by_source.get(elem_id, []):
                if rel.target_id in layout.diag_of_element:
                    wanted[rel.id] = rel
            for rel in self.rels_by_target.get(elem_id, []):
                if rel.source_id in layout.diag_of_element:
                    wanted[rel.id] = rel

        added = 0
        for rel_id, rel in wanted.items():
            if layout.conns_of_rel.get(rel_id):
                continue
            try:
                self._draw_connection(view_xml, layout, rel)
                added += 1
            except OperationError:
                continue
        return added

    # --- generic XML helpers ---

    def _remove_by_id(self, parent: etree._Element, target_id: str) -> bool:
        for child in list(parent):
            if self._is_child_tag(child):
                if child.get("id") == target_id:
                    remove_child(parent, child)
                    return True
                if self._remove_by_id(child, target_id):
                    return True
        return False

    # ------------------------------------------------------------------
    # Element → views index
    # ------------------------------------------------------------------

    def views_of_element(self, element_id: str) -> list[View]:
        if self._element_to_views is None:
            self._build_element_to_views()
        return (self._element_to_views or {}).get(element_id, [])

    def _build_element_to_views(self) -> None:
        index: dict[str, list[View]] = defaultdict(list)
        seen: set[tuple[str, str]] = set()
        for view in self.views.values():
            if not view.supported:
                continue
            try:
                view_xml = self._get_view_xml(view.id)
            except Exception:
                continue
            self._collect_element_ids(view_xml, view, seen, index)
        self._element_to_views = index

    def _collect_element_ids(self, xml_el: etree._Element, view: View,
                             seen: set[tuple[str, str]],
                             index: dict[str, list[View]]) -> None:
        for child in xml_el:
            if not self._is_child_tag(child):
                continue
            if self._is_diagram_object(child):
                elem_ref = self._get_element_ref(child)
                if elem_ref:
                    key = (elem_ref, view.id)
                    if key not in seen:
                        seen.add(key)
                        index[elem_ref].append(view)
            self._collect_element_ids(child, view, seen, index)


# ---------------------------------------------------------------------------
# View layout index
# ---------------------------------------------------------------------------


class ViewLayout:
    """One pass over a view's XML, holding everything the rest of the code asks it.

    Absolute origins are resolved here, once, so that nothing above this layer has
    to walk a parent chain to place a box.
    """

    def __init__(self, model: ArchiMateModel) -> None:
        self.model = model
        self.diag_of_element: dict[str, str] = {}
        self.element_of_diag: dict[str, str] = {}
        self.xml_of_diag: dict[str, etree._Element] = {}
        self.bounds_of_diag: dict[str, dict[str, int]] = {}
        self.origin_of_diag: dict[str, tuple[int, int]] = {}
        self.parent_origin_of_diag: dict[str, tuple[int, int]] = {}
        self.parent_element_of_diag: dict[str, str | None] = {}
        self.children_of_diag: dict[str, list[str]] = {}
        self.connections: dict[str, etree._Element] = {}
        self.rel_of_conn: dict[str, str] = {}
        self.conns_of_rel: dict[str, list[str]] = {}
        self.notes: list[dict[str, Any]] = []
        self.groups: list[dict[str, Any]] = []
        self.references: list[dict[str, Any]] = []
        self.note_links: list[tuple[str, etree._Element]] = []

    def build(self, view_xml: etree._Element) -> None:
        self._walk(view_xml, (0, 0), None, None)

    def _walk(self, parent_xml: etree._Element, origin: tuple[int, int],
              parent_element_id: str | None, group: dict | None,
              parent_diag_id: str | None = None) -> None:
        model = self.model
        for child in parent_xml:
            if not model._is_child_tag(child):
                continue
            child_id = child.get("id", "")
            bounds = geometry.read_bounds(child) or {"x": 0, "y": 0, "w": 0, "h": 0}
            absolute = geometry.to_absolute(bounds, origin)

            if model._is_diagram_object(child):
                elem_ref = model._get_element_ref(child)
                if not elem_ref:
                    continue
                self.diag_of_element.setdefault(elem_ref, child_id)
                self.element_of_diag[child_id] = elem_ref
                self.xml_of_diag[child_id] = child
                self.bounds_of_diag[child_id] = absolute
                self.origin_of_diag[child_id] = (absolute["x"], absolute["y"])
                self.parent_origin_of_diag[child_id] = origin
                self.parent_element_of_diag[child_id] = parent_element_id
                if parent_diag_id:
                    self.children_of_diag.setdefault(parent_diag_id, []).append(child_id)
                if group is not None:
                    group["members"].append(elem_ref)
                for conn in child:
                    if model._is_conn_tag(conn):
                        conn_id = conn.get("id", "")
                        self.connections[conn_id] = conn
                        rel_ref = model._get_rel_ref(conn)
                        if rel_ref:
                            self.rel_of_conn[conn_id] = rel_ref
                            self.conns_of_rel.setdefault(rel_ref, []).append(conn_id)
                self._walk(child, (absolute["x"], absolute["y"]), elem_ref, group, child_id)

            elif model._is_note(child):
                self.notes.append({"id": child_id,
                                   "content": model._get_note_content(child),
                                   "bounds": absolute, "links": []})
                for conn in child:
                    if model._is_conn_tag(conn):
                        self.note_links.append((child_id, conn))

            elif model._is_group(child):
                # A Group is visual nesting only: what sits inside it is lost today
                # because the walk hands the parent element straight through.
                entry = {"id": child_id, "name": child.get("name", ""),
                         "bounds": absolute, "members": []}
                self.groups.append(entry)
                self._walk(child, (absolute["x"], absolute["y"]), parent_element_id,
                           entry, parent_diag_id)

            elif model._is_diagram_ref(child):
                ref_target = model._get_diagram_ref_target(child)
                if ref_target:
                    target_view = model.views.get(ref_target)
                    self.references.append({
                        "id": child_id, "view_id": ref_target,
                        "name": target_view.name if target_view else None,
                        "bounds": absolute})

    # --- mutation bookkeeping ---

    def register(self, diag_id: str, elem_id: str, xml: etree._Element,
                 position: tuple[int, int], size: tuple[int, int]) -> None:
        self.diag_of_element[elem_id] = diag_id
        self.element_of_diag[diag_id] = elem_id
        self.xml_of_diag[diag_id] = xml
        self.bounds_of_diag[diag_id] = {"x": position[0], "y": position[1],
                                        "w": size[0], "h": size[1]}
        self.origin_of_diag[diag_id] = position
        parent = xml.getparent()
        parent_diag = parent.get("id", "") if parent is not None else ""
        self.parent_origin_of_diag[diag_id] = self.origin_of_diag.get(parent_diag, (0, 0))

    def forget(self, diag_id: str, elem_id: str) -> None:
        self.diag_of_element.pop(elem_id, None)
        self.element_of_diag.pop(diag_id, None)
        self.xml_of_diag.pop(diag_id, None)
        self.bounds_of_diag.pop(diag_id, None)

    def forget_connection(self, conn_id: str) -> None:
        self.connections.pop(conn_id, None)
        rel_id = self.rel_of_conn.pop(conn_id, None)
        if rel_id and conn_id in self.conns_of_rel.get(rel_id, []):
            self.conns_of_rel[rel_id].remove(conn_id)

    def reposition(self, diag_id: str, op: dict) -> None:
        """Keep the cached geometry current so later operations in the batch see the move.

        Children store coordinates relative to their parent, so moving a box moves
        everything nested inside it. The cache has to follow, or a bendpoint drawn
        later in the same batch would be measured against a stale centre.
        """
        bounds = self.bounds_of_diag.get(diag_id)
        if bounds is None:
            return
        old_x, old_y = bounds["x"], bounds["y"]
        for key in ("x", "y", "w", "h"):
            if op.get(key) is not None:
                bounds[key] = int(op[key])
        self.origin_of_diag[diag_id] = (bounds["x"], bounds["y"])

        delta = (bounds["x"] - old_x, bounds["y"] - old_y)
        if delta != (0, 0):
            self._shift_descendants(diag_id, delta)

    def _shift_descendants(self, diag_id: str, delta: tuple[int, int]) -> None:
        for child_id in self.children_of_diag.get(diag_id, []):
            child_bounds = self.bounds_of_diag.get(child_id)
            if child_bounds is None:
                continue
            child_bounds["x"] += delta[0]
            child_bounds["y"] += delta[1]
            self.origin_of_diag[child_id] = (child_bounds["x"], child_bounds["y"])
            self.parent_origin_of_diag[child_id] = (
                self.parent_origin_of_diag.get(child_id, (0, 0))[0] + delta[0],
                self.parent_origin_of_diag.get(child_id, (0, 0))[1] + delta[1])
            self._shift_descendants(child_id, delta)

    # --- queries ---

    def connection_centres(self, conn_id: str) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
        conn = self.connections.get(conn_id)
        if conn is None:
            return None, None
        source = self.bounds_of_diag.get(conn.get("source", ""))
        target = self.bounds_of_diag.get(conn.get("target", ""))
        return (geometry.centre(source) if source else None,
                geometry.centre(target) if target else None)

    def connections_touching(self, diag_id: str, with_bendpoints: bool = False) -> list[str]:
        found = []
        for conn_id, conn in self.connections.items():
            if diag_id not in (conn.get("source", ""), conn.get("target", "")):
                continue
            if with_bendpoints and not any(
                    isinstance(c.tag, str)
                    and etree.QName(c.tag).localname in ("bendpoint", "bendpoints")
                    for c in conn):
                continue
            found.append(conn_id)
        return found
