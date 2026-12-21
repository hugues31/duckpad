"""Frozen comparisons and reviewed Git integration for project repositories."""

import tempfile
import threading
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path

from ..bundle import file_node_names, files_to_bundle
from ..comparison import categories, compare_files, fields
from ..json_read import loads
from ..merge import merge_files
from ..node_code import code_path, template_path
from ..project_files import is_declarative
from ..util import Problem, digest, error_detail, now, uid
from ..validation import validate
from . import command
from .command import GitError

MAX_REPORTS = 128
# Element history and summaries read the latest MAX_HISTORY commits.
MAX_HISTORY = 10000
# Parsed node versions kept across requests, keyed by graph blob and node: a few elements'
# histories, sharing one copy of each distinct version.
MAX_PARSED_NODES = 65536
# Commits that one history validation reads beyond those validated before; reading 200,000
# takes about 3 seconds.
MAX_VALIDATION = 1_000_000
VALIDATION_TIMEOUT = 120
MAX_SAFE_HEADS = 128
# Blobs read by one cat-file process while summarizing an element's history.
BLOB_BATCH = 256
# A version that cannot be parsed: compared with nothing, like a malformed revision in a comparison.
UNREADABLE = object()
UNMERGED = "The branch has commits that are not merged into {}."
# Conflict counts of branches against their base, keyed by merge base and both heads.
MAX_CONFLICT_COUNTS = 512
# The only versioned file besides project definitions; merge reviews combine it as text.
IGNORE_FILE = ".gitignore"


def history_cache_key(repository):
    """Settings key of a repository's validated tips; Git and Python spell its path differently."""
    return "git_history:" + digest(str(Path(repository).resolve()))


def origin_key(branch):
    """Git configuration recording the branch a working branch was created from."""
    return f"branch.{branch}.duckpad-origin"


def start_key(branch):
    """Git configuration recording the commit a working branch was created at."""
    return f"branch.{branch}.duckpad-start"


def unmerged(branch):
    return Problem(UNMERGED.format(branch), 409, {"code": "branch_unmerged", "branch": branch})


def entity_sources(entity):
    """The graph file, code file and node ID defining a node or template entity.

    Templates have no graph file or node. A code file that Duckpad cannot version is None.
    """
    if entity.startswith("template/"):
        code = template_path(entity.removeprefix("template/"))
        if not is_declarative(code):
            raise Problem("Choose a node or template", 422)
        return None, code, None
    parent = None
    if entity.startswith("component/"):
        parent, _, entity = entity.removeprefix("component/").partition("/")
    node = entity.removeprefix("node/")
    graph = f"components/{parent}.json" if parent is not None else "flow.json"
    if not entity.startswith("node/") or not node or not is_declarative(graph):
        raise Problem("Choose a node or template", 422)
    code = code_path(node, parent)
    return graph, code if is_declarative(code) else None, node


def graph_node(content, node):
    """The node with this ID in a graph file, None when absent, UNREADABLE when malformed."""
    try:
        nodes = loads(content).get("nodes", [])
        return next((n for n in nodes if isinstance(n, dict) and n.get("id") == node), None)
    except (ValueError, AttributeError, TypeError):
        return UNREADABLE


def text(content):
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return UNREADABLE


def entity_value(found, code):
    """A node's version as a comparison sees it: normal nodes include their own code."""
    if found is None or found is UNREADABLE or found.get("template") or found.get("component"):
        return found
    if code is UNREADABLE:
        return UNREADABLE
    return {**found, "sql": code or ""}


def diagnose(files):
    """The bundle of project files and its validation errors; malformed definitions are errors."""
    try:
        bundle = files_to_bundle(files, check_structure=False)
        errors = validate(bundle)
        return (None if any(e.get("code") == "project_structure" for e in errors) else bundle), errors
    except Problem as error:
        return None, error.detail or [{"file": "flow.json", "message": str(error)}]


def require_valid(files, message, baseline=None):
    """Reject project files that cannot be adopted, with their validation errors.

    With `baseline`, only the errors that its files do not already have are rejected.
    """
    _, errors = diagnose(files)
    if errors and baseline is not None:
        known = diagnose(baseline)[1]
        errors = [error for error in errors if error not in known]
    if errors:
        raise Problem(message, 422, errors)


