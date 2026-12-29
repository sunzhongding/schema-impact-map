import json
from pathlib import Path

import pytest

# No relation and no entity: every id column is undecided until a decision says
# otherwise. Shared by the tests for the ledger, for impact and for proposals.
SMALL = {
    "instance": "test",
    "databases": [
        {
            "name": "shop",
            "comment": "The shop",
            "tables": [
                {
                    "name": "users",
                    "comment": "Accounts",
                    "columns": [
                        {"name": "id", "type": "bigint", "pk": True},
                        {"name": "device_id", "type": "text"},
                    ],
                },
                {
                    "name": "orders",
                    "columns": [
                        {"name": "id", "type": "bigint", "pk": True},
                        {"name": "user_id", "type": "bigint"},
                        {"name": "owner_id", "type": "bigint"},
                        {"name": "device_id", "type": "text"},
                    ],
                },
            ],
        }
    ],
    "relations": [],
}


@pytest.fixture()
def small(tmp_path: Path) -> Path:
    ledger = tmp_path / "ledger"
    (ledger / "sql").mkdir(parents=True)
    (ledger / "schema-impact-map.yaml").write_text("name: small\ndialect: sqlite\n", encoding="utf-8")
    (ledger / "schema.json").write_text(json.dumps(SMALL), encoding="utf-8")
    (ledger / "entities.yaml").write_text("entities: {}\n", encoding="utf-8")
    (ledger / "rules.yaml").write_text('ignore_columns: {}\nrelation_patterns:\n  - "*_id"\n', encoding="utf-8")
    return ledger


@pytest.fixture()
def write():
    def _write(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")

    return _write
