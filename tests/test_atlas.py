"""The Atlas reader is only trusted against documents Atlas really printed.

tests/fixtures/atlas/*.json are unedited ``atlas schema inspect --format
'{{ json . }}'`` output of Atlas v1.4.9 (canary c526060): ``sqlite.json`` was
taken from a SQLite file, ``mysql.json`` and ``postgres.json`` by
.github/workflows/atlas.yml from MySQL 8.4 and PostgreSQL 17 after loading the
DDL next to them. The per-engine assertions run on those files; with
``ATLAS_LIVE_DIR`` set they run again on documents captured on that run, so a
change in Atlas or in an engine cannot pass unnoticed.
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


def document(engine: str) -> str:
    """An Atlas inspection as Atlas printed it."""
    return (FIXTURES / f"{engine}.json").read_text(encoding="utf-8")


def by_name(schema: dict) -> dict[str, dict]:
    return {
        table["name"]: table
        for database in schema["databases"]
        for table in database["tables"]
    }


def columns(table: dict) -> dict[str, dict]:
    return {column["name"]: column for column in table["columns"]}


# ------------------------------------------------------------------ engines


def check_sqlite(text: str) -> None:
    schema, warnings = read_atlas(text)
    [database] = schema["databases"]
    assert schema["instance"] == "atlas"
    assert database["name"] == "main"
    assert [table["name"] for table in database["tables"]] == [
        "customers",
        "orders",
        "pairs",
    ]
    tables = by_name(schema)
    assert columns(tables["customers"])["id"] == {
        "name": "id", "type": "INTEGER", "pk": True, "unique": False,
    }
    # sqlite_autoindex_customers_1 covers one column, so the column is a key
    assert columns(tables["customers"])["email"]["unique"] is True
    # uq_pairs covers (x, y); neither column alone is a key
    assert not any(column["unique"] for column in tables["pairs"]["columns"])
    assert [(relation["child"], relation["parent"]) for relation in schema["relations"]] == [
        ("main.orders.customer_id", "main.customers.id")
    ]
    assert any("composite foreign key (x, y)" in warning for warning in warnings)


def check_mysql(text: str) -> None:
    schema, warnings = read_atlas(text)
    [database] = schema["databases"]
    assert database["name"] == "shop"
    tables = by_name(schema)
    assert list(tables) == ["customers", "order_items", "order_statuses", "orders"]
    assert tables["customers"]["comment"] == "Enterprise customers"
    assert "comment" not in tables["order_statuses"]
    assert columns(tables["customers"])["id"] == {
        "name": "id", "type": "bigint unsigned", "pk": True, "unique": False,
        "comment": "Customer id",
    }
    assert columns(tables["customers"])["email"] == {
        "name": "email", "type": "varchar(255)", "pk": False, "unique": True,
        "comment": "Login email",
    }
    assert columns(tables["orders"])["total"]["type"] == "decimal(12,2)"
    assert {name: column["pk"] for name, column in columns(tables["order_items"]).items()} == {
        "order_id": True, "line_no": True, "sku": False, "qty": False,
    }
    # InnoDB's index for fk_orders_customer is not unique
    assert not any(column["unique"] for column in tables["orders"]["columns"])
    assert [(relation["child"], relation["parent"]) for relation in schema["relations"]] == [
        ("shop.order_items.order_id", "shop.orders.id"),
        ("shop.orders.customer_id", "shop.customers.id"),
        ("shop.orders.status", "shop.order_statuses.code"),
    ]
    assert warnings == []


def check_postgres(text: str) -> None:
    schema, warnings = read_atlas(text)
    assert [database["name"] for database in schema["databases"]] == ["audit", "public"]
    relations = {relation["child"]: relation for relation in schema["relations"]}
    assert relations["public.orders.customer_id"]["parent"] == "public.customers.id"
    assert relations["public.order_items.order_id"]["parent"] == "public.orders.id"
    tables = by_name(schema)
    assert tables["customers"]["comment"] == "Enterprise customers"
    # Atlas prints PostgreSQL types without their size
    assert columns(tables["customers"])["email"] == {
        "name": "email", "type": "character varying", "pk": False, "unique": True,
        "comment": "Login email",
    }
    assert {name: column["pk"] for name, column in columns(tables["order_items"]).items()} == {
        "order_id": True, "line_no": True, "sku": False,
    }
    # audit.events.order_id -> public.orders.id: the document names the parent
    # table but not its schema, and `orders` exists once in the document
    assert relations["audit.events.order_id"]["parent"] == "public.orders.id"
    assert relations["audit.events.order_id"]["note"] == (
        "references orders in another schema; public.orders is the only table of that name"
    )
    assert any("no schema in the document" in warning for warning in warnings)


ENGINE_CHECKS = [("sqlite", check_sqlite), ("mysql", check_mysql), ("postgres", check_postgres)]


@pytest.mark.parametrize("engine, check", ENGINE_CHECKS)
def test_captured_document(engine, check):
    check(document(engine))


@pytest.mark.skipif(not LIVE, reason="set ATLAS_LIVE_DIR to documents captured from live engines")
@pytest.mark.parametrize("engine, check", ENGINE_CHECKS[1:])
def test_live_document(engine, check):
    check((Path(LIVE) / f"{engine}.json").read_text(encoding="utf-8"))


# ------------------------------------------------------- what the reader adds


def test_a_partial_unique_index_reads_as_unique():
    # uq_orders_status is `... WHERE status IS NOT NULL`; the document does not
    # say so, so the reader cannot tell it from a full unique index. When Atlas
    # starts exposing the predicate this fails and the reader should use it.
    schema, _ = read_atlas(document("postgres"))
    assert columns(by_name(schema)["orders"])["status"]["unique"] is True


def test_a_table_without_a_primary_key_has_no_key_columns():
    # 18 of the 361 tables of the first real schema this was run on had none
    doc = json.loads(document("mysql"))
    del doc["schemas"][0]["tables"][0]["primary_key"]
    schema, _ = read_atlas(json.dumps(doc))
    assert not any(column["pk"] for column in by_name(schema)["customers"]["columns"])


def test_a_table_whose_name_holds_a_dot_is_skipped():
    # 3 of the tables in the first real document this was run on were copies a
    # tool had made under the quoted name `schema.table`; the ledger names a
    # table database.table, so such a name could not be written down
    doc = json.loads(document("mysql"))
    schema = doc["schemas"][0]
    stray = copy.deepcopy(schema["tables"][0])
    stray["name"], stray["foreign_keys"] = f"{schema['name']}.{stray['name']}", []
    schema["tables"].append(stray)
    result, warnings = read_atlas(json.dumps(doc))
    assert stray["name"] not in by_name(result)
    assert f"{schema['name']}: table name contains a dot, skipped: {stray['name']}" in warnings


def test_a_foreign_key_whose_parent_is_ambiguous_is_skipped():
    doc = json.loads(document("postgres"))
    public = next(schema for schema in doc["schemas"] if schema["name"] == "public")
    orders = next(table for table in public["tables"] if table["name"] == "orders")
    doc["schemas"].append({"name": "report", "tables": [copy.deepcopy(orders)]})
    schema, warnings = read_atlas(json.dumps(doc))
    assert not any(relation["child"] == "audit.events.order_id" for relation in schema["relations"])
    assert any("2 tables named orders" in warning for warning in warnings)
    # a parent in the child's own schema is never ambiguous
    assert any(relation["child"] == "public.orders.customer_id" for relation in schema["relations"])


def test_a_foreign_key_whose_parent_is_missing_is_a_warning():
    broken = json.loads(document("sqlite"))
    broken["schemas"][0]["tables"][1]["foreign_keys"][0]["references"]["table"] = "gone"
    schema, warnings = read_atlas(json.dumps(broken))
    assert schema["relations"] == []
    assert any("unknown table gone" in warning for warning in warnings)


def test_a_foreign_key_to_an_implicit_composite_key_is_a_warning():
    doc = json.loads(document("postgres"))
    public = next(schema for schema in doc["schemas"] if schema["name"] == "public")
    orders = next(table for table in public["tables"] if table["name"] == "orders")
    orders["foreign_keys"][0]["references"]["columns"] = []
    target = next(table for table in public["tables"] if table["name"] == "order_items")
    public["tables"].remove(target)
    public["tables"].append({**target, "name": "customers"})  # a composite key where customers was
    schema, warnings = read_atlas(json.dumps(doc))
    assert not any(relation["child"] == "public.orders.customer_id" for relation in schema["relations"])
    assert any("has no single-column key" in warning for warning in warnings)


# ------------------------------------------------------------- ledger and CLI


def test_every_schema_becomes_a_database():
    two = json.loads(document("sqlite"))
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
    schema, _ = read_atlas(document("sqlite"), name="shop")
    [database] = schema["databases"]
    assert database["name"] == "shop"
    assert database["comment"] == "Atlas schema main"
    assert [(relation["child"], relation["parent"]) for relation in schema["relations"]] == [
        ("shop.orders.customer_id", "shop.customers.id")
    ]


def test_a_name_needs_exactly_one_schema():
    two = json.loads(document("sqlite"))
    two["schemas"].append({"name": "archive", "tables": []})
    with pytest.raises(DataError, match="2 schemas; a name needs exactly one"):
        read_atlas(json.dumps(two), name="shop")


@pytest.mark.parametrize(
    "text, reason",
    [
        ("{", "invalid json"),
        ('{"schema": "public", "tables": []}', "not an Atlas schema document"),
        ('{"schemas": []}', "not an Atlas schema document"),
        ('{"schemas": [{"tables": []}]}', "a schema has no name"),
    ],
)
def test_anything_else_is_an_error_not_a_guess(text, reason):
    with pytest.raises(DataError, match=reason):
        read_atlas(text)


def test_ledger_from_a_document_builds_and_impacts(tmp_path: Path):
    schema, warnings = read_atlas(document("postgres"))
    write_ledger(schema, warnings, tmp_path, "postgres", write_config=True)
    config = (tmp_path / "schema-impact-map.yaml").read_text(encoding="utf-8")
    assert config.startswith("name: audit\ndialect: postgres")
    graph = build_from_dir(tmp_path)
    assert graph["check"]["ok"]
    assert graph["stats"]["tables"] == 5

    payload = analyze(
        graph, {"name": "Drop the order key", "changes": {"remove_columns": ["public.orders.id"]}}
    )
    assert sorted(payload["affected"]) == [
        "audit.events.order_id",
        "public.order_items.order_id",
    ]


def test_cli_introspect_atlas(tmp_path: Path):
    source = tmp_path / "atlas.json"
    source.write_text(document("mysql"), encoding="utf-8")
    out = tmp_path / "ledger"
    # the document does not say which engine it came from
    assert cli.main(["introspect", "--atlas", str(source), "--out", str(out)]) == 1
    assert cli.main(
        ["introspect", "--atlas", str(source), "--dialect", "mysql", "--out", str(out),
         "--write-config"]
    ) == 0
    assert cli.main(["check", "--data", str(out)]) == 0
    # every *_id column of this schema is explained by a declared foreign key
    schema = json.loads((out / "schema.json").read_text(encoding="utf-8"))
    assert len(schema["relations"]) == 3


def test_cli_introspect_atlas_from_stdin(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(document("sqlite")))
    out = tmp_path / "ledger"
    assert cli.main(
        ["introspect", "--atlas", "-", "--dialect", "sqlite", "--out", str(out)]
    ) == 0
    assert (out / "schema.json").exists()
