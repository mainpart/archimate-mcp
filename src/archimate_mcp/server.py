"""ArchiMate MCP Server.

Provides read and write access to ArchiMate models stored as single-file
(.archimate) or GRAFICO (coArchi split) format.

Configuration:
  ARCHIMATE_MODEL_PATH  — path to directory containing the model
  MCP_TRANSPORT         — "stdio" (default), "sse", or "streamable-http"
  MCP_HOST / MCP_PORT   — host/port for non-stdio transports
"""

import json
import logging
import os
import sys
from pathlib import Path

from fastmcp import FastMCP

from archimate_mcp.parser import ELEMENT_LAYER, VALID_RELATIONSHIP_TYPES, ArchiMateModel

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

log = logging.getLogger("archimate_mcp")
log.setLevel(os.environ.get("ARCHIMATE_LOG_LEVEL", "WARNING").upper())
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"))
    log.addHandler(_handler)

# ---------------------------------------------------------------------------
# Model loading
# ---------------------------------------------------------------------------


def detect_and_load(directory: str) -> ArchiMateModel:
    """Auto-detect model format and load it."""
    p = Path(directory)
    if not p.exists():
        log.error("Directory does not exist: %s", directory)
        raise FileNotFoundError(f"Directory does not exist: {directory}")

    # GRAFICO: model/folder.xml
    grafico_root = p / "model"
    if (grafico_root / "folder.xml").exists():
        log.info("Detected GRAFICO format at %s", grafico_root)
        from archimate_mcp.parser_grafico import GraficoModel
        return GraficoModel(str(grafico_root))

    # Single-file: *.archimate
    archimate_files = list(p.glob("*.archimate"))
    # Filter out .bak files
    archimate_files = [f for f in archimate_files if not f.name.endswith(".bak")]
    if archimate_files:
        log.info("Detected single-file format: %s", archimate_files[0])
        from archimate_mcp.parser_single import SingleFileModel
        return SingleFileModel(str(archimate_files[0]))

    raise ValueError(f"No ArchiMate model found in {directory}")


model_path = os.environ.get("ARCHIMATE_MODEL_PATH", "")
model: ArchiMateModel | None = None

if model_path:
    try:
        model = detect_and_load(model_path)
        log.info("Model loaded: %d elements, %d relationships, %d views",
                 len(model.elements), len(model.relationships), len(model.views))
    except Exception as e:
        log.error("Failed to load model: %s", e)
else:
    log.warning("ARCHIMATE_MODEL_PATH not set")

# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

_ELEMENT_TYPES_DOC = ", ".join(sorted(ELEMENT_LAYER.keys()))
_REL_TYPES_DOC = ", ".join(sorted(VALID_RELATIONSHIP_TYPES))

mcp = FastMCP(
    "archimate",
    instructions=(
        "ArchiMate model tools. Read and write access to elements, relationships, "
        "and views in an ArchiMate model file (Archi tool format)."
    ),
)


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _require_model() -> ArchiMateModel:
    if model is None:
        raise RuntimeError("Model not loaded. Set ARCHIMATE_MODEL_PATH environment variable.")
    return model


# ---------------------------------------------------------------------------
# READ Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def list_views(folder: str | None = None) -> str:
    """List all views/diagrams in the ArchiMate model.

    Args:
        folder: Optional substring filter on folder path (case-insensitive).

    Returns:
        JSON: {views: [{id, name, folderPath}], count}.
    """
    m = _require_model()
    return _json(m.list_views(folder))


@mcp.tool()
async def get_view(view_id: str, include_visual: bool = False) -> str:
    """Get full content of a view/diagram with resolved element names, types,
    properties, and relations.

    Elements are returned as a flat list; nesting is expressed via parentId.
    Relations on each element include only those connections present on this view.

    Args:
        view_id: View ID (from list_views).
        include_visual: If True, include visual layout info (x, y, width, height
            on elements; bendpoints on connections; fillColor, lineColor, fontColor).
            Default False.

    Returns:
        JSON: {id, name, folderPath, elements[], notes[], groups[], references[]}.

    Element types: ApplicationComponent, ApplicationInterface, BusinessProcess,
        Node, Artifact, DataObject, Capability, etc.
    Relationship types used as keys in relations: ServingRelationship,
        RealizationRelationship, AccessRelationship, AggregationRelationship, etc.
    """
    m = _require_model()
    return _json(m.get_view_content(view_id, include_visual))


