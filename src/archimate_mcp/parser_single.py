"""Parser for single-file .archimate format."""

from __future__ import annotations

from lxml import etree

from archimate_mcp.parser import (
    ELEMENT_LAYER,
    VALID_RELATIONSHIP_TYPES,
    XSI_TYPE,
    ArchiMateModel,
    Element,
    Relationship,
    View,
    generate_id,
    strip_archimate_prefix,
)


class SingleFileModel(ArchiMateModel):
    def __init__(self, file_path: str) -> None:
        super().__init__()
        self._file_path = file_path
        self._tree: etree._ElementTree | None = None
        self._root: etree._Element | None = None
        self._view_xml_elements: dict[str, etree._Element] = {}
        self._parse()

    def _parse(self) -> None:
        self._tree = etree.parse(self._file_path)
        self._root = self._tree.getroot()

        # Parse profiles (not used in output but parsed for completeness)
        for tag in ("profile", "{http://www.archimatetool.com/archimate}profile"):
            for profile in self._root.iter(tag):
                pass  # profiles parsed but not exposed

        for folder in self._root.findall("folder"):
            self._parse_folder(folder, [])

    def _parse_folder(self, folder_el: etree._Element, path_parts: list[str]) -> None:
        folder_name = folder_el.get("name", "")
        current_path = path_parts + [folder_name] if folder_name else path_parts

        for child in folder_el:
            tag = etree.QName(child.tag).localname

            if tag == "folder":
                self._parse_folder(child, current_path)
            elif tag == "element":
                xsi_type = child.get(XSI_TYPE, "")
                short_type = strip_archimate_prefix(xsi_type)
                elem_id = child.get("id", "")
                elem_name = child.get("name", "")
                if not elem_id:
                    continue

                source = child.get("source")
                target = child.get("target")

                if source and target and short_type in VALID_RELATIONSHIP_TYPES:
                    doc_el = child.find("documentation")
                    doc = doc_el.text if doc_el is not None and doc_el.text else None
                    props = {p.get("key", ""): p.get("value", "") for p in child.findall("property") if p.get("key")}
                    self._index_relationship(Relationship(
                        id=elem_id, type=short_type, name=elem_name or None,
                        source_id=source, target_id=target, documentation=doc, properties=props,
                    ))
                elif short_type == "ArchimateDiagramModel":
                    view = View(id=elem_id, name=elem_name, folder_path="/".join(current_path))
                    self.views[view.id] = view
                    self._view_xml_elements[view.id] = child
                elif short_type in ELEMENT_LAYER:
                    doc_el = child.find("documentation")
                    doc = doc_el.text if doc_el is not None and doc_el.text else None
                    props = {p.get("key", ""): p.get("value", "") for p in child.findall("property") if p.get("key")}
                    self._index_element(Element(
                        id=elem_id, name=elem_name, type=short_type,
                        layer=ELEMENT_LAYER[short_type], documentation=doc,
                        properties=props, folder_path="/".join(current_path),
                    ))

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
                val = feat.get("value", "")
                return val.replace("&#xA;", "\n") if val else None
        return None

    def _get_note_content(self, el: etree._Element) -> str:
        content_el = el.find("content")
        return content_el.text if content_el is not None and content_el.text else ""

    def _is_diagram_object(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramObject" in xsi and "Note" not in xsi and "Group" not in xsi and "Reference" not in xsi

    def _is_note(self, el: etree._Element) -> bool:
        return "Note" in el.get(XSI_TYPE, "")

    def _is_group(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return xsi.endswith(":Group") or xsi.endswith("Group")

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
            feat = etree.SubElement(child, "feature")
            feat.set("name", "labelExpression")
            feat.set("value", label)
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
            raise ValueError(f"Invalid element type: {type_}")

        layer = ELEMENT_LAYER[type_]
        elem_id = generate_id()
        elem = Element(id=elem_id, name=name, type=type_, layer=layer,
                       documentation=documentation, properties=properties or {})
        self._index_element(elem)

        if self._root is not None:
            folder = self._find_layer_folder(layer)
            if folder is not None:
                xml_el = etree.SubElement(folder, "element")
                xml_el.set(XSI_TYPE, f"archimate:{type_}")
                xml_el.set("name", name)
                xml_el.set("id", elem_id)
                if documentation:
                    doc_el = etree.SubElement(xml_el, "documentation")
                    doc_el.text = documentation
                for k, v in (properties or {}).items():
                    prop_el = etree.SubElement(xml_el, "property")
                    prop_el.set("key", k)
                    if v:
                        prop_el.set("value", v)
        return elem

    def _find_layer_folder(self, layer: str) -> etree._Element | None:
        if self._root is None:
            return None
        type_map = {"strategy": "strategy", "business": "business", "application": "application",
                    "technology": "technology", "motivation": "motivation",
                    "implementation": "implementation_migration", "other": "other"}
        folder_type = type_map.get(layer, layer)
        for folder in self._root.findall("folder"):
            if folder.get("type") == folder_type:
                return folder
        return None

    def add_model_relationship(self, type_: str, source_id: str, target_id: str,
                               name: str | None = None) -> Relationship:
        if type_ not in VALID_RELATIONSHIP_TYPES:
            raise ValueError(f"Invalid relationship type: {type_}")

        rel_id = generate_id()
        rel = Relationship(id=rel_id, type=type_, name=name, source_id=source_id, target_id=target_id)
        self._index_relationship(rel)

        if self._root is not None:
            for folder in self._root.findall("folder"):
                if folder.get("type") == "relations":
                    xml_el = etree.SubElement(folder, "element")
                    xml_el.set(XSI_TYPE, f"archimate:{type_}")
                    xml_el.set("id", rel_id)
                    if name:
                        xml_el.set("name", name)
                    xml_el.set("source", source_id)
                    xml_el.set("target", target_id)
                    break
        return rel

    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View:
        view_id = generate_id()
        view = View(id=view_id, name=name, folder_path=folder_path or "Views")
        self.views[view_id] = view

        if self._root is not None:
            for folder in self._root.findall("folder"):
                if folder.get("type") == "diagrams":
                    xml_el = etree.SubElement(folder, "element")
                    xml_el.set(XSI_TYPE, "archimate:ArchimateDiagramModel")
                    xml_el.set("name", name)
                    xml_el.set("id", view_id)
                    self._view_xml_elements[view_id] = xml_el
                    break
        return view

    def flush(self) -> None:
        if self._tree is not None:
            self._tree.write(self._file_path, xml_declaration=True, encoding="UTF-8", pretty_print=True)
