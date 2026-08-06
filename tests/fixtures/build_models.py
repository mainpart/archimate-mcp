"""Builds the fixture models the suite runs against.

One synthetic model, emitted in both formats. It is small enough to read in one
sitting and deliberately carries the damage and the awkward shapes the server
exists to handle:

  * a name shared by three element types, and a name shared by four elements of
    one type — the two ambiguity tiers;
  * elements with no name at all;
  * a relationship id used twice, so loading reports damage;
  * the same (source, type, target) triple written twice, so a triple is not a
    key;
  * bendpoints whose two derivations disagree;
  * three levels of nesting on a diagram;
  * a group holding elements and a group holding only a note;
  * documentation carrying CRLF, a quote and a literal `>` — the escaping cases.

Run after changing anything here:

    uv run python tests/fixtures/build_models.py
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from archimate_mcp.xmlio import render, render_grafico

OUT_SINGLE = ROOT / "tests" / "models" / "single"
OUT_GRAFICO = ROOT / "tests" / "models" / "grafico"

NS_ARCHIMATE = "http://www.archimatetool.com/archimate"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
XSI_TYPE = f"{{{NS_XSI}}}type"
FONT = "1|Segoe UI|9.0|0|WINDOWS|1|0|0|0|0|0|0|0|0|1|0|0|0|0|Segoe UI"


def oid(*parts: str) -> str:
    """A stable id — the fixture must not change from one build to the next."""
    return "id-" + hashlib.md5("/".join(parts).encode()).hexdigest()[:32]


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------

# (name, type, documentation, properties)
BUSINESS = [
    ("Customer", "BusinessActor", "", {}),
    ("Place an order", "BusinessProcess", "", {}),
    ("Ordering", "BusinessService", "", {}),
    ("Ordering", "Product", "", {}),
]

APPLICATION = [
    ("acme-suite", "ApplicationComponent", "The whole thing, as sold.", {}),
    ("Ordering", "ApplicationService", "", {}),
    ("storefront", "ApplicationComponent",
     ('Serves the shop.\r\nRuns behind the CDN — anything with a `>` in the path is '
      'rejected,\r\nand a header of "Accept: */*" is answered with JSON.'),
     {"team": "web", "status": "production"}),
    ("order-service", "ApplicationComponent",
     "Owns the order lifecycle. Emits every state change onto kafka.",
     {"team": "platform", "status": "production", "repository": "acme/order-service"}),
    ("payment-service", "ApplicationComponent", "Takes the money.",
     {"team": "payments", "status": "production"}),
    ("shipping-service", "ApplicationComponent", "Books the carrier.",
     {"team": "logistics", "status": "production"}),
    ("catalog-service", "ApplicationComponent", "Products and prices.",
     {"team": "platform", "status": "production", "owner": ""}),
    ("notification-service", "ApplicationComponent",
     "Reads kafka and sends the mail.", {"team": "platform", "status": "production"}),
    ("legacy-billing", "ApplicationComponent", "Being retired.",
     {"team": "payments", "status": "deprecated"}),
    ("platform-sdk", "ApplicationComponent", "", {"team": "platform"}),
    ("audit-sdk", "ApplicationComponent", "", {"team": "platform"}),
    ("", "ApplicationComponent", "", {}),
    ("", "ApplicationService", "", {}),
    ("REST", "ApplicationInterface", "", {}),
    ("REST", "ApplicationInterface", "", {}),
    ("REST", "ApplicationInterface", "", {}),
    ("REST", "ApplicationInterface", "", {}),
    ("order-service /v1/orders | rest api", "ApplicationInterface", "", {}),
    ("payment-service /v1/payments | rest api", "ApplicationInterface", "", {}),
    ("shipping-service /v1/shipments | rest api", "ApplicationInterface", "", {}),
    ("catalog-service /v1/products | rest api", "ApplicationInterface", "", {}),
    ("order", "DataObject", "", {}),
    ("payment", "DataObject", "", {}),
    ("shipment", "DataObject", "", {}),
    ("audit-log", "DataObject", "", {}),
]

TECHNOLOGY = [
    ("kubernetes", "Node", "", {}),
    ("postgres", "SystemSoftware", "", {}),
]

# (source, type, target, name, accessType, tag) — tag disambiguates repeats
RELATIONS = [
    ("acme-suite", "Aggregation", "order-service", "", None, "1"),
    ("acme-suite", "Aggregation", "payment-service", "", None, "1"),
    ("acme-suite", "Aggregation", "shipping-service", "", None, "1"),
    ("acme-suite", "Aggregation", "catalog-service", "", None, "1"),
    ("acme-suite", "Aggregation", "storefront", "", None, "1"),
    ("acme-suite", "Aggregation", "notification-service", "", None, "1"),

    ("storefront", "Composition", "platform-sdk", "", None, "1"),
    ("platform-sdk", "Composition", "audit-sdk", "", None, "1"),

    ("order-service", "Realization", "order-service /v1/orders | rest api", "", None, "1"),
    ("payment-service", "Realization", "payment-service /v1/payments | rest api", "", None, "1"),
    ("shipping-service", "Realization", "shipping-service /v1/shipments | rest api", "", None, "1"),
    ("catalog-service", "Realization", "catalog-service /v1/products | rest api", "", None, "1"),

    ("storefront", "Serving", "order-service", "HTTPS", None, "1"),
    # The same triple twice: a triple is not a key, and disconnect must take one.
    ("storefront", "Serving", "order-service", "HTTP/2", None, "2"),
    ("storefront", "Serving", "catalog-service /v1/products | rest api", "HTTPS", None, "1"),
    ("order-service", "Serving", "payment-service /v1/payments | rest api", "HTTPS", None, "1"),
    ("order-service", "Serving", "shipping-service /v1/shipments | rest api", "HTTPS", None, "1"),
    ("audit-sdk", "Serving", "order-service /v1/orders | rest api", "HTTPS", None, "1"),
    ("legacy-billing", "Serving", "payment-service /v1/payments | rest api", "HTTPS", None, "1"),
    ("notification-service", "Serving", "order-service", "HTTPS", None, "1"),

    ("order-service", "Access", "order", "", "write", "1"),
    ("order-service", "Access", "payment", "", "read", "1"),
    ("shipping-service", "Access", "shipment", "", "readwrite", "1"),
    # Two Access edges between the same pair, so targets must carry ids.
    ("audit-sdk", "Access", "audit-log", "", "write", "1"),
    ("audit-sdk", "Access", "audit-log", "", "read", "2"),

    ("kubernetes", "Assignment", "order-service", "", None, "1"),
    ("postgres", "Assignment", "order-service", "", None, "1"),
    ("Place an order", "Realization", "Ordering#BusinessService", "", None, "1"),
    ("Ordering#ApplicationService", "Realization", "Ordering#BusinessService", "", None, "1"),
    ("Customer", "Association", "Place an order", "", None, "1"),
]

ACCESS_CODE = {"write": "0", "read": "1", "access": "2", "readwrite": "3"}

REL_SUFFIX = {
    "Aggregation": "AggregationRelationship",
    "Composition": "CompositionRelationship",
    "Realization": "RealizationRelationship",
    "Serving": "ServingRelationship",
    "Access": "AccessRelationship",
    "Assignment": "AssignmentRelationship",
    "Association": "AssociationRelationship",
}

# A relationship id used twice. The second occurrence displaces the first, which
# is what the loader must announce rather than swallow.
DUPLICATED = ("audit-sdk", "Access", "audit-log", "2")


class Ids:
    """Names resolve to ids; `name#Type` picks between namesakes."""

    def __init__(self) -> None:
        self.by_key: dict[str, str] = {}
        self.by_name: dict[str, list[str]] = {}

    def add(self, name: str, type_: str, index: int) -> str:
        element_id = oid("element", name, type_, str(index))
        self.by_key[f"{name}#{type_}#{index}"] = element_id
        self.by_key.setdefault(f"{name}#{type_}", element_id)
        self.by_name.setdefault(name, []).append(element_id)
        return element_id

    def resolve(self, ref: str) -> str:
        if ref in self.by_key:
            return self.by_key[ref]
        found = self.by_name.get(ref, [])
        if len(found) != 1:
            raise KeyError(f"{ref!r} resolves to {len(found)} elements")
        return found[0]


def rel_id(source: str, type_: str, target: str, tag: str) -> str:
    if (source, type_, target, tag) == DUPLICATED:
        return rel_id(*DUPLICATED[:3], "1")
    return oid("rel", source, type_, target, tag)


# ---------------------------------------------------------------------------
# Single-file
# ---------------------------------------------------------------------------


def sub(parent, tag: str, **attrs) -> etree._Element:
    node = etree.SubElement(parent, tag)
    for key, value in attrs.items():
        if value is None:
            continue
        node.set("xsi:type" if key == "xsi_type" else key, str(value))
    return node


def concept(folder, name: str, type_: str, doc: str, props: dict, element_id: str) -> None:
    node = etree.SubElement(folder, "element")
    node.set(XSI_TYPE, f"archimate:{type_}")
    if name:
        node.set("name", name)
    node.set("id", element_id)
    if doc:
        etree.SubElement(node, "documentation").text = doc
    for key, value in props.items():
        prop = etree.SubElement(node, "property")
        prop.set("key", key)
        prop.set("value", value)


def diagram_object(parent, diag_id: str, element_id: str, x: int, y: int,
                   w: int = 180, h: int = 60, fill: str | None = None) -> etree._Element:
    node = etree.SubElement(parent, "child")
    node.set(XSI_TYPE, "archimate:DiagramObject")
    node.set("id", diag_id)
    node.set("font", FONT)
    node.set("fontColor", "#000000")
    if fill:
        node.set("fillColor", fill)
    node.set("textPosition", "1")
    node.set("archimateElement", element_id)
    bounds = etree.SubElement(node, "bounds")
    for key, value in (("x", x), ("y", y), ("width", w), ("height", h)):
        bounds.set(key, str(value))
    return node


def connection(parent, conn_id: str, source: str, target: str, relationship: str,
               bendpoints: list[dict] | None = None) -> etree._Element:
    node = etree.SubElement(parent, "sourceConnection")
    node.set(XSI_TYPE, "archimate:Connection")
    node.set("id", conn_id)
    node.set("font", FONT)
    node.set("fontColor", "#000000")
    node.set("textPosition", "2")
    node.set("source", source)
    node.set("target", target)
    node.set("archimateRelationship", relationship)
    for point in bendpoints or []:
        bend = etree.SubElement(node, "bendpoint")
        for key in ("startX", "startY", "endX", "endY"):
            if key in point:
                bend.set(key, str(point[key]))
    return node


def build_single() -> bytes:
    ids = Ids()
    root = etree.Element(f"{{{NS_ARCHIMATE}}}model",
                         nsmap={"xsi": NS_XSI, "archimate": NS_ARCHIMATE})
    root.set("name", "acme-shop")
    root.set("id", oid("model"))
    root.set("version", "5.0.0")

    layers = {}
    for label, folder_type in (("Business", "business"), ("Application", "application"),
                               ("Technology", "technology"), ("Other", "other")):
        folder = etree.SubElement(root, "folder")
        folder.set("name", label)
        folder.set("id", oid("folder", label))
        folder.set("type", folder_type)
        layers[label] = folder

    services = etree.SubElement(layers["Application"], "folder")
    services.set("name", "services")
    services.set("id", oid("folder", "services"))

    for index, (name, type_, doc, props) in enumerate(BUSINESS):
        concept(layers["Business"], name, type_, doc, props, ids.add(name, type_, index))
    for index, (name, type_, doc, props) in enumerate(APPLICATION):
        parent = services if type_ == "ApplicationComponent" else layers["Application"]
        concept(parent, name, type_, doc, props, ids.add(name, type_, index))
    for index, (name, type_, doc, props) in enumerate(TECHNOLOGY):
        concept(layers["Technology"], name, type_, doc, props, ids.add(name, type_, index))

    relations = etree.SubElement(root, "folder")
    relations.set("name", "Relations")
    relations.set("id", oid("folder", "Relations"))
    relations.set("type", "relations")

    edges: dict[tuple, str] = {}
    for source, type_, target, name, access, tag in RELATIONS:
        node = etree.SubElement(relations, "element")
        node.set(XSI_TYPE, f"archimate:{REL_SUFFIX[type_]}")
        if name:
            node.set("name", name)
        identifier = rel_id(source, type_, target, tag)
        node.set("id", identifier)
        node.set("source", ids.resolve(source))
        node.set("target", ids.resolve(target))
        if access is not None:
            node.set("accessType", ACCESS_CODE[access])
        edges[(source, type_, target, tag)] = identifier

    views = etree.SubElement(root, "folder")
    views.set("name", "Views")
    views.set("id", oid("folder", "Views"))
    views.set("type", "diagrams")
    landscapes = etree.SubElement(views, "folder")
    landscapes.set("name", "landscapes")
    landscapes.set("id", oid("folder", "landscapes"))

    _landscape_orders(landscapes, ids, edges)
    _design_payments(landscapes, ids, edges)
    _landscape_billing(landscapes, ids)
    _capability_map(views, ids, edges)

    return render(root)


def _view(parent, name: str) -> etree._Element:
    node = etree.SubElement(parent, "element")
    node.set(XSI_TYPE, "archimate:ArchimateDiagramModel")
    node.set("name", name)
    node.set("id", oid("view", name))
    return node


def _landscape_orders(parent, ids: Ids, edges: dict) -> None:
    """The main diagram: nesting three deep, a legend group, bent connections."""
    view = _view(parent, "landscape_orders")
    def diag(*parts: str) -> str:
        return oid("diag", "landscape_orders", *parts)

    # storefront > platform-sdk > audit-sdk
    storefront = diagram_object(view, diag("storefront"), ids.resolve("storefront"),
                                40, 40, 420, 220, fill="#eef4ff")
    sdk = diagram_object(storefront, diag("platform-sdk"), ids.resolve("platform-sdk"),
                         20, 60, 380, 140)
    audit = diagram_object(sdk, diag("audit-sdk"), ids.resolve("audit-sdk"), 20, 60, 340, 60)

    order = diagram_object(view, diag("order-service"), ids.resolve("order-service"), 560, 60)
    payment = diagram_object(view, diag("payment-service"), ids.resolve("payment-service"),
                             560, 200)
    shipping = diagram_object(view, diag("shipping-service"), ids.resolve("shipping-service"),
                              560, 340)
    catalog = diagram_object(view, diag("catalog-service"), ids.resolve("catalog-service"),
                             560, 480)
    notify = diagram_object(view, diag("notification-service"),
                            ids.resolve("notification-service"), 560, 620)
    legacy = diagram_object(view, diag("legacy-billing"), ids.resolve("legacy-billing"),
                            880, 200)

    orders_api = diagram_object(view, diag("orders-api"),
                                ids.resolve("order-service /v1/orders | rest api"), 880, 60)
    payments_api = diagram_object(view, diag("payments-api"),
                                  ids.resolve("payment-service /v1/payments | rest api"),
                                  880, 340)
    shipments_api = diagram_object(view, diag("shipments-api"),
                                   ids.resolve("shipping-service /v1/shipments | rest api"),
                                   880, 480)
    products_api = diagram_object(view, diag("products-api"),
                                  ids.resolve("catalog-service /v1/products | rest api"),
                                  880, 620)
    order_data = diagram_object(view, diag("order-data"), ids.resolve("order"), 1200, 60)
    audit_data = diagram_object(view, diag("audit-data"), ids.resolve("audit-log"), 1200, 200)

    connection(storefront, diag("c1"), storefront.get("id"), order.get("id"),
               edges[("storefront", "Serving", "order-service", "1")],
               # Two derivations of one point that do not agree — the case the
               # server reports rather than averages.
               [{"startX": 120, "startY": 40, "endX": -80, "endY": 20}])
    # The second storefront -> order-service relationship exists in the model but
    # is not drawn here, so this view's connection count equals its edge count.
    connection(storefront, diag("c3"), storefront.get("id"), products_api.get("id"),
               edges[("storefront", "Serving", "catalog-service /v1/products | rest api", "1")],
               [{"startX": 60, "startY": 300, "endX": 60, "endY": 300}])
    connection(audit, diag("c4"), audit.get("id"), orders_api.get("id"),
               edges[("audit-sdk", "Serving", "order-service /v1/orders | rest api", "1")])
    connection(audit, diag("c5"), audit.get("id"), audit_data.get("id"),
               edges[("audit-sdk", "Access", "audit-log", "1")])
    connection(audit, diag("c6"), audit.get("id"), audit_data.get("id"),
               edges[("audit-sdk", "Access", "audit-log", "2")])
    connection(order, diag("c7"), order.get("id"), orders_api.get("id"),
               edges[("order-service", "Realization", "order-service /v1/orders | rest api", "1")])
    connection(order, diag("c8"), order.get("id"), payments_api.get("id"),
               edges[("order-service", "Serving",
                      "payment-service /v1/payments | rest api", "1")],
               [{"startX": 200, "startY": 90, "endX": -140, "endY": 30}])
    connection(order, diag("c9"), order.get("id"), shipments_api.get("id"),
               edges[("order-service", "Serving",
                      "shipping-service /v1/shipments | rest api", "1")],
               # Both derivations land on (800, 300): source centre (650, 90),
               # target centre (970, 510). Reads return one point, not two.
               [{"startX": 150, "startY": 210, "endX": -170, "endY": -210}])
    connection(order, diag("c10"), order.get("id"), order_data.get("id"),
               edges[("order-service", "Access", "order", "1")])
    connection(payment, diag("c11"), payment.get("id"), payments_api.get("id"),
               edges[("payment-service", "Realization",
                      "payment-service /v1/payments | rest api", "1")])
    connection(shipping, diag("c12"), shipping.get("id"), shipments_api.get("id"),
               edges[("shipping-service", "Realization",
                      "shipping-service /v1/shipments | rest api", "1")])
    connection(catalog, diag("c13"), catalog.get("id"), products_api.get("id"),
               edges[("catalog-service", "Realization",
                      "catalog-service /v1/products | rest api", "1")])
    connection(notify, diag("c14"), notify.get("id"), order.get("id"),
               edges[("notification-service", "Serving", "order-service", "1")])
    connection(legacy, diag("c15"), legacy.get("id"), payments_api.get("id"),
               edges[("legacy-billing", "Serving",
                      "payment-service /v1/payments | rest api", "1")])

    for node, conn_ids in ((order, ["c1", "c14"]), (orders_api, ["c4", "c7"]),
                           (payments_api, ["c8", "c11", "c15"]),
                           (shipments_api, ["c9", "c12"]),
                           (products_api, ["c3", "c13"]), (order_data, ["c10"]),
                           (audit_data, ["c5", "c6"])):
        node.set("targetConnections", " ".join(diag(c) for c in conn_ids))

    # A legend: a group holding a note and nothing else.
    group = etree.SubElement(view, "child")
    group.set(XSI_TYPE, "archimate:Group")
    group.set("id", diag("legend"))
    group.set("name", "legend")
    group.set("font", FONT)
    group.set("textAlignment", "1")
    group.set("borderType", "1")
    bounds = etree.SubElement(group, "bounds")
    for key, value in (("x", 40), ("y", 400), ("width", 420), ("height", 160)):
        bounds.set(key, str(value))
    note = etree.SubElement(group, "child")
    note.set(XSI_TYPE, "archimate:Note")
    note.set("id", diag("legend-note"))
    note.set("textAlignment", "1")
    note_bounds = etree.SubElement(note, "bounds")
    for key, value in (("x", 20), ("y", 30), ("width", 380), ("height", 110)):
        note_bounds.set(key, str(value))
    etree.SubElement(note, "content").text = \
        "Boxes are components, arrows are what serves what.\r\nDrawn by hand."



def _design_payments(parent, ids: Ids, edges: dict) -> None:
    view = _view(parent, "design_payments")
    def diag(*parts: str) -> str:
        return oid("diag", "design_payments", *parts)

    payment = diagram_object(view, diag("payment-service"), ids.resolve("payment-service"),
                             40, 40)
    legacy = diagram_object(view, diag("legacy-billing"), ids.resolve("legacy-billing"), 40, 180)
    api = diagram_object(view, diag("payments-api"),
                         ids.resolve("payment-service /v1/payments | rest api"), 360, 100)
    data = diagram_object(view, diag("payment-data"), ids.resolve("payment"), 680, 100)
    order = diagram_object(view, diag("order-service"), ids.resolve("order-service"), 360, 260)

    connection(payment, diag("p1"), payment.get("id"), api.get("id"),
               edges[("payment-service", "Realization",
                      "payment-service /v1/payments | rest api", "1")])
    connection(legacy, diag("p2"), legacy.get("id"), api.get("id"),
               edges[("legacy-billing", "Serving",
                      "payment-service /v1/payments | rest api", "1")])
    connection(order, diag("p3"), order.get("id"), api.get("id"),
               edges[("order-service", "Serving",
                      "payment-service /v1/payments | rest api", "1")])
    connection(order, diag("p4"), order.get("id"), data.get("id"),
               edges[("order-service", "Access", "payment", "1")])
    api.set("targetConnections", " ".join(diag(c) for c in ("p1", "p2", "p3")))
    data.set("targetConnections", diag("p4"))


def _landscape_billing(parent, ids: Ids) -> None:
    """Small on purpose: a test rewrites this view's name in the raw bytes."""
    view = _view(parent, "landscape_billing")
    diagram_object(view, oid("diag", "landscape_billing", "legacy"),
                   ids.resolve("legacy-billing"), 40, 40)


