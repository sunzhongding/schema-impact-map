"""A Java project is read the way MyBatis-Plus sees it: as text, nothing loaded.

The fixture is a synthetic service over two databases, with every shape the
real ones showed: a shared base class, Lombok'd entities, ``@DS`` by constant
and by literal, ``ServiceImpl`` and plain services, wrappers and built-in
mapper calls, annotation SQL, and ``@References`` on entities and — wrongly —
on a DTO.
"""

import json
import shutil
from pathlib import Path

import pytest

from schema_impact_map import cli
from schema_impact_map.build import build_from_dir
from schema_impact_map.impact import analyze
from schema_impact_map.io import DataError
from schema_impact_map.java import read_java

FIXTURE = Path(__file__).parent / "fixtures" / "java" / "shop"
MAPPING = {"crm": "dst_crm", "customer": "dst_user"}

SCHEMA = {
    "instance": "test",
    "databases": [
        {"name": "dst_crm", "tables": [
            {"name": "crm_clue", "columns": [
                {"name": "id", "type": "bigint", "pk": True}, {"name": "creator_id", "type": "bigint"},
                {"name": "modifier_id", "type": "bigint"}, {"name": "p_id", "type": "bigint"},
                {"name": "biz_type", "type": "varchar(32)"}, {"name": "customer_id", "type": "bigint"},
                {"name": "owner_id", "type": "bigint"}, {"name": "create_time", "type": "datetime"},
                {"name": "status", "type": "varchar(16)"},
            ]},
            {"name": "customer_info", "columns": [
                {"name": "id", "type": "bigint", "pk": True}, {"name": "customer_name", "type": "varchar(64)"},
                {"name": "owner_id", "type": "bigint"}, {"name": "clue_id", "type": "bigint"},
            ]},
            {"name": "crm_orphan", "columns": [{"name": "id", "type": "bigint", "pk": True}, {"name": "code", "type": "varchar(8)"}]},
        ]},
        {"name": "dst_user", "tables": [
            {"name": "c_account", "columns": [{"name": "id", "type": "bigint", "pk": True}]},
            {"name": "crm_clue", "columns": [{"name": "id", "type": "bigint", "pk": True}]},   # shares a name
        ]},
    ],
    "relations": [],
}


def named(items: list[dict], key: str = "name") -> dict[str, dict]:
    return {item[key]: item for item in items}


@pytest.fixture()
def read() -> dict:
    return read_java(FIXTURE, datasources=MAPPING)


