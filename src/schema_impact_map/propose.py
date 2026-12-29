"""Draft the decisions a schema without foreign keys needs, one per column name.

A ledger imported from an old database usually declares no foreign key at all:
the first real one this ran on has 932 ``*_id`` columns and not one declared
foreign key; after the import 913 of them wait in 154 names. Deciding them one
column at a time is work nobody finishes, but the names repeat — one
``creator_id`` decision settles 167 columns in one database — so the queue is
grouped by name, inside one database at a time: where each service owns a
database, ``user_id`` in one database rarely means what it means in the next.

A column a join in ``sql/`` touches is already an edge of the graph, so it
never comes here. For what is left this module looks for the key it might hold:

* ``same_name_key`` — a key somewhere is called exactly like the column (0.7)
* ``naming`` — the column name and a table name share a word (0.5)
* ``audit`` — an audit-style column and a table that looks like an account
  table (0.3): a guess worth probing, never a decision

and, when a probe is configured and asked for, lets the data choose between
candidates. Nothing here edits the ledger or decides anything: ``propose``
prints the queue and can draft ``decisions.yaml`` with every entry left at
``accept: false``.
"""

from __future__ import annotations

import re
from collections import Counter

import yaml

from .io import DataError
from .probe import Probe, verdict

AUDIT_WORDS = {
    "creator", "created", "modifier", "modified", "updater", "updated",
    "operator", "handler", "owner", "deleter", "editor",
}
ACCOUNT_WORDS = {"user", "account", "admin", "agent", "member", "staff", "employee"}
RULES = {"same_name_key": 0.7, "naming": 0.5, "audit": 0.3}
INTEGERS = {"bigint", "int", "integer", "smallint", "mediumint", "tinyint", "serial", "bigserial"}
SUGGEST_AT = 0.7
FAR_ABOVE = 0.05
DETAILS = {
    "same_name_key": "a key with the same name",
    "naming": "a table named like the column",
    "audit": "an audit column; a table that looks like an account table",
}


def _words(name: str) -> set[str]:
    words = set()
    for word in re.split(r"[^a-z0-9]+", name.lower()):
        if len(word) <= 1:
            continue
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("es") and len(word) > 4:
            word = word[:-2]
        elif word.endswith("s") and len(word) > 3:
            word = word[:-1]
        words.add(word)
    return words


def _name_alike(stem: str, table: str) -> bool:
    left, right = _words(stem), _words(table)
    return bool(left and right and left & right and (left <= right or right <= left))


def _key_column(table: dict) -> str | None:
    """The one column a row of ``table`` is known by, if there is exactly one."""
    primary = [column["name"] for column in table["columns"] if column["pk"]]
    if len(primary) == 1:
        return primary[0]
    unique = [column["name"] for column in table["columns"] if column["unique"]]
    return unique[0] if len(unique) == 1 else None


def _base_type(type_text: str) -> str:
    text = re.sub(r"\(.*?\)", "", type_text or "").lower()
    text = re.sub(r"\b(unsigned|signed|zerofill)\b", "", text).strip()
    return text or "unknown"


def _compatible(child: str, parent: str) -> bool:
    child, parent = _base_type(child), _base_type(parent)
    return child == parent or (child in INTEGERS and parent in INTEGERS)


def _parts(qualified: str) -> tuple[str, str, str]:
    database, table, column = qualified.split(".", 2)
    return database, table, column


def _wanted(names: set[str], column: dict) -> bool:
    """``--for`` takes a column name in every database, or ``database.name`` for one."""
    return column["name"] in names or f'{column["database"]}.{column["name"]}' in names


def _pattern(database: str, name: str) -> str:
    return f"{database}.*.{name}" if database else f"*.{name}"


def pending(groups: list[dict], existing: set[str]) -> list[dict]:
    """The groups whose pattern is not in ``decisions.yaml`` yet."""
    return [group for group in groups if _pattern(group["database"], group["name"]) not in existing]


