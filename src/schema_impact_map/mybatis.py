"""Read the SQL out of MyBatis mapper XML.

A MyBatis statement is not SQL until runtime: ``<if>``, ``<foreach>``,
``<choose>`` and the rest decide which fragments survive. Static analysis
cannot know which, so every statement is rendered twice — every condition
true, then every condition false — and each rendering is parsed as it
stands. What a rendering touches is united over the renderings that parse;
a statement none of whose renderings parse is reported, never guessed at.

The rules are MyBatis' own. ``<include>`` pulls in a ``<sql>`` fragment of the
same mapper; ``<trim>`` adds its prefix and suffix and strips what its
overrides name, and ``<where>`` and ``<set>`` are trims with fixed rules;
``<foreach>`` is rendered once, whatever it loops over. ``#{x}`` becomes
``?``. ``${x}`` is substituted at runtime and becomes ``__param__``, which is
no table and no column the ledger knows — the statement records that it has
one, so nobody is surprised by a reference that is missing.

Nothing here needs a database or a running application: a mapper file is read
as text and as XML, and that is all it is.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import sqlglot

from .io import DataError

KINDS = ("select", "insert", "update", "delete")
PARAM = "__param__"
# <where> and <set> are <trim> with rules MyBatis fixes
TRIM = {
    "where": {"prefix": "WHERE", "prefixOverrides": "AND |OR "},
    "set": {"prefix": "SET", "suffixOverrides": ","},
}
TRIM_ATTRIBUTES = ("prefix", "suffix", "prefixOverrides", "suffixOverrides")
START = re.compile(r"<(select|insert|update|delete|selectKey)\b([^>]*)>")
ATTRIBUTE = re.compile(r"([\w:.-]+)\s*=\s*[\"']([^\"']*)[\"']")
PLACEHOLDER = re.compile(r"#\{[^}]*\}")
INTERPOLATED = re.compile(r"\$\{([^}]*)\}")
MODES = ("on", "off")


def find_mappers(root: Path) -> list[Path]:
    """Every mapper XML under ``root``: an XML file named or placed as a mapper
    whose root element is ``<mapper>``."""
    if not root.is_dir():
        raise DataError(f"mapper directory not found: {root}")
    found = []
    for path in sorted(root.rglob("*.xml")):
        if "mapper" not in path.name.lower() and "mapper" not in path.parent.name.lower():
            continue
        head = path.read_text(encoding="utf-8", errors="replace")[:4096]
        if re.search(r"<mapper\b", head):
            found.append(path)
    return found


def _squash(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "")


def _override(text: str, spec: str | None, end: bool) -> str:
    """Strip the first of ``spec``'s alternatives that ``text`` starts or ends with."""
    for token in (spec or "").split("|"):
        token = token.strip()
        if not token:
            continue
        if end and text.lower().endswith(token.lower()):
            return text[: len(text) - len(token)]
        if not end and text.lower().startswith(token.lower()):
            return text[len(token):]
    return text


def _trim(node: ET.Element, fragments: dict, mode: str) -> str:
    body = _render(node, fragments, mode).strip()
    spec = dict(TRIM.get(node.tag, {}))
    spec.update({key: value for key, value in node.attrib.items() if key in TRIM_ATTRIBUTES})
    body = _override(body, spec.get("prefixOverrides"), end=False).strip()
    body = _override(body, spec.get("suffixOverrides"), end=True).strip()
    if not body:
        return ""
    return " ".join(part for part in (spec.get("prefix", ""), body, spec.get("suffix", "")) if part)


def _render(node: ET.Element, fragments: dict, mode: str) -> str:
    """The SQL ``node`` stands for when every ``<if>`` is ``mode``."""
    parts = [_squash(node.text)]
    for child in node:
        tag = child.tag
        if tag == "include":
            fragment = fragments.get(child.get("refid"))
            parts.append(_render(fragment, fragments, mode) if fragment is not None else "")
        elif tag == "choose":
            wanted = "when" if mode == "on" else "otherwise"
            branches = [item for item in child if item.tag == wanted][:1]
            parts += [_render(item, fragments, mode) for item in branches]
        elif tag == "if":
            parts.append(_render(child, fragments, mode) if mode == "on" else "")
        elif tag in ("when", "otherwise", "bind", "selectKey"):
            parts.append("")   # chosen by <choose>; a variable; a statement of its own
        elif tag == "trim" or tag in TRIM:
            parts.append(_trim(child, fragments, mode))
        else:
            parts.append(_render(child, fragments, mode))
        parts.append(_squash(child.tail))
    return "".join(parts)


