#!/usr/bin/env bash
# First start of the postgres container (empty volume only): create the two databases and their users.
#   case_room      the app (owner case_room_app; Prisma migrations create the tables)
#   case_room_rag  the retrieval index (owner case_room_rag; the RAG service creates its tables)
# pgvector is enabled here by the superuser, so neither app user needs superuser rights.
# Passwords come from deploy/.env through the container environment; psql variables quote them.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v app_password="$APP_DB_PASSWORD" -v rag_password="$RAG_DB_PASSWORD" <<'SQL'
CREATE ROLE case_room_app LOGIN PASSWORD :'app_password';
CREATE ROLE case_room_rag LOGIN PASSWORD :'rag_password';
CREATE DATABASE case_room OWNER case_room_app;
CREATE DATABASE case_room_rag OWNER case_room_rag;
REVOKE ALL ON DATABASE case_room FROM PUBLIC;
REVOKE ALL ON DATABASE case_room_rag FROM PUBLIC;
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname case_room_rag <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
SQL
