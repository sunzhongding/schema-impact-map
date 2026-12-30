from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import yaml

from . import __version__
from .atlas import INSPECT_FORMAT, read_atlas
from .build import CONFIG_FILE, build_from_dir
from .context import build_context
from .impact import analyze_file
from .introspect import introspect_ddl, write_ledger, write_sqlite_ledger
from .io import DataError, load_json, load_yaml, write_json
from .java import read_java
from .mybatis import read_mappers
from .plan import added_lines, derive_plan, git_diff
from .probe import DEFAULT_SAMPLE, DEFAULT_TIMEOUT, Probe
from .propose import (
    against,
    against_groups,
    against_markdown,
    draft,
    pending,
    propose as undecided_by_name,
    to_markdown as queue_markdown,
)
from .render import write_html
from .report import failure, summary_line, to_json, to_markdown


DEFAULT_DATA = Path("examples/shop")
DEFAULT_OUT = Path("site")
DECISIONS_HEADER = (
    "# Drafted by `schema-impact-map propose`. An entry counts only with `accept: true`:\n"
    "#   alias_of <key column>  every column the pattern reaches holds that key\n"
    "#   ignore <reason>         the pattern is not a relationship at all\n"
)


def _build(data: Path) -> dict:
    graph = build_from_dir(data)
    check = graph["check"]
    if check["errors"]:
        for error in check["errors"]:
            print(f"  ! {error}", file=sys.stderr)
        raise DataError(f"{len(check['errors'])} data check error(s)")
    if not check["ok"]:
        # undecided columns are a queue to work through, not a reason to hide the map
        print(
            f"  ! {len(check['orphans'])} id column(s) that no relation or decision explains, "
            f"in {len(check['unresolved'])} names; `check` lists them, `propose` gathers evidence",
            file=sys.stderr,
        )
    return graph


def _print_stats(graph: dict) -> None:
    stats = graph["stats"]
    print(
        f"graph: {stats['databases']} databases / {stats['tables']} tables / "
        f"{stats['columns']} columns / {stats['edges']} edges / "
        f"{stats['statements']} SQL statements"
    )


def cmd_build(args) -> int:
    graph = _build(args.data)
    _print_stats(graph)
    out = args.out / "graph.json"
    write_json(out, graph)
    print(f"-> {out}")
    return 0


def cmd_map(args) -> int:
    graph = _build(args.data)
    _print_stats(graph)
    write_html(args.out, graph, focus=args.focus)
    print(f"-> {args.out}")
    return 0


def cmd_impact(args) -> int:
    graph = _build(args.data)
    payload = analyze_file(graph, args.plan)
    failed, reason = failure(payload, args.fail_on)

    if args.format == "html":
        out = args.out or Path("site/impact.html")
        write_html(out, payload["graph"], payload, focus=next(iter(payload["changed"]), None))
        print(f"impact: {summary_line(payload)}")
        print(f"-> {out}")
    else:
        if args.format == "md":
            text = to_markdown(payload, version=__version__)
        else:
            text = json.dumps(
                to_json(payload, version=__version__, fail_on=args.fail_on), indent=2
            )
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text + "\n", encoding="utf-8")
            print(f"impact: {summary_line(payload)}", file=sys.stderr)
            print(f"-> {args.out}", file=sys.stderr)
        else:
            print(text)

    if failed:
        print(f"fail-on {args.fail_on}: {reason}", file=sys.stderr)
        return 1
    return 0


def cmd_check(args) -> int:
    graph = build_from_dir(args.data)
    check = graph["check"]
    for warning in check["warnings"]:
        print(f"  ! {warning}", file=sys.stderr)
    if check["ok"]:
        print(f"PASS: {len(graph['tables'])} tables, {len(graph['columns'])} columns, "
              f"{len(graph['edges'])} edges")
        return 0
    if check["errors"]:
        print(f"FAIL: {len(check['errors'])} error(s)")
        for error in check["errors"]:
            print(f"  - {error}")
    if check["orphans"]:
        print(
            f"FAIL: {len(check['orphans'])} unresolved id column(s) "
            f"in {len(check['unresolved'])} name(s)"
        )
        for group in check["unresolved"]:
            print(f"  ? {group['name']} x{group['count']}  ({', '.join(group['databases'])})")
        print("  run `schema-impact-map propose --data <ledger>` for evidence on each name")
    return 1


