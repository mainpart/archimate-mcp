"""Parser for single-file .archimate format."""

from __future__ import annotations

from typing import Any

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

NS = {"archimate": "http://www.archimatetool.com/archimate"}


class SingleFileModel(ArchiMateModel):
    def __init__(self, file_path: str) -> None:
        super().__init__()
        self._file_path = file_path
        self._tree: etree._ElementTree | None = None
        self._root: etree._Element | None = None
        self._view_xml_elements: dict[str, etree._Element] = {}
        self._profiles: dict[str, str] = {}  # profile_id -> profile_name
        self._parse()

    def _parse(self) -> None:
        self._tree = etree.parse(self._file_path)
        self._root = self._tree.getroot()

        # Parse profiles
        for profile in self._root.iter("{http://www.archimatetool.com/archimate}profile"):
            pid = profile.get("id", "")
            pname = profile.get("name", "")
            if pid:
                self._profiles[pid] = pname

        # Also try top-level <profile> without namespace
        for profile in self._root.findall("profile"):
            pid = profile.get("id", "")
            pname = profile.get("name", "")
            if pid:
                self._profiles[pid] = pname

        # Parse folders
        for folder in self._root.findall("folder"):
            self._parse_folder(folder, [])

    def _parse_folder(self, folder_el: etree._Element, path_parts: list[str]) -> None:
        folder_name = folder_el.get("name", "")
        folder_type = folder_el.get("type", "")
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

                # Check if it's a relationship
                source = child.get("source")
                target = child.get("target")

                if source and target:
                    # It's a relationship
                    if short_type in VALID_RELATIONSHIP_TYPES:
                        doc = None
                        doc_el = child.find("documentation")
                        if doc_el is not None and doc_el.text:
                            doc = doc_el.text

                        props: dict[str, str] = {}
                        for prop in child.findall("property"):
                            key = prop.get("key", "")
                            val = prop.get("value", "")
                            if key:
                                props[key] = val

                        rel = Relationship(
                            id=elem_id,
                            type=short_type,
                            name=elem_name or None,
                            source_id=source,
                            target_id=target,
                            documentation=doc,
                            properties=props,
                        )
                        self._index_relationship(rel)

                elif short_type == "ArchimateDiagramModel":
                    # It's a view/diagram
                    view = View(
                        id=elem_id,
                        name=elem_name,
                        folder_path="/".join(current_path),
                    )
                    self.views[view.id] = view
                    self._view_xml_elements[view.id] = child

                elif short_type in ELEMENT_LAYER:
                    # It's a model element
                    doc = None
                    doc_el = child.find("documentation")
                    if doc_el is not None and doc_el.text:
                        doc = doc_el.text

                    props = {}
                    for prop in child.findall("property"):
                        key = prop.get("key", "")
                        val = prop.get("value", "")
                        if key:
                            props[key] = val

                    elem = Element(
                        id=elem_id,
                        name=elem_name,
                        type=short_type,
                        layer=ELEMENT_LAYER[short_type],
                        documentation=doc,
                        properties=props,
                        folder_path="/".join(current_path),
                    )
                    self._index_element(elem)

    # --- View XML access ---

    def _get_view_xml(self, view_id: str) -> etree._Element:
        xml = self._view_xml_elements.get(view_id)
        if xml is None:
            raise KeyError(f"View XML not found: {view_id}")
        return xml

    # --- Format-specific helpers ---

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
        if content_el is not None and content_el.text:
            return content_el.text
        return ""

    def _is_diagram_object(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramObject" in xsi and "Note" not in xsi and "Group" not in xsi and "Reference" not in xsi

    def _is_note(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "Note" in xsi

    def _is_group(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return xsi.endswith(":Group") or xsi.endswith("Group")

    def _is_diagram_ref(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramModelReference" in xsi

    def _get_diagram_ref_target(self, el: etree._Element) -> str | None:
        return el.get("model")

    # --- Write methods ---

    def add_model_element(self, name: str, type_: str, documentation: str | None = None,
                          properties: dict[str, str] | None = None) -> Element:
        if type_ not in ELEMENT_LAYER:
            raise ValueError(f"Invalid element type: {type_}")

        layer = ELEMENT_LAYER[type_]
        elem_id = generate_id()

        elem = Element(
            id=elem_id,
            name=name,
            type=type_,
            layer=layer,
            documentation=documentation,
            properties=properties or {},
            folder_path="",
        )
        self._index_element(elem)

        # Create XML element and add to appropriate folder
        if self._root is not None:
            target_folder = self._find_layer_folder(layer)
            if target_folder is not None:
                xml_el = etree.SubElement(target_folder, "element")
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
        # Map layer name back to folder type
        layer_to_folder_type = {v: k for k, v in {
            "strategy": "strategy", "business": "business", "application": "application",
            "technology": "technology", "motivation": "motivation",
            "implementation": "implementation_migration", "other": "other",
        }.items()}
        folder_type = layer_to_folder_type.get(layer, layer)
        for folder in self._root.findall("folder"):
            if folder.get("type") == folder_type:
                return folder
        return None

    def add_model_relationship(self, type_: str, source_id: str, target_id: str,
                               name: str | None = None) -> Relationship:
        if type_ not in VALID_RELATIONSHIP_TYPES:
            raise ValueError(f"Invalid relationship type: {type_}")

        rel_id = generate_id()
        rel = Relationship(
            id=rel_id,
            type=type_,
            name=name,
            source_id=source_id,
            target_id=target_id,
        )
        self._index_relationship(rel)

        if self._root is not None:
            relations_folder = None
            for folder in self._root.findall("folder"):
                if folder.get("type") == "relations":
                    relations_folder = folder
                    break
            if relations_folder is not None:
                xml_el = etree.SubElement(relations_folder, "element")
                xml_el.set(XSI_TYPE, f"archimate:{type_}")
                xml_el.set("id", rel_id)
                if name:
                    xml_el.set("name", name)
                xml_el.set("source", source_id)
                xml_el.set("target", target_id)

        return rel

    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View:
        view_id = generate_id()
        view = View(id=view_id, name=name, folder_path=folder_path or "Views")
        self.views[view_id] = view

        if self._root is not None:
            diagrams_folder = None
            for folder in self._root.findall("folder"):
                if folder.get("type") == "diagrams":
                    diagrams_folder = folder
                    break
            if diagrams_folder is not None:
                xml_el = etree.SubElement(diagrams_folder, "element")
                xml_el.set(XSI_TYPE, "archimate:ArchimateDiagramModel")
                xml_el.set("name", name)
                xml_el.set("id", view_id)
                self._view_xml_elements[view_id] = xml_el

        return view

    def apply_view_operations(self, view_id: str, operations: list[dict]) -> dict:
        view_xml = self._view_xml_elements.get(view_id)
        if view_xml is None:
            return {"error": f"View {view_id} not found"}

        applied = 0
        errors: list[str] = []

        # Build diagram_id -> element_id mapping for this view
        diag_to_elem: dict[str, str] = {}
        elem_to_diag: dict[str, str] = {}
        self._build_diag_mapping(view_xml, diag_to_elem, elem_to_diag)

        for op_data in operations:
            try:
                op = op_data.get("op", "")
                op_type = op_data.get("type", "")

                if op == "add":
                    if op_type == "element":
                        self._op_add_element(view_xml, op_data, elem_to_diag, diag_to_elem)
                    elif op_type == "connection":
                        self._op_add_connection(view_xml, op_data, elem_to_diag, diag_to_elem)
                    elif op_type == "note":
                        self._op_add_note(view_xml, op_data, elem_to_diag)
                    elif op_type == "group":
                        self._op_add_group(view_xml, op_data)
                    else:
                        errors.append(f"Unknown add type: {op_type}")
                        continue
                elif op == "remove":
                    if op_type == "element":
                        self._op_remove_element(view_xml, op_data, elem_to_diag, diag_to_elem)
                    elif op_type == "connection":
                        self._op_remove_connection(view_xml, op_data, elem_to_diag)
                    elif op_type == "note":
                        self._op_remove_note(view_xml, op_data)
                    elif op_type == "group":
                        self._op_remove_group(view_xml, op_data)
                    else:
                        errors.append(f"Unknown remove type: {op_type}")
                        continue
                else:
                    errors.append(f"Unknown op: {op}")
                    continue

                applied += 1
            except Exception as e:
                errors.append(str(e))

        return {"operationsApplied": applied, "errors": errors}

    def _build_diag_mapping(self, xml_el: etree._Element, diag_to_elem: dict[str, str],
                            elem_to_diag: dict[str, str]) -> None:
        for child in xml_el:
            tag = etree.QName(child.tag).localname
            if tag != "child":
                continue
            if self._is_diagram_object(child):
                diag_id = child.get("id", "")
                elem_ref = self._get_element_ref(child)
                if diag_id and elem_ref:
                    diag_to_elem[diag_id] = elem_ref
                    elem_to_diag[elem_ref] = diag_id
                self._build_diag_mapping(child, diag_to_elem, elem_to_diag)

    def _op_add_element(self, view_xml: etree._Element, op: dict,
                        elem_to_diag: dict[str, str], diag_to_elem: dict[str, str]) -> None:
        elem_id = op.get("elementId", "")
        if not elem_id or elem_id not in self.elements:
            raise ValueError(f"Element not found: {elem_id}")

        parent_id = op.get("parentId")
        parent_xml = view_xml
        if parent_id:
            parent_diag_id = elem_to_diag.get(parent_id)
            if parent_diag_id:
                # Find the parent diagram object XML
                found = self._find_diag_obj_xml(view_xml, parent_diag_id)
                if found is not None:
                    parent_xml = found

        diag_id = generate_id()
        child_el = etree.SubElement(parent_xml, "child")
        child_el.set(XSI_TYPE, "archimate:DiagramObject")
        child_el.set("id", diag_id)
        child_el.set("archimateElement", elem_id)

        bounds = etree.SubElement(child_el, "bounds")
        bounds.set("x", str(op.get("x", 10)))
        bounds.set("y", str(op.get("y", 10)))
        bounds.set("width", str(op.get("width", 120)))
        bounds.set("height", str(op.get("height", 55)))

        label = op.get("label")
        if label:
            feat = etree.SubElement(child_el, "feature")
            feat.set("name", "labelExpression")
            feat.set("value", label)

        diag_to_elem[diag_id] = elem_id
        elem_to_diag[elem_id] = diag_id

    def _op_add_connection(self, view_xml: etree._Element, op: dict,
                           elem_to_diag: dict[str, str], diag_to_elem: dict[str, str]) -> None:
        source_id = op.get("sourceId", "")
        target_id = op.get("targetId", "")
        rel_type = op.get("relationType", "")
        rel_name = op.get("name")

        if source_id not in self.elements:
            raise ValueError(f"Source element not found: {source_id}")
        if target_id not in self.elements:
            raise ValueError(f"Target element not found: {target_id}")
        if rel_type not in VALID_RELATIONSHIP_TYPES:
            raise ValueError(f"Invalid relationship type: {rel_type}")

        # Find or create relationship in model
        existing_rel = None
        for rel in self.rels_by_source.get(source_id, []):
            if rel.target_id == target_id and rel.type == rel_type:
                existing_rel = rel
                break

        if not existing_rel:
            existing_rel = self.add_model_relationship(rel_type, source_id, target_id, rel_name)

        source_diag = elem_to_diag.get(source_id)
        target_diag = elem_to_diag.get(target_id)
        if not source_diag or not target_diag:
            raise ValueError("Source or target element not on view")

        source_xml = self._find_diag_obj_xml(view_xml, source_diag)
        if source_xml is None:
            raise ValueError(f"Source diagram object not found on view")

        conn_id = generate_id()
        conn_el = etree.SubElement(source_xml, "sourceConnection")
        conn_el.set(XSI_TYPE, "archimate:Connection")
        conn_el.set("id", conn_id)
        conn_el.set("source", source_diag)
        conn_el.set("target", target_diag)
        conn_el.set("archimateRelationship", existing_rel.id)

        # Add target connection reference
        target_xml = self._find_diag_obj_xml(view_xml, target_diag)
        if target_xml is not None:
            existing_tc = target_xml.get("targetConnections", "")
            if existing_tc:
                target_xml.set("targetConnections", f"{existing_tc} {conn_id}")
            else:
                target_xml.set("targetConnections", conn_id)

    def _op_add_note(self, view_xml: etree._Element, op: dict,
                     elem_to_diag: dict[str, str]) -> None:
        content = op.get("content", "")
        note_id = generate_id()

        note_el = etree.SubElement(view_xml, "child")
        note_el.set(XSI_TYPE, "archimate:Note")
        note_el.set("id", note_id)
        note_el.set("textAlignment", "1")

        bounds = etree.SubElement(note_el, "bounds")
        bounds.set("x", "10")
        bounds.set("y", "10")
        bounds.set("width", "200")
        bounds.set("height", "80")

        content_el = etree.SubElement(note_el, "content")
        content_el.text = content

        linked_ids = op.get("linkedToIds", [])
        for linked_id in linked_ids:
            diag_id = elem_to_diag.get(linked_id)
            if diag_id:
                conn_el = etree.SubElement(note_el, "sourceConnection")
                conn_el.set("id", generate_id())
                conn_el.set("source", note_id)
                conn_el.set("target", diag_id)

    def _op_add_group(self, view_xml: etree._Element, op: dict) -> None:
        name = op.get("name", "")
        group_id = generate_id()

        group_el = etree.SubElement(view_xml, "child")
        group_el.set(XSI_TYPE, "archimate:Group")
        group_el.set("id", group_id)
        group_el.set("name", name)
        group_el.set("textAlignment", "1")

        bounds = etree.SubElement(group_el, "bounds")
        bounds.set("x", "10")
        bounds.set("y", "10")
        bounds.set("width", "400")
        bounds.set("height", "300")

    def _op_remove_element(self, view_xml: etree._Element, op: dict,
                           elem_to_diag: dict[str, str], diag_to_elem: dict[str, str]) -> None:
        elem_id = op.get("elementId", "")
        diag_id = elem_to_diag.get(elem_id)
        if not diag_id:
            raise ValueError(f"Element {elem_id} not on view")
        xml_el = self._find_diag_obj_xml(view_xml, diag_id)
        if xml_el is not None:
            parent = xml_el.getparent()
            if parent is not None:
                parent.remove(xml_el)
        elem_to_diag.pop(elem_id, None)
        diag_to_elem.pop(diag_id, None)

    def _op_remove_connection(self, view_xml: etree._Element, op: dict,
                              elem_to_diag: dict[str, str]) -> None:
        source_id = op.get("sourceId", "")
        target_id = op.get("targetId", "")
        rel_type = op.get("relationType", "")

        source_diag = elem_to_diag.get(source_id)
        target_diag = elem_to_diag.get(target_id)
        if not source_diag:
            raise ValueError(f"Source {source_id} not on view")

        source_xml = self._find_diag_obj_xml(view_xml, source_diag)
        if source_xml is None:
            return

        for conn in list(source_xml):
            if etree.QName(conn.tag).localname != "sourceConnection":
                continue
            rel_ref = conn.get("archimateRelationship", "")
            rel = self.relationships.get(rel_ref)
            if rel and rel.type == rel_type and conn.get("target") == target_diag:
                source_xml.remove(conn)
                break

    def _op_remove_note(self, view_xml: etree._Element, op: dict) -> None:
        note_id = op.get("noteId", "")
        self._remove_child_by_id(view_xml, note_id)

    def _op_remove_group(self, view_xml: etree._Element, op: dict) -> None:
        group_id = op.get("groupId", "")
        self._remove_child_by_id(view_xml, group_id)

    def _find_diag_obj_xml(self, parent: etree._Element, diag_id: str) -> etree._Element | None:
        for child in parent:
            if etree.QName(child.tag).localname == "child":
                if child.get("id") == diag_id:
                    return child
                found = self._find_diag_obj_xml(child, diag_id)
                if found is not None:
                    return found
        return None

    def _remove_child_by_id(self, parent: etree._Element, target_id: str) -> bool:
        for child in list(parent):
            if etree.QName(child.tag).localname == "child" and child.get("id") == target_id:
                parent.remove(child)
                return True
            if self._remove_child_by_id(child, target_id):
                return True
        return False

    def flush(self) -> None:
        if self._tree is not None:
            self._tree.write(self._file_path, xml_declaration=True, encoding="UTF-8", pretty_print=True)
