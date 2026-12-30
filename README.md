# Schema Impact Map

**An impact-aware map of relational data assets.**

*Readable context before an agent writes; evidence before the change lands.*

[![ci](https://github.com/sunzhongding/schema-impact-map/actions/workflows/ci.yml/badge.svg)](https://github.com/sunzhongding/schema-impact-map/actions/workflows/ci.yml)
[![pages](https://github.com/sunzhongding/schema-impact-map/actions/workflows/pages.yml/badge.svg)](https://github.com/sunzhongding/schema-impact-map/actions/workflows/pages.yml)

> Repository: [`sunzhongding/schema-impact-map`](https://github.com/sunzhongding/schema-impact-map)
> · CLI: `schema-impact-map` · Python: `schema_impact_map`

Schema Impact Map turns a relational schema into a single interactive map of databases,
tables and columns, connects the columns that reference each other, and highlights what a
proposed change will break — in red, orange and yellow.

![Schema Impact Map: zoom into a changed column and watch the impacted columns and SQL light up](docs/demo.gif)

Most schema tools draw an ERD. Schema Impact Map answers a different question:

> *If I change this column, which fields, relationships and SQL statements are affected?*

It is designed for the workflow where an AI agent proposes a change, a human reviews it,
and the change lands in a migration or a mapper. The map and the impact report are static
HTML — no server, no credentials in the browser, no database connection required to view.

## Why

AI can propose a schema change in seconds; reviewing one still costs a human an afternoon.
Most production schemas also have no complete set of foreign keys — relationships live in
SQL, naming and data. The work splits at two checkpoints:

- **Before an agent writes** — the ledger makes the relationships readable: databases,
  tables, columns, keys, SQL joins and human decisions as text, not a live database.
- **Before the change lands** — the impact map makes the blast radius reviewable: changed
  columns, affected columns, naming collisions and affected SQL, each with its evidence.

It keeps the evidence:

| Evidence | Meaning | Typical confidence |
|---|---|---|
| `fk` | declared foreign key | 1.0 |
| `sql_join` | a join that really exists in code | 0.9 |
| `value_overlap` | values of a child column overlap a parent key | 0.9–0.95 |
| `same_entity` | a human decided two columns are the same entity | 1.0 |

Cross-database edges are first-class: the demo has `shop`, `crm`, `billing` and `ops`
databases connected by declared relationships and SQL joins.

## Quick start

```bash
git clone https://github.com/sunzhongding/schema-impact-map.git
cd schema-impact-map

python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

schema-impact-map demo
open site/index.html
```

No database is needed. The demo is generated from the synthetic files in
[`examples/shop`](examples/shop).

| Page | What it shows |
|---|---|
| `site/index.html` | interactive map: drag, zoom, search, fit |
| `site/impact.html` | impact of changing `crm.customers.id`: 3 affected columns, 2 SQL statements |
| `site/impact-refund.html` | adding `shop.refunds.status`: collisions with existing status columns |

![Impact map](docs/impact.png)

### From a database

Three sources turn a real schema into a ledger, and none of them reads a row:

```bash
schema-impact-map introspect --sqlite app.db --out ledger --write-config
schema-impact-map introspect --ddl schema.sql --name shop --out ledger
schema-impact-map introspect --atlas atlas.json --dialect mysql --out ledger
```

| Source | Reads | Engines |
|---|---|---|
| `--sqlite` | a `.db` file, opened read-only | SQLite |
| `--ddl` | a DDL script (or `-` for stdin), run in a temporary in-memory database | SQLite |
| `--atlas` | the JSON of `atlas schema inspect --format '{{ json . }}'` (or `-` for stdin) | any engine Atlas supports |

`--sqlite` and `--ddl` need no server and no credentials. For every other engine the
bridge is [Atlas](https://atlasgo.io): it makes the connection and prints the schema as
one document, so MySQL, PostgreSQL, SQL Server, Oracle and the rest need no driver here.

```bash
atlas schema inspect --url "mysql://user:pass@host:3306/shop" --format '{{ json . }}' > atlas.json
schema-impact-map introspect --atlas atlas.json --dialect mysql --name shop --out ledger --write-config
schema-impact-map check --data ledger
schema-impact-map demo  --data ledger --out site
```

`--dialect` is the engine's [sqlglot](https://github.com/tobymao/sqlglot) dialect
(`mysql`, `postgres`, ...): the document does not record it, and the ledger needs it to
parse `sql/`. Every schema in an Atlas document becomes a database, so a PostgreSQL
database with several schemas imports as several databases with the foreign keys
between them kept.

The document is not the whole truth, and the import does not pretend it is. A foreign
key names its parent table but not its schema: a parent in another schema is resolved by
name, and the relation carries a note saying so. A partial unique index looks like any
other unique index, so its column is marked `unique`. Types are what Atlas prints — MySQL
keeps sizes (`varchar(255)`), PostgreSQL does not (`character varying`).

`--write-config` adds `schema-impact-map.yaml` (with the dialect), `entities.yaml`,
`rules.yaml` and an empty `sql/` next to `schema.json`; existing files are never
overwritten. Views and virtual tables are not imported; composite foreign keys are
reported as warnings and skipped.

Refresh with `--force` once the schema changes: the structure is regenerated and the
diff *is* the schema change. Comments and row counts people wrote in `schema.json`
survive for every table and column the refresh still finds; a comment the database
itself provides wins over the old one.

### A schema with no foreign keys

An old database usually declares few or none of its foreign keys: the first real schema
this ran on has 932 `*_id` columns and not one declared foreign key, and 913 of them wait
for a decision. `check` lists what no relation or entity explains, one line per column
name — the names repeat, so deciding `creator_id` once settles every table that has it:

```text
FAIL: 6 unresolved id column(s) in 5 name(s)
  ? customer_id x2  (shop)
  ? creator_id x1  (shop)
  ? device_id x1  (shop)
  ...
```

`propose` queues those names with the key each might hold:

```text
$ schema-impact-map propose --data ledger
# Undecided id columns · 6 in 5 name(s)

| columns | database | name | the database says | candidate | evidence |
| ---: | --- | --- | --- | --- | --- |
| 2 | `shop` | `customer_id` |  | `shop.customers.customer_id` (+2 more) | same_name_key 0.70 |
| 1 | `shop` | `creator_id` |  | `shop.users.id` | audit 0.30 |
| 1 | `shop` | `device_id` |  | — | no table named like it: an audit or a polymorphic column? `--for NAME --parent <key>` |
```

The evidence is read from the ledger and nothing else: a key with the same name
(`same_name_key`, 0.7), a table named like the column (`naming`, 0.5), an audit-style
column and a table that looks like an account table (`audit`, 0.3 — a guess worth
probing, never a decision). A candidate at 0.7 or above is a suggestion; the rest are
listed for a person to settle. A column a join in `sql/` touches is already an edge of the
graph and never comes here.

**Let the data choose.** With a probe configured, `--probe` samples each undecided column
and counts the values the candidate key does not have. The tool holds no driver and no
password: it writes the read-only query and hands it to a client you configure, which
connects the way it always does (its own `.my.cnf`, `PGPASSFILE`, environment):

```yaml
# schema-impact-map.yaml
probe:
  command: [mysql, --batch, --raw, --skip-column-names, -h, db, -u, me]
  sample: 100000      # rows looked at per column
  timeout: 120        # seconds to wait for one answer
```

```text
$ schema-impact-map propose --data ledger --probe --for customer_id,item_id,tag_id
  probing shop.customer_id: 4 queries
  probing shop.item_id: 2 queries
  probing shop.tag_id: 1 query
# Undecided id columns · 4 in 3 name(s)

| 2 | `shop` | `customer_id` |  | `shop.customers.customer_id` (+1 more) | same_name_key, value_overlap 0.95 · all 125 sampled values are keys |
| 1 | `shop` | `item_id` |  | `shop.items.id` (+1 more) | naming, value_overlap 0.70 · 2 of 5 sampled values are not keys; by far the best of the 2 probed |
| 1 | `shop` | `tag_id` |  | `shop.tags.id` | naming 0.50 · no rows in the 1 sampled table(s) |
```

Every sampled value being a key gives 0.95; at least nine in ten gives 0.7, with the
count of those that are not; fewer gives 0.1. A candidate that finds at least half while
every other finds next to nothing is proposed as *by far the best* — old data is rarely
clean, and a parent with dangling children is still the parent. Only two counts come back
from each query; no value leaves the database.

**Test a hypothesis.** When no table is named like the column, a person usually knows what
it holds. `--for NAME --parent <key column>` samples the columns of that name against the
key they name, and the columns vote:

```text
$ schema-impact-map propose --data ledger --for customer_id --parent shop.customer_profiles.id
# Do these columns hold `shop.customer_profiles.id`?

## `shop.customer_id` · 0 of 2 sampled columns hold it

| column | sampled | not keys |
| --- | ---: | ---: |
| `shop.carts.customer_id` | 120 | 120 |
| `shop.orders.customer_id` | 5 | 5 |
```

**Record the decisions.** `--write` adds the queued names to `decisions.yaml`, every entry
drafted with `accept: false` and the evidence it rests on; nothing counts until a person
sets `accept: true`. A draft never rewrites a file, and a name already in it is left alone.

```yaml
- name: customer_id
  pattern: shop.*.customer_id      # or *.creator_id for every database
  accept: true
  alias_of: shop.customers.customer_id
- name: device_id
  pattern: shop.*.device_id
  accept: true
  ignore: a device serial, not an account
```

`alias_of` makes every column the pattern reaches an alias of that key — the same thing
an entry in `entities.yaml` says — so a change to the key affects all of them. `ignore`
takes the name out of the queue with the reason. The draft also keeps `columns`,
`comment` and the candidates it saw; they are notes for the person reading it, not read by
the tool.

### From the code

The other place a schema is described is the code. `extract` reads MyBatis mapper XML —
as text, read-only, with no running application and no database — and turns every
statement into what it touches: the tables it reads and writes, the columns it names, the
joins it makes, and the file and line it lives on.

```bash
schema-impact-map extract --mybatis path/to/project --out ledger                        # all of it
schema-impact-map extract --mybatis path/to/crm-server --out ledger --database dst_crm  # one module, its own database
schema-impact-map check --data ledger
```

A MyBatis statement is not SQL until runtime: `<if>`, `<foreach>` and `<choose>` decide
which fragments survive. `extract` follows MyBatis' own rules for `<include>`, `<trim>`,
`<where>`, `<set>`, `<foreach>` and `<selectKey>`, and renders every statement twice —
every condition true, then every condition false. Each rendering is parsed as it stands and
what they touch is united; a statement none of whose renderings parse is named, never
guessed at. The renderings live in `mappers.json`, written by the tool and by nobody else,
so a refresh replaces them (a ledger can hold several roots, each replaced on its own):

```text
-> ledger/mappers.json: 2054 statement(s) from path/to/project, 306 mapper file(s)
   delete 236, insert 344, select 1078, update 396
  ! 6 render to no parseable SQL; `check` names them
```

From there the statements belong to the graph: a change to a column lists every mapper
statement that names it, a join in a mapper is an edge with the file and line as evidence,
and `context` returns the statements around a table. `check` also names what the code
touches and the ledger lacks — tables in a database the ledger does not hold, or long
gone — and the statements that render to nothing. `${...}` is substituted at runtime, so
it resolves to no table and no column, and the statement says it has one.

Not read yet: the columns of a `resultMap`; for those, `sql/` is still written by hand.

### From Java

MyBatis-Plus needs no XML: an entity says its table, a mapper says its entity, and the
statements are Java. `extract --java` reads it as text — nothing is loaded or compiled:

```bash
schema-impact-map extract --java path/to/project --out ledger --datasource crm=dst_crm --datasource customer=dst_customer
schema-impact-map check --data ledger
```

```text
-> ledger/java.json: 112 entities, 0 references, 2594 statement(s) from path/to/project, 5964 Java file(s)
   delete 6, insert 86, select 1907, update 595
```

| In the code | Becomes |
|---|---|
| `@TableName("crm_clue")`, `@TableField("p_id")`, `@TableId` | an entity and its columns; a bare field is its name in snake case; a base class under the root is inherited |
| `interface ClueMapper extends BaseMapper<Clue>`, `ServiceImpl<ClueMapper, Clue>` | the mapper's entity, so `clueMapper.insert(x)` and `baseMapper.updateById(x)` touch its table and columns |
| `@DS(Database.DST_CRM)` | the datasource a mapper talks to — a logical name, see below |
| `lambdaQuery().eq(Clue::getCustomerId, id)`, `.set(Clue::getBizType, t)` | one statement per column the wrapper names |
| `@Select("...")` on a mapper method | a rendering, like a mapper XML statement |

A getter reference is a column only inside a statement that holds a wrapper, and only
when its class is a known entity: `Order::getId` in a stream is not a column. `@DS` names
a *datasource*, not a database — the mapping lives in configuration the tool does not
read, so the ledger holds it (`--datasource crm=dst_crm`, kept in `java.json`), and a
name without one is reported. A base class the tree does not hold (a shared `BaseDO` from
a jar) contributes no fields: `check` names the entities that extend it, and the columns
the code maps but the ledger lacks.

### Declare a reference on the field

For a project that starts clean, the one place a relationship is written down can be the
field that holds the key:

```java
@TableName(value = "crm_clue", schema = "dst_crm")
public class Clue extends BaseDO {
    @References("dst_crm.customer_info.id")     // the key this field holds
    private Long customerId;

    /** the account that owns it
     * @references dst_user.c_account.id */
    private Long ownerId;
}
```

It is a foreign key that lives in the code instead of the DDL: nothing to enforce at
runtime, free to move to another engine, reviewed with the field. `extract --java` turns
every one into an edge with the file and line as evidence, and `check` fails when one
points at a column the ledger does not have — the typo guard a string in an annotation
otherwise lacks. Write it on the entity, never on a DTO (`check` says so), and name the
database: services own one database each, and a cross-database reference is the point.
The annotation is yours to name (`--annotation Ref`). Polymorphic pairs and composite keys
still go in `decisions.yaml`.

With `require_declaration: true` in `schema-impact-map.yaml`, `check` also names every
join in code between columns no declaration explains — the gate that keeps a new project's
declarations complete.

## How it works

```
examples/shop/
├── schema.json       physical schema + declared relations (synthetic)
├── entities.yaml     human decisions: customer / order / agent
├── rules.yaml        what is not a relationship
├── sql/*.sql         joins that really exist in code
└── plans/*.yaml      proposed changes (what-if input)

        │
        ▼

schema-impact-map build ──► graph.json ──┬──► schema-impact-map map    ──► interactive HTML
                                         └──► schema-impact-map impact ──► highlighted HTML
```

### 1. Schema + relations

`schema.json` lists databases, tables, columns, keys and declared relations. Relations can
cross databases; the demo does exactly that.

### 2. SQL joins

`sql.py` parses every `.sql` file with [sqlglot](https://github.com/tobymao/sqlglot),
resolves table aliases, and extracts column-level join predicates. A declared FK and a SQL
join for the same pair are merged into one edge with confidence `1.0`.

### 3. Entities

`entities.yaml` is the human layer:

```yaml
entities:
  customer:
    canonical: crm.customers.id
    aliases:
      - shop.orders.customer_id
      - billing.invoices.customer_id
```

The map marks `C` (canonical), `A` (alias) and `K` (business key). An alias may be a glob
(`*.customer_id`, `shop.orders.*_id`): where a name means one thing in a dozen tables, one
line says so. A pattern that reaches no column is an error, so a renamed column does not
leave a silent rule behind. An alias carries impact: a change to the canonical column
affects every alias.

`check` lists every `*_id` column that no relation, entity or accepted decision explains.
A table's own single-column primary key is what others reference, not a reference: it is
never in that list.

### 4. Impact

A plan is a small YAML file:

```yaml
name: Review customer key
changes:
  analyze_columns:
    - crm.customers.id
```

```bash
schema-impact-map impact --plan examples/shop/plans/customer-key.yaml --out site/impact.html
```

Colors:

- **red**: changed column, breaking impact, impacted relationship, affected table/database
- **orange**: new column, affected column
- **yellow**: naming/semantic collision with an existing column
- **red dashed**: relationship proposed by the plan

The right panel lists changed columns, affected columns, collisions, affected SQL and
tables. Click any item to focus it. “Impact only” fades everything unrelated.

## Input layout

A data directory is just text:

```yaml
# schema-impact-map.yaml
name: shop-demo
dialect: mysql
default_database: shop
schema: schema.json
entities: entities.yaml
rules: rules.yaml
decisions: decisions.yaml   # optional: drafted by `propose --write`
mappers: mappers.json       # optional: written by `extract --mybatis`
java: java.json             # optional: written by `extract --java`
datasources: {crm: dst_crm} # optional: the logical names @DS uses, as databases
require_declaration: false  # optional: true names every join no declaration explains
sql: sql
probe:                      # optional: lets `propose --probe` sample values
  command: [mysql, --batch, --raw, --skip-column-names, -h, db, -u, me]
  sample: 100000
```

- `schema.json`: databases → tables → columns, plus declared `relations`
- `entities.yaml`: canonical / aliases / business keys (human decisions)
- `rules.yaml`: `*_id` patterns and columns that are not relationships
- `decisions.yaml`: one decision per column name, drafted by `propose --write`, counted
  with `accept: true`
- `mappers.json`: the statements of a project's mapper XML as `extract` rendered them
- `java.json`: the entities, the `@References` and the statements `extract --java` read
- `sql/`: `.sql` files whose joins are parsed into field-level edges
- `plans/`: YAML deltas for `schema-impact-map impact`

`schema.json` can be written by hand or generated from a database with `introspect`;
`dialect` accepts anything [sqlglot](https://github.com/tobymao/sqlglot) understands
(`mysql`, `postgres`, `sqlite`, `bigquery`, ...).

## Commands

```bash
schema-impact-map build  --data examples/shop --out dist
schema-impact-map map    --data examples/shop --out site/map.html
schema-impact-map impact --data examples/shop --plan examples/shop/plans/customer-key.yaml \
                          --out site/impact.html
schema-impact-map impact --plan plan.yaml --format md       # comment-sized report
schema-impact-map impact --plan plan.yaml --fail-on breaking  # CI gate
schema-impact-map plan   --diff origin/main...HEAD --data ledger --out plan.yaml
schema-impact-map context --data ledger --for "crm.customers,shop.orders" --budget 1500
schema-impact-map check  --data examples/shop
schema-impact-map propose --data ledger                                   # undecided names + candidates
schema-impact-map propose --data ledger --probe --for creator_id          # let the data choose
schema-impact-map propose --data ledger --for owner_id --parent crm.owners.id
schema-impact-map propose --data ledger --write                           # draft decisions.yaml
schema-impact-map demo   --data examples/shop --out site
schema-impact-map introspect --sqlite app.db --out ledger               # schema.json from a .db file
schema-impact-map introspect --ddl schema.sql --name shop --out ledger  # or from a DDL script
schema-impact-map introspect --atlas atlas.json --dialect mysql --out ledger   # or from an Atlas document
schema-impact-map extract --mybatis path/to/project --out ledger  # statements out of mapper XML
schema-impact-map extract --java path/to/project --out ledger --datasource crm=dst_crm   # MyBatis-Plus
schema-impact-map mcp    # serve the MCP tools over stdio
```

`check` validates:

- every declared relation points to a real column
- every entity member exists
- every `*_id` column is explained by a relation, an entity or an accepted decision (or
  ignored with a reason); those that are not come back grouped by name

## Use it from your agent

The same graph is available inside AI coding clients: a stdio MCP server, plus a plugin
package that Claude Code and ZCode load directly and a `SKILL.md` that Codex and WorkBuddy
pick up.

```bash
uv tool install "schema-impact-map[mcp]"   # or: pipx install "schema-impact-map[mcp]"
schema-impact-map mcp                      # MCP tools: check, impact, render, build_graph, introspect_sqlite
                                           #             context, propose
```

| Client | What to install | Guide |
|---|---|---|
| **Claude Code** | `/plugin marketplace add sunzhongding/schema-impact-map` → `/plugin install schema-impact-map@schema-impact-map` | [docs/integrations/claude-code.md](docs/integrations/claude-code.md) |
| **Codex** | MCP entry in `~/.codex/config.toml` + skill in `~/.codex/skills/` | [docs/integrations/codex.md](docs/integrations/codex.md) |
| **ZCode** | add this repository as a plugin market | [docs/integrations/zcode.md](docs/integrations/zcode.md) |
| **WorkBuddy** | `~/.workbuddy/mcp.json` + skill upload | [docs/integrations/workbuddy.md](docs/integrations/workbuddy.md) |

All four tools are local and read-only: they read the ledger, parse SQL text, and write at
most the HTML page you asked for. No database connection, no credentials, no network. The
`propose` tool reads the ledger only; probing values is a command-line step the user runs
with a client they configured.

## Review schema changes in a pull request

`impact --format md` prints a comment-sized report; `--format json` prints the same result
for scripts; `--fail-on` turns it into a gate that fails the job.

```bash
schema-impact-map impact --plan plan.yaml --format md
schema-impact-map impact --plan plan.yaml --fail-on breaking
```

The repository ships a composite action that renders the report, keeps exactly one pull
request comment up to date, and can upload the HTML map:

```yaml
# .github/workflows/schema-impact.yml
name: schema impact
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  impact:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: sunzhongding/schema-impact-map@v1
        with:
          data: ledger
          plan: .schema-impact/plan.yaml
          fail-on: breaking
```

See [docs/integrations/github-action.md](docs/integrations/github-action.md) for inputs,
outputs, and how the comment is kept up to date.

## Derive the plan from the migration

Writing the plan YAML by hand is the step people skip. Let the migration write it:

```bash
schema-impact-map plan --diff origin/main...HEAD --data ledger --out plan.yaml
```

`plan` reads the added lines of the diff (or a file with `--sql migration.sql`), understands
`ALTER TABLE ... ADD/DROP/RENAME COLUMN` and the Alembic `op.add_column` / `op.drop_column` /
`op.alter_column` calls, and qualifies bare table names through the ledger. Anything it
cannot model (CREATE/DROP TABLE, indexes, triggers) becomes a warning, never a guess.

## Give an agent the slice it needs

An agent cannot read 4,000 columns. Give it the ones that matter:

```bash
schema-impact-map context --data ledger --for "crm.customers,shop.orders" --budget 1500
```

It prints the seed tables, their key columns, the relationships that reach them and the SQL
that touches them, in priority order, and stops at the token budget instead of cutting a line.
The MCP server exposes the same slice as the `context` tool, and the `SKILL.md` tells agents
to call it before reading the ledger.

## What this is / is not

This is:

- a **static HTML map** you can open locally or publish on GitHub Pages
- an **impact view** driven by the same graph as the map
- a **small, auditable model** (`schema.json` + `entities.yaml` + `rules.yaml`)

This is not (yet):

- a full data catalog or governance platform
- a live database scanner for every engine — SQLite is read directly (`--sqlite`,
  `--ddl`); any other engine arrives through an Atlas inspection (`--atlas`), so this
  tool holds no driver and no credentials
- a runtime lineage tool — it reasons over schema + SQL text, not query logs
- a complete SQL parser — complex/dynamic SQL should be added as test fixtures
- a reader for SQL built in code beyond MyBatis (`<if>` in XML, `lambdaQuery()` in Java)

## Multi-database roadmap

The demo already models four databases and cross-database relations. What has shipped:

| Version | Scope |
|---|---|
| 0.1 | demo schema JSON, SQL files, entity map, impact map |
| 0.2 | MCP server + agent plugin for Claude Code, Codex, ZCode and WorkBuddy |
| 0.3 | SQLite introspection (`introspect --sqlite`) and `dialect: sqlite` |
| 0.4 | PR review: `impact --format md/json`, the `--fail-on` gate, a composite GitHub Action |
| 0.5 | `plan --diff` (a plan from the migration) and `context` (the slice an agent needs) |
| 0.6 | `introspect --ddl` / `--atlas`, deciding by name (`propose`, the value-overlap probe, `decisions.yaml`), and `extract` (`--mybatis` mapper XML, `--java` MyBatis-Plus and `@References`) |

Not built yet: connectors that read MySQL/PostgreSQL without Atlas — the probe reads
values through your own client, and the schema still arrives through an Atlas document.

The qualified name is designed to grow from `database.table.column` to
`instance.database.schema.table.column`; see [docs/design.md](docs/design.md).

## Security

- The demo contains **only synthetic data**.
- The tool never stores database credentials.
- The generated HTML is self-contained (no CDN, no telemetry).
- The map only contains schema names and declared relations, not row values.
- `introspect` reads schema metadata only, never rows: `--sqlite` opens the file
  read-only, `--ddl` runs the script in memory, `--atlas` reads a document.
- The probe holds no credentials either: it runs the client command you configured and
  reads back two counts. No value leaves the database.
- `extract` reads mapper XML and Java as text and executes nothing.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Good first issues: add a MySQL connector, add a
MyBatis XML extractor, add a PostgreSQL test fixture, improve the map layout.

## 中文简介

在 AI 动手前，让数据关系可读；在变更落地前，让影响可查。

Schema Impact Map 把关系型数据库的库、表、字段画成一张可拖拽/缩放的地图，并把字段之间的关系连起来。
给一个“方案变更” YAML，它会把受影响的字段、关系边和 SQL 用红/橙/黄标出来。

```bash
schema-impact-map demo
open site/index.html      # 交互地图
open site/impact.html     # 影响高亮
```

账本可以从真实的库生成：SQLite 文件或建表脚本用 `introspect --sqlite` / `--ddl`，
其他数据库用 `--atlas` 读 Atlas 的导出。工具自己不存连接，也不读任何一行数据。

旧库多半没有外键。`check` 按字段名列出还没交代关系的 id 列，`propose` 给出每个名字可能指向的键
和证据；配好自己惯用的数据库客户端后，`--probe` 可以抽样让数据来分高下。`--write` 把这些名字
起草成 `decisions.yaml`，每条都是 `accept: false`——关系由人来定，人点头的才算数。

代码里的 SQL 也能进账本：`extract --mybatis <目录>` 只读地扫 MyBatis 的 mapper XML，把每条语句
读写哪些表、用到哪些列、在哪个文件哪一行记下来；动态标签按 MyBatis 自己的规则渲染。
MyBatis-Plus 用 `extract --java <目录>`：实体对到表和字段，条件构造器和 Mapper 的内置方法各记成
一条语句。新项目可以在持有外键的字段上写 `@References("库.表.列")` 声明关系——不进建表语句、
能跟着代码迁库，`check` 会核对它指向的列存不存在。

## License

Apache-2.0. See [LICENSE](LICENSE).
