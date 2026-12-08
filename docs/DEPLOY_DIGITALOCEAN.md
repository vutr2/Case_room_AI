# Deploy on DigitalOcean (production demo)

This guide puts Clinical Case Room online as a production-grade demo: real infrastructure, synthetic data only. It assumes no prior DigitalOcean experience. Allow about two hours the first time.

> Synthetic data only. This software is not a medical device; real patient data needs your own legal, privacy and clinical-safety assessment first (see [SECURITY.md](../SECURITY.md)).

## What runs where

```
                 Internet (HTTPS)
                        │
        ┌───────────────▼────────────────────────── Droplet (2 vCPU / 4 GB, Singapore) ─┐
        │  Caddy  ── automatic HTTPS, security headers, optional site password          │
        │    │                                                                           │
        │  web (Next.js) ──► rag (FastAPI, hybrid retrieval + rerank) ◄── rag-worker     │
        └────┼───────────────────┼──────────────────────┼───────────────────────────────┘
             │                   │                      │
   Managed PostgreSQL 16   Managed PostgreSQL     Neo4j AuraDB          NVIDIA API
   database case_room      database case_room_rag (entity graph)        generation: Nemotron Super
   (app data, LISTEN)      (pgvector index)                             embedding: nemotron-3.5-embed-1b
             │                                                          rerank: nemotron-3.5-rerank-8b
   DigitalOcean Spaces (uploaded originals, S3 API)
```

- The containers are stateless: everything that must survive lives in managed services, so the Droplet can be resized or replaced without data loss.
- Images are built by GitHub Actions ([deploy.yml](../.github/workflows/deploy.yml)) for each commit on `main` that passes CI, pushed to GitHub Container Registry, then released on the Droplet over SSH by [deploy/deploy.sh](../deploy/deploy.sh).
- Application secrets never pass through GitHub: they live only in `deploy/.env` on the server.