class Proposer:
    """Candidates for one undecided column, strongest first."""

    def __init__(self, graph: dict):
        self.columns = {column["qualified"]: column for column in graph["columns"]}
        self.keys = {
            table["qualified"]: _key_column(table)
            for table in graph["tables"]
            if _key_column(table)
        }

    def candidates(self, column: dict) -> list[dict]:
        stem = column["name"][: -len("_id")] if column["name"].endswith("_id") else column["name"]
        database = column["database"]
        found: dict[str, dict] = {}

        def add(parent: str, rule: str, confidence: float, detail: str) -> None:
            found.setdefault(
                parent, {"parent": parent, "rule": rule, "confidence": confidence, "detail": detail}
            )

        for table, key in self.keys.items():
            parent = f"{table}.{key}"
            if parent == column["qualified"] or parent not in self.columns:
                continue
            if not _compatible(column["type"], self.columns[parent]["type"]):
                continue
            same_database = table.split(".", 1)[0] == database
            other = "" if same_database else " in another database"
            name = table.rsplit(".", 1)[-1]
            if key == column["name"]:
                add(parent, "same_name_key", RULES["same_name_key"] - (0 if same_database else 0.1),
                    DETAILS["same_name_key"] + other)
            elif _name_alike(stem, name):
                add(parent, "naming", RULES["naming"] - (0 if same_database else 0.1),
                    DETAILS["naming"] + other)
            elif _words(stem) & AUDIT_WORDS and _words(name) & ACCOUNT_WORDS and len(_words(name)) <= 2:
                add(parent, "audit", RULES["audit"], DETAILS["audit"])

        return sorted(found.values(), key=lambda item: (-item["confidence"], item["parent"]))


def _rank(candidates: list[dict]) -> list[dict]:
    return sorted(candidates, key=lambda item: (-item["confidence"], -item["columns"], item["parent"]))


def _found(match: dict) -> float:
    """The share of a candidate's sampled values that were keys."""
    overlap = match["value_overlap"]
    return 1 - overlap["orphans"] / overlap["sampled"] if overlap["sampled"] else 0.0


def _probe_group(
    probe: Probe, proposer: Proposer, group: dict, found: list[dict],
    rows: dict, candidates: int, columns: int,
) -> dict:
    """Sample the columns of one group against their candidates.

    The columns of the larger tables go first: an empty table proves nothing.
    """
    ordered = sorted(
        group["columns"],
        key=lambda column: -rows.get((column["database"], column["table"]), -1),
    )
    sampled_tables = ordered[:columns]
    asked = empty = 0
    for column in sampled_tables:
        child = _parts(column["qualified"])
        for candidate in proposer.candidates(column)[:candidates]:
            match = next((item for item in found if item["parent"] == candidate["parent"]), None)
            if match is None:
                continue
            overlap = probe.overlap(child, _parts(candidate["parent"]))
            asked += 1
            empty += overlap["sampled"] == 0
            total = match.setdefault("value_overlap", {"sampled": 0, "orphans": 0, "probed": 0})
            total["sampled"] += overlap["sampled"]
            total["orphans"] += overlap["orphans"]
            total["probed"] += 1

    probed = [match for match in found if match.get("value_overlap", {}).get("sampled")]
    for match in probed:
        overlap = match["value_overlap"]
        confidence, note = verdict(overlap["sampled"], overlap["orphans"])
        overlap["verdict"] = note
        if confidence >= SUGGEST_AT:
            match["confidence"] = max(match["confidence"], confidence)
        elif confidence > 0:
            match["confidence"] = min(match["confidence"], confidence)
        if "value_overlap" not in match["rules"]:
            match["rules"].append("value_overlap")
    if len(probed) >= 2:
        # dirty data kept the best below a suggestion while the others found nothing:
        # it is still the only candidate worth a person's look
        best, *rest = sorted(probed, key=_found, reverse=True)
        if best["confidence"] < SUGGEST_AT and _found(best) >= 0.5 and max(map(_found, rest)) <= FAR_ABOVE:
            best["confidence"] = SUGGEST_AT
            best["value_overlap"]["verdict"] += f"; by far the best of the {len(probed)} probed"
    return {"asked": asked, "empty": empty, "tables": len(sampled_tables)}


