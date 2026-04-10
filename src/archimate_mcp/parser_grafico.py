"""Parser for GRAFICO (coArchi split) format."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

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
    strip_archimate_prefix,
)

NS_ARCHIMATE = "http://www.archimatetool.com/archimate"


class GraficoModel(ArchiMateModel):
    def __init__(self, model_dir: str) -> None:
        super().__init__()
        self._model_dir = Path(model_dir)
        self._profiles: dict[str, str] = {}
        self._view_xml_cache: dict[str, etree._Element] = {}
        self._view_files: dict[str, str] = {}  # view_id -> file path
        self._parse()

    def _parse(self) -> None:
        # Parse profiles from root folder.xml
        root_folder = self._model_dir / "folder.xml"
        if root_folder.exists():
            tree = etree.parse(str(root_folder))
            root = tree.getroot()
            for profiles_el in root:
                if etree.QName(profiles_el.tag).localname == "profiles":
                    pid = profiles_el.get("id", "")
                    pname = profiles_el.get("name", "")
                    if pid:
                        self._profiles[pid] = pname

        # Parse element folders
        element_dirs = ["strategy", "business", "application", "technology",
                        "motivation", "implementation_migration", "other"]
        for dir_name in element_dirs:
            dir_path = self._model_dir / dir_name
            if dir_path.exists():
                self._parse_element_dir(dir_path, dir_name, [dir_name])

        # Parse relations
        relations_dir = self._model_dir / "relations"
        if relations_dir.exists():
            self._parse_relations_dir(relations_dir)

        # Parse diagrams
        diagrams_dir = self._model_dir / "diagrams"
        if diagrams_dir.exists():
            self._parse_diagrams_dir(diagrams_dir, ["Views"])

    def _parse_element_dir(self, dir_path: Path, layer_dir: str, path_parts: list[str]) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.is_dir():
                # Could be a subfolder with its own folder.xml
                sub_name = item.name
                folder_xml = item / "folder.xml"
                if folder_xml.exists():
                    tree = etree.parse(str(folder_xml))
                    root = tree.getroot()
                    sub_name = root.get("name", item.name)
                self._parse_element_dir(item, layer_dir, path_parts + [sub_name])

            elif item.suffix == ".xml" and item.name != "folder.xml":
                self._parse_element_file(item, layer_dir, path_parts)

    def _parse_element_file(self, file_path: Path, layer_dir: str, path_parts: list[str]) -> None:
        try:
            tree = etree.parse(str(file_path))
        except etree.XMLSyntaxError:
            return
        root = tree.getroot()
        tag = etree.QName(root.tag).localname
        elem_type = tag  # e.g. "ApplicationComponent"

        if elem_type not in ELEMENT_LAYER:
            return

        elem_id = root.get("id", "")
        elem_name = root.get("name", "")
        if not elem_id:
            return

        doc = root.get("documentation")
        if doc is None:
            # Check for documentation child element
            for child in root:
                if etree.QName(child.tag).localname == "documentation" and child.text:
                    doc = child.text
                    break

        props: dict[str, str] = {}
        for child in root:
            if etree.QName(child.tag).localname == "properties":
                key = child.get("key", "")
                val = child.get("value", "")
                if key:
                    props[key] = val

        layer = FOLDER_TYPE_TO_LAYER.get(layer_dir, ELEMENT_LAYER.get(elem_type, "other"))

        elem = Element(
            id=elem_id,
            name=elem_name,
            type=elem_type,
            layer=layer,
            documentation=doc,
            properties=props,
            folder_path="/".join(path_parts),
        )
        self._index_element(elem)

    def _parse_relations_dir(self, dir_path: Path) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.suffix == ".xml" and item.name != "folder.xml":
                self._parse_relation_file(item)

    def _parse_relation_file(self, file_path: Path) -> None:
        try:
            tree = etree.parse(str(file_path))
        except etree.XMLSyntaxError:
            return
        root = tree.getroot()
        rel_type = etree.QName(root.tag).localname

        if rel_type not in VALID_RELATIONSHIP_TYPES:
            return

        rel_id = root.get("id", "")
        rel_name = root.get("name") or None
        if not rel_id:
            return

        doc = root.get("documentation")

        # Source and target are child elements with href
        source_id = ""
        target_id = ""
        for child in root:
            child_tag = etree.QName(child.tag).localname
            if child_tag == "source":
                href = child.get("href", "")
                source_id = href.split("#")[-1] if "#" in href else ""
            elif child_tag == "target":
                href = child.get("href", "")
                target_id = href.split("#")[-1] if "#" in href else ""

        if not source_id or not target_id:
            return

        props: dict[str, str] = {}
        for child in root:
            if etree.QName(child.tag).localname == "properties":
                key = child.get("key", "")
                val = child.get("value", "")
                if key:
                    props[key] = val

        rel = Relationship(
            id=rel_id,
            type=rel_type,
            name=rel_name,
            source_id=source_id,
            target_id=target_id,
            documentation=doc,
            properties=props,
        )
        self._index_relationship(rel)

    def _parse_diagrams_dir(self, dir_path: Path, path_parts: list[str]) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.is_dir():
                sub_name = item.name
                folder_xml = item / "folder.xml"
                if folder_xml.exists():
                    tree = etree.parse(str(folder_xml))
                    root = tree.getroot()
                    sub_name = root.get("name", item.name)
                self._parse_diagrams_dir(item, path_parts + [sub_name])

            elif item.suffix == ".xml" and item.name != "folder.xml":
                if "ArchimateDiagramModel" in item.name:
                    self._parse_diagram_file(item, path_parts)

    def _parse_diagram_file(self, file_path: Path, path_parts: list[str]) -> None:
        try:
            tree = etree.parse(str(file_path))
        except etree.XMLSyntaxError:
            return
        root = tree.getroot()

        view_id = root.get("id", "")
        view_name = root.get("name", "")
        if not view_id:
            return

        view = View(
            id=view_id,
            name=view_name,
            folder_path="/".join(path_parts),
        )
        self.views[view_id] = view
        self._view_files[view_id] = str(file_path)

    # --- View XML access ---

    def _get_view_xml(self, view_id: str) -> etree._Element:
        if view_id in self._view_xml_cache:
            return self._view_xml_cache[view_id]

        file_path = self._view_files.get(view_id)
        if not file_path:
            raise KeyError(f"View file not found: {view_id}")

        tree = etree.parse(file_path)
        root = tree.getroot()
        self._view_xml_cache[view_id] = root
        return root

    # --- Format-specific helpers ---

    def _get_children_tag(self) -> str:
        return "children"

    def _get_source_conn_tag(self) -> str:
        return "sourceConnections"

    def _get_element_ref(self, el: etree._Element) -> str | None:
        # In GRAFICO: <archimateElement href="File.xml#id-xxx"/>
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
            if etree.QName(child.tag).localname == "features":
                if child.get("name") == "labelExpression":
                    val = child.get("value", "")
                    return val.replace("&#xA;", "\n") if val else None
        return None

    def _get_note_content(self, el: etree._Element) -> str:
        # In GRAFICO: content is an attribute
        content = el.get("content", "")
        if content:
            return content
        # Fallback to child element
        for child in el:
            if etree.QName(child.tag).localname == "content" and child.text:
                return child.text
        return ""

    def _is_diagram_object(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramModelArchimateObject" in xsi

    def _is_note(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramModelNote" in xsi

    def _is_group(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramModelGroup" in xsi

    def _is_diagram_ref(self, el: etree._Element) -> bool:
        xsi = el.get(XSI_TYPE, "")
        return "DiagramModelReference" in xsi

    def _get_diagram_ref_target(self, el: etree._Element) -> str | None:
        # In GRAFICO the reference might be via model attribute or child element
        model_attr = el.get("model")
        if model_attr:
            return model_attr
        for child in el:
            if etree.QName(child.tag).localname == "model":
                href = child.get("href", "")
                if "#" in href:
                    return href.split("#")[-1]
        return None

    # --- Write methods (GRAFICO) ---

    def add_model_element(self, name: str, type_: str, documentation: str | None = None,
                          properties: dict[str, str] | None = None) -> Element:
        if type_ not in ELEMENT_LAYER:
            raise ValueError(f"Invalid element type: {type_}")

        layer = ELEMENT_LAYER[type_]
        elem_id = generate_id()

        # Determine target directory
        layer_to_dir = {
            "strategy": "strategy", "business": "business", "application": "application",
            "technology": "technology", "motivation": "motivation",
            "implementation": "implementation_migration", "other": "other",
        }
        dir_name = layer_to_dir.get(layer, "other")
        target_dir = self._model_dir / dir_name
        target_dir.mkdir(parents=True, exist_ok=True)

        elem = Element(
            id=elem_id,
            name=name,
            type=type_,
            layer=layer,
            documentation=documentation,
            properties=properties or {},
            folder_path=dir_name,
        )
        self._index_element(elem)

        # Write XML file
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

        file_path = target_dir / f"{type_}_{elem_id}.xml"
        tree = etree.ElementTree(root)
        tree.write(str(file_path), xml_declaration=False, encoding="UTF-8", pretty_print=True)

        return elem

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

        # Write XML file
        relations_dir = self._model_dir / "relations"
        relations_dir.mkdir(parents=True, exist_ok=True)

        root = etree.Element(f"{{{NS_ARCHIMATE}}}{type_}")
        root.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
        root.set("xmlns:archimate", NS_ARCHIMATE)
        if name:
            root.set("name", name)
        root.set("id", rel_id)

        source_elem = self.elements.get(source_id)
        target_elem = self.elements.get(target_id)

        source_el = etree.SubElement(root, "source")
        if source_elem:
            source_el.set(XSI_TYPE, f"archimate:{source_elem.type}")
            source_el.set("href", f"{source_elem.type}_{source_id}.xml#{source_id}")

        target_el = etree.SubElement(root, "target")
        if target_elem:
            target_el.set(XSI_TYPE, f"archimate:{target_elem.type}")
            target_el.set("href", f"{target_elem.type}_{target_id}.xml#{target_id}")

        file_path = relations_dir / f"{type_}_{rel_id}.xml"
        tree = etree.ElementTree(root)
        tree.write(str(file_path), xml_declaration=False, encoding="UTF-8", pretty_print=True)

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

        file_path = diagrams_dir / f"ArchimateDiagramModel_{view_id}.xml"
        tree = etree.ElementTree(root)
        tree.write(str(file_path), xml_declaration=False, encoding="UTF-8", pretty_print=True)

        self._view_files[view_id] = str(file_path)
        self._view_xml_cache[view_id] = root

        return view

    def apply_view_operations(self, view_id: str, operations: list[dict]) -> dict:
        # For GRAFICO, write operations are more complex
        # For now, delegate to the view XML and flush
        view_xml = self._get_view_xml(view_id)

        applied = 0
        errors: list[str] = []

        for op_data in operations:
            try:
                op = op_data.get("op", "")
                op_type = op_data.get("type", "")
                # TODO: implement GRAFICO-specific view operations
                errors.append(f"GRAFICO write operations not yet implemented: {op} {op_type}")
            except Exception as e:
                errors.append(str(e))

        return {"operationsApplied": applied, "errors": errors}

    def flush(self) -> None:
        # Write cached view XMLs back to files
        for view_id, xml in self._view_xml_cache.items():
            file_path = self._view_files.get(view_id)
            if file_path:
                tree = etree.ElementTree(xml)
                tree.write(file_path, xml_declaration=False, encoding="UTF-8", pretty_print=True)