class GitWorkspace:
    def __init__(self, projects):
        self.projects = projects
        self.store = projects.store
        self.git = projects.git
        self.frozen = OrderedDict()
        self.reviews = OrderedDict()
        # Requests on different repositories record reports concurrently.
        self.reports_lock = threading.Lock()
        # Validation outcomes per commit, which is immutable: accepted histories, and the error of
        # each rejected head and offending commit.
        self.safe_heads = OrderedDict()
        self.rejected = OrderedDict()
        # A node's version in each graph blob; a blob never changes, in any repository.
        self.parsed_nodes = OrderedDict()
        self.conflict_counts = OrderedDict()

    def remember(self, cache, key, value, limit=MAX_REPORTS):
        with self.reports_lock:
            cache[key] = value
            while len(cache) > limit:
                cache.popitem(last=False)
        return value

    def resolve(self, path, ref):
        if not ref or ref.startswith("-") or len(ref) > 256:
            raise Problem("Choose a branch, tag or commit")
        commit = self.git(
            path, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}", check=False
        )
        if not commit:
            raise Problem("Branch, tag or commit not found. Choose an existing branch, tag or commit.", 404)
        return commit

    def metadata(self, path, commit, name=None):
        text = self.git(
            path,
            "show",
            "-s",
            "--format=%H%x1f%an%x1f%aI%x1f%P%x1f%(trailers:key=Duckpad-Assistant,valueonly)%x1f%s",
            commit,
            "--",
        )
        value = dict(
            zip(
                ("commit", "author", "date", "parents", "assistant", "message"),
                text.split("\x1f", 5),
                strict=True,
            )
        )
        return {
            **value,
            "parents": value["parents"].split(),
            "assistant": value["assistant"].strip(),
            "ref": commit,
            "name": name or commit[:8],
        }

    def revision(self, worktree, ref):
        path = worktree["path"]
        if ref == "empty":
            return {"ref": "empty", "name": "Empty tree", "commit": None, "parents": [], "files": {}}
        if ref.startswith("frozen_"):
            frozen = self.frozen.get(ref)
            if not frozen or frozen["worktree"] != worktree["id"]:
                raise Problem("Frozen working state expired. Select Working files to capture it again.", 409)
            return frozen
        if ref == "working":
            head = self.resolve(path, "HEAD")
            files = self.projects.read_files(worktree)
            # A comparison never asks the watcher to flush or records a revision in the database.
            if files != self.projects.read_files(worktree) or head != self.resolve(path, "HEAD"):
                raise Problem("Working files changed during capture. Retry the same comparison.", 409)
            key = uid("frozen_")
            return self.remember(
                self.frozen,
                key,
                {
                    **self.metadata(path, head, worktree["branch"]),
                    "ref": key,
                    "name": "Frozen working files",
                    "captured": now(),
                    "worktree": worktree["id"],
                    "files": files,
                    "revision": digest(files),
                },
            )
        commit = self.resolve(path, ref)
        return {**self.metadata(path, commit, ref), "files": self.projects.revision_files(path, commit)}

    def compare(self, worktree_id, reference, target):
        with self.projects.locked(worktree_id) as worktree:
            a, b = (self.revision(worktree, ref) for ref in (reference, target))
            return {
                "a": {k: v for k, v in a.items() if k != "files"},
                "b": {k: v for k, v in b.items() if k != "files"},
                **compare_files(a["files"], b["files"], views=True),
            }

    def history(self, worktree_id, ref="HEAD", offset=0, limit=50, entity=None, exclude=None):
        """The commits of `ref`, newest first; with `exclude`, only those that it lacks."""
        worktree = self.projects.get(worktree_id)
        path = worktree["path"]
        head = self.resolve(path, ref)
        excluded = ["--not", self.resolve(path, exclude)] if exclude else []
        limit = min(max(limit, 1), 100)
        offset = max(offset, 0)
        complete = True
        if entity:
            graph, code, node = entity_sources(entity)
            rows = self.git(
                path, "rev-list", "--parents", f"--max-count={MAX_HISTORY + 1}", head, *excluded, "--"
            ).splitlines()
            complete = len(rows) <= MAX_HISTORY
            rows = rows[:MAX_HISTORY]
            # Read only the element's blobs, once each, rather than every project archive.
            versions = self.versions(path, {c for row in rows for c in row.split()}, graph, code, node)
            commits = []
            for row in rows:
                commit, *parents = row.split()
                value = versions[commit]
                before = [versions[parent] for parent in parents] or [None]
                if value is not UNREADABLE and UNREADABLE not in before and any(v != value for v in before):
                    commits.append(commit)
            commits = commits[offset : offset + limit + 1]
        else:
            commits = self.git(
                path, "rev-list", f"--skip={offset}", f"--max-count={limit + 1}", head, *excluded, "--"
            ).splitlines()
        tags = {}
        for tag in self.tags(worktree_id):
            tags.setdefault(tag["commit"], []).append(tag["name"])
        items = [{**self.metadata(path, commit), "tags": tags.get(commit, [])} for commit in commits[:limit]]
        return {
            "items": items,
            "head": head,
            "next": offset + limit if len(commits) > limit else None,
            # Element history lists the changes of the latest MAX_HISTORY commits only.
            "complete": complete,
        }

    def element_summary(self, worktree_id, entity, ref="HEAD"):
        """Who created a node or template, who changed it last, and how many commits changed it.

        `changes` counts the commits that the element history lists: their version differs from
        at least one parent's. Credit goes only to commits whose version differs from every
        parent's, so a merge that only brings one side's edit leaves it to the commit that made
        it. Only the element's own files are read, in the latest MAX_HISTORY commits; `complete`
        tells whether these are the whole history.
        """
        graph, code, node = entity_sources(entity)
        path = self.projects.get(worktree_id)["path"]
        head = self.resolve(path, ref)
        rows = self.git(
            path, "log", f"--max-count={MAX_HISTORY + 1}", "--format=%H%x1f%P%x1f%an", head, "--"
        ).splitlines()
        commits = [row.split("\x1f", 2) for row in rows[:MAX_HISTORY]]
        versions = self.versions(
            path, {c for commit, parents, _ in commits for c in (commit, *parents.split())}, graph, code, node
        )
        changes = []
        listed = 0
        for commit, parents, author in commits:
            value = versions[commit]
            before = [versions[parent] for parent in parents.split()] or [None]
            if value is UNREADABLE or UNREADABLE in before or all(v == value for v in before):
                continue
            listed += 1
            if value in before:
                continue
            previous = next((v for v in before if v is not None), None)
            changes.append((commit, author, previous, value))

        def record(change):
            commit, _, previous, value = change
            status = "added" if previous is None else "removed" if value is None else "modified"
            kind = "node" if node is not None else "template"
            return {
                **self.metadata(path, commit),
                "status": status,
                "categories": categories(
                    kind,
                    fields(previous, value),
                    previous,
                    value,
                    "python" if code and code.endswith(".py") else "sql",
                )
                if status == "modified"
                else [],
            }

        created = next((c for c in reversed(changes) if c[2] is None), None)
        return {
            "entity": entity,
            "head": head,
            "exists": versions[head] is not None,
            "last": record(changes[0]) if changes else None,
            "created": record(created) if created else None,
            "changes": listed,
            "authors": list(dict.fromkeys(author for _, author, _, _ in changes)),
            "complete": len(rows) <= MAX_HISTORY,
        }

    def versions(self, path, commits, graph, code, node):
        """An element's version in each commit, reading only the files that define it there.

        A node linked to a template or a component has no code of its own; another node reads
        the code file of its language.
        """
        if node is None:
            return self.texts(path, dict.fromkeys(commits, code))
        graphs = self.locate(path, dict.fromkeys(commits, graph))
        nodes = self.graph_nodes(path, {blob for blob in graphs.values() if blob}, node)
        declared = {commit: nodes.get(blob) for commit, blob in graphs.items()}
        files = {
            commit: code.removesuffix(".sql") + ".py" if found.get("language") == "python" else code
            for commit, found in declared.items()
            if code and isinstance(found, dict) and not found.get("template") and not found.get("component")
        }
        sources = self.texts(path, files)
        return {commit: entity_value(found, sources.get(commit)) for commit, found in declared.items()}

    def locate(self, path, files):
        """The blob of each commit's file, None where the commit has no such file."""
        if not files:
            return {}
        listing = self.git(
            path,
            "cat-file",
            "--batch-check=%(objecttype) %(objectname)",
            input="".join(f"{commit}:{name}\n" for commit, name in files.items()),
        ).splitlines()
        # Missing paths print "<commit>:<path> missing"; anything but a blob is no file.
        return {
            commit: line.removeprefix("blob ") if line.startswith("blob ") else None
            for commit, line in zip(files, listing, strict=True)
        }

    def texts(self, path, files):
        """The text of each commit's file, reading each distinct content once."""
        located = self.locate(path, files)
        contents = self.blobs(path, {blob for blob in located.values() if blob}, text)
        return {commit: contents.get(blob) for commit, blob in located.items()}

    def graph_nodes(self, path, blobs, node):
        """A node's version in each graph blob, read and parsed once across requests.

        Almost every save writes a new graph, so an element's history spans thousands of blobs.
        """
        with self.reports_lock:
            found = {
                blob: self.parsed_nodes[blob, node] for blob in blobs if (blob, node) in self.parsed_nodes
            }
            for blob in found:
                self.parsed_nodes.move_to_end((blob, node))
        if missing := blobs - found.keys():
            # Most saves leave this node as it was: keep one copy of each of its versions. Graphs
            # list keys in a stable order, so equal versions have the same representation.
            shared = {}

            def parse(content):
                value = graph_node(content, node)
                return shared.setdefault(repr(value), value) if isinstance(value, dict) else value

            parsed = self.blobs(path, missing, parse)
            with self.reports_lock:
                for blob, value in parsed.items():
                    self.parsed_nodes[blob, node] = value
                while len(self.parsed_nodes) > MAX_PARSED_NODES:
                    self.parsed_nodes.popitem(last=False)
            found.update(parsed)
        return found

    def blobs(self, path, objects, parse):
        """parse(content) of each blob, reading at most BLOB_BATCH contents per Git process."""
        objects = sorted(objects)
        result = {}
        for start in range(0, len(objects), BLOB_BATCH):
            batch = objects[start : start + BLOB_BATCH]
            output = self.git(
                path, "cat-file", "--batch", input="".join(f"{o}\n" for o in batch).encode(), binary=True
            )
            offset = 0
            for name in batch:
                # Each blob is "<object> blob <size>\n<content>\n".
                end = output.index(b"\n", offset)
                size = int(output[offset:end].split()[2])
                result[name] = parse(output[end + 1 : end + 1 + size])
                offset = end + 2 + size
        return result

    def tags(self, worktree_id):
        """All commit tags in the shared project repository, including closed branches."""
        path = self.projects.get(worktree_id)["path"]
        fields = (
            "refname",
            "objecttype",
            "objectname",
            "*objectname",
            "*objecttype",
            "taggername",
            "taggeremail:trim",
            "taggerdate:iso-strict",
            "contents",
        )
        rows = self.git(
            path,
            "for-each-ref",
            "--sort=refname",
            "--format=" + "%00".join(f"%({field})" for field in fields) + "%00",
            "refs/tags/",
            binary=True,
        ).decode("utf-8", "replace")
        result = []
        for row in rows.split("\0\n"):
            if not row:
                continue
            ref, kind, object_id, peeled, peeled_kind, name, email, date, message = row.split("\0", 8)
            if kind == "commit":
                commit = object_id
            elif kind == "tag" and peeled_kind == "commit":
                commit = peeled
            else:
                continue
            result.append(
                {
                    "name": ref.removeprefix("refs/tags/"),
                    "ref": ref,
                    "commit": commit,
                    "message": message.rstrip("\n") if kind == "tag" else "",
                    "tagger": {"name": name, "email": email} if kind == "tag" else None,
                    "date": date or None,
                }
            )
        return result

    def create_tag(self, worktree_id, name, commit, message):
        """Annotate an existing project commit without moving a ref or saving working files."""
        with self.projects.locked(worktree_id) as worktree:
            path = worktree["path"]
            ref = "refs/tags/" + name
            if (
                not name
                or "\0" in name
                or name.startswith("-")
                or self.git(path, "check-ref-format", "--normalize", ref, check=False) != ref
            ):
                raise Problem("Enter a valid tag name, such as sales/2026.10.31 or v1.4.", 422)
            if "\0" in message:
                raise Problem("Enter a tag description without null characters.", 422)
            # The description is optional: a blank one is stored empty, still as an annotated tag with its tagger.
            message = message if message.strip() else ""
            if self.git(path, "rev-parse", "--verify", "--quiet", ref, check=False):
                raise Problem("A tag with this name already exists. Choose another name.", 409)
            # Git stores `a` and `a/b` as a file and a directory, so neither can be added beside the other.
            for other in self.git(path, "for-each-ref", "--format=%(refname)", "refs/tags/").splitlines():
                if other.startswith(ref + "/") or ref.startswith(other + "/"):
                    raise Problem(
                        f"This name conflicts with the tag {other.removeprefix('refs/tags/')}. Choose another name.",
                        409,
                    )
            commit = self.resolve(path, commit)
            if not self.git(
                path,
                "for-each-ref",
                "--format=%(refname)",
                "--contains=" + commit,
                "refs/heads/",
                "refs/remotes/origin/",
                "refs/tags/",
            ):
                raise Problem("Choose a commit from this project's history.", 422)
            # No force: Git also rejects a concurrent creator outside Duckpad's repository lock.
            self.git(
                path,
                "tag",
                "--no-sign",
                "--annotate",
                "--cleanup=verbatim",
                "--file=-",
                "--",
                name,
                commit,
                input=message,
            )
            return next(tag for tag in self.tags(worktree_id) if tag["name"] == name)

    def dirty(self, worktree, head, files=None):
        files = self.projects.read_files(worktree) if files is None else files
        return (
            files != self.projects.revision_files(worktree["path"], head)
            or worktree["id"] in self.projects.pending
        )

    def clean(self, worktree):
        self.projects.writable(worktree)
        if (
            self.git(worktree["path"], "symbolic-ref", "-q", "HEAD", check=False)
            != "refs/heads/" + worktree["branch"]
        ):
            raise Problem(
                "The worktree branch changed outside Duckpad. Restore its assigned branch before integration.",
                409,
                {"code": "worktree_branch_moved"},
            )
        head = self.resolve(worktree["path"], "HEAD")
        files = self.projects.read_files(worktree)
        if self.dirty(worktree, head, files):
            raise Problem(
                "Pending external saves: wait for automatic versioning, then reload the review.",
                409,
                {"code": "pending_saves"},
            )
        if self.git(worktree["path"], "diff", "--cached", "--name-only") or self.git(
            worktree["path"], "diff", "--name-only"
        ):
            raise Problem(
                "This worktree has pending Git edits. Save them before integration.",
                409,
                {"code": "pending_git_edits"},
            )
        if self.store.has_conflicts(worktree["id"]):
            raise Problem(
                "Resolve concurrent editing conflicts before integration.",
                409,
                {"code": "edit_conflicts_pending"},
            )
        return head, files

    def branches(self, worktree_id, integrated_id=None):
        """Local and fetched branches, each described against the branch it would merge into.

        A local branch merges into the branch it was created from, or main; a branch fetched
        from origin into main. `base` counts the commits each side lacks since their merge base,
        and the fields that would conflict when both sides changed.
        """
        worktree = self.projects.get(worktree_id)
        path = worktree["path"]
        trees = {w["branch"]: w for w in self.store.worktrees(worktree["project"])}
        rows = [
            row.split("\x1f", 4)
            for row in self.git(
                path,
                "for-each-ref",
                "--format=%(refname)%1f%(objectname)%1f%(authorname)%1f%(authordate:iso-strict)"
                "%1f%(contents:subject)",
                "refs/heads",
                "refs/remotes/origin",
            ).splitlines()
        ]
        target = self.projects.get(integrated_id) if integrated_id else None
        if target and target["project"] != worktree["project"]:
            raise Problem("Choose worktrees from this project", 404)
        refs = {row[0]: row[1] for row in rows}
        config = self.projects.remotes.config(worktree)
        actual = self.git(path, "config", "--get", "remote.origin.url", check=False)
        main = self.projects.get(self.store.get("project", worktree["project"])["main"])["branch"]
        recorded = self.recorded_branches(path)
        target_head, target_error = None, None
        if target:
            try:
                with self.projects.repository(worktree["project"]):
                    target_head, _ = self.clean(target)
            except Problem as error:
                target_error = error
        result = []
        for ref, head, author, date, message in rows:
            remote = ref.startswith("refs/remotes/")
            name = ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
            tree = trees.get(name) if not remote else None
            dirty = tree and self.dirty(tree, head)
            tracking = (
                self.projects.remotes.tracking(
                    tree["id"], local=head, refs=refs, config=config, actual=actual
                )
                if tree
                else None
            )
            origin = recorded.get((name, "origin")) if not remote else None
            base = origin if origin and "refs/heads/" + origin in refs else main
            result.append(
                {
                    "ref": ref,
                    "name": name,
                    "head": head,
                    "author": author,
                    "date": date,
                    "message": message,
                    "remote": remote,
                    "current": bool(tree and tree["id"] == worktree_id),
                    "worktree": tree["id"] if tree else None,
                    "state": "pending" if dirty else "clean" if tree else "closed",
                    "edit_conflicts": bool(tree and self.store.has_conflicts(tree["id"])),
                    "upstream": tracking["remote_branch"] if tracking else None,
                    "ahead": tracking["ahead"] if tracking else None,
                    "behind": tracking["behind"] if tracking else None,
                    "sync_state": tracking["state"] if tracking else None,
                    # A branch that never changed since its creation has nothing of its own to merge.
                    "untouched": not remote and recorded.get((name, "start")) == head,
                    "base": (
                        None
                        if (not remote and name == main) or "refs/heads/" + base not in refs
                        else self.compare_with_base(path, base, refs["refs/heads/" + base], head)
                    ),
                }
            )
            if target and not remote:
                # Lock each check rather than the listing, so saves never wait for every branch.
                try:
                    with self.projects.repository(worktree["project"]):
                        if target_error:
                            raise target_error
                        if tree:
                            self.check_cleanup(worktree, tree, target, head, target_head=target_head)
                        else:
                            # Closed local branches are opened before cleanup by the client.
                            if not self.ancestor(worktree["path"], head, target_head):
                                raise unmerged(target["branch"])
                    result[-1]["cleanup_error"] = None
                except Problem as error:
                    result[-1]["cleanup_error"] = str(error)
                    result[-1]["cleanup_detail"] = error_detail(error)
        return result

    def recorded_branches(self, path):
        """The origin branch and start commit that Duckpad recorded for each branch it created."""
        found = {}
        for line in self.git(
            path, "config", "--get-regexp", r"^branch\..*\.duckpad-(origin|start)$", check=False
        ).splitlines():
            key, _, value = line.partition(" ")
            name, _, field = key.removeprefix("branch.").rpartition(".duckpad-")
            found[name, field] = value
        return found

    def compare_with_base(self, path, base, base_head, head):
        """How a branch and the branch it merges into diverged since their merge base."""
        if base_head == head:
            return {"branch": base, "commit": head, "ahead": 0, "behind": 0, "conflicts": 0}
        merge_base = self.git(path, "merge-base", base_head, head, check=False) or None
        if not merge_base:
            return {"branch": base, "commit": None, "ahead": None, "behind": None, "conflicts": None}
        behind, ahead = map(
            int, self.git(path, "rev-list", "--left-right", "--count", f"{base_head}...{head}").split()
        )
        return {
            "branch": base,
            "commit": merge_base,
            "ahead": ahead,
            "behind": behind,
            "conflicts": self.conflict_count(path, merge_base, base_head, head) if ahead and behind else 0,
        }

    def conflict_count(self, path, merge_base, base_head, head):
        """The fields a merge of head into base_head would leave to choose; None when unreadable."""
        key = (merge_base, base_head, head)
        with self.reports_lock:
            if key in self.conflict_counts:
                return self.conflict_counts[key]
        try:
            files = [self.projects.revision_files(path, commit) for commit in key]
            count = len(merge_files(*files, evidence=[])[1])
        except (Problem, GitError, ValueError):
            count = None
        return self.remember(self.conflict_counts, key, count, MAX_CONFLICT_COUNTS)

    def open_branch(self, worktree_id, name):
        with self.projects.locked(worktree_id) as worktree:
            command.check_branch_name(worktree["path"], name)
            tree = self.store.find_worktree(worktree["project"], name)
            if tree:
                return tree
            self.resolve(worktree["path"], "refs/heads/" + name)
            return self.projects.open_worktree(worktree, name)

    def check_cleanup(self, current, remove, target, expected_head, *, target_head=None):
        """Validate removal without changing files, also explaining disabled branch actions."""
        current_id, remove_id, integrated_id = (w["id"] for w in (current, remove, target))
        if len({w["project"] for w in (current, remove, target)}) != 1:
            raise Problem("Choose worktrees from this project", 404)
        project = self.store.get("project", current["project"])
        if remove_id in (current_id, integrated_id, project["main"]):
            raise Problem(
                "Main, current and destination worktrees are protected", 409, {"code": "branch_protected"}
            )
        head, _ = self.clean(remove)
        if target_head is None:
            target_head, _ = self.clean(target)
        if head != expected_head:
            raise Problem("The branch changed. Review it again.", 409, {"code": "branch_changed"})
        if not self.ancestor(remove["path"], head, target_head):
            raise unmerged(target["branch"])
        # Like `git worktree remove` without --force, keep untracked files and locked worktrees.
        gitdir = Path(self.git(remove["path"], "rev-parse", "--absolute-git-dir"))
        if (gitdir / "locked").exists() or self.git(
            remove["path"], "status", "--porcelain", "--untracked-files=normal"
        ):
            raise Problem(
                "Duckpad kept this worktree because it contains untracked files or is locked.",
                409,
                {"code": "worktree_untracked"},
            )
        return head

    def cleanup(self, current_id, remove_id, integrated_id, expected_head):
        removed = self.cleanup_records(current_id, remove_id, integrated_id, expected_head)
        self.cleanup_files(*removed)
        return {"ok": True}

    def cleanup_records(self, current_id, remove_id, integrated_id, expected_head):
        with self.projects.locked(current_id):
            current, remove, target = (
                self.projects.get(key) for key in (current_id, remove_id, integrated_id)
            )
            head = self.check_cleanup(current, remove, target, expected_head)
            # The record goes first: an interrupted cleanup leaves files to remove again, never a
            # record whose directory is gone.
            with self.store.transaction():
                artifacts = self.store.artifacts(worktree=remove_id)
                self.store.delete("worktree", remove_id)
            return current, remove, artifacts, head

    def cleanup_files(self, current, remove, artifacts, head):
        with self.projects.repository(current["project"]):
            self.projects.discard([remove], artifacts)
            # Git logs each failure; a branch left behind is only listed as closed.
            for args in (
                ("worktree", "prune"),
                ("update-ref", "-d", "refs/heads/" + remove["branch"], head),
                ("config", "--unset", origin_key(remove["branch"])),
                ("config", "--unset", start_key(remove["branch"])),
            ):
                with suppress(GitError):
                    self.git(current["path"], *args)
            return {"ok": True}

    def ancestor(self, path, older, newer):
        return self.git(path, "merge-base", older, newer, check=False) == older

    def prevalidate(self, path, ref):
        """Validate a branch's history before the caller takes the repository lock.

        Accepted and rejected commits are both cached, so the check repeated under the lock is
        immediate. Errors are left to that check, which reports them in its usual order.
        """
        with suppress(Problem):
            self.validate_history(path, self.resolve(path, ref))

    def validate_history(self, path, head):
        """Reject non-declarative history, symlinks and submodules before adoption/publication.

        A history that descends from a rejected commit is rejected without inspecting any tree.
        """
        repository = self.git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
        with self.reports_lock:
            if (repository, head) in self.safe_heads:
                return
            tips = self.store.get("settings", history_cache_key(repository), {}).get("tips", [])
        if message := self.rejected.get(head):
            raise Problem(message, 422)
        # Raw diffs include every parent of merges and the root tree. Disabling renames makes each
        # record have exactly one NUL-delimited path, including unusual or malicious file names.
        # Records are read as Git prints them, so a long history never sits in memory.
        commits, commit = 0, None
        with command.records(
            path,
            "log",
            "--raw",
            "-r",
            "-m",
            "--root",
            "--no-abbrev",
            "--no-renames",
            "--no-ext-diff",
            "--format=%H",
            "-z",
            f"--max-count={MAX_VALIDATION + 1}",
            "--ignore-missing",
            head,
            "--not",
            *tips,
            "--",
            timeout=VALIDATION_TIMEOUT,
        ) as records:
            for record in records:
                record = record.lstrip("\n")
                if not record:
                    continue
                if not record.startswith(":"):
                    # A merge is printed again for each parent.
                    if record != commit:
                        commit = record
                        commits += 1
                    if message := self.rejected.get(commit):
                        self.reject(message, head)
                    continue
                old_mode, new_mode, *_ = record[1:].split()
                name = next(records)
                if (
                    old_mode not in ("000000", "100644")
                    or new_mode not in ("000000", "100644")
                    or not (is_declarative(name) or name == IGNORE_FILE)
                ):
                    self.reject(
                        "Git history contains unsupported files or file modes. Synchronize only declarative Duckpad project history.",
                        head,
                        commit,
                    )
        if commits > MAX_VALIDATION:
            # A later validated ancestor can make this request small enough; do not cache the limit.
            raise Problem(
                f"Git history is too long to check: more than {MAX_VALIDATION:,} commits were never validated.",
                422,
            )
        with self.reports_lock:
            self.safe_heads[repository, head] = None
            self.safe_heads.move_to_end((repository, head))
            while len(self.safe_heads) > MAX_SAFE_HEADS:
                self.safe_heads.popitem(last=False)
            # Evicting an in-memory entry must not forget another project's validated history.
            with self.store.transaction():
                key = history_cache_key(repository)
                saved = self.store.get("settings", key, {}).get("tips", [])
                tips = [tip for tip in saved if tip != head] + [head]
                self.store.put("settings", key, {"tips": tips[-MAX_SAFE_HEADS:]})

    def reject(self, message, *commits):
        for commit in commits:
            self.remember(self.rejected, commit, message)
        raise Problem(message, 422)

    def prepare_origin(self, worktree_id):
        """Review this branch into its recorded origin, or main for a branch without one.

        `prepare` validates history before taking the repository lock, so it is not called under it.
        """
        source = self.projects.get(worktree_id)
        origin = self.git(source["path"], "config", "--get", origin_key(source["branch"]), check=False)
        # A deleted origin, typically merged then cleaned up, falls back to main as well.
        if not origin or not self.git(
            source["path"], "rev-parse", "--verify", "--quiet", "refs/heads/" + origin, check=False
        ):
            origin = "main"
        destination = self.store.find_worktree(source["project"], origin)
        if not destination or destination["id"] == worktree_id:
            raise Problem(
                f"Open {origin} to review a merge into it, or choose a destination in Branches.", 409
            )
        return self.prepare(destination["id"], "refs/heads/" + source["branch"])

    def prepare(self, destination, source_ref, remote_guard=None):
        if source_ref.startswith(("refs/heads/", "refs/remotes/origin/")):
            self.prevalidate(self.projects.get(destination)["path"], source_ref)
        with self.projects.locked(destination) as target:
            path = target["path"]
            target_head, current = self.clean(target)
            require_valid(current, "Fix destination project definitions before review")
            if not source_ref.startswith(("refs/heads/", "refs/remotes/origin/")):
                raise Problem("Choose an explicit local or fetched remote branch")
            source_head = self.resolve(path, source_ref)
            if source_ref.startswith("refs/remotes/"):
                config = self.projects.remotes.config(target)
                self.projects.remotes.checked_config(target, digest(config))
                if not config.get("checked"):
                    raise Problem("Fetch origin before reviewing a remote branch", 409)
            source_tree = (
                self.store.find_worktree(target["project"], source_ref.removeprefix("refs/heads/"))
                if source_ref.startswith("refs/heads/")
                else None
            )
            if source_tree:
                self.clean(source_tree)
            elif source_ref.startswith("refs/heads/"):
                raise Problem("Open the source branch in an isolated worktree before review", 409)
            self.validate_history(path, source_head)
            base = self.git(path, "merge-base", target_head, source_head, check=False)
            if not base:
                raise Problem(
                    "Unrelated histories cannot be integrated. Choose a branch from this project.", 409
                )
            incoming = self.projects.revision_files(path, source_head)
            require_valid(incoming, "Fix incoming project definitions before integration")
            key = uid("review_")
            review = {
                "id": key,
                "worktree": destination,
                "source_ref": source_ref,
                "source_head": source_head,
                "target_head": target_head,
                "source_worktree": source_tree["id"] if source_tree else None,
                "source_revision": digest(incoming),
                "target_revision": digest(current),
                "base_head": base,
                "source": source_ref.removeprefix("refs/heads/").removeprefix("refs/remotes/"),
                "destination": target["branch"],
                "base": self.with_ignore_file(path, base, self.projects.revision_files(path, base)),
                "current": self.with_ignore_file(path, target_head, current),
                "incoming": self.with_ignore_file(path, source_head, incoming),
                "remote_guard": remote_guard
                or (
                    digest(self.store.get("git_remote", target["project"], {}))
                    if source_ref.startswith("refs/remotes/")
                    else None
                ),
            }
            self.remember(self.reviews, key, review)
            return self.proposal(destination, key, {})

    def with_ignore_file(self, path, commit, files):
        """Project files with the commit's .gitignore, so that a merge keeps either side's edits."""
        entry = self.git(path, "ls-tree", "--full-tree", commit, "--", IGNORE_FILE)
        mode, _, blob = entry.partition("\t")[0].split() if entry else (None, None, None)
        # A symbolic link or folder named .gitignore is no file to merge; history validation refuses it.
        if mode != "100644":
            return files
        content = self.git(path, "cat-file", "blob", blob, binary=True)
        try:
            return {**files, IGNORE_FILE: content.decode("utf-8")}
        except UnicodeDecodeError as error:
            raise Problem(f"{IGNORE_FILE} is not valid UTF-8 text", 422) from error

    def review(self, worktree_id, key):
        review = self.reviews.get(key)
        if not review or review["worktree"] != worktree_id:
            raise Problem("Review expired. Start a new review.", 409)
        return review

    def proposal(self, worktree_id, key, choices):
        review = self.review(worktree_id, key)
        evidence = []
        files, unresolved = merge_files(
            review["base"], review["current"], review["incoming"], choices, evidence
        )
        if set(choices) - {c["path"] for c in evidence} or any(
            c not in ("base", "current", "incoming") for c in choices.values()
        ):
            raise Problem("Choose base, current or incoming for a reported conflict")
        _, errors = diagnose(files)
        return {
            **{k: v for k, v in review.items() if k not in ("base", "current", "incoming", "remote_guard")},
            "choices": choices,
            "node_names": file_node_names(review["base"], review["incoming"], review["current"]),
            "conflicts": evidence,
            "unresolved": unresolved,
            "diagnostics": errors,
            "files": files,
            "proposal_revision": digest(files),
            "comparison": compare_files(review["current"], files, views=True),
        }

    def verify_review(self, review):
        target = self.projects.get(review["worktree"])
        head, files = self.clean(target)
        if (
            head != review["target_head"]
            or digest(files) != review["target_revision"]
            or self.resolve(target["path"], review["source_ref"]) != review["source_head"]
        ):
            raise Problem("Branch heads changed. Start a new review before applying.", 409)
        if review["source_worktree"]:
            source_head, source_files = self.clean(self.projects.get(review["source_worktree"]))
            if source_head != review["source_head"] or digest(source_files) != review["source_revision"]:
                raise Problem("Source edits changed. Start a new review.", 409)
        if review["remote_guard"]:
            config = self.store.get("git_remote", target["project"], {})
            if digest(config) != review["remote_guard"]:
                raise Problem("Remote configuration or fetched state changed. Fetch and review again.", 409)
            self.projects.remotes.checked_config(target, review["remote_guard"])
        return target

    def run(self, path, *args, env=None, input=None):
        return self.git(
            path,
            *args,
            env=env,
            input=input,
            failure="Git could not complete the reviewed operation. Reload and retry.",
        )

    def install(self, target, review, commit):
        """Hold both Git ref locks across checkout, so another Git client cannot advance either head."""
        path = target["path"]
        with command.session(path, "update-ref", "--stdin", identity=self.projects.identity()) as transaction:
            installed = False
            stdin, stdout = transaction.stdin, transaction.stdout
            assert stdin is not None and stdout is not None

            def request(commands, acknowledgement):
                stdin.write(commands)
                stdin.flush()
                if stdout.readline().strip() != acknowledgement:
                    raise Problem("Git heads changed or are locked. Reload and review again.", 409)

            try:
                request("start\n", "start: ok")
                request(
                    f"update refs/heads/{target['branch']} {commit} {review['target_head']}\nverify {review['source_ref']} {review['source_head']}\nprepare\n",
                    "prepare: ok",
                )
                self.verify_review(review)
                # Two-tree checkout refuses dirty files and untracked collisions.
                self.run(path, "read-tree", "-m", "-u", review["target_head"], commit)
                installed = True
                request("commit\n", "commit: ok")
            except (Problem, BrokenPipeError) as error:
                if installed and self.resolve(path, "HEAD") == review["target_head"]:
                    self.run(path, "read-tree", "-m", "-u", commit, review["target_head"])
                raise Problem(
                    "Git integration was rejected. Local edits are retained; reload and review again.", 409
                ) from error

    def apply(self, worktree_id, key, choices, proposal_revision):
        with self.projects.locked(worktree_id):
            review = self.review(worktree_id, key)
            proposal = self.proposal(worktree_id, key, choices)
            if proposal["unresolved"] or proposal["diagnostics"]:
                raise Problem(
                    "Resolve conflicts and validation errors before applying", 422, proposal["diagnostics"]
                )
            if proposal["proposal_revision"] != proposal_revision:
                raise Problem("The proposal changed. Review the combined changes again.", 409)
            target = self.verify_review(review)
            path = target["path"]
            if self.ancestor(path, review["source_head"], review["target_head"]):
                return self.projects.snapshot(worktree_id)
            files = proposal["files"]
            # Build the reviewed tree away from the worktree/index. Both real parents are retained.
            with tempfile.TemporaryDirectory(prefix="duckpad-merge-") as directory:
                env = {"GIT_INDEX_FILE": str(Path(directory) / "index")}
                self.run(path, "read-tree", review["target_head"], env=env)
                for name in sorted(review["current"].keys() | files.keys()):
                    if name in files:
                        blob = self.run(path, "hash-object", "-w", "--stdin", input=files[name])
                        self.run(
                            path, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", env=env
                        )
                    else:
                        self.run(path, "update-index", "--force-remove", "--", name, env=env)
                tree = self.run(path, "write-tree", env=env)
                message = f"chore(merge): merge {review['source']} into {review['destination']}"
                commit = self.run(
                    path,
                    "commit-tree",
                    tree,
                    "-p",
                    review["target_head"],
                    "-p",
                    review["source_head"],
                    "-m",
                    message,
                )
            self.verify_review(review)
            self.install(target, review, commit)
            # The watcher observes project definitions only.
            self.projects.observed[worktree_id] = {
                name: content for name, content in files.items() if is_declarative(name)
            }
            self.projects.on_change(worktree_id)
            self.reviews.pop(key, None)
            return self.projects.snapshot(worktree_id)