def cmd_demo(args) -> int:
    graph = _build(args.data)
    _print_stats(graph)
    args.out.mkdir(parents=True, exist_ok=True)
    write_json(args.out / "graph.json", graph)
    write_html(args.out / "index.html", graph)
    print(f"-> {args.out / 'index.html'}")

    impact_plan = args.data / "plans" / "customer-key.yaml"
    if impact_plan.exists():
        payload = analyze_file(graph, impact_plan)
        write_html(args.out / "impact.html", payload["graph"], payload,
                   focus=next(iter(payload["changed"]), None))
        write_json(args.out / "impact.json", payload)
        print(f"-> {args.out / 'impact.html'}")

    refund_plan = args.data / "plans" / "add-refund-status.yaml"
    if refund_plan.exists():
        payload = analyze_file(graph, refund_plan)
        write_html(args.out / "impact-refund.html", payload["graph"], payload,
                   focus=next(iter(payload["changed"]), None))
        print(f"-> {args.out / 'impact-refund.html'}")
    return 0


def _read_source(path: Path) -> tuple[str, str]:
    """Return ``(text, source)`` for a file, or for stdin when ``path`` is ``-``."""
    if str(path) == "-":
        return sys.stdin.read(), "stdin"
    try:
        return path.read_text(encoding="utf-8"), str(path)
    except FileNotFoundError as exc:
        raise DataError(f"file not found: {path}") from exc


def _introspect(args) -> tuple[str, dict]:
    if args.dialect and not args.atlas:
        raise DataError("--dialect goes with --atlas; a SQLite source is always sqlite")
    if args.sqlite:
        result = write_sqlite_ledger(
            args.sqlite,
            args.out,
            database=args.name,
            force=args.force,
            write_config=args.write_config,
        )
        return "sqlite", result
    if args.ddl:
        text, source = _read_source(args.ddl)
        # stdin has no file stem to name the database after
        database = args.name or ("" if str(args.ddl) == "-" else args.ddl.stem) or "main"
        schema, warnings = introspect_ddl(text, database, source=source)
        result = write_ledger(
            schema, warnings, args.out, force=args.force, write_config=args.write_config
        )
        return "ddl", result
    if not args.dialect:
        raise DataError(
            "pass --dialect with --atlas: the document does not say which engine "
            "it came from (mysql, postgres, ...)"
        )
    text, source = _read_source(args.atlas)
    schema, warnings = read_atlas(text, args.name, source=source)
    result = write_ledger(
        schema, warnings, args.out, args.dialect, force=args.force, write_config=args.write_config
    )
    return "atlas", result


def cmd_introspect(args) -> int:
    kind, result = _introspect(args)
    print(
        f"{kind}: {result['tables']} tables / {result['columns']} columns / "
        f"{result['relations']} relations -> {result['schema']}"
    )
    for warning in result["warnings"]:
        print(f"  ! {warning}", file=sys.stderr)
    for path in result["created"][1:]:
        print(f"-> {path}")
    return 0


def _unique_tables(graph: dict) -> dict[str, str]:
    counts: dict[str, int] = {}
    for table in graph["tables"]:
        counts[table["name"]] = counts.get(table["name"], 0) + 1
    return {
        table["name"]: table["qualified"]
        for table in graph["tables"]
        if counts[table["name"]] == 1
    }


def cmd_plan(args) -> int:
    resolver = _unique_tables(build_from_dir(args.data)) if args.data else {}
    if args.diff:
        text = added_lines(git_diff(args.diff))
        source = args.diff
    elif args.sql:
        if str(args.sql) == "-":
            text = sys.stdin.read()
            source = "stdin"
        else:
            text = args.sql.read_text(encoding="utf-8")
            source = args.sql.name
    else:
        raise DataError("pass --diff <range> or --sql <file>")

    plan, warnings = derive_plan(text, source=source, dialect=args.dialect, resolver=resolver)
    if args.name:
        plan["name"] = args.name
    changes = plan["changes"]
    totals = " / ".join(
        f"{len(changes[key])} {key.split('_')[0]}"
        for key in ("add_columns", "remove_columns", "rename_columns", "analyze_columns")
        if key in changes
    )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(yaml.safe_dump(plan, sort_keys=False), encoding="utf-8")
        print(f"plan: {totals} -> {args.out}")
    else:
        print(yaml.safe_dump(plan, sort_keys=False), end="")
        print(f"plan: {totals}", file=sys.stderr)
    for warning in warnings:
        print(f"  ! {warning}", file=sys.stderr)
    return 0


