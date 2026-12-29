"""Ask the database whether a column really holds another table's keys.

A name is only a hint. When two tables look alike, the data decides: sample the
column and count how many of its values the candidate key does not have.

The tool holds no driver and no credentials. It writes the read-only query and
hands it to a command the user configures — their own ``mysql``, ``psql`` or
``sqlite3``, or any script — which connects the way it always does:

    probe:
      command: [mysql, --batch, --raw, --skip-column-names, -h, db, -u, me]
      sample: 100000      # rows looked at per column
      timeout: 120        # seconds to wait for one answer

The command reads SQL statements from stdin and prints each result as soon as
it is computed (the bundled clients all do). Every probe is followed by a marker
so the tool knows when an answer is complete. Only two counts ever come back;
no value leaves the database.
"""

from __future__ import annotations

import queue
import re
import subprocess
import threading

import sqlglot
from sqlglot import exp

from .io import DataError

MARK = "__schema_impact_map__"
DEFAULT_SAMPLE = 100_000
DEFAULT_TIMEOUT = 120.0


def quote_chars(dialect: str) -> tuple[str, str]:
    """What ``dialect`` puts around an identifier."""
    rendered = exp.to_identifier("x", quoted=True).sql(dialect=dialect)
    return rendered[0], rendered[-1]


class Probe:
    """One long-lived executor, asked one query at a time."""

    def __init__(
        self, command: list[str], dialect: str,
        sample: int = DEFAULT_SAMPLE, timeout: float = DEFAULT_TIMEOUT,
    ):
        if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
            raise DataError(
                "no probe configured: add `probe: {command: [<your client and its options>]}` "
                "to schema-impact-map.yaml"
            )
        self.dialect = dialect
        self.sample = int(sample)
        self.timeout = float(timeout)
        self.quote_open, self.quote_close = quote_chars(dialect)
        try:
            self.process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1,
            )
        except OSError as exc:
            raise DataError(f"cannot start the probe command {command[0]!r}: {exc}") from exc
        self.answers: queue.Queue = queue.Queue()
        self.errors: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.answers.put(line)
        self.answers.put(None)

    def _drain(self) -> None:
        # keep the executor from blocking on a full stderr pipe, keep the tail
        for line in self.process.stderr:
            self.errors = (self.errors + [line.rstrip()])[-20:]

    def _tail(self) -> str:
        return "; ".join(self.errors)[-400:]

    def _stderr(self) -> str:
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        return self._tail()

    def _q(self, name: str) -> str:
        return self.quote_open + name.replace(self.quote_close, self.quote_close * 2) + self.quote_close

    def _ref(self, database: str, table: str) -> str:
        # a SQLite ledger names its database after the file; the tables are in main
        if not database or self.dialect == "sqlite":
            return self._q(table)
        return f"{self._q(database)}.{self._q(table)}"

    def ask(self, sql: str) -> list[str]:
        """Run one statement and return the lines it printed."""
        try:
            self.process.stdin.write(f"{sql};\nSELECT '{MARK}';\n")
            self.process.stdin.flush()
        except (BrokenPipeError, ValueError, OSError) as exc:
            raise DataError(f"the probe command stopped: {self._stderr()}") from exc
        lines = []
        while True:
            try:
                line = self.answers.get(timeout=self.timeout)
            except queue.Empty as exc:
                raise DataError(
                    f"the probe command did not answer within {self.timeout:g}s: {sql[:120]}"
                ) from exc
            if line is None:
                raise DataError(f"the probe command exited: {self._stderr()}")
            if line.strip() == MARK:
                return lines
            lines.append(line)

    def overlap(self, child: tuple[str, str, str], parent: tuple[str, str, str]) -> dict:
        """Sample ``child`` (database, table, column) and count the values that
        are not a key of ``parent``."""
        child_db, child_table, child_column = child
        parent_db, parent_table, parent_column = parent
        column = self._q(child_column)
        sql = (
            f"SELECT COUNT(*), SUM(CASE WHEN p.{self._q(parent_column)} IS NULL THEN 1 ELSE 0 END) "
            f"FROM (SELECT {column} AS v FROM {self._ref(child_db, child_table)} "
            f"WHERE {column} IS NOT NULL LIMIT {self.sample}) c "
            f"LEFT JOIN {self._ref(parent_db, parent_table)} p "
            f"ON p.{self._q(parent_column)} = c.v"
        )
        numbers = [int(number) for number in re.findall(r"-?\d+", "".join(self.ask(sql)))]
        if not numbers:
            raise DataError(
                f"the probe command printed no counts for {'.'.join(child)}: {self._tail()}"
            )
        return {"sampled": numbers[0], "orphans": numbers[1] if len(numbers) > 1 else 0}

    def row_counts(self, tables: set[tuple[str, str]]) -> dict[tuple[str, str], int]:
        """Rough row counts per (database, table) where the engine can tell
        without scanning. MySQL keeps an estimate in ``information_schema``;
        elsewhere nothing is known and the caller keeps its own order."""
        databases = sorted({database for database, _ in tables if database})
        if not databases or self.dialect not in {"mysql", "mariadb"}:
            return {}
        listed = ", ".join("'" + database.replace("'", "''") + "'" for database in databases)
        lines = self.ask(
            "SELECT TABLE_SCHEMA, TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES "
            f"WHERE TABLE_SCHEMA IN ({listed}) AND TABLE_TYPE = 'BASE TABLE'"
        )
        counts = {}
        for line in lines:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 3 and parts[2].strip().lstrip("-").isdigit():
                counts[(parts[0], parts[1])] = int(parts[2])
        return counts

    def close(self) -> None:
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()


def verdict(sampled: int, orphans: int) -> tuple[float, str]:
    """Confidence and a sentence for one probe result.

    Old data is never perfectly clean: a candidate that holds nearly every value
    is still the parent, and the sentence says how many rows disagree.
    """
    if sampled == 0:
        return 0.0, "no data in the sample"
    if orphans == 0:
        if sampled >= 100:
            return 0.95, f"all {sampled} sampled values are keys"
        return 0.8, f"all {sampled} sampled values are keys (a thin sample)"
    if 1 - orphans / sampled >= 0.9:
        return 0.7, f"{orphans} of {sampled} sampled values are not keys"
    return 0.1, f"{orphans} of {sampled} sampled values are not keys"
