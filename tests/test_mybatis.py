"""Mapper XML is read as it stands: rendered by MyBatis' own rules, parsed as SQL.

The fixture is a synthetic mapper over the demo ledger (examples/shop), so the
statements resolve against tables the tests already know.
"""

import json
import shutil
from pathlib import Path

import pytest

from schema_impact_map import cli
from schema_impact_map.build import build_from_dir
from schema_impact_map.impact import analyze
from schema_impact_map.io import DataError
from schema_impact_map.mybatis import read_mappers

FIXTURES = Path(__file__).parent / "fixtures" / "mybatis"
SHOP = Path(__file__).resolve().parents[1] / "examples" / "shop"
DIALECT = "mysql"
NAMESPACE = "com.example.shop.OrderMapper."


def short(statements: list[dict]) -> dict[str, dict]:
    """Statements by the part of the name after the last dot."""
    return {statement["name"].rsplit(".", 1)[-1]: statement for statement in statements}


@pytest.fixture()
def ledger(tmp_path: Path) -> Path:
    root = tmp_path / "ledger"
    shutil.copytree(SHOP, root)
    return root


@pytest.fixture()
def extracted(ledger: Path) -> Path:
    assert cli.main(["extract", "--mybatis", str(FIXTURES / "shop"), "--out", str(ledger)]) == 0
    return ledger


# ------------------------------------------------------------------- reading


def test_statements_come_with_their_kind_and_line():
    text = (FIXTURES / "shop" / "OrderMapper.xml").read_text(encoding="utf-8")
    statements, warnings, files = read_mappers(FIXTURES / "shop", DIALECT)
    assert files == ["OrderMapper.xml"]
    assert len(statements) == 11 and len(warnings) == 1
    found = short(statements)
    assert {name: statement["kind"] for name, statement in found.items()} == {
        "find": "select", "byStatuses": "select", "detail": "select", "elsewhere": "select",
        "anywhere": "select", "nothing": "select", "add": "insert", "addAll": "insert",
        "touch": "update", "pick": "update", "purge": "delete",
    }
    line = lambda marker: text[: text.index(marker)].count("\n") + 1  # noqa: E731
    # the commented-out statement and the <sql> fragment do not shift a line
    assert found["find"]["line"] == line('<select id="find"')
    assert found["purge"]["line"] == line('<delete id="purge"')
    assert found["find"]["file"] == "OrderMapper.xml" and found["find"]["name"] == NAMESPACE + "find"


def test_every_condition_renders_both_ways():
    statements, _, _ = read_mappers(FIXTURES / "shop", DIALECT)
    found = short(statements)
    assert found["find"]["sql"] == [
        "SELECT o.id, o.customer_id, o.status, o.total_amount FROM orders o "
        "WHERE o.status = ? AND o.customer_id = ? ORDER BY o.placed_at DESC",
        "SELECT o.id, o.customer_id, o.status, o.total_amount FROM orders o ORDER BY o.placed_at DESC",
    ]
    # a statement without a condition has one rendering; CDATA and entities are read
    assert found["byStatuses"]["sql"] == ["SELECT id FROM orders WHERE status IN ? AND total_amount > ?"]
    assert found["detail"]["sql"][0].endswith("JOIN order_agents a ON a.order_id = o.id WHERE o.total_amount < ?")
    assert found["detail"]["sql"][1].endswith("LEFT JOIN order_agents a ON a.order_id = o.id WHERE o.total_amount < ?")
    # <trim> strips what its overrides name; <set> is a trim
    assert found["touch"]["sql"][0] == "UPDATE orders SET status = ?, total_amount = total_amount + 1 WHERE id = ?"
    assert found["pick"]["sql"][0] == "UPDATE orders SET status = 'new' , total_amount = 0 WHERE id = ?"
    # <selectKey> is a rendering of its own; <foreach> is rendered once
    assert found["add"]["sql"] == [
        "INSERT INTO orders (customer_id, status, total_amount) VALUES (?, ?, ?)",
        "SELECT LAST_INSERT_ID()",
    ]
    assert found["addAll"]["sql"] == ["INSERT INTO orders (customer_id, status, total_amount) VALUES (?, ?, ?)"]


