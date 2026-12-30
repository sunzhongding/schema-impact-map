"""Read a Java project the way MyBatis-Plus sees it.

An entity says which table it is (``@TableName``) and which column each field
is (``@TableField``; a bare field is its name in snake case). A mapper says
which entity it serves (``BaseMapper<Entity>``) and which datasource it talks
to (``@DS``). A wrapper says which columns a query touches (``Entity::getField``).
And ``@References("db.table.column")`` on a field says which key the field
holds — a foreign key that lives in the code instead of the DDL, so it travels
with a migration to another engine and costs nothing at runtime. The same
reference may be written as a ``@references`` tag in the field's Javadoc.

Java is read as text: comments and string literals are masked and braces are
counted, no class is loaded and nothing is compiled. What cannot be read is
reported with its file and line, never guessed at:

* the logical name in ``@DS`` is not a database. The mapping from datasource
  to database lives in configuration the tool does not read, so the ledger
  supplies it (``datasources``);
* a base class the scanned tree does not hold (a shared ``BaseDO`` from a
  jar) contributes no fields, and the entities extending it are named;
* a field reference is taken from a wrapper only when its class is a known
  entity and the statement holds a wrapper — ``Order::getId`` in a stream is
  not a column.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .io import DataError

# the methods MyBatis-Plus gives a mapper or a service, by what they do
MP_METHODS = {
    "insert": {"insert", "save", "saveBatch"},
    "update": {"updateById", "update", "updateBatchById", "saveOrUpdate", "saveOrUpdateBatch"},
    "delete": {
        "deleteById", "deleteByMap", "delete", "deleteBatchIds", "deleteByIds", "deleteWrapper",
        "removeById", "removeByIds", "removeByMap", "remove",
    },
    "select": {
        "selectById", "selectBatchIds", "selectByIds", "selectByMap", "selectOne", "exists",
        "selectCount", "selectList", "selectMaps", "selectObjs", "selectPage", "selectMapsPage",
        "getById", "getByIds", "getOne", "getMap", "getObj", "list", "listByIds", "listByMap",
        "count", "page",
    },
}
METHOD_KIND = {name: kind for kind, names in MP_METHODS.items() for name in names}
SQL_ANNOTATIONS = {"Select": "select", "Insert": "insert", "Update": "update", "Delete": "delete"}
WRAPPER = re.compile(
    r"(?:Query|Update)Wrapper\s*<|lambdaQuery\s*\(|lambdaUpdate\s*\(|"
    r"\.(?:eq|ne|gt|ge|lt|le|between|notBetween|like|notLike|likeLeft|likeRight|in|notIn|"
    r"inSql|notInSql|isNull|isNotNull|orderByAsc|orderByDesc|groupBy|having|set|apply|last|"
    r"select|exists|notExists)\s*\("
)
UPDATING = re.compile(r"UpdateWrapper\s*<|lambdaUpdate\s*\(|\.(?:set|setSql)\s*\(")
GETTER = re.compile(r"\b([A-Z]\w*)::(?:get|is)([A-Z]\w*)")
CALL = re.compile(r"\b([a-z_]\w*)\.([a-z]\w*)\s*\(")
TYPE = re.compile(
    r"(?<![@\w])(?:(?:public|protected|private|abstract|final|static|strictfp)\s+)*"
    r"(class|interface|enum)\s+(\w+)([^{;]*)\{"
)
ANNOTATION = re.compile(r"@\s*([\w.]+)")
QUOTED = re.compile(r'"((?:\\.|[^"\\\n])*)"')
DECLARATION = re.compile(
    r"^(?:(?:public|protected|private|static|final|transient|volatile|default)\s+)*"
    r"(?P<type>[\w.]+(?:<[^;=]*?>)?(?:\[\])*)\s+(?P<name>\w+)\s*(?:=.*)?$",
    re.S,
)
CONSTANT = re.compile(r'(?<![\w.])([A-Z][A-Z0-9_]{2,})\s*=\s*"([^"]*)"')
DECLARED_AS = "[A-Z][\\w.]*"
LITERALS = re.compile(
    r'"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/',
    re.S,
)


# ------------------------------------------------------------------- text


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)   # a newline stays, so lines still line up


def masked(text: str) -> str:
    """``text`` with comments and literals as blanks: the braces and semicolons
    left are the code's."""
    return LITERALS.sub(lambda m: _blank(m.group(0)), text)


