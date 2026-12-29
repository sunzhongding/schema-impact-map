"""The queue of undecided columns, its evidence, and the probe that settles it.

The probe here runs real read-only queries against a SQLite file through the
``sqlite3`` client, which is all a probe ever is: a command the user configures.
"""

import json
import sqlite3
from pathlib import Path

import pytest
import yaml

from schema_impact_map import cli
from schema_impact_map.build import build_from_dir
from schema_impact_map.io import DataError
from schema_impact_map.propose import (
    Proposer, against, against_groups, against_markdown, draft, propose, to_markdown,
)
from schema_impact_map.probe import Probe, verdict

# nothing is declared: every id column is undecided
SCHEMA = {
    "instance": "test",
    "databases": [
        {
            "name": "shop",
            "tables": [
                {"name": "users", "columns": [
                    {"name": "id", "type": "INTEGER", "pk": True}, {"name": "device_id", "type": "TEXT"}]},
                {"name": "customers", "columns": [{"name": "customer_id", "type": "INTEGER", "pk": True}]},
                {"name": "customer_profiles", "columns": [{"name": "id", "type": "INTEGER", "pk": True}]},
                {"name": "orders", "columns": [
                    {"name": "id", "type": "INTEGER", "pk": True}, {"name": "user_id", "type": "INTEGER"},
                    {"name": "customer_id", "type": "INTEGER"}, {"name": "item_id", "type": "INTEGER"}]},
                {"name": "carts", "columns": [
                    {"name": "id", "type": "INTEGER", "pk": True}, {"name": "customer_id", "type": "INTEGER"}]},
                {"name": "items", "columns": [{"name": "id", "type": "INTEGER", "pk": True}]},
                {"name": "item_archives", "columns": [{"name": "id", "type": "INTEGER", "pk": True}]},
                {"name": "tags", "columns": [{"name": "id", "type": "INTEGER", "pk": True}]},
                {"name": "notes", "columns": [
                    {"name": "id", "type": "INTEGER", "pk": True}, {"name": "tag_id", "type": "INTEGER"}]},
                {"name": "audit_logs", "columns": [
                    {"name": "id", "type": "INTEGER", "pk": True}, {"name": "creator_id", "type": "INTEGER"}]},
            ],
        },
        {
            "name": "crm",
            "tables": [{"name": "customers", "columns": [{"name": "id", "type": "INTEGER", "pk": True}]}],
        },
    ],
    "relations": [],
}
# shop.customers holds every customer_id; customer_profiles holds none of them;
# two item_ids point at rows that are gone; tags and notes are empty
DATA = """
CREATE TABLE users (id INTEGER PRIMARY KEY, device_id TEXT);
CREATE TABLE customers (customer_id INTEGER PRIMARY KEY);
CREATE TABLE customer_profiles (id INTEGER PRIMARY KEY);
CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, customer_id INTEGER, item_id INTEGER);
CREATE TABLE carts (id INTEGER PRIMARY KEY, customer_id INTEGER);
CREATE TABLE items (id INTEGER PRIMARY KEY);
CREATE TABLE item_archives (id INTEGER PRIMARY KEY);
CREATE TABLE tags (id INTEGER PRIMARY KEY);
CREATE TABLE notes (id INTEGER PRIMARY KEY, tag_id INTEGER);
CREATE TABLE audit_logs (id INTEGER PRIMARY KEY, creator_id INTEGER);
INSERT INTO users VALUES (1, 'd1'), (2, 'd2'), (3, 'd3');
INSERT INTO customers VALUES (1), (2), (3);
INSERT INTO customer_profiles VALUES (10), (20), (30);
INSERT INTO orders VALUES (1, 1, 1, 1), (2, 2, 2, 2), (3, 3, 3, 3), (4, 9, 1, 999), (5, 9, 3, 998);
INSERT INTO carts WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 120)
  SELECT x, 1 + x % 3 FROM n;
INSERT INTO items VALUES (1), (2), (3);
INSERT INTO item_archives VALUES (100), (200);
INSERT INTO audit_logs VALUES (1, 1), (2, 2), (3, 42);
"""
JOIN = "-- name: orders_of_user\nselect o.id from orders o join users u on o.user_id = u.id\n"


