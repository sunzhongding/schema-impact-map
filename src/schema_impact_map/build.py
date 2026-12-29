from __future__ import annotations

import fnmatch
from pathlib import Path

from .io import DataError, load_json, load_yaml
from .sql import parse_mappers, parse_sql_files

CONFIG_FILE = "schema-impact-map.yaml"


def _is_pattern(item: str) -> bool:
    return any(mark in item for mark in "*?[")


def _matches(rule: str, column: dict) -> bool:
    """A rule names a column by its bare name, by its qualified name, or by a glob
    on the qualified name (``*.creator_id``, ``dst_crm.*.customer_id``)."""
    return rule == column["name"] or fnmatch.fnmatchcase(column["qualified"], rule)


def _column_id(qualified: str) -> str:
    return f"column:{qualified}"


def _table_id(qualified: str) -> str:
    return f"table:{qualified}"


def _database_id(name: str) -> str:
    return f"database:{name}"


def _edge_priority(kind: str) -> int:
    return {"fk": 3, "value_overlap": 2, "join": 1}.get(kind, 0)


class Builder:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.config = load_yaml(data_dir / CONFIG_FILE)
        self.schema = load_json(data_dir / self.config.get("schema", "schema.json"))
        self.entities_cfg = load_yaml(data_dir / self.config.get("entities", "entities.yaml"))
        self.rules = load_yaml(data_dir / self.config.get("rules", "rules.yaml"))
        decisions = data_dir / self.config.get("decisions", "decisions.yaml")
        self.decisions: list[dict] = []
        if decisions.exists():
            self.decisions = load_yaml(decisions) or []
            if not isinstance(self.decisions, list):
                raise DataError(f"decisions must be a list, one entry per column name: {decisions}")
        self.dialect = self.config.get("dialect", "mysql")
        self.default_database = self.config.get(
            "default_database",
            self.schema["databases"][0]["name"],
        )
        self.tables: dict[str, dict] = {}
        self.columns: dict[str, dict] = {}
        self.databases: dict[str, dict] = {}
        self.errors: list[str] = []
        self.notes: list[str] = []

    # ---------------------------------------------------------------- load

    def load_schema(self) -> None:
        for database in self.schema.get("databases", []):
            db_name = database["name"]
            self.databases[db_name] = {
                "id": _database_id(db_name),
                "kind": "database",
                "name": db_name,
                "comment": database.get("comment", ""),
            }
            for table in database.get("tables", []):
                qualified = f"{db_name}.{table['name']}"
                columns = []
                for raw in table.get("columns", []):
                    column = {
                        "id": _column_id(f"{qualified}.{raw['name']}"),
                        "kind": "column",
                        "name": raw["name"],
                        "qualified": f"{qualified}.{raw['name']}",
                        "table": qualified,
                        "database": db_name,
                        "type": raw.get("type", ""),
                        "pk": bool(raw.get("pk", False)),
                        "unique": bool(raw.get("unique", False)),
                        "comment": raw.get("comment", ""),
                    }
                    columns.append(column)
                    self.columns[column["qualified"]] = column
                table_entry = {
                    "id": _table_id(qualified),
                    "kind": "table",
                    "name": table["name"],
                    "qualified": qualified,
                    "database": db_name,
                    "comment": table.get("comment", ""),
                    "rows": table.get("rows", 0),
                    "columns": columns,
                }
                self.tables[qualified] = table_entry
                self.databases[db_name].setdefault("tables", []).append(table_entry["id"])

    # ---------------------------------------------------------------- edges

    def _is_key(self, qualified: str) -> bool:
        column = self.columns.get(qualified)
        if not column:
            return False
        # only a single-column PK / single-column UNIQUE key is a parent key;
        # one column of a composite key is not
        table = self.tables.get(column["table"], {})
        if column["pk"] and sum(1 for c in table.get("columns", []) if c["pk"]) == 1:
            return True
        return column["unique"]

    def _orient(self, left: str, right: str) -> tuple[str, str]:
        """Return ``(child, parent)``."""
        left_key, right_key = self._is_key(left), self._is_key(right)
        if right_key and not left_key:
            return left, right
        if left_key and not right_key:
            return right, left
        left_name = left.rsplit(".", 1)[-1]
        right_name = right.rsplit(".", 1)[-1]
        if left_name == "id" and right_name != "id":
            return right, left
        if right_name == "id" and left_name != "id":
            return left, right
        return left, right

    def _add_relation(self, relations: dict, child: str, parent: str, kind: str,
                      confidence: float, method: str, evidence: dict | None) -> None:
        for qualified in (child, parent):
            if qualified not in self.columns:
                self.errors.append(f"relation references unknown column: {qualified}")
                return
        key = (child, parent)
        existing = relations.get(key)
        incoming = {
            "child": child,
            "parent": parent,
            "kind": kind,
            "confidence": confidence,
            "method": method,
            "evidence": evidence,
        }
        if not existing:
            relations[key] = incoming
            return
        # keep the strongest evidence per child->parent and merge the methods
        if _edge_priority(kind) > _edge_priority(existing["kind"]):
            existing.update(incoming)
        elif kind == "fk" and "sql_join" not in existing["method"]:
            existing["method"] = f"{existing['method']}+sql_join"
            existing["confidence"] = 1.0
        elif kind == "join" and existing["kind"] == "fk":
            existing["confidence"] = 1.0
            if "sql_join" not in existing["method"]:
                existing["method"] = f"{existing['method']}+sql_join"
        evidence = existing.get("evidence")
        if evidence and isinstance(evidence, list):
            if incoming["evidence"] and incoming["evidence"] not in evidence:
                evidence.append(incoming["evidence"])
        elif evidence and incoming["evidence"]:
            existing["evidence"] = [evidence, incoming["evidence"]]
        elif incoming["evidence"]:
            existing["evidence"] = incoming["evidence"]

    def build_relations(self, statements: list[dict]) -> list[dict]:
        relations: dict[tuple[str, str], dict] = {}

        for raw in self.schema.get("relations", []):
            self._add_relation(
                relations,
                raw["child"],
                raw["parent"],
                kind="fk" if raw.get("method") == "ddl_fk" else raw.get("kind", "value_overlap"),
                confidence=float(raw.get("confidence", 1.0)),
                method=raw.get("method", "declared"),
                evidence={"file": "schema.json", "snippet": raw.get("note", "")},
            )

        for statement in statements:
            for join in statement.get("joins", []):
                child, parent = self._orient(join["left"], join["right"])
                self._add_relation(
                    relations,
                    child,
                    parent,
                    kind="join",
                    confidence=0.9,
                    method="sql_join",
                    evidence={"file": statement["file"], "snippet": join["snippet"]},
                )

        edges = []
        for relation in relations.values():
            edges.append(
                {
                    "src": _column_id(relation["child"]),
                    "dst": _column_id(relation["parent"]),
                    "kind": relation["kind"],
                    "confidence": relation["confidence"],
                    "method": relation["method"],
                    "evidence": relation["evidence"],
                }
            )
        return edges

    # ---------------------------------------------------------------- entities

    def _entities_config(self) -> dict:
        """``entities.yaml`` plus the decisions people accepted, merged per entity."""
        config = dict(self.entities_cfg.get("entities") or {})
        for entry in self.decisions:
            accepted = entry.get("accept")
            pattern = entry.get("pattern")
            if accepted and "alias_of" not in entry and entry.get("ignore") is None:
                self.errors.append(
                    f"decision {entry.get('name', '?')!r} decides nothing: give it alias_of or ignore"
                )
            if not accepted or "alias_of" not in entry or not pattern:
                continue
            canonical = entry["alias_of"]
            if canonical not in self.columns:
                self.errors.append(
                    f"decision {entry.get('name')}: alias_of names an unknown column: {canonical}"
                )
                continue
            name = next(
                (key for key, spec in config.items() if spec.get("canonical") == canonical), None
            )
            if name is None:
                # a key no entity claimed yet: its table names the new entity
                name = canonical.rsplit(".", 1)[0].rsplit(".", 1)[-1]
                while name in config:
                    name += "_"
                table = canonical.rsplit(".", 1)[0]
                config[name] = {
                    "title": self.tables[table].get("comment") or name,
                    "canonical": canonical,
                    "aliases": [],
                }
            config[name] = {
                **config[name],
                "aliases": [*(config[name].get("aliases") or []), pattern],
            }
        return config

    def _reach(self, entity: str, item: str) -> list[str]:
        """The columns an entity member names: itself, or every column a pattern reaches."""
        if _is_pattern(item):
            reached = sorted(column for column in self.columns if _matches(item, self.columns[column]))
            if not reached:
                self.errors.append(f"entity {entity}: pattern matches no column: {item}")
            return reached
        if item not in self.columns:
            self.errors.append(f"entity {entity} references unknown column: {item}")
            return []
        return [item]

    def build_entities(self) -> tuple[list[dict], list[dict]]:
        entities: list[dict] = []
        edges: list[dict] = []
        for name, spec in self._entities_config().items():
            members: list[dict] = []
            seen: set[tuple[str, str]] = set()
            declared = [
                (spec.get("canonical"), "canonical"),
                *[(item, "alias") for item in spec.get("aliases") or []],
                *[(item, "key") for item in spec.get("alternate_keys") or []],
            ]
            for item, role in declared:
                for column in self._reach(name, item) if item else []:
                    if (column, role) in seen:
                        continue
                    seen.add((column, role))
                    members.append({"column": column, "role": role})
                    for kind, src, dst in (
                        ("same_entity", _column_id(column), f"entity:{name}"),
                        ("represents", f"entity:{name}", _column_id(column)),
                    ):
                        edges.append(
                            {
                                "src": src,
                                "dst": dst,
                                "kind": kind,
                                "confidence": 1.0,
                                "method": "human",
                                "evidence": {"file": "entities.yaml", "snippet": f"{role}: {item}"},
                            }
                        )
            entities.append(
                {
                    "id": f"entity:{name}",
                    "kind": "entity",
                    "name": name,
                    "title": spec.get("title", name),
                    "canonical": spec.get("canonical"),
                    "members": members,
                }
            )
        return entities, edges

    # ---------------------------------------------------------------- check

    def _ignore_rules(self) -> dict[str, str]:
        rules = dict(self.rules.get("ignore_columns") or {})
        for entry in self.decisions:
            if entry.get("accept") and entry.get("ignore") is not None and entry.get("pattern"):
                rules[entry["pattern"]] = str(entry["ignore"])
        return rules

    def check(self, tables: list[dict], entities: list[dict], edges: list[dict]) -> dict:
        errors = list(self.errors)
        warnings: list[str] = list(self.notes)
        members = {
            member["column"]
            for entity in entities
            for member in entity.get("members", [])
        }
        related = set()
        for edge in edges:
            if edge["kind"] in {"fk", "join", "value_overlap"}:
                related.add(edge["src"].split(":", 1)[-1])
                related.add(edge["dst"].split(":", 1)[-1])

        ignored = self._ignore_rules()
        patterns = self.rules.get("relation_patterns") or ["*_id"]
        orphans = []
        for table in tables:
            sole_key = sum(1 for c in table["columns"] if c["pk"]) == 1
            for column in table["columns"]:
                # a table's own primary key is what others reference, not a reference
                if column["pk"] and sole_key:
                    continue
                if not any(
                    column["name"].endswith(pattern.lstrip("*")) if pattern.startswith("*")
                    else column["name"] == pattern
                    for pattern in patterns
                ):
                    continue
                if any(_matches(rule, column) for rule in ignored):
                    continue
                if column["qualified"] in members or column["qualified"] in related:
                    continue
                orphans.append(column["qualified"])

        for rule in ignored:
            if _is_pattern(rule) and not any(_matches(rule, column) for column in self.columns.values()):
                errors.append(f"ignore rule matches no column: {rule}")

        return {
            "ok": not errors and not orphans,
            "errors": errors,
            "warnings": warnings,
            "orphans": orphans,
            "unresolved": _group_by_name(orphans),
        }

    def _mapper_statements(self) -> list[dict]:
        """What the mapper XML ``extract`` read touches, when the ledger has it."""
        path = self.data_dir / self.config.get("mappers", "mappers.json")
        if not path.exists():
            return []
        rendered = load_json(path).get("statements") or []
        statements, unparsed, unknown = parse_mappers(
            rendered, self.dialect, self.tables, self.default_database
        )
        if unparsed:
            self.notes.append(
                f"{len(unparsed)} mapper statement(s) no rendering of which parses here: "
                f"{unparsed[0]}"
            )
        if unknown:
            shown = ", ".join(sorted(unknown)[:5]) + (" ..." if len(unknown) > 5 else "")
            self.notes.append(
                f"{len(unknown)} table name(s) in the mapper XML that the ledger does not have: {shown}"
            )
        return statements

    # ---------------------------------------------------------------- build

    def build(self) -> dict:
        self.load_schema()
        sql_dir = self.data_dir / self.config.get("sql", "sql")
        statements = parse_sql_files(
            sql_dir,
            self.dialect,
            self.tables,
            self.default_database,
        )
        statements += self._mapper_statements()
        relation_edges = self.build_relations(statements)
        entities, entity_edges = self.build_entities()
        edges = relation_edges + entity_edges

        # node list: database / table / column / entity
        tables = sorted(self.tables.values(), key=lambda table: table["qualified"])
        columns = sorted(self.columns.values(), key=lambda column: column["qualified"])
        check = self.check(tables, entities, edges)
        graph = {
            "version": 1,
            "name": self.config.get("name", self.data_dir.name),
            "dialect": self.dialect,
            "instance": self.schema.get("instance", "demo"),
            "databases": sorted(self.databases.values(), key=lambda item: item["name"]),
            "tables": [
                {
                    **table,
                    "columns": sorted(table["columns"], key=lambda c: c["name"]),
                }
                for table in tables
            ],
            "columns": columns,
            "entities": entities,
            "edges": edges,
            "statements": statements,
            "check": check,
            "stats": {
                "databases": len(self.databases),
                "tables": len(tables),
                "columns": len(columns),
                "edges": len(edges),
                "statements": len(statements),
                "entities": len(entities),
            },
        }
        return graph


def build_from_dir(data_dir: Path) -> dict:
    if not data_dir.exists():
        raise DataError(f"data directory not found: {data_dir}")
    return Builder(data_dir).build()


def _group_by_name(orphans: list[str]) -> list[dict]:
    """Unresolved columns by bare name: one line in a queue decides 167 columns."""
    groups: dict[str, dict] = {}
    for qualified in orphans:
        name = qualified.rsplit(".", 1)[-1]
        group = groups.setdefault(name, {"name": name, "count": 0, "databases": []})
        group["count"] += 1
        database = qualified.split(".", 1)[0]
        if database not in group["databases"]:
            group["databases"].append(database)
    return sorted(groups.values(), key=lambda group: (-group["count"], group["name"]))