def cmd_context(args) -> int:
    graph = build_from_dir(args.data)
    text, stats = build_context(graph, [part for part in args.for_.split(",")], args.budget)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(
            f"context: {stats['tokens']} tokens / {stats['tables']} tables -> {args.out}",
            file=sys.stderr,
        )
    else:
        print(text)
        print(f"context: {stats['tokens']} tokens / {stats['tables']} tables", file=sys.stderr)
    for seed in stats["unmatched"]:
        print(f"  ! nothing matched for: {seed}", file=sys.stderr)
    return 0


def cmd_propose(args) -> int:
    graph = build_from_dir(args.data)
    if graph["check"]["errors"]:
        for error in graph["check"]["errors"]:
            print(f"  ! {error}", file=sys.stderr)
        raise DataError(f"{len(graph['check']['errors'])} data check error(s); fix them first")
    # --for takes a column name in every database, or database.name for one
    known = {f'{column["database"]}.{column["name"]}' for column in graph["columns"]}
    bare = {target.split(".", 1)[1] for target in known}
    names = {part.strip() for part in args.for_.split(",") if part.strip()} if args.for_ else None
    if names:
        for name in sorted(names):
            if name not in known and name not in bare:
                print(f"  ! no column named: {name}", file=sys.stderr)
        names = {name for name in names if name in known or name in bare}
        if not names:
            return 0
    if args.parent and not names:
        raise DataError("--parent goes with --for: which column names might hold this key?")

    config = load_yaml(args.data / CONFIG_FILE)
    settings = config.get("probe") or {}
    probe = None
    if args.probe or args.parent:
        probe = Probe(
            settings.get("command"), graph["dialect"],
            settings.get("sample", DEFAULT_SAMPLE), settings.get("timeout", DEFAULT_TIMEOUT),
        )
    def progress(name: str, asked: int) -> None:
        print(f"  probing {name}: {asked} quer{'y' if asked == 1 else 'ies'}", file=sys.stderr)

    try:
        if args.parent:
            checked = against(graph, names, args.parent, probe)
            groups = against_groups(checked)
            text = json.dumps(checked, ensure_ascii=False, indent=2) if args.format == "json" else against_markdown(checked)
        else:
            result = undecided_by_name(
                graph, names=names, candidates=args.candidates, probe=probe,
                on_group=progress if probe else None,
            )
            groups = result["groups"]
            text = json.dumps(result, ensure_ascii=False, indent=2) if args.format == "json" else queue_markdown(result)
    finally:
        if probe:
            probe.close()
    print(text)

    if args.write:
        target = args.data / config.get("decisions", "decisions.yaml")
        entries = (load_yaml(target) or []) if target.exists() else []
        existing = {entry.get("pattern") for entry in entries}
        added = draft({"groups": groups}, existing)
        if added:
            header = "" if target.exists() else DECISIONS_HEADER
            with target.open("a", encoding="utf-8") as handle:
                handle.write(header + added)
        count = len(pending(groups, existing))
        print(f"-> {target}: {count} name(s) added with accept: false", file=sys.stderr)
        print("   set accept: true on the ones you agree with; `check` then counts them decided", file=sys.stderr)
    return 0


