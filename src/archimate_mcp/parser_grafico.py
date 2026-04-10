"""Parser for GRAFICO (coArchi split) format."""

from __future__ import annotations

from pathlib import Path

from lxml import etree

from archimate_mcp.parser import (
    ELEMENT_LAYER,
    FOLDER_TYPE_TO_LAYER,
    VALID_RELATIONSHIP_TYPES,
    XSI_TYPE,
    ArchiMateModel,
    Element,
    Relationship,
    View,
    generate_id,
)

NS_ARCHIMATE = "http://www.archimatetool.com/archimate"


class GraficoModel(ArchiMateModel):
    def __init__(self, model_dir: str) -> None:
        super().__init__()
        self._model_dir = Path(model_dir)
        self._view_xml_cache: dict[str, etree._Element] = {}
        self._view_files: dict[str, str] = {}
        self._parse()

    def _parse(self) -> None:
        # Parse profiles from root folder.xml (not exposed but parsed)
        root_folder = self._model_dir / "folder.xml"
        if root_folder.exists():
            etree.parse(str(root_folder))

        for dir_name in ("strategy", "business", "application", "technology",
                         "motivation", "implementation_migration", "other"):
            dir_path = self._model_dir / dir_name
            if dir_path.exists():
                self._parse_element_dir(dir_path, dir_name, [dir_name])

        relations_dir = self._model_dir / "relations"
        if relations_dir.exists():
            self._parse_relations_dir(relations_dir)

        diagrams_dir = self._model_dir / "diagrams"
        if diagrams_dir.exists():
            self._parse_diagrams_dir(diagrams_dir, ["Views"])

    def _parse_element_dir(self, dir_path: Path, layer_dir: str, path_parts: list[str]) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.is_dir():
                sub_name = item.name
                folder_xml = item / "folder.xml"
                if folder_xml.exists():
                    sub_name = etree.parse(str(folder_xml)).getroot().get("name", item.name)
                self._parse_element_dir(item, layer_dir, path_parts + [sub_name])
            elif item.suffix == ".xml" and item.name != "folder.xml":
                self._parse_element_file(item, layer_dir, path_parts)

    def _parse_element_file(self, file_path: Path, layer_dir: str, path_parts: list[str]) -> None:
        try:
            root = etree.parse(str(file_path)).getroot()
        except etree.XMLSyntaxError:
            return

        elem_type = etree.QName(root.tag).localname
        if elem_type not in ELEMENT_LAYER:
            return

        elem_id = root.get("id", "")
        if not elem_id:
            return

        doc = root.get("documentation")
        if doc is None:
            for child in root:
                if etree.QName(child.tag).localname == "documentation" and child.text:
                    doc = child.text
                    break

        props = {c.get("key", ""): c.get("value", "")
                 for c in root if etree.QName(c.tag).localname == "properties" and c.get("key")}

        layer = FOLDER_TYPE_TO_LAYER.get(layer_dir, ELEMENT_LAYER.get(elem_type, "other"))
        self._index_element(Element(
            id=elem_id, name=root.get("name", ""), type=elem_type, layer=layer,
            documentation=doc, properties=props, folder_path="/".join(path_parts),
        ))

    def _parse_relations_dir(self, dir_path: Path) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.suffix == ".xml" and item.name != "folder.xml":
                self._parse_relation_file(item)

    def _parse_relation_file(self, file_path: Path) -> None:
        try:
            root = etree.parse(str(file_path)).getroot()
        except etree.XMLSyntaxError:
            return

        rel_type = etree.QName(root.tag).localname
        if rel_type not in VALID_RELATIONSHIP_TYPES:
            return

        rel_id = root.get("id", "")
        if not rel_id:
            return

        source_id = target_id = ""
        for child in root:
            tag = etree.QName(child.tag).localname
            href = child.get("href", "")
            if tag == "source" and "#" in href:
                source_id = href.split("#")[-1]
            elif tag == "target" and "#" in href:
                target_id = href.split("#")[-1]

        if not source_id or not target_id:
            return

        props = {c.get("key", ""): c.get("value", "")
                 for c in root if etree.QName(c.tag).localname == "properties" and c.get("key")}

        self._index_relationship(Relationship(
            id=rel_id, type=rel_type, name=root.get("name") or None,
            source_id=source_id, target_id=target_id,
            documentation=root.get("documentation"), properties=props,
        ))

    def _parse_diagrams_dir(self, dir_path: Path, path_parts: list[str]) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.is_dir():
                sub_name = item.name
                folder_xml = item / "folder.xml"
                if folder_xml.exists():
                    sub_name = etree.parse(str(folder_xml)).getroot().get("name", item.name)
                self._parse_diagrams_dir(item, path_parts + [sub_name])
            elif item.suffix == ".xml" and item.name != "folder.xml" and "ArchimateDiagramModel" in item.name:
                try:
                    root = etree.parse(str(item)).getroot()
                except etree.XMLSyntaxError:
                    continue
                view_id = root.get("id", "")
                if view_id:
                    self.views[view_id] = View(id=view_id, name=root.get("name", ""),
                                                folder_path="/".join(path_parts))
                    self._view_files[view_id] = str(item)

    # --- View XML access ---

    def _get_view_xml(self, view_id: str) -> etree._Element:
        if view_id in self._view_xml_cache:
            return self._view_xml_cache[view_id]
        file_path = self._view_files.get(view_id)
        if not file_path:
            raise KeyError(f"View file not found: {view_id}")
        root = etree.parse(file_path).getroot()
        self._view_xml_cache[view_id] = root
        return root

    # --- Format-specific read helpers ---

    def _get_children_tag(self) -> str:
        return "children"

    def _get_source_conn_tag(self) -> str:
        return "sourceConnections"

    def _get_element_ref(self, el: etree._Element) -> str | None:
        for child in el:
            if etree.QName(child.tag).localname == "archimateElement":
                href = child.get("href", "")
                if "#" in href:
                    return href.split("#")[-1]
        return None

    def _get_rel_ref(self, conn: etree._Element) -> str | None:
        for child in conn:
            if etree.QName(child.tag).localname == "archimateRelationship":
                href = child.get("href", "")
                if "#" in href:
                    return href.split("#")[-1]
        return None

    def _get_label(self, el: etree._Element) -> str | None:
        for child in el:
            if etree.QName(child.tag).localname == "features" and child.get("name") == "labelExpression":
                val = child.get("value", "")
                return val.replace("&#xA;", "\n") if val else None
        return None

    def _get_note_content(self, el: etree._Element) -> str:
        content = el.get("content", "")
        if content:
            return content
        for child in el:
            if etree.QName(child.tag).localname == "content" and child.text:
                return child.text
        return ""

    def _is_diagram_object(self, el: etree._Element) -> bool:
        return "DiagramModelArchimateObject" in el.get(XSI_TYPE, "")

    def _is_note(self, el: etree._Element) -> bool:
        return "DiagramModelNote" in el.get(XSI_TYPE, "")

    def _is_group(self, el: etree._Element) -> bool:
        return "DiagramModelGroup" in el.get(XSI_TYPE, "")

    def _is_diagram_ref(self, el: etree._Element) -> bool:
        return "DiagramModelReference" in el.get(XSI_TYPE, "")

    def _get_diagram_ref_target(self, el: etree._Element) -> str | None:
        model_attr = el.get("model")
        if model_attr:
            return model_attr
        for child in el:
            if etree.QName(child.tag).localname == "model":
                href = child.get("href", "")
                if "#" in href:
                    return href.split("#")[-1]
        return None

    # --- Format-specific write primitives ---

    def _create_child_element(self, parent: etree._Element, element_id: str,
                              x: int, y: int, w: int, h: int,
                              label: str | None = None) -> etree._Element:
        elem = self.elements[element_id]
        child = etree.SubElement(parent, "children")
        child.set(XSI_TYPE, "archimate:DiagramModelArchimateObject")
        bounds = etree.SubElement(child, "bounds")
        bounds.set("x", str(x)); bounds.set("y", str(y))
        bounds.set("width", str(w)); bounds.set("height", str(h))
        if label:
            feat = etree.SubElement(child, "features")
            feat.set("name", "labelExpression")
            feat.set("value", label)
        arch_ref = etree.SubElement(child, "archimateElement")
        arch_ref.set(XSI_TYPE, f"archimate:{elem.type}")
        arch_ref.set("href", f"{elem.type}_{element_id}.xml#{element_id}")
        return child

    def _create_child_connection(self, parent: etree._Element, rel: Relationship,
                                 source_diag_id: str, target_diag_id: str) -> etree._Element:
        conn = etree.SubElement(parent, "sourceConnections")
        conn.set(XSI_TYPE, "archimate:DiagramModelArchimateConnection")
        conn.set("id", generate_id())
        conn.set("source", source_diag_id)
        conn.set("target", target_diag_id)
        rel_ref = etree.SubElement(conn, "archimateRelationship")
        rel_ref.set(XSI_TYPE, f"archimate:{rel.type}")
        rel_ref.set("href", f"{rel.type}_{rel.id}.xml#{rel.id}")
        return conn

    def _create_child_note(self, parent: etree._Element, content: str) -> etree._Element:
        note = etree.SubElement(parent, "children")
        note.set(XSI_TYPE, "archimate:DiagramModelNote")
        note.set("id", generate_id())
        note.set("content", content)
        note.set("textPosition", "1")
        bounds = etree.SubElement(note, "bounds")
        bounds.set("x", "10"); bounds.set("y", "10")
        bounds.set("width", "200"); bounds.set("height", "80")
        return note

    def _create_child_group(self, parent: etree._Element, name: str) -> etree._Element:
        group = etree.SubElement(parent, "children")
        group.set(XSI_TYPE, "archimate:DiagramModelGroup")
        group.set("id", generate_id())
        group.set("name", name)
        group.set("textAlignment", "1")
        bounds = etree.SubElement(group, "bounds")
        bounds.set("x", "10"); bounds.set("y", "10")
        bounds.set("width", "400"); bounds.set("height", "300")
        return group

    def _create_note_link(self, note_xml: etree._Element, note_id: str,
                          target_diag_id: str) -> None:
        conn = etree.SubElement(note_xml, "sourceConnections")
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
        layer_to_dir = {"strategy": "strategy", "business": "business", "application": "application",
                        "technology": "technology", "motivation": "motivation",
                        "implementation": "implementation_migration", "other": "other"}
        dir_name = layer_to_dir.get(layer, "other")
        target_dir = self._model_dir / dir_name
        target_dir.mkdir(parents=True, exist_ok=True)

        elem = Element(id=elem_id, name=name, type=type_, layer=layer,
                       documentation=documentation, properties=properties or {},
                       folder_path=dir_name)
        self._index_element(elem)

        root = etree.Element(f"{{{NS_ARCHIMATE}}}{type_}")
        root.set("xmlns:archimate", NS_ARCHIMATE)
        root.set("name", name)
        root.set("id", elem_id)
        if documentation:
            root.set("documentation", documentation)
        for k, v in (properties or {}).items():
            prop = etree.SubElement(root, "properties")
            prop.set("key", k)
            if v:
                prop.set("value", v)

        etree.ElementTree(root).write(
            str(target_dir / f"{type_}_{elem_id}.xml"),
            xml_declaration=False, encoding="UTF-8", pretty_print=True)
        return elem

    def add_model_relationship(self, type_: str, source_id: str, target_id: str,
                               name: str | None = None) -> Relationship:
        if type_ not in VALID_RELATIONSHIP_TYPES:
            raise ValueError(f"Invalid relationship type: {type_}")

        rel_id = generate_id()
        rel = Relationship(id=rel_id, type=type_, name=name,
                           source_id=source_id, target_id=target_id)
        self._index_relationship(rel)

        relations_dir = self._model_dir / "relations"
        relations_dir.mkdir(parents=True, exist_ok=True)

        root = etree.Element(f"{{{NS_ARCHIMATE}}}{type_}")
        root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
        root.set("xmlns:archimate", NS_ARCHIMATE)
        if name:
            root.set("name", name)
        root.set("id", rel_id)

        for tag, eid in (("source", source_id), ("target", target_id)):
            el = etree.SubElement(root, tag)
            elem = self.elements.get(eid)
            if elem:
                el.set(XSI_TYPE, f"archimate:{elem.type}")
                el.set("href", f"{elem.type}_{eid}.xml#{eid}")

        etree.ElementTree(root).write(
            str(relations_dir / f"{type_}_{rel_id}.xml"),
            xml_declaration=False, encoding="UTF-8", pretty_print=True)
        return rel

    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View:
        view_id = generate_id()
        view = View(id=view_id, name=name, folder_path=folder_path or "Views")
        self.views[view_id] = view

        diagrams_dir = self._model_dir / "diagrams"
        diagrams_dir.mkdir(parents=True, exist_ok=True)

        root = etree.Element(f"{{{NS_ARCHIMATE}}}ArchimateDiagramModel")
        root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
        root.set("xmlns:archimate", NS_ARCHIMATE)
        root.set("name", name)
        root.set("id", view_id)

        file_path = str(diagrams_dir / f"ArchimateDiagramModel_{view_id}.xml")
        etree.ElementTree(root).write(file_path, xml_declaration=False,
                                       encoding="UTF-8", pretty_print=True)
        self._view_files[view_id] = file_path
        self._view_xml_cache[view_id] = root
        return view

    def flush(self) -> None:
        for view_id, xml in self._view_xml_cache.items():
            file_path = self._view_files.get(view_id)
            if file_path:
                etree.ElementTree(xml).write(file_path, xml_declaration=False,
                                              encoding="UTF-8", pretty_print=True)
