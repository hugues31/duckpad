"""Validate an immutable release tag, require CI on its commit and render its Conventional Commit notes."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
import tomllib
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

NUMBER = r"(?:0|[1-9][0-9]*)"
STABLE_TAG = re.compile(rf"v({NUMBER})\.({NUMBER})\.({NUMBER})")
RELEASE_TAG = re.compile(rf"{STABLE_TAG.pattern}(?P<pre>(?:a|b|rc){NUMBER})?")
CONFIG = Path(__file__).resolve().parents[1] / "cliff.toml"
CI_WORKFLOW = "ci.yml"


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def validate_tag(tag):
    match = RELEASE_TAG.fullmatch(tag)
    if not match:
        raise ValueError(
            "Use vMAJOR.MINOR.PATCH, optionally followed by aN, bN, or rcN (for example v1.2.0rc1)."
        )
    version = tag[1:]
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    if project["version"] != version:
        raise ValueError(f"Tag version {version} does not match pyproject.toml version {project['version']}.")
    if git("rev-parse", f"refs/tags/{tag}^{{commit}}") != git("rev-parse", "HEAD"):
        raise ValueError("The release tag must point to the checked-out commit.")
    if subprocess.run(["git", "merge-base", "--is-ancestor", "HEAD", "origin/main"]).returncode:
        raise ValueError("Release tags must point to a commit already merged into origin/main.")
    return version, bool(match["pre"])


def check_released_migrations(migrations=Path("src/duckpad/migrations")):
    """Refuse a tree whose database revisions are not all recorded as released.

    `python -m duckpad.migrations freeze` records them during release preparation: once
    released, a revision never changes, so later releases can upgrade its databases.
    """
    record = migrations / "released.json"
    recorded = set(json.loads(record.read_text()).values()) if record.is_file() else set()
    unrecorded = [
        path.name
        for path in sorted((migrations / "versions").glob("*.py"))
        if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() not in recorded
    ]
    if unrecorded:
        raise ValueError(
            f"Database revisions not recorded as released: {', '.join(unrecorded)}. "
            "Run python -m duckpad.migrations freeze in the release pull request."
        )


def stable_version(tag):
    return tuple(int(number) for number in STABLE_TAG.match(tag).groups())


def release_line(version):
    """The image tag that follows compatible releases: the major from 1.0, the minor before."""
    major, minor, _ = stable_version(f"v{version}")
    return str(major) if major else f"0.{minor}"


def container_tags(version, prerelease):
    """Image tags a release publishes; pre-releases never move a line or latest."""
    if prerelease:
        return [version]
    major, minor, _ = stable_version(f"v{version}")
    return [version, f"{major}.{minor}", *([str(major)] if major else []), "latest"]


def previous_stable_tag(tag):
    """Return the highest stable tag below this tag's version in its history, if any.

    git-cliff orders tags by commit time, or by ref storage order with topo_order,
    never by version: packed refs are listed alphabetically, placing v0.10.0 right
    after v0.1.0. Choosing the previous release here keeps the notes independent of
    tag order. Pre-releases also start from the previous stable release.
    """
    version = stable_version(tag)
    candidates = [
        name
        for name in git("tag", "--merged", f"refs/tags/{tag}").splitlines()
        if STABLE_TAG.fullmatch(name) and stable_version(name) < version
    ]
    return max(candidates, key=stable_version, default=None)


def omit_duplicate_breaking_merges(releases):
    """Drop breaking merge summaries whose merged branch already lists a breaking change.

    Breaking merge commits bypass the merge filter so their migration notes are never
    hidden. When the merged branch carries its own breaking commit in the same release,
    the merge summary would only repeat it.
    """
    for release in releases:
        breaking = {commit["id"] for commit in release["commits"] if commit["breaking"]}
        release["commits"] = [
            commit
            for commit in release["commits"]
            if not (commit["breaking"] and commit["merge_commit"])
            or breaking.isdisjoint(git("rev-list", f"{commit['id']}^1..{commit['id']}^2").split())
        ]
    return releases


def prepare_release(tag, repository, output):
    version, prerelease = validate_tag(tag)
    check_released_migrations()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("Repository must use the owner/name form.")
    cliff = ["git-cliff", "--config", str(CONFIG), "--offline", "--no-exec"]
    env = {**os.environ, "RELEASE_REPOSITORY": repository}
    # Render the commits since the previous stable release, or the whole history for
    # the first release. git-cliff only sees this tag, so the range alone decides the
    # notes and the previous release is filled in below.
    commit = git("rev-parse", "HEAD")
    previous = previous_stable_tag(tag)
    if previous:
        previous_commit = git("rev-parse", f"refs/tags/{previous}^{{commit}}")
        commits = f"{previous_commit}..{commit}"
    else:
        commits = commit
    context = subprocess.run(
        [*cliff, "--tag-pattern", rf"^{re.escape(tag)}$", "--context", commits],
        env=env,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    releases = json.loads(context)
    if previous:
        for release in releases:
            release["previous"].update(version=previous, commit_id=previous_commit)
    subprocess.run(
        [*cliff, "--from-context", "-", "--output", str(output)],
        input=json.dumps(omit_duplicate_breaking_merges(releases)),
        env=env,
        check=True,
        text=True,
    )
    if os.environ.get("GITHUB_OUTPUT"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
            stream.write(
                f"version={version}\nprerelease={str(prerelease).lower()}\n"
                f"container_tags={' '.join(container_tags(version, prerelease))}\n"
            )
    return version, prerelease


def github_get(url, token):
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def ci_runs(repository, commit, token):
    """Runs of the CI workflow for pushes of this commit.

    A push run tests the commit itself; a pull request run tests its merge with the base branch.
    """
    query = urlencode({"head_sha": commit, "event": "push", "per_page": 100})
    url = f"https://api.github.com/repos/{repository}/actions/workflows/{CI_WORKFLOW}/runs?{query}"
    return github_get(url, token)["workflow_runs"]


def require_ci_success(repository, commit, token, timeout=3600, interval=30):
    """Return the CI run that passed on this commit, waiting while one is unfinished.

    The release publishes what CI validated: a commit without a successful run is refused.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            runs = ci_runs(repository, commit, token)
        except HTTPError as error:
            if error.code < 500:
                raise ValueError(f"GitHub refused to list CI runs: HTTP {error.code}.") from error
            runs = None
        except URLError:
            runs = None
        if runs is not None:
            if passed := next((run for run in runs if run["conclusion"] == "success"), None):
                return passed
            if not runs:
                raise ValueError(f"No {CI_WORKFLOW} run was started by a push of {commit}.")
            if all(run["status"] == "completed" for run in runs):
                failed = runs[0]
                raise ValueError(f"CI ended with {failed['conclusion']} on {commit}: {failed['html_url']}")
        if time.monotonic() + interval > deadline:
            raise ValueError(f"CI did not succeed on {commit} within {timeout // 60} minutes.")
        time.sleep(interval)


def check_ci(tag, repository, timeout):
    commit = git("rev-parse", f"refs/tags/{tag}^{{commit}}")
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise ValueError("Set GITHUB_TOKEN to a token that can read the repository's Actions runs.")
    run = require_ci_success(repository, commit, token, timeout=timeout)
    print(f"CI passed on {commit}: {run['html_url']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--repository", default="hugues31/duckpad")
    parser.add_argument("--output", type=Path, default=Path("release-notes.md"))
    parser.add_argument(
        "--check-ci",
        action="store_true",
        help=f"Only require a successful {CI_WORKFLOW} run on the tagged commit, waiting while it runs",
    )
    parser.add_argument(
        "--ci-timeout", type=int, default=60, help="Minutes to wait for CI to finish (default: 60)"
    )
    args = parser.parse_args()
    try:
        if args.check_ci:
            check_ci(args.tag, args.repository, args.ci_timeout * 60)
            return
        version, prerelease = prepare_release(args.tag, args.repository, args.output)
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Release validation failed: {error}\n")
    print(f"Prepared Duckpad {version} (prerelease={str(prerelease).lower()}).")


if __name__ == "__main__":
    main()
