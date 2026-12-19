"""Instances of earlier releases open with this one, directly or from their backups.

Released schema revisions are frozen, an upgrade keeps a copy of the database it changes, and
`tests/fixtures/instances/<version>/` holds an instance recorded by each release whose schema
changed (see `scripts/instance_fixture.py`).
"""

import json
import logging
import shutil
import sqlite3
import tarfile
from contextlib import closing
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from helpers import wait_run

from duckpad import backup, migrations, sealing
from duckpad.app import create_app
from duckpad.paths import InstancePaths
from duckpad.store import Store
from duckpad.util import Problem

BASE = "https://duckpad.test"
FIXTURES = sorted(
    path for path in (Path(__file__).parent / "fixtures" / "instances").iterdir() if path.is_dir()
)
HEAD = migrations.scripts().get_current_head()
REVISION = '''"""A revision added by a test."""

import sqlalchemy as sa
from alembic import op

revision = "{revision}"
down_revision = {parent!r}


def upgrade():
    op.create_table("marker_{revision}", sa.Column("id", sa.Integer, primary_key=True))


def downgrade():
    op.drop_table("marker_{revision}")
'''


def scripts_with(tmp_path, *revisions):
    """A copy of the packaged migrations, plus revisions given as (identifier, parent)."""
    directory = tmp_path / "migrations"
    shutil.copytree(Path(migrations.__file__).parent, directory, ignore=shutil.ignore_patterns("__pycache__"))
    for revision, parent in revisions:
        (directory / "versions" / f"{revision}.py").write_text(
            REVISION.format(revision=revision, parent=parent)
        )
    return directory


def test_released_revisions_never_change():
    assert migrations.frozen_problems(migrations.scripts(), migrations.released()) == []
    # Shipped by 0.29.0 and 0.30.0.
    assert "0001_v0_run_approvals" in migrations.released()


def test_frozen_history_refuses_edits_removals_and_revisions_beside_it(tmp_path):
    released = migrations.released()
    last = list(released)[-1]
    directory = scripts_with(tmp_path, ("0002_next", HEAD))
    # A new revision after the released ones is how the schema evolves.
    assert migrations.frozen_problems(ScriptDirectory(str(directory)), released) == []

    file = Path(ScriptDirectory(str(directory)).get_revision(last).path)
    text = file.read_text()
    file.write_text(text + "\n# A late fix.\n")
    assert migrations.frozen_problems(ScriptDirectory(str(directory)), released) == [
        f"Released revision {last} changed; restore it and add a new revision instead"
    ]
    file.write_text(text.replace("\n", "\r\n"))
    assert migrations.frozen_problems(ScriptDirectory(str(directory)), released) == []

    beside = scripts_with(tmp_path / "beside", ("0002_beside", None), ("0002_assistant", "0002_beside"))
    problems = migrations.frozen_problems(ScriptDirectory(str(beside)), released)
    assert f"Revisions must form one chain; heads: {', '.join(sorted([HEAD, '0002_assistant']))}" in problems
    assert "Revision 0002_beside must come after every released revision" in problems
    assert "Revision 0002_assistant reuses the identifier of a retired 0.x baseline" in problems

    removed = scripts_with(tmp_path / "removed")
    for path in (removed / "versions").glob("*.py"):
        path.unlink()
    assert migrations.frozen_problems(ScriptDirectory(str(removed)), released) == [
        f"Released revision {revision} is missing" for revision in released
    ]


def test_freeze_records_new_revisions_and_refuses_changed_ones(tmp_path, monkeypatch):
    directory = scripts_with(tmp_path, ("0002_next", HEAD))
    record = tmp_path / "released.json"
    shutil.copy(migrations.RELEASED, record)
    released = migrations.released()
    monkeypatch.setattr(migrations, "RELEASED", record)
    monkeypatch.setattr(migrations, "scripts", lambda: ScriptDirectory(str(directory)))
    # In chain order, from the first revision.
    chain = [script.revision for script in reversed(list(ScriptDirectory(str(directory)).walk_revisions()))]
    assert chain[-1] == "0002_next"
    assert migrations.freeze() == [revision for revision in chain if revision not in released]
    frozen = json.loads(record.read_text())
    assert list(frozen) == chain
    assert frozen["0002_next"] == migrations.digest(directory / "versions" / "0002_next.py")
    assert migrations.freeze() == []

    with (directory / "versions" / "0002_next.py").open("a") as revision:
        revision.write("# Edited after its release.\n")
    with pytest.raises(Problem, match="Released revision 0002_next changed"):
        migrations.freeze()
    assert json.loads(record.read_text()) == frozen