def _capability_map(parent, ids: Ids, edges: dict) -> None:
    """A group that holds elements rather than decoration."""
    view = _view(parent, "capability_map")
    def diag(*parts: str) -> str:
        return oid("diag", "capability_map", *parts)

    group = etree.SubElement(view, "child")
    group.set(XSI_TYPE, "archimate:Group")
    group.set("id", diag("group"))
    group.set("name", "the suite")
    group.set("font", FONT)
    group.set("textAlignment", "1")
    group.set("borderType", "1")
    bounds = etree.SubElement(group, "bounds")
    for key, value in (("x", 40), ("y", 40), ("width", 640), ("height", 520)):
        bounds.set(key, str(value))

    members = ["order-service", "payment-service", "shipping-service", "catalog-service",
               "notification-service", "storefront", "legacy-billing"]
    for row, member in enumerate(members):
        diagram_object(group, diag(member), ids.resolve(member), 20, 20 + row * 70)

    suite = diagram_object(view, diag("acme-suite"), ids.resolve("acme-suite"), 760, 240)
    for member in members:
        key = ("acme-suite", "Aggregation", member, "1")
        if key in edges:
            connection(suite, diag("g", member), suite.get("id"), diag(member), edges[key])


# ---------------------------------------------------------------------------
# GRAFICO
# ---------------------------------------------------------------------------

