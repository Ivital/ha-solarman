#!/usr/bin/env bash
# Resolve the exact Docker Official Image used in the successful MySQL 8.0.45 CI.
# No tag fallback: all registries must serve the same content digest.
set -Eeuo pipefail
digest=sha256:4af1f8815716546f5b12410f7621f37f93db8dd11a184706ef59111930b8c2ff
for repo in public.ecr.aws/docker/library/mysql mirror.gcr.io/library/mysql docker.io/library/mysql; do
    ref="$repo@$digest"
    if docker image inspect "$ref" >/dev/null 2>&1 || timeout 180 docker pull "$ref" >&2; then
        docker image inspect "$ref" >/dev/null
        printf '%s\n' "$ref"
        exit 0
    fi
    echo "MYSQL_CI_REGISTRY_UNAVAILABLE=$repo" >&2
done
echo MYSQL_CI_PINNED_IMAGE_UNAVAILABLE >&2
exit 1
