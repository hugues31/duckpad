"""Packaged Alembic migrations used by installed wheels and development tools."""

import hashlib
import json
import logging
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from duckpad.util import Problem

logger = logging.getLogger(__name__)
_migration_lock = threading.Lock()
# The revisions that releases shipped, with the SHA-256 of their file: they never change again.
RELEASED = Path(__file__).with_name("released.json")
# Baselines that 0.x releases before 0.29.0 rewrote in place: no release upgrades them.
RETIRED = frozenset(
    {
        "0001_relational",
        "0002_assistant",
        "0003_api_tokens",
        "0004_jobs",
        "0005_job_idempotency",
        "0006_builtin_connectors",
        "0007_partitions",
        "0001_baseline",
        "0002_artifact_storage",
        "0001_v0_baseline",
        "0001_v0_oauth",
        "0001_v0_scenarios",
    }
)
# How many copies taken before upgrades an instance keeps; an upgrade deletes older ones.
KEPT_COPIES = 3
UNSUPPORTED = (
    "This database uses an unsupported schema. "
    "Start with a new data directory using duckpad start --home <new-directory>."
)
NEWER = (
    "This instance was upgraded by a newer Duckpad release; "
    "install that release or restore a backup made before the upgrade."
)


def configuration(connection):
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent))
    config.attributes["connection"] = connection
    return config


def scripts():
    return ScriptDirectory.from_config(configuration(None))


def refusal(tables, revisions):
    """Why this release cannot open a database, as `unsupported` or `newer`; None when it can.

    Empty databases are initialized and the revisions of this release's chain are upgraded.
    A revision outside the chain comes from a newer release, unless an early 0.x one retired it.
    """
    if not revisions:
        return "unsupported" if set(tables) - {"alembic_version"} else None
    unknown = set(revisions) - {script.revision for script in scripts().walk_revisions()}
    if not unknown:
        return None
    return "unsupported" if unknown & RETIRED else "newer"


def check_schema(connection):
    """Refuse a database this release cannot open, without changing it."""
    tables = inspect(connection).get_table_names()
    revisions = MigrationContext.configure(connection).get_current_heads()
    reason = refusal(tables, revisions)
    if reason:
        raise Problem(NEWER if reason == "newer" else UNSUPPORTED)


@contextmanager
def migration_connection(engine):
    """Allow SQLite batch rebuilds without cascading deletes into child tables.

    The application has not started serving requests yet. Disable enforcement
    outside BEGIN, then validate every foreign key before committing the DDL.
    """
    with _migration_lock, engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        raw.execute("PRAGMA foreign_keys=OFF")
        try:
            with connection.begin():
                check_schema(connection)
                yield connection
                if connection.exec_driver_sql("PRAGMA foreign_key_check").first():
                    raise Problem("Migration left invalid foreign keys; changes were rolled back")
        finally:
            raw.execute("PRAGMA foreign_keys=ON")


def keep_copy(connection, directory, revision):
    """Copy the database as it is before an upgrade, keeping the newest KEPT_COPIES copies.

    An upgrade changes data that the previous release cannot read back. With a copy, an
    administrator can return to that release: stop Duckpad, put the copy in place of
    instance.sqlite and delete instance.sqlite-wal and -shm, which would replay the upgrade
    onto it. The copy is taken inside the upgrade's transaction, so nothing else
    writes between the copy and the upgrade.
    """
    directory.mkdir(mode=0o700, exist_ok=True)
    # Timestamps first: names sort from the oldest copy to the newest.
    path = directory / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{revision}.sqlite"
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as target:
        connection.connection.dbapi_connection.backup(target)
    for old in sorted(directory.glob("*.sqlite"))[:-KEPT_COPIES]:
        old.unlink()
    logger.warning(
        "Upgrading the instance database from revision %s. A copy of it is kept in %s", revision, path
    )


def upgrade_connection(connection, copies):
    """Apply pending revisions; a database that already has a revision is copied to `copies` first."""
    config = configuration(connection)
    current = MigrationContext.configure(connection).get_current_heads()
    if current and set(current) != set(ScriptDirectory.from_config(config).get_heads()):
        keep_copy(connection, copies, "+".join(sorted(current)))
    command.upgrade(config, "head")


def upgrade(engine, copies):
    # Alembic's environment proxy is process-global during command execution.
    with migration_connection(engine) as connection:
        upgrade_connection(connection, copies)


def digest(path):
    """The SHA-256 of a revision file, whatever line endings its checkout uses."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def released():
    return json.loads(RELEASED.read_text())


def frozen_problems(directory, recorded):
    """What breaks the released history: a changed or missing released revision, or a new
    revision that does not come after all of them.
    """
    problems = []
    found = {script.revision: script for script in directory.walk_revisions()}
    if len(directory.get_heads()) > 1:
        problems.append(f"Revisions must form one chain; heads: {', '.join(sorted(directory.get_heads()))}")
    for revision, expected in recorded.items():
        if revision not in found:
            problems.append(f"Released revision {revision} is missing")
        elif digest(found[revision].path) != expected:
            problems.append(
                f"Released revision {revision} changed; restore it and add a new revision instead"
            )
    for revision in sorted(found.keys() - recorded.keys()):
        if revision in RETIRED:
            problems.append(f"Revision {revision} reuses the identifier of a retired 0.x baseline")
        if not recorded.keys() <= {
            script.revision for script in directory.iterate_revisions(revision, "base")
        }:
            problems.append(f"Revision {revision} must come after every released revision")
    return problems


def freeze():
    """Record every revision as released, in chain order; return the newly recorded ones."""
    directory, recorded = scripts(), released()
    problems = frozen_problems(directory, recorded)
    if problems:
        raise Problem("\n".join(problems))
    chain = [script.revision for script in reversed(list(directory.walk_revisions()))]
    added = [revision for revision in chain if revision not in recorded]
    frozen = {
        revision: recorded.get(revision) or digest(directory.get_revision(revision).path)
        for revision in chain
    }
    RELEASED.write_text(json.dumps(frozen, indent=2) + "\n")
    return added