def test_what_cannot_be_parsed_is_reported_and_interpolation_is_named():
    statements, warnings, _ = read_mappers(FIXTURES / "shop", DIALECT)
    found = short(statements)
    assert found["anywhere"]["interpolated"] == ["table"]
    assert found["anywhere"]["sql"] == ["SELECT COUNT(*) FROM __param__ WHERE id = ?"]
    nothing = found["nothing"]
    assert nothing["sql"] == [] and len(nothing["unparsed"]) == 2
    assert "\x1b" not in nothing["unparsed"][0] and "\n" not in nothing["unparsed"][0]
    assert warnings == [
        f"OrderMapper.xml:{nothing['line']}: {NAMESPACE}nothing renders to no parseable SQL: "
        f"{nothing['unparsed'][0]}"
    ]


def test_a_directory_without_mappers_is_an_error(tmp_path: Path):
    (tmp_path / "FakeMapper.xml").write_text("<configuration/>\n", encoding="utf-8")
    (tmp_path / "notes.xml").write_text("<mapper/>\n", encoding="utf-8")
    with pytest.raises(DataError, match="no mapper XML"):
        read_mappers(tmp_path, DIALECT)


# -------------------------------------------------------------------- ledger


def test_mapper_statements_join_the_graph(extracted: Path):
    graph = build_from_dir(extracted)
    mappers = [s for s in graph["statements"] if s["id"].startswith("mapper:")]
    assert len(mappers) == 11 and len(graph["statements"]) == 3 + 11
    found = short(mappers)

    add = found["add"]
    assert (add["kind"], add["tables"], add["written"]) == ("insert", ["shop.orders"], ["shop.orders"])
    assert add["file"] == f"OrderMapper.xml:{add['line']}" and add["line"] > 1
    # the columns an INSERT names count, though they are not column nodes
    assert add["columns"] == [
        "shop.orders.customer_id", "shop.orders.status", "shop.orders.total_amount",
    ]
    assert found["purge"]["written"] == ["shop.order_items"]
    assert found["purge"]["tables"] == ["shop.order_items", "shop.orders"]
    assert found["purge"]["columns"] == [
        "shop.order_items.order_id", "shop.orders.id", "shop.orders.status",
    ]
    assert found["detail"]["written"] == [] and found["anywhere"]["tables"] == []
    assert found["nothing"]["columns"] == []

    # joins found in a mapper are edges with the file and line as evidence
    edge = next(
        e for e in graph["edges"]
        if {e["src"], e["dst"]} == {"column:shop.orders.customer_id", "column:crm.customers.id"}
    )
    assert edge["kind"] == "fk" and "sql_join" in edge["method"]
    other = next(
        e for e in graph["edges"]
        if {e["src"], e["dst"]} == {"column:shop.order_agents.order_id", "column:shop.orders.id"}
    )
    assert "sql_join" in other["method"]
    assert {"file": f"OrderMapper.xml:{found['detail']['line']}", "snippet": "a.order_id = o.id"} in other["evidence"]


