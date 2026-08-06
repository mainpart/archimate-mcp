"""Fixtures. Write tests always run against a copy — never the model itself.

The suite runs against the synthetic models in `tests/models`, built by
`tests/fixtures/build_models.py`. Point ARCHIMATE_TEST_SINGLE or
ARCHIMATE_TEST_GRAFICO at a directory to run the format-level checks
(round-trip, flush, parse) against a model of your own instead.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

MODELS = Path(__file__).parent / "models"


def _model_dir(var: str, default: Path) -> Path:
    raw = os.environ.get(var, "").strip()
    return Path(raw).expanduser() if raw else default


REAL_SINGLE = _model_dir("ARCHIMATE_TEST_SINGLE", MODELS / "single")
REAL_GRAFICO = _model_dir("ARCHIMATE_TEST_GRAFICO", MODELS / "grafico")

NO_SINGLE = f"no single-file model at {REAL_SINGLE}"
NO_GRAFICO = f"no GRAFICO model at {REAL_GRAFICO}"

needs_single = pytest.mark.skipif(
    not (REAL_SINGLE / "model.archimate").exists(), reason=NO_SINGLE)
needs_grafico = pytest.mark.skipif(
    not (REAL_GRAFICO / "model" / "folder.xml").exists(), reason=NO_GRAFICO)

# The fixture is the model the assertions were written against; a substituted
# one keeps the format-level checks but not the ones that count things.
FIXTURE_SINGLE = REAL_SINGLE == MODELS / "single"
FIXTURE_GRAFICO = REAL_GRAFICO == MODELS / "grafico"

needs_fixture = pytest.mark.skipif(
    not FIXTURE_SINGLE, reason="ARCHIMATE_TEST_SINGLE overrides the fixture these counts describe")
needs_both_fixtures = pytest.mark.skipif(
    not (FIXTURE_SINGLE and FIXTURE_GRAFICO), reason="both fixture models are needed")


@pytest.fixture(scope="session")
def single_dir(tmp_path_factory) -> Path:
    """A writable copy of the single-file model."""
    if not (REAL_SINGLE / "model.archimate").exists():
        pytest.skip(NO_SINGLE)
    target = tmp_path_factory.mktemp("single")
    shutil.copy(REAL_SINGLE / "model.archimate", target / "model.archimate")
    return target


@pytest.fixture(scope="session")
def grafico_dir(tmp_path_factory) -> Path:
    """A writable copy of the GRAFICO model."""
    if not (REAL_GRAFICO / "model" / "folder.xml").exists():
        pytest.skip(NO_GRAFICO)
    target = tmp_path_factory.mktemp("grafico")
    shutil.copytree(REAL_GRAFICO / "model", target / "model")
    return target


@pytest.fixture
def fresh_single(tmp_path) -> Path:
    """A private copy for a single test that writes."""
    if not (REAL_SINGLE / "model.archimate").exists():
        pytest.skip(NO_SINGLE)
    shutil.copy(REAL_SINGLE / "model.archimate", tmp_path / "model.archimate")
    return tmp_path


@pytest.fixture(scope="session")
def model(single_dir):
    from archimate_mcp.parser_single import SingleFileModel
    return SingleFileModel(str(single_dir / "model.archimate"))


@pytest.fixture
def call(fresh_single):
    """An MCP client bound to a private copy of the model."""
    import asyncio
    import json

    from fastmcp import Client

    from archimate_mcp import server
    from archimate_mcp.parser_single import SingleFileModel

    server.model = SingleFileModel(str(fresh_single / "model.archimate"))

    def invoke(tool: str, **kwargs):
        async def run():
            async with Client(server.mcp) as client:
                result = await client.call_tool(tool, kwargs)
                return json.loads(result.content[0].text)
        return asyncio.run(run())

    invoke.model_path = fresh_single / "model.archimate"  # type: ignore[attr-defined]
    invoke.model = server.model  # type: ignore[attr-defined]
    return invoke
