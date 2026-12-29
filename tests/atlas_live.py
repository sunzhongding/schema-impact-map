"""Capture what Atlas prints for a live engine (used by .github/workflows/atlas.yml).

    python tests/atlas_live.py mysql    mysql://root:pass@127.0.0.1:3306/shop  out/
    python tests/atlas_live.py postgres postgres://postgres:pass@127.0.0.1:5432/shop out/

Loads tests/fixtures/atlas/<engine>.sql into the database with its Python driver
(pymysql / psycopg), asks Atlas for the schema, and writes ``out/<engine>.json``
exactly as Atlas printed it. The committed JSON files next to the DDL are copies
of such captures; the output of a run is what tests/test_atlas.py reads when
ATLAS_LIVE_DIR is set.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "atlas"


def statements(ddl: Path) -> list[str]:
    """The DDL statements of a fixture, without its comment lines."""
    text = "\n".join(
        line
        for line in ddl.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("--")
    )
    return [part.strip() for part in re.split(r";\s*\n", text) if part.strip()]


def load_mysql(url: str, ddl: Path) -> None:
    import cryptography  # noqa: F401 - pymysql needs it to authenticate against MySQL 8
    import pymysql

    parts = urlsplit(url)
    # the image answers pings before it accepts root, so keep trying
    for _ in range(30):
        try:
            connection = pymysql.connect(
                host=parts.hostname,
                port=parts.port or 3306,
                user=unquote(parts.username or ""),
                password=unquote(parts.password or ""),
                database=parts.path.lstrip("/"),
                autocommit=True,
            )
            break
        except pymysql.MySQLError:
            time.sleep(2)
    else:
        raise SystemExit(f"mysql did not accept a connection at {url}")
    with connection.cursor() as cursor:
        for statement in statements(ddl):
            cursor.execute(statement)
    connection.close()


def load_postgres(url: str, ddl: Path) -> None:
    import psycopg

    with psycopg.connect(url, autocommit=True) as connection:
        for statement in statements(ddl):
            connection.execute(statement)


def inspect(url: str) -> str:
    result = subprocess.run(
        ["atlas", "schema", "inspect", "--url", url, "--format", "{{ json . }}"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        parts = urlsplit(url)
        shown = url.replace(f":{unquote(parts.password or '')}@", ":***@", 1)
        raise SystemExit(f"atlas could not inspect {shown}:\n{result.stderr.strip()}")
    return result.stdout


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    engine, url, out = argv[1], argv[2], Path(argv[3])
    if engine == "mysql":
        load_mysql(url, FIXTURES / "mysql.sql")
    elif engine == "postgres":
        load_postgres(url, FIXTURES / "postgres.sql")
    else:
        raise SystemExit(f"unknown engine: {engine}")
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{engine}.json"
    target.write_text(inspect(url), encoding="utf-8")
    print(f"{engine}: Atlas schema written to {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