@pytest.fixture()
def ledger(tmp_path: Path) -> Path:
    root = tmp_path / "ledger"
    (root / "sql").mkdir(parents=True)
    (root / "schema-impact-map.yaml").write_text("name: shop\ndialect: mysql\n", encoding="utf-8")
    (root / "schema.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
    (root / "entities.yaml").write_text("entities: {}\n", encoding="utf-8")
    (root / "rules.yaml").write_text("ignore_columns: {}\n", encoding="utf-8")
    return root


@pytest.fixture()
def extracted(ledger: Path) -> Path:
    code = ["extract", "--java", str(FIXTURE), "--out", str(ledger)]
    for name, database in MAPPING.items():
        code += ["--datasource", f"{name}={database}"]
    assert cli.main(code) == 0
    return ledger


# ------------------------------------------------------------------- reading


def test_entities_map_tables_and_columns(read: dict):
    entities = named(read["entities"])
    assert set(entities) == {"Clue", "CustomerInfo", "Orphan"}
    clue = entities["Clue"]
    assert (clue["table"], clue["file"], clue["line"]) == ("crm_clue", "com/example/shop/crm/Clue.java", 8)
    # @TableId and @TableField name the column, a bare field is its name in snake case,
    # exist = false and serialVersionUID are no columns, and BaseDO's fields are inherited
    assert {field: column["column"] for field, column in clue["columns"].items()} == {
        "id": "id", "creatorId": "creator_id", "modifierId": "modifier_id", "pId": "p_id",
        "bizType": "biz_type", "customerId": "customer_id", "ownerId": "owner_id", "createTime": "create_time",
    }
    assert clue["columns"]["id"]["pk"] is True and clue["columns"]["pId"]["pk"] is False
    assert entities["CustomerInfo"]["table"] == "dst_crm.customer_info"          # @TableName(schema = ...)
    assert entities["Orphan"]["missing_base"] == "MissingBase" and "code" in entities["Orphan"]["columns"]


def test_references_come_from_the_annotation_and_from_the_javadoc(read: dict):
    relations = {(item["child"], item["parent"]): item for item in read["relations"]}
    assert set(relations) == {
        ("crm_clue.customer_id", "dst_crm.customer_info.id"),
        ("crm_clue.owner_id", "dst_user.c_account.id"),
        ("dst_crm.customer_info.owner_id", "dst_user.c_account.id"),
        ("dst_crm.customer_info.clue_id", "dst_crm.crm_clue.p_id"),
    }
    annotation = relations[("crm_clue.customer_id", "dst_crm.customer_info.id")]
    assert (annotation["file"], annotation["line"], annotation["snippet"]) == (
        "com/example/shop/crm/Clue.java", 18, '@References("dst_crm.customer_info.id")'
    )
    tag = relations[("crm_clue.owner_id", "dst_user.c_account.id")]
    assert (tag["line"], tag["snippet"]) == (23, "@references dst_user.c_account.id")


def test_statements_name_what_the_code_touches(read: dict):
    statements = read["statements"]
    assert {statement["kind"] for statement in statements} == {"select", "insert", "update", "delete"}
    by_name = [(s["file"].rsplit("/", 1)[-1], s["line"], s["name"], s["kind"]) for s in statements]
    # a wrapper reference is a statement of its own, with the column it names
    assert ("ClueServiceImpl.java", 7, "Clue.customerId", "select") in by_name
    assert ("ClueServiceImpl.java", 14, "Clue.bizType", "update") in by_name        # lambdaUpdate().set(...)
    assert ("ClueService.java", 19, "Clue.ownerId", "update") in by_name            # LambdaUpdateWrapper
    # built-in mapper calls: the entity's table, every column, and what they write
    insert = next(s for s in statements if s["name"] == "ClueMapper.insert")
    assert (insert["kind"], insert["tables"], insert["written"], insert["datasource"]) == (
        "insert", ["crm_clue"], ["crm_clue"], "crm"
    )
    assert len(insert["columns"]) == 8
    delete = next(s for s in statements if s["name"] == "ClueMapper.delete")
    assert delete["columns"] == [["crm_clue", "id"]]                               # by key only
    # `baseMapper` is the mapper of the ServiceImpl the call is in
    assert any(s["name"] == "ClueMapper.updateById" and s["file"].endswith("ClueServiceImpl.java") for s in statements)
    # a datasource is taken from the mapper's @DS; without one, from the class the call is in
    select = next(s for s in statements if s["name"] == "CustomerInfoMapper.selectById")
    assert select["datasource"] == "customer"
    # a getter outside a wrapper is not a column
    assert not any(s["name"] == "CustomerInfo.customerName" for s in statements)
    # annotation SQL is a rendering like any other
    sql = next(s for s in statements if s["name"] == "com.example.shop.crm.ClueMapper.count")
    assert sql["sql"] == ["SELECT COUNT(*) FROM crm_clue WHERE name = ?", "SELECT COUNT(*) FROM crm_clue"]


def test_what_cannot_be_read_is_named(read: dict):
    assert sorted(read["datasources"]) == ["crm", "customer"]
    assert [warning for warning in read["warnings"] if "MissingBase" in warning] == [
        "com/example/shop/crm/Orphan.java:4: Orphan extends MissingBase, which is not under the root; "
        "the fields it adds are not read"
    ]
    dto = [w for w in read["warnings"] if "ClueDTO" in w]
    assert dto == [
        "com/example/shop/crm/ClueDTO.java:4: ClueDTO.customerId has @References but ClueDTO maps no table (@TableName)",
        "com/example/shop/crm/ClueDTO.java:8: ClueDTO.displayId has @References but ClueDTO maps no table (@TableName)",
    ]


def test_a_datasource_with_no_database_and_a_missing_directory(tmp_path: Path):
    result = read_java(FIXTURE)
    assert result["datasources"] == ["crm", "customer"]
    assert any('@DS("crm") names no database' in w for w in result["warnings"])
    with pytest.raises(DataError, match="no Java source"):
        read_java(tmp_path)
    assert read_java(FIXTURE, reference="Ref")["relations"] == []   # the annotation is the one asked for


# -------------------------------------------------------------------- ledger


def test_extract_writes_what_the_graph_needs(capsys, extracted: Path):
    out, err = capsys.readouterr()
    assert "java.json: 3 entities, 4 references," in out and "Java file(s)" in out
    assert "MissingBase" in err and "ClueDTO" in err
    assert (extracted / "schema-impact-map.yaml").read_text(encoding="utf-8").rstrip().endswith("java: java.json")
    document = json.loads((extracted / "java.json").read_text(encoding="utf-8"))
    assert document["datasources"] == MAPPING
    assert {section: len(document[section]) for section in ("entities", "relations", "statements")} == {
        "entities": 3, "relations": 4, "statements": len(read_java(FIXTURE)["statements"]),
    }


def test_java_statements_and_references_join_the_graph(extracted: Path):
    graph = build_from_dir(extracted)
    assert graph["check"]["errors"] == [] and graph["check"]["warnings"] == []
    statements = named(graph["statements"])
    reference = statements["Clue.customerId"]
    assert (reference["kind"], reference["tables"], reference["columns"], reference["file"]) == (
        "select", ["dst_crm.crm_clue"], ["dst_crm.crm_clue.customer_id"], "com/example/shop/crm/ClueServiceImpl.java:7"
    )
    # the datasource settles a name two databases share
    assert statements["ClueMapper.insert"]["tables"] == ["dst_crm.crm_clue"]
    assert statements["CustomerInfoMapper.selectById"]["tables"] == ["dst_crm.customer_info"]
    assert statements["com.example.shop.crm.ClueMapper.count"]["tables"] == ["dst_crm.crm_clue"]

    # every @References is an edge with the file and line as evidence
    edge = next(
        e for e in graph["edges"]
        if {e["src"], e["dst"]} == {"column:dst_crm.crm_clue.customer_id", "column:dst_crm.customer_info.id"}
    )
    assert (edge["kind"], edge["method"], edge["confidence"]) == ("fk", "annotation", 1.0)
    assert edge["evidence"] == {
        "file": "com/example/shop/crm/Clue.java:18", "snippet": '@References("dst_crm.customer_info.id")',
    }
    # and what a reference explains is no longer undecided
    names = {group["name"] for group in graph["check"]["unresolved"]}
    assert "customer_id" not in names and "clue_id" not in names


def test_a_reference_to_a_column_nobody_has_is_an_error(extracted: Path):
    path = extracted / "java.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["relations"][0]["parent"] = "dst_crm.customer_info.nope"
    document["relations"][1]["child"] = "crm_missing.owner_id"
    path.write_text(json.dumps(document), encoding="utf-8")
    check = build_from_dir(extracted)["check"]
    assert check["errors"] == [
        "@References in com/example/shop/crm/Clue.java:18 points at a column the ledger does not have: "
        "dst_crm.customer_info.nope",
        "@References in com/example/shop/crm/Clue.java:23 sits on a column the ledger does not have: crm_missing.owner_id",
    ]


def test_a_datasource_left_unmapped_is_named_and_its_tables_fall_back(extracted: Path):
    path = extracted / "java.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["datasources"]["crm"] = ""
    path.write_text(json.dumps(document), encoding="utf-8")
    check = build_from_dir(extracted)["check"]
    assert any("@DS names a datasource with no database" in w and " crm" in w for w in check["warnings"])
    # two tables are called crm_clue: without the database the ledger's default decides
    statements = named(build_from_dir(extracted)["statements"])
    assert statements["ClueMapper.insert"]["tables"] == ["dst_crm.crm_clue"]    # the first database


def test_a_code_column_the_ledger_lacks_is_named(extracted: Path):
    path = extracted / "java.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    next(s for s in document["statements"] if s["name"] == "ClueMapper.insert")["columns"] = [["crm_clue", "no_such_column"]]
    path.write_text(json.dumps(document), encoding="utf-8")
    warnings = build_from_dir(extracted)["check"]["warnings"]
    assert any("column(s) the code maps that the ledger does not have: dst_crm.crm_clue.no_such_column" in w for w in warnings)


def test_joins_without_a_declaration_are_named_when_asked(extracted: Path):
    (extracted / "sql" / "owner_join.sql").write_text(
        "-- name: owner_join\nSELECT c.id FROM crm_clue c JOIN c_account a ON a.id = c.owner_id\n", encoding="utf-8"
    )
    assert build_from_dir(extracted)["check"]["warnings"] == []
    (extracted / "sql" / "owner_join.sql").write_text(
        "-- name: owner_join\nSELECT c.id FROM crm_clue c JOIN c_account a ON a.id = c.modifier_id\n", encoding="utf-8"
    )
    with (extracted / "schema-impact-map.yaml").open("a", encoding="utf-8") as handle:
        handle.write("require_declaration: true\n")
    warnings = build_from_dir(extracted)["check"]["warnings"]
    assert warnings and "1 join(s) in code between columns no declaration explains" in warnings[0]
    assert "dst_crm.crm_clue.modifier_id -> dst_user.c_account.id sql/owner_join.sql" in warnings[0]
    # a declared reference makes the join an evidence of it instead
    (extracted / "sql" / "owner_join.sql").write_text(
        "-- name: owner_join\nSELECT c.id FROM crm_clue c JOIN c_account a ON a.id = c.owner_id\n", encoding="utf-8"
    )
    assert build_from_dir(extracted)["check"]["warnings"] == []


def test_impact_lists_the_java_that_touches_a_column(extracted: Path):
    graph = build_from_dir(extracted)
    payload = analyze(graph, {"name": "customer_id", "changes": {"analyze_columns": ["dst_crm.crm_clue.customer_id"]}})
    touched = {s["name"] for s in payload["statements"]}
    assert {"Clue.customerId", "ClueMapper.insert", "ClueMapper.updateById"} <= touched
    assert "Clue.ownerId" not in touched
    # the reference carries the impact: the key the field holds is affected
    assert "dst_crm.customer_info.id" in payload["affected"]
