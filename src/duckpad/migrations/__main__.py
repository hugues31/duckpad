"""Inspect, check or generate migrations against a stopped development instance, or freeze them.

`freeze` records the current revisions as released, at release preparation: released
revisions never change afterwards.
"""

import argparse
from pathlib import Path

from alembic import command

from duckpad.instance import instance_lease
from duckpad.migrations import RELEASED, configuration, freeze, migration_connection, upgrade
from duckpad.paths import InstancePaths
from duckpad.store import metadata_engine
from duckpad.util import Problem


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("current", "check", "upgrade", "revision", "freeze"))
    parser.add_argument("--home", type=Path, help="The stopped instance; required except to freeze")
    parser.add_argument("--message", default="Update instance metadata")
    args = parser.parse_args()
    if args.action == "freeze":
        try:
            added = freeze()
        except Problem as error:
            parser.exit(1, f"{error}\n")
        print(f"Recorded {', '.join(added)} in {RELEASED}" if added else "Every revision is already recorded")
        return
    if args.home is None:
        parser.error("--home is required")
    args.home = args.home.expanduser().resolve()
    paths = InstancePaths(args.home)
    if not paths.database.is_file():
        parser.exit(
            1, "Initialize a disposable instance first, then stop it before running migration commands\n"
        )
    engine = metadata_engine(paths.database)
    try:
        with instance_lease(args.home):
            if args.action == "upgrade":
                upgrade(engine, paths.upgrade_copies)
                return
            with migration_connection(engine) as connection:
                config = configuration(connection)
                if args.action == "revision":
                    command.revision(config, message=args.message, autogenerate=True)
                else:
                    getattr(command, args.action)(config)
    except Problem as error:
        parser.exit(1, f"{error}\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