GRAFICO_ELEMENTS = [
    ("order-service", "ApplicationComponent", "Owns the order lifecycle.",
     {"team": "platform", "status": "production"}),
    ("payment-service", "ApplicationComponent", "Takes the money.", {"team": "payments"}),
    ("shipping-service", "ApplicationComponent", "Books the carrier.", {"team": "logistics"}),
    ("storefront", "ApplicationComponent", "", {"team": "web"}),
    ("order-service /v1/orders | rest api", "ApplicationInterface", "", {}),
    ("order", "DataObject", "", {}),
]

GRAFICO_RELATIONS = [
    ("storefront", "Serving", "order-service", "HTTPS", None),
    ("order-service", "Realization", "order-service /v1/orders | rest api", "", None),
    ("order-service", "Access", "order", "", "write"),
    ("order-service", "Serving", "payment-service", "HTTPS", None),
    ("order-service", "Serving", "shipping-service", "HTTPS", None),
]


def grafico_file(tag: str, attrs: dict, children: list | None = None, *,
                 xsi: bool = False):
    node = etree.Element(f"{{{NS_ARCHIMATE}}}{tag}",
                         nsmap={"xsi": NS_XSI, "archimate": NS_ARCHIMATE} if xsi
                         else {"archimate": NS_ARCHIMATE})
    for key, value in attrs.items():
        node.set(key, value)
    for child in children or []:
        node.append(child)
    return node


