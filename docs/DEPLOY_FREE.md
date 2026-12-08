# Deploy on a free cloud VM (production demo)

This guide puts Clinical Case Room online as a production-grade demo on **one virtual machine at no cost**: Oracle Cloud Always Free (Arm, 2 OCPU / 12 GB RAM), your own domain with HTTPS, releases by GitHub Actions, and NVIDIA's API for every model. It assumes no prior cloud experience. Allow about two hours the first time.

> Synthetic data only. This software is not a medical device; real patient data needs your own legal, privacy and clinical-safety assessment first (see [SECURITY.md](../SECURITY.md)).

## What runs where

```
                       Internet (HTTPS)
                              │
   ┌──────────────────────────▼──────────────── VM (Ubuntu 24.04, Arm) ─┐
   │  Caddy ── automatic HTTPS, security headers, optional site password │
   │    │                                                                │
   │  web (Next.js) ──► rag (FastAPI: hybrid retrieval + rerank) ◄── rag-worker
   │    │                  │                    │                       │
   │  PostgreSQL 16 + pgvector              Neo4j 5 (entity graph)      │
   │  (app data; retrieval index)                                       │
   │  uploaded originals: storage-data volume                           │
   └──────────────────────────────┬─────────────────────────────────────┘
                                  │
                   NVIDIA API: generation (Nemotron Super),
                   embedding (nemotron-3.5-embed-1b), rerank (nemotron-3.5-rerank-8b)
```

- Every service is a container defined in [deploy/docker-compose.yml](../deploy/docker-compose.yml). Only Caddy opens ports (80, 443); the databases are reachable only inside the VM.
- Images are built by GitHub Actions ([deploy.yml](../.github/workflows/deploy.yml)) on GitHub's Arm runners for each commit on `main` that passes CI, pushed to GitHub Container Registry, then released over SSH by [deploy/deploy.sh](../deploy/deploy.sh).
- Application secrets never pass through GitHub: they live only in `deploy/.env` on the VM.
- **Scaling later:** the same images run unchanged on a bigger VM, or with a managed PostgreSQL and Neo4j (point the URLs in the compose file at them); see [DEPLOYMENT.md](DEPLOYMENT.md#scaling).

**Cost:** $0 for the VM, the domain's DNS, GitHub Actions (public repository) and GHCR. NVIDIA's free API tier gives a limited number of credits and about 40 requests a minute per key; it is meant for evaluation, which a demo is. The demo caps in `deploy/.env` keep usage low.

## Before you start

You need:

- a payment card, only to verify the Oracle account (Always Free resources are not charged);
- your domain, and access to its DNS settings;
- an NVIDIA API key for production (build.nvidia.com → API Keys). Use a different key from the one GitHub Actions uses, so each can be revoked alone;
- admin rights on the GitHub repository;
- a terminal with `ssh` (macOS has it) and an SSH key: `ls ~/.ssh/id_ed25519.pub`, or create one with `ssh-keygen -t ed25519`.

Write every password and key into a password manager as you go. Never paste them into an issue, a commit or a chat.

## Step 1. Oracle Cloud account

1. Sign up at cloud.oracle.com/free.
2. **Home region: Singapore** (or the closest one offered). Always Free resources exist only in the home region, and **it cannot be changed later**.
3. Keep the account on the free tier. Do not upgrade to Pay As You Go unless you accept that resources beyond the free allowance are billed.

Oracle may reclaim an Always Free VM that stays idle for 7 days (CPU, network and memory all very low). This stack keeps several GB of memory in use, which counts as activity, and visits keep it busy.

## Step 2. The VM

1. Console → **Compute → Instances → Create instance**.
   - Name `case-room`.
   - **Image:** Canonical Ubuntu 24.04.
   - **Shape:** Ampere → **VM.Standard.A1.Flex**, **2 OCPU, 12 GB** memory. The console labels it *Always Free-eligible*. If your allowance differs, stay within what the console shows as free; the stack needs about 5 GB.
   - **Networking:** create a new virtual cloud network with a public subnet; **Assign a public IPv4 address**.
   - **SSH keys:** paste your public key (`cat ~/.ssh/id_ed25519.pub`).
   - Boot volume: the default size is fine.
2. Create. If it fails with **Out of capacity**, try another availability domain in the same form, or try again later (Arm capacity in popular regions frees up during the day).
3. Note the instance's **Public IP address**.
4. **Open ports 80 and 443 in Oracle's firewall:** instance → subnet → **Security Lists** → *Default Security List* → **Add Ingress Rules**, three rules with source `0.0.0.0/0`:
   - TCP, destination port `80`;
   - TCP, destination port `443`;
   - UDP, destination port `443` (HTTP/3).
5. **DNS:** at your domain's DNS provider, add an **A record** from your demo name (e.g. `demo.yourdomain.com`) to the public IP. If the DNS provider is Cloudflare, set it to **DNS only** (grey cloud) for the first start. Wait until `dig +short demo.yourdomain.com` prints the IP: HTTPS certificates are requested on the first start and need this record.

## Step 3. Log in

```bash
ssh ubuntu@<public-ip>
```

Answer `yes` to the fingerprint question the first time.

## Step 4. Prepare the server

On the VM:

```bash
curl -fsSLO https://raw.githubusercontent.com/vutr2/Case_room_AI/main/deploy/setup-server.sh
less setup-server.sh        # read what it does (q to quit)
sudo bash setup-server.sh
exit
```

[setup-server.sh](../deploy/setup-server.sh):

- installs security updates, and turns on automatic ones;
- opens 80 and 443 in the VM's own firewall (Oracle's images reject everything but SSH by default);
- installs Docker;
- adds a 2 GB swap file;
- creates a `deploy` user that may run Docker, with your SSH key, and sets SSH to keys only;
- clones the repository to `/opt/case-room`;
- schedules a nightly database backup to `/var/backups/case-room`.

