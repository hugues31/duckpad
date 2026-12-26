"""SQLModel persistence with short, thread-local units of work.

Services exchange dictionaries; only explicit models define storage. Unknown
entity kinds cannot be persisted, and there is no generic document table.
Secrets are sealed on write and opened on read (see `sealing`).
"""

import base64
import copy
import json
import math
import threading
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from sqlalchemy import URL, and_, delete, event, func, insert, literal_column, or_, tuple_, update
from sqlalchemy import select as sql_select
from sqlmodel import Session, col, create_engine, select

from . import models as m
from .migrations import upgrade
from .paths import InstancePaths
from .sealing import MasterKeys, sealed_fields, sealed_with
from .util import Problem, dumps, from_now, json_default, now, uid

MODELS = {
    "assistant_conversation": m.AssistantConversation,
    "user": m.User,
    "session": m.LoginSession,
    "api_token": m.APIToken,
    "project": m.Project,
    "worktree": m.Worktree,
    "job": m.Job,
    "scenario": m.Scenario,
    "scenario_run": m.ScenarioRun,
    "connector": m.Connector,
    "connection": m.Connection,
    "environment": m.Environment,
    "conflict": m.Conflict,
    "run": m.Run,
    "artifact": m.Artifact,
    "export_result": m.ExportResult,
    "published_dataset": m.PublishedDataset,
    "settings": m.Setting,
    "ssh_key": m.SSHKey,
    "git_consent": m.GitConsent,
    "git_remote": m.GitRemote,
    "oauth_client": m.OAuthClient,
    "oauth_grant": m.OAuthGrant,
    "oauth_token": m.OAuthToken,
    "oauth_code": m.OAuthCode,
    "run_approval": m.RunApproval,
}
SNAPSHOTS = {"connector": "definition", "conflict": "snapshot", "run": "snapshot", "scenario_run": "snapshot"}
# Kinds whose records can hold secrets.
SEALED_KINDS = ("connection", "settings", "ssh_key")
# Completed runs kept per worktree and environment, besides the ones still referenced.
RUN_RETENTION = 1000
# Scenario runs kept per scenario, rejected and missed triggers included.
SCENARIO_RUN_RETENTION = 500
# How long a Job or scenario `Idempotency-Key`, or a scenario `Webhook-Id`, returns the run it admitted.
IDEMPOTENCY_RETENTION = timedelta(days=7)


# Run snapshot fields that summaries leave out: captured definitions, connection settings and node logs.
SUMMARY_OMITTED = (
    "connections",
    "definitions",
    "node_sql",
    "components",
    "flow",
    "variable_declarations",
    "extensions",
    "nodes",
    "variables",
    "preparation",
)


def summary_columns():
    """The columns of a run summary; SQLite drops captured definitions before Python reads the JSON."""
    return [
        *(col(getattr(m.Run, name)) for name in m.Run.model_fields if name != "snapshot"),
        func.json_remove(m.Run.snapshot, *["$." + k for k in SUMMARY_OMITTED]).label("summary"),
    ]


def run_summary(row):
    return {**json.loads(row["summary"]), **{k: row[k] for k in m.Run.model_fields if k != "snapshot"}}


def reject_unknown_fields(kind, data, fields):
    unknown = data.keys() - fields
    if unknown:
        raise ValueError(f"Unknown {kind} fields: {', '.join(sorted(unknown))}")


def configure_connection(connection, _record):
    # Explicit BEGIN makes DDL and SAVEPOINT rollback transactional on Python
    # 3.11 too, where sqlite3's default transaction mode does not.
    connection.isolation_level = None
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.close()


