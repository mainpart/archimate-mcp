"""Byte-exact XML serialization for Archi files.

Archi and lxml escape the same content differently. Writing a model back with
lxml defaults produces thousands of lines of diff noise in a repository shared
with the team, even when nothing changed. `archi_bytes` rewrites lxml output
into Archi's escaping conventions; `verify_structure` guards the rewrite.
"""

from __future__ import annotations

import re

from lxml import etree

_NUMERIC_ENTITY = re.compile(rb"&#(\d+);")
_TEXT_NODE = re.compile(rb">([^<]*)<")

_LXML_DECL = b"<?xml version='1.0' encoding='UTF-8'?>"
_ARCHI_DECL = b'<?xml version="1.0" encoding="UTF-8"?>'


def archi_bytes(raw: bytes) -> bytes:
    """Rewrite lxml's escaping into the form Archi itself writes.

    Four differences, in the order they must be applied:

    1. character references — Archi writes ``&#xD;``/``&#xA;`` (uppercase hex),
       lxml writes ``&#13;``/``&#10;`` (decimal);
    2. the XML declaration uses double quotes;
    3. Archi escapes ``"`` as ``&quot;`` inside text nodes, lxml leaves it literal;
    4. Archi does not escape ``>``, lxml writes ``&gt;``.

    Rules 3 and 4 must stay in this order: stripping ``&gt;`` first would let the
    text-node pattern mistake a ``>`` inside an attribute value for a tag
    boundary and mangle the quoting.
    """
    raw = _NUMERIC_ENTITY.sub(lambda m: b"&#x%X;" % int(m.group(1)), raw)
    raw = raw.replace(_LXML_DECL, _ARCHI_DECL)
    raw = _TEXT_NODE.sub(lambda m: b">" + m.group(1).replace(b'"', b"&quot;") + b"<", raw)
    raw = raw.replace(b"&gt;", b">")
    return raw


class StructuralMismatch(Exception):
    """archi_bytes produced XML that no longer matches the tree in memory."""


def _content(text: str | None) -> str:
    """Whitespace-only text is layout, not content — the renderer owns it."""
    return text if text and text.strip() else ""


def _fingerprint(node: etree._Element) -> tuple:
    """Tag, attributes, text and tail of a subtree — everything that must survive.

    Comments and processing instructions are fingerprinted too. They carry no
    ArchiMate meaning, but they are exactly the nodes `archi_bytes` reasons about
    least confidently, so leaving them out would blind the guard where it matters.
    """
    if not isinstance(node.tag, str):
        kind = "#comment" if node.tag is etree.Comment else "#pi"
        return (kind, getattr(node, "target", None), node.text or "", _content(node.tail))
    return (
        node.tag,
        tuple(sorted(node.attrib.items())),
        _content(node.text),
        _content(node.tail),
        tuple(_fingerprint(child) for child in node),
    )


def verify_structure(rendered: bytes, expected_root: etree._Element) -> None:
    """Re-parse the bytes we are about to write and compare against memory.

    `archi_bytes` rule 3 treats everything between ``>`` and ``<`` as a text
    node. That holds for today's model, but it is an assumption about structure
    rather than about syntax: a comment, a processing instruction or a CDATA
    section carrying a quote would fall under the same rule. Re-parsing costs
    one extra pass (~0.3 s on the 11.7 MB model) and rules out silent corruption
    of a shared repository.

    Raises StructuralMismatch if anything moved.
    """
    try:
        actual_root = etree.fromstring(rendered)
    except etree.XMLSyntaxError as e:
        raise StructuralMismatch(f"result does not parse as XML: {e}") from e

    if _fingerprint(actual_root) != _fingerprint(expected_root):
        raise StructuralMismatch(
            "re-parsed XML differs from the model in memory; file left untouched"
        )


def render(root: etree._Element, xml_declaration: bool = True) -> bytes:
    """Serialize a tree the way Archi would, verified against the tree itself."""
    raw = etree.tostring(
        root.getroottree(),
        xml_declaration=xml_declaration,
        encoding="UTF-8",
        pretty_print=True,
    )
    rendered = archi_bytes(raw)
    verify_structure(rendered, root)
    return rendered


def indent_new_nodes(root: etree._Element) -> None:
    """Give freshly created elements the indentation their neighbours already have.

    lxml's pretty-printer leaves a tree alone once it carries whitespace text
    nodes, so an element appended with SubElement lands with no tail and the diff
    shows one enormous line. A new node is recognisable precisely by that missing
    tail, which lets the indentation be copied from the existing siblings instead
    of assumed — and leaves every untouched node byte-for-byte as it was.
    """
    for parent in root.iter():
        if not isinstance(parent.tag, str):
            continue
        children = [c for c in parent if isinstance(c.tag, str)]
        fresh = [c for c in children if c.tail is None]
        if not fresh:
            continue

        settled = [c for c in children if c.tail is not None]
        if settled:
            close_tail = settled[-1].tail or "\n"
            child_tail = (parent.text if parent.text and not parent.text.strip()
                          else close_tail + "  ")
            settled[-1].tail = child_tail  # it is no longer the last child
        else:
            close_tail = "\n" + "  " * _depth(parent)
            child_tail = close_tail + "  "
            parent.text = child_tail

        for child in fresh[:-1]:
            child.tail = child_tail
        fresh[-1].tail = close_tail
        for child in fresh:
            _indent_subtree(child, child_tail)


