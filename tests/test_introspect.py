import copy
import io
import json
import sqlite3
from pathlib import Path

import pytest

from schema_impact_map import cli
from schema_impact_map.build import build_from_dir
from schema_impact_map.impact import analyze
from schema_impact_map.introspect import (
    introspect_ddl,
    introspect_sqlite,
    write_ledger,
    write_sqlite_ledger,
)
from schema_impact_map.io import DataError

DDL = """
CREATE TABLE customers (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  name TEXT,
  created_at TEXT
);
CREATE TABLE orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  status TEXT,
  total NUMERIC
);
CREATE TABLE notes (
  id INTEGER PRIMARY KEY,
  customer_id INTEGER REFERENCES customers,
  body TEXT
);
CREATE TABLE pairs (
  a INTEGER, b INTEGER,
  FOREIGN KEY (a, b) REFERENCES customers(id, email)
);
CREATE VIEW v_orders AS SELECT * FROM orders;
CREATE INDEX idx_orders_status ON orders(status);
CREATE UNIQUE INDEX idx_notes_customer ON notes(customer_id) WHERE customer_id IS NOT NULL;
"""


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "shop.db"
    conn = sqlite3.connect(path)
    conn.executescript(DDL)
    conn.commit()
    conn.close()
    return path


def test_reads_tables_columns_and_keys(db: Path):
    schema, warnings = introspect_sqlite(db)
    database = schema["databases"][0]
    assert database["name"] == "shop"
    assert [table["name"] for table in database["tables"]] == [
        "customers",
        "notes",
        "orders",
        "pairs",
    ]
    customers = next(t for t in database["tables"] if t["name"] == "customers")
    columns = {column["name"]: column for column in customers["columns"]}
    assert columns["id"]["pk"] is True
    assert columns["email"]["unique"] is True
    assert columns["name"]["type"] == "TEXT"
    assert warnings and "composite" in warnings[0]


def test_reads_foreign_keys_including_implicit_primary_key(db: Path):
    schema, _ = introspect_sqlite(db)
    relations = {(r["child"], r["parent"]) for r in schema["relations"]}
    assert ("shop.orders.customer_id", "shop.customers.id") in relations
    # `references customers` has no column list; the single-column PK is used
    assert ("shop.notes.customer_id", "shop.customers.id") in relations


def test_writes_ledger_and_refuses_to_overwrite(tmp_path: Path, db: Path):
    out = tmp_path / "ledger"
    result = write_sqlite_ledger(db, out, write_config=True)
    assert (out / "schema.json").exists()
    assert (out / "schema-impact-map.yaml").read_text(encoding="utf-8").startswith("name: shop")
    assert (out / "entities.yaml").exists()
    assert (out / "rules.yaml").exists()
    assert (out / "sql").is_dir()
    assert result["tables"] == 4
    assert result["relations"] == 2

    with pytest.raises(DataError):
        write_sqlite_ledger(db, out)
    assert write_sqlite_ledger(db, out, force=True)["tables"] == 4


def test_cli_introspect_then_check(tmp_path: Path, db: Path):
    out = tmp_path / "ledger"
    assert (
        cli.main(
            ["introspect", "--sqlite", str(db), "--out", str(out), "--write-config"]
        )
        == 0
    )
    assert cli.main(["check", "--data", str(out)]) == 0


def test_sqlite_ledger_parses_sqlite_sql(tmp_path: Path, db: Path):
    out = tmp_path / "ledger"
    write_sqlite_ledger(db, out, write_config=True)
    (out / "sql" / "report.sql").write_text(
        "-- name: customer_report\n"
        "select o.id, c.email from orders o join customers c on o.customer_id = c.id\n",
        encoding="utf-8",
    )
    graph = build_from_dir(out)
    assert graph["stats"]["statements"] == 1

    payload = analyze(
        copy.deepcopy(graph),
        {"name": "Review customer id", "changes": {"analyze_columns": ["shop.customers.id"]}},
    )
    assert "shop.orders.customer_id" in payload["affected"]
    assert payload["statements"]


def test_missing_file_is_a_data_error(tmp_path: Path):
    with pytest.raises(DataError):
        introspect_sqlite(tmp_path / "nope.db")


def test_ddl_script_reads_the_same_schema_as_the_file_it_would_create(db: Path):
    from_file, _ = introspect_sqlite(db)
    from_script, warnings = introspect_ddl(DDL, "shop", source="schema.sql")
    assert from_script["databases"][0]["tables"] == from_file["databases"][0]["tables"]
    assert from_script["relations"] == from_file["relations"]
    assert warnings and "composite" in warnings[0]
    assert from_script["databases"][0]["comment"] == "SQLite DDL script schema.sql"