From now on, log in as `deploy`:

```bash
ssh deploy@<public-ip>
```

## Step 5. Server settings (`deploy/.env`)

On the VM, as `deploy`:

```bash
cd /opt/case-room/deploy
./init-env.sh
```

It creates `deploy/.env` (mode 600) with fresh random secrets, the database passwords and a site password. The site password is printed **once**: save it. The login is `nvidia` and this password; it is what you send to the people you invite.

Then edit two settings: `nano .env` (save with Ctrl+O, Enter; quit with Ctrl+X).

| Setting | Value |
|---|---|
| `DOMAIN` | your demo name, e.g. `demo.yourdomain.com` |
| `NVIDIA_API_KEY` | your production NVIDIA key |

Leave the `GENERATED` values as `init-env.sh` wrote them. `SITE_ACCESS="password"` keeps one shared login in front of the whole site, recommended while the demo is shared by link; `"public"` removes it.

## Step 6. Connect GitHub to the server

1. **A key for GitHub Actions**, on your Mac:

   ```bash
   ssh-keygen -t ed25519 -N "" -C "github-deploy" -f ~/.ssh/case_room_deploy
   ssh-copy-id -i ~/.ssh/case_room_deploy.pub deploy@<public-ip>
   ssh-keyscan -t ed25519 <public-ip>      # copy the line it prints
   ```

2. GitHub → repository → **Settings → Environments → New environment** `production`.
   - **Deployment branches and tags**: Selected branches → `main` (only main can release).
   - Optionally **Required reviewers**: yourself, to approve each release by hand.
   - **Environment secrets**:

     | Name | Value |
     |---|---|
     | `DEPLOY_HOST` | the VM's public IP |
     | `DEPLOY_USER` | `deploy` |
     | `DEPLOY_SSH_KEY` | the whole content of `~/.ssh/case_room_deploy` (the private key, `-----BEGIN` to `END-----`) |
     | `DEPLOY_KNOWN_HOSTS` | the line printed by `ssh-keyscan` |

   - **Environment variables**: `DEPLOY_DOMAIN` = your demo name.
3. **Settings → Secrets and variables → Actions → Variables → New repository variable**: `DEPLOY_ENABLED` = `true`. Set it to `false` to pause automatic releases. (An x86 VM instead of Arm: also add `DEPLOY_ARCH` = `amd64`.)
4. Delete the private key from your Mac once it is saved in GitHub (`rm ~/.ssh/case_room_deploy`); create a new one if it is ever needed again.

GitHub runs [deploy.yml](../.github/workflows/deploy.yml) only once the file is on `main`.

## Step 7. First release

Merge to `main`. When CI has passed, the **Deploy** workflow builds the images (web, migrate, tools, rag) and releases them. Follow it in the **Actions** tab. Or start it by hand: **Actions → Deploy → Run workflow** on `main`.

On the server, the release:

1. updates `/opt/case-room` to the commit (the compose file and scripts of that commit);
2. pulls the images of that commit;
3. starts PostgreSQL (the first time, it creates the two databases and their users) and applies the migrations;
4. starts or updates the containers, and waits until the app answers `/api/ready`;
5. records the release in `deploy/.current-tag`.

Check from your Mac: `curl -sI https://demo.yourdomain.com/api/health` must answer `HTTP/2 200`.

## Step 8. Load the demo data

The first time, and whenever you want a clean demo, on the server:

```bash
cd /opt/case-room/deploy
./seed-demo.sh --yes
```

[seed-demo.sh](../deploy/seed-demo.sh) **erases** the app database and reloads the synthetic organizations, accounts and cases, then:

- deletes the old case chunks, cached answers and graph data;
- loads the committed extraction cache, so the graph is built without any LLM call;
- indexes the knowledge library (guidelines, literature) with NVIDIA embeddings;
- sends every case document to the retrieval service;
- builds the entity graph.

