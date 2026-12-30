# Design notes

## The problem

A relational schema is usually described in at least four places:

1. the database's `information_schema`
2. the migration/DDL history
3. SQL embedded in services, mappers and ETL jobs
4. the heads of the people who know how the business is wired

When an AI agent proposes a schema change, it sees only the first three — and often only a
small part of the second and third. The review gap is not "can we draw an ERD"; it is
"what does this change touch, and what evidence do we have for each edge".

## Three layers

```
ledger (source)         schema.json + entities.yaml + rules.yaml + decisions.yaml
                        + sql/ + mappers.json (from mapper XML) + java.json (from Java)
      │
      ▼
graph (derived)         nodes + edges + evidence
      │
      ├── map           interactive HTML
      └── impact        delta → changed / affected / collisions → highlighted HTML
```

The ledger is the only thing a human edits. The graph and the HTML can always be rebuilt.

## Node and edge model

Nodes:

- `database:shop`
- `table:shop.orders`
- `column:shop.orders.status`
- `entity:customer`

Edges:

| kind | direction | source |
|---|---|---|
| `fk` | child column → parent key | declared FK |
| `join` | child column → parent key | parsed SQL |
| `value_overlap` | child column → parent key | value probing |
| `same_entity` | column → entity | human decision |
| `represents` | entity → column | human decision |

Every relationship edge has `confidence`, `method` and `evidence` (file/snippet or probe
statistics). The UI never hides the method: a dashed edge means a code join, a solid edge
means a stronger/declared relationship.

## Confidence

| confidence | meaning |
|---|---|
| 1.0 | DDL FK, or two independent evidences, or human decision |
| 0.9–0.95 | strong value overlap / code join |
| 0.5–0.85 | single evidence, needs review |
| < 0.5 | do not publish into the main map |

The demo keeps this distinction even though its data is synthetic: `fk` edges are 1.0,
`sql_join` edges are 0.9, and merging them upgrades the edge to 1.0.

## Deciding by name

A schema imported from an old database usually declares no foreign key, and a queue of
913 columns is a queue nobody works through. But the names repeat, so the unit of work is
the column name inside one database, and a decision is a pattern:

1. `check` groups the undecided columns by `(database, name)`.
2. `propose` gathers what the ledger says about each name: a key with the same name (0.7),
   a table named like the column (0.5), an audit column against an account-like table
   (0.3). The graph decides what reaches the queue — a column a join in `sql/` touches is
   already an edge, and a table's own primary key is what others reference.
3. With a probe the data chooses: sample the column, count the values the candidate key
   lacks. The probe is a client command the user configures; the tool writes the query and
   reads two counts. It holds no driver and no credential by design — the client connects
   the way it always does and the password stays where that client keeps it.
4. A person decides. `propose --write` drafts `decisions.yaml` with every entry at
   `accept: false`; an entry counts only when they set `accept: true`. Facts come from the
   sources, a decision is marked as a person's, and the evidence it rested on stays next
   to it.

The thresholds are loose on purpose. Old data is rarely clean, so nine sampled values in
ten being keys still proposes the candidate, and the sentence says how many disagree. A
candidate that finds at least half while every other finds nothing is proposed as the only
one worth a look.

## A reference declared on the field

For a project that starts clean the decision has a better home than a ledger file: the
field that holds the key. `@References("db.table.column")` is what a foreign key says,
without being in the DDL — portable to another engine, free at runtime, reviewed with the
field. The tool reads it like any other source (`extract --java`), makes it an edge with
the file and line as evidence, and fails `check` when it names a column the ledger does
not have. A string in an annotation has no compiler behind it; the ledger is that compiler.
`require_declaration` turns the same graph into a gate: a join in code that no declaration
explains is named, so the declarations stay complete from the first day.

## Impact algorithm (v0.1)

For each changed column:

1. find every `fk` / `join` / `value_overlap` edge incident to it
2. mark the other endpoint as affected
3. find every SQL statement that references the changed column
4. for added columns, tokenize the name and find same-table / same-database collisions
5. mark changed/affected tables and databases
6. render the map with changed/affected/collision classes and red edges

This is deliberately evidence-based, not LLM-based. The LLM's job is to propose the delta;
the graph's job is to show what the delta touches.

## Multi-database future

The v0.1 demo uses `database.table.column` as the qualified name. The model is intended to
grow to:

```
instance / database / schema / table / column
```

Three cases must stay separate:

| case | direct SQL join? | method |
|---|---|---|
| same instance, different database/schema | yes (MySQL, SQL Server) | cross-schema SQL + value overlap |
| different instances, same engine | no | sample values to local DuckDB/Arrow; hash/Bloom compare |
| different engines | no | sample + type normalization + dialect-aware SQL parsing |

Cross-instance edges should require two independent evidences (for example code join +
value overlap) and a human confirmation. A single naming match is never enough.

## Non-goals

- Full data replication
- Automatic joins without evidence
- A relationship nobody accepted: the queue and the probe are evidence, `accept: true` is
  a person's act
- Frontend component scanning
- A hosted control plane in v0.1
- A change-history or snapshot store: every run reads the ledger and writes only the file you
  asked for, so there is no audit database and no retained impact result to keep or clean up
- A metadata warehouse: the ledger and the generated page live in the user's repository, not
  in a service we operate

The point is a small, auditable artifact that can sit next to the code and be reviewed in a
PR — not another service to operate.
