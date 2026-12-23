"""Instance-owned execution targets, pinned versions and audited promotion."""

import logging
import threading
from contextlib import suppress

from sqlalchemy.exc import IntegrityError

from . import util, variables
from .bundle import files_to_bundle
from .components import expand_for
from .execution.launch import confirm_environment
from .execution.launches import launch_scope
from .git.command import check_branch_name
from .git.workspace import require_valid
from .node_names import node_names
from .run_view import run_summary
from .util import Problem, now, uid

logger = logging.getLogger("duckpad.execution")


class Jobs:
    def __init__(self, services):
        self.store, self.projects = services.store, services.projects
        self.engine, self.catalog = services.engine, services.catalog
        self.launch_locks = {}

    def get(self, slug):
        job = self.store.get("job", slug)
        if not job:
            raise Problem("Job not found", 404, {"code": "job_not_found"})
        return job

    def path(self, project):
        record = self.store.get("project", project)
        if not record:
            raise Problem("Project not found", 404)
        return self.projects.get(record["main"])["path"]

    def resolve(self, project, kind, ref):
        path = self.path(project)
        if kind not in ("tag", "branch") or not isinstance(ref, str) or not ref or "\0" in ref:
            raise Problem("Choose a tag or branch", 422)
        # Validate the complete ref before resolving it; revision expressions are not targets.
        prefix = "refs/tags/" if kind == "tag" else "refs/heads/"
        try:
            self.projects.git(path, "check-ref-format", prefix + ref)
        except Problem as error:
            raise Problem("Invalid Job reference", 422) from error
        if kind == "branch":
            check_branch_name(path, ref)
        try:
            commit = self.projects.versioning.resolve(path, prefix + ref)
        except Problem as error:
            raise Problem("Job target is unavailable", 409) from error
        target = {"kind": kind, kind: ref}
        if kind == "tag":
            target["commit"] = commit
        return target, commit

    def validate(self, project, commit, environment, scope, launch_values=None):
        self.catalog.environment(environment)
        files = self.projects.revision_files(self.path(project), commit)
        require_valid(files, "The Job version contains invalid project files")
        bundle = files_to_bundle(files)
        variables.apply_launch_values(bundle, launch_values)
        nodes, edges, _ = expand_for(bundle, environment)
        launch_scope(nodes, edges, scope)

    def scope_nodes(self, project, commit):
        """Selectable instance paths from the exact Job version, including components."""
        bundle = files_to_bundle(self.projects.revision_files(self.path(project), commit))
        return {key: name for key, name in node_names(bundle).items() if not key.startswith("components/")}

    @staticmethod
    def event(previous, target, before, commit, actor):
        return {
            "at": now(),
            "actor": {"id": actor["id"], "username": actor["username"]},
            "previous": previous,
            "target": target,
            "previous_commit": before,
            "commit": commit,
        }

    def create(self, project, data, actor):
        with self.projects.repository(project):
            if self.store.get("job", data.slug):
                raise Problem("A Job with this slug already exists", 409)
            target, commit = self.resolve(project, data.target.kind, data.target.ref)
            self.validate(project, commit, data.environment, data.scope)
            worktree = self.projects.job_worktree(project, commit)
            job = {
                "id": data.slug,
                "project": project,
                "worktree": worktree["id"],
                "name": data.name.strip(),
                "description": data.description,
                "environment": data.environment,
                "scope": data.scope,
                "target": target,
                "revision": uid(),
                "versions": [self.event(None, target, None, commit, actor)],
            }
            try:
                # Project locks differ across repositories; serialize the instance-wide slug claim.
                with self.store.transaction():
                    if self.store.get("job", data.slug):
                        raise Problem("A Job with this slug already exists", 409)
                    self.store.put("job", data.slug, job)
            except Exception as error:
                self.store.delete("worktree", worktree["id"])
                self.projects.git(self.path(project), "worktree", "remove", "--force", worktree["path"])
                if isinstance(error, IntegrityError):
                    raise Problem("A Job with this slug already exists", 409) from error
                raise
            return self.public(job)

    def current_commit(self, job):
        return job["target"].get("commit") or self.projects.git(
            self.projects.get(job["worktree"])["path"], "rev-parse", "HEAD"
        )

    def replaced_datasets(self, job):
        """The published datasets that a successful run launched now would replace."""
        target = job["target"]
        commit = target.get("commit") or self.resolve(job["project"], "branch", target["branch"])[1]
        return self.engine.published_datasets.replaced(
            job["worktree"],
            job["environment"],
            job["scope"],
            job={"branch": target.get("branch")},
            commit=commit,
        )

    def retain_commit(self, job, commit):
        # A moved/deleted tag and Git garbage collection must not erase an accepted version.
        # Internal refs are not branches and are never published by remote branch operations.
        self.projects.git(
            self.path(job["project"]),
            "update-ref",
            f"refs/duckpad/jobs/{job['worktree']}/{commit}",
            commit,
        )

    def listing(self, project):
        refs = {}
        path = self.path(project)
        for row in self.projects.git(
            path,
            "for-each-ref",
            "--format=%(refname)%09%(objecttype)%09%(objectname)%09%(*objecttype)%09%(*objectname)%09end",
            "refs/heads",
            "refs/tags",
        ).splitlines():
            name, kind, commit, peeled_kind, peeled, _ = row.split("\t")
            if kind == "commit":
                refs[name] = commit
            elif peeled_kind == "commit":
                refs[name] = peeled
            elif kind == "tag":
                # Nested annotated tags are rare; Git must peel these recursively.
                with suppress(Problem):
                    refs[name] = self.projects.versioning.resolve(path, name)
        return [self.public(job, refs=refs) for job in self.store.jobs(project)]

    def public(self, job, *, refs=None):
        target = job["target"]
        warning = None
        resolved = None
        try:
            if refs is None:
                _, resolved = self.resolve(job["project"], target["kind"], target[target["kind"]])
            else:
                prefix = "refs/tags/" if target["kind"] == "tag" else "refs/heads/"
                resolved = refs.get(prefix + target[target["kind"]])
                if resolved is None:
                    raise Problem("Job target is unavailable", 409)
            if target["kind"] == "tag" and resolved != target["commit"]:
                warning = "tag_moved"
        except Problem:
            warning = "target_unavailable"
        runs = self.runs(job, limit=1)
        return {
            **job,
            "slug": job["id"],
            "warning": warning,
            "resolved_commit": resolved,
            "last_run": run_summary(runs[0]) if runs else None,
        }

    def runs(self, job, limit=50, cursor=None, *, summary=True):
        return self.store.runs(
            {"role": "admin"}, job["worktree"], limit=limit, cursor=cursor, summary=summary
        )

    def idle(self, job, *, launch=False):
        with self.engine.lock:
            active = self.engine.active.get(job["worktree"])
            if active:
                if launch:
                    # A refused launch leaves no run record; only this line traces it.
                    logger.info("Job launch refused: job=%s run=%s code=job_busy", job["id"], active["id"])
                raise Problem(
                    "This Job already has an active execution", 409, {"code": "job_busy", "run": active["id"]}
                )

    def update(self, slug, data):
        with self.projects.locked(self.get(slug)["worktree"]):
            job = self.get(slug)
            self.idle(job)
            if job["revision"] != data.revision:
                raise Problem("This Job changed; reload before saving", 409)
            self.validate(job["project"], self.current_commit(job), data.environment, data.scope)
            job.update(
                name=data.name.strip(),
                description=data.description,
                environment=data.environment,
                scope=data.scope,
                revision=uid(),
            )
            self.store.put("job", slug, job)
            return self.public(job)

    def compare(self, slug, kind, ref):
        with self.projects.locked(self.get(slug)["worktree"]):
            job = self.get(slug)
            target, commit = self.resolve(job["project"], kind, ref)
            self.validate(job["project"], commit, job["environment"], job["scope"])
            before = self.current_commit(job)
            return {
                "revision": job["revision"],
                "target": target,
                "commit": commit,
                "previous_commit": before,
                "comparison": self.projects.versioning.compare(job["worktree"], before, commit),
            }

    def promote(self, slug, data, actor):
        with self.projects.locked(self.get(slug)["worktree"]):
            job = self.get(slug)
            self.idle(job)
            review = self.compare(slug, data.target.kind, data.target.ref)
            if (
                review["revision"] != data.revision
                or review["commit"] != data.commit
                or review["previous_commit"] != data.previous_commit
            ):
                raise Problem("The Job or target changed; compare versions again", 409)
            job["versions"].append(
                self.event(
                    job["target"], review["target"], review["previous_commit"], review["commit"], actor
                )
            )
            self.retain_commit(job, review["commit"])
            job.update(target=review["target"], revision=uid())
            self.store.put("job", slug, job)
            # Keep the results checkout on its last run until the next launch.
            return self.public(job)

    def delete(self, slug):
        with self.projects.locked(self.get(slug)["worktree"]):
            job = self.get(slug)
            self.idle(job)
            users = [s["name"] for s in self.store.scenarios(job["project"]) if self.uses(s, slug)]
            if users:
                raise Problem(
                    f"Remove this Job from the scenarios that run it first: {', '.join(users)}",
                    409,
                    {"code": "job_in_use", "scenarios": users},
                )
            # Retain the read-only worktree, runs and artifacts for History and results.
            self.store.delete("job", slug)

    @staticmethod
    def uses(scenario, slug):
        return any(step["job"] == slug for step in scenario["steps"])

    def launch(
        self,
        slug,
        data,
        requester,
        *,
        external_trigger=None,
        idempotency_key=None,
        body=None,
        launch_values=None,
        scenario=None,
    ):
        # Serialize admission and replay per Job, including simultaneous retries before persistence.
        # The execution worker starts only after the run and its key commit together.
        with self.engine.lock:
            lock = self.launch_locks.setdefault(slug, threading.RLock())
        with lock:
            self.get(slug)
            idempotency = None
            if idempotency_key is not None:
                key, digest = util.idempotency_key(idempotency_key), util.request_hash(body)
                previous = self.store.job_launch(slug, key)
                if previous:
                    if previous["request_hash"] != digest:
                        raise Problem(
                            "Idempotency key was already used with a different body",
                            422,
                            {"code": "invalid_request"},
                        )
                    return self.store.get("run", previous["run"])
                idempotency = {"job": slug, "key": key, "request_hash": digest}
            return self._launch(slug, data, requester, external_trigger, idempotency, launch_values, scenario)

    def _launch(
        self, slug, data, requester, external_trigger, idempotency, launch_values=None, scenario=None
    ):
        job = self.get(slug)
        # Refuse an admitted run even while its launch capture holds the repository lock.
        self.idle(job, launch=True)
        with self.projects.locked(job["worktree"]) as worktree:
            job = self.get(slug)
            self.idle(job, launch=True)
            if data.entry_point == "ui" and data.revision != job["revision"]:
                raise Problem("This Job changed; review its environment and version before running", 409)
            try:
                settings = self.catalog.environment(job["environment"])
            except Problem as error:
                raise Problem(
                    "Job environment is unavailable", 409, {"code": "target_unavailable"}
                ) from error
            confirm_environment(settings, data.entry_point, data.confirmed)
            target = job["target"]
            try:
                if target["kind"] == "tag":
                    commit = target["commit"]
                else:
                    _, commit = self.resolve(job["project"], "branch", target["branch"])
                self.projects.git(worktree["path"], "cat-file", "-e", commit + "^{commit}")
            except Problem as error:
                raise Problem("Job target is unavailable", 409, {"code": "target_unavailable"}) from error
            try:
                self.validate(job["project"], commit, job["environment"], job["scope"], launch_values)
            except Problem as error:
                raise Problem(str(error), 422, {"code": "invalid_project", "errors": error.detail}) from error
            self.retain_commit(job, commit)
            self.projects.git(worktree["path"], "checkout", "--detach", "--force", commit)
            self.projects.on_change(worktree["id"])
            return self.engine.runs.launch(
                worktree["id"],
                job["environment"],
                job["scope"],
                data.entry_point,
                requester=requester,
                partition_selection=data.partitions.model_dump(exclude_none=True)
                if data.partitions
                else None,
                partition_execution=data.partition_execution.model_dump(exclude_none=True)
                if data.partition_execution
                else None,
                external_trigger=external_trigger,
                idempotency=idempotency,
                launch_values=launch_values,
                job={
                    "slug": slug,
                    "name": job["name"],
                    "tag": target.get("tag"),
                    "branch": target.get("branch"),
                    "commit": commit,
                    **({"scenario": scenario} if scenario else {}),
                },
            )
