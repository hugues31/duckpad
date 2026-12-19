"""Run Northstar and exercise the documented container upgrade and recovery commands."""

import argparse
import json
import re
import secrets
import subprocess
import time
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener
from uuid import uuid4


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def start(image, name, volume):
    docker("run", "-d", "--name", name, "-p", "127.0.0.1::8765", "-v", f"{volume}:/data", image)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        state = json.loads(docker("inspect", "--format", "{{json .State}}", name))
        if not state["Running"]:
            raise RuntimeError(f"Container exited with code {state['ExitCode']}")
        if state["Health"]["Status"] == "healthy":
            break
        time.sleep(1)
    else:
        raise RuntimeError("Container did not become healthy")
    return "http://" + docker("port", name, "8765/tcp")


def session(address):
    browser = build_opener(HTTPCookieProcessor(CookieJar()))

    def request(path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        req = Request(address + path, body, headers={"Content-Type": "application/json"})
        with browser.open(req, timeout=60) as response:
            return json.load(response)

    return request


def run_example(request, worktree):
    run = request(f"/api/worktrees/{worktree}/runs", {"environment": "dev"})
    history = f"/api/runs/{run['id']}"
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = request(history)
        if result["status"] not in ("preparing", "running", "canceling"):
            break
        time.sleep(0.25)
    assert result["status"] == "success", result["status"]
    return history


def smoke(image, previous):
    name = f"duckpad-smoke-{uuid4().hex}"
    volume = name + "-data"
    restored = name + "-restored"
    home = ["--home", "/data/duckpad"]
    archive = "before-upgrade.tar.gz"
    try:
        first = session(start(previous, name, volume))
        # The fragment and password are local to this disposable instance. Keep them out of CI logs.
        logs = subprocess.check_output(["docker", "logs", name], stderr=subprocess.STDOUT, text=True)
        token = re.search(r"/#setup=([^\s]+)", logs)[1]
        password = secrets.token_urlsafe(24)
        first("/api/setup", {"token": token, "password": password})
        example = first("/api/example", {})
        history = run_example(first, example["id"])

        docker("stop", name)
        docker(
            "run", "--rm", "-v", f"{volume}:/data", previous, "duckpad", "backup", f"/data/{archive}", *home
        )
        docker("rm", name)
        upgraded = session(start(image, name, volume))
        upgraded("/api/login", {"username": "admin", "password": password})
        assert upgraded(history)["status"] == "success"
        run_example(upgraded, example["id"])
        output = docker("exec", name, "duckpad", "reset-password", *home)
        recovered = session("http://" + docker("port", name, "8765/tcp"))
        recovered("/api/login", {"username": "admin", "password": output.splitlines()[2].strip()})
        assert recovered(history)["status"] == "success"
        docker("stop", name)
        docker("rm", name)

        docker(
            "run",
            "--rm",
            "-v",
            f"{restored}:/data",
            "-v",
            f"{volume}:/backup:ro",
            previous,
            "duckpad",
            "restore",
            f"/backup/{archive}",
            *home,
        )
        rollback = session(start(previous, name, restored))
        rollback("/api/login", {"username": "admin", "password": password})
        assert rollback(history)["status"] == "success"
        replacement = "container replacement" if previous == image else f"upgrade from {previous}"
        print(f"Northstar run, {replacement}, password reset and backup restoration passed.")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "volume", "rm", volume, restored], capture_output=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image")
    parser.add_argument(
        "--previous-image", help="Start from a compatible earlier release for an upgrade test"
    )
    args = parser.parse_args()
    smoke(args.image, args.previous_image or args.image)