def write_config(ledger: Path, database: Path | None = None) -> None:
    probe = f"probe:\n  command: [sqlite3, {database}]\n  sample: 1000\n" if database else ""
    (ledger / "schema-impact-map.yaml").write_text(f"name: shop\ndialect: sqlite\n{probe}", encoding="utf-8")


@pytest.fixture()
def ledger(tmp_path: Path) -> Path:
    root = tmp_path / "ledger"
    (root / "sql").mkdir(parents=True)
    write_config(root)
    (root / "schema.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
    (root / "entities.yaml").write_text("entities: {}\n", encoding="utf-8")
    (root / "rules.yaml").write_text('ignore_columns: {}\nrelation_patterns:\n  - "*_id"\n', encoding="utf-8")
    (root / "sql" / "orders_of_user.sql").write_text(JOIN, encoding="utf-8")
    return root


@pytest.fixture()
def database(tmp_path: Path) -> Path:
    path = tmp_path / "shop.db"
    conn = sqlite3.connect(path)
    conn.executescript(DATA)
    conn.commit()
    conn.close()
    return path


@pytest.fixture()
def probe(database: Path) -> Probe:
    running = Probe(["sqlite3", str(database)], "sqlite", sample=1000, timeout=20)
    yield running
    running.close()


def graph_of(ledger: Path) -> dict:
    return build_from_dir(ledger)


def by_target(result: dict) -> dict[tuple[str, str], dict]:
    return {(group["database"], group["name"]): group for group in result["groups"]}


def single_database(ledger: Path) -> None:
    """Drop crm: a SQLite probe reaches tables by name, so two `customers` would meet."""
    schema = {**SCHEMA, "databases": SCHEMA["databases"][:1]}
    (ledger / "schema.json").write_text(json.dumps(schema), encoding="utf-8")


# ------------------------------------------------------------------ candidates


def test_candidates_come_strongest_first(ledger: Path):
    proposer = Proposer(graph_of(ledger))
    columns = {column["qualified"]: column for column in graph_of(ledger)["columns"]}

    # a key called customer_id; a table called like the column; the same, in another database
    assert [(c["parent"], c["rule"], c["confidence"]) for c in proposer.candidates(columns["shop.orders.customer_id"])] == [
        ("shop.customers.customer_id", "same_name_key", 0.7),
        ("shop.customer_profiles.id", "naming", 0.5),
        ("crm.customers.id", "naming", 0.4),
    ]
    # an audit-style column: a guess, and only that
    assert [(c["parent"], c["rule"], c["confidence"]) for c in proposer.candidates(columns["shop.audit_logs.creator_id"])] == [
        ("shop.users.id", "audit", 0.3),
    ]
    # a text column cannot hold an integer key
    assert proposer.candidates(columns["shop.users.device_id"]) == []
    # user_id is joined in sql/: already an edge of the graph, so it never queues,
    # however many tables are named like it
    assert "shop.orders.user_id" not in graph_of(ledger)["check"]["orphans"]


def test_a_key_of_another_type_is_not_a_candidate(ledger: Path):
    schema = json.loads(json.dumps(SCHEMA))
    schema["databases"][0]["tables"][1]["columns"][0]["type"] = "varchar(32)"
    (ledger / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    column = next(c for c in graph_of(ledger)["columns"] if c["qualified"] == "shop.orders.customer_id")
    assert [c["parent"] for c in Proposer(graph_of(ledger)).candidates(column)] == [
        "shop.customer_profiles.id", "crm.customers.id",
    ]


# --------------------------------------------------------------------- the queue


def test_the_queue_is_grouped_by_database_and_name(ledger: Path):
    result = propose(graph_of(ledger))
    groups = by_target(result)
    assert (result["total"], result["names"], result["probed"]) == (6, 5, False)
    assert set(groups) == {
        ("shop", "device_id"), ("shop", "customer_id"),
        ("shop", "item_id"), ("shop", "tag_id"), ("shop", "creator_id"),
    }
    customer = groups[("shop", "customer_id")]
    assert customer["count"] == 2
    assert customer["columns"] == ["shop.carts.customer_id", "shop.orders.customer_id"]
    assert customer["suggested"] == "shop.customers.customer_id"
    assert [(c["parent"], c["rules"], c["columns"]) for c in customer["candidates"]] == [
        ("shop.customers.customer_id", ["same_name_key"], 2),
        ("shop.customer_profiles.id", ["naming"], 2),
        ("crm.customers.id", ["naming"], 2),
    ]
    # only a guess: the audit rule never suggests on its own, nor do two naming candidates
    assert groups[("shop", "creator_id")]["suggested"] is None
    assert groups[("shop", "item_id")]["suggested"] is None
    assert groups[("shop", "device_id")]["candidates"] == []
    assert [g["count"] for g in result["groups"]] == [2, 1, 1, 1, 1]   # the widest first


def test_for_takes_a_name_in_every_database_or_one_database(ledger: Path):
    result = propose(graph_of(ledger), names={"customer_id", "shop.creator_id"})
    assert set(by_target(result)) == {("shop", "customer_id"), ("shop", "creator_id")}
    assert propose(graph_of(ledger), names={"crm.customer_id"})["groups"] == []


def test_markdown_lists_the_queue(ledger: Path):
    text = to_markdown(propose(graph_of(ledger)))
    assert "# Undecided id columns · 6 in 5 name(s)" in text
    row = next(line for line in text.splitlines() if "| `shop` | `customer_id` |" in line)
    assert "`shop.customers.customer_id` (+2 more)" in row and "same_name_key 0.70" in row
    row = next(line for line in text.splitlines() if "| `shop` | `device_id` |" in line)
    assert row.endswith("| — | no table named like it: an audit or a polymorphic column? `--for NAME --parent <key>` |")


def test_draft_waits_for_accept_and_skips_what_is_already_decided(ledger: Path):
    text = draft(propose(graph_of(ledger)), existing={"shop.*.creator_id"})
    assert text.startswith("- name: customer_id\n  pattern: shop.*.customer_id\n")
    assert "name: creator_id" not in text
    assert text.count("accept: false") == 4 and "accept: true" not in text
    assert "alias_of: shop.customers.customer_id" in text
    # a group with two candidates and no suggestion drafts no key, and says what to fill in
    item = text[text.index("- name: item_id"):text.index("- name: tag_id")]
    assert "\n  alias_of:" not in item and "shop.items.id" in item and "shop.item_archives.id" in item
    assert ("\n  # fill in one of:\n  #   alias_of: database.table.column\n"
            "  #   ignore: why it is not a relationship") in item


# ----------------------------------------------------------------------- probing


def test_the_data_chooses_between_candidates_and_reports_empty_tables(ledger: Path, probe):
    single_database(ledger)
    result = propose(graph_of(ledger), probe=probe)
    groups = by_target(result)
    assert result["probed"] is True

    customer = groups[("shop", "customer_id")]["candidates"]
    assert customer[0]["parent"] == "shop.customers.customer_id"
    assert customer[0]["confidence"] == 0.95 and "value_overlap" in customer[0]["rules"]
    assert customer[0]["value_overlap"] == {
        "sampled": 125, "orphans": 0, "probed": 2, "verdict": "all 125 sampled values are keys",
    }
    assert customer[1]["parent"] == "shop.customer_profiles.id" and customer[1]["confidence"] == 0.1

    # 3 of 5 item_ids are items, none is an archived item: by far the best of the two
    item = groups[("shop", "item_id")]
    assert item["suggested"] == "shop.items.id"
    assert item["candidates"][0]["confidence"] == 0.7
    assert item["candidates"][0]["value_overlap"]["verdict"].endswith("; by far the best of the 2 probed")

    # the audit guess was tested and lost
    assert groups[("shop", "creator_id")]["candidates"][0]["confidence"] == 0.1

    # shop.notes is empty: nothing was learned, and the queue says so
    assert groups[("shop", "tag_id")]["note"] == "no rows in the 1 sampled table(s)"
    assert groups[("shop", "tag_id")]["candidates"][0]["confidence"] == 0.5


def test_verdicts_keep_dirty_data_from_hiding_a_parent():
    assert verdict(0, 0) == (0.0, "no data in the sample")
    assert verdict(500, 0) == (0.95, "all 500 sampled values are keys")
    assert verdict(12, 0) == (0.8, "all 12 sampled values are keys (a thin sample)")
    assert verdict(36, 2) == (0.7, "2 of 36 sampled values are not keys")
    assert verdict(100, 50) == (0.1, "50 of 100 sampled values are not keys")


def test_against_a_key_a_person_named(ledger: Path, probe):
    graph = graph_of(ledger)
    right = against(graph, {"customer_id"}, "shop.customers.customer_id", probe)
    assert right["names"] == ["shop.customer_id"]
    assert [(row["column"], row["orphans"]) for row in right["rows"]] == [
        ("shop.carts.customer_id", 0), ("shop.orders.customer_id", 0),
    ]
    assert [group["suggested"] for group in against_groups(right)] == ["shop.customers.customer_id"]

    wrong = against(graph, {"customer_id"}, "shop.customer_profiles.id", probe)
    assert against_groups(wrong)[0]["suggested"] is None
    text = against_markdown(wrong)
    assert "## `shop.customer_id` · 0 of 2 sampled columns hold it" in text
    with pytest.raises(DataError, match="unknown column: shop.nope.id"):
        against(graph, {"customer_id"}, "shop.nope.id", probe)


def test_most_columns_decide_for_a_name_and_the_rest_are_listed():
    # four tables hold the key, one holds something else: the columns vote
    rows = [
        {"column": f"shop.t{i}.ref_id", "target": "shop.ref_id", **sample}
        for i, sample in enumerate([{"sampled": 10, "orphans": 0}] * 4 + [{"sampled": 10, "orphans": 10}])
    ]
    result = {"parent": "shop.users.id", "names": ["shop.ref_id"], "rows": rows}
    assert against_groups(result)[0]["suggested"] == "shop.users.id"
    assert against_groups(result)[0]["value_overlap"] == "4 of 5 sampled columns hold it"
    text = against_markdown(result)
    assert "4 of 5 sampled columns hold it" in text and "| `shop.t4.ref_id` | 10 | 10 |" in text
    assert "`shop.t0.ref_id`" not in text          # only the exceptions are listed
    rows[1]["orphans"] = 10                        # a second dissenter and it is no longer proposed
    assert against_groups(result)[0]["suggested"] is None
    empty = against_groups({"parent": "p", "names": ["a.b"], "rows": [
        {"target": "a.b", "sampled": 0, "orphans": 0}, {"target": "a.b", "sampled": 0, "orphans": 0},
    ]})
    assert empty[0]["suggested"] is None and empty[0]["value_overlap"] == "no data in the sampled columns"


# ------------------------------------------------------------------------- command


def test_cli_propose_and_write(ledger: Path, capsys):
    assert cli.main(["propose", "--data", str(ledger)]) == 0
    assert "# Undecided id columns · 6 in 5 name(s)" in capsys.readouterr().out

    assert cli.main(["propose", "--data", str(ledger), "--write"]) == 0
    capsys.readouterr()
    path = ledger / "decisions.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Drafted by `schema-impact-map propose`.")
    assert text.count("accept: false") == 5 and "alias_of: shop.customers.customer_id" in text

    # a second draft adds nothing and never touches what is there
    assert cli.main(["propose", "--data", str(ledger), "--write"]) == 0
    assert "0 name(s) added" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == text


def test_cli_propose_needs_a_configured_probe(ledger: Path, capsys):
    assert cli.main(["propose", "--data", str(ledger), "--probe"]) == 1
    assert "no probe configured" in capsys.readouterr().err


def test_cli_propose_with_a_probe(ledger: Path, database: Path, capsys):
    single_database(ledger)
    write_config(ledger, database)
    code = ["propose", "--data", str(ledger), "--probe", "--for", "customer_id,device_id"]
    assert cli.main(code) == 0
    out, err = capsys.readouterr()
    assert "3 in 2 name(s)" in out
    assert "same_name_key, value_overlap 0.95 · all 125 sampled values are keys" in out
    assert "probing shop.customer_id: 4 queries" in err            # 2 columns x 2 candidates


def test_cli_against_a_named_key(ledger: Path, database: Path, capsys):
    single_database(ledger)
    write_config(ledger, database)
    code = ["propose", "--data", str(ledger), "--for", "shop.customer_id", "--parent"]
    assert cli.main(code + ["shop.customer_profiles.id"]) == 0
    assert "## `shop.customer_id` · 0 of 2 sampled columns hold it" in capsys.readouterr().out
    assert cli.main(["propose", "--data", str(ledger), "--parent", "shop.users.id"]) == 1
    assert "--parent goes with --for" in capsys.readouterr().err

    assert cli.main(code + ["shop.customers.customer_id", "--write"]) == 0
    capsys.readouterr()
    text = (ledger / "decisions.yaml").read_text(encoding="utf-8")
    assert "pattern: shop.*.customer_id" in text and "alias_of: shop.customers.customer_id" in text
    assert "accept: false" in text


def test_cli_for_names_a_column_that_does_not_exist(ledger: Path, capsys):
    assert cli.main(["propose", "--data", str(ledger), "--for", "shop.nosuch,device_id"]) == 0
    out, err = capsys.readouterr()
    assert "no column named: shop.nosuch" in err and "1 in 1 name(s)" in out


def test_accepted_draft_entries_decide_the_columns(ledger: Path, capsys):
    cli.main(["propose", "--data", str(ledger), "--write"])
    capsys.readouterr()
    path = ledger / "decisions.yaml"
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))
    for entry in entries:                      # a person accepts what has a key to hold
        if "alias_of" in entry:
            entry["accept"] = True
    path.write_text(yaml.safe_dump(entries, sort_keys=False, allow_unicode=True), encoding="utf-8")
    check = build_from_dir(ledger)["check"]
    assert check["errors"] == []
    # everything that had a suggestion is settled; the guesses stay in the queue
    assert sorted(group["name"] for group in check["unresolved"]) == [
        "creator_id", "device_id", "item_id", "tag_id",
    ]


# --------------------------------------------------------------------------- MCP


def test_mcp_propose_returns_the_queue_without_probing(ledger: Path, monkeypatch):
    pytest.importorskip("mcp")
    from schema_impact_map import mcp as tools

    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: pytest.fail("the MCP tool must not run a command"))
    result = tools.propose(str(ledger))
    assert (result["ok"], result["total"], result["names"]) == (True, 6, 5)
    customer = next(g for g in result["groups"] if g["name"] == "customer_id")
    assert customer["suggested"] == "shop.customers.customer_id"
    assert len(customer["candidates"]) == 3 and len(customer["columns"]) == 2
    assert tools.propose(str(ledger), names="device_id")["names"] == 1
    assert tools.propose(str(ledger / "missing"))["ok"] is False


def test_mcp_check_reports_undecided_columns_by_name(ledger: Path):
    pytest.importorskip("mcp")
    from schema_impact_map import mcp as tools

    result = tools.check(str(ledger))
    assert result["ok"] is False and result["errors"] == []
    names = {group["name"] for group in result["unresolved"]}
    assert {"customer_id", "creator_id"} <= names and "user_id" not in names