def test_check_names_what_the_code_touches_and_the_ledger_lacks(extracted: Path, capsys):
    assert cli.main(["check", "--data", str(extracted)]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("PASS")
    assert "1 table name(s) in mappers.json that the ledger does not have: warehouse_slots" in err
    assert "1 statement(s) in mappers.json render to nothing that parses here: OrderMapper.xml:" in err
    assert f"{NAMESPACE}nothing" in err


def test_impact_lists_the_mapper_statements(extracted: Path):
    graph = build_from_dir(extracted)
    payload = analyze(graph, {"name": "status", "changes": {"analyze_columns": ["shop.orders.status"]}})
    touched = {s["name"].rsplit(".", 1)[-1] for s in payload["statements"] if s["name"].startswith(NAMESPACE)}
    assert touched == {"find", "byStatuses", "add", "addAll", "touch", "pick", "purge"}
    assert "order_detail" in {s["name"] for s in payload["statements"]}     # sql/ still counts
    statement = next(s for s in payload["statements"] if s["name"] == NAMESPACE + "touch")
    assert statement["file"] == f"OrderMapper.xml:{statement['line']}" and statement["kind"] == "update"


def test_extract_says_what_it_found(ledger: Path, capsys):
    assert cli.main(["extract", "--mybatis", str(FIXTURES / "shop"), "--out", str(ledger)]) == 0
    out, err = capsys.readouterr()
    assert "-> " in out and "mappers.json: 11 statement(s) from " in out
    assert out.splitlines()[0].endswith("1 mapper file(s)")
    assert "delete 1, insert 2, select 6, update 2" in out
    assert "1 render to no parseable SQL" in err and "nothing renders to no parseable SQL" in err
    assert (ledger / "schema-impact-map.yaml").read_text(encoding="utf-8").rstrip().endswith("mappers: mappers.json")


# ------------------------------------------------------- several mapper roots


TWO_CUSTOMERS = {
    "instance": "test",
    "databases": [
        {"name": "crm", "tables": [{"name": "customers", "columns": [{"name": "id", "type": "bigint", "pk": True}]}]},
        {"name": "shop", "tables": [{"name": "customers", "columns": [{"name": "id", "type": "bigint", "pk": True}]}]},
    ],
    "relations": [],
}
ONE_STATEMENT = '<mapper namespace="m">%s</mapper>\n'


def two_customers_ledger(tmp_path: Path) -> Path:
    root = tmp_path / "ledger"
    root.mkdir()
    (root / "schema-impact-map.yaml").write_text("name: two\ndialect: mysql\n", encoding="utf-8")
    (root / "schema.json").write_text(json.dumps(TWO_CUSTOMERS), encoding="utf-8")
    (root / "entities.yaml").write_text("entities: {}\n", encoding="utf-8")
    (root / "rules.yaml").write_text("ignore_columns: {}\n", encoding="utf-8")
    return root


def mapper_root(tmp_path: Path, name: str, body: str) -> Path:
    root = tmp_path / name
    root.mkdir()
    (root / "ApiMapper.xml").write_text(ONE_STATEMENT % body, encoding="utf-8")
    (root / "FakeMapper.xml").write_text("<configuration/>\n", encoding="utf-8")   # not a mapper
    (root / "notes.xml").write_text("<mapper/>\n", encoding="utf-8")              # not named as one
    return root


def tables_of(ledger: Path) -> list[list[str]]:
    return [s["tables"] for s in build_from_dir(ledger)["statements"]]


def test_the_mappers_database_settles_a_name_two_databases_share(tmp_path: Path):
    ledger = two_customers_ledger(tmp_path)
    root = mapper_root(tmp_path, "crm-api", '<select id="one">SELECT id FROM customers</select>')
    assert cli.main(["extract", "--mybatis", str(root), "--out", str(ledger), "--database", "crm"]) == 0
    assert tables_of(ledger) == [["crm.customers"]]

    # the same root again replaces what it wrote, with whatever it says now
    (root / "ApiMapper.xml").write_text(ONE_STATEMENT % '<select id="two">SELECT id FROM shop.customers</select>', encoding="utf-8")
    assert cli.main(["extract", "--mybatis", str(root), "--out", str(ledger)]) == 0
    assert [s["name"] for s in build_from_dir(ledger)["statements"]] == ["m.two"]
    assert tables_of(ledger) == [["shop.customers"]]


def test_roots_accumulate_and_each_keeps_its_own(tmp_path: Path):
    ledger = two_customers_ledger(tmp_path)
    crm = mapper_root(tmp_path, "crm-api", '<select id="one">SELECT id FROM customers</select>')
    shop = mapper_root(tmp_path, "shop-api", '<select id="one">SELECT id FROM customers</select>')
    assert cli.main(["extract", "--mybatis", str(crm), "--out", str(ledger), "--database", "crm"]) == 0
    assert cli.main(["extract", "--mybatis", str(shop), "--out", str(ledger), "--database", "shop"]) == 0
    assert tables_of(ledger) == [["crm.customers"], ["shop.customers"]]
    assert cli.main(["extract", "--mybatis", str(crm), "--out", str(ledger), "--database", "crm"]) == 0
    assert tables_of(ledger) == [["shop.customers"], ["crm.customers"]]


def test_extract_needs_a_ledger_and_a_dialect(tmp_path: Path, capsys):
    root = mapper_root(tmp_path, "api", '<select id="one">SELECT 1</select>')
    assert cli.main(["extract", "--mybatis", str(root), "--out", str(tmp_path / "nowhere")]) == 1
    assert "has no schema-impact-map.yaml" in capsys.readouterr().err

    ledger = two_customers_ledger(tmp_path)
    (ledger / "schema-impact-map.yaml").write_text("name: two\n", encoding="utf-8")   # no dialect
    assert cli.main(["extract", "--mybatis", str(root), "--out", str(ledger)]) == 1
    assert "--dialect <dialect> is needed" in capsys.readouterr().err
    assert cli.main(["extract", "--mybatis", str(root), "--out", str(ledger), "--dialect", "nope"]) == 1
    assert "unknown dialect: nope" in capsys.readouterr().err
