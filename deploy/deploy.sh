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
# Disk: the server keeps the images of two releases only, the running one and the one before it
# (about 6.6 GB each); an older tag is pulled again from the registry when it is released.
set -euo pipefail
cd "$(dirname "$0")"

tag="${1:?usage: ./deploy.sh <image tag>}"
[[ "$tag" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || { echo "invalid tag: $tag" >&2; exit 2; }
[[ -f .env ]] || { echo "deploy/.env is missing: run ./init-env.sh first" >&2; exit 1; }

previous="$(cat .current-tag 2>/dev/null || true)"
export IMAGE_TAG="$tag"
compose() { docker compose --env-file .env "$@"; }

# Remove the app images (web, migrate, tools, rag) of every tag except the ones given. Their names
# come from the compose file, so IMAGE_PREFIX is followed. `docker image rm` without -f refuses an
# image a container still uses, so the running release is never removed, even by mistake.
keep_only_tags() {
  local repo image_tag wanted keep
  local repos
  repos="$(compose --profile release --profile ops config --images | sed -n "s/:${tag}\$//p" | sort -u)"
  for repo in $repos; do
    for image_tag in $(docker image ls "$repo" --format '{{.Tag}}'); do
      [[ "$image_tag" == "<none>" ]] && continue
      keep=false
      for wanted in "$@"; do
        [[ -n "$wanted" && "$image_tag" == "$wanted" ]] && keep=true
      done
      if ! $keep && docker image rm "$repo:$image_tag" >/dev/null 2>&1; then
        echo "    removed ${repo##*/}:$image_tag"
      fi
    done
  done
  # Layers no tag points to any more (left by the removals above or by an interrupted pull).
  docker image prune -f >/dev/null || true
}

echo "==> images: keep only the running release${previous:+ ($previous)} and $tag"
# Before the pull, so a full disk never stops it (2026-12-13: six releases had filled 26 of 29 GB).
keep_only_tags "$previous" "$tag"

echo "==> pull $tag"
# The tools image too: seed-demo.sh runs later, after the registry login of the workflow has ended.
compose --profile release --profile ops pull --quiet postgres neo4j migrate web rag rag-worker caddy tools

echo "==> migrations (starts postgres first if needed)"
compose --profile release run --rm migrate

echo "==> start"
compose up -d --remove-orphans postgres neo4j web rag rag-worker caddy

echo "==> wait for the app to be ready"
for _ in $(seq 1 60); do
  if compose exec -T web node -e "fetch('http://127.0.0.1:3000/api/ready').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))" 2>/dev/null; then
    echo "$tag" > .current-tag
    echo "==> released $tag${previous:+ (previous: $previous)}"
    # Again after the release: this one and the one before it (an instant rollback), nothing older.
    keep_only_tags "$tag" "$previous"
    df -h / | awk 'NR == 2 { print "==> disk: " $3 " used, " $4 " free" }'
    exit 0
  fi
  sleep 3
done

echo "!! the app is not ready after 3 minutes. Last logs:" >&2
compose logs --tail=60 web rag >&2 || true
[[ -n "$previous" ]] && echo "!! roll back with: ./deploy.sh $previous" >&2
exit 1
