import json
import shutil
from pathlib import Path

import pytest

from schema_impact_map import cli
from schema_impact_map.build import build_from_dir
from schema_impact_map.io import DataError

from conftest import SMALL

DATA = Path(__file__).resolve().parents[1] / "examples" / "shop"


def write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def test_build_demo_graph():
    graph = build_from_dir(DATA)
    assert graph["stats"]["databases"] == 4
    assert graph["stats"]["tables"] == 8
    assert graph["stats"]["columns"] == 35
    assert graph["stats"]["statements"] == 3
    assert graph["check"]["ok"], graph["check"]["errors"]
    assert graph["check"]["unresolved"] == []


def test_cross_database_relation():
    graph = build_from_dir(DATA)
    edges = {(edge["src"], edge["dst"]) for edge in graph["edges"]}
    assert ("column:shop.orders.customer_id", "column:crm.customers.id") in edges
    assert ("column:billing.invoices.order_id", "column:shop.orders.id") in edges


def test_sql_join_merges_into_declared_fk():
    graph = build_from_dir(DATA)
    # declared FK + SQL join should be merged into one strong edge
    edge = next(
        edge for edge in graph["edges"]
        if edge["src"] == "column:shop.orders.customer_id"
        and edge["dst"] == "column:crm.customers.id"
    )
    assert edge["kind"] == "fk"
    assert edge["confidence"] == 1.0
    assert "sql_join" in edge["method"]


# --------------------------------------------------- a ledger nothing declares
# `small` and `write` come from conftest.py: no relation, no entity, every id
# column undecided until a decision says otherwise.



def test_undecided_columns_come_back_grouped_by_name(small: Path):
    check = build_from_dir(small)["check"]
    assert check["ok"] is False
    assert check["errors"] == []
    assert check["orphans"] == [
        "shop.orders.user_id", "shop.orders.owner_id", "shop.orders.device_id", "shop.users.device_id",
    ]
    assert check["unresolved"] == [
        {"name": "device_id", "count": 2, "databases": ["shop"]},
        {"name": "owner_id", "count": 1, "databases": ["shop"]},
        {"name": "user_id", "count": 1, "databases": ["shop"]},
    ]


