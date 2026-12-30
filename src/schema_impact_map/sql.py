from __future__ import annotations

import re
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import build_scope

from .io import DataError


def _table_key(table: exp.Table) -> str:
    parts = [part for part in (table.catalog, table.db, table.name) if part]
    return ".".join(str(part) for part in parts)


class Resolver:
    """Names as SQL writes them, turned into names as the ledger does."""

    def __init__(self, tables: dict[str, dict], default_database: str):
        self.tables = tables
        self.default_database = default_database
        self.by_name: dict[str, list[str]] = {}
        for qualified in tables:
            self.by_name.setdefault(qualified.rsplit(".", 1)[-1], []).append(qualified)

    def resolve_table(self, table: exp.Table, database: str | None = None) -> str | None:
        """``database`` is where the statement is written to live: a bare name
        that exists in several databases is taken from there first."""
        explicit = _table_key(table)
        if explicit in self.tables:
            return explicit
        if table.db:
            candidate = f"{table.db}.{table.name}"
            if candidate in self.tables:
                return candidate
        hits = self.by_name.get(str(table.name), [])
        if len(hits) == 1:
            return hits[0]
        for owner in (database, self.default_database):
            candidate = f"{owner}.{table.name}" if owner else ""
            if candidate in self.tables:
                return candidate
        return None

    def resolve_name(self, name: str, database: str | None = None) -> str | None:
        """A table as code names it — ``db.table``, ``schema.table`` or bare — as
        the ledger does, or ``None`` when the ledger has no such table."""
        parts = name.split(".")
        if len(parts) == 2 and name in self.tables:
            return name
        hits = self.by_name.get(parts[-1], [])
        if len(hits) == 1:
            return hits[0]
        for owner in (database, self.default_database):
            candidate = f"{owner}.{parts[-1]}" if owner else ""
            if candidate in self.tables:
                return candidate
        return None

    def resolve_column(self, column: exp.Column, aliases: dict[str, str],
                       sole_table: str | None) -> tuple[str, str] | None:
        if not isinstance(column.this, exp.Identifier):
            return None
        name = column.name
        qualifier = (column.table or "").lower()
        table = aliases.get(qualifier) if qualifier else sole_table
        if not table:
            return None
        if name == "*":
            return None
        if not any(c["name"] == name for c in self.tables[table]["columns"]):
            return None
        return table, name