def with_revisions(monkeypatch, directory):
    """Run the application's migrations from `directory`, as a later release would."""
    original = migrations.configuration

    def configuration(connection):
        config = original(connection)
        config.set_main_option("script_location", str(directory))
        return config

    monkeypatch.setattr(migrations, "configuration", configuration)


def test_an_upgrade_keeps_a_copy_of_the_database_it_changes(tmp_path, monkeypatch, caplog):
    home = tmp_path / "instance"
    copies = InstancePaths(home).upgrade_copies
    store = Store(home)
    store.put("settings", "marker", {"kept": True})
    store.close()
    # Nothing to copy for a new database or one already at the head.
    Store(home).close()
    assert not copies.exists()

    copies.mkdir()
    for stamp in ("20250101T000000Z", "20260101T000000Z", "20260601T000000Z"):
        (copies / f"{stamp}-{HEAD}.sqlite").write_bytes(b"earlier copy")
    before = dump(InstancePaths(home).database)
    with_revisions(monkeypatch, scripts_with(tmp_path, ("0002_next", HEAD)))
    with caplog.at_level(logging.WARNING, logger="duckpad.migrations"):
        Store(home).close()
    assert revision(home) == "0002_next"
    kept = sorted(copies.iterdir())
    # The newest copies stay, the new one last.
    assert [path.name[:16] for path in kept[:2]] == ["20260101T000000Z", "20260601T000000Z"]
    assert kept[2].name.endswith(f"Z-{HEAD}.sqlite")
    assert kept[2].stat().st_mode & 0o777 == 0o600
    assert dump(kept[2]) == before
    assert str(kept[2]) in caplog.text


def dump(database):
    with closing(sqlite3.connect(database)) as db:
        return list(db.iterdump())


def revision(home):
    with closing(sqlite3.connect(InstancePaths(home).database)) as db:
        return db.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def unpack(fixture, directory, home):
    """Unpack the instance of a fixture into `directory`, its paths moved to `home`; return its manifest."""
    staging = directory.parent / f"{directory.name}-staging"
    with tarfile.open(fixture / "backup.tar.gz") as archive:
        manifest = json.load(archive.extractfile("manifest.json"))
        archive.extractall(staging, filter="data")
    (staging / "duckpad").rename(directory)
    shutil.rmtree(staging)
    relocate(directory, manifest["original_home"], home)
    return manifest


def relocate(directory, original, home):
    """Point an instance at `home` instead of `original`, as if it had been created there.

    Duckpad keeps absolute paths: worktree locations in the database, and Git's links between
    a repository and its worktrees. Instances do not move; only these tests move one.
    """
    old, new = str(original), str(home)
    with closing(sqlite3.connect(InstancePaths(directory).database)) as db, db:
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
            for column in [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]:
                db.execute(
                    f'UPDATE "{table}" SET "{column}" = replace("{column}", ?1, ?2) '
                    f'WHERE typeof("{column}") = \'text\' AND instr("{column}", ?1)',
                    (old, new),
                )
    for link in [*directory.glob("worktrees/*/.git"), *directory.glob("projects/*/.git/worktrees/*/gitdir")]:
        link.write_text(link.read_text().replace(old, new))


@pytest.fixture(params=FIXTURES, ids=lambda path: path.name)
def fixture(request, monkeypatch):
    # The fixture's master key is in its instance directory.
    monkeypatch.setattr(sealing, "_environment_keys", None)
    monkeypatch.delenv(sealing.KEY_VARIABLE, raising=False)
    monkeypatch.delenv(sealing.KEY_FILE_VARIABLE, raising=False)
    return request.param


def sign_in(client, account):
    response = client.post(
        "/api/login", json={"username": account["username"], "password": account["password"]}
    )
    assert response.status_code == 200, response.text
    return client


def read(client, path, **options):
    response = client.get(path, **options)
    assert response.status_code == 200, f"{path}: {response.text}"
    return response.json()