def cmd_extract(args) -> int:
    config_path = args.out / CONFIG_FILE
    if not config_path.exists():
        raise DataError(
            f"{args.out} has no {CONFIG_FILE}; `introspect ... --out {args.out} --write-config` comes first"
        )
    config = load_yaml(config_path)
    dialect = args.dialect or config.get("dialect")
    if not dialect:
        raise DataError("--dialect <dialect> is needed, here or in schema-impact-map.yaml")
    # one ledger can hold several roots: this run replaces its own
    root = (args.mybatis or args.java).as_posix()
    key, default = ("mappers", "mappers.json") if args.mybatis else ("java", "java.json")
    target = args.out / config.get(key, default)
    document = load_json(target) if target.exists() else {}
    kept = {item["root"] for item in document.get("statements") or []} - {root}
    document = {name: [item for item in items if item.get("root") in kept]
                for name, items in document.items() if isinstance(items, list)}
    document.setdefault("source", "mybatis" if args.mybatis else "java")

    if args.mybatis:
        statements, warnings, files = read_mappers(
            args.mybatis, dialect, args.database or config.get("default_database")
        )
        if not statements:
            raise DataError(f"no statement found under {args.mybatis}")
        for item in statements:
            item["root"] = root
        document["statements"] = document.get("statements") or []
        document["statements"] += statements
        write_json(target, document)
        kinds = Counter(item["kind"] for item in statements)
        print(f"-> {target}: {len(statements)} statement(s) from {root}, {len(files)} mapper file(s)")
        unrendered = [item for item in statements if not item["sql"]]
        partial = [item for item in statements if item["sql"] and item.get("unparsed")]
        if unrendered:
            print(f"  ! {len(unrendered)} render to no parseable SQL; `check` names them", file=sys.stderr)
        if partial:
            print(f"  ! {len(partial)} have a rendering that does not parse; the others were kept", file=sys.stderr)
    else:
        mapping = dict(document.get("datasources") or {})
        for name, database in (config.get("datasources") or {}).items():
            mapping.setdefault(name, database)
        for pair in args.datasource or ():
            name, _, database = pair.partition("=")
            if not name or not database:
                raise DataError(f"--datasource takes <name>=<database>, got {pair!r}")
            mapping[name] = database
        result = read_java(args.java, reference=args.annotation, datasources=mapping)
        for section in ("entities", "relations", "statements"):
            for item in result[section]:
                item["root"] = root
            document[section] = document.get(section) or []
            document[section] += result[section]
        document["datasources"] = {**mapping, **{name: mapping.get(name, "") for name in result["datasources"]}}
        warnings = result["warnings"]
        write_json(target, document)
        kinds = Counter(item["kind"] for item in result["statements"])
        print(f"-> {target}: {len(result['entities'])} entities, {len(result['relations'])} references, "
              f"{len(result['statements'])} statement(s) from {root}, {result['files']} Java file(s)")
    print("   " + ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items())))
    if key not in config:
        text = config_path.read_text(encoding="utf-8")
        config_path.write_text(text.rstrip("\n") + f"\n{key}: {target.name}\n", encoding="utf-8")
    for warning in warnings:
        print(f"  ! {warning}", file=sys.stderr)
    return 0


