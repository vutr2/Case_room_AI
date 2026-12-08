#!/usr/bin/env bash
# Release one image tag (a commit SHA built by .github/workflows/deploy.yml) on this server.
#
#   ./deploy.sh <tag>      # e.g. ./deploy.sh 3f2c1ab... (the workflow passes the full commit SHA)
#
# Steps: pull the images, apply migrations (release step), start or update the containers, wait
# until the app is ready, record the tag. One web replica: the site is unavailable for the few
# seconds the new web container takes to start (docs/DEPLOYMENT.md, "Scaling").
# Rollback: ./deploy.sh <previous tag> (printed below), safe only if no migration since then
# removed or moved something the old code uses (docs/DEPLOYMENT.md, "Release process").
set -euo pipefail
cd "$(dirname "$0")"

tag="${1:?usage: ./deploy.sh <image tag>}"
[[ "$tag" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || { echo "invalid tag: $tag" >&2; exit 2; }
[[ -f .env ]] || { echo "deploy/.env is missing: run ./init-env.sh first" >&2; exit 1; }
[[ -f certs/do-ca.crt ]] || { echo "deploy/certs/do-ca.crt is missing (database CA certificate)" >&2; exit 1; }

previous="$(cat .current-tag 2>/dev/null || true)"
export IMAGE_TAG="$tag"
compose() { docker compose --env-file .env "$@"; }

echo "==> pull $tag"
# The tools image too: seed-demo.sh runs later, after the registry login of the workflow has ended.
compose --profile release --profile ops pull --quiet migrate web rag rag-worker caddy tools

echo "==> migrations"
compose --profile release run --rm migrate

echo "==> start"
compose up -d --remove-orphans web rag rag-worker caddy

echo "==> wait for the app to be ready"
for _ in $(seq 1 60); do
  if compose exec -T web node -e "fetch('http://127.0.0.1:3000/api/ready').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))" 2>/dev/null; then
    echo "$tag" > .current-tag
    echo "==> released $tag${previous:+ (previous: $previous)}"
    # Images older than two weeks and unused by any container (keeps recent tags for a rollback).
    docker image prune -af --filter "until=336h" >/dev/null || true
    exit 0
  fi
  sleep 3
done

echo "!! the app is not ready after 3 minutes. Last logs:" >&2
compose logs --tail=60 web rag >&2 || true
[[ -n "$previous" ]] && echo "!! roll back with: ./deploy.sh $previous" >&2
exit 1
