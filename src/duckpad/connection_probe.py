"""Connection setup in a disposable process.

Setup loads native extensions and reaches remote systems. Running it in a child reports an
extension that stops its process, a wrong password or an unreachable host as an error,
instead of stopping the Duckpad server, whatever the execution mode.
"""

import json
import signal
import subprocess
import sys
import threading
from pathlib import Path

import duckdb

from . import storage_listing
from .catalog import redact, setup_connections
from .project_extensions import EXPLICIT_LOADING
from .source_files import sample
from .templates import URI
from .types import Connections, Record, SQLCursor
from .util import Problem, literal, qi

TIMEOUT = 30
# Loading extensions alone may first download them from their repository.
INSTALL_TIMEOUT = 300
# Database objects listed for the inspector; larger databases list their first ones.
MAX_TABLES = 5000
# Catalog schemas that hold no user data: DuckDB's, and PostgreSQL's reserved `pg_` schemas
# (pg_catalog, pg_toast, pg_temp_3...), which users cannot create.
SYSTEM_SCHEMAS = "schema_name = 'information_schema' OR schema_name LIKE 'pg\\_%' ESCAPE '\\'"
COMMAND = [sys.executable, "-m", "duckpad.connection_probe"]

# Extensions this server process has seen load in a child: loading them here cannot crash it.
_verified: set[str] = set()
_verified_lock = threading.Lock()


