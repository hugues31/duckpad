#!/usr/bin/env bash
# Build the public image from the release wheel and the matching checkout.
set -euo pipefail
image=${1:?Specify an image tag}
wheel=${2:?Specify the path to the release wheel}
context=$(mktemp -d)
trap 'rm -rf "$context"' EXIT
cp "$wheel" "$context/"
cd "$(dirname "$0")/.."
uv export --locked --no-dev --no-emit-project --no-header --no-annotate --output-file "$context/requirements.txt" >/dev/null
docker build --file Dockerfile.release --tag "$image" "$context"
