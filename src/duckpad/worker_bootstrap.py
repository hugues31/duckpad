"""Start with -I -S: no project imports, .pth files or sitecustomize before confinement."""

import importlib.util
import json
import os
import runpy
import sys
from pathlib import Path


def main():
    # Preserve a dedicated protocol pipe before redirecting all ordinary output to stderr.
    channel = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    stream = os.fdopen(os.dup(sys.stdin.fileno()), "rb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    with Path(os.devnull).open("rb") as empty:
        os.dup2(empty.fileno(), 0)
    message = json.loads(stream.readline())
    policy = message["policy"]
    for name in ("TMPDIR", "TMP", "TEMP"):
        os.environ[name] = policy["temporary"]
    if sys.platform == "linux":
        try:
            Path("/proc/self/oom_score_adj").write_text("1000")
        except OSError as error:
            raise RuntimeError(
                "Cannot prioritize the execution worker for out-of-memory termination"
            ) from error
        if ceiling := policy.get("memory_ceiling"):
            # DuckDB's own limit leaves out some buffers, such as those of one very long text.
            import resource

            resource.setrlimit(resource.RLIMIT_DATA, (ceiling, ceiling))
    runtime = Path(__file__).parent
    # Project environments keep the worker's modules in duckpad/_runtime, out of the public SDK.
    package = runtime.parent if runtime.name == "_runtime" else runtime
    site = Path(sys.argv[1])
    if policy.get("isolated", True):
        restrict = runpy.run_path(str(runtime / "worker_policy.py"))["restrict_files"]
        restrict(
            [
                *policy["read_paths"],
                policy["extensions"],
                str(package),
                str(site),
                sys.base_prefix,
                "/usr",
                "/lib",
                "/lib64",
                "/etc/ssl",
                "/etc/resolv.conf",
                "/etc/hosts",
                "/etc/nsswitch.conf",
                "/dev/urandom",
                "/dev/null",
                "/proc/meminfo",
                "/proc/cpuinfo",
                "/proc/stat",
                "/proc/self/cgroup",
                "/sys/devices/system/cpu/online",
                "/sys/fs/cgroup",
            ],
            policy["write_paths"],
        )
    sys.path[:0] = [str(package.parent), str(site)]
    spec = importlib.util.spec_from_file_location("duckpad", package / "__init__.py")
    assert spec is not None and spec.loader is not None
    sdk = importlib.util.module_from_spec(spec)
    sys.modules["duckpad"] = sdk
    spec.loader.exec_module(sdk)
    # Process package path hooks only after confinement, with our SDK already selected.
    import site as site_module

    site_module.addsitedir(str(site))
    internals = "duckpad._runtime" if package != runtime else "duckpad"
    importlib.import_module(internals + ".sql_worker").serve(stream, channel, message)


if __name__ == "__main__":
    main()