def uncommented(text: str) -> str:
    """``text`` with comments blanked and literals kept: annotations keep their strings."""
    return LITERALS.sub(
        lambda m: _blank(m.group(0)) if m.group(0).startswith(("//", "/*")) else m.group(0), text
    )


def block_end(code: str, start: int) -> int:
    """The ``}`` that closes the ``{`` at ``start``."""
    depth = 0
    for index in range(start, len(code)):
        if code[index] == "{":
            depth += 1
        elif code[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return len(code) - 1


def flattened(code: str, text: str, start: int, end: int) -> str:
    """A type's body with every inner block blanked: what is left is its own
    members, at their own offsets. Braces are read from ``code``, where string
    literals are blanked, so a ``#{x}`` inside a literal is not a block."""
    body = list(text[start:end + 1])
    index = start + 1
    while index < end:
        if code[index] == "{":
            stop = min(block_end(code, index), end)
            for position in range(index, stop + 1):
                if body[position - start] != "\n":
                    body[position - start] = " "
            index = stop + 1
        else:
            index += 1
    return "".join(body)


def members(body: str, start: int) -> list[tuple[int, str]]:
    """``(offset, text)`` of every ``;``-terminated member of a flattened body;
    ``start`` is where the body was cut from, so offsets are into the file."""
    found, offset = [], 1
    for index in range(1, len(body)):
        if body[index] == ";":
            if body[offset:index].strip():
                found.append((start + offset, body[offset:index]))
            offset = index + 1
    return found


def annotations(chunk: str) -> list[tuple[str, str, int, int]]:
    """``(name, arguments, offset, end)`` of the annotations that open ``chunk``."""
    found: list[tuple[str, str, int, int]] = []
    index = 0
    while True:
        stripped = chunk[index:].lstrip()
        index += len(chunk) - index - len(stripped)
        if not stripped.startswith("@"):
            break
        match = ANNOTATION.match(chunk, index)
        if not match:
            break
        cursor = match.end()
        while cursor < len(chunk) and chunk[cursor].isspace():
            cursor += 1
        arguments = ""
        if cursor < len(chunk) and chunk[cursor] == "(":
            depth = 0
            for position in range(cursor, len(chunk)):
                if chunk[position] == "(":
                    depth += 1
                elif chunk[position] == ")":
                    depth -= 1
                    if depth == 0:
                        arguments, cursor = chunk[cursor + 1:position], position + 1
                        break
        found.append((match.group(1).rsplit(".", 1)[-1], arguments, match.start(), cursor))
        index = cursor
    return found


def _remainder(chunk: str) -> str:
    """What is left of a member after the annotations that open it."""
    notes = annotations(chunk)
    return chunk[notes[-1][3]:] if notes else chunk


def field_of(chunk: str) -> dict | None:
    """The field a member declares; ``None`` for a method, a nested type, a
    static constant or anything else."""
    match = DECLARATION.match(_remainder(chunk).strip())
    if not match:
        return None
    return {"name": match.group("name"), "type": match.group("type")}


def method_of(chunk: str) -> str | None:
    """The name of the method a member declares."""
    match = re.search(r"(\w+)\s*\(", _remainder(chunk))
    return match.group(1) if match else None


def literal(arguments: str, key: str | None = None) -> str | None:
    """The string an annotation argument names: ``key = "x"`` when ``key`` is
    given, else the first string in it."""
    if key:
        start = re.search(rf"\b{key}\s*=\s*", arguments)
        if not start:
            return None
        quoted = QUOTED.search(arguments, start.end())
        return quoted.group(1) if quoted else None
    quoted = QUOTED.search(arguments)
    return quoted.group(1) if quoted else None


def name_in(arguments: str, key: str | None = None) -> str | None:
    """A table or column name as an annotation writes it, without the quotes and
    the stray spaces people leave around one."""
    value = literal(arguments, key)
    return value.strip().strip("`").strip() if value is not None else None


def snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _types(code: str) -> list[tuple[str, str, str, int, int, int]]:
    """Every type declaration as ``(kind, name, header, keyword offset, body start,
    body end)``."""
    return [
        (m.group(1), m.group(2), m.group(3), m.start(), m.end() - 1, block_end(code, m.end() - 1))
        for m in TYPE.finditer(code)
    ]


def _class_annotations(plain: str, before: int) -> dict[str, str]:
    """The annotations on the type declared at ``before``: the ``@``s after the
    previous member of the enclosing body."""
    head = plain[:before]
    start = max(head.rfind(";"), head.rfind("{"), head.rfind("}")) + 1
    return {name: arguments for name, arguments, _, _ in annotations(plain[start:before])}


def _line(text: str, offset: int) -> int:
    return text[:offset].count("\n") + 1


# ------------------------------------------------------------------- project


class _Project:
    """The Java under one root, read once."""

    def __init__(self, root: Path):
        if not root.is_dir():
            raise DataError(f"Java directory not found: {root}")
        self.sources: dict[str, str] = {}
        for path in sorted(root.rglob("*.java")):
            if "src/test" in path.as_posix() or "target" in path.parts:
                continue
            self.sources[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8", errors="replace")
        if not self.sources:
            raise DataError(f"no Java source under {root}")
        self.code = {shown: masked(text) for shown, text in self.sources.items()}
        self.plain = {shown: uncommented(text) for shown, text in self.sources.items()}
        self.types = {shown: _types(code) for shown, code in self.code.items()}
        self.type_names = {name for types in self.types.values() for _, name, _, _, _, _ in types}
        self.constants: dict[tuple[str, str], str] = {}
        self.classes: dict[str, dict] = {}      # every class with table fields
        self.mappers: dict[str, dict] = {}
        self.services: dict[str, dict] = {}
        self.warnings: list[str] = []

    # -- what a name means

    def _package(self, shown: str) -> str:
        package = re.search(r"\bpackage\s+([\w.]+)\s*;", self.code[shown])
        return package.group(1) if package else ""

    def class_in(self, shown: str, simple: str) -> dict | None:
        """The class a type name in ``shown`` means: by its import when there is
        one, else by its simple name."""
        imported = re.search(rf"import\s+([\w.]+)\.{simple};", self.sources[shown])
        if imported:
            return next(
                (c for c in self.classes.values()
                 if c["name"] == simple and c["package"] == imported.group(1)),
                None,
            )
        return self.classes.get(simple)

    def _enclosing(self, shown: str, at: int) -> str | None:
        """The innermost type of ``shown`` whose body holds ``at``."""
        best = None
        for _, name, _, _, start, end in self.types[shown]:
            if start < at < end and (best is None or start > best[1]):
                best = (name, start)
        return best[0] if best else None

    def _enclosing_notes(self, shown: str, at: int) -> dict[str, str]:
        name = self._enclosing(shown, at)
        for _, candidate, _, keyword, _, _ in self.types[shown]:
            if candidate == name:
                return _class_annotations(self.plain[shown], keyword)
        return {}

    def datasource(self, arguments: str) -> str | None:
        """The logical datasource a ``@DS`` names: a literal, or a constant of the tree."""
        quoted = literal(arguments)
        if quoted is not None:
            return quoted
        path = arguments.strip()
        if "." in path:
            owner, name = path.rsplit(".", 1)
            return self.constants.get((owner.rsplit(".", 1)[-1], name))
        hits = {value for (_, name), value in self.constants.items() if name == path}
        return hits.pop() if len(hits) == 1 else None

    def mapper_of_receiver(self, shown: str, receiver: str, at: int) -> dict | None:
        """The mapper a receiver in ``shown`` holds: ``baseMapper`` is the mapper
        of the service the call is in; otherwise the type the file declares the
        receiver with, when that names a mapper or a service; otherwise the
        receiver's own name (``clueMapper`` -> ``ClueMapper``)."""
        if receiver == "baseMapper":
            enclosing = self._enclosing(shown, at)
            service = self.services.get(enclosing) if enclosing else None
            return self.mappers.get(service["mapper"]) if service else None
        pattern = rf"\b({DECLARED_AS})(?:<[^;=]{{1,80}}?>)?\s+{re.escape(receiver)}\b"
        for match in re.finditer(pattern, self.plain[shown]):
            simple = match.group(1).rsplit(".", 1)[-1]
            if simple in self.mappers:
                return self.mappers[simple]
            if simple in self.services:
                return self.mappers.get(self.services[simple]["mapper"])
        return self.mappers.get(receiver[0].upper() + receiver[1:])

    # -- the passes

    def read_constants(self) -> None:
        for shown, types in self.types.items():
            for _, name, _, _, start, end in types:
                for _, chunk in members(flattened(self.code[shown], self.plain[shown], start, end), start):
                    for match in CONSTANT.finditer(chunk):
                        self.constants[(name, match.group(1))] = match.group(2)

    def read_classes(self) -> None:
        """Every class that maps columns, and what its own fields map to."""
        for shown, types in self.types.items():
            plain, text = self.plain[shown], self.sources[shown]
            for _, name, header, keyword, start, end in types:
                notes = _class_annotations(plain, keyword)
                own: dict[str, dict] = {}
                references: list[dict] = []
                for offset, chunk in members(flattened(self.code[shown], plain, start, end), start):
                    notes_on_field = annotations(chunk)
                    declared = DECLARATION.match(_remainder(chunk).strip())
                    if not declared:
                        continue
                    field = {"name": declared.group("name"), "type": declared.group("type")}
                    arguments = {key: value for key, value, _, _ in notes_on_field}
                    column = self._column(field, arguments)
                    if column:
                        own[field["name"]] = {"column": column[0], "pk": column[1]}
                    reference = self._reference(field, arguments, text, offset, chunk)
                    if reference:
                        references.append({**field, **reference})
                if "TableName" not in notes and not own and not references:
                    continue
                base = re.search(r"\bextends\s+([\w.]+)", header)
                table = name_in(notes["TableName"], "value") or name_in(notes["TableName"]) if "TableName" in notes else ""
                schema = name_in(notes["TableName"], "schema") if "TableName" in notes else None
                self.classes[name] = {
                    "name": name,
                    "package": self._package(shown),
                    "file": shown,
                    "line": _line(text, keyword),
                    "table": f"{schema}.{table}" if schema else table,
                    "columns": dict(own),
                    "own": own,
                    "references": references,
                    "base": base.group(1).rsplit(".", 1)[-1] if base else "",
                    "missing_base": "",
                }

    def _column(self, field: dict, arguments: dict[str, str]) -> tuple[str, bool] | None:
        """``(column, is primary key)`` for a field, or ``None`` when it is no column."""
        if field["name"] == "serialVersionUID" or field["type"].endswith("[]"):
            return None
        table_id = arguments.get("TableId")
        if table_id is not None:
            return name_in(table_id, "value") or name_in(table_id) or snake(field["name"]), True
        table_field = arguments.get("TableField")
        if table_field is not None:
            if re.search(r"\bexist\s*=\s*(?:false|Boolean\.FALSE)", table_field):
                return None
            return name_in(table_field, "value") or name_in(table_field) or snake(field["name"]), False
        return snake(field["name"]), False

    def _reference(
        self, field: dict, arguments: dict[str, str], text: str, offset: int, chunk: str,
    ) -> dict | None:
        """The ``@References`` on a field, from the annotation or from a
        ``@references`` tag in its Javadoc: ``(target, snippet, line)``."""
        for name, value in arguments.items():
            if name == self.reference:
                target = literal(value, "value") or literal(value)
                if target:
                    at = next(start for key, _, start, _ in annotations(chunk) if key == name)
                    return {"target": target, "snippet": f'@{name}("{target}")', "line": _line(text, offset + at)}
        # the member opens with its Javadoc: everything before the first annotation
        javadoc = self.plain_of(text, offset, chunk)
        first = uncommented(javadoc).find("@")
        javadoc = javadoc if first < 0 else javadoc[:first]
        match = re.search(rf"@{self.reference.lower()}\s+([\w.]+)", javadoc)
        if match:
            return {
                "target": match.group(1), "snippet": f"@{self.reference.lower()} {match.group(1)}",
                "line": _line(text, offset + match.start()),
            }
        return None

    def plain_of(self, text: str, offset: int, chunk: str) -> str:
        """The original text of a member read from a ``plain`` body: the Javadoc
        is still there."""
        return text[offset:offset + len(chunk)]

    def resolve_inheritance(self) -> None:
        """Give every class the columns of the classes it extends; a base the tree
        does not hold is named on the classes that extend it."""
        for entity in self.classes.values():
            seen, current, inherited, missing = {entity["name"]}, entity, {}, ""
            while current["base"] and current["base"] != "Object":
                parent = self.class_in(current["file"], current["base"]) or self.classes.get(current["base"])
                if parent is None:
                    # a base under the root that maps no columns has nothing to give
                    if current["base"] not in self.type_names:
                        missing = current["base"]
                    break
                if parent["name"] in seen:
                    break
                seen.add(parent["name"])
                inherited = {**parent["columns"], **inherited}
                current = parent
            entity["columns"] = {**inherited, **entity["own"]}
            entity["missing_base"] = missing
        for entity in self.classes.values():
            if entity["missing_base"] and entity["table"]:
                self.warnings.append(
                    f"{entity['file']}:{entity['line']}: {entity['name']} extends {entity['missing_base']}, "
                    f"which is not under the root; the fields it adds are not read"
                )

    def read_mappers(self) -> None:
        for shown, types in self.types.items():
            code = self.code[shown]
            for _, name, header, keyword, _, _ in types:
                base = re.search(r"\bextends\s+BaseMapper\s*<\s*([\w.]+)", header)
                service = re.search(r"\bextends\s+ServiceImpl\s*<\s*([\w.]+)\s*,\s*([\w.]+)", header)
                if service:
                    self.services[name] = {"mapper": service.group(1).rsplit(".", 1)[-1]}
                elif base:
                    notes = _class_annotations(self.plain[shown], keyword)
                    self.mappers[name] = {
                        "name": name, "package": self._package(shown), "file": shown,
                        "line": _line(code, keyword),
                        "entity": base.group(1).rsplit(".", 1)[-1],
                        "datasource": self.datasource(notes["DS"]) if "DS" in notes else None,
                    }
        for mapper in self.mappers.values():
            mapper["_entity"] = self.class_in(mapper["file"], mapper["entity"]) or self.classes.get(mapper["entity"])
            if mapper["_entity"] is not None and not mapper["_entity"]["table"]:
                mapper["_entity"] = None

    # -- statements

    def read_statements(self) -> list[dict]:
        statements: list[dict] = []
        for shown, code in self.code.items():
            text = self.sources[shown]
            offset = 0
            for index in range(len(code)):
                if code[index] == ";":
                    self._wrapper_references(shown, text, offset, code[offset:index], statements)
                    offset = index + 1
            for match in CALL.finditer(code):
                self._call(shown, text, match, statements)
        for shown, types in self.types.items():
            plain, text = self.plain[shown], self.sources[shown]
            for _, name, _, _, start, end in types:
                mapper = self.mappers.get(name)
                if not mapper or mapper["file"] != shown:
                    continue
                for offset, chunk in members(flattened(self.code[shown], plain, start, end), start):
                    for key, arguments, at, _ in annotations(chunk):
                        if key not in SQL_ANNOTATIONS:
                            continue
                        statements.append({
                            "name": f"{mapper['package']}.{name}.{method_of(chunk)}",
                            "kind": SQL_ANNOTATIONS[key],
                            "file": shown, "line": _line(text, offset + at),
                            "datasource": mapper["datasource"],
                            "sql": _script("".join(QUOTED.findall(arguments))),
                        })
        return statements

    def _wrapper_references(self, shown: str, text: str, offset: int, chunk: str, out: list[dict]) -> None:
        if not WRAPPER.search(chunk):
            return
        kind = "update" if UPDATING.search(chunk) else "select"
        notes = self._enclosing_notes(shown, offset)
        for match in GETTER.finditer(chunk):
            entity = self.class_in(shown, match.group(1)) or self.classes.get(match.group(1))
            if not entity or not entity["table"]:
                continue
            column = self._getter_column(entity, match.group(2))
            if column is None:
                continue
            out.append({
                "name": f"{entity['name']}.{match.group(2)[0].lower() + match.group(2)[1:]}",
                "kind": kind,
                "file": shown, "line": _line(text, offset + match.start()),
                "datasource": self.datasource(notes["DS"]) if "DS" in notes else None,
                "tables": [entity["table"]],
                "columns": [[entity["table"], column]],
                "written": [entity["table"]] if kind == "update" else [],
            })

    def _getter_column(self, entity: dict, member: str) -> str | None:
        """The column ``getMember`` / ``isMember`` reads: the field ``member``,
        or for ``is`` a field that carries the ``is``."""
        field = member[0].lower() + member[1:]
        if field in entity["columns"]:
            return entity["columns"][field]["column"]
        if "is" + member in entity["columns"]:
            return entity["columns"]["is" + member]["column"]
        return None

    def _call(self, shown: str, text: str, match: re.Match, out: list[dict]) -> None:
        kind = METHOD_KIND.get(match.group(2))
        if not kind:
            return
        mapper = self.mapper_of_receiver(shown, match.group(1), match.start())
        entity = mapper.get("_entity") if mapper else None
        if not entity:
            return
        table = entity["table"]
        if kind == "delete":
            columns = [[table, c["column"]] for c in entity["columns"].values() if c["pk"]]
        else:
            columns = [[table, c["column"]] for c in entity["columns"].values()]
        out.append({
            "name": f"{mapper['name']}.{match.group(2)}",
            "kind": kind,
            "file": shown, "line": _line(text, match.start()),
            "datasource": mapper["datasource"] or self._enclosing_datasource(shown, match.start()),
            "tables": [table], "columns": columns,
            "written": [table] if kind != "select" else [],
        })

    def _enclosing_datasource(self, shown: str, at: int) -> str | None:
        notes = self._enclosing_notes(shown, at)
        return self.datasource(notes["DS"]) if "DS" in notes else None

    # -- relations

    def read_relations(self) -> list[dict]:
        relations: list[dict] = []
        for entity in self.classes.values():
            for reference in entity["references"]:
                if not entity["table"]:
                    self.warnings.append(
                        f"{entity['file']}:{reference['line']}: {entity['name']}.{reference['name']} has "
                        f"@{self.reference} but {entity['name']} maps no table (@TableName)"
                    )
                    continue
                column = entity["own"].get(reference["name"])
                if column is None:
                    self.warnings.append(
                        f"{entity['file']}:{reference['line']}: {entity['name']}.{reference['name']} has "
                        f"@{self.reference} but is no column"
                    )
                    continue
                relations.append({
                    "child": f"{entity['table']}.{column['column']}",
                    "parent": reference["target"],
                    "file": entity["file"],
                    "line": reference["line"],
                    "snippet": reference["snippet"],
                })
        return relations


def _unescape(literal: str) -> str:
    """A Java string literal as the compiler sees it."""
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), literal)


