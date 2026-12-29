"""Read a schema out of an Atlas inspection.

`atlas schema inspect --format '{{ json . }}'` prints the schema of any engine
Atlas can connect to — MySQL, PostgreSQL, SQL Server, Oracle, MariaDB, ... — as
one JSON document. Importing that document is how those engines become a ledger
without this tool growing a driver for each of them: Atlas makes the connection,
the document holds names, types, keys and foreign keys, and never a row or a
credential.

Only the document is read. The layout handled here is the one Atlas prints
today: ``{"schemas": [{"name", "tables"}]}``, each table carrying ``columns``,
``indexes``, ``primary_key`` and ``foreign_keys``. Anything else is reported as
an error instead of being guessed at, so the file can be re-exported.
"""

from __future__ import annotations

import json

from .io import DataError

INSPECT_FORMAT = "{{ json . }}"


def _document(text: str, source: str) -> dict:
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DataError(f"invalid json: {source}: {exc}") from exc
    schemas = document.get("schemas") if isinstance(document, dict) else None
    if not isinstance(schemas, list) or not schemas:
        raise DataError(
            f"{source} is not an Atlas schema document: expected a top-level 'schemas' list "
            f"(atlas schema inspect --format '{INSPECT_FORMAT}')"
        )
    return document


def _one_column(parts: list) -> str | None:
    """The single column a key covers, or ``None`` for composite and expression keys."""
    if len(parts) != 1 or not isinstance(parts[0], dict) or set(parts[0]) != {"column"}:
        return None
    return parts[0]["column"]


def _primary_key(table: dict) -> list[str]:
    key = table.get("primary_key") or {}
    return [
        part["column"]
        for part in key.get("parts") or []
        if isinstance(part, dict) and part.get("column")
    ]


def _unique_columns(table: dict) -> set[str]:
    unique: set[str] = set()
    for index in table.get("indexes") or []:
        if index.get("unique"):
            column = _one_column(index.get("parts") or [])
            if column:
                unique.add(column)
    return unique


def _column_names(table: dict) -> set[str]:
    return {raw["name"] for raw in table.get("columns") or []}


def _columns(table: dict) -> list[dict]:
    primary = set(_primary_key(table))
    unique = _unique_columns(table)
    columns = []
    for raw in table.get("columns") or []:
        column = {
            "name": raw["name"],
            "type": raw.get("type") if isinstance(raw.get("type"), str) else "",
            "pk": raw["name"] in primary,
            "unique": raw["name"] in unique,
        }
        comment = raw.get("comment")
        if isinstance(comment, str) and comment.strip():
            column["comment"] = comment
        columns.append(column)
    return columns


def _relation(
    key: dict, table: str, schema: str, database: str, tables: dict[str, dict],
    warnings: list[str],
) -> dict | None:
    """One declared foreign key as a ledger relation.

    ``schema`` is where Atlas found the tables, ``database`` is what the ledger
    calls it; they differ only when the import renamed a single schema.
    """
    columns = key.get("columns") or []
    if len(columns) != 1 or not isinstance(columns[0], str):
        shown = ", ".join(map(str, columns))
        warnings.append(f"{table}: composite foreign key ({shown}) skipped")
        return None
    column = columns[0]
    if column not in _column_names(tables[f"{schema}.{table}"]):
        warnings.append(f"{table}.{column}: foreign key -> unknown column")
        return None

    parent = (key.get("references") or {}).get("table")
    qualified = f"{schema}.{parent}"
    if qualified not in tables:
        warnings.append(f"{table}: foreign key -> unknown table {parent}")
        return None
    parent_columns = (key.get("references") or {}).get("columns") or []
    if not parent_columns:
        parent_columns = _primary_key(tables[qualified])
    if len(parent_columns) != 1:
        warnings.append(f"{table}.{column}: foreign key -> {parent} has no single-column key")
        return None
    parent_column = parent_columns[0]
    if parent_column not in _column_names(tables[qualified]):
        warnings.append(
            f"{table}.{column}: foreign key -> unknown column {parent}.{parent_column}"
        )
        return None

    note_parts = []
    for action in ("update", "delete"):
        rule = key.get(f"on_{action}")
        if isinstance(rule, str) and rule and rule.upper() != "NO ACTION":
            note_parts.append(f"on {action} {rule.lower()}")
    relation = {
        "child": f"{database}.{table}.{column}",
        "parent": f"{database}.{parent}.{parent_column}",
        "method": "ddl_fk",
        "confidence": 1.0,
    }
    if note_parts:
        relation["note"] = ", ".join(note_parts)
    return relation


def read_atlas(
    text: str, name: str | None = None, source: str = "atlas.json"
) -> tuple[dict, list[str]]:
    """Return ``(schema, warnings)`` for an Atlas inspection document.

    Every schema in the document becomes a database, so a database with several
    schemas imports as several databases and the foreign keys between them stay
    relations. ``name`` renames the one database when the document has exactly
    one schema.
    """
    schemas = _document(text, source)["schemas"]
    if name is not None and len(schemas) != 1:
        raise DataError(f"{source} has {len(schemas)} schemas; a name needs exactly one")

    tables: dict[str, dict] = {}
    for schema in schemas:
        schema_name = schema.get("name")
        if not schema_name:
            raise DataError(f"{source}: a schema has no name")
        for table in schema.get("tables") or []:
            tables[f"{schema_name}.{table['name']}"] = table

    warnings: list[str] = []
    relations: list[dict] = []
    databases = []
    for schema in schemas:
        schema_name = schema["name"]
        database = name if name is not None else schema_name
        imported = []
        for table in sorted(schema.get("tables") or [], key=lambda item: item["name"]):
            columns = _columns(table)
            if not columns:
                warnings.append(f"{table['name']}: no columns, skipped")
                continue
            entry = {"name": table["name"], "columns": columns}
            if isinstance(table.get("comment"), str) and table["comment"].strip():
                entry["comment"] = table["comment"]
            imported.append(entry)
            for key in table.get("foreign_keys") or []:
                relation = _relation(
                    key, table["name"], schema_name, database, tables, warnings
                )
                if relation:
                    relations.append(relation)
        views = schema.get("views")
        if isinstance(views, list) and views:
            warnings.append(f"{schema_name}: {len(views)} view(s) skipped")
        databases.append(
            {"name": database, "comment": f"Atlas schema {schema_name}", "tables": imported}
        )

    schema = {"instance": "atlas", "databases": databases, "relations": relations}
    return schema, warnings
