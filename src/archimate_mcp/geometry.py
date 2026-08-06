"""Diagram geometry: absolute coordinates outward, Archi's relative ones inward.

Two things in Archi's storage format would leak into every caller if they were
passed through as-is.

**Nested elements store coordinates relative to their parent.** Nesting on real
diagrams runs five levels deep, so a caller placing a box would have to add up
the whole chain and would eventually get it wrong. Absolute coordinates go out
and come in; the chain arithmetic stays here.

**A quarter of bendpoints have no single absolute position.** Archi inherits
``RelativeBendpoint`` from GEF: a bendpoint stores ``startX/startY`` as an offset
from the source centre and ``endX/endY`` as an offset from the target centre, and
the drawn point is a blend of the two. On the real model 552 of 2125 resolvable
bendpoints put those two derivations in different places — median 19 px apart,
worst case 1519 px, and only 123 of them explained by centre rounding. So reading
reports both points when they disagree rather than inventing one truth, and
writing takes one point and says out loud that it normalized.
"""

from __future__ import annotations

from typing import Any

from lxml import etree

from archimate_mcp.xmlio import remove_child

Bounds = dict[str, int]


# ---------------------------------------------------------------------------
# Bounds
# ---------------------------------------------------------------------------


def read_bounds(el: etree._Element) -> Bounds | None:
    for child in el:
        if isinstance(child.tag, str) and etree.QName(child.tag).localname == "bounds":
            return {
                "x": int(child.get("x", "0")),
                "y": int(child.get("y", "0")),
                "w": int(child.get("width", "0")),
                "h": int(child.get("height", "0")),
            }
    return None


def write_bounds(el: etree._Element, x: int | None = None, y: int | None = None,
                 w: int | None = None, h: int | None = None) -> bool:
    """Set whichever of x/y/w/h were given. Returns True if anything changed."""
    target = None
    for child in el:
        if isinstance(child.tag, str) and etree.QName(child.tag).localname == "bounds":
            target = child
            break
    if target is None:
        target = etree.SubElement(el, "bounds")

    changed = False
    for attr, value in (("x", x), ("y", y), ("width", w), ("height", h)):
        if value is None:
            continue
        if target.get(attr) != str(value):
            target.set(attr, str(value))
            changed = True
    return changed


def to_absolute(bounds: Bounds, parent_origin: tuple[int, int]) -> Bounds:
    return {**bounds, "x": bounds["x"] + parent_origin[0], "y": bounds["y"] + parent_origin[1]}


def to_relative(x: int, y: int, parent_origin: tuple[int, int]) -> tuple[int, int]:
    return x - parent_origin[0], y - parent_origin[1]


def centre(bounds: Bounds) -> tuple[int, int]:
    return bounds["x"] + bounds["w"] // 2, bounds["y"] + bounds["h"] // 2


# ---------------------------------------------------------------------------
# Bendpoints
# ---------------------------------------------------------------------------


def read_bendpoints(conn: etree._Element, source_centre: tuple[int, int] | None,
                    target_centre: tuple[int, int] | None) -> list[dict[str, Any]]:
    """Absolute bendpoints, reporting both derivations when they disagree.

    A bendpoint whose ends agree comes back as ``{"x":…, "y":…}``. One whose ends
    disagree comes back as ``{"x":…, "y":…, "endX":…, "endY":…}`` — the first pair
    derived from the source, the second from the target — so nothing is passed off
    as a single position that the file does not actually contain.
    """
    points: list[dict[str, Any]] = []
    for child in conn:
        if not isinstance(child.tag, str):
            continue
        if etree.QName(child.tag).localname not in ("bendpoint", "bendpoints"):
            continue

        # Missing attributes read as 0 — that is how Archi writes them too, and
        # 346 bendpoints in the model rely on it.
        start_x = int(child.get("startX", "0"))
        start_y = int(child.get("startY", "0"))
        end_x = int(child.get("endX", "0"))
        end_y = int(child.get("endY", "0"))

        if source_centre is None or target_centre is None:
            points.append({"startX": start_x, "startY": start_y,
                           "endX": end_x, "endY": end_y, "unresolved": True})
            continue

        from_source = (source_centre[0] + start_x, source_centre[1] + start_y)
        from_target = (target_centre[0] + end_x, target_centre[1] + end_y)
        point: dict[str, Any] = {"x": from_source[0], "y": from_source[1]}
        if from_source != from_target:
            point["endX"], point["endY"] = from_target
        points.append(point)
    return points


def write_bendpoints(conn: etree._Element, points: list[dict[str, int]],
                     source_centre: tuple[int, int],
                     target_centre: tuple[int, int]) -> None:
    """Replace a connection's bendpoints with absolute points, normalized.

    Each point is written into both offset pairs, so the two derivations agree
    afterwards. Callers are told this happened via ``normalized`` in the response
    rather than discovering it later in Archi.
    """
    for child in list(conn):
        if isinstance(child.tag, str) and etree.QName(child.tag).localname in ("bendpoint", "bendpoints"):
            remove_child(conn, child)

    tag = _bendpoint_tag(conn)
    for point in points:
        x, y = int(point["x"]), int(point["y"])
        bp = etree.SubElement(conn, tag)
        bp.set("startX", str(x - source_centre[0]))
        bp.set("startY", str(y - source_centre[1]))
        bp.set("endX", str(x - target_centre[0]))
        bp.set("endY", str(y - target_centre[1]))


def _bendpoint_tag(conn: etree._Element) -> str:
    """Single-file uses <bendpoint>, GRAFICO uses <bendpoints>."""
    return "bendpoints" if etree.QName(conn.tag).localname == "sourceConnections" else "bendpoint"


# ---------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------

COLOR_ATTRS = {"fill": "fillColor", "line": "lineColor", "font": "fontColor"}


def read_style(el: etree._Element) -> dict[str, str]:
    style: dict[str, str] = {}
    for short, attr in COLOR_ATTRS.items():
        value = el.get(attr)
        if value:
            style[short] = value
    return style


def write_style(el: etree._Element, **colors: str | None) -> bool:
    """Set fill/line/font. An empty string clears the attribute back to the default."""
    changed = False
    for short, value in colors.items():
        attr = COLOR_ATTRS.get(short)
        if attr is None or value is None:
            continue
        if value == "":
            if el.get(attr) is not None:
                del el.attrib[attr]
                changed = True
        elif el.get(attr) != value:
            el.set(attr, value)
            changed = True
    return changed
