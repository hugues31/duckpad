"""Exercise release guards and notes against real Git histories."""

import hashlib
import importlib.util
import io
import json
import re
import subprocess
import tomllib
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest

SPEC = importlib.util.spec_from_file_location("release", Path(__file__).parents[1] / "scripts/release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    git("init", "--initial-branch=main")
    git("config", "user.name", "Release Tests")
    git("config", "user.email", "release@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("config", "tag.gpgsign", "false")

    def commit(message, version=None, tag=None, annotated=False):
        if version:
            Path("pyproject.toml").write_text(f'[project]\nname = "duckpad"\nversion = "{version}"\n')
            git("add", "pyproject.toml")
        git("commit", "--allow-empty", "-m", message)
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        if tag:
            git("tag", *(["-a", "-m", tag] if annotated else []), tag)
        return git("rev-parse", "HEAD")

    return commit


@pytest.mark.parametrize("version", ["1.2.3", "0.1.0a1", "0.1.0b2", "0.1.0rc1"])
def test_release_versions_and_github_outputs(repository, monkeypatch, tmp_path, version):
    repository("feat: add the canvas", version, "v" + version, annotated=True)
    output = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    notes = tmp_path / "notes.md"
    actual_version, prerelease = release.prepare_release("v" + version, "Example/Duckpad", notes)
    assert actual_version == version
    assert prerelease is (version != "1.2.3")
    tags = "1.2.3 1.2 1 latest" if version == "1.2.3" else version
    assert f"version={version}\nprerelease={str(prerelease).lower()}\ncontainer_tags={tags}\n" == (
        output.read_text()
    )
    assert f"pip install duckpad=={version}" in notes.read_text()
    assert f"docker pull ghcr.io/example/duckpad:{version}" in notes.read_text().splitlines()
    assert ("**Pre-release:**" in notes.read_text()) is prerelease


@pytest.mark.parametrize("tag", ["1.2.3", "v1.2", "v01.2.3", "v1.2.3-rc.1", "v1.2.3+local", "v1.2.3rc01"])
def test_invalid_tag_is_rejected(repository, tag):
    with pytest.raises(ValueError, match="Use vMAJOR"):
        release.validate_tag(tag)


def test_mismatched_version_is_rejected(repository):
    repository("feat: add canvas", "0.1.0", "v0.2.0")
    with pytest.raises(ValueError, match="does not match"):
        release.validate_tag("v0.2.0")


def test_tag_must_match_checkout(repository):
    repository("feat: add canvas", "0.1.0", "v0.1.0")
    repository("fix: change canvas")
    with pytest.raises(ValueError, match="checked-out commit"):
        release.validate_tag("v0.1.0")


def test_unmerged_commit_is_rejected(repository):
    merged = repository("feat: add canvas", "0.1.0")
    repository("feat: add export", "0.2.0", "v0.2.0")
    git("update-ref", "refs/remotes/origin/main", merged)
    with pytest.raises(ValueError, match="already merged"):
        release.validate_tag("v0.2.0")


def test_unrecorded_database_revisions_are_rejected(repository):
    migrations = Path("src/duckpad/migrations")
    (migrations / "versions").mkdir(parents=True)
    (migrations / "versions" / "0001_first.py").write_text('revision = "0001_first"\n')
    # Line endings of the checkout do not count.
    (migrations / "versions" / "0002_second.py").write_bytes(b'revision = "0002_second"\r\n')
    repository("feat: add the second revision", "0.2.0", "v0.2.0")
    with pytest.raises(ValueError, match=r"not recorded as released: 0001_first\.py, 0002_second\.py"):
        release.prepare_release("v0.2.0", "example/duckpad", Path("notes.md"))
    record = {"0001_first": hashlib.sha256(b'revision = "0001_first"\n').hexdigest()}
    (migrations / "released.json").write_text(json.dumps(record))
    with pytest.raises(
        ValueError, match=r"released: 0002_second\.py\. Run python -m duckpad\.migrations freeze"
    ):
        release.check_released_migrations()
    record["0002_second"] = hashlib.sha256(b'revision = "0002_second"\n').hexdigest()
    (migrations / "released.json").write_text(json.dumps(record))
    release.check_released_migrations()


def test_first_release_groups_changes_and_retains_breaking_details(repository, tmp_path):
    feature = repository("feat(canvas): add the editor", "0.1.0")
    repository("fix: preserve selection")
    repository("perf: reduce query overhead")
    repository("docs: explain installation")
    repository("chore: hide release bookkeeping")
    repository("Merge branch 'topic'")
    repository("feat(api)!: require sessions\n\nBREAKING CHANGE: Sign in before running queries.")
    repository("chore!: remove legacy settings\n\nBREAKING CHANGE: Move settings to the instance directory.")
    repository("fix: update authentication\n\nBREAKING-CHANGE: Rotate old tokens.", tag="v0.1.0")
    notes = tmp_path / "notes.md"
    release.prepare_release("v0.1.0", "example/duckpad", notes)
    text = notes.read_text()
    assert text.index("### Breaking changes") < text.index("### Features") < text.index("### Fixes")
    assert "### Performance" in text and "### Documentation" in text
    assert "**canvas:** Add the editor" in text
    assert "Sign in before running queries." in text
    assert "Move settings to the instance directory." in text
    assert "Rotate old tokens." in text
    assert f"https://github.com/example/duckpad/commit/{feature}" in text
    assert "https://github.com/example/duckpad/commits/v0.1.0" in text
    assert "bookkeeping" not in text and "Merge branch" not in text


@pytest.mark.parametrize("tag", ["v0.2.0rc2", "v0.2.0"])
def test_notes_cover_changes_since_previous_stable_including_prereleases(repository, tmp_path, tag):
    repository("feat: previous release feature", "0.1.0", "v0.1.0", annotated=True)
    repository("feat: add export", "0.2.0rc1", "v0.2.0rc1")
    repository("fix: handle empty exports", tag="unrelated-tag")
    repository("chore: prepare release", tag[1:], tag)
    notes = tmp_path / "notes.md"
    release.prepare_release(tag, "example/duckpad", notes)
    text = notes.read_text()
    assert "Previous release feature" not in text
    assert "Add export" in text and "Handle empty exports" in text
    assert f"compare/v0.1.0...{tag}" in text
    assert text.count("## Duckpad") == 1


@pytest.mark.parametrize("tag", ["v0.10.0rc1", "v0.10.0"])
def test_previous_stable_release_follows_semantic_version_order(repository, tmp_path, tag):
    for minor in range(1, 10):
        repository(f"feat: add the minor {minor} feature", f"0.{minor}.0", f"v0.{minor}.0", annotated=True)
    repository("feat: add the next feature", tag[1:], tag, annotated=True)
    # Packed tags are listed alphabetically, which places v0.10.0 right after v0.1.0.
    git("pack-refs", "--all")
    notes = tmp_path / "notes.md"
    release.prepare_release(tag, "example/duckpad", notes)
    text = notes.read_text()
    assert "Add the next feature" in text
    assert not any(f"minor {minor} feature" in text for minor in range(1, 10))
    assert f"compare/v0.9.0...{tag}" in text


def test_new_loose_tag_follows_packed_previous_releases(repository, tmp_path):
    repository("feat: add canvas", "0.1.0", "v0.1.0")
    repository("feat: add export", "0.2.0", "v0.2.0", annotated=True)
    # A fresh clone packs fetched tags, while a tag created afterwards stays loose.
    git("pack-refs", "--all")
    repository("feat: add sharing", "0.3.0", "v0.3.0", annotated=True)
    notes = tmp_path / "notes.md"
    release.prepare_release("v0.3.0", "example/duckpad", notes)
    text = notes.read_text()
    assert "Add sharing" in text and "Add export" not in text and "Add canvas" not in text
    assert "compare/v0.2.0...v0.3.0" in text


def test_previous_stable_release_must_be_an_ancestor(repository, tmp_path):
    repository("feat: add canvas", "0.1.0", "v0.1.0")
    git("checkout", "-b", "hotfix")
    repository("fix: repair canvas", "0.1.1", "v0.1.1")
    git("checkout", "main")
    repository("feat: add export", "0.2.0", "v0.2.0")
    notes = tmp_path / "notes.md"
    release.prepare_release("v0.2.0", "example/duckpad", notes)
    text = notes.read_text()
    assert "Add export" in text and "Repair canvas" not in text
    assert "compare/v0.1.0...v0.2.0" in text


@pytest.mark.parametrize("kind", ["feat", "fix"])
def test_notes_omit_merge_summaries_and_keep_branch_changes(repository, tmp_path, kind):
    repository("feat: previous release feature", "0.1.0", "v0.1.0")
    git("checkout", "-b", "topic")
    change = repository(f"{kind}(export): handle empty exports", "0.2.0")
    breaking = repository(
        "chore!: remove legacy export settings\n\nBREAKING CHANGE: Use the new export settings."
    )
    git("checkout", "main")
    git("merge", "--no-ff", "topic", "-m", f"{kind}(export): handle empty exports (#42)")
    merge = git("rev-parse", "HEAD")
    # Squashed PRs have one parent and must remain visible, even with a PR suffix.
    squash = repository("fix(export): preserve column names (#43)", tag="v0.2.0")

    notes = tmp_path / "notes.md"
    release.prepare_release("v0.2.0", "example/duckpad", notes)
    text = notes.read_text()
    assert text.count("Handle empty exports") == 1
    assert f"/commit/{change}" in text
    assert f"/commit/{breaking}" in text
    assert "Use the new export settings." in text
    assert "Preserve column names (#43)" in text and f"/commit/{squash}" in text
    assert f"/commit/{merge}" not in text and "(#42)" not in text
    assert "Previous release feature" not in text
    assert "compare/v0.1.0...v0.2.0" in text


def test_breaking_merge_summaries_are_omitted_only_when_the_branch_lists_them(repository, tmp_path):
    repository("feat: previous release feature", "0.1.0", "v0.1.0")
    git("checkout", "-b", "storage")
    storage = repository("refactor(storage)!: adopt relational metadata", "0.2.0")
    git("checkout", "-b", "settings", "main")
    settings = repository("refactor(settings): move instance settings")
    git("checkout", "main")
    git("merge", "--no-ff", "storage", "-m", "refactor(storage)!: adopt relational storage (#44)")
    duplicate = git("rev-parse", "HEAD")
    git("merge", "--no-ff", "settings", "-m", "refactor(settings)!: move instance settings (#45)")
    merge_only = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("tag", "v0.2.0")

    notes = tmp_path / "notes.md"
    release.prepare_release("v0.2.0", "example/duckpad", notes)
    text = notes.read_text()
    assert f"/commit/{storage}" in text and "Adopt relational metadata" in text
    assert f"/commit/{duplicate}" not in text and "(#44)" not in text
    # The merge is the only commit announcing this breaking change, so it remains visible.
    assert f"/commit/{merge_only}" in text and "Move instance settings (#45)" in text
    assert f"/commit/{settings}" in text
    # Breaking headers without a footer have no migration note to repeat.
    assert "> adopt relational metadata" not in text
    assert "> move instance settings (#45)" not in text


def test_maintenance_only_release_has_explicit_empty_notes(repository, tmp_path):
    repository("feat: add canvas", "0.1.0", "v0.1.0")
    repository("chore: prepare release", "0.1.1", "v0.1.1")
    notes = tmp_path / "notes.md"
    release.prepare_release("v0.1.1", "example/duckpad", notes)
    assert "No user-facing changes in this release." in notes.read_text()


@pytest.mark.parametrize(
    ("version", "prerelease", "tags", "line"),
    [
        ("0.30.0", False, ["0.30.0", "0.30", "latest"], "0.30"),
        ("0.30.1", False, ["0.30.1", "0.30", "latest"], "0.30"),
        ("1.0.0", False, ["1.0.0", "1.0", "1", "latest"], "1"),
        ("2.3.4", False, ["2.3.4", "2.3", "2", "latest"], "2"),
        ("1.0.0rc1", True, ["1.0.0rc1"], "1"),
        ("0.31.0b2", True, ["0.31.0b2"], "0.31"),
    ],
)
def test_container_tags_follow_the_release_line(version, prerelease, tags, line):
    assert release.container_tags(version, prerelease) == tags
    assert release.release_line(version) == line


def test_documented_images_follow_the_release_line():
    """The release PR moves Compose and the documented commands to the new line."""
    root = Path(__file__).parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if release.RELEASE_TAG.fullmatch(f"v{version}")["pre"]:
        pytest.skip("A pre-release keeps the line of the previous stable release.")
    # compose.yaml is not in the source archive; the jobs that test the checkout read it.
    files = [path for path in [root / "compose.yaml", root / "README.md"] if path.exists()]
    files += sorted((root / "docs").glob("*.md"))
    tags = {
        (path.name, tag)
        for path in files
        for tag in re.findall(
            r"ghcr\.io/hugues31/duckpad:(?:\$\{DUCKPAD_VERSION:-)?([\w.-]+)", path.read_text()
        )
        if not tag.isupper()
    }
    assert ("README.md", release.release_line(version)) in tags
    assert {tag for _, tag in tags} == {release.release_line(version)}, sorted(tags)


class GitHub:
    """Answers workflow run listings in order and records the requests."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps({"workflow_runs": answer}).encode())


def run(status, conclusion=None, number=1):
    return {"status": status, "conclusion": conclusion, "html_url": f"https://github.example/runs/{number}"}


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=0.0, sleeps=[])

    def sleep(seconds):
        clock.sleeps.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(release, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    return clock


def test_release_waits_for_the_ci_run_of_the_tagged_commit(repository, monkeypatch, clock, capsys):
    commit = repository("feat: add canvas", "0.1.0", "v0.1.0", annotated=True)
    github = GitHub(
        [run("queued")],
        HTTPError("https://api.github.example", 502, "Bad Gateway", {}, None),
        URLError("timed out"),
        [run("in_progress")],
        [run("completed", "success")],
    )
    monkeypatch.setattr(release, "urlopen", github)
    monkeypatch.setenv("GITHUB_TOKEN", "workflow-token")
    release.check_ci("v0.1.0", "example/duckpad", 3600)
    assert clock.sleeps == [30] * 4
    assert f"CI passed on {commit}: https://github.example/runs/1" in capsys.readouterr().out
    url = github.requests[0].full_url
    assert url.startswith("https://api.github.com/repos/example/duckpad/actions/workflows/ci.yml/runs?")
    assert f"head_sha={commit}" in url and "event=push" in url
    assert github.requests[0].get_header("Authorization") == "Bearer workflow-token"


@pytest.mark.parametrize(
    ("runs", "message"),
    [
        ([], "No ci.yml run was started by a push of abc123"),
        ([run("completed", "failure", 2)], "CI ended with failure on abc123: https://github.example/runs/2"),
        ([run("completed", "cancelled", 3)], "CI ended with cancelled on abc123"),
        # A run that failed earlier does not count once another run passed on the same commit.
        ([run("completed", "failure", 4), run("completed", "success", 5)], None),
    ],
)
def test_release_refuses_commits_that_ci_did_not_validate(monkeypatch, clock, runs, message):
    monkeypatch.setattr(release, "urlopen", GitHub(runs))
    if message is None:
        assert release.require_ci_success("example/duckpad", "abc123", "token")["html_url"].endswith("/5")
        return
    with pytest.raises(ValueError, match=re.escape(message)):
        release.require_ci_success("example/duckpad", "abc123", "token")
    assert clock.sleeps == []


def test_release_stops_waiting_for_ci_after_the_timeout(monkeypatch, clock):
    monkeypatch.setattr(release, "urlopen", GitHub(*[[run("in_progress")]] * 4))
    with pytest.raises(ValueError, match="CI did not succeed on abc123 within 1 minutes"):
        release.require_ci_success("example/duckpad", "abc123", "token", timeout=60, interval=20)
    assert clock.sleeps == [20, 20, 20]


def test_release_reports_refused_github_requests_at_once(monkeypatch, clock):
    forbidden = HTTPError("https://api.github.example", 403, "Forbidden", {}, None)
    monkeypatch.setattr(release, "urlopen", GitHub(forbidden))
    with pytest.raises(ValueError, match="GitHub refused to list CI runs: HTTP 403"):
        release.require_ci_success("example/duckpad", "abc123", "token")
    assert clock.sleeps == []