@mcp.tool()
async def get_element(element_id: str | None = None, name: str | None = None) -> str:
    """Get details of a specific ArchiMate element by ID or exact name.

    Returns ALL relations from the model (not limited to a single view),
    split into outgoing/incoming and grouped by relationship type.
    Also returns a list of views where the element appears.

    Args:
        element_id: Element ID (preferred, unambiguous).
        name: Exact element name. If multiple elements match, returns all.

    Valid element types: {element_types}
    Valid relationship types: {rel_types}
    """.format(element_types=_ELEMENT_TYPES_DOC, rel_types=_REL_TYPES_DOC)
    m = _require_model()
    return _json(m.get_element_detail(element_id, name))


@mcp.tool()
async def search_elements(
    query: str,
    element_type: str | None = None,
    layer: str | None = None,
    limit: int = 50,
) -> str:
    """Search elements by name (case-insensitive substring match).

    Args:
        query: Search string matched against element names.
        element_type: Optional filter by ArchiMate element type.
            Valid values: {element_types}
        layer: Optional filter by architecture layer.
            Valid values: strategy, business, application, technology,
            motivation, implementation, other.
        limit: Max results (default 50).

    Returns:
        JSON: {{results: [{{elementId, name, type, layer}}], count, totalMatches}}.
    """.format(element_types=_ELEMENT_TYPES_DOC)
    m = _require_model()
    return _json(m.search_elements(query, element_type, layer, limit))


# ---------------------------------------------------------------------------
# WRITE Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def add_element(
    name: str,
    type: str,
    documentation: str | None = None,
    properties: dict[str, str] | None = None,
) -> str:
    """Create a new element in the ArchiMate model.

    The element is placed in the appropriate layer folder based on its type.

    Args:
        name: Element name.
        type: ArchiMate element type. Valid values: {element_types}
        documentation: Optional description text.
        properties: Optional key-value properties, e.g. {{"status": "develop", "team": "dc"}}.

    Returns:
        JSON: {{elementId, name, type, layer}}.
    """.format(element_types=_ELEMENT_TYPES_DOC)
    m = _require_model()
    elem = m.add_model_element(name, type, documentation, properties)
    m.flush()
    return _json({
        "elementId": elem.id,
        "name": elem.name,
        "type": elem.type,
        "layer": elem.layer,
    })


@mcp.tool()
async def edit_view(
    operations: list[dict],
    view_id: str | None = None,
    name: str | None = None,
    folder_path: str | None = None,
) -> str:
    """Create a new view or edit an existing one using patch operations.

    If view_id is omitted, creates a new view (name required).
    Operations are applied sequentially — order matters.

    Args:
        operations: List of patch operations. Each is a dict with "op" and "type":

            Add operations (op="add"):
              type="element":    {{elementId, parentId?, label?, x?, y?, width?, height?}}
              type="connection": {{sourceId, targetId, relationType, name?}}
                  relationType valid values: {rel_types}
                  Auto-creates relationship in model if not exists.
              type="note":       {{content, linkedToIds?}}
              type="group":      {{name, elementIds?}}

            Remove operations (op="remove"):
              type="element":    {{elementId}} — removes from view only, not from model.
              type="connection": {{sourceId, targetId, relationType}}
              type="note":       {{noteId}}
              type="group":      {{groupId}}

        view_id: Existing view ID to edit. Omit to create a new view.
        name: View name (required when creating a new view).
        folder_path: Folder path for new views (e.g. "Views/landscapes").

    Returns:
        JSON: {{viewId, name, operationsApplied, errors}}.
    """.format(rel_types=_REL_TYPES_DOC)
    m = _require_model()

    if view_id is None:
        if not name:
            return _json({"error": "name is required when creating a new view"})
        view = m.create_view_in_model(name, folder_path)
        view_id = view.id
    else:
        view = m.views.get(view_id)
        if not view:
            return _json({"error": f"View {view_id} not found"})

    result = m.apply_view_operations(view_id, operations)
    m.flush()

    return _json({
        "viewId": view_id,
        "name": view.name if view else name,
        **result,
    })


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    kwargs: dict = {}
    if transport in ("sse", "streamable-http"):
        kwargs["host"] = os.environ.get("MCP_HOST", "0.0.0.0")
        kwargs["port"] = int(os.environ.get("MCP_PORT", "8000"))
    mcp.run(transport=transport, **kwargs)


if __name__ == "__main__":
    main()
