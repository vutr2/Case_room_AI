#!/usr/bin/env bash
# Dump both databases (the app's and the retrieval index) to /var/backups/case-room, keep 7 days.
#
#   ./backup.sh            # by hand, or nightly from /etc/cron.d/case-room (setup-server.sh)
#
# Restore (stops nothing by itself; stop web, rag and rag-worker first):
#   gunzip -c <file>.sql.gz | docker compose --env-file .env exec -T postgres psql -U postgres -d <database>
# The Neo4j graph is not backed up: scripts.build_graph rebuilds it from the index (free, from the
# extraction cache). Copy the backup folder off the VM too if the data matters.
set -euo pipefail
cd "$(dirname "$0")"

BACKUP_DIR="${BACKUP_DIR:-/var/backups/case-room}"
KEEP_DAYS="${KEEP_DAYS:-7}"
tag="$(cat .current-tag 2>/dev/null || true)"
[[ -n "$tag" ]] || { echo "No release yet (.current-tag is missing): nothing to back up" >&2; exit 1; }
export IMAGE_TAG="$tag"

umask 077
mkdir -p "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
for database in case_room case_room_rag; do
  file="$BACKUP_DIR/${database}-${stamp}.sql.gz"
  docker compose --env-file .env exec -T postgres \
    pg_dump -U postgres --clean --if-exists "$database" | gzip -9 > "$file.tmp"
  mv "$file.tmp" "$file"
  echo "$(date -u +%FT%TZ) backup $(basename "$file") $(du -h "$file" | cut -f1)"
done
find "$BACKUP_DIR" -name '*.sql.gz' -mtime "+$KEEP_DAYS" -delete