def _renderings(node: ET.Element, fragments: dict) -> tuple[list[str], list[str]]:
    """The distinct SQL texts of one statement and the names it interpolates."""
    texts, names = [], []
    bodies = [(node, mode) for mode in MODES]
    bodies += [(key, mode) for key in node.findall("selectKey") for mode in MODES]
    for body, mode in bodies:
        text = PLACEHOLDER.sub("?", _render(body, fragments, mode))
        names += INTERPOLATED.findall(text)
        text = re.sub(r" {2,}", " ", INTERPOLATED.sub(PARAM, text)).strip().rstrip(";").strip()
        if text and text not in texts:
            texts.append(text)
    return texts, sorted(set(names))


def _marks(text: str) -> list[tuple[str, str, int]]:
    """Tag, id and line of every statement start tag in the order they come."""
    marks = []
    for match in START.finditer(text):
        attributes = dict(ATTRIBUTE.findall(match.group(2)))
        marks.append((match.group(1), attributes.get("id", ""), text.count("\n", 0, match.start()) + 1))
    return marks


def _line(marks: list[tuple[str, str, int]], cursor: int, tag: str, id_: str) -> int:
    """The line of the next ``tag`` with this id; a comment can hold a stray tag."""
    for index in range(cursor, min(cursor + 4, len(marks))):
        mark_tag, mark_id, line = marks[index]
        if mark_tag == tag and (not id_ or mark_id == id_):
            return line
    return marks[cursor][2] if cursor < len(marks) else 0


def read_mappers(root: Path, dialect: str, database: str | None = None) -> tuple[list[dict], list[str]]:
    """Return ``(statements, warnings, files)`` for the mapper XML under ``root``.

    Each statement carries its rendering(s) that parse in ``dialect``, its
    file and line, and — when none parses — why. ``database`` is where the
    mapper is written to live; the ledger uses it for unqualified table names.
    ``files`` are the mappers found, the ones without a statement included.
    """
    try:
        sqlglot.Dialect.get_or_raise(dialect)
    except (sqlglot.errors.SqlglotError, ValueError) as exc:
        raise DataError(f"unknown dialect: {dialect}") from exc
    statements: list[dict] = []
    warnings: list[str] = []
    files = find_mappers(root)
    if not files:
        raise DataError(f"no mapper XML under {root}")
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        shown = path.relative_to(root).as_posix()
        try:
            tree = ET.fromstring(text)
        except ET.ParseError as exc:
            warnings.append(f"{shown}: not well-formed XML, skipped ({exc})")
            continue
        namespace = tree.get("namespace") or path.stem
        fragments = {frag.get("id"): frag for frag in tree.iter("sql") if frag.get("id")}
        marks = _marks(text)
        cursor = 0
        for node in tree.iter():
            if node.tag not in KINDS:
                continue
            name = f"{namespace}.{node.get('id')}"
            line = _line(marks, cursor, node.tag, node.get("id", ""))
            while cursor < len(marks) and marks[cursor][2] <= line:
                cursor += 1
            texts, interpolated = _renderings(node, fragments)
            parsed, failed = [], []
            for sql in texts:
                try:
                    sqlglot.parse(sql, read=dialect)
                except Exception as exc:  # noqa: BLE001 - whatever the parser rejects
                    # the parser colours its message; the ledger keeps it plain and short
                    message = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", str(exc)).split())
                    failed.append(f"{type(exc).__name__}: {message}"[:200])
                else:
                    parsed.append(sql)
            statement = {
                "name": name,
                "kind": node.tag,
                "file": shown,
                "line": line,
                "database": database or "",
                "sql": parsed,
            }
            if interpolated:
                statement["interpolated"] = interpolated
            if failed:
                statement["unparsed"] = failed
            statements.append(statement)
            if not parsed:
                why = failed[0] if failed else "an empty statement"
                warnings.append(f"{shown}:{line}: {name} renders to no parseable SQL: {why}")
    return statements, warnings, [path.relative_to(root).as_posix() for path in files]
