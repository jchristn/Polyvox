#!/usr/bin/env bash
# Build and push every published polyvox image for the supplied version and latest.
# The CPU server is the only published image; CUDA images remain local builds.
set -euo pipefail

if [ "$#" -ne 1 ] || [ -z "${1:-}" ]; then
    echo "Usage: build-all.sh <tag>"
    echo "Example: build-all.sh v1.1.0"
    exit 1
fi

TAG="$1"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=== Building polyvox server image ==="
"${SCRIPT_DIR}/build-server.sh" "$TAG"

echo "=== All images built for ${TAG} and latest, pushed to Docker Hub, and pulled locally ==="
