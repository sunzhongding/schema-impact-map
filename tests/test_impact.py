from pathlib import Path

from schema_impact_map.build import build_from_dir
from schema_impact_map.impact import analyze, analyze_file
from schema_impact_map.report import to_json

DATA = Path(__file__).resolve().parents[1] / "examples" / "shop"


def test_customer_key_impact():
    graph = build_from_dir(DATA)
    payload = analyze_file(graph, DATA / "plans" / "customer-key.yaml")
    assert payload["changed"] == {"crm.customers.id": {"action": "analyze", "severity": "breaking"}}
    # each alias also has a declared FK, so the entity adds nothing here
    assert len(payload["affected"]) == 3
    assert "shop.orders.customer_id" in payload["affected"]
    assert "billing.invoices.customer_id" in payload["affected"]
    assert "crm.customer_profiles.customer_id" in payload["affected"]
    assert {statement["name"] for statement in payload["statements"]} == {
        "order_detail",
        "invoice_report",
    }


def test_add_refund_status_collisions():
    graph = build_from_dir(DATA)
    payload = analyze_file(graph, DATA / "plans" / "add-refund-status.yaml")
    assert payload["changed"]["shop.refunds.status"]["action"] == "add"
    collisions = payload["collisions"]["shop.refunds.status"]
    names = {item["qualified"] for item in collisions}
    assert "shop.orders.status" in names
    assert "billing.invoices.status" in names


def test_impact_does_not_mutate_source_graph():
    graph = build_from_dir(DATA)
    before = len(graph["columns"])
    analyze_file(graph, DATA / "plans" / "add-refund-status.yaml")
    assert len(graph["columns"]) == before


def test_an_entity_decision_carries_impact_without_a_foreign_key(small, write):
    # no relation is declared anywhere: only a person said these are one entity
    write(
        small / "entities.yaml",
        "entities:\n  account:\n    canonical: shop.users.id\n"
        "    aliases:\n      - shop.orders.user_id\n      - shop.orders.owner_id\n"
        "    alternate_keys:\n      - shop.orders.device_id\n",
    )
    payload = analyze(
        build_from_dir(small),
        {"name": "Drop the user key", "changes": {"remove_columns": ["shop.users.id"]}},
    )
    assert sorted(payload["affected"]) == ["shop.orders.owner_id", "shop.orders.user_id"]
    # a business key names the entity with other values; it is not reached
    assert to_json(payload)["affected"] == [
        {"column": "shop.orders.owner_id", "evidence": "same_entity 1.00 · human"},
        {"column": "shop.orders.user_id", "evidence": "same_entity 1.00 · human"},
    ]


def test_changing_an_alias_reaches_the_rest_of_the_entity(small, write):
    write(
        small / "entities.yaml",
        "entities:\n  account:\n    canonical: shop.users.id\n    aliases:\n"
        "      - \"*.orders.user_id\"\n      - \"*.orders.owner_id\"\n",
    )
    payload = analyze(
        build_from_dir(small),
        {"name": "Retype owner", "changes": {"analyze_columns": ["shop.orders.owner_id"]}},
    )
    assert sorted(payload["affected"]) == ["shop.orders.user_id", "shop.users.id"]