def remove_child(parent: etree._Element, child: etree._Element) -> None:
    """Remove a node and leave the surrounding whitespace as it was.

    Every element's tail is the indentation that follows it, so the last child
    carries the parent's closing indent. Dropping that child without passing its
    tail on would shift the closing tag and show up as an unrelated diff line.
    """
    tail = child.tail
    was_last = child is parent[-1] if len(parent) else False
    parent.remove(child)

    if not len(parent):
        # Nothing left inside: drop the leftover indentation so the tag closes
        # itself rather than wrapping empty whitespace.
        if parent.text is not None and not parent.text.strip():
            parent.text = None
        return
    if was_last:
        parent[-1].tail = tail


def _depth(el: etree._Element) -> int:
    depth = 0
    parent = el.getparent()
    while parent is not None:
        depth += 1
        parent = parent.getparent()
    return depth


def _indent_subtree(el: etree._Element, own_tail: str) -> None:
    children = [c for c in el if isinstance(c.tag, str)]
    if not children:
        return
    inner = own_tail + "  "
    el.text = inner
    for child in children[:-1]:
        child.tail = inner
    children[-1].tail = own_tail
    for child in children:
        _indent_subtree(child, inner)


# ---------------------------------------------------------------------------
# GRAFICO (coArchi split format)
# ---------------------------------------------------------------------------
#
# GRAFICO files are written by EMF's XMIResource, not by Archi's own writer, and
# the conventions differ: every attribute goes on its own line indented four
# spaces past its element, and the closing bracket rides the last attribute.
# lxml's pretty_print puts them all on one line, so the single-file rewrite is
# not enough here — the whole document has to be laid out by hand.

_XMI_ATTR_ESCAPES = ((b"&", b"&amp;"), (b"<", b"&lt;"), (b'"', b"&quot;"),
                     (b"\t", b"&#x9;"), (b"\n", b"&#xA;"), (b"\r", b"&#xD;"))
_XMI_TEXT_ESCAPES = ((b"&", b"&amp;"), (b"<", b"&lt;"), (b"\r", b"&#xD;"))


def _xmi_escape(value: str, table: tuple) -> bytes:
    raw = value.encode("utf-8")
    for char, entity in table:
        raw = raw.replace(char, entity)
    return raw


def _qname(el: etree._Element, tag: str) -> bytes:
    """Render a tag or attribute name with the prefix the document declares."""
    if not tag.startswith("{"):
        return tag.encode("utf-8")
    uri, local = tag[1:].split("}", 1)
    for prefix, ns_uri in el.nsmap.items():
        if ns_uri == uri and prefix:
            return f"{prefix}:{local}".encode("utf-8")
    return local.encode("utf-8")


def _grafico_element(el: etree._Element, depth: int, out: list[bytes]) -> None:
    pad = b"  " * depth
    attr_pad = pad + b"    "
    name = _qname(el, el.tag)

    attrs: list[bytes] = []
    if depth == 0:
        for prefix, uri in el.nsmap.items():
            if prefix:
                attrs.append(b'xmlns:%s="%s"' % (prefix.encode(), uri.encode()))
    for key, value in el.attrib.items():
        attrs.append(b'%s="%s"' % (_qname(el, key), _xmi_escape(value, _XMI_ATTR_ESCAPES)))

    children = [c for c in el if isinstance(c.tag, str)]
    content = _content(el.text)
    text = _xmi_escape(content, _XMI_TEXT_ESCAPES) if content else b""
    empty = not children and not text

    if attrs:
        out.append(pad + b"<" + name + b"\n")
        for i, attr in enumerate(attrs):
            last = i == len(attrs) - 1
            out.append(attr_pad + attr + (b"/>\n" if last and empty else b">\n" if last else b"\n"))
    else:
        out.append(pad + b"<" + name + (b"/>\n" if empty else b">\n"))

    if empty:
        return

    if children:
        for child in children:
            _grafico_element(child, depth + 1, out)
        out.append(pad + b"</" + name + b">\n")
    else:
        # Text-only element keeps its content on the same line as the tags.
        out[-1] = out[-1].rstrip(b"\n")
        out.append(text + b"</" + name + b">\n")


def render_grafico(root: etree._Element) -> bytes:
    """Serialize a GRAFICO document in EMF XMIResource layout."""
    out: list[bytes] = []
    _grafico_element(root, 0, out)
    rendered = b"".join(out)
    verify_structure(rendered, root)
    return rendered