def write_grafico(path: Path, node) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(render_grafico(node))


def build_grafico(target: Path) -> None:
    model = target / "model"
    if model.exists():
        shutil.rmtree(model)

    write_grafico(model / "folder.xml", grafico_file("ArchimateModel", {
        "name": "acme-shop", "id": oid("grafico", "model"), "version": "5.0.0"}))

    application = model / "application"
    write_grafico(application / "folder.xml", grafico_file("Folder", {
        "name": "Application", "id": oid("grafico", "folder", "application"),
        "type": "application"}))
    relations_dir = model / "relations"
    write_grafico(relations_dir / "folder.xml", grafico_file("Folder", {
        "name": "Relations", "id": oid("grafico", "folder", "relations"), "type": "relations"}))
    diagrams = model / "diagrams"
    write_grafico(diagrams / "folder.xml", grafico_file("Folder", {
        "name": "Views", "id": oid("grafico", "folder", "diagrams"), "type": "diagrams"}))

    ids: dict[str, str] = {}
    types: dict[str, str] = {}
    for name, type_, doc, props in GRAFICO_ELEMENTS:
        element_id = oid("grafico", "element", name, type_)
        ids[name] = element_id
        types[name] = type_
        attrs = {"name": name, "id": element_id}
        if doc:
            attrs["documentation"] = doc
        children = []
        for key, value in props.items():
            prop = etree.Element("properties")
            prop.set("key", key)
            prop.set("value", value)
            children.append(prop)
        write_grafico(application / f"{type_}_{element_id}.xml",
                      grafico_file(type_, attrs, children))

    rel_ids: dict[tuple, str] = {}
    for source, type_, sink, name, access in GRAFICO_RELATIONS:
        suffix = REL_SUFFIX[type_]
        identifier = oid("grafico", "rel", source, type_, sink)
        rel_ids[(source, type_, sink)] = identifier
        attrs = {"id": identifier}
        if name:
            attrs = {"name": name, **attrs}
        if access is not None:
            attrs["accessType"] = ACCESS_CODE[access]
        ends = []
        for role, endpoint in (("source", source), ("target", sink)):
            end = etree.Element(role)
            end.set(XSI_TYPE, f"archimate:{types[endpoint]}")
            end.set("href", f"{types[endpoint]}_{ids[endpoint]}.xml#{ids[endpoint]}")
            ends.append(end)
        write_grafico(relations_dir / f"{suffix}_{identifier}.xml",
                      grafico_file(suffix, attrs, ends, xsi=True))

    view_id = oid("grafico", "view", "landscape_orders")
    view = grafico_file("ArchimateDiagramModel",
                        {"name": "landscape_orders", "id": view_id}, xsi=True)
    diag_ids = {}
    for row, name in enumerate(["storefront", "order-service", "payment-service",
                                "shipping-service", "order-service /v1/orders | rest api",
                                "order"]):
        diag_id = oid("grafico", "diag", name)
        diag_ids[name] = diag_id
        child = etree.SubElement(view, "children")
        child.set(XSI_TYPE, "archimate:DiagramModelArchimateObject")
        child.set("id", diag_id)
        child.set("font", FONT)
        child.set("fontColor", "#000000")
        child.set("textPosition", "1")
        bounds = etree.SubElement(child, "bounds")
        for key, value in (("x", 40 + (row % 3) * 300), ("y", 40 + (row // 3) * 160),
                           ("width", 180), ("height", 60)):
            bounds.set(key, str(value))
        ref = etree.SubElement(child, "archimateElement")
        ref.set(XSI_TYPE, f"archimate:{types[name]}")
        ref.set("href", f"../application/{types[name]}_{ids[name]}.xml#{ids[name]}")

    write_grafico(diagrams / f"ArchimateDiagramModel_{view_id}.xml", view)


# ---------------------------------------------------------------------------

def main() -> None:
    OUT_SINGLE.mkdir(parents=True, exist_ok=True)
    (OUT_SINGLE / "model.archimate").write_bytes(build_single())
    build_grafico(OUT_GRAFICO)
    print(f"wrote {OUT_SINGLE / 'model.archimate'}")
    print(f"wrote {OUT_GRAFICO / 'model'}")


if __name__ == "__main__":
    main()
