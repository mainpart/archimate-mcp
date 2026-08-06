"""Parser for the GRAFICO (coArchi split) format.

One XML file per element, relationship and view. Writes are staged in memory and
committed together in `flush`, so a batch that fails halfway leaves the working
copy untouched rather than half-updated across a few thousand files.
"""

from __future__ import annotations

import os
from pathlib import Path

from lxml import etree

from archimate_mcp.parser import (
    ACCESS_CODES,
    ACCESS_TYPES,
    ELEMENT_LAYER,
    FOLDER_TYPE_TO_LAYER,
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
)
from archimate_mcp.xmlio import remove_child, render_grafico

NS_ARCHIMATE = "http://www.archimatetool.com/archimate"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
NSMAP = {"xsi": NS_XSI, "archimate": NS_ARCHIMATE}


class GraficoModel(ArchiMateModel):
    def __init__(self, model_dir: str) -> None:
        super().__init__()
        self._model_dir = Path(model_dir)
        self._view_xml_cache: dict[str, etree._Element] = {}
        self._view_files: dict[str, str] = {}
        self._element_xml: dict[str, etree._Element] = {}
        self._element_files: dict[str, str] = {}
        self._rel_xml: dict[str, etree._Element] = {}
        self._rel_files: dict[str, str] = {}
        self._dirty: set[str] = set()
        self._pending_delete: set[str] = set()
        self.reload()

    # --- Freshness ---

    def _source_stamp(self) -> tuple:
        """File count and newest mtime across the tree — one scan, no parsing."""
        count = 0
        newest = 0
        for root, _dirs, files in os.walk(self._model_dir):
            for name in files:
                if not name.endswith(".xml"):
                    continue
                count += 1
                try:
                    mtime = os.stat(os.path.join(root, name)).st_mtime_ns
                except OSError:
                    continue
                if mtime > newest:
                    newest = mtime
        return (count, newest)

    def _clear_xml_caches(self) -> None:
        self._view_xml_cache = {}
        self._view_files = {}
        self._element_xml = {}
        self._element_files = {}
        self._rel_xml = {}
        self._rel_files = {}
        self._dirty = set()
        self._pending_delete = set()

    # --- Parsing ---

    def _parse(self) -> None:
        for dir_name in FOLDER_TYPE_TO_LAYER:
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

        layer = FOLDER_TYPE_TO_LAYER.get(layer_dir, ELEMENT_LAYER.get(elem_type, "other"))
        self._index_element(Element(
            id=elem_id, name=root.get("name", ""), type=elem_type, layer=layer,
            documentation=self._read_documentation(root),
            properties=self._read_properties(root), folder_path="/".join(path_parts),
        ))
        self._element_xml[elem_id] = root
        self._element_files[elem_id] = str(file_path)

    @staticmethod
    def _read_documentation(root: etree._Element) -> str | None:
        doc = root.get("documentation")
        if doc:
            return doc
        for child in root:
            if isinstance(child.tag, str) and etree.QName(child.tag).localname == "documentation":
                if child.text:
                    return child.text
        return None

    @staticmethod
    def _read_properties(root: etree._Element) -> dict[str, str]:
        return {c.get("key", ""): c.get("value", "") for c in root
                if isinstance(c.tag, str)
                and etree.QName(c.tag).localname == "properties" and c.get("key")}

    def _parse_relations_dir(self, dir_path: Path) -> None:
        for item in sorted(dir_path.rglob("*.xml")):
            if item.name != "folder.xml":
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
            if not isinstance(child.tag, str):
                continue
            tag = etree.QName(child.tag).localname
            href = child.get("href", "")
            if tag == "source" and "#" in href:
                source_id = href.split("#")[-1]
            elif tag == "target" and "#" in href:
                target_id = href.split("#")[-1]
        if not source_id or not target_id:
            return

        access = root.get("accessType")
        self._index_relationship(Relationship(
            id=rel_id, type=rel_type, name=root.get("name") or None,
            source_id=source_id, target_id=target_id,
            documentation=self._read_documentation(root),
            properties=self._read_properties(root),
            access_type=ACCESS_TYPES.get(access or "", None) if access else None,
        ))
        self._rel_files[rel_id] = str(file_path)

    def _parse_diagrams_dir(self, dir_path: Path, path_parts: list[str]) -> None:
        for item in sorted(dir_path.iterdir()):
            if item.is_dir():
                sub_name = item.name
                folder_xml = item / "folder.xml"
                if folder_xml.exists():
                    sub_name = etree.parse(str(folder_xml)).getroot().get("name", item.name)
                self._parse_diagrams_dir(item, path_parts + [sub_name])
                continue
            if item.suffix != ".xml" or item.name == "folder.xml":
                continue
            kind = next((VIEW_KINDS[k] for k in VIEW_KINDS if item.name.startswith(f"{k}_")), None)
            if kind is None:
                continue
            try:
                root = etree.parse(str(item)).getroot()
            except etree.XMLSyntaxError:
                continue
            view_id = root.get("id", "")
            if not view_id:
                continue
            self.views[view_id] = View(id=view_id, name=root.get("name", ""),
                                       folder_path="/".join(path_parts), kind=kind)
            self._view_files[view_id] = str(item)
            self._view_xml_cache[view_id] = root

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
        return self._href_id(el, "archimateElement")

    def _get_rel_ref(self, conn: etree._Element) -> str | None:
        return self._href_id(conn, "archimateRelationship")

    @staticmethod
    def _href_id(parent: etree._Element, tag_name: str) -> str | None:
        for child in parent:
            if isinstance(child.tag, str) and etree.QName(child.tag).localname == tag_name:
                href = child.get("href", "")
                if "#" in href:
                    return href.split("#")[-1]
        return None

    def _get_label(self, el: etree._Element) -> str | None:
        for child in el:
            if (isinstance(child.tag, str)
                    and etree.QName(child.tag).localname == "features"
                    and child.get("name") == "labelExpression"):
                return child.get("value") or None
        return None

    def _set_label(self, el: etree._Element, label: str | None) -> None:
        for child in el:
            if (isinstance(child.tag, str)
                    and etree.QName(child.tag).localname == "features"
                    and child.get("name") == "labelExpression"):
                if label:
                    child.set("value", label)
                else:
                    remove_child(el, child)
                return
        if label:
            feat = etree.SubElement(el, "features")
            feat.set("name", "labelExpression")
            feat.set("value", label)

    def _get_note_content(self, el: etree._Element) -> str:
        content = el.get("content", "")
        if content:
            return content
        for child in el:
            if (isinstance(child.tag, str)
                    and etree.QName(child.tag).localname == "content" and child.text):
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
        return el.get("model") or self._href_id(el, "model")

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
            self._set_label(child, label)
        arch_ref = etree.SubElement(child, "archimateElement")
        arch_ref.set(XSI_TYPE, f"archimate:{elem.type}")
        arch_ref.set("href", f"{elem.type}_{element_id}.xml#{element_id}")
        self._touch_view_of(child)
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
        self._touch_view_of(conn)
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
        self._touch_view_of(note)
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
        self._touch_view_of(group)
        return group

    def _create_note_link(self, note_xml: etree._Element, note_id: str,
                          target_diag_id: str) -> None:
        conn = etree.SubElement(note_xml, "sourceConnections")
        conn.set("id", generate_id())
        conn.set("source", note_id)
        conn.set("target", target_diag_id)
        self._touch_view_of(conn)

    def _mark_view_dirty(self, view_id: str) -> None:
        path = self._view_files.get(view_id)
        if path:
            self._dirty.add(path)

    def _touch_view_of(self, node: etree._Element) -> None:
        """Mark the view file this node belongs to as needing a write."""
        root = node.getroottree().getroot()
        for view_id, cached in self._view_xml_cache.items():
            if cached is root:
                self._mark_view_dirty(view_id)
                return

    # --- Model-level write ---

    def _new_root(self, type_: str, with_xsi: bool = False) -> etree._Element:
        """Build a document root with real namespace declarations.

        Setting ``xmlns:archimate`` as a plain attribute — which is what this code
        used to do — makes lxml raise ValueError, so every GRAFICO write failed.
        """
        nsmap = NSMAP if with_xsi else {"archimate": NS_ARCHIMATE}
        return etree.Element(f"{{{NS_ARCHIMATE}}}{type_}", nsmap=nsmap)

    def add_model_element(self, name: str, type_: str, documentation: str | None = None,
                          properties: dict[str, str] | None = None) -> Element:
        if type_ not in ELEMENT_LAYER:
            raise OperationError("bad_request", f"Invalid element type: {type_}",
                                 f"Valid: {', '.join(sorted(ELEMENT_LAYER))}")

        layer = ELEMENT_LAYER[type_]
        dir_name = LAYER_TO_FOLDER_TYPE.get(layer, "other")
        elem_id = generate_id()

        root = self._new_root(type_)
        root.set("name", name)
        root.set("id", elem_id)
        if documentation:
            root.set("documentation", documentation)
        for key, value in (properties or {}).items():
            prop = etree.SubElement(root, "properties")
            prop.set("key", key)
            if value:
                prop.set("value", value)

        elem = Element(id=elem_id, name=name, type=type_, layer=layer,
                       documentation=documentation, properties=properties or {},
                       folder_path=dir_name)
        path = str(self._model_dir / dir_name / f"{type_}_{elem_id}.xml")
        self._index_element(elem)
        self._element_xml[elem_id] = root
        self._element_files[elem_id] = path
        self._dirty.add(path)
        self._invalidate_derived()
        return elem

    def update_model_element(self, element: Element, name: str | None = None,
                             documentation: str | None = None,
                             properties: dict[str, str] | None = None) -> None:
        root = self._element_xml.get(element.id)
        if root is None:
            raise OperationError("not_found", f"No XML for element {element.id}")

        if name is not None:
            root.set("name", name)
            element.name = name
        if documentation is not None:
            if documentation:
                root.set("documentation", documentation)
            elif root.get("documentation") is not None:
                del root.attrib["documentation"]
            element.documentation = documentation or None
        if properties is not None:
            for child in list(root):
                if isinstance(child.tag, str) and etree.QName(child.tag).localname == "properties":
                    remove_child(root, child)
            merged = {k: v for k, v in {**element.properties, **properties}.items() if v != ""}
            for key, value in merged.items():
                prop = etree.SubElement(root, "properties")
                prop.set("key", key)
                if value:
                    prop.set("value", value)
            element.properties = merged

        self._dirty.add(self._element_files[element.id])
        self._invalidate_derived()

    def delete_model_element(self, element: Element) -> None:
        path = self._element_files.pop(element.id, None)
        if path is None:
            raise OperationError("not_found", f"No file for element {element.id}")
        self._pending_delete.add(path)
        self._dirty.discard(path)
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
        root = self._new_root(type_, with_xsi=True)
        if name:
            root.set("name", name)
        root.set("id", rel_id)
        if access_type and type_ == "AccessRelationship":
            code = ACCESS_CODES.get(access_type)
            if code is None:
                raise OperationError("bad_request", f"Unknown accessType: {access_type}",
                                     f"Valid: {', '.join(ACCESS_CODES)}")
            if code != "0":
                root.set("accessType", code)

        for tag, eid in (("source", source_id), ("target", target_id)):
            elem = self.elements.get(eid)
            if elem is None:
                raise OperationError("not_found", f"Element not in model: {eid}")
            node = etree.SubElement(root, tag)
            node.set(XSI_TYPE, f"archimate:{elem.type}")
            node.set("href", f"{elem.type}_{eid}.xml#{eid}")

        rel = Relationship(id=rel_id, type=type_, name=name, source_id=source_id,
                           target_id=target_id, access_type=access_type)
        path = str(self._model_dir / "relations" / f"{type_}_{rel_id}.xml")
        self._index_relationship(rel)
        self._rel_xml[rel_id] = root
        self._rel_files[rel_id] = path
        self._dirty.add(path)
        self._invalidate_derived()
        return rel

    def delete_model_relationship(self, rel: Relationship) -> None:
        path = self._rel_files.pop(rel.id, None)
        if path is not None:
            self._pending_delete.add(path)
            self._dirty.discard(path)
        self.relationships.pop(rel.id, None)
        self.rels_by_source[rel.source_id] = [
            r for r in self.rels_by_source[rel.source_id] if r.id != rel.id]
        self.rels_by_target[rel.target_id] = [
            r for r in self.rels_by_target[rel.target_id] if r.id != rel.id]
        self._invalidate_derived()

    def create_view_in_model(self, name: str, folder_path: str | None = None) -> View:
        view_id = generate_id()
        root = self._new_root("ArchimateDiagramModel", with_xsi=True)
        root.set("name", name)
        root.set("id", view_id)

        sub_path = self._view_subdir(folder_path)
        path = str(self._model_dir / "diagrams" / sub_path / f"ArchimateDiagramModel_{view_id}.xml")
        view = View(id=view_id, name=name, folder_path=folder_path or "Views")
        self.views[view_id] = view
        self._view_files[view_id] = path
        self._view_xml_cache[view_id] = root
        self._dirty.add(path)
        self._invalidate_derived()
        return view

    @staticmethod
    def _view_subdir(folder_path: str | None) -> str:
        parts = [p for p in (folder_path or "").split("/") if p]
        if parts and parts[0] == "Views":
            parts = parts[1:]
        return "/".join(parts)

    def delete_view_from_model(self, view: View) -> None:
        path = self._view_files.pop(view.id, None)
        if path is not None:
            self._pending_delete.add(path)
            self._dirty.discard(path)
        self._view_xml_cache.pop(view.id, None)
        self.views.pop(view.id, None)
        self._invalidate_derived()

    def _invalidate_derived(self) -> None:
        self._element_to_views = None
        self._ref_index = None

    # --- Persistence ---

    def _xml_for_path(self, path: str) -> etree._Element | None:
        for view_id, file_path in self._view_files.items():
            if file_path == path:
                return self._view_xml_cache.get(view_id)
        for elem_id, file_path in self._element_files.items():
            if file_path == path:
                return self._element_xml.get(elem_id)
        for rel_id, file_path in self._rel_files.items():
            if file_path == path:
                return self._rel_xml.get(rel_id)
        return None

    def flush(self) -> None:
        self.assert_unchanged()

        # Render everything first: a file is only touched once every pending
        # change is known to serialize cleanly.
        staged: list[tuple[str, bytes]] = []
        for path in sorted(self._dirty):
            if not path:
                continue
            root = self._xml_for_path(path)
            if root is None:
                continue
            staged.append((path, render_grafico(root)))

        for path, payload in staged:
            file_path = Path(path)
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(payload)
        for path in self._pending_delete:
            Path(path).unlink(missing_ok=True)

        self._dirty.clear()
        self._pending_delete.clear()
        self._loaded_stamp = self._source_stamp()
