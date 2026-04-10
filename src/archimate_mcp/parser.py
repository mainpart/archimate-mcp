"""ArchiMate model parser — base classes, dataclasses, mappings, and shared logic."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from lxml import etree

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


@dataclass
class View:
    id: str
    name: str
    folder_path: str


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

VALID_RELATIONSHIP_TYPES: set[str] = {
    "AccessRelationship",
    "AggregationRelationship",
    "AssignmentRelationship",
    "AssociationRelationship",
    "CompositionRelationship",
    "FlowRelationship",
    "RealizationRelationship",
    "ServingRelationship",
    "SpecializationRelationship",
    "TriggeringRelationship",
    "GroupingRelationship",
}

# Folder type in Archi XML → layer name used in ARCHIMATE_MODEL_PATH detection
FOLDER_TYPE_TO_LAYER: dict[str, str] = {
    "strategy": "strategy",
    "business": "business",
    "application": "application",
    "technology": "technology",
    "motivation": "motivation",
    "implementation_migration": "implementation",
    "other": "other",
}

XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"


def generate_id() -> str:
    return f"id-{uuid.uuid4().hex[:32]}"


def strip_archimate_prefix(xsi_type: str) -> str:
    """'archimate:ApplicationComponent' -> 'ApplicationComponent'"""
    return xsi_type.split(":")[-1] if ":" in xsi_type else xsi_type


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------


class ArchiMateModel(ABC):
    def __init__(self) -> None:
        self.elements: dict[str, Element] = {}
        self.relationships: dict[str, Relationship] = {}
        self.views: dict[str, View] = {}
        self.elements_by_name: dict[str, list[Element]] = defaultdict(list)
        self.elements_by_type: dict[str, list[Element]] = defaultdict(list)
        self.rels_by_source: dict[str, list[Relationship]] = defaultdict(list)
        self.rels_by_target: dict[str, list[Relationship]] = defaultdict(list)
        self._element_to_views: dict[str, list[View]] | None = None

    # --- Index helpers ---

    def _index_element(self, el: Element) -> None:
        self.elements[el.id] = el
        self.elements_by_name[el.name.lower()].append(el)
        self.elements_by_type[el.type].append(el)

    def _index_relationship(self, rel: Relationship) -> None:
        self.relationships[rel.id] = rel
        self.rels_by_source[rel.source_id].append(rel)
        self.rels_by_target[rel.target_id].append(rel)

    # --- Abstract: parsing & persistence ---

    @abstractmethod
    def _parse(self) -> None: ...

    @abstractmethod
    def _get_view_xml(self, view_id: str) -> etree._Element: ...

    @abstractmethod
    def add_model_element(self, name: str, type_: str, documentation: str | None = None,
                          properties: dict[str, str] | None = None) -> Element: ...

    @abstractmethod
    def add_model_relationship(self, type_: str, source_id: str, target_id: str,
                               name: str | None = None) -> Relationship: ...

    @abstractmethod
    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View: ...

    @abstractmethod
    def apply_view_operations(self, view_id: str, operations: list[dict]) -> dict: ...

    @abstractmethod
    def flush(self) -> None: ...

    # --- Format-specific helpers for view parsing ---

    @abstractmethod
    def _get_children_tag(self) -> str: ...

    @abstractmethod
    def _get_source_conn_tag(self) -> str: ...

    @abstractmethod
    def _get_element_ref(self, el: etree._Element) -> str | None: ...

    @abstractmethod
    def _get_rel_ref(self, conn: etree._Element) -> str | None: ...

    @abstractmethod
    def _get_label(self, el: etree._Element) -> str | None: ...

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

    # --- Visual helpers ---

    @staticmethod
    def _read_bounds(el: etree._Element) -> dict[str, int] | None:
        ns = {"archimate": "http://www.archimatetool.com/archimate"}
        bounds = el.find("bounds")
        if bounds is None:
            bounds = el.find("archimate:bounds", ns)
        if bounds is None:
            for child in el:
                if etree.QName(child.tag).localname == "bounds":
                    bounds = child
                    break
        if bounds is None:
            return None
        return {
            "x": int(bounds.get("x", "0")),
            "y": int(bounds.get("y", "0")),
            "width": int(bounds.get("width", "0")),
            "height": int(bounds.get("height", "0")),
        }

    @staticmethod
    def _read_colors(el: etree._Element) -> dict[str, str]:
        colors: dict[str, str] = {}
        for attr in ("fillColor", "lineColor", "fontColor"):
            val = el.get(attr)
            if val:
                colors[attr] = val
        return colors

    @staticmethod
    def _read_bendpoints(conn: etree._Element) -> list[dict[str, int]]:
        bps: list[dict[str, int]] = []
        for child in conn:
            if etree.QName(child.tag).localname in ("bendpoint", "bendpoints"):
                bps.append({
                    "startX": int(child.get("startX", "0")),
                    "startY": int(child.get("startY", "0")),
                    "endX": int(child.get("endX", "0")),
                    "endY": int(child.get("endY", "0")),
                })
        return bps

    # --- Read methods ---

    def list_views(self, folder: str | None = None) -> dict:
        views = list(self.views.values())
        if folder:
            folder_lower = folder.lower()
            views = [v for v in views if folder_lower in v.folder_path.lower()]
        return {
            "views": [{"id": v.id, "name": v.name, "folderPath": v.folder_path} for v in views],
            "count": len(views),
        }

    def get_view_content(self, view_id: str, include_visual: bool = False) -> dict:
        view = self.views.get(view_id)
        if not view:
            return {"error": f"View {view_id} not found"}

        view_xml = self._get_view_xml(view_id)

        # Maps: diagram_id -> element_id, diagram_id -> diagram_xml_element
        diag_to_elem: dict[str, str] = {}
        diag_to_xml: dict[str, etree._Element] = {}
        # All connections collected from all nesting levels
        all_connections: list[etree._Element] = []
        # Note connections (from Notes, no archimateRelationship)
        note_connections: list[tuple[str, etree._Element]] = []  # (note_id, conn_xml)

        result_elements: list[dict] = []
        result_notes: list[dict] = []
        result_groups: list[dict] = []
        result_references: list[dict] = []

        children_tag = self._get_children_tag()
        source_conn_tag = self._get_source_conn_tag()

        def walk(parent_xml: etree._Element, parent_element_id: str | None, parent_group_id: str | None) -> None:
            for child_xml in parent_xml:
                if etree.QName(child_xml.tag).localname not in (children_tag, "child", "children"):
                    continue

                child_id = child_xml.get("id", "")

                if self._is_diagram_object(child_xml):
                    elem_ref = self._get_element_ref(child_xml)
                    if elem_ref:
                        diag_to_elem[child_id] = elem_ref
                        diag_to_xml[child_id] = child_xml

                        elem = self.elements.get(elem_ref)
                        label = self._get_label(child_xml)

                        entry: dict[str, Any] = {
                            "elementId": elem_ref,
                            "name": elem.name if elem else None,
                            "type": elem.type if elem else None,
                            "label": label,
                            "parentId": parent_element_id,
                            "documentation": elem.documentation if elem else None,
                            "properties": dict(elem.properties) if elem else {},
                            "relations": {},
                        }
                        if include_visual:
                            bounds = self._read_bounds(child_xml)
                            colors = self._read_colors(child_xml)
                            visual: dict[str, Any] = {}
                            if bounds:
                                visual.update(bounds)
                            if colors:
                                visual.update(colors)
                            if visual:
                                entry["visual"] = visual

                        result_elements.append(entry)

                        # Collect connections from this diagram object
                        for sc in child_xml:
                            if etree.QName(sc.tag).localname in (source_conn_tag, "sourceConnection", "sourceConnections"):
                                all_connections.append(sc)

                        # Recurse into nested children
                        walk(child_xml, elem_ref, parent_group_id)

                elif self._is_note(child_xml):
                    content = self._get_note_content(child_xml)
                    note_entry: dict[str, Any] = {
                        "id": child_id,
                        "content": content,
                        "relations": [],
                    }
                    if include_visual:
                        bounds = self._read_bounds(child_xml)
                        if bounds:
                            note_entry["visual"] = bounds
                    result_notes.append(note_entry)

                    diag_to_xml[child_id] = child_xml

                    # Collect note connections
                    for sc in child_xml:
                        tag_local = etree.QName(sc.tag).localname
                        if tag_local in (source_conn_tag, "sourceConnection", "sourceConnections"):
                            note_connections.append((child_id, sc))

                elif self._is_group(child_xml):
                    group_entry: dict[str, Any] = {
                        "id": child_id,
                        "name": child_xml.get("name", ""),
                        "parentId": parent_group_id,
                    }
                    if include_visual:
                        bounds = self._read_bounds(child_xml)
                        if bounds:
                            group_entry["visual"] = bounds
                    result_groups.append(group_entry)
                    walk(child_xml, parent_element_id, child_id)

                elif self._is_diagram_ref(child_xml):
                    ref_target = self._get_diagram_ref_target(child_xml)
                    if ref_target:
                        target_view = self.views.get(ref_target)
                        result_references.append({
                            "id": child_id,
                            "targetViewId": ref_target,
                            "targetViewName": target_view.name if target_view else None,
                        })

        walk(view_xml, None, None)

        # Resolve connections and build per-element relations
        elem_relations: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
        # Also track which connections exist by diagram_id for note linking
        diag_id_to_rel: dict[str, Relationship] = {}

        for conn_xml in all_connections:
            rel_ref = self._get_rel_ref(conn_xml)
            if not rel_ref:
                continue
            rel = self.relationships.get(rel_ref)
            if not rel:
                continue

            source_diag_id = conn_xml.get("source", "")
            target_diag_id = conn_xml.get("target", "")
            source_elem_id = diag_to_elem.get(source_diag_id)
            target_elem_id = diag_to_elem.get(target_diag_id)

            conn_id = conn_xml.get("id", "")
            diag_id_to_rel[conn_id] = rel

            source_elem = self.elements.get(source_elem_id) if source_elem_id else None
            target_elem = self.elements.get(target_elem_id) if target_elem_id else None

            rel_entry: dict[str, Any] = {
                "id": rel.id,
                "name": rel.name,
                "direction": "outgoing",
                "targetName": target_elem.name if target_elem else None,
            }

            if include_visual:
                bps = self._read_bendpoints(conn_xml)
                if bps:
                    rel_entry["visual"] = {"bendpoints": bps}

            if source_elem_id:
                elem_relations[source_elem_id][rel.type].append(rel_entry)

            if target_elem_id:
                incoming_entry = dict(rel_entry)
                incoming_entry["direction"] = "incoming"
                incoming_entry["targetName"] = source_elem.name if source_elem else None
                elem_relations[target_elem_id][rel.type].append(incoming_entry)

        # Assign relations to elements
        for entry in result_elements:
            eid = entry["elementId"]
            if eid in elem_relations:
                entry["relations"] = dict(elem_relations[eid])

        # Resolve note connections
        for note_id, conn_xml in note_connections:
            target_diag_id = conn_xml.get("target", "")
            # Target can be a DiagramObject (-> element) or a Connection (-> relationship)
            target_elem_id = diag_to_elem.get(target_diag_id)
            if target_elem_id:
                elem = self.elements.get(target_elem_id)
                for note_entry in result_notes:
                    if note_entry["id"] == note_id:
                        note_entry["relations"].append({
                            "id": target_elem_id,
                            "type": elem.type if elem else None,
                            "name": elem.name if elem else None,
                        })
                        break
                # Add note reference to element's relations
                if target_elem_id in elem_relations or any(e["elementId"] == target_elem_id for e in result_elements):
                    for entry in result_elements:
                        if entry["elementId"] == target_elem_id:
                            entry["relations"].setdefault("note", []).append({"id": note_id})
                            break
            else:
                # Target might be a connection
                target_rel = diag_id_to_rel.get(target_diag_id)
                if target_rel:
                    for note_entry in result_notes:
                        if note_entry["id"] == note_id:
                            note_entry["relations"].append({
                                "id": target_rel.id,
                                "type": target_rel.type,
                                "name": target_rel.name,
                            })
                            break

        return {
            "id": view.id,
            "name": view.name,
            "folderPath": view.folder_path,
            "elements": result_elements,
            "notes": result_notes,
            "groups": result_groups,
            "references": result_references,
        }

    def _build_element_to_views(self) -> None:
        if self._element_to_views is not None:
            return
        self._element_to_views = defaultdict(list)
        for view in self.views.values():
            try:
                view_xml = self._get_view_xml(view.id)
            except Exception:
                continue
            self._collect_element_ids_from_view(view_xml, view)

    def _collect_element_ids_from_view(self, xml_el: etree._Element, view: View) -> None:
        children_tag = self._get_children_tag()
        for child in xml_el:
            tag_local = etree.QName(child.tag).localname
            if tag_local not in (children_tag, "child", "children"):
                continue
            if self._is_diagram_object(child):
                elem_ref = self._get_element_ref(child)
                if elem_ref and self._element_to_views is not None:
                    # Avoid duplicates
                    if not any(v.id == view.id for v in self._element_to_views[elem_ref]):
                        self._element_to_views[elem_ref].append(view)
                self._collect_element_ids_from_view(child, view)
            elif self._is_group(child):
                self._collect_element_ids_from_view(child, view)

    def get_element_detail(self, element_id: str | None = None, name: str | None = None) -> dict:
        if element_id:
            elem = self.elements.get(element_id)
            if not elem:
                return {"error": f"Element {element_id} not found"}
            elements = [elem]
        elif name:
            elements = [e for e in self.elements.values() if e.name == name]
            if not elements:
                return {"error": f"No element with name '{name}'"}
        else:
            return {"error": "Provide elementId or name"}

        if len(elements) == 1:
            return self._format_element_detail(elements[0])

        return {"elements": [self._format_element_detail(e) for e in elements]}

    def _format_element_detail(self, elem: Element) -> dict:
        self._build_element_to_views()

        outgoing: dict[str, list[dict]] = defaultdict(list)
        for rel in self.rels_by_source.get(elem.id, []):
            target = self.elements.get(rel.target_id)
            outgoing[rel.type].append({
                "id": rel.id,
                "name": rel.name,
                "documentation": rel.documentation,
                "targetId": rel.target_id,
                "targetName": target.name if target else None,
                "targetType": target.type if target else None,
            })

        incoming: dict[str, list[dict]] = defaultdict(list)
        for rel in self.rels_by_target.get(elem.id, []):
            source = self.elements.get(rel.source_id)
            incoming[rel.type].append({
                "id": rel.id,
                "name": rel.name,
                "documentation": rel.documentation,
                "sourceId": rel.source_id,
                "sourceName": source.name if source else None,
                "sourceType": source.type if source else None,
            })

        views_list = []
        if self._element_to_views:
            for v in self._element_to_views.get(elem.id, []):
                views_list.append({"id": v.id, "name": v.name})

        result: dict[str, Any] = {
            "elementId": elem.id,
            "name": elem.name,
            "type": elem.type,
            "layer": elem.layer,
            "documentation": elem.documentation,
            "folderPath": elem.folder_path,
            "properties": dict(elem.properties),
            "relations": {},
            "views": views_list,
        }
        if outgoing:
            result["relations"]["outgoing"] = dict(outgoing)
        if incoming:
            result["relations"]["incoming"] = dict(incoming)
        return result

    def search_elements(self, query: str, element_type: str | None = None,
                        layer: str | None = None, limit: int = 50) -> dict:
        query_lower = query.lower()
        results: list[dict] = []
        total = 0
        for elem in self.elements.values():
            if query_lower not in elem.name.lower():
                continue
            if element_type and elem.type != element_type:
                continue
            if layer and elem.layer != layer:
                continue
            total += 1
            if len(results) < limit:
                results.append({
                    "elementId": elem.id,
                    "name": elem.name,
                    "type": elem.type,
                    "layer": elem.layer,
                })
        return {"results": results, "count": len(results), "totalMatches": total}
