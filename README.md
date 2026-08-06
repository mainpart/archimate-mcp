<p align="center">
  <img src="docs/hero.png" alt="archimate-mcp — an MCP server for ArchiMate models" width="900">
</p>

<h1 align="center">archimate-mcp</h1>

<p align="center">
  <img src="https://img.shields.io/badge/MCP-server-5A32FB" alt="MCP server">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/built%20with-FastMCP-00A6A6" alt="Built with FastMCP">
  <img src="https://img.shields.io/badge/ArchiMate-61%20element%20types-F5A623" alt="ArchiMate">
  <img src="https://img.shields.io/badge/formats-.archimate%20%7C%20GRAFICO-4C8EDA" alt="Formats">
  <img src="https://img.shields.io/badge/design-STRAP-2EA043" alt="STRAP">
  <img src="https://img.shields.io/badge/lint-ruff-261230?logo=ruff&logoColor=white" alt="Ruff">
</p>

An MCP server over an [Archi](https://www.archimatetool.com/) model. It offers
primitives — find, read, walk the graph, write elements, relationships and
diagrams back to the file — and stops there: what a `Serving` relationship means,
what counts as an integration, where a domain begins are questions for the caller.

## Why

Model files are large and an agent's context is not. One diagram out of a
4111-element model, serialised the obvious way, came to 156 KB — around 39k
tokens for a single call, before anyone asked a question about it. Everything
here is arranged around bringing that number down:

- **Adjacency, grouped by element type.** Each relationship is written once, at
  its source, instead of appearing on both ends. The same diagram: 16.7 KB, a
  9.4× reduction.
- **Names, not identifiers.** Elements are addressed and returned by name;
  36-character ids appear only when asked for.
- **Nothing but the name by default.** Documentation, properties, folders and
  geometry are opt-in per call — geometry alone is about a third of a diagram's
  bytes, and most questions asked of a view are about what it holds rather than
  where the boxes sit.
- **Pages cut by response size, not by a row count.** The server fills its
  budget and says where to continue. There is no limit to guess and none to pass.
- **Empty values are never printed.** No `label: null`, no `properties: {}`.

## What you can ask

The questions this was built for are the ones a model answers badly on its own —
where the connection you care about is two hops away from the box you are looking
at, drawn on a diagram you have not opened.

> Look at the `landscape_orders` view. Take the components on it, find what each
> one is connected to, and tell me which other diagrams they appear on.

> Connections are often not on the component itself. `storefront` contains
> `platform-sdk`, which contains `audit-sdk` — and it is `audit-sdk` that serves
> `order-service /v1/orders`. That still means storefront and order-service are
> connected. Walk the nesting.

> `order-service` serves the interface `payment-service /v1/payments | rest api`,
> and `payment-service` realizes it. Which components talk to payment-service
> that way, and over what protocol?

> Find everything the payments team owns that is still marked deprecated.

> Draw a new view with the order components on it, group them by team, and put
> the interfaces down the right-hand side.

Nesting, interfaces and multi-hop routing are the reason the read primitives take
a `depth` and a `direction` rather than returning one box at a time.

## Supported formats

| format | layout | written by |
|---|---|---|
| **single-file** (`.archimate`) | one XML document | Archi |
| **GRAFICO** | one file per element and view | coArchi 2, the git plugin for Archi |

The format is detected from the directory contents. Both round-trip
byte-for-byte: a write touches the lines it has to touch and leaves the rest of
the file alone, so a shared git repository does not fill up with escaping noise.

## Install

Nothing to clone. [uv](https://docs.astral.sh/uv/) runs it straight from GitHub:

```bash
uvx --from git+https://github.com/mainpart/archimate-mcp archimate-mcp
```

Add it to any MCP client:

```json
{
  "mcpServers": {
    "archimate": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/mainpart/archimate-mcp", "archimate-mcp"],
      "env": { "ARCHIMATE_MODEL_PATH": "/path/to/your/archi/model" }
    }
  }
}
```

Claude Code, in one line:

```bash
claude mcp add archimate \
  --env ARCHIMATE_MODEL_PATH=/path/to/your/archi/model \
  -- uvx --from git+https://github.com/mainpart/archimate-mcp archimate-mcp
```

To work on the server itself, clone it and run `uv sync`, then swap the command
for `uv run --directory /path/to/archimate-mcp archimate-mcp`.

## Configuration

| Variable | Description |
|---|---|
| `ARCHIMATE_MODEL_PATH` | Path to the **directory** holding the model (required). Single-file: the directory containing `model.archimate`. GRAFICO: the directory containing the `model/` folder — the root of the coArchi working copy, not `model/` itself. |
| `MCP_TRANSPORT` | `stdio` (default), `sse`, or `streamable-http` |
| `MCP_HOST` | Host for non-stdio transports (default `0.0.0.0`) |
| `MCP_PORT` | Port for non-stdio transports (default `8000`) |
| `ARCHIMATE_LOG_LEVEL` | Logging level (default `WARNING`) |

## Design

The tool surface follows **STRAP** — Single Tool, Resource, Action Parameter:
one tool per resource, the verb passed as an `action`, and the parameter
combinations each verb accepts documented in the tool description the client
already receives. The pattern collapses a domain's operations into a tool named
after the thing they act on, instead of a tool per operation.

- [STRAP: reducing MCP tools from 96 to 10](https://almatuck.com/articles/reduced-mcp-tools-96-to-10-strap-pattern)
- [The consolidated action pattern](https://glama.ai/mcp/servers/jmagar/docker-mcp/blob/e5f3a20bfdb8cce4a2b0c8627624262e18b0b300/docs/consolidated-action-pattern.md)

Responses and errors follow Anthropic's guidance in [Writing tools for
agents](https://www.anthropic.com/engineering/writing-tools-for-agents):
human-readable identifiers in place of technical ones, pagination and field
selection with defaults that are safe to leave alone, and errors that say what to
change rather than only what went wrong.

## Tools

| tool | action | what it does |
|---|---|---|
| `elements` | `search` | find elements by name, documentation, properties or folder |
| | `get` | one element and its neighbourhood, to any depth |
| | `path` | how two elements are connected |
| | `create` | new elements |
| | `update` | rename, re-document, set properties |
| | `delete` | remove — refused while anything still points at it |
| | `connect` | new relationships |
| | `disconnect` | remove one relationship |
| `views` | `list` | the diagrams, with their sizes |
| | `get` | one diagram's contents and layout |
| | `create` | a new empty diagram |
| | `edit` | add, move, style and remove what is drawn |
| | `delete` | remove a diagram |

61 ArchiMate element types and 11 relationship types, all listed in the tool
description so the model never has to guess a spelling — `Serving` and
`ServingRelationship` are both accepted.

Writes take a batch of `ops` and apply it as one unit: if any operation fails,
nothing is written and every operation is reported individually. `dry_run: true`
validates without touching the file.

## Development

```bash
uv sync
uv run pytest
uv run ruff check src tests
```

The suite runs against a synthetic model in `tests/models`, kept in both formats
and small enough to read — 31 elements carrying the shapes the server exists to
handle: namesakes at both ambiguity tiers, unnamed elements, a relationship id
used twice, bendpoints whose two derivations disagree, three levels of nesting.
`tests/fixtures/build_models.py` builds it.

To run the format-level checks against a model of your own, point
`ARCHIMATE_TEST_SINGLE` at a directory holding `model.archimate` or
`ARCHIMATE_TEST_GRAFICO` at one holding `model/folder.xml`. Tests that count
things skip when you do.