def propose(
    graph: dict, *, names: set[str] | None = None, candidates: int = 5,
    probe: Probe | None = None, probe_columns: int = 3, on_group=None,
) -> dict:
    """The undecided columns of ``graph`` by database and name, with ranked candidates."""
    columns = {column["qualified"]: column for column in graph["columns"]}
    proposer = Proposer(graph)
    tables = {(table["database"], table["name"]) for table in graph["tables"]}
    rows = probe.row_counts(tables) if probe else {}

    groups: dict[tuple[str, str], dict] = {}
    for qualified in graph["check"]["orphans"]:
        column = columns[qualified]
        if names and not _wanted(names, column):
            continue
        key = (column["database"], column["name"])
        group = groups.setdefault(key, {"columns": [], "candidates": {}, "comments": Counter()})
        group["columns"].append(column)
        if column.get("comment"):
            group["comments"][column["comment"]] += 1
        for candidate in proposer.candidates(column)[:candidates]:
            match = group["candidates"].setdefault(candidate["parent"], {
                "parent": candidate["parent"], "rules": [], "confidence": 0.0, "columns": 0,
            })
            if candidate["rule"] not in match["rules"]:
                match["rules"].append(candidate["rule"])
            match["confidence"] = max(match["confidence"], candidate["confidence"])
            match["columns"] += 1

    queue = []
    for (database, name), group in sorted(
        groups.items(), key=lambda item: (-len(item[1]["columns"]), item[0])
    ):
        found = _rank(list(group["candidates"].values()))
        note = ""
        if probe and found:
            outcome = _probe_group(probe, proposer, group, found, rows, candidates, probe_columns)
            if on_group:
                on_group(f"{database}.{name}", outcome["asked"])
            found = _rank(found)
            if outcome["asked"] and outcome["empty"] == outcome["asked"]:
                note = f"no rows in the {outcome['tables']} sampled table(s)"
        best = found[0] if found else None
        suggested = None
        if best and best["confidence"] >= SUGGEST_AT and not (
            len(found) > 1 and found[1]["confidence"] == best["confidence"]
        ):
            suggested = best["parent"]
        queue.append({
            "database": database,
            "name": name,
            "count": len(group["columns"]),
            "comment": group["comments"].most_common(1)[0][0] if group["comments"] else "",
            "columns": [column["qualified"] for column in group["columns"]],
            "candidates": found,
            "suggested": suggested,
            "note": note,
        })

    return {
        "ledger": graph["name"],
        "dialect": graph.get("dialect", ""),
        "total": sum(group["count"] for group in queue),
        "names": len(queue),
        "probed": probe is not None,
        "groups": queue,
    }


def against(graph: dict, names: set[str] | None, parent: str, probe: Probe) -> dict:
    """Sample every undecided column of ``names`` against a key a person named.

    Each row carries the ``database.name`` it belongs to, so one draft serves
    the whole result.
    """
    columns = {column["qualified"]: column for column in graph["columns"]}
    if parent not in columns:
        raise DataError(f"unknown column: {parent}")
    picked: list[str] = []
    rows = []
    for qualified in graph["check"]["orphans"]:
        column = columns[qualified]
        if names and not _wanted(names, column):
            continue
        target = f'{column["database"]}.{column["name"]}'
        if target not in picked:
            picked.append(target)
        overlap = probe.overlap(_parts(qualified), _parts(parent))
        confidence, note = verdict(overlap["sampled"], overlap["orphans"])
        rows.append({"column": qualified, "target": target, **overlap, "verdict": note})
    return {"parent": parent, "names": sorted(picked), "rows": rows}


def _holds(row: dict) -> str:
    """``yes``, ``nearly``, ``no`` or ``empty`` for one sampled column."""
    if row["sampled"] == 0:
        return "empty"
    if row["orphans"] == 0:
        return "yes"
    return "nearly" if 1 - row["orphans"] / row["sampled"] >= 0.9 else "no"