def cmd_mcp(args) -> int:
    from .mcp import main as serve_mcp

    return serve_mcp()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="schema-impact-map",
        description="Interactive relational schema map with impact highlighting.",
    )
    parser.add_argument("--version", action="version", version=f"schema-impact-map {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="build graph JSON from a data directory")
    build.add_argument("--data", type=Path, default=DEFAULT_DATA)
    build.add_argument("--out", type=Path, default=Path("dist"))
    build.set_defaults(func=cmd_build)

    map_cmd = sub.add_parser("map", help="render the interactive schema map")
    map_cmd.add_argument("--data", type=Path, default=DEFAULT_DATA)
    map_cmd.add_argument("--out", type=Path, default=Path("site/map.html"))
    map_cmd.add_argument("--focus", help="column to focus initially")
    map_cmd.set_defaults(func=cmd_map)

    impact = sub.add_parser("impact", help="render a plan-impact map")
    impact.add_argument("--data", type=Path, default=DEFAULT_DATA)
    impact.add_argument("--plan", type=Path, required=True)
    impact.add_argument("--format", choices=["html", "md", "json"], default="html",
                        help="output format (default: html)")
    impact.add_argument("--out", type=Path, default=None,
                        help="output file (html: site/impact.html; md/json: stdout)")
    impact.add_argument("--fail-on", choices=["none", "breaking", "collision", "affected"],
                        default="none", help="exit 1 when the plan reaches this severity")
    impact.set_defaults(func=cmd_impact)

    check = sub.add_parser("check", help="validate the demo data / ledger")
    check.add_argument("--data", type=Path, default=DEFAULT_DATA)
    check.set_defaults(func=cmd_check)

    demo = sub.add_parser("demo", help="build graph + map + impact pages for the demo")
    demo.add_argument("--data", type=Path, default=DEFAULT_DATA)
    demo.add_argument("--out", type=Path, default=DEFAULT_OUT)
    demo.set_defaults(func=cmd_demo)

    introspect = sub.add_parser(
        "introspect",
        help="generate schema.json from a SQLite file, a DDL script or an Atlas inspection",
    )
    source = introspect.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--sqlite", type=Path, help="SQLite file to read (opened read-only, no credentials)"
    )
    source.add_argument(
        "--ddl", type=Path, help="SQLite DDL script to run in memory, or - for stdin"
    )
    source.add_argument(
        "--atlas",
        type=Path,
        help=f"JSON written by `atlas schema inspect --format '{INSPECT_FORMAT}'`, "
        "any engine Atlas supports, or - for stdin",
    )
    introspect.add_argument(
        "--name", help="database name used in qualified names (default: file stem)"
    )
    introspect.add_argument(
        "--dialect", help="sqlglot dialect of an Atlas document (mysql, postgres, ...)"
    )
    introspect.add_argument(
        "--out", type=Path, default=Path("."), help="directory that receives schema.json"
    )
    introspect.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing schema.json, keeping the comments and row counts in it",
    )
    introspect.add_argument(
        "--write-config",
        action="store_true",
        help="also write schema-impact-map.yaml / entities.yaml / rules.yaml if missing",
    )
    introspect.set_defaults(func=cmd_introspect)

    plan = sub.add_parser("plan", help="derive a plan YAML from migration SQL")
    plan.add_argument("--diff", help="git revision range, e.g. origin/main...HEAD")
    plan.add_argument("--sql", type=Path, help="SQL file to read, or - for stdin")
    plan.add_argument("--data", type=Path, help="ledger folder used to qualify bare table names")
    plan.add_argument("--dialect", default="mysql", help="sqlglot dialect (default: mysql)")
    plan.add_argument("--name", help="plan name (default: derived from the source)")
    plan.add_argument("--out", type=Path, help="write the plan here (default: stdout)")
    plan.set_defaults(func=cmd_plan)

    context = sub.add_parser(
        "context", help="print the schema slice an agent needs for a few tables"
    )
    context.add_argument("--data", type=Path, default=DEFAULT_DATA)
    context.add_argument("--for", dest="for_", required=True,
                         help="comma separated tables or columns")
    context.add_argument("--budget", type=int, default=1500, help="token budget (default: 1500)")
    context.add_argument("--out", type=Path, help="write the markdown here (default: stdout)")
    context.set_defaults(func=cmd_context)

    propose_cmd = sub.add_parser(
        "propose", help="queue the undecided id columns by name, with the keys they might hold"
    )
    propose_cmd.add_argument("--data", type=Path, default=DEFAULT_DATA)
    propose_cmd.add_argument("--for", dest="for_",
                             help="comma separated column names (default: every undecided name)")
    propose_cmd.add_argument("--parent",
                             help="with --for: sample those columns against this key column")
    propose_cmd.add_argument("--probe", action="store_true",
                             help="let the data choose between candidates (needs probe.command)")
    propose_cmd.add_argument("--candidates", type=int, default=5,
                             help="candidates kept per column (default: 5)")
    propose_cmd.add_argument("--format", choices=["md", "json"], default="md")
    propose_cmd.add_argument("--write", action="store_true",
                             help="add the new names to decisions.yaml, each with accept: false")
    propose_cmd.set_defaults(func=cmd_propose)

    extract = sub.add_parser(
        "extract", help="read the statements out of mapper XML into the ledger"
    )
    source = extract.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--mybatis", type=Path, help="a directory of MyBatis mapper XML, read only"
    )
    source.add_argument(
        "--java", type=Path, help="a directory of Java sources, read only: MyBatis-Plus entities, mappers, wrappers"
    )
    extract.add_argument("--out", type=Path, default=Path("ledger"), help="the ledger folder")
    extract.add_argument("--dialect", help="SQL dialect (default: the ledger's)")
    extract.add_argument("--database", help="the database these mappers talk to (default: the ledger's)")
    extract.add_argument(
        "--datasource", action="append",
        help="with --java: <name>=<database> for a logical @DS name (repeatable)",
    )
    extract.add_argument(
        "--annotation", default="References", help="the annotation that declares a reference (default: References)"
    )
    extract.set_defaults(func=cmd_extract)

    sub.add_parser(
        "mcp",
        help="serve the MCP tools over stdio for Claude Code, Codex, ZCode or WorkBuddy",
    ).set_defaults(func=cmd_mcp)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except DataError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
