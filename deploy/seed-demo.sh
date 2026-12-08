#!/usr/bin/env bash
# ERASE and reload the synthetic demo data on this server, then index it and build the graph.
#
#   ./seed-demo.sh --yes
#
# Runs with the images of the current release (.current-tag, written by deploy.sh). Steps:
#   1. stop the graph worker (the steps below rebuild everything it would do);
#   2. app database: the Prisma seed (deletes every row, loads the synthetic organizations and cases);
#   3. index: delete the old case chunks, cached answers and graph data (new document ids after a seed);
#   4. load the committed extraction cache, so the graph is built without any LLM call;
#   5. knowledge library (guidelines, literature): re-embeds only what changed;
#   6. send every case document to the retrieval service (rag-backfill);
#   7. build the graph of every case document and delete orphan entities; start the worker again.
# Synthetic demo data only. Never run it against a database with real records.
set -euo pipefail
cd "$(dirname "$0")"

[[ "${1:-}" == "--yes" ]] || {
  echo "Refusing without --yes: this ERASES the app database and the case index on this server." >&2
  exit 2
}
[[ -f .env ]] || { echo "deploy/.env is missing: run ./init-env.sh first" >&2; exit 1; }
tag="$(cat .current-tag 2>/dev/null || true)"
[[ -n "$tag" ]] || { echo "No release yet (.current-tag is missing): run ./deploy.sh <tag> first" >&2; exit 1; }

export IMAGE_TAG="$tag"
compose() { docker compose --env-file .env "$@"; }
ops() { compose --profile ops run --rm "$@"; }

# deploy.sh already pulled every image of this release (the registry may need a login now).
echo "==> release $tag"

echo "==> stop the graph worker"
compose stop rag-worker
trap 'compose start rag-worker >/dev/null 2>&1 || true' EXIT

echo "==> app database: synthetic demo data"
ops tools npm run db:seed

echo "==> index: delete old case chunks and graph"
ops rag-ops python -m scripts.reset_case_index --yes

echo "==> extraction cache"
ops rag-ops python -m scripts.load_extraction_cache

echo "==> knowledge library"
ops rag-ops python -m scripts.ingest_knowledge

echo "==> case documents to the retrieval service"
ops tools npx tsx scripts/rag-backfill.ts

echo "==> graph"
ops rag-ops python -m scripts.build_graph --prune

echo "==> done: demo data reloaded and indexed"
