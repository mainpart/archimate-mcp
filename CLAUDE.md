# archimate-mcp — notes for Claude

MCP server over an Archi model. `README.md` is the public face — what it is, how to
install it, why it is shaped this way. The contract callers see lives in the tool
descriptions in `server.py`. This file is about working on the code.

## Working here

- `uv sync`, then `uv run pytest`. Model-dependent tests skip themselves when no model
  is configured, so a green run on a bare machine proves less than it looks.
- `uv run ruff check src tests`.
- The tests take their models from the environment:

  | variable | points at |
  |---|---|
  | `ARCHIMATE_TEST_SINGLE` | a directory holding `model.archimate` |
  | `ARCHIMATE_TEST_GRAFICO` | a directory holding `model/folder.xml` |

  Point them at models you can afford to lose. The fixtures copy before writing and
  loading leaves mtime alone, but a stray experiment does not go through the fixtures.
- Numbers quoted in this file and in the README are measurements against the reference
  model these were developed on: 11.7 MB, 4111 elements, 238 views, and 7203 of the
  7208 relationships in the file loaded. That gap is one of its two defects, both
  reported rather than repaired — 5 `RealizationRelationship` entries repeat ids used
  earlier, and 4 `<property>` rows have no `key`. Its GRAFICO twin is 9742 files.

## Shape (do not drift)

- Two tools, each with an `action` (STRAP). No per-verb tools.
- One response shape for every read at any depth: nodes grouped by type, each edge
  written once at its source under `out`.
- Nothing but `name` is returned unless `fields` asks. Geometry included — it is about a
  third of a view's bytes.
- Relationship fields carry the `rel.` prefix so that the element's `doc` and the edge's
  never collide.
- Pages are cut by response budget, not by a count. There is no `limit`.

## Addressing

An element is named by a `ref`, and **whatever the server puts in a ref it accepts back
as one**. Three tiers, in order of how much is needed to be unambiguous — shares
measured on the 4111-element reference model:

| ref | when | share |
|---|---|---|
| `order-service` | the name is unique | 3486 (84.8%) |
| `Authorization#ApplicationService` | the name is not unique | 355 (8.6%) |
| `REST#ApplicationInterface#f48c1623` | the type does not separate them either | 270 (6.6%) |

A full `id-…` is always accepted, and `fields=["id"]` returns one for anything that
needs a reference surviving a rename.

Refs hold only within one `model_version`. Since the model is also written, adding a
namesake quietly pushes another element down a tier — so an unresolvable ref must not
simply fail. The server escalates the search itself and answers with the next tier:

```json
{"ok": false, "error": "ambiguous_name",
 "message": "'Authorization' matches 5 elements",
 "hint": "Add type: Authorization#Product, Authorization#BusinessService, …"}
```

## Sharp edges

- **Every write is re-parsed and compared against the tree in memory** before it reaches
  disk (`xmlio.verify_structure`). `archi_bytes` rule 3 assumes everything between `>`
  and `<` is a text node; that assumption is what the guard exists to catch. Do not
  "optimise" it away.
- Coordinates are absolute at the boundary and relative in the file — nesting runs five
  levels deep. The conversion belongs to the server, never to the caller.
- A bendpoint has two derivations (offset from source centre, offset from target centre)
  and 26% of them disagree. Reads return both when they differ; writes normalise and say
  `normalized: true`.
- Batches are atomic with one flush. Refs resolve against the pre-batch state, geometry
  against the state at each operation.

## Archi CLI — rendering and cross-checks

Rendering through Archi is the only way to see what a write actually looks like. Verified
against Archi 5.7.0 with jArchi 1.11 and coArchi 2; on macOS the launcher sits inside the
app bundle, on Linux it is the `Archi` binary in the install directory.

```bash
ARCHI=/Applications/Archi.app/Contents/MacOS/Archi   # macOS default location

"$ARCHI" -application com.archimatetool.commandline.app \
  -consoleLog -nosplash \
  --loadModel <model.archimate> \
  --script.runScript "$PWD/script.ajs"
```

Providers run in a fixed priority order, so steps chain in one invocation: load (10) →
import (20) → `--script.runScript` (30) → report/export (40) → `--saveModel` (50).
Without `--saveModel` nothing is written back.

**The script path must be absolute.** A relative one resolves against the launcher's own
directory inside the app bundle and fails with `Cannot load script`.

### Did the layout come out readable

The server sets coordinates but does not lay diagrams out, so judging a write means
looking at it. Render the view, then read the PNG:

```javascript
// render.ajs — read-only; never pair this with --saveModel
var hit = $("archimate-diagram-model").filter(function (v) { return v.name == "<view>"; });
hit.each(function (v) {
  $.model.renderViewToFile(v, "/abs/path/out.png", "PNG", { scale: 1, margin: 10 });
});
```

About 7 s end to end on the 11.7 MB model. Also `renderViewToSVG`, `renderViewToPDF`,
`renderViewAsBase64`, `renderViewAsSVGString`. The core CLI has no image export
([issue #769](https://github.com/archimatetool/archi/issues/769) is open), so this needs
jArchi; without it, `--html.createReport <dir>` writes a PNG per view.

### Independent check on a write

`xmlio.render()` already re-parses its own output — that catches structural corruption but
not semantic loss. `--xmlexchange.export` is a separate implementation reading the same
file, so exporting before and after a write and diffing catches what the guard cannot:

```bash
"$ARCHI" … --loadModel <copy.archimate> --xmlexchange.export <scratch>/before
# … the write …
"$ARCHI" … --loadModel <copy.archimate> --xmlexchange.export <scratch>/after
diff -r <scratch>/before <scratch>/after
```

### Rules

- **jArchi scripts started from here stay read-only.** They write with no undo and bypass
  `verify_structure`; a bad one corrupts a shared repository silently. Writes go through
  the server, which refuses on mismatch.
- **coArchi 2 uses the `--modelrepository2.*` prefix.** The wiki and every example older
  than 2025 document coArchi 1 names, which this install does not have.
- Linux needs `xvfb-run` around all of the above; macOS does not.

## Neighbours

- Presentation is usually already owned by jArchi scripts run from the Archi UI on a
  selected view — style application from a config file, legend rebuild, label fixes.
  This server owns structure and position, they own looks. Model properties such
  scripts key off (`ignoreStyles` is one) belong to them; do not repurpose them.
- [pyArchimate](https://pypi.org/project/pyArchimate/) reads and writes the same format.
  Not a substitute for the writer here: it rebuilds the document from scratch on save, so
  folder ids, the model id and version, properties with an empty value, folder documentation
  and diagram-only connections do not survive a round-trip. Its `apply_layout` is not a
  substitute either — measured on a 59-element slice it emits a plain grid, records **0
  bendpoints on 66 connections**, has no nesting support, and `LayoutConfig.algorithm` is
  validated but never read, so `hierarchical` and `force_directed` return identical
  coordinates. Read it for cross-checks; do not take coordinates from it.

  Its SVG renderer is likewise not a substitute for Archi's: it labels edges with the
  relationship *type* rather than the name (which is where this team keeps the protocol),
  ignores bendpoints so dense diagrams turn into straight diagonals, and does not fit text
  to the box. **Render anything anyone will look at through the Archi CLI.** pyArchimate's
  renderer is for a quick look at the graph, nothing beyond that.