def compact_json(value):
    """The text of a JSON column: nothing reads its layout, so the C encoder writes it compactly."""
    return json.dumps(value, default=json_default, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def metadata_engine(path, durable=lambda: True):
    """The SQLite engine of an instance.

    `durable` tells, when a transaction begins, whether its commit waits for the disk.
    """
    engine = create_engine(
        URL.create("sqlite", database=str(path)),
        connect_args={"check_same_thread": False, "timeout": 30},
        json_serializer=compact_json,
        hide_parameters=True,
    )

    def begin(connection):
        # A pooled connection keeps its last mode: every transaction states its own.
        # SQLite refuses to change it once the transaction has begun.
        mode = "FULL" if durable() else "NORMAL"
        if connection.info.get("synchronous") != mode:
            connection.exec_driver_sql("PRAGMA synchronous=" + mode)
            connection.info["synchronous"] = mode
        connection.exec_driver_sql("BEGIN")

    event.listen(engine, "connect", configure_connection)
    event.listen(engine, "begin", begin)
    return engine


class Store:
    def __init__(self, home: Path):
        self.home = home.resolve()
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.paths = InstancePaths(self.home)
        self.lock = threading.RLock()
        self.configuration_revision = 0
        self.shared_descriptions_revision = 0
        self.catalog_revision = 0
        self._local = threading.local()
        path = self.paths.database
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
        self.engine = metadata_engine(path, lambda: getattr(self._local, "durable", True))
        try:
            upgrade(self.engine, self.paths.upgrade_copies)
            records = self._sealed_records()
            self.keys = MasterKeys.load(
                self.home,
                {
                    identity
                    for kind, key, record in records
                    for container, field, _ in sealed_fields(kind, key, record)
                    if (identity := sealed_with(container[field]))
                },
            )
            self._reseal(records)
        except BaseException:
            self.engine.dispose()
            raise

    def _sealed_records(self):
        """Every record that can hold secrets, as (kind, key, record), its values still sealed."""
        with self.session() as session:
            return [
                (kind, *self._identified(kind, row, session, sealed=True))
                for kind in SEALED_KINDS
                for row in session.exec(select(MODELS[kind]).order_by(literal_column("rowid"))).all()
            ]

    def _reseal(self, records):
        """Validate stored secrets and reseal them with the first key after a rotation."""
        changed = False
        with self.transaction():
            for kind, key, record in records:
                opened = self._open(kind, key, record)
                if any(
                    (identity := sealed_with(container[field])) and identity != self.keys.primary
                    for container, field, _ in sealed_fields(kind, key, record)
                ):
                    self.put(kind, key, opened)
                    changed = True
        if changed:
            self.compact()

    def compact(self):
        """Rewrite the database and empty its write-ahead log, leaving no deleted page behind.

        Call it outside transactions; it waits for those of other threads.
        """
        with self.lock:
            connection = self.engine.raw_connection()
            try:
                connection.driver_connection.execute("VACUUM")
                connection.driver_connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                connection.close()

    def _open(self, kind, key, record):
        if kind not in SEALED_KINDS:
            return record
        record = copy.deepcopy(record)
        for container, field, location in sealed_fields(kind, key, record):
            container[field] = self.keys.open(container[field], location)
        return record

    def _seal(self, kind, key, record):
        if kind not in SEALED_KINDS:
            return record
        record = copy.deepcopy(record)
        for container, field, location in sealed_fields(kind, key, record):
            container[field] = self.keys.seal(container[field], location)
        return record

    @contextmanager
    def transaction(self, *, durable=True):
        """Commit a metadata operation together; nested operations use savepoints.

        A commit waits for the disk to hold it. Without `durable` it does not: the
        operation survives a stopped process, but an operating system crash or a power
        loss can undo it, together with the non-durable operations before it. The
        database stays consistent either way. A nested operation commits with the
        outermost one.
        """
        with self.lock:
            current = getattr(self._local, "session", None)
            if current is not None:
                with current.begin_nested():
                    yield current
                return
            self._local.durable = durable
            try:
                with Session(self.engine, expire_on_commit=False) as session, session.begin():
                    self._local.session = session
                    try:
                        yield session
                    finally:
                        self._local.session = None
            finally:
                self._local.durable = True

    @contextmanager
    def session(self):
        """Reuse only the calling thread's unit of work, never an HTTP/worker session."""
        current = getattr(self._local, "session", None)
        if current is not None:
            yield current
        else:
            with self.transaction() as session:
                yield session

    @staticmethod
    def _key(kind, key):
        if kind == "git_consent":
            return tuple(key.split("/", 1))
        return key

    def _record(self, kind, row, session):
        return self._identified(kind, row, session)[1]

    def _identified(self, kind, row, session, *, sealed=False):
        """A row's key and record, with its secrets opened unless `sealed`."""
        key = self._identity(kind, row)
        data = self._fields(kind, row, session)
        return key, data if sealed else self._open(kind, key, data)

    @staticmethod
    def _identity(kind, row):
        if kind == "git_consent":
            return f"{row.project}/{row.user}"
        if kind == "ssh_key":
            return row.user
        if kind == "git_remote":
            return row.project
        return row.id

    def _fields(self, kind, row, session):
        data = row.model_dump()
        if kind in SNAPSHOTS:
            data = {**data.pop(SNAPSHOTS[kind]), **data}
        if kind == "worktree" and not data["read_only"]:
            data.pop("read_only")
        if kind == "connector" and data["name"] is None:
            data.pop("name")
        if kind == "user":
            data.pop("username_key")
            issuer, subject = data.pop("oidc_issuer"), data.pop("oidc_subject")
            if issuer is not None:
                data["oidc"] = {"issuer": issuer, "subject": subject}
            data = {key: value for key, value in data.items() if value is not None}
        elif kind == "connection":
            rows = session.exec(
                select(m.ConnectionEnvironment).where(m.ConnectionEnvironment.connection == row.id)
            )
            data["environments"] = {item.environment: item.parameters for item in rows}
        elif kind == "settings":
            return data["value"]
        elif kind == "ssh_key":
            data.pop("user")
        elif kind == "git_remote":
            data.pop("project")
        elif kind in ("session", "export_result"):
            data.pop("id")
            if kind == "session":
                data = {key: value for key, value in data.items() if value is not None}
        return data

    def get(self, kind, key, default=None):
        with self.session() as session:
            if kind == "access":
                if session.get(m.Project, key) is None:
                    return default
                return self._access(key, session)
            row = session.get(MODELS[kind], self._key(kind, key))
            return self._record(kind, row, session) if row is not None else default

    def api_tokens(self, user):
        with self.session() as session:
            rows = session.exec(
                select(m.APIToken).where(m.APIToken.user == user).order_by(m.APIToken.created)
            )
            return [row.model_dump() for row in rows]

    def job_launch(self, job, key):
        with self.session() as session:
            row = session.get(m.JobIdempotency, (job, key))
            return row.model_dump() if row is not None and row.expires > now() else None

    def remember_job_launch(self, data, run):
        """Called in the transaction that first persists a run, before execution starts."""
        with self.session() as session:
            session.exec(delete(m.JobIdempotency).where(m.JobIdempotency.expires <= now()))
            session.add(
                m.JobIdempotency(**data, run=run, expires=from_now(IDEMPOTENCY_RETENTION.total_seconds()))
            )
            session.flush()

    def scenario_launch(self, scenario, source, key):
        """The unexpired admission of a scenario run by a key that `source` sent, or None."""
        with self.session() as session:
            row = session.get(m.ScenarioIdempotency, (scenario, source, key))
            return row.model_dump() if row is not None and row.expires > now() else None

    def remember_scenario_launch(self, data, run):
        """Called in the transaction that first persists a scenario run, before its steps start."""
        with self.session() as session:
            session.exec(delete(m.ScenarioIdempotency).where(m.ScenarioIdempotency.expires <= now()))
            session.add(
                m.ScenarioIdempotency(
                    **data, run=run, expires=from_now(IDEMPOTENCY_RETENTION.total_seconds())
                )
            )
            session.flush()

    def find_api_token(self, token_hash):
        with self.session() as session:
            row = session.exec(select(m.APIToken).where(m.APIToken.hash == token_hash)).first()
            return row.model_dump() if row is not None else None

    def delete_api_tokens(self, user):
        with self.session() as session:
            session.exec(delete(m.APIToken).where(m.APIToken.user == user))

    def oauth_grants(self, user):
        with self.session() as session:
            rows = session.exec(
                select(m.OAuthGrant).where(m.OAuthGrant.user == user).order_by(m.OAuthGrant.created)
            )
            return [row.model_dump() for row in rows]

    def delete_oauth_grants(self, user, client=None):
        """Revoke an account's app authorizations, or only those of one app; their tokens cascade."""
        with self.session() as session:
            query = delete(m.OAuthGrant).where(m.OAuthGrant.user == user)
            if client is not None:
                query = query.where(m.OAuthGrant.client == client)
            session.exec(query)

    def count_oauth_clients(self):
        with self.session() as session:
            return session.exec(select(func.count()).select_from(m.OAuthClient)).one()

    def evict_oauth_client(self):
        """Delete the least recently used app without an authorization; False if every app has one."""
        with self.session() as session:
            oldest = session.exec(
                select(m.OAuthClient.id)
                .where(col(m.OAuthClient.id).not_in(select(m.OAuthGrant.client)))
                .order_by(m.OAuthClient.last_used)
                .limit(1)
            ).first()
            if oldest is None:
                return False
            session.exec(delete(m.OAuthClient).where(m.OAuthClient.id == oldest))
            return True

    def purge_oauth(self, now, idle_since):
        """Delete expired codes, tokens and grants, then apps idle since `idle_since` without a grant."""
        with self.session() as session:
            session.exec(delete(m.OAuthCode).where(m.OAuthCode.expires < now))
            session.exec(delete(m.OAuthToken).where(m.OAuthToken.expires < now))
            session.exec(delete(m.OAuthGrant).where(m.OAuthGrant.expires < now))
            granted = select(m.OAuthGrant.client)
            session.exec(
                delete(m.OAuthClient).where(
                    m.OAuthClient.last_used < idle_since, col(m.OAuthClient.id).not_in(granted)
                )
            )

    def waiting_run_approvals(self, now, requester=None):
        """Run requests that still await a decision, oldest first; optionally those of one account."""
        statement = select(m.RunApproval).where(
            col(m.RunApproval.decision).is_(None), m.RunApproval.expires > now
        )
        if requester is not None:
            statement = statement.where(m.RunApproval.requester == requester)
        with self.session() as session:
            rows = session.exec(statement.order_by(m.RunApproval.created, m.RunApproval.id))
            return [row.model_dump() for row in rows]

    def purge_run_approvals(self, now, kept_since):
        """Delete requests that expired without a decision, and decided ones expired before `kept_since`."""
        with self.session() as session:
            session.exec(
                delete(m.RunApproval).where(
                    or_(
                        and_(col(m.RunApproval.decision).is_(None), m.RunApproval.expires <= now),
                        m.RunApproval.expires <= kept_since,
                    )
                )
            )

    def all(self, kind):
        return [value for _, value in self.items(kind)]

    def items(self, kind):
        """Read entities in stable insertion order, including composite identifiers."""
        with self.session() as session:
            rows = session.exec(select(MODELS[kind]).order_by(literal_column("rowid"))).all()
            return [self._identified(kind, row, session) for row in rows]

    @staticmethod
    def _access(project, session):
        members = session.exec(select(m.ProjectMember).where(m.ProjectMember.project == project))
        grants = session.exec(select(m.ProjectConnection).where(m.ProjectConnection.project == project))
        return {"members": {m.user: m.role for m in members}, "connections": [g.connection for g in grants]}

    def put(self, kind, key, value):
        stored = self._seal(kind, key, value)
        with self.session() as session:
            if kind in ("connection", "connector", "environment", "settings"):
                self.configuration_revision += 1
            if kind in ("connection", "access", "environment"):
                self.shared_descriptions_revision += 1
            if kind == "access":
                reject_unknown_fields(kind, value, {"members", "connections"})
                session.exec(delete(m.ProjectMember).where(m.ProjectMember.project == key))
                session.exec(delete(m.ProjectConnection).where(m.ProjectConnection.project == key))
                for user, role in value["members"].items():
                    session.add(m.ProjectMember(project=key, user=user, role=role))
                for connection in dict.fromkeys(value["connections"]):
                    session.add(m.ProjectConnection(project=key, connection=connection))
            else:
                model = MODELS[kind]
                if kind == "settings":
                    data = {"id": key, "value": stored}
                elif kind == "ssh_key":
                    data = {**stored, "user": key}
                elif kind == "git_remote":
                    data = {**stored, "project": key}
                elif kind == "git_consent":
                    project, user = self._key(kind, key)
                    data = {**stored, "project": project, "user": user}
                else:
                    data = {**stored, "id": key}
                if kind in SNAPSHOTS:
                    field = SNAPSHOTS[kind]
                    data[field] = {k: data.pop(k) for k in list(data) if k not in model.model_fields}
                if kind == "user":
                    data["username_key"] = data["username"].casefold()
                    identity = data.pop("oidc", {})
                    reject_unknown_fields("OIDC identity", identity, {"issuer", "subject"})
                    data.update(oidc_issuer=identity.get("issuer"), oidc_subject=identity.get("subject"))
                if kind == "connection":
                    environments = data.pop("environments")
                reject_unknown_fields(kind, data, model.model_fields.keys())
                # SQLModel table constructors do not validate by default.
                session.merge(model.model_validate(data))
                session.flush()
                if kind == "connection":
                    session.exec(
                        delete(m.ConnectionEnvironment).where(m.ConnectionEnvironment.connection == key)
                    )
                    for environment, parameters in environments.items():
                        session.add(
                            m.ConnectionEnvironment(
                                connection=key, environment=environment, parameters=parameters
                            )
                        )
            session.flush()
        return value

    def delete(self, kind, key):
        with self.session() as session:
            if kind in ("connection", "connector", "environment", "settings"):
                self.configuration_revision += 1
            if kind in ("connection", "environment", "project"):
                self.shared_descriptions_revision += 1
                self.catalog_revision += 1
            row = session.get(MODELS[kind], self._key(kind, key))
            if row is not None:
                session.delete(row)
            session.flush()

    def find_user(self, username):
        with self.session() as session:
            row = session.exec(select(m.User).where(m.User.username_key == username.casefold())).first()
            return self._record("user", row, session) if row else None

    def find_oidc_user(self, issuer, subject):
        with self.session() as session:
            row = session.exec(
                select(m.User).where(m.User.oidc_issuer == issuer, m.User.oidc_subject == subject)
            ).first()
            return self._record("user", row, session) if row else None

    def purge_sessions(self, now):
        with self.session() as session:
            session.exec(delete(m.LoginSession).where(m.LoginSession.expires < now))

    def visible_projects(self, user):
        """Projects an account can open, with its project role, in one query and creation order."""
        with self.session() as session:
            if user["role"] == "admin":
                rows = session.exec(select(m.Project).order_by(literal_column("rowid")))
                return [{**self._record("project", row, session), "role": "admin"} for row in rows]
            rows = session.exec(
                select(m.Project, m.ProjectMember.role)
                .join(m.ProjectMember, m.ProjectMember.project == m.Project.id)
                .where(m.ProjectMember.user == user["id"])
                .order_by(literal_column("project.rowid"))
            )
            return [{**self._record("project", row, session), "role": role} for row, role in rows]

    def run_status(self, run_id):
        """A run's status without loading its snapshot, or None when it no longer exists."""
        with self.session() as session:
            return session.exec(select(m.Run.status).where(m.Run.id == run_id)).first()

    def scenario_run_status(self, run_id):
        """A scenario run's status without loading its snapshot, or None when it no longer exists."""
        with self.session() as session:
            return session.exec(select(m.ScenarioRun.status).where(m.ScenarioRun.id == run_id)).first()

    def runs_with_statuses(self, statuses):
        with self.session() as session:
            rows = session.exec(select(m.Run).where(m.Run.status.in_(statuses)))
            return [self._record("run", row, session) for row in rows]

    def latest_project_runs(self, projects):
        """Bounded dashboard metadata; never load captured SQL or connection snapshots."""
        if not projects:
            return {}
        latest = (
            sql_select(
                col(m.Run.project),
                col(m.Run.id),
                col(m.Run.status),
                col(m.Run.started),
                col(m.Run.environment),
                func.row_number()
                .over(
                    partition_by=col(m.Run.project),
                    order_by=[col(m.Run.started).desc(), col(m.Run.id).desc()],
                )
                .label("rank"),
            )
            .where(col(m.Run.project).in_(projects))
            .subquery()
        )
        with self.session() as session:
            rows = session.execute(sql_select(latest).where(latest.c.rank == 1)).mappings()
            return {
                row["project"]: {key: row[key] for key in ("id", "status", "started", "environment")}
                for row in rows
            }

    def worktrees(self, project):
        with self.session() as session:
            rows = session.exec(
                select(m.Worktree).where(m.Worktree.project == project).order_by(literal_column("rowid"))
            )
            return [self._record("worktree", row, session) for row in rows]

    def connection_summaries(self, project):
        """Granted connection labels, without loading any encrypted parameters."""
        with self.session() as session:
            rows = session.exec(
                select(m.Connection.id, m.Connection.name, m.Connection.connector)
                .join(m.ProjectConnection, m.ProjectConnection.connection == m.Connection.id)
                .where(m.ProjectConnection.project == project)
                .order_by(literal_column("connection.rowid"))
            )
            return [dict(zip(("id", "name", "connector"), row, strict=True)) for row in rows]

    def jobs(self, project):
        with self.session() as session:
            return [
                self._record("job", row, session)
                for row in session.exec(
                    select(m.Job).where(m.Job.project == project).order_by(literal_column("rowid"))
                )
            ]

    def published_datasets(self, project=None):
        """Published datasets of one project, or of the instance, by name."""
        with self.session() as session:
            query = select(m.PublishedDataset)
            if project is not None:
                query = query.where(m.PublishedDataset.project == project)
            rows = session.exec(query.order_by(func.lower(m.PublishedDataset.name), m.PublishedDataset.id))
            return [self._record("published_dataset", row, session) for row in rows]

    def verified_answers(self, dataset=None):
        """What the last check of each query found and read, by query, or by dataset then query."""
        answer = m.VerifiedAnswer
        query = select(answer.dataset, answer.query, answer.state, answer.read)
        if dataset is not None:
            query = query.where(answer.dataset == dataset)
        result = {}
        with self.session() as session:
            for owner, key, state, read in session.exec(query):
                result.setdefault(owner, {})[key] = {**state, "read": read}
        return result if dataset is None else result.get(dataset, {})

    def verified_reference(self, dataset, query):
        """The rows someone verified for a query on this instance, or None."""
        with self.session() as session:
            row = session.get(m.VerifiedAnswer, (dataset, query))
            return row.reference if row is not None else None

    def put_verified_answer(self, dataset, query, *, state, read, reference):
        with self.session() as session:
            session.merge(
                m.VerifiedAnswer(dataset=dataset, query=query, state=state, read=read, reference=reference)
            )
            session.flush()

    def delete_verified_answers(self, dataset, queries):
        with self.session() as session:
            answer = m.VerifiedAnswer
            session.exec(delete(answer).where(answer.dataset == dataset, col(answer.query).in_(queries)))

    def scenarios(self, project=None):
        statement = select(m.Scenario).order_by(literal_column("rowid"))
        if project is not None:
            statement = statement.where(m.Scenario.project == project)
        with self.session() as session:
            return [self._record("scenario", row, session) for row in session.exec(statement)]

    def scenario_runs(self, scenario, limit=50, cursor=None):
        statement = select(m.ScenarioRun).where(m.ScenarioRun.scenario == scenario)
        if cursor:
            started, identity = self.decode_cursor(cursor)
            statement = statement.where(
                or_(
                    m.ScenarioRun.started < started,
                    and_(m.ScenarioRun.started == started, m.ScenarioRun.id < identity),
                )
            )
        statement = statement.order_by(m.ScenarioRun.started.desc(), m.ScenarioRun.id.desc()).limit(limit)
        with self.session() as session:
            return [self._record("scenario_run", row, session) for row in session.exec(statement)]

    def scenario_runs_with_statuses(self, statuses):
        with self.session() as session:
            rows = session.exec(select(m.ScenarioRun).where(m.ScenarioRun.status.in_(statuses)))
            return [self._record("scenario_run", row, session) for row in rows]

    def rejected_delivery(self, scenario, delivery):
        """The record of a webhook delivery's refusals, which its retries update."""
        trigger = m.ScenarioRun.snapshot["trigger"]
        with self.session() as session:
            row = session.exec(
                select(m.ScenarioRun).where(
                    m.ScenarioRun.scenario == scenario,
                    m.ScenarioRun.status == "rejected",
                    trigger["source"].as_string() == "webhook",
                    trigger["delivery"].as_string() == delivery,
                )
            ).first()
            return self._record("scenario_run", row, session) if row else None

    def prune_scenario_runs(self, scenario, keep=SCENARIO_RUN_RETENTION):
        # A key retried after its run left the most recent ones must still find it.
        with self.session() as session:
            old = (
                select(m.ScenarioRun.id)
                .where(m.ScenarioRun.scenario == scenario)
                .order_by(m.ScenarioRun.started.desc(), m.ScenarioRun.id.desc())
                .offset(keep)
            )
            session.exec(
                delete(m.ScenarioRun).where(
                    col(m.ScenarioRun.id).in_(old),
                    m.ScenarioRun.status.not_in(("running", "canceling")),
                    col(m.ScenarioRun.id).not_in(
                        select(m.ScenarioIdempotency.run).where(m.ScenarioIdempotency.expires > now())
                    ),
                )
            )

    def find_worktree(self, project, branch):
        with self.session() as session:
            row = session.exec(
                select(m.Worktree).where(m.Worktree.project == project, m.Worktree.branch == branch)
            ).first()
            return self._record("worktree", row, session) if row else None

    def conflicts(self, worktree):
        with self.session() as session:
            rows = session.exec(
                select(m.Conflict).where(m.Conflict.worktree == worktree).order_by(literal_column("rowid"))
            )
            return [self._record("conflict", row, session) for row in rows]

    def has_conflicts(self, worktree):
        with self.session() as session:
            return (
                session.exec(select(m.Conflict.id).where(m.Conflict.worktree == worktree).limit(1)).first()
                is not None
            )

    def artifacts(self, *, project=None, worktree=None):
        if project is None and worktree is None:
            raise ValueError("Specify a project or worktree for artifact lookup")
        statement = select(m.Artifact)
        if project is not None:
            statement = statement.where(m.Artifact.project == project)
        if worktree is not None:
            statement = statement.where(m.Artifact.worktree == worktree)
        with self.session() as session:
            return [self._record("artifact", row, session) for row in session.exec(statement)]

    def delete_git_consents(self, project):
        with self.session() as session:
            session.exec(delete(m.GitConsent).where(m.GitConsent.project == project))

    def runs(self, user, worktree=None, include_jobs=False, limit=None, *, cursor=None, summary=False):
        with self.session() as session:
            statement = sql_select(*summary_columns()) if summary else select(m.Run)
            if cursor:
                started, identity = self.decode_cursor(cursor)
                statement = statement.where(
                    or_(m.Run.started < started, and_(m.Run.started == started, m.Run.id < identity))
                )
            if user["role"] != "admin":
                statement = statement.join(m.ProjectMember, m.ProjectMember.project == m.Run.project).where(
                    m.ProjectMember.user == user["id"]
                )
            if worktree:
                condition = m.Run.worktree == worktree
                if include_jobs:
                    tree = session.get(m.Worktree, worktree)
                    if tree:
                        condition = or_(
                            condition,
                            and_(
                                m.Run.project == tree.project, m.Run.snapshot["trigger"].as_string() == "job"
                            ),
                        )
                statement = statement.where(condition)
            statement = statement.order_by(m.Run.started.desc(), m.Run.id.desc())
            if limit is not None:
                statement = statement.limit(limit)
            if summary:
                return [run_summary(row) for row in session.execute(statement).mappings()]
            rows = session.exec(statement)
            return [self._record("run", row, session) for row in rows]

    def latest_runs(self, worktrees):
        """The latest run of each worktree, as `runs(summary=True)` returns it, with its variables
        and the status of each node: one bounded query that never reads node logs or captured
        definitions, whatever the number of worktrees.
        """
        if not worktrees:
            return {}
        ranked = (
            sql_select(
                col(m.Run.id),
                func.row_number()
                .over(
                    partition_by=col(m.Run.worktree),
                    order_by=[col(m.Run.started).desc(), col(m.Run.id).desc()],
                )
                .label("rank"),
            )
            .where(col(m.Run.worktree).in_(worktrees))
            .subquery()
        )
        nodes = func.json_each(m.Run.snapshot, "$.nodes").table_valued("value").alias("nodes")
        statuses = (
            sql_select(func.json_group_array(func.json_extract(nodes.c.value, "$.status")))
            .select_from(nodes)
            .correlate(m.Run)
            .scalar_subquery()
        )
        statement = sql_select(
            *summary_columns(),
            statuses.label("node_statuses"),
            func.json_extract(m.Run.snapshot, "$.variables").label("variables"),
        ).where(col(m.Run.id).in_(sql_select(ranked.c.id).where(ranked.c.rank == 1)))
        with self.session() as session:
            return {
                row["worktree"]: {
                    **run_summary(row),
                    "node_statuses": json.loads(row["node_statuses"]),
                    "variables": json.loads(row["variables"] or "{}"),
                }
                for row in session.execute(statement).mappings()
            }

    @staticmethod
    def decode_cursor(cursor):
        try:
            started, identity = json.loads(base64.urlsafe_b64decode(cursor))
            if not isinstance(started, str) or not isinstance(identity, str):
                raise ValueError
        except (ValueError, TypeError, UnicodeError) as error:
            raise Problem("Invalid run cursor", 422) from error
        return started, identity

    @staticmethod
    def run_cursor(run):
        return base64.urlsafe_b64encode(dumps([run["started"], run["id"]]).encode()).decode()

    def node_duration_estimates(self, worktree, environment):
        """Latest successful node timings from a bounded, environment-local history.

        Partition summaries are not timings of single executions. Read only the
        snapshots: estimates do not need decrypted connection settings.
        """
        estimates = {}
        with self.session() as session:
            statement = (
                select(m.Run.snapshot)
                .where(m.Run.worktree == worktree, m.Run.environment == environment)
                .order_by(m.Run.started.desc(), m.Run.id.desc())
                .limit(20)
            )
            for snapshot in session.exec(statement):
                for key, state in snapshot.get("nodes", {}).items():
                    # A kept result carries the timing of the run that computed it.
                    duration = (state.get("kept") or {}).get("duration", state.get("duration"))
                    if (
                        key not in estimates
                        and state.get("status") == "success"
                        and not state.get("partitioned")
                        and isinstance(duration, (int, float))
                        and math.isfinite(duration)
                        and duration > 0
                    ):
                        estimates[key] = duration
        return estimates

    def test_history(self, worktree, environment, node, limit=10):
        """Recent executions of this node's tests, including failures without published outputs."""
        state = m.Run.snapshot["nodes"][node]
        results = func.json_each(state["results"]).table_valued("key", "value").alias("results")
        has_tests = (
            sql_select(1)
            .select_from(results)
            .where(func.json_extract(results.c.value, "$.origin.kind") == "test")
            .correlate(m.Run)
            .exists()
        )
        statement = (
            sql_select(col(m.Run.id), col(m.Run.started), state.label("state"))
            .where(
                m.Run.worktree == worktree,
                m.Run.environment == environment,
                state["status"].as_string().not_in(("pending", "running")),
                has_tests,
            )
            .order_by(m.Run.started.desc(), m.Run.id.desc())
            .limit(max(1, min(limit, 50)))
        )
        with self.session() as session:
            return [
                {
                    "run": identity,
                    "started": started,
                    "results": [r for r in value.get("results", []) if r["origin"]["kind"] == "test"],
                }
                for identity, started, value in session.execute(statement)
            ]

    def prune_runs(self, worktree, environment, *, keep=RUN_RETENTION, slack=0, protected=()):
        """Keep recent runs and the evidence still used by results, exports, manifests or Job launches.

        The limit counts completed runs per worktree/environment; referenced runs and
        unfinished runs are exempt. Nothing expires until more than `keep + slack` exist.
        Cascades remove attempts and obsolete manifests.
        No artifact file is removed here: every artifact owner is protected.
        """
        keep = max(1, int(keep))
        with self.transaction() as session:
            rows = list(
                session.exec(
                    select(m.Run.id)
                    .where(
                        m.Run.worktree == worktree,
                        m.Run.environment == environment,
                        m.Run.status.not_in(("preparing", "running", "canceling")),
                    )
                    .order_by(m.Run.started.desc(), m.Run.id.desc())
                )
            )
            if len(rows) <= keep + slack:
                return 0
            candidates = set(rows[keep:])
            retained = set(protected) | set(rows[:keep])
            # A Job launch retried with its idempotency key must still find its run.
            retained.update(session.exec(select(m.JobIdempotency.run)))
            retained.update(session.exec(select(m.Artifact.run).where(m.Artifact.worktree == worktree)))
            retained.update(
                session.exec(select(m.ExportResult.run).where(m.ExportResult.worktree == worktree))
            )
            for state in session.exec(
                select(m.PartitionResult.state).where(m.PartitionResult.worktree == worktree)
            ):
                retained.update(value.get("run") for value in state.values() if isinstance(value, dict))
            # The latest manifest remains the current key list even if no run retained outputs.
            manifests = list(
                session.exec(
                    select(m.PartitionManifest)
                    .where(
                        m.PartitionManifest.worktree == worktree,
                    )
                    .order_by(col(m.PartitionManifest.created).desc())
                )
            )
            latest = set()
            for manifest in manifests:
                key = manifest.environment
                if key not in latest:
                    retained.add(manifest.run)
                    latest.add(key)
            # A reused manifest may be owned by a much older run than its consumers.
            owners = {manifest.id: manifest.run for manifest in manifests}
            references = dict(
                session.exec(
                    select(m.Run.id, m.Run.snapshot["partitions"]["manifest"].as_string()).where(
                        m.Run.worktree == worktree
                    )
                ).all()
            )
            pending = set(references) - candidates | retained
            while pending:
                owner = owners.get(references.get(pending.pop()))
                if owner and owner not in retained:
                    retained.add(owner)
                    pending.add(owner)
            removed = candidates - retained
            for identity in removed:
                session.exec(delete(m.Run).where(m.Run.id == identity))
            return len(removed)

    def previous_outputs(self, worktree, environment, node, run_id):
        """The node's outputs in the latest successful run before `run_id`, with that run's id."""
        current = self.get("run", run_id)
        if not current:
            return None
        return self.latest_outputs(worktree, environment, node, before=current["started"])

    def latest_outputs(self, worktree, environment, node, *, before=None, limit: int | None = 100):
        """The node's outputs in its latest successful run, started before `before` when given.

        Only the latest `limit` runs are read: an older comparison is not worth scanning every
        run record. None reads every run that retention kept.
        """
        with self.session() as session:
            statement = (
                select(m.Run)
                .where(
                    m.Run.worktree == worktree,
                    m.Run.environment == environment,
                    *([m.Run.started < before] if before is not None else []),
                )
                .order_by(m.Run.started.desc(), m.Run.id.desc())
                .limit(limit)
            )
            for run in session.exec(statement):
                state = run.snapshot.get("nodes", {}).get(node, {})
                if state.get("status") == "success" and state.get("outputs"):
                    return {"run": run.id, "outputs": state["outputs"]}
        return None

    def latest_node_run(self, worktree, environment, node, *, dataset=None, limit=100):
        """The latest finished run that includes a node, or None.

        With `dataset`, a (port, result generation) pair, only a successful run counts whose
        node computed or kept that generation.
        """
        with self.session() as session:
            statement = (
                select(m.Run)
                .where(
                    m.Run.worktree == worktree,
                    m.Run.environment == environment,
                    col(m.Run.status).not_in(("preparing", "running", "canceling")),
                )
                .order_by(col(m.Run.started).desc(), col(m.Run.id).desc())
                .limit(limit)
            )
            for run in session.exec(statement):
                state = run.snapshot.get("nodes", {}).get(node)
                if state is None:
                    continue
                if dataset is not None:
                    port, generation = dataset
                    output = state.get("outputs", {}).get(port, {})
                    if run.status != "success" or output.get("id") != generation:
                        continue
                return self._record("run", run, session)
        return None

    def shared_descriptions_for_connections(self, connections):
        """Every shared description belonging to these connections, in one query."""
        refs = list(dict.fromkeys(connections))
        if not refs:
            return []
        with self.session() as session:
            rows = session.exec(
                select(m.SharedDescription).where(col(m.SharedDescription.connection).in_(refs))
            )
            return [row.model_dump() for row in rows]

    def shared_description_counts(self):
        """Connection ID -> number of shared descriptions kept with that connection."""
        with self.session() as session:
            rows = session.exec(
                select(m.SharedDescription.connection, func.count()).group_by(m.SharedDescription.connection)
            )
            return {connection: int(count) for connection, count in rows}

    def shared_description_history(
        self,
        connection,
        *,
        resource_kind=None,
        schema_name=None,
        resource_name=None,
        limit=100,
    ):
        """History of shared description changes, newest first."""
        statement = select(m.SharedDescriptionHistory).where(
            m.SharedDescriptionHistory.connection == connection
        )
        if resource_kind is not None:
            statement = statement.where(m.SharedDescriptionHistory.resource_kind == resource_kind)
        if schema_name is not None:
            statement = statement.where(m.SharedDescriptionHistory.schema_name == schema_name)
        if resource_name is not None:
            statement = statement.where(m.SharedDescriptionHistory.resource_name == resource_name)
        statement = statement.order_by(
            m.SharedDescriptionHistory.changed_at.desc(),
            m.SharedDescriptionHistory.id.desc(),
        ).limit(max(1, min(limit, 500)))
        with self.session() as session:
            return [row.model_dump() for row in session.exec(statement)]

    def save_shared_descriptions(
        self,
        connection,
        resource_kind,
        schema_name,
        resource_name,
        entries,
        *,
        author_id,
        author_name,
    ):
        """Upsert or clear shared descriptions for one resource and record every change in history.

        `entries` is an iterable of `(target_kind, column_name, text)` or
        `(target_kind, column_name, text, expected)` tuples. Unchanged texts
        write no row and no history entry. Returns whether any entry changed.
        """
        return (
            self.save_shared_descriptions_batch(
                connection,
                [(resource_kind, schema_name, resource_name, entries)],
                author_id=author_id,
                author_name=author_name,
            )
            > 0
        )

    def shared_descriptions_for_resource(self, connection, resource_kind, schema_name, resource_name):
        """All shared description rows for one table/view or storage file."""
        with self.session() as session:
            rows = session.exec(
                select(m.SharedDescription).where(
                    m.SharedDescription.connection == connection,
                    m.SharedDescription.resource_kind == resource_kind,
                    m.SharedDescription.schema_name == schema_name,
                    m.SharedDescription.resource_name == resource_name,
                )
            )
            return [row.model_dump() for row in rows]

    def database_comments_for_resource(self, connection, environment, schema_name, table_name):
        """Cached database comments for one table or view in `environment`."""
        if not environment:
            return []
        with self.session() as session:
            rows = session.exec(
                select(m.DatabaseComment).where(
                    m.DatabaseComment.connection == connection,
                    m.DatabaseComment.environment == environment,
                    m.DatabaseComment.schema_name == schema_name,
                    m.DatabaseComment.table_name == table_name,
                )
            )
            return [row.model_dump() for row in rows]

    def database_comments_for_connections(self, connections, environment):
        """Cached database comments of these connections in one environment."""
        refs = list(dict.fromkeys(connections))
        if not refs:
            return []
        with self.session() as session:
            rows = session.exec(
                select(m.DatabaseComment).where(
                    col(m.DatabaseComment.connection).in_(refs),
                    m.DatabaseComment.environment == environment,
                )
            )
            return [row.model_dump() for row in rows]

    def replace_table_database_comments(
        self, connection, environment, schema_name, table_name, table_comment, column_comments
    ):
        """Replace cached comments for one attached table/view; no-op when unchanged."""
        desired = {}
        if isinstance(table_comment, str) and table_comment.strip():
            desired[("resource", "")] = table_comment.strip()
        for name, text in (column_comments or {}).items():
            if isinstance(text, str) and text.strip():
                desired[("column", str(name))] = text.strip()
        with self.transaction() as session:
            if (
                session.get(m.Connection, connection) is None
                or session.get(m.Environment, environment) is None
            ):
                return False
            existing_rows = list(
                session.exec(
                    select(m.DatabaseComment).where(
                        m.DatabaseComment.connection == connection,
                        m.DatabaseComment.environment == environment,
                        m.DatabaseComment.schema_name == schema_name,
                        m.DatabaseComment.table_name == table_name,
                    )
                )
            )
            current = {(row.target_kind, row.column_name): row.comment for row in existing_rows}
            if current == desired:
                return False
            session.exec(
                delete(m.DatabaseComment).where(
                    m.DatabaseComment.connection == connection,
                    m.DatabaseComment.environment == environment,
                    m.DatabaseComment.schema_name == schema_name,
                    m.DatabaseComment.table_name == table_name,
                )
            )
            stamp = now()
            for (target_kind, column_name), comment in desired.items():
                session.add(
                    m.DatabaseComment(
                        connection=connection,
                        environment=environment,
                        schema_name=schema_name,
                        table_name=table_name,
                        target_kind=target_kind,
                        column_name=column_name,
                        comment=comment,
                        observed_at=stamp,
                    )
                )
            self.shared_descriptions_revision += 1
        return True

    def replace_database_comments(self, connection, environment, comments_by_table, *, tables=None):
        """Replace cached comments for an attached database in one environment.

        When `tables` is None, every table of the database was listed and stale entries for
        dropped tables are removed. When `tables` is given (a truncated listing), only the listed
        `(schema, table)` pairs are refreshed.
        """
        desired = {}
        for (schema_name, table_name), entry in comments_by_table.items():
            table_comment = entry.get("table", "") if isinstance(entry, dict) else ""
            if isinstance(table_comment, str) and table_comment.strip():
                desired[(schema_name, table_name, "resource", "")] = table_comment.strip()
            for column_name, text in (entry.get("columns") or {}).items():
                if isinstance(text, str) and text.strip():
                    desired[(schema_name, table_name, "column", str(column_name))] = text.strip()
        with self.transaction() as session:
            if (
                session.get(m.Connection, connection) is None
                or session.get(m.Environment, environment) is None
            ):
                return False
            if tables is None:
                existing_rows = list(
                    session.exec(
                        select(m.DatabaseComment).where(
                            m.DatabaseComment.connection == connection,
                            m.DatabaseComment.environment == environment,
                        )
                    )
                )
                current = {
                    (r.schema_name, r.table_name, r.target_kind, r.column_name): r.comment
                    for r in existing_rows
                }
                if current == desired:
                    return False
                session.exec(
                    delete(m.DatabaseComment).where(
                        m.DatabaseComment.connection == connection,
                        m.DatabaseComment.environment == environment,
                    )
                )
            else:
                listed = set(tables)
                desired = {k: v for k, v in desired.items() if (k[0], k[1]) in listed}
                existing_rows = [
                    r
                    for r in session.exec(
                        select(m.DatabaseComment).where(
                            m.DatabaseComment.connection == connection,
                            m.DatabaseComment.environment == environment,
                        )
                    )
                    if (r.schema_name, r.table_name) in listed
                ]
                current = {
                    (r.schema_name, r.table_name, r.target_kind, r.column_name): r.comment
                    for r in existing_rows
                }
                if current == desired:
                    return False
                for row in existing_rows:
                    session.delete(row)
                session.flush()
            stamp = now()
            for (schema_name, table_name, target_kind, column_name), comment in desired.items():
                session.add(
                    m.DatabaseComment(
                        connection=connection,
                        environment=environment,
                        schema_name=schema_name,
                        table_name=table_name,
                        target_kind=target_kind,
                        column_name=column_name,
                        comment=comment,
                        observed_at=stamp,
                    )
                )
            self.shared_descriptions_revision += 1
        return True

    def projects_with_connection(self, connection):
        """Projects granted `connection`, in creation order."""
        with self.session() as session:
            rows = session.exec(
                select(m.Project)
                .join(m.ProjectConnection, m.ProjectConnection.project == m.Project.id)
                .where(m.ProjectConnection.connection == connection)
                .order_by(literal_column("project.rowid"))
            )
            return [self._record("project", row, session) for row in rows]

    def clear_catalog_environment(self, *, except_id=None, session=None):
        """Unset `feeds_catalog` on all environments except `except_id` inside the active transaction."""

        def _clear(active):
            statement = update(m.Environment).where(col(m.Environment.feeds_catalog).is_(True))
            if except_id is not None:
                statement = statement.where(m.Environment.id != except_id)
            active.exec(statement.values(feeds_catalog=False))
            active.flush()

        if session is not None:
            _clear(session)
        else:
            with self.transaction() as active:
                _clear(active)
        self.configuration_revision += 1
        self.catalog_revision += 1

    def catalog_connection_states(self, connections, environment):
        """Cached refresh state for each connection in `environment`."""
        refs = list(dict.fromkeys(connections))
        if not refs or not environment:
            return {}
        with self.session() as session:
            rows = session.exec(
                select(m.CatalogConnectionState).where(
                    col(m.CatalogConnectionState.connection).in_(refs),
                    m.CatalogConnectionState.environment == environment,
                )
            )
            return {row.connection: row.model_dump() for row in rows}

    def catalog_table(self, connection, environment, schema_name, table_name):
        """One cached table/view row by primary key, or None."""
        if not environment:
            return None
        with self.session() as session:
            row = session.get(m.CatalogTable, (connection, environment, schema_name, table_name))
            return row.model_dump() if row is not None else None

    def catalog_tables_for_connections(self, connections, environment):
        """Cached tables and views of `connections` in `environment`."""
        refs = list(dict.fromkeys(connections))
        if not refs or not environment:
            return []
        with self.session() as session:
            rows = session.execute(
                sql_select(
                    col(m.CatalogTable.connection),
                    col(m.CatalogTable.environment),
                    col(m.CatalogTable.schema_name),
                    col(m.CatalogTable.table_name),
                    col(m.CatalogTable.is_view),
                    col(m.CatalogTable.observed_at),
                )
                .where(
                    col(m.CatalogTable.connection).in_(refs),
                    col(m.CatalogTable.environment) == environment,
                )
                .order_by(
                    col(m.CatalogTable.connection),
                    col(m.CatalogTable.schema_name),
                    col(m.CatalogTable.table_name),
                )
            )
            return [
                {
                    "connection": connection,
                    "environment": env_id,
                    "schema_name": schema_name,
                    "table_name": table_name,
                    "is_view": bool(is_view),
                    "observed_at": observed_at,
                }
                for connection, env_id, schema_name, table_name, is_view, observed_at in rows
            ]

    def catalog_columns_for_connections(self, connections, environment):
        """Cached columns of `connections` in `environment`, ordered by resource and ordinal."""
        refs = list(dict.fromkeys(connections))
        if not refs or not environment:
            return []
        with self.session() as session:
            rows = session.execute(
                sql_select(
                    col(m.CatalogColumn.connection),
                    col(m.CatalogColumn.environment),
                    col(m.CatalogColumn.resource_kind),
                    col(m.CatalogColumn.schema_name),
                    col(m.CatalogColumn.resource_name),
                    col(m.CatalogColumn.column_name),
                    col(m.CatalogColumn.ordinal),
                    col(m.CatalogColumn.data_type),
                    col(m.CatalogColumn.observed_at),
                )
                .where(
                    col(m.CatalogColumn.connection).in_(refs),
                    col(m.CatalogColumn.environment) == environment,
                )
                .order_by(
                    col(m.CatalogColumn.connection),
                    col(m.CatalogColumn.resource_kind),
                    col(m.CatalogColumn.schema_name),
                    col(m.CatalogColumn.resource_name),
                    col(m.CatalogColumn.ordinal),
                )
            )
            return [
                {
                    "connection": connection,
                    "environment": env_id,
                    "resource_kind": resource_kind,
                    "schema_name": schema_name,
                    "resource_name": resource_name,
                    "column_name": column_name,
                    "ordinal": ordinal,
                    "data_type": data_type,
                    "observed_at": observed_at,
                }
                for (
                    connection,
                    env_id,
                    resource_kind,
                    schema_name,
                    resource_name,
                    column_name,
                    ordinal,
                    data_type,
                    observed_at,
                ) in rows
            ]

    def catalog_columns_for_resource(
        self, connection, environment, resource_kind, schema_name, resource_name
    ):
        """Cached columns of a single table or storage file in ordinal order."""
        if not environment:
            return []
        with self.session() as session:
            rows = session.exec(
                select(m.CatalogColumn)
                .where(
                    m.CatalogColumn.connection == connection,
                    m.CatalogColumn.environment == environment,
                    m.CatalogColumn.resource_kind == resource_kind,
                    m.CatalogColumn.schema_name == schema_name,
                    m.CatalogColumn.resource_name == resource_name,
                )
                .order_by(m.CatalogColumn.ordinal)
            )
            return [row.model_dump() for row in rows]

    def catalog_column_counts(self, connections, environment):
        """`(connection, resource_kind, schema_name, resource_name) -> column count` via SQL GROUP BY."""
        refs = list(dict.fromkeys(connections))
        if not refs or not environment:
            return {}
        with self.session() as session:
            rows = session.execute(
                sql_select(
                    col(m.CatalogColumn.connection),
                    col(m.CatalogColumn.resource_kind),
                    col(m.CatalogColumn.schema_name),
                    col(m.CatalogColumn.resource_name),
                    func.count(),
                )
                .where(
                    col(m.CatalogColumn.connection).in_(refs),
                    col(m.CatalogColumn.environment) == environment,
                )
                .group_by(
                    col(m.CatalogColumn.connection),
                    col(m.CatalogColumn.resource_kind),
                    col(m.CatalogColumn.schema_name),
                    col(m.CatalogColumn.resource_name),
                )
            )
            return {(conn, kind, schema, name): int(count) for conn, kind, schema, name, count in rows}

    def save_catalog_database_schema(
        self, connection, environment, tables, columns_by_table, *, truncated=False
    ):
        """Persist a database connection's refreshed table list and columns in one transaction."""
        stamp = now()
        with self.transaction() as session:
            if (
                session.get(m.Connection, connection) is None
                or session.get(m.Environment, environment) is None
            ):
                return None
            state = m.CatalogConnectionState(
                connection=connection,
                environment=environment,
                refreshed_at=stamp,
                truncated=bool(truncated),
                last_error=None,
                last_error_at=None,
            )
            session.merge(state)
            session.exec(
                delete(m.CatalogTable).where(
                    m.CatalogTable.connection == connection,
                    m.CatalogTable.environment == environment,
                )
            )
            seen_tables: set[tuple[str, str]] = set()
            table_rows = []
            for item in tables:
                key = (str(item["schema"]), str(item["name"]))
                if key in seen_tables:
                    continue
                seen_tables.add(key)
                table_rows.append(
                    {
                        "connection": connection,
                        "environment": environment,
                        "schema_name": key[0],
                        "table_name": key[1],
                        "is_view": bool(item.get("view", False)),
                        "observed_at": stamp,
                    }
                )
            if table_rows:
                session.execute(insert(m.CatalogTable), table_rows)
            if columns_by_table is None:
                if not truncated:
                    existing_pairs = set(
                        session.execute(
                            sql_select(
                                col(m.CatalogColumn.schema_name),
                                col(m.CatalogColumn.resource_name),
                            )
                            .where(
                                col(m.CatalogColumn.connection) == connection,
                                col(m.CatalogColumn.environment) == environment,
                                col(m.CatalogColumn.resource_kind) == "table",
                            )
                            .distinct()
                        ).all()
                    )
                    dropped = list(existing_pairs - seen_tables)
                    for start in range(0, len(dropped), 400):
                        chunk = dropped[start : start + 400]
                        session.exec(
                            delete(m.CatalogColumn).where(
                                m.CatalogColumn.connection == connection,
                                m.CatalogColumn.environment == environment,
                                m.CatalogColumn.resource_kind == "table",
                                tuple_(
                                    col(m.CatalogColumn.schema_name),
                                    col(m.CatalogColumn.resource_name),
                                ).in_(chunk),
                            )
                        )
            else:
                if not truncated:
                    session.exec(
                        delete(m.CatalogColumn).where(
                            m.CatalogColumn.connection == connection,
                            m.CatalogColumn.environment == environment,
                            m.CatalogColumn.resource_kind == "table",
                        )
                    )
                else:
                    seen_list = list(seen_tables)
                    for start in range(0, len(seen_list), 400):
                        chunk = seen_list[start : start + 400]
                        session.exec(
                            delete(m.CatalogColumn).where(
                                m.CatalogColumn.connection == connection,
                                m.CatalogColumn.environment == environment,
                                m.CatalogColumn.resource_kind == "table",
                                tuple_(
                                    col(m.CatalogColumn.schema_name),
                                    col(m.CatalogColumn.resource_name),
                                ).in_(chunk),
                            )
                        )
                col_rows = []
                for (schema_name, table_name), cols in columns_by_table.items():
                    if truncated and (schema_name, table_name) not in seen_tables:
                        continue
                    seen_cols: set[str] = set()
                    for index, col_info in enumerate(cols, start=1):
                        col_name = str(col_info.get("name", ""))
                        if not col_name or col_name in seen_cols:
                            continue
                        seen_cols.add(col_name)
                        col_rows.append(
                            {
                                "connection": connection,
                                "environment": environment,
                                "resource_kind": "table",
                                "schema_name": str(schema_name),
                                "resource_name": str(table_name),
                                "column_name": col_name,
                                "ordinal": int(col_info.get("ordinal", index)),
                                "data_type": str(col_info.get("type", "")),
                                "observed_at": stamp,
                            }
                        )
                if col_rows:
                    session.execute(insert(m.CatalogColumn), col_rows)
            self.catalog_revision += 1
            return state.model_dump()

    def record_catalog_refresh_error(self, connection, environment, message):
        """Record a failed schema refresh while preserving the last successful table list and date."""
        stamp = now()
        with self.transaction() as session:
            if (
                session.get(m.Connection, connection) is None
                or session.get(m.Environment, environment) is None
            ):
                return None
            existing = session.get(m.CatalogConnectionState, (connection, environment))
            state = m.CatalogConnectionState(
                connection=connection,
                environment=environment,
                refreshed_at=existing.refreshed_at if existing is not None else None,
                truncated=existing.truncated if existing is not None else False,
                last_error=message,
                last_error_at=stamp,
            )
            session.merge(state)
            self.catalog_revision += 1
            return state.model_dump()

    def save_catalog_resource_columns(
        self,
        connection,
        environment,
        resource_kind,
        schema_name,
        resource_name,
        columns,
        *,
        is_view=False,
    ):
        """Cache columns for one table or storage file discovered during a run, preview or inspect."""
        stamp = now()
        with self.transaction() as session:
            if (
                session.get(m.Connection, connection) is None
                or session.get(m.Environment, environment) is None
            ):
                return False
            if resource_kind == "table" and (
                session.get(m.CatalogTable, (connection, environment, schema_name, resource_name)) is None
            ):
                session.add(
                    m.CatalogTable(
                        connection=connection,
                        environment=environment,
                        schema_name=schema_name,
                        table_name=resource_name,
                        is_view=bool(is_view),
                        observed_at=stamp,
                    )
                )
            session.exec(
                delete(m.CatalogColumn).where(
                    m.CatalogColumn.connection == connection,
                    m.CatalogColumn.environment == environment,
                    m.CatalogColumn.resource_kind == resource_kind,
                    m.CatalogColumn.schema_name == schema_name,
                    m.CatalogColumn.resource_name == resource_name,
                )
            )
            seen_cols: set[str] = set()
            col_rows = []
            for index, col_info in enumerate(columns, start=1):
                col_name = str(col_info.get("name", ""))
                if not col_name or col_name in seen_cols:
                    continue
                seen_cols.add(col_name)
                col_rows.append(
                    {
                        "connection": connection,
                        "environment": environment,
                        "resource_kind": resource_kind,
                        "schema_name": schema_name,
                        "resource_name": resource_name,
                        "column_name": col_name,
                        "ordinal": int(col_info.get("ordinal", index)),
                        "data_type": str(col_info.get("type", "")),
                        "observed_at": stamp,
                    }
                )
            if col_rows:
                session.execute(insert(m.CatalogColumn), col_rows)
            self.catalog_revision += 1
            return True

    def save_shared_descriptions_batch(self, connection, resource_entries, *, author_id, author_name):
        """Atomically save shared description updates across multiple resources of one connection.

        `resource_entries` is an iterable of `(resource_kind, schema_name, resource_name, entries)`
        where each `entries` item is `(target_kind, column_name, text)` or
        `(target_kind, column_name, text, expected)`. When `expected` is provided and the current
        stored description differs from both `expected` and the new text, raises a 409 conflict
        without modifying any rows. Returns count of changed entries.
        """
        changed = 0
        stamp = now()
        with self.transaction() as session:
            for resource_kind, schema_name, resource_name, entries in resource_entries:
                for entry in entries:
                    if len(entry) == 4:
                        target_kind, column_name, text, expected = entry
                    else:
                        target_kind, column_name, text = entry
                        expected = None
                    column_key = "" if target_kind == "resource" else column_name
                    cleaned = text.strip()
                    pk = (connection, resource_kind, schema_name, resource_name, target_kind, column_key)
                    existing = session.get(m.SharedDescription, pk)
                    previous = existing.description if existing is not None else ""
                    if expected is not None and previous != expected.strip() and cleaned != previous:
                        raise Problem(
                            "This description was changed by someone else. Review the current text before saving.",
                            409,
                            {
                                "code": "description_changed",
                                "current": previous,
                                "author": existing.updated_by_name if existing is not None else "",
                                "updated_at": existing.updated_at if existing is not None else "",
                            },
                        )
                    if cleaned == previous:
                        continue
                    session.add(
                        m.SharedDescriptionHistory(
                            id=uid("sdh_"),
                            connection=connection,
                            resource_kind=resource_kind,
                            schema_name=schema_name,
                            resource_name=resource_name,
                            target_kind=target_kind,
                            column_name=column_key,
                            previous_description=previous,
                            description=cleaned,
                            author_id=author_id,
                            author_name=author_name,
                            changed_at=stamp,
                        )
                    )
                    if cleaned:
                        session.merge(
                            m.SharedDescription(
                                connection=connection,
                                resource_kind=resource_kind,
                                schema_name=schema_name,
                                resource_name=resource_name,
                                target_kind=target_kind,
                                column_name=column_key,
                                description=cleaned,
                                updated_by=author_id,
                                updated_by_name=author_name,
                                updated_at=stamp,
                            )
                        )
                    elif existing is not None:
                        session.delete(existing)
                    changed += 1
            if changed:
                self.shared_descriptions_revision += 1
        return changed

    def close(self):
        self.engine.dispose()