def test_a_primary_key_named_like_a_reference_is_not_undecided(small: Path):
    # 19 of the 361 tables of the first real schema this was run on are keyed by
    # a column called *_id: a table's own key is what others reference, not a reference
    schema = json.loads(json.dumps(SMALL))
    customer = {"name": "customers", "columns": [{"name": "customer_id", "type": "bigint", "pk": True}]}
    schema["databases"][0]["tables"].append(customer)
    (small / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    check = build_from_dir(small)["check"]
    assert [g["name"] for g in check["unresolved"]] == ["device_id", "owner_id", "user_id"]

    # half of a composite key is another matter: both halves stay in the queue
    customer["columns"].append({"name": "tenant_id", "type": "bigint", "pk": True})
    (small / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    check = build_from_dir(small)["check"]
    assert check["orphans"][:2] == ["shop.customers.customer_id", "shop.customers.tenant_id"]
    assert [g["name"] for g in check["unresolved"]] == [          # the widest name first
        "device_id", "customer_id", "owner_id", "tenant_id", "user_id",
    ]


def test_views_are_not_hidden_by_undecided_columns(small: Path, tmp_path: Path, capsys):
    assert cli.main(["check", "--data", str(small)]) == 1
    out = capsys.readouterr().out
    assert "FAIL: 4 unresolved id column(s) in 3 name(s)" in out
    assert "? device_id x2  (shop)" in out
    assert cli.main(["map", "--data", str(small), "--out", str(tmp_path / "map.html")]) == 0
    assert "4 id column(s) that no relation or decision explains" in capsys.readouterr().err
    # a broken relation still stops everything
    schema = {**SMALL, "relations": [{"child": "shop.orders.user_id", "parent": "shop.nope.id"}]}
    (small / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    assert cli.main(["map", "--data", str(small), "--out", str(tmp_path / "map.html")]) == 1
    assert "relation references unknown column: shop.nope.id" in capsys.readouterr().err


USER, OWNER, ORDER_DEVICE, USER_DEVICE = (
    "shop.orders.user_id", "shop.orders.owner_id", "shop.orders.device_id", "shop.users.device_id",
)


@pytest.mark.parametrize(
    "rule, left",
    [
        ("device_id", [USER, OWNER]),                      # bare name, as before
        ("shop.users.device_id", [USER, OWNER, ORDER_DEVICE]),  # qualified name
        ("*.device_id", [USER, OWNER]),                    # a glob
        ("shop.orders.*_id", [USER_DEVICE]),               # scoped to one table
    ],
)
def test_an_ignore_rule_names_columns_three_ways(small: Path, rule, left):
    write(small / "rules.yaml", f'ignore_columns:\n  "{rule}": not an account\n')
    assert build_from_dir(small)["check"]["orphans"] == left


def test_an_ignore_pattern_that_reaches_nothing_is_an_error(small: Path):
    write(small / "rules.yaml", 'ignore_columns:\n  "*.nowhere_id": stale\n')
    check = build_from_dir(small)["check"]
    assert check["errors"] == ["ignore rule matches no column: *.nowhere_id"]


def test_an_entity_alias_is_a_pattern(small: Path):
    write(
        small / "entities.yaml",
        "entities:\n  account:\n    canonical: shop.users.id\n    aliases:\n      - \"*.user_id\"\n",
    )
    graph = build_from_dir(small)
    [entity] = graph["entities"]
    assert entity["members"] == [
        {"column": "shop.users.id", "role": "canonical"},
        {"column": "shop.orders.user_id", "role": "alias"},
    ]
    edge = next(e for e in graph["edges"] if e["dst"] == "entity:account" and e["kind"] == "same_entity" and e["src"].endswith("user_id"))
    assert edge["evidence"] == {"file": "entities.yaml", "snippet": "alias: *.user_id"}
    assert [g["name"] for g in graph["check"]["unresolved"]] == ["device_id", "owner_id"]


def test_an_entity_pattern_that_reaches_nothing_is_an_error(small: Path):
    write(
        small / "entities.yaml",
        "entities:\n  account:\n    canonical: shop.users.id\n    aliases:\n      - \"*.nowhere_id\"\n",
    )
    assert build_from_dir(small)["check"]["errors"] == [
        "entity account: pattern matches no column: *.nowhere_id"
    ]


# ------------------------------------------------------ decisions by column name

def decide(small: Path, *entries: str) -> None:
    write(small / "decisions.yaml", "\n".join(entries) + "\n")


DECISION = """
- name: user_id
  pattern: "*.user_id"
  columns: 1
  comment: who placed the order
  accept: true
  alias_of: shop.users.id
""".lstrip()


def test_an_accepted_decision_becomes_an_alias(small: Path):
    decide(small, DECISION)
    graph = build_from_dir(small)
    assert graph["check"]["errors"] == []
    assert [g["name"] for g in graph["check"]["unresolved"]] == ["device_id", "owner_id"]
    [entity] = graph["entities"]
    assert entity["name"] == "users"           # the parent table names the entity
    assert entity["title"] == "Accounts"       # ...its comment titles it
    assert entity["canonical"] == "shop.users.id"
    assert {m["column"]: m["role"] for m in entity["members"]} == {
        "shop.users.id": "canonical", "shop.orders.user_id": "alias",
    }


def test_a_decision_joins_the_entity_that_already_claims_the_key(small: Path):
    write(
        small / "entities.yaml",
        "entities:\n  account:\n    title: Shopper\n    canonical: shop.users.id\n    aliases:\n      - shop.orders.owner_id\n",
    )
    decide(small, DECISION)
    graph = build_from_dir(small)
    [entity] = graph["entities"]
    assert entity["name"] == "account"
    assert entity["title"] == "Shopper"
    assert {m["column"] for m in entity["members"]} == {
        "shop.users.id", "shop.orders.owner_id", "shop.orders.user_id",
    }


def test_a_decision_nobody_accepted_changes_nothing(small: Path):
    decide(small, DECISION.replace("accept: true", "accept: false"))
    graph = build_from_dir(small)
    assert graph["entities"] == []
    assert graph["check"]["ok"] is False


def test_an_accepted_decision_can_ignore(small: Path):
    decide(
        small,
        '- name: device_id\n  pattern: "*.device_id"\n  accept: true\n  ignore: a device, not an account\n',
    )
    assert [g["name"] for g in build_from_dir(small)["check"]["unresolved"]] == ["owner_id", "user_id"]


@pytest.mark.parametrize(
    "entry, error",
    [
        ('- name: x\n  pattern: "*.user_id"\n  accept: true\n', "decides nothing"),
        ('- name: x\n  pattern: "*.user_id"\n  accept: true\n  alias_of: shop.nope.id\n', "unknown column: shop.nope.id"),
        ('- name: x\n  pattern: "*.nowhere_id"\n  accept: true\n  ignore: stale\n', "matches no column: *.nowhere_id"),
    ],
)
def test_a_broken_decision_is_an_error(small: Path, entry, error):
    decide(small, entry)
    assert any(error in e for e in build_from_dir(small)["check"]["errors"])


def test_decisions_must_be_a_list(small: Path):
    write(small / "decisions.yaml", "name: user_id\n")
    with pytest.raises(DataError, match="decisions must be a list"):
        build_from_dir(small)


# --------------------------------------------------------- demo ledger, edited

@pytest.fixture()
def shop(tmp_path: Path) -> Path:
    shutil.copytree(DATA, tmp_path / "shop")
    return tmp_path / "shop"


def test_a_pattern_in_the_demo_ledger_reaches_every_customer_column(shop: Path):
    write(
        shop / "entities.yaml",
        "entities:\n  customer:\n    canonical: crm.customers.id\n    aliases:\n      - \"*.customer_id\"\n",
    )
    graph = build_from_dir(shop)
    entity = next(e for e in graph["entities"] if e["name"] == "customer")
    assert {m["column"] for m in entity["members"]} == {
        "crm.customers.id", "shop.orders.customer_id",
        "crm.customer_profiles.customer_id", "billing.invoices.customer_id",
    }
    assert graph["check"]["ok"], graph["check"]["errors"]