def extract_tree(tree: exp.Expression, resolver: Resolver, database: str | None = None) -> dict:
    """What one parsed statement touches: tables, columns, joins, what it writes,
    and the table names the ledger does not have."""
    aliases: dict[str, str] = {}
    used_tables: set[str] = set()
    unknown: set[str] = set()
    # a CTE is read like a table but is not one
    locals_ = {cte.alias for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        resolved = resolver.resolve_table(table, database)
        if not resolved:
            name = _table_key(table)
            if name and name not in locals_ and not name.startswith("__"):
                unknown.add(name)
            continue
        used_tables.add(resolved)
        alias = (table.alias or table.name).lower()
        aliases[alias] = resolved
        aliases.setdefault(str(table.name).lower(), resolved)
    sole = next(iter(used_tables)) if len(used_tables) == 1 else None

    # a bare column belongs to the tables of its own SELECT, not to every table
    # of the statement: each scope settles its own columns, and what no scope
    # covers — the SET of an UPDATE, the WHERE of a DELETE — uses the whole
    # the table an INSERT, UPDATE or DELETE writes; INSERT INTO t (a, b) wraps it,
    # and DELETE o FROM orders o names the alias
    target = tree.this
    if isinstance(target, exp.Schema):
        target = target.this
    if isinstance(target, exp.Alias):
        target = target.this
    written: set[str] = set()
    if isinstance(tree, (exp.Insert, exp.Update, exp.Delete)) and isinstance(target, exp.Table):
        resolved = resolver.resolve_table(target, database) or aliases.get(target.name.lower())
        if resolved:
            written.add(resolved)

    columns: set[str] = set()
    seen: set[int] = set()
    try:
        root_scope = build_scope(tree)
        scopes = list(root_scope.traverse()) if root_scope is not None else []
    except Exception:  # noqa: BLE001 - a statement the scoper does not handle
        scopes = []
    for scope in scopes:
        here = {aliases[key] for key in scope.sources if key in aliases}
        own = next(iter(here)) if len(here) == 1 else None
        for column in scope.columns:
            seen.add(id(column))
            resolved = resolver.resolve_column(column, aliases, own)
            if resolved:
                columns.add(f"{resolved[0]}.{resolved[1]}")
    # outside every SELECT the bare columns are the target's: the WHERE of a DELETE
    outside = next(iter(written)) if written else sole
    for column in tree.find_all(exp.Column):
        if id(column) in seen:
            continue
        resolved = resolver.resolve_column(column, aliases, sole or outside)
        if resolved:
            columns.add(f"{resolved[0]}.{resolved[1]}")

    join_pairs: list[dict] = []
    conditions = []
    for join in tree.find_all(exp.Join):
        if join.args.get("on") is not None:
            conditions.append(join.args["on"])
    where = tree.args.get("where")
    if where is not None:
        conditions.append(where.this)
    for condition in conditions:
        for eq in condition.find_all(exp.EQ):
            left, right = eq.left, eq.right
            if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                continue
            lres = resolver.resolve_column(left, aliases, sole)
            rres = resolver.resolve_column(right, aliases, sole)
            if not lres or not rres or lres == rres:
                continue
            join_pairs.append(
                {
                    "left": f"{lres[0]}.{lres[1]}",
                    "right": f"{rres[0]}.{rres[1]}",
                    "snippet": f"{left.sql()} = {right.sql()}",
                }
            )

    # the columns an INSERT names are identifiers, not column nodes
    if isinstance(tree.this, exp.Schema) and written:
        table = next(iter(written))
        known = {column["name"] for column in resolver.tables[table]["columns"]}
        columns.update(
            f"{table}.{identifier.name}"
            for identifier in tree.this.expressions
            if isinstance(identifier, exp.Identifier) and identifier.name in known
        )
    return {
        "columns": columns, "joins": join_pairs, "tables": used_tables,
        "written": written, "unknown": unknown,
    }


def parse_sql_files(sql_dir: Path, dialect: str, tables: dict[str, dict],
                    default_database: str) -> list[dict]:
    if not sql_dir.exists():
        return []
    resolver = Resolver(tables, default_database)
    statements: list[dict] = []

    for path in sorted(sql_dir.rglob("*.sql")):
        raw = path.read_text(encoding="utf-8")
        name = None
        match = re.search(r"^\s*--\s*name:\s*(\S+)", raw, re.MULTILINE)
        if match:
            name = match.group(1)
        name = name or path.stem

        try:
            trees = sqlglot.parse(raw, read=dialect)
        except Exception as exc:  # noqa: BLE001 - report parse failures to the user
            raise DataError(f"cannot parse {path}: {exc}") from exc

        for index, tree in enumerate(trees):
            if tree is None:
                continue
            found = extract_tree(tree, resolver)
            statements.append(
                {
                    "id": f"sql:{name}:{index}",
                    "name": name,
                    "file": f"{sql_dir.name}/{path.relative_to(sql_dir)}",
                    "database": default_database,
                    "columns": sorted(found["columns"]),
                    "joins": found["joins"],
                }
            )
    return statements


def parse_code(
    rendered: list[dict], dialect: str, tables: dict[str, dict], default_database: str,
    datasources: dict[str, str] | None = None, source: str = "mapper",
) -> tuple[list[dict], list[str], set[str], set[str]]:
    """Statements of code as the graph sees them.

    A mapper statement carries renderings; each is parsed on its own and what
    they touch is united. A Java statement carries the tables and columns its
    reader already named, and only the ledger's spelling of them is settled
    here — ``datasources`` maps the logical name in ``@DS`` to a database.

    Returns the statements; those no rendering of which parses in this dialect
    (kept, with nothing to show, and named); the table names the ledger does
    not have; and the columns code maps that the ledger does not have.
    """
    resolver = Resolver(tables, default_database)
    datasources = datasources or {}
    statements: list[dict] = []
    unparsed: list[str] = []
    unknown: set[str] = set()
    unknown_columns: set[str] = set()
    for item in rendered:
        logical = item.get("datasource") or ""
        database = datasources.get(logical) if logical else (item.get("database") or None)
        found = {"columns": set(), "joins": [], "tables": set(), "written": set()}
        parsed_any = "sql" not in item
        for sql in item.get("sql") or []:
            try:
                trees = sqlglot.parse(sql, read=dialect)
            except Exception:  # noqa: BLE001 - a rendering the ledger's dialect cannot read
                continue
            for tree in trees:
                if tree is None:
                    continue
                one = extract_tree(tree, resolver, database)
                parsed_any = True
                found["columns"] |= one["columns"]
                found["joins"] += one["joins"]
                found["tables"] |= one["tables"]
                found["written"] |= one["written"]
                unknown |= one["unknown"]
        for table in item.get("tables") or []:
            resolved = resolver.resolve_name(table, database)
            if not resolved:
                unknown.add(table)
                continue
            found["tables"].add(resolved)
            if table in item.get("written") or []:
                found["written"].add(resolved)
            for named, column in item.get("columns") or []:
                if resolver.resolve_name(named, database) != resolved:
                    continue
                if any(c["name"] == column for c in resolver.tables[resolved]["columns"]):
                    found["columns"].add(f"{resolved}.{column}")
                else:
                    unknown_columns.add(f"{resolved}.{column}")
        if not parsed_any:
            unparsed.append(f"{item['file']}:{item['line']} {item['name']}")
        statements.append(
            {
                "id": f"{source}:{item['name']}:{item['file']}:{item['line']}",
                "name": item["name"],
                "kind": item.get("kind", ""),
                "file": f"{item['file']}:{item['line']}",
                "line": item["line"],
                "database": database or default_database,
                "columns": sorted(found["columns"]),
                "joins": found["joins"],
                "tables": sorted(found["tables"]),
                "written": sorted(found["written"]),
            }
        )
    return statements, unparsed, unknown, unknown_columns