def _script(sql: str) -> list[str]:
    """A rendering of annotation SQL; ``<script>`` goes through the MyBatis rules."""
    from .mybatis import INTERPOLATED, PARAM, PLACEHOLDER, _renderings

    text = " ".join(_unescape(sql).split())
    if not text:
        return []
    if not text.startswith("<script"):
        return [INTERPOLATED.sub(PARAM, PLACEHOLDER.sub("?", text))]
    try:
        node = ET.fromstring(text)
    except ET.ParseError:
        return []
    renderings, _ = _renderings(node, {})
    return renderings


def read_java(
    root: Path, *, reference: str = "References", datasources: dict[str, str] | None = None,
) -> dict:
    """The entities, the references and the statements of the Java under ``root``.

    ``datasources`` maps the logical name in ``@DS`` to the database the ledger
    knows; a name with none is reported, since its tables then resolve by name
    alone. Every entity, relation and statement carries its file and line.
    """
    project = _Project(root)
    project.reference = reference
    project.read_constants()
    project.read_classes()
    project.resolve_inheritance()
    project.read_mappers()
    statements = project.read_statements()
    relations = project.read_relations()
    datasources = datasources or {}
    used = sorted({s["datasource"] for s in statements if s.get("datasource")})
    for name in used:
        if name not in datasources:
            project.warnings.append(
                f'@DS("{name}") names no database in the ledger; its tables resolve by name alone: '
                f"`extract --datasource {name}=<database>`"
            )
    entities = [
        {key: value for key, value in entity.items() if key in
         ("name", "package", "file", "line", "table", "columns", "missing_base")}
        for entity in project.classes.values() if entity["table"]
    ]
    return {
        "entities": sorted(entities, key=lambda e: (e["file"], e["line"])),
        "relations": relations,
        "statements": statements,
        "warnings": project.warnings,
        "datasources": used,
        "files": len(project.sources),
    }
