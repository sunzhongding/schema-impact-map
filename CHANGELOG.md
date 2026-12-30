# Changelog

## 0.6.0

- `extract --mybatis <dir> --out ledger`: MyBatis mapper XML becomes statements of the
  graph — the tables each statement reads and writes, the columns it names, its joins, and
  its file and line. A statement is rendered with every condition true and then false, by
  MyBatis' own rules for `<include>`, `<trim>`, `<where>`, `<set>`, `<foreach>` and
  `<selectKey>`; each rendering is parsed as it stands, and a statement none of whose
  renderings parse is named, not guessed at. `mappers.json` is the tool's alone and holds
  several roots; `check` names the table names the code uses and the ledger lacks
- a bare column is settled per SELECT scope, so one in a subquery belongs to the
  subquery's table; the columns an INSERT names count; the bare columns of an UPDATE or a
  DELETE belong to the table they write
- `check` prints its warnings
- `extract --java <dir> --out ledger`: a Java project as MyBatis-Plus sees it, read as
  text — `@TableName` / `@TableField` / `@TableId` map an entity and its columns (a base
  class under the root is inherited), `BaseMapper<Entity>` and `ServiceImpl<Mapper,
  Entity>` say which table the built-in calls touch, `lambdaQuery().eq(Entity::getField,
  ...)` is a statement per column, `@Select` on a method is a rendering. `@DS` names a
  logical datasource: `--datasource <name>=<database>` holds the mapping in `java.json`
  and a name without one is reported
- `@References("db.table.column")` on an entity field — or a `@references` tag in its
  Javadoc — is a foreign key that lives in the code instead of the DDL: it becomes an edge
  with the file and line as evidence, and `check` fails when it points at a column the
  ledger does not have. `--annotation` names the annotation; a reference on a class that
  maps no table is reported
- `require_declaration: true` makes `check` name every join in code between columns no
  declaration explains
- edges merge their evidence: the stronger kind names an edge and every method seen for
  the pair (`ddl_fk+sql_join+annotation`) stays on it
- deciding by name: an alias or an ignore rule may be a glob (`*.customer_id`,
  `crm.*.user_id`), and `decisions.yaml` holds one decision per column name — `alias_of`
  makes every column the pattern reaches an alias of that key, `ignore` takes the name out
  of the queue. A pattern that reaches no column is an error
- `check` groups the undecided id columns by name, one line each; a table's own
  single-column primary key is not counted as a reference
- an entity carries impact: a change to the canonical column affects every alias
- `propose`: the undecided names with the keys they might hold — a key with the same
  name, a table named like the column, an audit column against an account-like table —
  and with `--probe` the data chooses between candidates. The probe hands one read-only
  query at a time to a client command the user configures (`probe.command`); the tool
  holds no driver and no credentials, and only two counts come back
- `propose --for NAME --parent <key column>` samples a name against a key a person named;
  the columns vote and the exceptions are listed
- `propose --write` drafts `decisions.yaml`, every entry at `accept: false`; an existing
  file is appended to, never rewritten. MCP: the `propose` tool (static evidence only)
- tables whose name contains a dot are skipped with a warning (`introspect --sqlite`,
  `--ddl` and `--atlas`): the ledger could not write such a name
- `introspect --ddl <script>` (or `-` for stdin): a SQLite DDL script runs in a
  temporary in-memory database and becomes `schema.json` — for a schema that
  exists only as migrations or as a dump of `sqlite_master`, with no `.db` file
  to point at
- `introspect --atlas <document>` (or `-`) `--dialect <dialect>`: the JSON of
  `atlas schema inspect --format '{{ json . }}'` becomes `schema.json`, so
  MySQL, PostgreSQL and every other engine Atlas supports needs no driver here.
  Each schema in the document becomes a database; a foreign key into another
  schema is resolved by name and the relation says so
- `introspect --force` keeps the notes people wrote: comments and row counts in
  the old `schema.json` survive for the tables and columns a refresh still
  finds, and a comment the database provides wins over the old one
- a partial unique index no longer marks its column as a key (`introspect
  --sqlite` and `--ddl`). In an Atlas document a partial unique index is
  indistinguishable from a full one and still reads as `unique`
- the reader is pinned to documents Atlas really printed: `tests/fixtures/atlas`
  holds captures from SQLite, MySQL 8.4 and PostgreSQL 17, and the `atlas`
  workflow checks them against live engines whenever the reader changes
- README roadmap corrected to what shipped; plugin and marketplace manifests
  follow the version

## 0.5.1

- the map names every level: `DATABASE billing` on the box, `crm.customers` on the table
  card, and the column type next to each field name (`customer_id bigint`)
- screenshots, the demo GIF and the social preview are regenerated with the new labels

## 0.5.0

- `plan --diff <range>` / `plan --sql <file>`: derive the plan YAML from a migration diff,
  understanding `ALTER TABLE ... ADD/DROP/RENAME COLUMN` and the Alembic `op.add_column` /
  `op.drop_column` / `op.alter_column` calls; unmodelled statements become warnings
- `context --for <tables> --budget <tokens>`: the schema slice an agent needs, in priority
  order, trimmed to the budget; exposed as the `context` MCP tool
- `rename_columns` in a plan, with the new name rendered on the map and in the report
- README, SKILL.md and the action docs cover the new commands

## 0.4.0

- `impact --format md|json`: a comment-sized report and a stable machine payload
- `impact --fail-on none|breaking|collision|affected`: exit 1 when the change reaches that
  severity, so the command can be a CI gate
- `impact --out` is optional: html still defaults to `site/impact.html`, md/json print to
  stdout
- `action.yml`: composite GitHub Action that renders the report, keeps one PR comment up to
  date, optionally uploads the HTML map, and fails the job when the gate trips

## 0.3.0

- SQLite introspection: `schema-impact-map introspect --sqlite app.db --out ledger`
  writes `schema.json` (and `--write-config` a starter ledger) from a file opened
  read-only — tables, columns, primary keys, unique columns and foreign keys
- `introspect_sqlite` MCP tool so an agent can turn a `.db` file into a ledger
- `dialect: sqlite` SQL parsing, and views/virtual tables/composite foreign keys are
  reported as warnings instead of being guessed
- integration docs unchanged; the plugin and marketplace versions move to 0.3.0

## 0.2.0

- `schema-impact-map mcp`: stdio MCP server with `check`, `impact`, `render` and `build_graph`
- plugin package in `plugins/schema-impact-map` (skill, `/impact` command, MCP server)
- `.claude-plugin/marketplace.json`, so Claude Code and ZCode can install it from this repo
- integration guides for Claude Code, Codex, ZCode and WorkBuddy
- PyPI publishing workflow using trusted publishing (OIDC, no stored token)

## 0.1.0

- distribution, CLI and Python package named `schema-impact-map` (`schema_impact_map`)
- schema JSON loader with databases, tables, columns and declared relations
- SQL file parser (sqlglot) with column-level join extraction
- entity map (canonical / alias / business key)
- graph builder with evidence + confidence
- `schema-impact-map check` gate for unresolved `*_id` columns
- interactive static map (pan, zoom, search, fit)
- plan delta impact: changed / affected / collisions / affected SQL
- synthetic four-database commerce demo
