"""The Atlas reader is only trusted against documents Atlas really printed.

tests/fixtures/atlas/*.json are unedited ``atlas schema inspect --format
'{{ json . }}'`` output, so the reader is pinned to the real layout rather than
to a hand-written example of it. With ``ATLAS_LIVE_DIR`` set, the ``live``
tests run against documents captured from running engines on this run (see
.github/workflows/atlas.yml and tests/atlas_live.py).
"""

import copy
import io
import json
import os
from pathlib import Path

import pytest

from schema_impact_map import cli
from schema_impact_map.atlas import read_atlas
from schema_impact_map.build import build_from_dir
from schema_impact_map.impact import analyze
from schema_impact_map.introspect import write_ledger
from schema_impact_map.io import DataError

FIXTURES = Path(__file__).parent / "fixtures" / "atlas"
LIVE = os.environ.get("ATLAS_LIVE_DIR")


def document(engine: str = "sqlite") -> str:
    """An Atlas inspection as Atlas printed it."""
    return (FIXTURES / f"{engine}.json").read_text(encoding="utf-8")


def by_name(schema: dict) -> dict[str, dict]:
    return {
        table["name"]: table
        for database in schema["databases"]
        for table in database["tables"]
    }


def test_sqlite_document_becomes_a_schema():
    schema, warnings = read_atlas(document())
    [database] = schema["databases"]
    assert schema["instance"] == "atlas"
    assert database["name"] == "main"
    assert [table["name"] for table in database["tables"]] == [
        "customers",
        "orders",
        "pairs",
    ]
    tables = by_name(schema)
    customers = {column["name"]: column for column in tables["customers"]["columns"]}
    assert customers["id"] == {"name": "id", "type": "INTEGER", "pk": True, "unique": False}
    # sqlite_autoindex_customers_1 covers one column, so the column is a key
    assert customers["email"]["unique"] is True
    # uq_pairs covers (x, y); neither column alone is a key
    assert not any(column["unique"] for column in tables["pairs"]["columns"])
    assert schema["relations"] == [
        {
            "child": "main.orders.customer_id",
            "parent": "main.customers.id",
            "method": "ddl_fk",
            "confidence": 1.0,
        }
    ]
    assert any("composite foreign key (x, y)" in warning for warning in warnings)


def test_every_schema_becomes_a_database():
    two = json.loads(document())
    second = copy.deepcopy(two["schemas"][0])
    second["name"] = "archive"
    two["schemas"].append(second)
    schema, _ = read_atlas(json.dumps(two))
    assert [database["name"] for database in schema["databases"]] == ["main", "archive"]
    assert [(relation["child"], relation["parent"]) for relation in schema["relations"]] == [
        ("main.orders.customer_id", "main.customers.id"),
        ("archive.orders.customer_id", "archive.customers.id"),
    ]


def test_a_single_schema_can_be_renamed():
    schema, _ = read_atlas(document(), name="shop")
    [database] = schema["databases"]
    assert database["name"] == "shop"
    assert database["comment"] == "Atlas schema main"
    assert schema["relations"][0]["child"] == "shop.orders.customer_id"
    assert schema["relations"][0]["parent"] == "shop.customers.id"


def test_a_name_needs_exactly_one_schema():
    two = json.loads(document())
    two["schemas"].append({"name": "archive", "tables": []})
    with pytest.raises(DataError, match="2 schemas; a name needs exactly one"):
        read_atlas(json.dumps(two), name="shop")


@pytest.mark.parametrize(
    "text, reason",
    [
        ("{", "invalid json"),
        ('{"schema": "public", "tables": []}', "not an Atlas schema document"),
        ('{"schemas": []}', "not an Atlas schema document"),
    ],
)
def test_anything_else_is_an_error_not_a_guess(text, reason):
    with pytest.raises(DataError, match=reason):
        read_atlas(text)


def test_document_whose_foreign_key_points_outside_is_a_warning():
    broken = json.loads(document())
    broken["schemas"][0]["tables"][1]["foreign_keys"][0]["references"]["table"] = "gone"
    schema, warnings = read_atlas(json.dumps(broken))
    assert schema["relations"] == []
    assert any("unknown table gone" in warning for warning in warnings)


def test_ledger_from_a_document_builds_and_impacts(tmp_path: Path):
    schema, warnings = read_atlas(document(), name="shop")
    write_ledger(schema, warnings, tmp_path, "sqlite", write_config=True)
    assert (tmp_path / "schema-impact-map.yaml").read_text(encoding="utf-8").startswith(
        "name: shop\ndialect: sqlite"
    )
    graph = build_from_dir(tmp_path)
    assert graph["check"]["ok"]
    assert graph["stats"]["tables"] == 3

    payload = analyze(
        graph, {"name": "Drop the customer key", "changes": {"remove_columns": ["shop.customers.id"]}}
    )
    assert payload["affected"] == ["shop.orders.customer_id"]


def test_cli_introspect_atlas(tmp_path: Path):
    source = tmp_path / "atlas.json"
    source.write_text(document(), encoding="utf-8")
    out = tmp_path / "ledger"
    # the document does not say which engine it came from
    assert cli.main(["introspect", "--atlas", str(source), "--out", str(out)]) == 1
    assert (
        cli.main(
            ["introspect", "--atlas", str(source), "--dialect", "sqlite",
             "--name", "shop", "--out", str(out), "--write-config"]
        )
        == 0
    )
    assert cli.main(["check", "--data", str(out)]) == 0


def test_cli_introspect_atlas_from_stdin(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(document()))
    out = tmp_path / "ledger"
    assert (
        cli.main(
            ["introspect", "--atlas", "-", "--dialect", "sqlite", "--out", str(out)]
        )
        == 0
    )
    assert (out / "schema.json").exists()


@pytest.mark.skipif(not LIVE, reason="set ATLAS_LIVE_DIR to documents captured from live engines")
@pytest.mark.parametrize("engine", ["mysql", "postgres"])
def test_live_document_carries_the_declared_schema(engine):
    schema, _ = read_atlas((Path(LIVE) / f"{engine}.json").read_text(encoding="utf-8"))
    tables = by_name(schema)
    assert {"customers", "orders", "order_statuses", "order_items"} <= set(tables)
    customers = {column["name"]: column for column in tables["customers"]["columns"]}
    assert customers["id"]["pk"] is True
    assert customers["email"]["unique"] is True
    assert {column["name"] for column in tables["order_items"]["columns"] if column["pk"]} == {
        "order_id",
        "line_no",
    }
    parents = {relation["child"]: relation["parent"] for relation in schema["relations"]}
    child = next(name for name in parents if name.endswith(".orders.customer_id"))
    assert parents[child].endswith(".customers.id")