It takes a few minutes and uses NVIDIA embedding calls (batched, a few dozen requests). Open the site, sign in with the site login, then with a demo account listed on the sign-in page.

**Optional nightly reset** (the demo returns to its initial state every night, at 02:30 Vietnam time): `crontab -e` as `deploy`, and add

```
30 19 * * * /opt/case-room/deploy/seed-demo.sh --yes >> /home/deploy/seed-demo.log 2>&1
```

## Operations

All commands on the server, in `/opt/case-room/deploy`. `docker compose` needs the tag of the current release:

```bash
export IMAGE_TAG="$(cat .current-tag)"
docker compose --env-file .env ps                       # containers and health
docker compose --env-file .env logs -f --tail=100 web   # logs: web, rag, rag-worker, postgres, neo4j, caddy
docker compose --env-file .env restart rag              # restart one service
free -h; df -h /                                        # memory and disk
```

- **Roll back**: Actions → Deploy → Run workflow, with **tag** = an earlier commit SHA (each release prints the previous one). Safe only if no migration since then removed or moved something the old code uses. Or on the server: `./deploy.sh <tag>`.
- **Change a setting**: edit `deploy/.env`, then `docker compose --env-file .env up -d` (with `IMAGE_TAG` exported as above).
- **Backups**: [backup.sh](../deploy/backup.sh) dumps both databases every night to `/var/backups/case-room` and keeps 7 days. Run it by hand with `./backup.sh`. The graph is not backed up: `docker compose --env-file .env --profile ops run --rm rag-ops python -m scripts.build_graph --prune` rebuilds it. The demo data can always be recreated with `./seed-demo.sh --yes`.
- **Rotate a secret**:
  - NVIDIA key, `AUTH_SECRET` (signs every user out), `RAG_SERVICE_TOKEN`, site password: change it in `deploy/.env`, run the "change a setting" line, then revoke the old one at its source.
  - Database passwords: `deploy/.env` is read by PostgreSQL and Neo4j only on their first start, so change the password inside the database too, e.g. `docker compose --env-file .env exec postgres psql -U postgres -c "ALTER ROLE case_room_app PASSWORD '<new>'"`, then the setting.
- **Watch usage**: memory and disk with `free -h` and `df -h`; NVIDIA credits on build.nvidia.com; the app's own count of model calls is capped by the `AI_*` settings.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| **Out of capacity** when creating the VM | no free Arm machine in that availability domain right now: try another one, or later. |
| `ssh` hangs or the site does not load | Oracle's security list lacks the ingress rule (step 2.4), or the DNS record points elsewhere. |
| Browser shows a certificate error | the DNS A record does not point at the VM yet, or Cloudflare proxy (orange cloud) is on: Caddy retries by itself once DNS is right. |
| Release waits 3 minutes, then fails | `deploy/.env` incomplete (`DOMAIN`, `NVIDIA_API_KEY`) or a container failing: read the logs it prints. |
| `rag` unhealthy, log says the index model differs | the index was built with another embedding model: run `python -m scripts.reembed` in `rag-ops` (see [services/rag/README.md](../services/rag/README.md)). |
| Answers fail with 429, or after many questions | NVIDIA's free tier limit (requests a minute, or credits used up): lower the `AI_*` caps, or wait. Search keeps working on keyword matching (BM25) meanwhile. |
| `503` with `Retry-After` from the retrieval service | the NVIDIA API failed after its retries; same fallback as above. |

## Other providers

The same files work on any Ubuntu 24.04 VM with at least 4 GB of RAM. Only steps 1–3 change: create the VM, open ports 22, 80 and 443 in the provider's firewall, point the DNS record at it, and log in with the user the provider gives (often `ubuntu` or `root`).

- **AWS Free plan** (new accounts): $100 of credits, up to $200 with the onboarding tasks, for at most 6 months; when either runs out the account is suspended unless you upgrade to a paid plan. Every running hour is paid from the credits, and the plan only allows a few instance types:
  - `m7i-flex.large` (x86, 2 vCPU, 8 GB): runs this whole stack comfortably, but costs about $90 a month in Singapore, so the credits last about two months. Set the repository variable `DEPLOY_ARCH` = `amd64`.
  - `t4g.small` (Arm, 2 GB): about $15 a month, so the credits last the six months, but 2 GB is too small for the stack with Neo4j: not recommended.
  - `t4g.medium` and larger are not allowed on the Free plan.

  Ubuntu 24.04, region Singapore, a security group allowing 22, 80 and 443, and a 30 GB gp3 disk. Check prices in the AWS console before you start: the public IPv4 address and the disk are paid from the credits too.
- **Any paid VPS** (about $5–10 a month for 4 GB): no free-tier limits or capacity hunting. For an x86 VPS, set the repository variable `DEPLOY_ARCH` = `amd64`.