def against_groups(result: dict) -> list[dict]:
    """The ``--parent`` result shaped like ``propose`` groups, so one draft serves both.

    One name usually means one thing in one database, but not in every table:
    deleted parents leave dangling values, and some columns mean something else.
    So the columns vote — a key held by most of them is proposed, and the note
    says how many disagreed.
    """
    groups = []
    for target in result["names"]:
        database, name = target.split(".", 1)
        rows = [row for row in result["rows"] if row["target"] == target]
        tally = Counter(_holds(row) for row in rows)
        tried = tally["yes"] + tally["nearly"] + tally["no"]
        holds = tally["yes"] + tally["nearly"]
        if tried == 0:
            confidence, note = 0.0, "no data in the sampled columns"
        else:
            imperfect = f", {tally['nearly']} not perfectly" if tally["nearly"] else ""
            note = f"{holds} of {tried} sampled columns hold it{imperfect}"
            confidence = 0.95 if holds == tried else 0.7 if holds / tried >= 0.8 else 0.1
        groups.append({
            "database": database,
            "name": name,
            "count": len(rows),
            "comment": "",
            "candidates": [],
            "suggested": result["parent"] if confidence >= SUGGEST_AT else None,
            "value_overlap": note,
        })
    return groups


def against_markdown(result: dict) -> str:
    notes = {
        f'{group["database"]}.{group["name"]}': group["value_overlap"]
        for group in against_groups(result)
    }
    lines = [f"# Do these columns hold `{result['parent']}`?", ""]
    for target in result["names"]:
        rows = [row for row in result["rows"] if row["target"] == target]
        exceptions = [row for row in rows if _holds(row) in {"nearly", "no"}]
        lines.append(f"## `{target}` · {notes[target]}")
        lines.append("")
        if not exceptions:
            lines += ["No exception among the sampled columns.", ""]
            continue
        lines += ["| column | sampled | not keys |", "| --- | ---: | ---: |"]
        lines += [f"| `{row['column']}` | {row['sampled']} | {row['orphans']} |" for row in exceptions]
        lines.append("")
    return "\n".join(lines)


def to_markdown(result: dict) -> str:
    lines = [
        f"# Undecided id columns · {result['total']} in {result['names']} name(s)",
        "",
        f"ledger `{result['ledger']}` · probe {'on' if result['probed'] else 'off'}",
        "",
        "| columns | database | name | the database says | candidate | evidence |",
        "| ---: | --- | --- | --- | --- | --- |",
    ]
    for group in result["groups"]:
        found = group["candidates"]
        best = found[0] if found else None
        more = f" (+{len(found) - 1} more)" if len(found) > 1 else ""
        comment = group["comment"].replace("|", "\\|")[:40]
        if best is None:
            candidate = "—"
            evidence = "no table named like it: an audit or a polymorphic column? `--for NAME --parent <key>`"
        else:
            candidate = f"`{best['parent']}`{more}"
            evidence = f"{', '.join(best['rules'])} {best['confidence']:.2f}"
            if "verdict" in best.get("value_overlap", {}):
                evidence += f" · {best['value_overlap']['verdict']}"
        if group["note"]:
            evidence += f" · {group['note']}"
        lines.append(
            f"| {group['count']} | `{group['database']}` | `{group['name']}` | {comment} | {candidate} | {evidence} |"
        )
    return "\n".join(lines)


def _evidence(group: dict) -> dict:
    evidence = {"candidates": [item["parent"] for item in group["candidates"][:5]]}
    verdicts = [
        item["value_overlap"]["verdict"]
        for item in group["candidates"]
        if "verdict" in item.get("value_overlap", {})
    ]
    if verdicts:
        evidence["value_overlap"] = verdicts[0]
    if group.get("value_overlap"):
        evidence["value_overlap"] = group["value_overlap"]
    return evidence


def draft(result: dict, existing: set[str], parents: dict[str, str] | None = None) -> str:
    """YAML for the names not yet in ``decisions.yaml``; every entry waits for accept: true."""
    blocks = []
    for group in pending(result["groups"], existing):
        entry = {
            "name": group["name"],
            "pattern": _pattern(group["database"], group["name"]),
            "columns": group["count"],
            "comment": group["comment"],
            "accept": False,
            "evidence": _evidence(group),
        }
        parent = (parents or {}).get(group["name"]) or group["suggested"]
        if parent:
            entry["alias_of"] = parent
        text = yaml.safe_dump([entry], sort_keys=False, allow_unicode=True, width=100).rstrip("\n")
        if not parent:
            text += "\n  # fill in one of:\n  #   alias_of: database.table.column\n  #   ignore: why it is not a relationship"
        blocks.append(text)
    return "\n".join(blocks) + ("\n" if blocks else "")
