#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PATH="$HOME/.local/share/duckpad-tools/node/bin:$HOME/.local/bin:$PATH"
command -v uv >/dev/null || { echo "Install uv before running setup." >&2; exit 1; }
command -v npm >/dev/null || { echo "Install Node.js and npm before running setup." >&2; exit 1; }
node -e 'const v = process.versions.node.split(".").map(Number); const min = [22, 22, 2]; const i = v.findIndex((part, k) => part !== min[k]); if (i >= 0 && v[i] < min[i]) { console.error("Node.js 22.22.2 or later is required for development checks."); process.exit(1); }'
portable=false
if [[ "$(uname -m)" == x86_64 && -r /proc/cpuinfo ]] && { ! grep -qw avx2 /proc/cpuinfo || ! grep -qw bmi2 /proc/cpuinfo; }; then
    portable=true
    wheelhouse="${DUCKPAD_WHEELHOUSE:-$HOME/.local/share/duckpad-tools/wheels/2.0.1}"
    [[ -f "$wheelhouse/SHA256SUMS" ]] || {
        echo "Run bash scripts/provision-runtime.sh once on this server before setting up worktrees." >&2
        exit 1
    }
    (cd "$wheelhouse" && sha256sum --check SHA256SUMS)
fi
uv sync --locked --python 3.12 --no-build-package duckdb
if "$portable"; then
    # Install by package name so subsequent locked uv sync/run calls retain it.
    uv pip install --python .venv/bin/python --reinstall-package duckdb \
        --no-index --find-links "$wheelhouse" duckdb==2.0.1
fi
uv run python -c "import duckdb; print('DuckDB', duckdb.__version__)"
npm ci --prefix frontend
npm run build --prefix frontend