def run(
    config: Record,
    captured: Connections,
    offline: Record,
    secrets: list[str],
    *,
    setup: bool = True,
    table: tuple[str, str] | None = None,
    include_comments: bool = False,
    include_columns: bool = False,
    file_schema: str | None = None,
) -> Record:
    """Prepare one captured connection in a child process, or only load its extensions.

    After setup, a database connection lists its schemas and tables, and a storage connection
    checks that a folder root exists. Errors never contain the connection's secrets.
    """
    payload = {
        "config": config,
        "captured": captured,
        "offline": offline,
        "setup": setup,
        "table": table,
        "include_comments": include_comments,
        "include_columns": include_columns,
        "file_schema": file_schema,
    }
    timeout = TIMEOUT if setup else INSTALL_TIMEOUT
    try:
        result = subprocess.run(
            COMMAND,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Problem(
            f"The connection did not respond within {timeout} seconds. Check the host, the port and "
            "network access from the Duckpad server."
            if setup
            # Callers name the connection whose extensions were loading.
            else f"Loading did not finish within {timeout} seconds. Check network access to the "
            "extension repository from the Duckpad server.",
            422,
        ) from None
    if result.returncode < 0:
        try:
            name = signal.Signals(-result.returncode).name
        except ValueError:
            name = f"signal {-result.returncode}"
        raise Problem(
            f"Connection setup stopped its process ({name}). An extension it loads may not run on this "
            "server's processor or DuckDB build: ask an instance administrator for a compatible build.",
            422,
        )
    if result.returncode:
        message = result.stderr.strip() or f"Connection setup exited with code {result.returncode}."
        message = message.replace(config["extension_directory"], "<extensions>")
        raise Problem(redact(message, secrets), 422)
    with _verified_lock:
        _verified.update(key(config, connection, offline) for connection in captured.values())
    return json.loads(result.stdout)


def key(config: Record, connection: Record, offline: Record) -> str:
    """The extension binaries a connection loads: its cache, declarations and the imports replacing them."""
    extensions = connection["definition"].get("extensions", [])
    imports = {e["name"]: offline[e["name"]] for e in extensions if e.get("name") in offline}
    return json.dumps([config["extension_directory"], extensions, imports], sort_keys=True)


def check_extensions(config: Record, connection: Record, offline: Record, secrets: list[str]) -> None:
    """Load a connection's extensions in a child before this process relies on them, once per process.

    The child installs missing ones into the instance cache from their declared repository, and its
    failure, crash included, is raised here.
    """
    if not connection["definition"].get("extensions"):
        return
    with _verified_lock:
        if key(config, connection, offline) in _verified:
            return
    run(config, {"extensions": connection}, offline, secrets, setup=False)


def _comment_query(db: SQLCursor, sql: str, params: list[str]) -> list[tuple[object, ...]] | None:
    try:
        return db.execute(sql, params).fetchall()
    except (duckdb.Error, Problem):
        return None


def table_comments(db: SQLCursor, alias: str, schema: str, table: str) -> Record | None:
    """Read table/view and column comments for one attached object, or None if unsupported."""
    table_rows = _comment_query(
        db,
        "SELECT comment FROM duckdb_tables() "
        "WHERE database_name = ? AND schema_name = ? AND table_name = ? "
        "AND comment IS NOT NULL AND comment <> '' LIMIT 1",
        [alias, schema, table],
    )
    view_rows = _comment_query(
        db,
        "SELECT comment FROM duckdb_views() "
        "WHERE database_name = ? AND schema_name = ? AND view_name = ? "
        "AND comment IS NOT NULL AND comment <> '' LIMIT 1",
        [alias, schema, table],
    )
    columns = _comment_query(
        db,
        "SELECT column_name, comment FROM duckdb_columns() "
        "WHERE database_name = ? AND schema_name = ? AND table_name = ? "
        "AND comment IS NOT NULL AND comment <> ''",
        [alias, schema, table],
    )
    if table_rows is None and view_rows is None and columns is None:
        return None
    table_comment = ""
    for row in [*(table_rows or []), *(view_rows or [])]:
        if row and isinstance(row[0], str) and row[0].strip():
            table_comment = row[0].strip()
            break
    return {
        "table": table_comment,
        "columns": {
            str(name): comment.strip()
            for name, comment in (columns or [])
            if isinstance(comment, str) and comment.strip()
        },
    }


def all_comments(db: SQLCursor, alias: str) -> Record | None:
    """Read all non-empty table, view and column comments of an attached database, or None."""
    table_rows = _comment_query(
        db,
        "SELECT schema_name, table_name, comment FROM duckdb_tables() "
        f"WHERE database_name = ? AND NOT ({SYSTEM_SCHEMAS}) "
        "AND comment IS NOT NULL AND comment <> ''",
        [alias],
    )
    view_rows = _comment_query(
        db,
        "SELECT schema_name, view_name, comment FROM duckdb_views() "
        f"WHERE database_name = ? AND NOT ({SYSTEM_SCHEMAS}) "
        "AND comment IS NOT NULL AND comment <> ''",
        [alias],
    )
    column_rows = _comment_query(
        db,
        "SELECT schema_name, table_name, column_name, comment FROM duckdb_columns() "
        f"WHERE database_name = ? AND NOT ({SYSTEM_SCHEMAS}) "
        "AND comment IS NOT NULL AND comment <> ''",
        [alias],
    )
    if table_rows is None and view_rows is None and column_rows is None:
        return None
    result: Record = {}
    for schema, table, comment in [*(table_rows or []), *(view_rows or [])]:
        if isinstance(comment, str) and comment.strip():
            entry = result.setdefault(str(schema), {}).setdefault(str(table), {"table": "", "columns": {}})
            entry["table"] = comment.strip()
    for schema, table, column, comment in column_rows or []:
        if isinstance(comment, str) and comment.strip():
            entry = result.setdefault(str(schema), {}).setdefault(str(table), {"table": "", "columns": {}})
            entry["columns"][str(column)] = comment.strip()
    return result


def all_columns(db: SQLCursor, alias: str) -> dict[str, dict[str, list[Record]]] | None:
    """Read column names, ordinals and types for every user table and view of an attached database."""
    rows = _comment_query(
        db,
        "SELECT table_schema, table_name, column_name, ordinal_position, data_type "
        "FROM information_schema.columns "
        f"WHERE table_catalog = ? AND NOT ({SYSTEM_SCHEMAS.replace('schema_name', 'table_schema')}) "
        "ORDER BY table_schema, table_name, ordinal_position",
        [alias],
    )
    if rows is None:
        rows = _comment_query(
            db,
            "SELECT schema_name, table_name, column_name, column_index, data_type "
            "FROM duckdb_columns() "
            f"WHERE database_name = ? AND NOT ({SYSTEM_SCHEMAS}) "
            "ORDER BY schema_name, table_name, column_index",
            [alias],
        )
    if rows is None:
        return None
    result: dict[str, dict[str, list[Record]]] = {}
    for schema_name, table_name, column_name, ordinal, data_type in rows:
        cols = result.setdefault(str(schema_name), {}).setdefault(str(table_name), [])
        cols.append(
            {
                "name": str(column_name),
                "ordinal": int(ordinal) if isinstance(ordinal, int) else len(cols) + 1,
                "type": str(data_type or ""),
            }
        )
    return result


def table_columns(db: SQLCursor, alias: str, schema: str, table: str) -> list[Record] | None:
    """Read column names, ordinals and types for one attached table or view."""
    rows = _comment_query(
        db,
        "SELECT column_name, ordinal_position, data_type "
        "FROM information_schema.columns "
        "WHERE table_catalog = ? AND table_schema = ? AND table_name = ? "
        "ORDER BY ordinal_position",
        [alias, schema, table],
    )
    if rows:
        return [
            {
                "name": str(column_name),
                "ordinal": int(ordinal) if isinstance(ordinal, int) else index,
                "type": str(data_type or ""),
            }
            for index, (column_name, ordinal, data_type) in enumerate(rows, start=1)
        ]
    try:
        described = db.execute(
            f"DESCRIBE SELECT * FROM {qi(alias)}.{qi(schema)}.{qi(table)} LIMIT 0"
        ).fetchall()
    except (duckdb.Error, Problem):
        return None
    return [
        {"name": str(row[0]), "ordinal": index, "type": str(row[1] or "")}
        for index, row in enumerate(described, start=1)
    ]


def inspect_storage_file(db: SQLCursor, connection: Record, relative_path: str) -> Record:
    """Read column names and types for one file below a storage connection's root."""
    clean = storage_listing.folder_path(relative_path)
    if not clean:
        raise Problem("Choose a file below the connection root", 422)
    root = connection["values"].get("root")
    if not isinstance(root, str) or not root:
        raise Problem(
            f"Connection {connection['name']} has no root in this environment: enter an absolute path",
            422,
        )
    if URI.match(root):
        target = f"{root.rstrip('/')}/{clean}"
    else:
        base = Path(root).expanduser().resolve()
        resolved = (base / clean).resolve()
        if not resolved.is_relative_to(base):
            raise Problem("Choose a file below the connection root", 422)
        if not resolved.is_file():
            raise Problem("This file does not exist on the Duckpad server", 404)
        target = str(resolved)
    suffix = Path(clean).suffix.lower()
    lit = literal(target)
    if suffix in (".parquet", ".pq"):
        query = f"SELECT * FROM read_parquet({lit}) LIMIT 0"
    elif suffix in (".csv", ".tsv"):
        query = f"SELECT * FROM read_csv_auto({lit}) LIMIT 0"
    elif suffix in (".json", ".ndjson", ".jsonl"):
        query = f"SELECT * FROM read_json_auto({lit}) LIMIT 0"
    elif suffix == ".xlsx":
        query = f"SELECT * FROM read_xlsx({lit}) LIMIT 0"
    else:
        query = f"SELECT * FROM {lit} LIMIT 0"
    try:
        described = db.execute(f"DESCRIBE {query}").fetchall()
    except duckdb.Error as error:
        raise Problem(f"Could not read schema of {clean}: {error}", 422) from None
    return {
        "path": clean,
        "columns": [
            {"ordinal": index, "name": str(row[0]), "type": str(row[1] or "")}
            for index, row in enumerate(described, start=1)
        ],
    }


def objects(
    db: SQLCursor,
    alias: str,
    *,
    include_comments: bool = False,
    include_columns: bool = False,
) -> Record:
    """The schemas and tables of an attached database, without system schemas."""
    schemas = db.execute(
        "SELECT DISTINCT schema_name FROM information_schema.schemata "
        f"WHERE catalog_name = ? AND NOT ({SYSTEM_SCHEMAS}) ORDER BY schema_name",
        [alias],
    ).fetchall()
    tables = db.execute(
        "SELECT table_schema, table_name, table_type = 'VIEW' FROM information_schema.tables "
        f"WHERE table_catalog = ? AND NOT ({SYSTEM_SCHEMAS.replace('schema_name', 'table_schema')}) "
        f"ORDER BY table_schema, table_name LIMIT {MAX_TABLES + 1}",
        [alias],
    ).fetchall()
    result: Record = {
        "schemas": [row[0] for row in schemas],
        "tables": [
            {"schema": schema, "name": name, "view": view} for schema, name, view in tables[:MAX_TABLES]
        ],
        "truncated": len(tables) > MAX_TABLES,
    }
    if include_comments:
        result["_comments"] = all_comments(db, alias)
    if include_columns:
        result["_columns"] = all_columns(db, alias)
    return result


def table_sample(db, alias, schema, table, *, include_comments: bool = False):
    result = sample(db, f"SELECT * FROM {qi(alias)}.{qi(schema)}.{qi(table)} LIMIT 20")
    if include_comments:
        result["_comments"] = table_comments(db, alias, schema, table)
    return result


def attached(db: SQLCursor, alias: str) -> bool:
    row = db.execute("SELECT count(*) FROM duckdb_databases() WHERE database_name = ?", [alias]).fetchone()
    return bool(row and row[0])


def main() -> None:
    payload = json.load(sys.stdin)
    (connection,) = payload["captured"].values()
    if not payload["setup"]:
        connection["definition"]["init_sql"] = ""
    with duckdb.connect(config={**payload["config"], "threads": 1, **EXPLICIT_LOADING}) as db:
        # The progress bar would write to stdout, which carries the result.
        db.execute("SET enable_progress_bar = false")
        setup_connections(db, payload["captured"], payload["offline"])
        if not payload["setup"]:
            result: Record = {}
        elif connection["definition"].get("family") == "database":
            if not attached(db, connection["alias"]):
                raise Problem("The connector setup does not attach a database as {{ alias }}.")
            include_comments = bool(payload.get("include_comments"))
            include_columns = bool(payload.get("include_columns"))
            result = (
                table_sample(db, connection["alias"], *payload["table"], include_comments=include_comments)
                if payload.get("table")
                else objects(
                    db,
                    connection["alias"],
                    include_comments=include_comments,
                    include_columns=include_columns,
                )
            )
        else:
            root = connection["values"].get("root")
            if isinstance(root, str) and root and not URI.match(root) and not Path(root).is_dir():
                raise Problem(f"The root folder does not exist on the Duckpad server: {root}")
            if payload.get("file_schema"):
                result = inspect_storage_file(db, connection, str(payload["file_schema"]))
            else:
                result = {"root": root}
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
