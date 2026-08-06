"""Parser for the single-file .archimate format."""

from __future__ import annotations

import os
from pathlib import Path

from lxml import etree

from archimate_mcp.parser import (
    ACCESS_CODES,
    ACCESS_TYPES,
    ELEMENT_LAYER,
    LAYER_TO_FOLDER_TYPE,
    VALID_RELATIONSHIP_TYPES,
    VIEW_KINDS,
    XSI_TYPE,
    ArchiMateModel,
    Element,
    OperationError,
    Relationship,
    View,
    generate_id,
    strip_archimate_prefix,
)
from archimate_mcp.xmlio import indent_new_nodes, remove_child, render


class SingleFileModel(ArchiMateModel):
    def __init__(self, file_path: str) -> None:
        super().__init__()
        self._file_path = file_path
        self._tree: etree._ElementTree | None = None
        self._root: etree._Element | None = None
        self._view_xml_elements: dict[str, etree._Element] = {}
        self._element_xml: dict[str, etree._Element] = {}
        self.reload()

    # --- Freshness ---

    def _source_stamp(self) -> tuple:
        try:
            st = os.stat(self._file_path)
        except OSError:
            return ()
        return (st.st_mtime_ns, st.st_size)

    def _clear_xml_caches(self) -> None:
        self._view_xml_elements = {}
        self._element_xml = {}

    # --- Parsing ---

    def _parse(self) -> None:
        self._tree = etree.parse(self._file_path)
        self._root = self._tree.getroot()
        for folder in self._root.findall("folder"):
            self._parse_folder(folder, [])

    def _parse_folder(self, folder_el: etree._Element, path_parts: list[str]) -> None:
        folder_name = folder_el.get("name", "")
        current_path = path_parts + [folder_name] if folder_name else path_parts

        for child in folder_el:
            if not isinstance(child.tag, str):
                continue
            tag = etree.QName(child.tag).localname

            if tag == "folder":
                self._parse_folder(child, current_path)
                continue
            if tag != "element":
                continue

            short_type = strip_archimate_prefix(child.get(XSI_TYPE, ""))
            elem_id = child.get("id", "")
            elem_name = child.get("name", "")
            if not elem_id:
                continue

            source, target = child.get("source"), child.get("target")

            if source and target and short_type in VALID_RELATIONSHIP_TYPES:
                doc, props = self._extract_doc_and_props(child)
                access = child.get("accessType")
                self._index_relationship(Relationship(
                    id=elem_id, type=short_type, name=elem_name or None,
                    source_id=source, target_id=target, documentation=doc, properties=props,
                    access_type=ACCESS_TYPES.get(access or "", None) if access else None,
                ))
            elif short_type in VIEW_KINDS:
                view = View(id=elem_id, name=elem_name, folder_path="/".join(current_path),
                            kind=VIEW_KINDS[short_type])
                self.views[view.id] = view
                self._view_xml_elements[view.id] = child
            elif short_type in ELEMENT_LAYER:
                doc, props = self._extract_doc_and_props(child)
                self._index_element(Element(
                    id=elem_id, name=elem_name, type=short_type,
                    layer=ELEMENT_LAYER[short_type], documentation=doc,
                    properties=props, folder_path="/".join(current_path),
                ))
                self._element_xml[elem_id] = child

    @staticmethod
    def _extract_doc_and_props(el: etree._Element) -> tuple[str | None, dict[str, str]]:
        doc_el = el.find("documentation")
        doc = doc_el.text if doc_el is not None and doc_el.text else None
        props = {p.get("key", ""): p.get("value", "") for p in el.findall("property") if p.get("key")}
        return doc, props

    # --- View XML access ---

    def _get_view_xml(self, view_id: str) -> etree._Element:
        xml = self._view_xml_elements.get(view_id)
        if xml is None:
            raise KeyError(f"View XML not found: {view_id}")
        return xml

    # --- Format-specific read helpers ---

    def _get_children_tag(self) -> str:
        return "child"

    def _get_source_conn_tag(self) -> str:
        return "sourceConnection"

    def _get_element_ref(self, el: etree._Element) -> str | None:
        return el.get("archimateElement")

    def _get_rel_ref(self, conn: etree._Element) -> str | None:
        return conn.get("archimateRelationship")

    def _get_label(self, el: etree._Element) -> str | None:
        for feat in el.findall("feature"):
            if feat.get("name") == "labelExpression":
                return feat.get("value") or None
        return None

    def _set_label(self, el: etree._Element, label: str | None) -> None:
        for feat in el.findall("feature"):
            if feat.get("name") == "labelExpression":
                if label:
                    feat.set("value", label)
                else:
                    remove_child(el, feat)
                return
        if label:
            feat = etree.SubElement(el, "feature")
            feat.set("name", "labelExpression")
            feat.set("value", label)

    def _get_note_content(self, el: etree._Element) -> str:
        content_el = el.find("content")
        return content_el.text if content_el is not None and content_el.text else ""

    def _is_diagram_object(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return ("DiagramObject" in xsi and "Note" not in xsi
                and "Group" not in xsi and "Reference" not in xsi)

    def _is_note(self, el: etree._Element) -> bool:
        return "Note" in el.get(XSI_TYPE, "")

    def _is_group(self, el: etree._Element) -> bool:
        return el.get(XSI_TYPE, "").endswith("Group")

    def _is_diagram_ref(self, el: etree._Element) -> bool:
        return "DiagramModelReference" in el.get(XSI_TYPE, "")

    def _get_diagram_ref_target(self, el: etree._Element) -> str | None:
        return el.get("model")

    # --- Format-specific write primitives ---

    def _create_child_element(self, parent: etree._Element, element_id: str,
                              x: int, y: int, w: int, h: int,
                              label: str | None = None) -> etree._Element:
        child = etree.SubElement(parent, "child")
        child.set(XSI_TYPE, "archimate:DiagramObject")
        child.set("archimateElement", element_id)
        bounds = etree.SubElement(child, "bounds")
        bounds.set("x", str(x)); bounds.set("y", str(y))
        bounds.set("width", str(w)); bounds.set("height", str(h))
        if label:
            self._set_label(child, label)
        return child

    def _create_child_connection(self, parent: etree._Element, rel: Relationship,
                                 source_diag_id: str, target_diag_id: str) -> etree._Element:
        conn = etree.SubElement(parent, "sourceConnection")
        conn.set(XSI_TYPE, "archimate:Connection")
        conn.set("id", generate_id())
        conn.set("source", source_diag_id)
        conn.set("target", target_diag_id)
        conn.set("archimateRelationship", rel.id)
        return conn

    def _create_child_note(self, parent: etree._Element, content: str) -> etree._Element:
        note = etree.SubElement(parent, "child")
        note.set(XSI_TYPE, "archimate:Note")
        note.set("id", generate_id())
        note.set("textAlignment", "1")
        bounds = etree.SubElement(note, "bounds")
        bounds.set("x", "10"); bounds.set("y", "10")
        bounds.set("width", "200"); bounds.set("height", "80")
        content_el = etree.SubElement(note, "content")
        content_el.text = content
        return note

    def _create_child_group(self, parent: etree._Element, name: str) -> etree._Element:
        group = etree.SubElement(parent, "child")
        group.set(XSI_TYPE, "archimate:Group")
        group.set("id", generate_id())
        group.set("name", name)
        group.set("textAlignment", "1")
        bounds = etree.SubElement(group, "bounds")
        bounds.set("x", "10"); bounds.set("y", "10")
        bounds.set("width", "400"); bounds.set("height", "300")
        return group

    def _create_note_link(self, note_xml: etree._Element, note_id: str,
                          target_diag_id: str) -> None:
        conn = etree.SubElement(note_xml, "sourceConnection")
        conn.set("id", generate_id())
        conn.set("source", note_id)
        conn.set("target", target_diag_id)

    # --- Model-level write ---

    def add_model_element(self, name: str, type_: str, documentation: str | None = None,
                          properties: dict[str, str] | None = None) -> Element:
        if type_ not in ELEMENT_LAYER:
            raise OperationError("bad_request", f"Invalid element type: {type_}",
                                 f"Valid: {', '.join(sorted(ELEMENT_LAYER))}")

        layer = ELEMENT_LAYER[type_]
        elem_id = generate_id()
        elem = Element(id=elem_id, name=name, type=type_, layer=layer,
                       documentation=documentation, properties=properties or {})

        folder = self._find_folder_by_type(LAYER_TO_FOLDER_TYPE.get(layer, layer))
        if folder is None:
            raise OperationError("write_failed", f"No {layer} folder in the model")
        elem.folder_path = folder.get("name", "")

        xml_el = etree.SubElement(folder, "element")
        xml_el.set(XSI_TYPE, f"archimate:{type_}")
        xml_el.set("name", name)
        xml_el.set("id", elem_id)
        self._write_doc_and_props(xml_el, documentation, properties)

        self._index_element(elem)
        self._element_xml[elem_id] = xml_el
        self._invalidate_derived()
        return elem

    def update_model_element(self, element: Element, name: str | None = None,
                             documentation: str | None = None,
                             properties: dict[str, str] | None = None) -> None:
        xml_el = self._element_xml.get(element.id)
        if xml_el is None:
            raise OperationError("not_found", f"No XML for element {element.id}")

        if name is not None:
            xml_el.set("name", name)
            element.name = name
        if documentation is not None:
            doc_el = xml_el.find("documentation")
            if documentation:
                if doc_el is None:
                    doc_el = etree.SubElement(xml_el, "documentation")
                doc_el.text = documentation
            elif doc_el is not None:
                remove_child(xml_el, doc_el)
            element.documentation = documentation or None
        if properties is not None:
            for prop in xml_el.findall("property"):
                remove_child(xml_el, prop)
            merged = {**element.properties, **properties}
            merged = {k: v for k, v in merged.items() if v != ""}
            for key, value in merged.items():
                prop = etree.SubElement(xml_el, "property")
                prop.set("key", key)
                if value:
                    prop.set("value", value)
            element.properties = merged
        self._invalidate_derived()

    def delete_model_element(self, element: Element) -> None:
        xml_el = self._element_xml.get(element.id)
        if xml_el is None:
            raise OperationError("not_found", f"No XML for element {element.id}")
        parent = xml_el.getparent()
        if parent is not None:
            remove_child(parent, xml_el)
        self._element_xml.pop(element.id, None)
        self.elements.pop(element.id, None)
        self.elements_by_name[element.name.lower()] = [
            e for e in self.elements_by_name[element.name.lower()] if e.id != element.id]
        self.elements_by_type[element.type] = [
            e for e in self.elements_by_type[element.type] if e.id != element.id]
        self._invalidate_derived()

    def add_model_relationship(self, type_: str, source_id: str, target_id: str,
                               name: str | None = None,
                               access_type: str | None = None) -> Relationship:
        if type_ not in VALID_RELATIONSHIP_TYPES:
            raise OperationError("bad_request", f"Invalid relationship type: {type_}",
                                 f"Valid: {', '.join(sorted(VALID_RELATIONSHIP_TYPES))}")

        rel_id = generate_id()
        rel = Relationship(id=rel_id, type=type_, name=name, source_id=source_id,
                           target_id=target_id, access_type=access_type)

        folder = self._find_folder_by_type("relations")
        if folder is None:
            raise OperationError("write_failed", "No relations folder in the model")

        xml_el = etree.SubElement(folder, "element")
        xml_el.set(XSI_TYPE, f"archimate:{type_}")
        xml_el.set("id", rel_id)
        if name:
            xml_el.set("name", name)
        if access_type and type_ == "AccessRelationship":
            code = ACCESS_CODES.get(access_type)
            if code is None:
                raise OperationError("bad_request", f"Unknown accessType: {access_type}",
                                     f"Valid: {', '.join(ACCESS_CODES)}")
            if code != "0":
                xml_el.set("accessType", code)
        xml_el.set("source", source_id)
        xml_el.set("target", target_id)

        self._index_relationship(rel)
        self._invalidate_derived()
        return rel

    def delete_model_relationship(self, rel: Relationship) -> None:
        folder = self._find_folder_by_type("relations")
        xml_el = None
        if folder is not None:
            for candidate in folder.iter("element"):
                if candidate.get("id") == rel.id:
                    xml_el = candidate
                    break
        if xml_el is not None:
            parent = xml_el.getparent()
            if parent is not None:
                remove_child(parent, xml_el)
        self.relationships.pop(rel.id, None)
        self.rels_by_source[rel.source_id] = [
            r for r in self.rels_by_source[rel.source_id] if r.id != rel.id]
        self.rels_by_target[rel.target_id] = [
            r for r in self.rels_by_target[rel.target_id] if r.id != rel.id]
        self._invalidate_derived()

    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View:
        folder = self._find_folder_by_type("diagrams")
        if folder is None:
            raise OperationError("write_failed", "No diagrams folder in the model")
        if folder_path:
            folder = self._ensure_folder_path(folder, folder_path)

        view_id = generate_id()
        view = View(id=view_id, name=name, folder_path=folder_path or folder.get("name", "Views"))
        xml_el = etree.SubElement(folder, "element")
        xml_el.set(XSI_TYPE, "archimate:ArchimateDiagramModel")
        xml_el.set("name", name)
        xml_el.set("id", view_id)

        self.views[view_id] = view
        self._view_xml_elements[view_id] = xml_el
        self._invalidate_derived()
        return view

    def delete_view_from_model(self, view: View) -> None:
        xml_el = self._view_xml_elements.get(view.id)
        if xml_el is None:
            raise OperationError("not_found", f"No XML for view {view.id}")
        parent = xml_el.getparent()
        if parent is not None:
            remove_child(parent, xml_el)
        self._view_xml_elements.pop(view.id, None)
        self.views.pop(view.id, None)
        self._invalidate_derived()

    # --- helpers ---

    def _write_doc_and_props(self, xml_el: etree._Element, documentation: str | None,
                             properties: dict[str, str] | None) -> None:
        if documentation:
            doc_el = etree.SubElement(xml_el, "documentation")
            doc_el.text = documentation
        for key, value in (properties or {}).items():
            prop = etree.SubElement(xml_el, "property")
            prop.set("key", key)
            if value:
                prop.set("value", value)

    def _find_folder_by_type(self, folder_type: str) -> etree._Element | None:
        if self._root is None:
            return None
        for folder in self._root.findall("folder"):
            if folder.get("type") == folder_type:
                return folder
        return None

    def _ensure_folder_path(self, root_folder: etree._Element, path: str) -> etree._Element:
        """Walk (and create) a nested folder path like 'Views/landscapes'."""
        current = root_folder
        parts = [p for p in path.split("/") if p]
        if parts and parts[0] == current.get("name"):
            parts = parts[1:]
        for part in parts:
            found = None
            for child in current:
                if (isinstance(child.tag, str)
                        and etree.QName(child.tag).localname == "folder"
                        and child.get("name") == part):
                    found = child
                    break
            if found is None:
                found = etree.SubElement(current, "folder")
                found.set("name", part)
                found.set("id", generate_id())
            current = found
        return current

    def _invalidate_derived(self) -> None:
        self._element_to_views = None
        self._ref_index = None

    # --- Persistence ---

    def flush(self) -> None:
        if self._root is None:
            return
        self.assert_unchanged()
        indent_new_nodes(self._root)
        Path(self._file_path).write_bytes(render(self._root))
        self._loaded_stamp = self._source_stamp()