**Scaling later:** resize the Droplet (one click), add a standby node or read replica to the database cluster, or move the containers to DigitalOcean Kubernetes; the database, files and graph stay where they are. See [DEPLOYMENT.md](DEPLOYMENT.md#scaling).

**Monthly cost (approximate, check current prices):** Droplet 2 vCPU / 4 GB about $24, Managed PostgreSQL (1 node, 1 GB) about $15, Spaces $5, AuraDB Free $0. NVIDIA API calls are billed by NVIDIA; the demo caps in `deploy/.env` limit them.

## Before you start

You need:

- a DigitalOcean account with billing set up;
- your domain, and access to its DNS settings;
- an NVIDIA API key for production (build.nvidia.com → API Keys). Use a different key from the one GitHub Actions uses, so each can be revoked alone;
- admin rights on the GitHub repository;
- a terminal with `ssh` (macOS has it).

Write every password and key into a password manager as you go. Never paste them into an issue, a commit or a chat.

## Step 1. Database cluster (Managed PostgreSQL)

1. DigitalOcean console → **Databases → Create Database Cluster**.
   - Engine **PostgreSQL 16**, datacenter **Singapore (SGP1)**.
   - Plan: Basic, 1 GB RAM / 1 vCPU, 1 node (add a standby node later for high availability).
   - Name: `case-room-db`. Create, then wait until it is **Online** (about 5 minutes).
2. Tab **Users & Databases**:
   - Add databases `case_room` and `case_room_rag`.
   - Add users `case_room_app` and `case_room_rag`. Copy each generated password.
3. Tab **Overview → Connection details**: choose **Public network**, user `doadmin`, and note the **host** (it ends in `.db.ondigitalocean.com`) and the port (**25060**). Do not use the connection pool (port 25061): the app keeps a `LISTEN` connection for live updates, which a pooler breaks.
4. Click **Download CA certificate** and keep the file `ca-certificate.crt` (it is not a secret, but it is needed in step 6).
5. Give the two users their schema and enable pgvector. Connect as `doadmin` (the console shows a ready `psql` command; on a Mac `brew install libpq` provides `psql`) and run:

   ```sql
   -- in database case_room
   \c case_room
   GRANT ALL ON SCHEMA public TO case_room_app;

   -- in database case_room_rag: the vector extension needs the admin user
   \c case_room_rag
   CREATE EXTENSION IF NOT EXISTS vector;
   GRANT ALL ON SCHEMA public TO case_room_rag;
   ```

6. Tab **Settings → Trusted sources**: you will add the Droplet here in step 4. Until then, your own IP may be added for the `psql` step above; remove it afterwards.

## Step 2. File storage (Spaces)

1. Console → **Spaces Object Storage → Create a Spaces Bucket**: region **Singapore (SGP1)**, name e.g. `case-room-demo-files` (must be unique worldwide), **File Listing: Restricted**. CDN off.
2. Console → **API → Spaces Keys → Generate New Key**, name `case-room`. Copy the **Access Key** and the **Secret** (shown once).

Files are served through the app, never directly from the bucket, so the bucket stays private.

## Step 3. Entity graph (Neo4j AuraDB)

1. Go to console.neo4j.io, sign in, **New Instance → AuraDB Free**, region close to Singapore.
2. Download or copy the credentials shown once: the **Connection URI** (`neo4j+s://xxxxxxxx.databases.neo4j.io`), user `neo4j` and the **password**.
3. A free instance pauses after a few days without activity. If graph answers stop, open the console and click **Resume**. Upgrade to AuraDB Professional for an always-on graph.

## Step 4. The Droplet

1. Console → **Droplets → Create Droplet**:
   - Region **Singapore (SGP1)**, same VPC as the database.
   - Image **Ubuntu 24.04 LTS (x64)**.
   - Size: Basic, Regular, **2 vCPU / 4 GB**.
   - Authentication: **SSH Key**. Add the public key of your Mac (`cat ~/.ssh/id_ed25519.pub`; create one with `ssh-keygen -t ed25519` if it is missing).
   - Enable **Monitoring**. Optionally enable **Backups**.
   - Hostname `case-room`. Create, and note the **IPv4 address**.
2. Database cluster → **Settings → Trusted sources → Add**: choose the Droplet `case-room`. From now on only the Droplet can reach the database.
3. DNS: at your domain registrar (or in DigitalOcean **Networking → Domains**), add an **A record** from your demo name (e.g. `demo.yourdomain.com`) to the Droplet's IPv4 address. Wait until `dig +short demo.yourdomain.com` prints that address. HTTPS certificates are requested on the first start and need this record.

## Step 5. Prepare the server

From your Mac:

```bash
ssh root@<droplet-ip>
curl -fsSLO https://raw.githubusercontent.com/vutr2/Case_room_AI/main/deploy/setup-server.sh
less setup-server.sh        # read what it does
bash setup-server.sh
exit
```

[setup-server.sh](../deploy/setup-server.sh) installs security updates (and turns on automatic ones), a firewall that lets only SSH, HTTP and HTTPS in, Docker, a 2 GB swap file, a `deploy` user allowed to run Docker, SSH with keys only, and the repository in `/opt/case-room`. From now on, log in as `deploy`:

```bash
ssh deploy@<droplet-ip>
```

## Step 6. Server settings (`deploy/.env`)

On the server, as `deploy`:

```bash
cd /opt/case-room/deploy
./init-env.sh
```

It creates `deploy/.env` (mode 600) with fresh random secrets and a site password, which it prints **once**: save it (the login is `nvidia` and this password; it is what you send to the people you invite).

Put the database CA certificate in place. From your Mac:

```bash
scp ~/Downloads/ca-certificate.crt deploy@<droplet-ip>:/opt/case-room/deploy/certs/do-ca.crt
```

Then edit the settings: `nano /opt/case-room/deploy/.env` (save with Ctrl+O, Enter; quit with Ctrl+X). Fill in:

| Setting | Value |
|---|---|
| `DOMAIN` | your demo name, e.g. `demo.yourdomain.com` |
| `DATABASE_URL` | replace `PASSWORD` (user `case_room_app`) and `HOST` (step 1.3) |
| `RAG_DATABASE_URL` | replace `PASSWORD` (user `case_room_rag`) and `HOST` |
| `S3_BUCKET`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | step 2 |
| `NEO4J_URI`, `NEO4J_PASSWORD` | step 3 |
| `NVIDIA_API_KEY` | your production NVIDIA key |

Leave the `GENERATED` secrets as `init-env.sh` wrote them. If a database password contains characters such as `@`, `:` or `/`, reset it in the console until it has only letters and digits (they would break the URL).

`SITE_ACCESS="password"` keeps one shared login in front of the whole site, recommended while the demo is shared by link. `"public"` removes it.

## Step 7. Connect GitHub to the server

1. **A key for GitHub Actions**, on your Mac:

   ```bash
   ssh-keygen -t ed25519 -N "" -C "github-deploy" -f ~/.ssh/case_room_deploy
   ssh-copy-id -i ~/.ssh/case_room_deploy.pub deploy@<droplet-ip>
   ssh-keyscan -t ed25519 <droplet-ip>      # copy the line it prints
   ```

2. GitHub → repository → **Settings → Environments → New environment** `production`.
   - **Deployment branches and tags**: Selected branches → `main` (only main can release).
   - Optionally **Required reviewers**: yourself, to approve each release by hand.
   - **Environment secrets**:

     | Name | Value |
     |---|---|
     | `DEPLOY_HOST` | the Droplet IPv4 address |
     | `DEPLOY_USER` | `deploy` |
     | `DEPLOY_SSH_KEY` | the whole content of `~/.ssh/case_room_deploy` (the private key, `-----BEGIN` to `END-----`) |
     | `DEPLOY_KNOWN_HOSTS` | the line printed by `ssh-keyscan` |

   - **Environment variables**: `DEPLOY_DOMAIN` = your demo name.
3. **Settings → Secrets and variables → Actions → Variables → New repository variable**: `DEPLOY_ENABLED` = `true`. Set it to `false` to pause automatic releases.
4. Delete the private key from your Mac once it is saved in GitHub (`rm ~/.ssh/case_room_deploy`); create a new one if it is ever needed again.

GitHub runs [deploy.yml](../.github/workflows/deploy.yml) only once the file is on `main`.

## Step 8. First release

Merge to `main`. When CI has passed, the **Deploy** workflow builds the images (web, migrate, tools, rag) and releases them. Follow it in the **Actions** tab. Or start it by hand: **Actions → Deploy → Run workflow** on `main`.

On the server, the release:

1. updates `/opt/case-room` to the commit (the compose file and scripts of that commit);
2. pulls the images of that commit;
3. applies the database migrations;
4. starts or updates the containers, and waits until the app answers `/api/ready`;
5. records the release in `deploy/.current-tag`.

Check from your Mac: `curl -sI https://demo.yourdomain.com/api/health` must answer `HTTP/2 200`.

## Step 9. Load the demo data

The first time, and whenever you want a clean demo, on the server:

```bash
cd /opt/case-room/deploy
./seed-demo.sh --yes
```

[seed-demo.sh](../deploy/seed-demo.sh) **erases** the app database and reloads the synthetic organizations, accounts and cases, then:

- deletes the old case chunks, cached answers and graph data;
- loads the committed extraction cache (the graph is then built without any LLM call);
- indexes the knowledge library (guidelines, literature) with NVIDIA embeddings;
- sends every case document to the retrieval service;
- builds the entity graph in AuraDB.

It takes a few minutes and makes some hundreds of NVIDIA embedding calls (counted against your NVIDIA account). Open the site, sign in with the site login, then with a demo account listed on the sign-in page.

**Optional nightly reset** (the demo returns to its initial state every night, at 02:30 Vietnam time): `crontab -e` as `deploy`, and add

```
30 19 * * * /opt/case-room/deploy/seed-demo.sh --yes >> /home/deploy/seed-demo.log 2>&1
```

## Operations

All commands on the server, in `/opt/case-room/deploy`. `docker compose` needs the tag of the current release:

```bash
export IMAGE_TAG="$(cat .current-tag)"
docker compose --env-file .env ps                       # containers and health
docker compose --env-file .env logs -f --tail=100 web   # logs: web, rag, rag-worker, caddy
docker compose --env-file .env restart rag              # restart one service
```

- **Roll back**: Actions → Deploy → Run workflow, with **tag** = an earlier commit SHA (each release prints the previous one). Safe only if no migration since then removed or moved something the old code uses. Or on the server: `./deploy.sh <tag>`.
- **Change a setting**: edit `deploy/.env`, then `docker compose --env-file .env up -d` (with `IMAGE_TAG` exported as above).
- **Rotate a secret**: create the new value at its source (NVIDIA, Spaces, database user, AuraDB), put it in `deploy/.env`, run the line above, then revoke the old one. A new `AUTH_SECRET` signs every user out.
- **Repair the graph** after a failed background build: `docker compose --env-file .env --profile ops run --rm rag-ops python -m scripts.build_graph --prune`.
- **Backups**: the managed database keeps daily backups for 7 days (point-in-time restore in the console). The demo data can always be recreated with `./seed-demo.sh --yes`.
- **Watch costs**: Droplet and database graphs in the DigitalOcean console; NVIDIA usage on build.nvidia.com; the app's own count of model calls is capped by the `AI_*` settings.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Release waits 3 minutes, then fails | `deploy/.env` incomplete or a service unreachable: read the logs it prints (`web`, `rag`). |
| `rag` unhealthy, log says the index model differs | the index was built with another embedding model: run `python -m scripts.reembed` in `rag-ops` (see [services/rag/README.md](../services/rag/README.md)). |
| `connection refused` or timeout to the database | the Droplet is not in the cluster's **Trusted sources**, or the host or port is wrong (25060). |
| `self-signed certificate` / `certificate verify failed` | `deploy/certs/do-ca.crt` missing or from another cluster. |
| Browser shows a certificate error | the DNS A record does not point at the Droplet yet; Caddy retries by itself once it does. |
| Answers work but graph answers are empty | the AuraDB Free instance is paused: resume it in the Neo4j console. |
| `503` with `Retry-After` from the retrieval service | the NVIDIA API failed after its retries; search keeps working on keyword matching (BM25) meanwhile. |