def check_upgraded(home, facts, before):
    """Start the application on the instance; check that everything recorded is still there."""
    accounts, project, tokens = facts["accounts"], facts["project"], facts["tokens"]
    app = create_app(home, watch=False, schedule=False)
    with TestClient(app, base_url=BASE) as admin:
        sign_in(admin, accounts["admin"])
        sign_in(TestClient(app, base_url=BASE), accounts["member"])
        # The copy kept before upgrading names the revision the instance was at.
        copies = list(InstancePaths(home).upgrade_copies.glob(f"*-{before}.sqlite"))
        assert len(copies) == (0 if before == HEAD else 1)

        users = {user["username"]: user for user in read(admin, "/api/users")}
        assert users[accounts["service"]["username"]]["auth_method"] == "service"
        assert users[accounts["sso"]["username"]]["auth_method"] == "oidc"
        bearer = {"Authorization": "Bearer " + tokens["full"]}
        assert read(admin, "/api/session", headers=bearer)["username"] == "admin"
        agent = admin.post(
            "/api/agent/tools/list_projects", headers={"Authorization": "Bearer " + tokens["agent"]}, json={}
        )
        assert agent.status_code == 200 and agent.json()["ok"], agent.text
        assert [item["id"] for item in agent.json()["result"]["items"]] == [project["id"]]
        service = {"Authorization": "Bearer " + tokens["service"]}
        assert read(admin, f"/api/jobs/{facts['job']}", headers=service)["project"] == project["id"]

        for worktree in (project["worktree"], project["branch"]):
            snapshot = read(admin, f"/api/worktrees/{worktree}")
            assert {f"nodes/{node}.sql" for node in project["nodes"]} <= snapshot["files"].keys()
            # The project files of an earlier release read through the project format migrations.
            assert snapshot["bundle"] is not None and snapshot["diagnostics"] == [], snapshot["diagnostics"]
        launched = admin.post(f"/api/worktrees/{project['worktree']}/runs", json={"environment": "dev"})
        assert launched.status_code == 200, launched.text
        assert wait_run(app.state.services.store, launched.json(), timeout=120)["status"] == "success"
        runs = {run["id"]: run for run in read(admin, "/api/runs", params={"include_jobs": True})}
        assert {runs[identity]["status"] for identity in facts["runs"].values()} == {"success"}
        assert read(admin, f"/api/runs/{facts['runs']['manual']}")["status"] == "success"
        assert [job["slug"] for job in read(admin, f"/api/projects/{project['id']}/jobs")] == [facts["job"]]
        assert facts["runs"]["job"] in {run["id"] for run in read(admin, f"/api/jobs/{facts['job']}/runs")}
        scenario = facts["scenario"]
        assert [item["slug"] for item in read(admin, f"/api/projects/{project['id']}/scenarios")] == [
            scenario["slug"]
        ]
        (scenario_run,) = read(admin, f"/api/scenarios/{scenario['slug']}/runs")
        assert (scenario_run["id"], scenario_run["status"]) == (scenario["run"], "success")
        assert read(admin, f"/api/run-approvals/{facts['run_approval']}")["status"] == "launched"

        # Sealed secrets open with the instance's key.
        store = app.state.services.store
        connection = store.get("connection", facts["connection"]["id"])
        assert connection["environments"]["dev"]["password"] == facts["connection"]["password"]
        assert (
            app.state.assistant.configuration.get()["providers"][0]["api_key"]
            == facts["assistant"]["api_key"]
        )
        assert read(admin, "/api/sso")["has_secret"]
        assert read(admin, "/api/notification-settings")["smtp"]["has_password"]
        assert read(admin, "/api/ssh-key")["public_key"] == facts["ssh_public_key"]
        # Read past the authorization's expiry, which the account's list of apps hides.
        grants = store.oauth_grants(accounts["member"]["id"])
        assert [store.get("oauth_client", grant["client"])["name"] for grant in grants] == [
            facts["oauth_app"]
        ]
        conversation = read(admin, f"/api/assistant/conversations/{facts['assistant']['conversation']}")
        assert [turn["status"] for turn in conversation["turns"]] == ["complete"]


def recorded(fixture):
    return json.loads((fixture / "instance.json").read_text())


def test_an_instance_of_an_earlier_release_keeps_everything_it_held(fixture, tmp_path):
    home = tmp_path / "instance"
    unpack(fixture, home, home)
    check_upgraded(home, recorded(fixture), revision(home))


def test_a_backup_of_an_earlier_release_restores_then_upgrades(fixture, tmp_path):
    # Repack the fixture as if its instance had lived in this test's directory: restoring
    # requires an instance's original path.
    home, staging = tmp_path / "instance", tmp_path / "staging"
    staging.mkdir()
    manifest = unpack(fixture, staging / "duckpad", home)
    (staging / "manifest.json").write_text(json.dumps({**manifest, "original_home": str(home)}))
    archive = tmp_path / "backup.tar.gz"
    with tarfile.open(archive, "w:gz") as output:
        output.add(staging / "manifest.json", "manifest.json")
        output.add(staging / "duckpad", "duckpad")
    assert backup.restore_backup(archive) == home
    check_upgraded(home, recorded(fixture), revision(home))