def test_ddl_script_without_tables_is_a_data_error():
    with pytest.raises(DataError, match="has no tables"):
        introspect_ddl("SELECT 1;")


def test_ddl_script_that_does_not_run_is_a_data_error():
    with pytest.raises(DataError, match="DDL script schema.sql"):
        introspect_ddl("CREATE TABLE broken (", "shop", source="schema.sql")


def test_cli_introspect_ddl_from_a_file_names_the_database_after_it(tmp_path: Path):
    script = tmp_path / "shop.sql"
    script.write_text(DDL, encoding="utf-8")
    out = tmp_path / "ledger"
    assert cli.main(["introspect", "--ddl", str(script), "--out", str(out)]) == 0
    schema = json.loads((out / "schema.json").read_text(encoding="utf-8"))
    assert schema["databases"][0]["name"] == "shop"
    assert not (out / "schema-impact-map.yaml").exists()


def test_cli_introspect_ddl_from_stdin(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(DDL))
    out = tmp_path / "ledger"
    assert (
        cli.main(
            ["introspect", "--ddl", "-", "--name", "shop", "--out", str(out), "--write-config"]
        )
        == 0
    )
    config = (out / "schema-impact-map.yaml").read_text(encoding="utf-8")
    assert config.startswith("name: shop\ndialect: sqlite")
    assert cli.main(["check", "--data", str(out)]) == 0


def test_cli_introspect_refuses_a_dialect_for_a_sqlite_source(tmp_path: Path, db: Path):
    assert cli.main(["introspect", "--sqlite", str(db), "--dialect", "mysql"]) == 1
    assert not (tmp_path / "schema.json").exists()


def test_a_table_whose_name_holds_a_dot_is_skipped():
    # a quoted name may hold a dot; the ledger writes database.table, so such a
    # table could not be named
    schema, warnings = introspect_ddl('CREATE TABLE "a.b" (id INTEGER PRIMARY KEY);\n' + DDL)
    assert "a.b" not in [table["name"] for table in schema["databases"][0]["tables"]]
    assert "table name contains a dot, skipped: a.b" in warnings


def test_a_partial_unique_index_does_not_make_a_key(db: Path):
    schema, _ = introspect_sqlite(db)
    notes = next(t for t in schema["databases"][0]["tables"] if t["name"] == "notes")
    # idx_notes_customer only constrains rows where customer_id is not null
    assert not any(column["unique"] for column in notes["columns"])


def test_refresh_keeps_the_notes_people_wrote(tmp_path: Path):
    out = tmp_path / "ledger"
    schema, warnings = introspect_ddl(DDL, "shop")
    write_ledger(schema, warnings, out)
    ledger = json.loads((out / "schema.json").read_text(encoding="utf-8"))
    ledger["instance"] = "shop-prod"
    [database] = ledger["databases"]
    database["comment"] = "The shop we all share"
    customers = database["tables"][0]
    customers["comment"], customers["rows"] = "Enterprise customers", 1200
    columns = {column["name"]: column for column in customers["columns"]}
    columns["name"]["comment"] = "Display name"
    columns["created_at"]["comment"] = "Set on insert"
    (out / "schema.json").write_text(json.dumps(ledger), encoding="utf-8")

    grown, warnings = introspect_ddl(
        DDL + "\nCREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);", "shop"
    )
    customers = grown["databases"][0]["tables"][0]
    customers["comment"] = "from the database"
    {c["name"]: c for c in customers["columns"]}["name"]["comment"] = "from the database"
    write_ledger(grown, warnings, out, force=True)

    refreshed = json.loads((out / "schema.json").read_text(encoding="utf-8"))
    [database] = refreshed["databases"]
    assert refreshed["instance"] == "shop-prod"
    assert database["comment"] == "The shop we all share"
    tables = {table["name"]: table for table in database["tables"]}
    assert "tags" in tables
    customers = tables["customers"]
    assert list(customers) == ["name", "comment", "rows", "columns"]
    assert customers["comment"] == "from the database"  # the database wins
    assert customers["rows"] == 1200  # the note stays
    columns = {column["name"]: column for column in customers["columns"]}
    assert columns["name"]["comment"] == "from the database"
    assert columns["created_at"]["comment"] == "Set on insert"


def test_force_overwrites_an_unreadable_ledger(tmp_path: Path):
    out = tmp_path / "ledger"
    out.mkdir()
    (out / "schema.json").write_text("{", encoding="utf-8")
    schema, warnings = introspect_ddl(DDL, "shop")
    write_ledger(schema, warnings, out, force=True)
    ledger = json.loads((out / "schema.json").read_text(encoding="utf-8"))
    assert ledger["instance"] == "sqlite"
