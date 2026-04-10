# archimate-mcp

MCP server for [ArchiMate](https://www.archimatetool.com/) models. Provides read and write access to elements, relationships, and views.

## Supported formats

- **Single-file** (`.archimate`) — monolithic XML, produced by Archi export
- **GRAFICO** (coArchi split) — directory with per-element XML files, used by coArchi git plugin

The server auto-detects the format based on directory contents.

## Installation

```bash
uv sync
```

## Configuration

| Variable | Description |
|---|---|
| `ARCHIMATE_MODEL_PATH` | Path to **directory** containing the model (required) |
| `MCP_TRANSPORT` | `stdio` (default), `sse`, or `streamable-http` |
| `MCP_HOST` | Host for non-stdio transports (default `0.0.0.0`) |
| `MCP_PORT` | Port for non-stdio transports (default `8000`) |
| `ARCHIMATE_LOG_LEVEL` | Logging level (default `WARNING`) |

## Claude Code integration

Add to `~/.claude/settings.json`:

```json
{
  "mcpServers": {
    "archimate": {
      "command": "uv",
      "args": ["--directory", "/path/to/archimate-mcp", "run", "archimate-mcp"],
      "env": {
        "ARCHIMATE_MODEL_PATH": "/path/to/archi-repo"
      }
    }
  }
}
```

## Tools

### `list_views`

List all views/diagrams in the model.

**Args:**
- `folder` (optional) — substring filter on folder path

**Response:**
```json
{
  "views": [
    {"id": "id-abc123...", "name": "my-landscape-view", "folderPath": "Views/landscapes"}
  ],
  "count": 42
}
```

### `get_view`

Get full content of a view with resolved names, types, properties, and relations.

**Args:**
- `view_id` — view ID from `list_views`
- `include_visual` (default `false`) — include layout coordinates, colors, and bendpoints

**Response:**
```json
{
  "id": "id-abc123...",
  "name": "my-landscape-view",
  "folderPath": "Views/landscapes",
  "elements": [
    {
      "elementId": "id-7917f9...",
      "name": "my-service",
      "type": "ApplicationComponent",
      "label": null,
      "parentId": null,
      "documentation": "Main application service",
      "properties": {"status": "develop", "team": "dc"},
      "relations": {
        "ServingRelationship": [
          {"id": "id-672c45...", "name": "HTTPS", "direction": "outgoing",
           "targetName": "auth-service /oauth/token | rest api"}
        ],
        "note": [{"id": "id-c36909..."}]
      }
    }
  ],
  "notes": [
    {
      "id": "id-b4db94...",
      "content": "Text...",
      "relations": [
        {"id": "id-4de219...", "type": "ApplicationComponent", "name": "api-gateway"}
      ]
    }
  ],
  "groups": [{"id": "id-bbb...", "name": "Legend", "parentId": null}],
  "references": [{"id": "id-ddd...", "targetViewId": "id-eee...", "targetViewName": "Other View"}]
}
```

With `include_visual=true`, elements get a `visual` object:

```json
{
  "elementId": "id-xxx...",
  "visual": {"x": 1840, "y": 510, "width": 160, "height": 490,
             "fillColor": "#BBDEFB", "lineColor": "#0000FF"}
}
```

Connections get bendpoints:

```json
{
  "id": "id-xxx...", "name": "HTTPS",
  "visual": {
    "bendpoints": [{"startX": -1170, "startY": 0, "endX": -130, "endY": 320}]
  }
}
```

### `get_element`

Get element details with all model relations and list of views.

**Args:**
- `element_id` — element ID (preferred)
- `name` — exact element name

**Response:**
```json
{
  "elementId": "id-7917f9...",
  "name": "my-service",
  "type": "ApplicationComponent",
  "layer": "application",
  "documentation": "Main application service",
  "folderPath": "Application/services",
  "properties": {"status": "develop"},
  "relations": {
    "outgoing": {
      "RealizationRelationship": [
        {"id": "id-54ffc6...", "name": null, "documentation": null,
         "targetId": "id-c7f6cd...", "targetName": "...", "targetType": "ApplicationInterface"}
      ]
    },
    "incoming": {
      "ServingRelationship": [
        {"id": "id-xxx...", "name": "HTTPS",
         "sourceId": "id-e8a0ee...", "sourceName": "frontend-widget", "sourceType": "ApplicationComponent"}
      ]
    }
  },
  "views": [{"id": "id-760f...", "name": "my-landscape-view"}]
}
```

### `search_elements`

Search elements by name substring.

**Args:**
- `query` — search string (case-insensitive)
- `element_type` (optional) — filter by type (e.g. `ApplicationComponent`)
- `layer` (optional) — filter by layer (`strategy`, `business`, `application`, `technology`, `motivation`, `implementation`, `other`)
- `limit` (default 50)

**Response:**
```json
{
  "results": [
    {"elementId": "id-7917f9...", "name": "my-service", "type": "ApplicationComponent", "layer": "application"}
  ],
  "count": 1,
  "totalMatches": 1
}
```

### `add_element`

Create a new element in the model.

**Args:**
- `name` — element name
- `type` — ArchiMate type (see types below)
- `documentation` (optional)
- `properties` (optional) — key-value dict

**Response:**
```json
{"elementId": "id-generated...", "name": "my-service", "type": "ApplicationComponent", "layer": "application"}
```

### `edit_view`

Create or edit a view using patch operations.

**Args:**
- `operations` — list of `{op, type, ...}` dicts (see below)
- `view_id` (optional) — omit to create new view
- `name` — required for new views
- `folder_path` (optional)

**Operations:**

| op | type | Parameters |
|---|---|---|
| `add` | `element` | `elementId`, `parentId?`, `label?`, `x?`, `y?`, `width?`, `height?` |
| `add` | `connection` | `sourceId`, `targetId`, `relationType`, `name?` |
| `add` | `note` | `content`, `linkedToIds?` |
| `add` | `group` | `name`, `elementIds?` |
| `remove` | `element` | `elementId` |
| `remove` | `connection` | `sourceId`, `targetId`, `relationType` |
| `remove` | `note` | `noteId` |
| `remove` | `group` | `groupId` |

**Response:**
```json
{"viewId": "id-xxx...", "name": "my-view", "operationsApplied": 3, "errors": []}
```

## Element types

### Strategy
`Capability`, `Resource`, `CourseOfAction`, `ValueStream`

### Business
`BusinessActor`, `BusinessRole`, `BusinessCollaboration`, `BusinessInterface`, `BusinessProcess`, `BusinessFunction`, `BusinessInteraction`, `BusinessEvent`, `BusinessService`, `BusinessObject`, `Contract`, `Representation`, `Product`

### Application
`ApplicationComponent`, `ApplicationCollaboration`, `ApplicationInterface`, `ApplicationProcess`, `ApplicationFunction`, `ApplicationInteraction`, `ApplicationEvent`, `ApplicationService`, `DataObject`

### Technology
`Node`, `Device`, `SystemSoftware`, `TechnologyCollaboration`, `TechnologyInterface`, `Path`, `CommunicationNetwork`, `TechnologyProcess`, `TechnologyFunction`, `TechnologyInteraction`, `TechnologyEvent`, `TechnologyService`, `Artifact`, `Equipment`, `Facility`, `DistributionNetwork`, `Material`

### Motivation
`Stakeholder`, `Driver`, `Assessment`, `Goal`, `Outcome`, `Principle`, `Requirement`, `Constraint`, `Meaning`, `Value`

### Implementation & Migration
`WorkPackage`, `Deliverable`, `ImplementationEvent`, `Plateau`, `Gap`

### Other
`Location`, `Grouping`, `Junction`

## Relationship types

`AccessRelationship`, `AggregationRelationship`, `AssignmentRelationship`, `AssociationRelationship`, `CompositionRelationship`, `FlowRelationship`, `RealizationRelationship`, `ServingRelationship`, `SpecializationRelationship`, `TriggeringRelationship`, `GroupingRelationship`
