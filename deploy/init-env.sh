#!/usr/bin/env bash
# Create deploy/.env from .env.example with every GENERATED value replaced by a fresh random secret.
# Run once on the server, from the deploy folder:  ./init-env.sh
# It never overwrites an existing deploy/.env. The site password is printed ONCE: save it.
set -euo pipefail
cd "$(dirname "$0")"

if [[ -e .env ]]; then
  echo "deploy/.env already exists: edit it by hand (nothing changed)." >&2
  exit 1
fi
umask 077
cp .env.example .env
chmod 600 .env

# set_value KEY VALUE [quote]: replace the line KEY=... with KEY="VALUE" (or 'VALUE' when quote=single).
# The value goes through the environment, so no character of it is interpreted by sed or the shell.
set_value() {
  KEY="$1" VALUE="$2" QUOTE="${3:-double}" awk '
    BEGIN { key = ENVIRON["KEY"]; value = ENVIRON["VALUE"]; q = (ENVIRON["QUOTE"] == "single") ? "\047" : "\"" }
    index($0, key "=") == 1 { print key "=" q value q; next }
    { print }
  ' .env > .env.tmp && mv .env.tmp .env
}

set_value AUTH_SECRET "$(openssl rand -base64 32)"
set_value RAG_SERVICE_TOKEN "$(openssl rand -hex 32)"
set_value PROMPT_NONCE_SECRET "$(openssl rand -hex 32)"
# Hex only: the database passwords go into connection URLs unescaped.
for key in POSTGRES_PASSWORD APP_DB_PASSWORD RAG_DB_PASSWORD NEO4J_PASSWORD; do
  set_value "$key" "$(openssl rand -hex 24)"
done

site_password="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)"
# Caddy's own bcrypt. Single quotes: the hash contains "$", which Compose would read as a variable.
site_hash="$(docker run --rm caddy:2.10 caddy hash-password --plaintext "$site_password")"
set_value SITE_PASSWORD_HASH "$site_hash" single
chmod 600 .env

cat <<EOF
deploy/.env created (mode 600). Generated: AUTH_SECRET, RAG_SERVICE_TOKEN, PROMPT_NONCE_SECRET, SITE_PASSWORD_HASH,
POSTGRES_PASSWORD, APP_DB_PASSWORD, RAG_DB_PASSWORD, NEO4J_PASSWORD.

Site login (shown only now, save it in your password manager):
  user:     $(grep '^SITE_USER=' .env | cut -d= -f2- | tr -d '"')
  password: ${site_password}

Now fill by hand: DOMAIN and NVIDIA_API_KEY (nano .env).
EOF
